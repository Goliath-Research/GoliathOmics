"""Release bundle SHA-256 and CycloneDX SBOM verification before install (HIPAA O16 / O3)."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$", re.IGNORECASE)
_CHECKSUM_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(.+)$")


class ReleaseVerificationError(RuntimeError):
    """Raised when a release bundle fails SHA-256 or CycloneDX SBOM verification."""


@dataclass(frozen=True)
class ReleaseVerificationResult:
    """Summary of verified release bundle integrity and SBOM checks."""

    release_dir: Path
    version: str
    verified_files: int
    sbom_path: Path
    sbom_spec_version: str
    sbom_component_count: int


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().lower()


def _safe_child_path(base_dir: Path, rel_path: str) -> Path:
    raw = rel_path.strip()
    if not raw or raw.startswith("/") or raw.startswith("\\") or ".." in Path(raw).parts:
        raise ReleaseVerificationError(f"Unsafe relative path in checksum manifest: {rel_path!r}")
    resolved_base = base_dir.resolve()
    candidate = (resolved_base / raw).resolve()
    try:
        candidate.relative_to(resolved_base)
    except ValueError as exc:
        raise ReleaseVerificationError(f"Checksum entry escapes release directory: {rel_path!r}") from exc
    return candidate


def _parse_checksum_file(checksum_file: Path, base_dir: Path) -> List[Tuple[Path, str]]:
    entries: List[Tuple[Path, str]] = []
    for lineno, raw_line in enumerate(checksum_file.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = _CHECKSUM_LINE_RE.match(line)
        if not match:
            raise ReleaseVerificationError(
                f"Malformed SHA-256 checksum line {lineno} in {checksum_file.name}"
            )
        expected_hex = match.group(1).lower()
        target = _safe_child_path(base_dir, match.group(2))
        entries.append((target, expected_hex))
    if not entries:
        raise ReleaseVerificationError(f"Checksum manifest is empty: {checksum_file.name}")
    return entries


def _verify_checksum_manifest(checksum_file: Path, base_dir: Path) -> int:
    verified = 0
    for target, expected_hex in _parse_checksum_file(checksum_file, base_dir):
        if not target.is_file():
            raise ReleaseVerificationError(
                f"Missing file listed in {checksum_file.name}: {target.relative_to(base_dir.resolve())}"
            )
        actual_hex = sha256_file(target)
        if actual_hex != expected_hex:
            raise ReleaseVerificationError(
                f"SHA-256 mismatch for {target.relative_to(base_dir.resolve())}: "
                f"expected {expected_hex}, got {actual_hex}"
            )
        verified += 1
    return verified


def _find_sbom_path(release_dir: Path, manifest: Dict[str, object]) -> Path:
    explicit = manifest.get("sbom")
    if isinstance(explicit, str) and explicit.strip():
        candidate = _safe_child_path(release_dir, explicit)
        if not candidate.is_file():
            raise ReleaseVerificationError(f"Declared SBOM file not found: {explicit}")
        return candidate
    for name in ("sbom.cdx.json", "release.cdx.json", "sbom.json"):
        candidate = release_dir / name
        if candidate.is_file():
            return candidate
    matches = sorted(release_dir.glob("*.cdx.json"))
    if matches:
        return matches[0]
    raise ReleaseVerificationError(
        "Missing CycloneDX SBOM (O3) in release bundle (expected sbom.cdx.json or manifest.sbom)"
    )


def _verify_cyclonedx_sbom(sbom_path: Path, expected_sha256: Optional[str]) -> Tuple[str, int]:
    if expected_sha256 is not None:
        if not _SHA256_HEX_RE.match(expected_sha256):
            raise ReleaseVerificationError(f"Invalid manifest sbom_sha256: {expected_sha256!r}")
        actual = sha256_file(sbom_path)
        if actual != expected_sha256.lower():
            raise ReleaseVerificationError(
                f"SBOM SHA-256 mismatch for {sbom_path.name}: expected {expected_sha256.lower()}, got {actual}"
            )
    try:
        doc = json.loads(sbom_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReleaseVerificationError(f"SBOM is not valid JSON ({sbom_path.name}): {exc}") from exc

    if not isinstance(doc, dict):
        raise ReleaseVerificationError(f"SBOM must be a JSON object ({sbom_path.name})")
    if doc.get("bomFormat") != "CycloneDX":
        raise ReleaseVerificationError(
            f"SBOM bomFormat must be 'CycloneDX' (got {doc.get('bomFormat')!r})"
        )
    spec_version = doc.get("specVersion")
    if not isinstance(spec_version, str) or not spec_version.strip():
        raise ReleaseVerificationError("SBOM is missing non-empty specVersion")
    components = doc.get("components")
    if not isinstance(components, list) or len(components) == 0:
        raise ReleaseVerificationError("SBOM must declare at least one component")
    for idx, comp in enumerate(components):
        if not isinstance(comp, dict) or not str(comp.get("name", "")).strip():
            raise ReleaseVerificationError(f"SBOM component[{idx}] is missing a name")
    return spec_version.strip(), len(components)


def verify_release_bundle(release_dir: Path | str) -> ReleaseVerificationResult:
    """Verify a release bundle's published SHA-256 hashes and CycloneDX SBOM (O16 + O3)."""
    root = Path(release_dir)
    if not root.is_dir():
        raise ReleaseVerificationError(f"Release directory not found: {root}")

    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        raise ReleaseVerificationError(f"Release bundle missing manifest.json: {root}")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReleaseVerificationError(f"Invalid manifest.json: {exc}") from exc
    if not isinstance(manifest, dict):
        raise ReleaseVerificationError("manifest.json must be a JSON object")

    version = str(manifest.get("version") or "").strip()
    if not version:
        raise ReleaseVerificationError("manifest.json is missing required 'version'")

    verified_files = 0

    for root_sums in ("SHA256SUMS", "manifest.sha256"):
        candidate = root / root_sums
        if candidate.is_file():
            verified_files += _verify_checksum_manifest(candidate, root)

    for sub_dir_name in ("goliathapp-sql", "omics-sql"):
        sub_sums = root / sub_dir_name / "manifest.sha256"
        if sub_sums.is_file():
            verified_files += _verify_checksum_manifest(sub_sums, root / sub_dir_name)

    artifacts = manifest.get("artifacts")
    if isinstance(artifacts, dict):
        for arch_key, spec in artifacts.items():
            if not isinstance(spec, dict):
                continue
            tarball_rel = spec.get("tarball")
            tarball_sha = spec.get("sha256")
            if isinstance(tarball_rel, str) and tarball_rel.strip():
                if not isinstance(tarball_sha, str) or not _SHA256_HEX_RE.match(tarball_sha.strip()):
                    raise ReleaseVerificationError(
                        f"Artifact {arch_key} tarball {tarball_rel!r} is missing a valid SHA-256 digest"
                    )
                target = _safe_child_path(root, tarball_rel)
                if not target.is_file():
                    raise ReleaseVerificationError(f"Missing artifact tarball for {arch_key}: {tarball_rel}")
                actual = sha256_file(target)
                if actual != tarball_sha.strip().lower():
                    raise ReleaseVerificationError(
                        f"SHA-256 mismatch for artifact {tarball_rel}: "
                        f"expected {tarball_sha.strip().lower()}, got {actual}"
                    )
                verified_files += 1

    if verified_files == 0:
        raise ReleaseVerificationError(
            "Release bundle has no published SHA-256 checksums (expected SHA256SUMS, manifest.sha256, or artifact sha256)"
        )

    sbom_path = _find_sbom_path(root, manifest)
    expected_sbom_sha = manifest.get("sbom_sha256")
    sbom_sha_str = str(expected_sbom_sha).strip() if expected_sbom_sha is not None else None
    spec_version, component_count = _verify_cyclonedx_sbom(sbom_path, sbom_sha_str)

    return ReleaseVerificationResult(
        release_dir=root.resolve(),
        version=version,
        verified_files=verified_files,
        sbom_path=sbom_path.resolve(),
        sbom_spec_version=spec_version,
        sbom_component_count=component_count,
    )


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify GoliathOmics release bundle SHA-256 hashes and CycloneDX SBOM (O16/O3)."
    )
    parser.add_argument("--release-dir", required=True, help="Path to unpacked release bundle directory")
    args = parser.parse_args(argv)
    try:
        res = verify_release_bundle(args.release_dir)
    except ReleaseVerificationError as exc:
        print(f"[ERROR] release verification failed: {exc}", file=sys.stderr)
        return 1
    print(
        f"[INFO] verified release {res.version}: {res.verified_files} SHA-256 file(s), "
        f"CycloneDX {res.sbom_spec_version} SBOM ({res.sbom_component_count} components)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
