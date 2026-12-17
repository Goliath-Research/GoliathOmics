#!/usr/bin/env python3
"""Official read-only verification script for QNAP / S3-compatible storage endpoints (PR-E).

Default mode is strictly read-only (dry-run):
  1. Validates TLS-only policy (https://, custom CA bundle readability), path-style
     addressing for QNAP, and PHI-class key-provider binding.
  2. Checks credential presence by env-var / secret-file NAME only (never prints or
     logs secret values).
  3. Probes read-only S3 API capabilities where exposed by the vendor:
     head_bucket, get_bucket_versioning, get_object_lock_configuration, and
     get_bucket_encryption.

Opt-in ``--write-probe`` mode:
  Writes a single tiny synthetic FASTQ encrypted client-side via GLTHENC1 AES-256-GCM
  under a throwaway probe prefix (``<probe_prefix>/<study_code>/<uuid4>.fastq``),
  reads it back to confirm GLTHENC1 ciphertext (no plaintext) and SHA-256 round-trip,
  and deletes ONLY that exact probe object in a ``finally`` block.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (
    REPO_ROOT / "src",
    REPO_ROOT / "packages" / "methyldomain",
    REPO_ROOT / "packages" / "methylutils",
    REPO_ROOT / "workers",
):
    _ps = str(_p)
    if _ps not in sys.path:
        sys.path.insert(0, _ps)

from methyl_domain.coded_ids import generate_coded_id
from methyl_domain.storage_encryption import (
    MAGIC,
    LocalDevStorageKeySession,
    StorageKeyProviderRequiredError,
    StorageKeySession,
    decrypt_file_streaming,
    encrypt_file_streaming,
    is_production_storage_mode,
)
from methyl_domain.storage_endpoint_policy import (
    StorageEndpointConfig,
    StorageEndpointPolicyError,
    check_credential_presence_by_name,
    resolve_ca_bundle_path,
    resolve_env_credentials_by_name,
    study_object_prefix,
    validate_endpoint_policy,
)
from methyl_worker.cloud_transfer import build_s3_client

_SYNTHETIC_PROBE_FASTQ = (
    b"@PROBE_READ_1 synthetic_verify_probe/1\n"
    b"ACGTACGTACGTACGTACGTACGTACGTACGT\n"
    b"+\n"
    b"IIIIIIIIIIIIIIIIIIIIIIIIIIIIIIII\n"
)


def _safe_s3_error_code(exc: Exception) -> str:
    resp = getattr(exc, "response", None)
    if isinstance(resp, Mapping):
        err = resp.get("Error")
        if isinstance(err, Mapping) and err.get("Code"):
            return str(err["Code"])
    return type(exc).__name__


def verify_storage_endpoint(
    cfg: StorageEndpointConfig,
    *,
    study_code: str = "TST01",
    probe_prefix: str = "_goliath_verify_probe",
    write_probe: bool = False,
    allow_local_dev_probe_key: bool = False,
    key_session: Optional[StorageKeySession] = None,
    s3_client: Any = None,
    s3_client_factory: Optional[Callable[..., Any]] = None,
    env: Optional[Mapping[str, str]] = None,
) -> dict[str, Any]:
    """Run read-only (or opt-in ``--write-probe``) verification against an S3 endpoint.

    Never prints, logs, or includes any credential value or plaintext key material
    in the returned report.
    """
    validate_endpoint_policy(cfg)
    ca_bundle = resolve_ca_bundle_path(cfg, env=env)
    cred_status = check_credential_presence_by_name(cfg, env=env)
    study_pfx = study_object_prefix(cfg, study_code)

    report: dict[str, Any] = {
        "mode": "write-probe" if write_probe else "dry-run-readonly",
        "location_code": cfg.location_code,
        "vendor": cfg.vendor,
        "endpoint_url": cfg.endpoint_url,
        "bucket": cfg.bucket,
        "region": cfg.region,
        "addressing_style": cfg.addressing_style,
        "data_classification": cfg.data_classification,
        "require_client_side_encryption": cfg.require_client_side_encryption,
        "key_provider_ref": cfg.key_provider_ref,
        "study_prefix": study_pfx,
        "tls": {
            "https_only": True,
            "verify_mode": "verify-full",
            "custom_ca_bundle_env_var": cfg.ca_bundle_env_var,
            "custom_ca_bundle_configured": ca_bundle is not None,
        },
        "credentials": {
            "access_key_env_var": cred_status.access_key_env_var,
            "secret_key_env_var": cred_status.secret_key_env_var,
            "credentials_file_env_var": cred_status.credentials_file_env_var,
            "present": cred_status.present,
            "source": cred_status.source,
        },
        "capabilities": {},
        "write_probe": {
            "executed": False,
            "probe_key": None,
            "ciphertext_verified": False,
            "roundtrip_verified": False,
            "cleaned_up": False,
        },
        "ok": False,
    }

    if s3_client is None:
        if not cred_status.present:
            report["error"] = "credentials_missing"
            return report
        creds = resolve_env_credentials_by_name(cfg, env=env)
        factory = s3_client_factory or build_s3_client
        s3_client = factory(
            credentials=creds,
            region=cfg.region,
            endpoint_url=cfg.endpoint_url,
            ca_bundle=ca_bundle,
            addressing_style=cfg.addressing_style,
        )

    # 1. Bucket connectivity & TLS handshake
    s3_client.head_bucket(Bucket=cfg.bucket)
    report["capabilities"]["head_bucket"] = "ok"

    # 2. Versioning capability
    try:
        ver = s3_client.get_bucket_versioning(Bucket=cfg.bucket) or {}
        report["capabilities"]["versioning"] = str(ver.get("Status") or "Disabled")
    except Exception as exc:
        report["capabilities"]["versioning"] = f"unavailable:{_safe_s3_error_code(exc)}"

    # 3. Object Lock capability
    try:
        lock = s3_client.get_object_lock_configuration(Bucket=cfg.bucket) or {}
        lock_cfg = lock.get("ObjectLockConfiguration") or {}
        report["capabilities"]["object_lock"] = str(lock_cfg.get("ObjectLockEnabled") or "Disabled")
    except Exception as exc:
        report["capabilities"]["object_lock"] = f"unavailable:{_safe_s3_error_code(exc)}"

    # 4. Server-side encryption (SSE) capability
    try:
        enc = s3_client.get_bucket_encryption(Bucket=cfg.bucket) or {}
        rules = (enc.get("ServerSideEncryptionConfiguration") or {}).get("Rules") or []
        algs = [
            str((r.get("ApplyServerSideEncryptionByDefault") or {}).get("SSEAlgorithm") or "")
            for r in rules
            if isinstance(r, Mapping)
        ]
        report["capabilities"]["sse"] = ",".join(a for a in algs if a) or "Configured"
    except Exception as exc:
        report["capabilities"]["sse"] = f"unavailable:{_safe_s3_error_code(exc)}"

    # 5. Optional opt-in write probe (throwaway prefix, GLTHENC1 ciphertext only, deletes ONLY probe key)
    if write_probe:
        clean_probe_pfx = str(probe_prefix or "_goliath_verify_probe").strip("/")
        if not clean_probe_pfx or ".." in clean_probe_pfx:
            raise StorageEndpointPolicyError(f"Invalid throwaway probe_prefix: {probe_prefix!r}")

        owns_session = False
        eff_session: Optional[StorageKeySession] = key_session
        if eff_session is not None:
            if isinstance(eff_session, LocalDevStorageKeySession) and is_production_storage_mode(env):
                raise StorageKeyProviderRequiredError(
                    "LocalDevStorageKeySession is forbidden in production / real-data mode"
                )
        elif allow_local_dev_probe_key and not is_production_storage_mode(env):
            eff_session = LocalDevStorageKeySession(env=env)
            owns_session = True
        else:
            raise StorageEndpointPolicyError(
                "write_probe requires an active key_session (or --allow-local-dev-probe-key in non-production only)"
            )

        obj_key = f"{study_pfx}{uuid.uuid4()}.fastq"
        probe_s3_key = f"{clean_probe_pfx}/{obj_key}"
        subject_code = generate_coded_id("PAT")
        report["write_probe"]["probe_key"] = probe_s3_key

        try:
            with tempfile.TemporaryDirectory(prefix="goliath-verify-probe-") as tmp_str:
                tmp_dir = Path(tmp_str)
                pt_path = tmp_dir / "probe.fastq"
                ct_path = tmp_dir / "probe.fastq.enc"
                dl_path = tmp_dir / "probe.dl.enc"
                dec_path = tmp_dir / "probe.dec.fastq"
                pt_path.write_bytes(_SYNTHETIC_PROBE_FASTQ)

                dk_id, dek = eff_session.issue_key(
                    storage_endpoint_name=cfg.location_code,
                    object_key=obj_key,
                    subject_code=subject_code,
                )
                enc_res = encrypt_file_streaming(
                    pt_path,
                    ct_path,
                    data_key=dek,
                    data_key_id=dk_id,
                    storage_endpoint_name=cfg.location_code,
                    object_key=obj_key,
                    subject_code=subject_code,
                    chunk_size=1024,
                )
                ct_bytes = ct_path.read_bytes()
                s3_client.put_object(
                    Bucket=cfg.bucket,
                    Key=probe_s3_key,
                    Body=ct_bytes,
                    Metadata={
                        "content-sha256": enc_res.ciphertext_sha256,
                        "format-version": "1",
                    },
                )
                report["write_probe"]["executed"] = True

                got = s3_client.get_object(Bucket=cfg.bucket, Key=probe_s3_key)
                body = got["Body"].read() if hasattr(got["Body"], "read") else bytes(got["Body"])
                if not body.startswith(MAGIC) or b"ACGTACGTACGTACGT" in body or b"PROBE_READ_1" in body:
                    raise StorageEndpointPolicyError(
                        "Write probe failed: stored object is not valid GLTHENC1 ciphertext"
                    )
                report["write_probe"]["ciphertext_verified"] = True

                dl_path.write_bytes(body)
                rel_dek = eff_session.release_key(
                    data_key_id=dk_id,
                    storage_endpoint_name=cfg.location_code,
                    object_key=obj_key,
                )
                dec_res = decrypt_file_streaming(
                    dl_path,
                    dec_path,
                    data_key=rel_dek,
                    expected_storage_endpoint_name=cfg.location_code,
                    expected_object_key=obj_key,
                    expected_data_key_id=dk_id,
                    expected_plaintext_sha256=enc_res.plaintext_sha256,
                    expected_ciphertext_sha256=enc_res.ciphertext_sha256,
                )
                if hashlib.sha256(dec_path.read_bytes()).hexdigest() != dec_res.plaintext_sha256:
                    raise StorageEndpointPolicyError("Write probe failed: decrypted SHA-256 mismatch")
                report["write_probe"]["roundtrip_verified"] = True
        finally:
            if report["write_probe"]["executed"]:
                s3_client.delete_object(Bucket=cfg.bucket, Key=probe_s3_key)
                report["write_probe"]["cleaned_up"] = True
            if owns_session and eff_session is not None:
                eff_session.close()

    report["ok"] = True
    return report


def _parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Read-only verification of QNAP / S3-compatible PHI storage endpoints (dry-run default)."
    )
    p.add_argument("--location-code", default="goliath-qnap-longterm")
    p.add_argument("--vendor", default="qnap")
    p.add_argument("--endpoint-url", required=True)
    p.add_argument("--bucket", required=True)
    p.add_argument("--region", default="us-east-1")
    p.add_argument("--addressing-style", choices=["path", "virtual"], default="path")
    p.add_argument("--data-classification", choices=["phi", "deidentified", "non_phi"], default="phi")
    p.add_argument("--key-provider-ref", default="openbao-transit-primary")
    p.add_argument("--access-key-env", default="QNAP_S3_ACCESS_KEY_ID")
    p.add_argument("--secret-key-env", default="QNAP_S3_SECRET_ACCESS_KEY")
    p.add_argument("--credentials-file-env", default="QNAP_S3_CREDENTIALS_FILE")
    p.add_argument("--ca-bundle-env", default="QNAP_S3_CA_BUNDLE")
    p.add_argument("--study-code", default="TST01")
    p.add_argument("--probe-prefix", default="_goliath_verify_probe")
    p.add_argument(
        "--write-probe",
        action="store_true",
        help="Opt-in: write a single GLTHENC1 synthetic FASTQ under --probe-prefix, verify ciphertext, and delete ONLY that probe object.",
    )
    p.add_argument(
        "--allow-local-dev-probe-key",
        action="store_true",
        help="NON-PRODUCTION ONLY: use ephemeral LocalDevStorageKeySession for --write-probe.",
    )
    return p.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = _parse_args(argv)
    cfg = StorageEndpointConfig(
        location_code=args.location_code,
        vendor=args.vendor,
        endpoint_url=args.endpoint_url,
        bucket=args.bucket,
        region=args.region,
        addressing_style=args.addressing_style,
        data_classification=args.data_classification,
        require_client_side_encryption=(args.data_classification == "phi"),
        key_provider_ref=args.key_provider_ref or None,
        access_key_env_var=args.access_key_env,
        secret_key_env_var=args.secret_key_env,
        credentials_file_env_var=args.credentials_file_env or None,
        ca_bundle_env_var=args.ca_bundle_env or None,
    )
    report = verify_storage_endpoint(
        cfg,
        study_code=args.study_code,
        probe_prefix=args.probe_prefix,
        write_probe=args.write_probe,
        allow_local_dev_probe_key=args.allow_local_dev_probe_key,
        env=os.environ,
    )
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
