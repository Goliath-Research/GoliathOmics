#!/usr/bin/env python3
"""Provision locked DHS271-002 Phase I public assets onto local staging and QNAP.

Operator-only: workers must not fetch NCBI, ENA, or AWS.

Idempotent:
  1. If the long-term object already exists with the expected size, skip.
  2. Else if the local file exists with the expected size/MD5, skip download.
  3. Else download or create the missing artifact once.
  4. Upload only when the long-term object is absent.

Configuration is a JSON document and/or CLI flags mapped to
``Phase1ProvisionConfig``. Secret values stay in 0600 files named by that
config; they are never read from environment variables.

Layout:
  genomes/linear/<species-strain>/<assembly>/       FASTA
  genomes/annotation/<species-strain>/<assembly>/   GFF3, GTF, GenBank
  raw/dhs271-002-phase1/<sample_id>/                POD5 or FAST5 primary ingest
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import shutil
import ssl
import subprocess
import sys
from pathlib import Path
from typing import Any, Literal, Optional, cast
from urllib import error as urllib_error
from urllib import parse as urllib_parse
from urllib import request as urllib_request

import boto3
from botocore import UNSIGNED
from botocore.config import Config
from botocore.exceptions import ClientError
from pydantic import BaseModel, ConfigDict, Field, model_validator

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_OMICS_ROOT = SCRIPT_DIR.parent
DEFAULT_SECRET_PATHS = (
    "goliath/shared/storage/myqnapcloud-one/reference",
    "goliath/shared/storage/myqnapcloud-one",
    "storage/goliath-qnap-longterm",
    "goliath/apps/omics/storage/goliath-qnap-longterm",
)

MG1655_OBJECTS = (
    ("linear/ecoli-k12-mg1655/refseq-asm584v2/GCF_000005845.2_ASM584v2_genomic.fna", 4699745),
    ("annotation/ecoli-k12-mg1655/refseq-asm584v2/GCF_000005845.2_ASM584v2_genomic.gff", 2314238),
    ("annotation/ecoli-k12-mg1655/refseq-asm584v2/GCF_000005845.2_ASM584v2_genomic.gtf", 6288886),
    ("annotation/ecoli-k12-mg1655/refseq-asm584v2/GCF_000005845.2_ASM584v2_genomic.gbff", 11450954),
    ("annotation/ecoli-k12-mg1655/refseq-asm584v2/ecoli_k12_known_motifs.tsv", 417),
)

SC_ASSEMBLIES = (
    {
        "strain": "SC419",
        "gcaAssembly": "GCA_902810255.1",
        "gcaDir": "GCA/902/810/255/GCA_902810255.1_SC419",
        "gcaPrefix": "GCA_902810255.1_SC419",
        "gcaFnaMd5": "2ff4a547fed28e2679707823c05aaa01",
        "gcaGbffMd5": "d0463ba641dfe4bb54ca51e55d375b85",
        "gcfAssembly": "GCF_902810255.1",
        "gcfDir": "GCF/902/810/255/GCF_902810255.1_SC419",
        "gcfPrefix": "GCF_902810255.1_SC419",
        "gcfFnaMd5": "6babb47f283ee04355c73ab3740066c7",
        "gcfGbffMd5": "a253244ff24da64a2a8c37b3e916c660",
        "gcfGffMd5": "5e1d69626bf075e87fa22432b1bc3fa5",
        "gcfGtfMd5": "e8d731c24db5c466aef28df8e2adb85e",
    },
    {
        "strain": "SC452",
        "gcaAssembly": "GCA_902810195.1",
        "gcaDir": "GCA/902/810/195/GCA_902810195.1_SC452",
        "gcaPrefix": "GCA_902810195.1_SC452",
        "gcaFnaMd5": "25ffccf388ce37b7fde4ecd559686a7e",
        "gcaGbffMd5": "00bf707ac00700f54460cd6b5d15033a",
        "gcfAssembly": "GCF_902810195.1",
        "gcfDir": "GCF/902/810/195/GCF_902810195.1_SC452",
        "gcfPrefix": "GCF_902810195.1_SC452",
        "gcfFnaMd5": "65f74ff351fb79a621d9d370285c4590",
        "gcfGbffMd5": "0067fe349eef80b7c9b0feed6711fe82",
        "gcfGffMd5": "076d10b483442cafe5ead8707b7fe1f8",
        "gcfGtfMd5": "1629d5e92534ea9f996fbb2ef3bb3515",
    },
    {
        "strain": "SC469",
        "gcaAssembly": "GCA_902810165.1",
        "gcaDir": "GCA/902/810/165/GCA_902810165.1_SC469",
        "gcaPrefix": "GCA_902810165.1_SC469",
        "gcaFnaMd5": "00ff7935fd660266b78e90bc03d74db6",
        "gcaGbffMd5": "6513d8cc6678e9126cbe2f0c54e11af2",
        "gcfAssembly": "GCF_902810165.1",
        "gcfDir": "GCF/902/810/165/GCF_902810165.1_SC469",
        "gcfPrefix": "GCF_902810165.1_SC469",
        "gcfFnaMd5": "819fc90bbb37de1bbcf7ee5c0232e46c",
        "gcfGbffMd5": "4ff35005eca4becaa83ffb5dab28fefd",
        "gcfGffMd5": "cb1882b5c399e498bf5898be859cea90",
        "gcfGtfMd5": "4aa2220893f3238ee97c02358d7de57a",
    },
)


class OpenBaoClientConfig(BaseModel):
    """OpenBao client settings. Token and AppRole secret-id live in files."""

    model_config = ConfigDict(extra="forbid")

    addr: str
    caCert: Optional[str] = None
    namespace: Optional[str] = None
    auth: Literal["approle", "token"] = "approle"
    roleId: Optional[str] = None
    secretIdFile: Optional[str] = None
    approleMount: str = "approle"
    tokenFile: Optional[str] = None
    kvMount: str = "goliath-kv"
    secretPath: Optional[str] = None
    timeoutSeconds: float = 15.0

    @model_validator(mode="after")
    def _validate_auth(self) -> "OpenBaoClientConfig":
        parsed = urllib_parse.urlparse(self.addr)
        if parsed.scheme != "https":
            raise ValueError("openbao.addr must use https://")
        if self.auth == "token" and not self.tokenFile:
            raise ValueError("openbao.auth=token needs openbao.tokenFile")
        if self.auth == "approle" and not (self.roleId and self.secretIdFile):
            raise ValueError("openbao.auth=approle needs openbao.roleId and openbao.secretIdFile")
        return self


class Phase1ProvisionConfig(BaseModel):
    """Operator provision parameters. JSON keys match these field names."""

    model_config = ConfigDict(extra="forbid")

    genomesRoot: str = "/work/genomes"
    rawRoot: str = "/work/raw/dhs271-002-phase1"
    omicsRoot: str = str(DEFAULT_OMICS_ROOT)
    s3Endpoint: str = "https://s3.us-east-1.myqnapcloud.io"
    s3Bucket: str = "goliath-omics"
    s3Region: str = "us-east-1"
    keepLocal: bool = True
    genomes: bool = True
    raw: bool = True
    dryRun: bool = False
    openbao: Optional[OpenBaoClientConfig] = None


def log(message: str) -> None:
    print(f"[INFO] {message}", flush=True)


def read_secret_file(path: str, what: str) -> str:
    file_path = Path(path)
    if not file_path.is_file():
        raise SystemExit(f"ERROR: {what} file not found")
    value = file_path.read_text(encoding="utf-8").strip()
    if not value:
        raise SystemExit(f"ERROR: {what} file is empty")
    return value


def ssl_context(ca_cert: Optional[str]) -> ssl.SSLContext:
    if ca_cert:
        return ssl.create_default_context(cafile=ca_cert)
    return ssl.create_default_context()


def bao_request(
    cfg: OpenBaoClientConfig,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    token: str | None = None,
) -> tuple[int, dict[str, Any]]:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Vault-Token"] = token
    if cfg.namespace:
        headers["X-Vault-Namespace"] = cfg.namespace
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib_request.Request(
        f"{cfg.addr.rstrip('/')}/v1/{path.lstrip('/')}",
        data=body,
        headers=headers,
        method=method,
    )
    try:
        with urllib_request.urlopen(
            req, timeout=cfg.timeoutSeconds, context=ssl_context(cfg.caCert)
        ) as resp:
            raw = resp.read()
            status = resp.status
    except urllib_error.HTTPError as exc:
        raw = exc.read()
        status = exc.code
    except urllib_error.URLError as exc:
        raise SystemExit(f"ERROR: OpenBao is unreachable: {exc.reason}") from exc
    try:
        doc = json.loads(raw.decode("utf-8")) if raw else {}
    except ValueError:
        doc = {}
    return status, doc


def openbao_login(cfg: OpenBaoClientConfig) -> str:
    if cfg.auth == "token":
        token = read_secret_file(cfg.tokenFile or "", "OpenBao token")
        status, _doc = bao_request(cfg, "GET", "auth/token/lookup-self", token=token)
        if status != 200:
            raise SystemExit(f"ERROR: OpenBao token was rejected (HTTP {status})")
        return token
    secret_id = read_secret_file(cfg.secretIdFile or "", "OpenBao AppRole secret id")
    status, doc = bao_request(
        cfg,
        "POST",
        f"auth/{cfg.approleMount}/login",
        {"role_id": cfg.roleId, "secret_id": secret_id},
    )
    token = str((doc.get("auth") or {}).get("client_token") or "")
    if status != 200 or not token:
        raise SystemExit(f"ERROR: OpenBao AppRole login failed (HTTP {status})")
    return token


def kv_data(cfg: OpenBaoClientConfig, token: str, path: str) -> dict[str, Any] | None:
    clean = path.strip().strip("/")
    quoted = urllib_parse.quote(clean, safe="/-_.")
    status, doc = bao_request(cfg, "GET", f"{cfg.kvMount}/data/{quoted}", token=token)
    if status == 404:
        return None
    if status != 200:
        raise SystemExit(f"ERROR: OpenBao read of {clean} failed (HTTP {status})")
    data = (doc.get("data") or {}).get("data")
    if not isinstance(data, dict):
        return None
    return data


def extract_keys(data: dict[str, Any]) -> tuple[str, str] | None:
    access = data.get("accessKeyId") or data.get("access_key_id") or ""
    secret = data.get("secretAccessKey") or data.get("secret_access_key") or ""
    access_s = str(access).strip()
    secret_s = str(secret).strip()
    if access_s and secret_s:
        return access_s, secret_s
    nested = data.get("credentials")
    if isinstance(nested, dict):
        return extract_keys(nested)
    return None


def load_longterm_keys(cfg: OpenBaoClientConfig) -> tuple[str, str, str]:
    token = openbao_login(cfg)
    paths = (cfg.secretPath,) if cfg.secretPath else DEFAULT_SECRET_PATHS
    for path in paths:
        data = kv_data(cfg, token, path)
        if not data:
            continue
        keys = extract_keys(data)
        if keys:
            return keys[0], keys[1], path
    raise SystemExit("ERROR: OpenBao has no myQNAPcloud access key pair at the known storage paths")


def s3_client(cfg: Phase1ProvisionConfig, access: str, secret: str):
    kwargs: dict[str, Any] = {
        "service_name": "s3",
        "endpoint_url": cfg.s3Endpoint,
        "region_name": cfg.s3Region,
        "aws_access_key_id": access,
        "aws_secret_access_key": secret,
        "config": Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        ),
    }
    return boto3.client(**kwargs)


def public_s3_client():
    return boto3.client(
        "s3",
        region_name="us-east-1",
        config=Config(signature_version=UNSIGNED),
    )


def file_md5(path: Path) -> str:
    digest = hashlib.md5()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def local_ok(path: Path, expected_size: str | int | None = None, expected_md5: str = "") -> bool:
    if not path.is_file():
        return False
    if expected_size not in (None, ""):
        if path.stat().st_size != int(expected_size):
            return False
    if expected_md5 and file_md5(path) != expected_md5:
        return False
    return True


def s3_size(client, bucket: str, key: str) -> Optional[int]:
    try:
        resp = client.head_object(Bucket=bucket, Key=key)
    except ClientError as exc:
        code = str((exc.response or {}).get("Error", {}).get("Code") or "")
        if code in {"404", "NoSuchKey", "NotFound"}:
            return None
        raise
    return int(resp["ContentLength"])


def s3_has_size(client, bucket: str, key: str, expected: str | int) -> bool:
    got = s3_size(client, bucket, key)
    return got is not None and got == int(expected)


def s3_present(client, bucket: str, key: str) -> bool:
    got = s3_size(client, bucket, key)
    return got is not None and got > 0


def fetch_url(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    log(f"Downloading {url}")
    subprocess.run(
        ["curl", "-fL", "--retry", "5", "--continue-at", "-", "-o", str(dest), url],
        check=True,
    )


def fetch_public_s3(uri: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    log(f"Downloading {uri}")
    parsed = urllib_parse.urlparse(uri)
    bucket = parsed.netloc
    key = parsed.path.lstrip("/")
    public_s3_client().download_file(bucket, key, str(dest))


def upload_file(client, cfg: Phase1ProvisionConfig, src: Path, key: str) -> None:
    log(f"Uploading {src} -> s3://{cfg.s3Bucket}/{key}")
    client.upload_file(str(src), cfg.s3Bucket, key)


def ensure_unpacked_ncbi(
    url: str,
    dest: Path,
    gz_md5: str,
    dry_run: bool,
) -> None:
    if local_ok(dest):
        log(f"Already present: {dest}")
        return
    if dry_run:
        log(f"DRY-RUN download {url} -> {dest}")
        return
    gz_path = Path(str(dest) + ".gz")
    if not local_ok(gz_path, expected_md5=gz_md5):
        fetch_url(url, gz_path)
        if gz_md5 and file_md5(gz_path) != gz_md5:
            raise SystemExit(f"ERROR: MD5 mismatch for {gz_path}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(gz_path, "rb") as src, dest.open("wb") as out:
        shutil.copyfileobj(src, out)
    gz_path.unlink(missing_ok=True)


def ensure_remote_or_local(
    *,
    client,
    cfg: Phase1ProvisionConfig,
    local_path: Path,
    s3_key: str,
    expected_size: str,
    expected_md5: str,
    fetch_kind: str,
    fetch_src: str,
) -> None:
    if client is not None and s3_has_size(client, cfg.s3Bucket, s3_key, expected_size):
        log(f"Long-term already present: s3://{cfg.s3Bucket}/{s3_key}")
        return
    if not local_ok(local_path, expected_size, expected_md5):
        if cfg.dryRun:
            log(f"DRY-RUN fetch {fetch_src} -> {local_path}")
        else:
            if fetch_kind == "s3":
                fetch_public_s3(fetch_src, local_path)
            else:
                fetch_url(fetch_src, local_path)
            if not local_ok(local_path, expected_size, expected_md5):
                raise SystemExit(f"ERROR: downloaded file failed size/MD5 check: {local_path}")
    else:
        log(f"Already present: {local_path}")
    if client is None or cfg.dryRun:
        return
    if s3_has_size(client, cfg.s3Bucket, s3_key, expected_size):
        log(f"Long-term already present: s3://{cfg.s3Bucket}/{s3_key}")
    else:
        upload_file(client, cfg, local_path, s3_key)
    if not cfg.keepLocal:
        local_path.unlink(missing_ok=True)


def provision_mg1655(client, cfg: Phase1ProvisionConfig) -> None:
    log("Provisioning MG1655 RefSeq assembly")
    genomes_root = Path(cfg.genomesRoot)
    missing = False
    if client is not None:
        for rel, size in MG1655_OBJECTS:
            key = f"genomes/{rel}"
            if s3_has_size(client, cfg.s3Bucket, key, size):
                log(f"Long-term already present: s3://{cfg.s3Bucket}/{key}")
            else:
                missing = True
        if not missing:
            return
    ncbi_base = (
        "https://ftp.ncbi.nlm.nih.gov/genomes/all/GCF/000/005/845/"
        "GCF_000005845.2_ASM584v2"
    )
    prefix = "GCF_000005845.2_ASM584v2_genomic"
    linear = genomes_root / "linear/ecoli-k12-mg1655/refseq-asm584v2"
    annot = genomes_root / "annotation/ecoli-k12-mg1655/refseq-asm584v2"
    downloads = (
        (f"{ncbi_base}/{prefix}.fna.gz", linear / f"{prefix}.fna"),
        (f"{ncbi_base}/{prefix}.gtf.gz", annot / f"{prefix}.gtf"),
        (f"{ncbi_base}/{prefix}.gff.gz", annot / f"{prefix}.gff"),
        (f"{ncbi_base}/{prefix}.gbff.gz", annot / f"{prefix}.gbff"),
    )
    if cfg.dryRun:
        for url, dest in downloads:
            if not dest.is_file():
                log(f"DRY-RUN download {url} -> {dest}")
            else:
                log(f"Already present: {dest}")
    else:
        for url, dest in downloads:
            if dest.is_file():
                log(f"Already present: {dest}")
                continue
            gz_path = Path(str(dest) + ".gz")
            fetch_url(url, gz_path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with gzip.open(gz_path, "rb") as src, dest.open("wb") as out:
                shutil.copyfileobj(src, out)
            gz_path.unlink(missing_ok=True)
        motif_src = (
            Path(cfg.omicsRoot)
            / "docs/examples/samd/bacterial-nanopore-methylome/data/ecoli_k12_known_motifs.tsv"
        )
        motif_dest = annot / "ecoli_k12_known_motifs.tsv"
        if motif_src.is_file():
            motif_dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(motif_src, motif_dest)
    for rel, _size in MG1655_OBJECTS:
        path = genomes_root / rel
        key = f"genomes/{rel}"
        if not path.is_file():
            if cfg.dryRun:
                continue
            raise SystemExit(f"ERROR: missing {path}")
        if client is None:
            continue
        size = path.stat().st_size
        if s3_has_size(client, cfg.s3Bucket, key, size):
            log(f"Long-term already present: s3://{cfg.s3Bucket}/{key}")
        elif cfg.dryRun:
            log(f"DRY-RUN upload {key}")
        else:
            upload_file(client, cfg, path, key)


def upload_genome_paths(client, cfg: Phase1ProvisionConfig, paths: list[Path]) -> None:
    genomes_root = Path(cfg.genomesRoot)
    for path in paths:
        rel = path.relative_to(genomes_root).as_posix()
        key = f"genomes/{rel}"
        if cfg.dryRun:
            log(f"DRY-RUN upload {key}")
            continue
        if not path.is_file():
            raise SystemExit(f"ERROR: missing {path}")
        if client is None:
            continue
        size = path.stat().st_size
        if s3_has_size(client, cfg.s3Bucket, key, size):
            log(f"Long-term already present: s3://{cfg.s3Bucket}/{key}")
        else:
            upload_file(client, cfg, path, key)


def provision_sc_assembly(client, cfg: Phase1ProvisionConfig, spec: dict[str, str]) -> None:
    genomes_root = Path(cfg.genomesRoot)
    slug = spec["strain"].lower()
    gca_slug = spec["gcaAssembly"].lower().replace(".", "-")
    gcf_slug = spec["gcfAssembly"].lower().replace(".", "-")
    gca_linear = genomes_root / f"linear/ecoli-{slug}/{gca_slug}"
    gca_annot = genomes_root / f"annotation/ecoli-{slug}/{gca_slug}"
    gcf_linear = genomes_root / f"linear/ecoli-{slug}/{gcf_slug}"
    gcf_annot = genomes_root / f"annotation/ecoli-{slug}/{gcf_slug}"
    gca_fasta = gca_linear / f"{spec['gcaPrefix']}_genomic.fna"
    gca_genbank = gca_annot / f"{spec['gcaPrefix']}_genomic.gbff"
    gcf_fasta = gcf_linear / f"{spec['gcfPrefix']}_genomic.fna"
    gcf_genbank = gcf_annot / f"{spec['gcfPrefix']}_genomic.gbff"
    gcf_gff = gcf_annot / f"{spec['gcfPrefix']}_genomic.gff"
    gcf_gtf = gcf_annot / f"{spec['gcfPrefix']}_genomic.gtf"
    gca_base = f"https://ftp.ncbi.nlm.nih.gov/genomes/all/{spec['gcaDir']}"
    gcf_base = f"https://ftp.ncbi.nlm.nih.gov/genomes/all/{spec['gcfDir']}"

    log(f"Provisioning {spec['strain']} {spec['gcaAssembly']} and annotated {spec['gcfAssembly']}")
    if client is not None and all(
        s3_present(client, cfg.s3Bucket, key)
        for key in (
            f"genomes/linear/ecoli-{slug}/{gca_slug}/{spec['gcaPrefix']}_genomic.fna",
            f"genomes/annotation/ecoli-{slug}/{gca_slug}/{spec['gcaPrefix']}_genomic.gbff",
            f"genomes/linear/ecoli-{slug}/{gcf_slug}/{spec['gcfPrefix']}_genomic.fna",
            f"genomes/annotation/ecoli-{slug}/{gcf_slug}/{spec['gcfPrefix']}_genomic.gbff",
            f"genomes/annotation/ecoli-{slug}/{gcf_slug}/{spec['gcfPrefix']}_genomic.gff",
            f"genomes/annotation/ecoli-{slug}/{gcf_slug}/{spec['gcfPrefix']}_genomic.gtf",
        )
    ):
        log(f"Long-term already present: {spec['strain']} {spec['gcaAssembly']}/{spec['gcfAssembly']}")
        return

    ensure_unpacked_ncbi(
        f"{gca_base}/{spec['gcaPrefix']}_genomic.fna.gz",
        gca_fasta,
        spec["gcaFnaMd5"],
        cfg.dryRun,
    )
    ensure_unpacked_ncbi(
        f"{gca_base}/{spec['gcaPrefix']}_genomic.gbff.gz",
        gca_genbank,
        spec["gcaGbffMd5"],
        cfg.dryRun,
    )
    ensure_unpacked_ncbi(
        f"{gcf_base}/{spec['gcfPrefix']}_genomic.fna.gz",
        gcf_fasta,
        spec["gcfFnaMd5"],
        cfg.dryRun,
    )
    ensure_unpacked_ncbi(
        f"{gcf_base}/{spec['gcfPrefix']}_genomic.gbff.gz",
        gcf_genbank,
        spec["gcfGbffMd5"],
        cfg.dryRun,
    )
    ensure_unpacked_ncbi(
        f"{gcf_base}/{spec['gcfPrefix']}_genomic.gff.gz",
        gcf_gff,
        spec["gcfGffMd5"],
        cfg.dryRun,
    )
    ensure_unpacked_ncbi(
        f"{gcf_base}/{spec['gcfPrefix']}_genomic.gtf.gz",
        gcf_gtf,
        spec["gcfGtfMd5"],
        cfg.dryRun,
    )
    upload_genome_paths(
        client,
        cfg,
        [gca_fasta, gca_genbank, gcf_fasta, gcf_genbank, gcf_gff, gcf_gtf],
    )


def provision_raw_table(
    client,
    cfg: Phase1ProvisionConfig,
    csv_path: Path,
    uri_col: str,
    bytes_col: str,
    md5_col: str,
) -> None:
    with csv_path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    raw_root = Path(cfg.rawRoot)
    for row in rows:
        sample_id = row["sample_id"]
        uri = row[uri_col]
        size = row[bytes_col]
        md5 = row.get(md5_col, "") if md5_col else ""
        filename = Path(uri).name
        dest = raw_root / sample_id / filename
        key = f"raw/dhs271-002-phase1/{sample_id}/{filename}"
        if uri.startswith("s3://"):
            fetch_kind = "s3"
            fetch_src = uri
        elif uri.startswith("http://") or uri.startswith("https://"):
            fetch_kind = "url"
            fetch_src = uri
        else:
            fetch_kind = "url"
            fetch_src = f"https://{uri}"
        log(f"Raw asset {sample_id}")
        ensure_remote_or_local(
            client=client,
            cfg=cfg,
            local_path=dest,
            s3_key=key,
            expected_size=size,
            expected_md5=md5,
            fetch_kind=fetch_kind,
            fetch_src=fetch_src,
        )


def overlay_cli(data: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    mapping = {
        "genomes_root": "genomesRoot",
        "raw_root": "rawRoot",
        "omics_root": "omicsRoot",
        "s3_endpoint": "s3Endpoint",
        "s3_bucket": "s3Bucket",
        "s3_region": "s3Region",
    }
    for attr, field in mapping.items():
        value = getattr(args, attr)
        if value is not None:
            data[field] = value
    if args.keep_local is not None:
        data["keepLocal"] = args.keep_local
    if args.genomes_only:
        data["genomes"] = True
        data["raw"] = False
    if args.raw_only:
        data["genomes"] = False
        data["raw"] = True
    if args.dry_run:
        data["dryRun"] = True

    openbao = dict(data.get("openbao") or {})
    openbao_map = {
        "openbao_addr": "addr",
        "openbao_cacert": "caCert",
        "openbao_namespace": "namespace",
        "openbao_auth": "auth",
        "openbao_role_id": "roleId",
        "openbao_secret_id_file": "secretIdFile",
        "openbao_approle_mount": "approleMount",
        "openbao_token_file": "tokenFile",
        "openbao_kv_mount": "kvMount",
        "openbao_secret_path": "secretPath",
    }
    changed = False
    for attr, field in openbao_map.items():
        value = getattr(args, attr)
        if value is not None:
            openbao[field] = value
            changed = True
    if changed:
        data["openbao"] = openbao
    return data


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Provision locked Phase I public genomes and raw reads."
    )
    parser.add_argument("--config", help="JSON file mapped to Phase1ProvisionConfig")
    parser.add_argument("--print-schema", action="store_true", help="Print the Pydantic JSON Schema")
    parser.add_argument("--genomes-root")
    parser.add_argument("--raw-root")
    parser.add_argument("--omics-root")
    parser.add_argument("--s3-endpoint")
    parser.add_argument("--s3-bucket")
    parser.add_argument("--s3-region")
    parser.add_argument("--keep-local", dest="keep_local", action="store_true", default=None)
    parser.add_argument("--no-keep-local", dest="keep_local", action="store_false")
    parser.add_argument("--genomes-only", action="store_true")
    parser.add_argument("--raw-only", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--openbao-addr")
    parser.add_argument("--openbao-cacert")
    parser.add_argument("--openbao-namespace")
    parser.add_argument("--openbao-auth", choices=("approle", "token"))
    parser.add_argument("--openbao-role-id")
    parser.add_argument("--openbao-secret-id-file")
    parser.add_argument("--openbao-approle-mount")
    parser.add_argument("--openbao-token-file")
    parser.add_argument("--openbao-kv-mount")
    parser.add_argument("--openbao-secret-path")
    return parser


def load_config(argv: list[str] | None = None) -> Phase1ProvisionConfig:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.print_schema:
        print(json.dumps(Phase1ProvisionConfig.model_json_schema(), indent=2))
        raise SystemExit(0)
    if args.genomes_only and args.raw_only:
        raise SystemExit("ERROR: use only one of --genomes-only or --raw-only")
    data: dict[str, Any] = {}
    if args.config:
        raw = json.loads(Path(args.config).read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise SystemExit("ERROR: --config must contain a JSON object")
        data = raw
    data = overlay_cli(data, args)
    return cast(Phase1ProvisionConfig, Phase1ProvisionConfig.model_validate(data))


def main(argv: list[str] | None = None) -> int:
    cfg = load_config(argv)
    client = None
    if cfg.openbao is not None:
        access, secret, path = load_longterm_keys(cfg.openbao)
        client = s3_client(cfg, access, secret)
        log(f"Loaded long-term S3 keys from OpenBao path {path}")
        del access, secret
    else:
        log("No OpenBao client config; staging locally only")

    if cfg.genomes:
        provision_mg1655(client, cfg)
        for spec in SC_ASSEMBLIES:
            provision_sc_assembly(client, cfg, spec)

    if cfg.raw:
        cohort_dir = Path(cfg.omicsRoot) / "proposals/FY27.1-DHS271-002/cohorts"
        provision_raw_table(
            client, cfg, cohort_dir / "laboratory_propagated.csv",
            "primary_ingest_uri", "primary_ingest_bytes", "",
        )
        provision_raw_table(
            client, cfg, cohort_dir / "environmental_natural.csv",
            "primary_ingest_uri", "primary_ingest_bytes", "primary_ingest_md5",
        )
        provision_raw_table(
            client, cfg, cohort_dir / "controls_and_stretch.csv",
            "primary_ingest_uri", "primary_ingest_bytes", "",
        )

    log("Done.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
