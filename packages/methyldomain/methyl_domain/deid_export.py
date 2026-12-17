"""HIPAA O14 (FileKind / DeidentificationDetermination) & O8 (FASTQ & derived-file preparation).

Implements partner-side and worker-side de-identification export controls:
- Closed ``FILE_KIND_CATALOG`` (FASTQ, BAM, H5, QC JSON, manifest, matrix); BAM is never exportable.
- Active ``DeidentificationDetermination`` enforcement for every determination-required file kind.
- Cryptographically random UUID v4 renaming with keys ``<study code>/<UUID v4>.<kind>``.
  The original-name -> UUID map stays strictly in Tier 1 and is never stored by Omics.
- Provider object metadata strictly limited to ``content-sha256`` and ``format-version``.
- FASTQ read-header rewrite to a neutral counter (``@r1``, ``@r2``, ...; paired mates share
  the same counter) with optional quality-line header repeat emptied to ``+``.
- Closed allow-lists for QC JSON fields and HDF5 datasets/attributes.
- ``ExportBatch``, ``IntakeBatch``, and append-only ``GateRecord`` ledger with ``admit_intake_batch``
  refusing batches lacking an active DUA (O12), active determination (O14), valid UUID key, or
  parseable files, and ``assert_object_admitted`` blocking task claims without a gate record.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import sys
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, FrozenSet, Iterable, List, Literal, Mapping, Optional, Sequence, Tuple

import h5py
import numpy as np

from .coded_ids import (
    CodedIdValidationError,
    check_identifier_code,
    is_valid_storage_object_key,
    validate_storage_object_key,
)
from .cpg_matrix_policy import CpgMatrixPolicy, CpgMatrixPolicyResult, normalize_chrom

FileKindCode = Literal["fastq", "bam", "h5", "qc_json", "manifest", "matrix"]
DeterminationBasis = Literal["expert_determination", "safe_harbor"]
DeterminationStatus = Literal["active", "expired", "revoked"]

_STUDY_CODE_RE = re.compile(r"^[A-Z0-9][A-Z0-9_-]{1,31}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_DNA_SEQ_RE = re.compile(r"^[ACGTNacgtn]+$")
_ISO_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$")
_ABS_PATH_RE = re.compile(r"(?:^/|^[A-Za-z]:\\|\.\.)")
_SAFE_ATTR_TOKEN_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class DeidExportError(ValueError):
    """Raised on O14/O8 refusal with a closed ``reason_code`` only (never echoes PHI/filenames)."""

    def __init__(self, reason_code: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"deid_export_refused:{reason_code}")


@dataclass(frozen=True)
class FileKindSpec:
    """Meta ``omics/FileKind`` catalog entry (O14)."""

    code: FileKindCode
    display_name: str
    is_genomic: bool
    exportable: bool
    determination_required: bool
    audit_reads_required: bool
    default_ext: str


FILE_KIND_CATALOG: Mapping[str, FileKindSpec] = {
    "fastq": FileKindSpec(
        code="fastq",
        display_name="FASTQ sequencing reads",
        is_genomic=True,
        exportable=True,
        determination_required=True,
        audit_reads_required=True,
        default_ext="fastq.gz",
    ),
    "bam": FileKindSpec(
        code="bam",
        display_name="BAM alignment (local scratch only)",
        is_genomic=True,
        exportable=False,
        determination_required=True,
        audit_reads_required=True,
        default_ext="bam",
    ),
    "h5": FileKindSpec(
        code="h5",
        display_name="HDF5 methylation data",
        is_genomic=True,
        exportable=True,
        determination_required=True,
        audit_reads_required=True,
        default_ext="h5",
    ),
    "qc_json": FileKindSpec(
        code="qc_json",
        display_name="Allow-listed QC JSON",
        is_genomic=False,
        exportable=True,
        determination_required=False,
        audit_reads_required=False,
        default_ext="qc.json",
    ),
    "manifest": FileKindSpec(
        code="manifest",
        display_name="Allow-listed batch manifest",
        is_genomic=False,
        exportable=True,
        determination_required=False,
        audit_reads_required=False,
        default_ext="manifest.json",
    ),
    "matrix": FileKindSpec(
        code="matrix",
        display_name="Per-CpG methylation matrix",
        is_genomic=True,
        exportable=True,
        determination_required=True,
        audit_reads_required=True,
        default_ext="matrix.h5",
    ),
}

# Closed allow-list for QC JSON top-level fields (O8).
ALLOWED_QC_JSON_SCALAR_KEYS: FrozenSet[str] = frozenset(
    {
        "schema_version",
        "format_version",
        "assay_kind",
        "status",
        "qc_passed",
        "total_reads",
        "mapped_reads",
        "unmapped_reads",
        "duplicate_reads",
        "mapping_rate",
        "duplication_rate",
        "bisulfite_conversion_rate",
        "mean_coverage",
        "median_coverage",
        "cpg_count",
        "covered_cpgs",
        "mean_methylation",
        "q30_rate",
        "gc_content",
        "insert_size_mean",
        "insert_size_median",
        "read_length_mean",
        "reject_reason",
        "processed_at_utc",
    }
)
ALLOWED_QC_JSON_NESTED_MAPS: FrozenSet[str] = frozenset({"metrics", "guardrails"})
ALLOWED_QC_ENUM_VALUES: Mapping[str, FrozenSet[str]] = {
    "status": frozenset({"pass", "passed", "fail", "failed", "ok", "warn", "warning", "skipped"}),
    "assay_kind": frozenset({"wgbs", "rrbs", "emseq", "nanopore", "rna", "proteomics", "panel"}),
    "reject_reason": frozenset(
        {
            "qc_failed",
            "alignment_qc_failed",
            "alignment_qc_failed_after_retry",
            "extraction_qc_failed",
            "nanopore_align_qc_failed",
            "proteomics_qc_failed",
            "rna_qc_failed",
        }
    ),
}

# Closed allow-list for HDF5 datasets and root/group attributes (O8).
ALLOWED_H5_DATASETS: FrozenSet[str] = frozenset(
    {
        "methylation_data/pos",
        "methylation_data/positions",
        "methylation_data/mC",
        "methylation_data/uC",
        "methylation_data/tnc",
        "methylation_data/snp_flag",
        "methylation_data/beta",
        "pos",
        "positions",
        "mC",
        "uC",
        "tnc",
        "snp_flag",
        "beta",
    }
)
ALLOWED_H5_ATTRS: FrozenSet[str] = frozenset(
    {
        "format_version",
        "genome_build",
        "context",
        "chrom",
        "cpg_policy_version",
        "snp_reference_version",
        "snp_action",
        "processed_at_utc",
    }
)
ALLOWED_H5_CONTEXTS: FrozenSet[str] = frozenset({"CG", "CHG", "CHH", "5mC", "5hmC"})


@dataclass(frozen=True)
class DeidentificationDetermination:
    """Meta ``omics/DeidentificationDetermination`` record (O14)."""

    determination_id: int
    study_id: int
    basis: DeterminationBasis
    covered_file_kinds: Tuple[str, ...]
    conditions: str
    determined_at_utc: datetime
    review_due_at_utc: datetime
    document_sha256: str
    status: DeterminationStatus = "active"
    snp_policy_mode: str = "mask"
    snp_reference_version: Optional[str] = None

    def __post_init__(self) -> None:
        if self.basis not in {"expert_determination", "safe_harbor"}:
            raise DeidExportError("determination_basis_invalid")
        if self.status not in {"active", "expired", "revoked"}:
            raise DeidExportError("determination_status_invalid")
        if not _SHA256_RE.match(self.document_sha256.lower()):
            raise DeidExportError("determination_document_sha256_invalid")
        if self.review_due_at_utc <= self.determined_at_utc:
            raise DeidExportError("determination_validity_window_invalid")
        for kind in self.covered_file_kinds:
            spec = FILE_KIND_CATALOG.get(kind)
            if spec is None:
                raise DeidExportError("file_kind_unknown")
            if not spec.exportable:
                raise DeidExportError("file_kind_not_exportable")

    def is_active_for(self, file_kind: str, *, now_utc: Optional[datetime] = None) -> bool:
        now = now_utc if now_utc is not None else datetime.now(timezone.utc)
        if self.status != "active":
            return False
        if not (self.determined_at_utc <= now < self.review_due_at_utc):
            return False
        return file_kind in self.covered_file_kinds


def assert_file_kind_exportable(
    file_kind: str,
    *,
    determination: Optional[DeidentificationDetermination] = None,
    now_utc: Optional[datetime] = None,
) -> FileKindSpec:
    """Enforce O14: refuse unknown file kinds, non-exportable kinds (BAM), or uncovered genomic kinds."""
    spec = FILE_KIND_CATALOG.get(file_kind)
    if spec is None:
        raise DeidExportError("file_kind_unknown")
    if not spec.exportable:
        raise DeidExportError("file_kind_not_exportable")
    if spec.determination_required:
        if determination is None or not determination.is_active_for(file_kind, now_utc=now_utc):
            raise DeidExportError("determination_missing_or_expired")
    return spec


def infer_file_kind(path: Path | str) -> str:
    """Infer an O14 file kind code from a filename suffix."""
    name = Path(path).name.lower()
    if name.endswith((".bam", ".bai", ".cram", ".crai", ".sam")):
        return "bam"
    if name.endswith((".fastq.gz", ".fq.gz", ".fastq", ".fq")):
        return "fastq"
    if name.endswith(".matrix.h5"):
        return "matrix"
    if name.endswith(".h5"):
        return "h5"
    if name.endswith("manifest.json"):
        return "manifest"
    if name.endswith(".json"):
        return "qc_json"
    raise DeidExportError("file_kind_unknown")


def validate_study_code(study_code: str) -> str:
    clean = study_code.strip()
    if not _STUDY_CODE_RE.match(clean):
        raise DeidExportError("invalid_study_code")
    return clean


def generate_uuid_object_key(
    study_code: str,
    file_kind: str,
    *,
    kind_ext: Optional[str] = None,
) -> Tuple[str, str]:
    """Generate a random UUID v4 and conforming ``<study code>/<UUID v4>.<kind>`` object key."""
    clean_study = validate_study_code(study_code)
    spec = FILE_KIND_CATALOG.get(file_kind)
    if spec is None:
        raise DeidExportError("file_kind_unknown")
    if not spec.exportable:
        raise DeidExportError("file_kind_not_exportable")
    ext = (kind_ext or spec.default_ext).lstrip(".").lower()
    uid = str(uuid.uuid4())
    key = f"{clean_study}/{uid}.{ext}"
    validate_storage_object_key(key)
    return uid, key


def build_provider_object_metadata(
    content_sha256: str,
    *,
    format_version: str = "1.0",
) -> dict[str, str]:
    """Return closed provider metadata: ONLY ``content-sha256`` and ``format-version`` (O8)."""
    sha = content_sha256.strip().lower()
    if not _SHA256_RE.match(sha):
        raise DeidExportError("invalid_sha256")
    ver = format_version.strip()
    if not _SAFE_ATTR_TOKEN_RE.match(ver):
        raise DeidExportError("invalid_format_version")
    return {
        "content-sha256": sha,
        "format-version": ver,
    }


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# FASTQ header rewriting (O8)
# ---------------------------------------------------------------------------
def _open_fastq_read(path: Path):
    if path.suffix.lower() == ".gz":
        return gzip.open(path, "rt", encoding="ascii", errors="strict")
    return path.open("r", encoding="ascii", errors="strict")


def _open_fastq_write(path: Path, *, gzip_output: bool = False):
    if gzip_output:
        # mtime=0 avoids leaking host clock/filename inside gzip header
        return gzip.GzipFile(filename="", mode="wb", fileobj=path.open("wb"), mtime=0)
    return path.open("wb")


def _iter_fastq_records(path: Path) -> Iterable[Tuple[str, str]]:
    """Yield validated ``(sequence, quality)`` tuples, discarding headers/comments."""
    try:
        with _open_fastq_read(path) as fh:
            while True:
                header = fh.readline()
                if not header:
                    break
                seq = fh.readline()
                plus = fh.readline()
                qual = fh.readline()
                if not (seq and plus and qual):
                    raise DeidExportError("fastq_unparseable")
                header_s = header.rstrip("\r\n")
                seq_s = seq.rstrip("\r\n")
                plus_s = plus.rstrip("\r\n")
                qual_s = qual.rstrip("\r\n")
                if not header_s.startswith("@") or len(header_s) < 2:
                    raise DeidExportError("fastq_unparseable")
                if not seq_s or not _DNA_SEQ_RE.match(seq_s):
                    raise DeidExportError("fastq_unparseable")
                if not plus_s.startswith("+"):
                    raise DeidExportError("fastq_unparseable")
                if len(qual_s) != len(seq_s):
                    raise DeidExportError("fastq_unparseable")
                yield seq_s, qual_s
    except DeidExportError:
        raise
    except Exception as exc:
        raise DeidExportError("fastq_unparseable") from exc


def rewrite_fastq_file(
    input_path: Path,
    output_path: Path,
    *,
    read_prefix: str = "r",
) -> Tuple[int, str]:
    """Rewrite a single FASTQ file with neutral counters ``@r1``, ``@r2``, ... and bare ``+``.

    Returns ``(read_count, output_sha256)``.
    """
    in_path = Path(input_path)
    out_path = Path(output_path)
    if not in_path.is_file():
        raise DeidExportError("fastq_unparseable")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(out_path.suffix + ".tmp")
    count = 0
    try:
        with _open_fastq_write(tmp, gzip_output=out_path.suffix.lower() == ".gz") as out_fh:
            for idx, (seq_s, qual_s) in enumerate(_iter_fastq_records(in_path), start=1):
                rec = f"@{read_prefix}{idx}\n{seq_s}\n+\n{qual_s}\n".encode("ascii")
                out_fh.write(rec)
                count = idx
        if count == 0:
            tmp.unlink(missing_ok=True)
            raise DeidExportError("fastq_unparseable")
        tmp.replace(out_path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return count, sha256_file(out_path)


def rewrite_fastq_pair(
    r1_input: Path,
    r2_input: Path,
    r1_output: Path,
    r2_output: Path,
    *,
    read_prefix: str = "r",
) -> Tuple[int, str, str]:
    """Rewrite paired-end R1/R2 FASTQ files so mates share identical neutral counters.

    Returns ``(pair_count, r1_sha256, r2_sha256)``.
    """
    r1_in, r2_in = Path(r1_input), Path(r2_input)
    r1_out, r2_out = Path(r1_output), Path(r2_output)
    if not r1_in.is_file() or not r2_in.is_file():
        raise DeidExportError("fastq_unparseable")
    r1_out.parent.mkdir(parents=True, exist_ok=True)
    r2_out.parent.mkdir(parents=True, exist_ok=True)
    tmp1 = r1_out.with_suffix(r1_out.suffix + ".tmp")
    tmp2 = r2_out.with_suffix(r2_out.suffix + ".tmp")
    count = 0
    try:
        it1 = iter(_iter_fastq_records(r1_in))
        it2 = iter(_iter_fastq_records(r2_in))
        with (
            _open_fastq_write(tmp1, gzip_output=r1_out.suffix.lower() == ".gz") as out1,
            _open_fastq_write(tmp2, gzip_output=r2_out.suffix.lower() == ".gz") as out2,
        ):
            while True:
                rec1 = next(it1, None)
                rec2 = next(it2, None)
                if rec1 is None and rec2 is None:
                    break
                if rec1 is None or rec2 is None:
                    raise DeidExportError("fastq_mate_count_mismatch")
                count += 1
                out1.write(f"@{read_prefix}{count}\n{rec1[0]}\n+\n{rec1[1]}\n".encode("ascii"))
                out2.write(f"@{read_prefix}{count}\n{rec2[0]}\n+\n{rec2[1]}\n".encode("ascii"))
        if count == 0:
            raise DeidExportError("fastq_unparseable")
        tmp1.replace(r1_out)
        tmp2.replace(r2_out)
    except Exception:
        tmp1.unlink(missing_ok=True)
        tmp2.unlink(missing_ok=True)
        raise
    return count, sha256_file(r1_out), sha256_file(r2_out)


# ---------------------------------------------------------------------------
# QC JSON closed allow-list sanitization (O8)
# ---------------------------------------------------------------------------
def _validate_qc_string_value(key: str, val: str) -> str:
    clean = val.strip()
    if _ABS_PATH_RE.search(clean) or "/" in clean or "\\" in clean:
        raise DeidExportError("qc_json_disallowed_content")
    if key == "processed_at_utc":
        if not _ISO_UTC_RE.match(clean):
            raise DeidExportError("qc_json_disallowed_content")
        return clean
    if key in ALLOWED_QC_ENUM_VALUES:
        if clean.lower() not in ALLOWED_QC_ENUM_VALUES[key]:
            raise DeidExportError("qc_json_disallowed_content")
        return clean.lower()
    if key in {"schema_version", "format_version"}:
        if not re.match(r"^[0-9]+(?:\.[0-9]+){0,2}$", clean):
            raise DeidExportError("qc_json_disallowed_content")
        return clean
    raise DeidExportError("qc_json_disallowed_content")


def sanitize_qc_json(
    data: Mapping[str, Any],
    *,
    reject_unknown_keys: bool = False,
) -> dict[str, Any]:
    """Filter or validate QC JSON against the closed O8 allow-list."""
    if not isinstance(data, Mapping):
        raise DeidExportError("qc_json_unparseable")

    cleaned: dict[str, Any] = {}
    for key, val in data.items():
        if not isinstance(key, str):
            raise DeidExportError("qc_json_unparseable")

        if key in ALLOWED_QC_JSON_SCALAR_KEYS:
            if val is None:
                continue
            if isinstance(val, bool):
                cleaned[key] = val
            elif isinstance(val, (int, float)) and not isinstance(val, bool):
                if np.isnan(val) or np.isinf(val):
                    raise DeidExportError("qc_json_disallowed_content")
                cleaned[key] = val
            elif isinstance(val, str):
                cleaned[key] = _validate_qc_string_value(key, val)
            else:
                raise DeidExportError("qc_json_disallowed_content")
        elif key in ALLOWED_QC_JSON_NESTED_MAPS:
            if not isinstance(val, Mapping):
                raise DeidExportError("qc_json_disallowed_content")
            sub: dict[str, Any] = {}
            for sub_k, sub_v in val.items():
                if not isinstance(sub_k, str) or not re.match(r"^[a-zA-Z0-9_.-]{1,64}$", sub_k):
                    if reject_unknown_keys:
                        raise DeidExportError("qc_json_disallowed_content")
                    continue
                if sub_v is None:
                    continue
                if isinstance(sub_v, bool):
                    sub[sub_k] = sub_v
                elif isinstance(sub_v, (int, float)):
                    if np.isnan(sub_v) or np.isinf(sub_v):
                        raise DeidExportError("qc_json_disallowed_content")
                    sub[sub_k] = sub_v
                elif isinstance(sub_v, str) and sub_v.lower() in {"pass", "passed", "fail", "failed", "ok", "warn"}:
                    sub[sub_k] = sub_v.lower()
                elif reject_unknown_keys:
                    raise DeidExportError("qc_json_disallowed_content")
            cleaned[key] = sub
        elif reject_unknown_keys:
            raise DeidExportError("qc_json_disallowed_key")

    return cleaned


def sanitize_qc_json_file(
    input_path: Path,
    output_path: Path,
    *,
    reject_unknown_keys: bool = False,
) -> Tuple[dict[str, Any], str]:
    """Read, allow-list sanitize, and write QC JSON. Returns ``(sanitized_dict, sha256)``."""
    in_path = Path(input_path)
    out_path = Path(output_path)
    try:
        raw = json.loads(in_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise DeidExportError("qc_json_unparseable") from exc
    if not isinstance(raw, Mapping):
        raise DeidExportError("qc_json_unparseable")
    cleaned = sanitize_qc_json(raw, reject_unknown_keys=reject_unknown_keys)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(cleaned, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return cleaned, sha256_file(out_path)


# ---------------------------------------------------------------------------
# HDF5 closed allow-list sanitization + optional O15 CpG SNP policy (O8, O15)
# ---------------------------------------------------------------------------
def _validate_h5_attr(key: str, raw_val: Any) -> str:
    val = raw_val.decode("utf-8", errors="strict") if isinstance(raw_val, bytes) else str(raw_val)
    clean = val.strip()
    if _ABS_PATH_RE.search(clean) or "/" in clean or "\\" in clean:
        raise DeidExportError("h5_disallowed_attribute")
    if key == "processed_at_utc":
        if not _ISO_UTC_RE.match(clean):
            raise DeidExportError("h5_disallowed_attribute")
        return clean
    if key == "context":
        if clean not in ALLOWED_H5_CONTEXTS:
            raise DeidExportError("h5_disallowed_attribute")
        return clean
    if key == "chrom":
        return normalize_chrom(clean)
    if check_identifier_code(clean) is not None and not _SAFE_ATTR_TOKEN_RE.match(clean):
        raise DeidExportError("h5_disallowed_attribute")
    if not _SAFE_ATTR_TOKEN_RE.match(clean):
        raise DeidExportError("h5_disallowed_attribute")
    return clean


def sanitize_h5_file(
    input_path: Path,
    output_path: Path,
    *,
    reject_unknown_attrs: bool = False,
    cpg_policy: Optional[CpgMatrixPolicy] = None,
    chrom: Optional[str] = None,
) -> Tuple[str, Optional[CpgMatrixPolicyResult]]:
    """Sanitize an HDF5 file to closed O8 dataset/attribute allow-lists (and optional O15 policy).

    Returns ``(output_sha256, cpg_policy_result)``.
    """
    in_path = Path(input_path)
    out_path = Path(output_path)
    if not in_path.is_file():
        raise DeidExportError("h5_unparseable")

    cleaned_attrs: dict[str, str] = {}
    try:
        with h5py.File(in_path, "r") as src:
            for k, v in src.attrs.items():
                ks = str(k)
                if ks in ALLOWED_H5_ATTRS:
                    cleaned_attrs[ks] = _validate_h5_attr(ks, v)
                elif reject_unknown_attrs:
                    raise DeidExportError("h5_disallowed_attribute")

            if cpg_policy is not None:
                # Apply O15 SNP policy directly (writes only allow-listed datasets & attrs).
                pass
            else:
                datasets: dict[str, np.ndarray] = {}

                def _visit(name: str, obj: Any) -> None:
                    if isinstance(obj, h5py.Dataset):
                        if name not in ALLOWED_H5_DATASETS:
                            raise DeidExportError("h5_disallowed_dataset")
                        arr = np.asarray(obj[...])
                        if not np.issubdtype(arr.dtype, np.number) and arr.dtype != np.bool_:
                            raise DeidExportError("h5_disallowed_dataset")
                        datasets[name] = arr

                src.visititems(_visit)
                if not datasets:
                    raise DeidExportError("h5_unparseable")
    except DeidExportError:
        raise
    except Exception as exc:
        raise DeidExportError("h5_unparseable") from exc

    if cpg_policy is not None:
        res = cpg_policy.apply_to_h5_file(
            in_path,
            out_path,
            chrom=chrom or cleaned_attrs.get("chrom"),
            extra_allowed_attrs={
                k: v
                for k, v in cleaned_attrs.items()
                if k in {"context"}
            },
        )
        assert res.output_sha256 is not None
        return res.output_sha256, res

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(out_path.suffix + ".tmp")
    try:
        with h5py.File(tmp, "w") as dst:
            dst.attrs["format_version"] = cleaned_attrs.get("format_version", "1.0")
            for k, v in cleaned_attrs.items():
                dst.attrs[k] = v
            if "processed_at_utc" not in dst.attrs:
                dst.attrs["processed_at_utc"] = (
                    datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                )
            for ds_name, arr in datasets.items():
                dst.create_dataset(ds_name, data=arr)
        tmp.replace(out_path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise

    return sha256_file(out_path), None


# ---------------------------------------------------------------------------
# ExportBatch, IntakeBatch, and read-only GateRecord ledger (O8)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ExportedArtifact:
    """One prepared artifact inside an ExportBatch (UUID key + SHA-256 only; no original name)."""

    object_key: str
    file_kind: str
    plaintext_sha256: str
    provider_metadata: Mapping[str, str]
    output_path: Path
    ciphertext_sha256: Optional[str] = None
    parse_ok: bool = True
    cpg_policy_version: Optional[str] = None


@dataclass(frozen=True)
class Tier1NameMapEntry:
    """Tier-1-only mapping from original filename to UUID key (NEVER sent to Omics)."""

    original_filename: str
    object_key: str
    file_kind: str
    plaintext_sha256: str


@dataclass(frozen=True)
class ExportBatch:
    """Meta ``omics/ExportBatch`` prepared for export to Tier 2 storage."""

    batch_id: str
    study_id: int
    study_code: str
    determination_id: Optional[int]
    artifacts: Tuple[ExportedArtifact, ...]
    created_at_utc: str


@dataclass(frozen=True)
class GateRecord:
    """Immutable read-only ``omics/GateRecord`` ledger entry (no original filenames)."""

    record_id: str
    batch_kind: Literal["export", "intake"]
    batch_id: str
    study_id: int
    study_code: str
    determination_id: Optional[int]
    object_key: Optional[str]
    file_kind: str
    plaintext_sha256: Optional[str]
    ciphertext_sha256: Optional[str]
    decision: Literal["admitted", "refused"]
    reason_code: str
    recorded_at_utc: str


@dataclass(frozen=True)
class IntakeBatch:
    """Meta ``omics/IntakeBatch`` outcome from ``admit_intake_batch``."""

    batch_id: str
    study_id: int
    study_code: str
    admitted: bool
    status: Literal["admitted", "refused"]
    reason_code: str
    gate_records: Tuple[GateRecord, ...]
    admitted_at_utc: str


@dataclass
class GateLedger:
    """Append-only in-memory / JSONL GateRecord ledger mirror for local/CLI/worker checks."""

    _records: List[GateRecord] = field(default_factory=list)

    def append(self, record: GateRecord) -> GateRecord:
        if record.object_key is not None:
            validate_storage_object_key(record.object_key)
        self._records.append(record)
        return record

    @property
    def records(self) -> Tuple[GateRecord, ...]:
        return tuple(self._records)

    def has_admitted_record(self, object_key: str) -> bool:
        return any(
            r.object_key == object_key and r.decision == "admitted"
            for r in self._records
        )


def assert_object_admitted(object_key: str, ledger: GateLedger) -> str:
    """Refuse a worker task claim for any storage object lacking an admitted GateRecord (O8)."""
    try:
        validated = validate_storage_object_key(object_key)
    except CodedIdValidationError as exc:
        raise DeidExportError("invalid_uuid_object_key") from exc
    if not ledger.has_admitted_record(validated):
        raise DeidExportError("gate_record_missing")
    return validated


def prepare_export_batch(
    *,
    study_id: int,
    study_code: str,
    output_dir: Path,
    determination: Optional[DeidentificationDetermination],
    fastq_files: Sequence[Path] = (),
    fastq_pairs: Sequence[Tuple[Path, Path]] = (),
    qc_json_files: Sequence[Path] = (),
    h5_files: Sequence[Path] = (),
    cpg_policy: Optional[CpgMatrixPolicy] = None,
    format_version: str = "1.0",
) -> Tuple[ExportBatch, Tuple[Tier1NameMapEntry, ...]]:
    """Prepare a de-identified export batch with UUID v4 names and cleaned contents.

    Returns ``(export_batch, tier1_name_map)``. Callers in Tier 1 persist ``tier1_name_map``
    locally and NEVER upload or transmit it to Omics.
    """
    clean_study = validate_study_code(study_code)
    out_root = Path(output_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    artifacts: List[ExportedArtifact] = []
    tier1_map: List[Tier1NameMapEntry] = []

    for fq in fastq_files:
        fq_path = Path(fq)
        if infer_file_kind(fq_path) != "fastq":
            raise DeidExportError("file_kind_not_exportable")
        assert_file_kind_exportable("fastq", determination=determination)
        ext = "fastq.gz" if fq_path.suffix.lower() == ".gz" else "fastq"
        _, key = generate_uuid_object_key(clean_study, "fastq", kind_ext=ext)
        dest = out_root / key
        _, sha = rewrite_fastq_file(fq_path, dest)
        artifacts.append(
            ExportedArtifact(
                object_key=key,
                file_kind="fastq",
                plaintext_sha256=sha,
                provider_metadata=build_provider_object_metadata(sha, format_version=format_version),
                output_path=dest,
            )
        )
        tier1_map.append(Tier1NameMapEntry(fq_path.name, key, "fastq", sha))

    for r1, r2 in fastq_pairs:
        r1_path, r2_path = Path(r1), Path(r2)
        if infer_file_kind(r1_path) != "fastq" or infer_file_kind(r2_path) != "fastq":
            raise DeidExportError("file_kind_not_exportable")
        assert_file_kind_exportable("fastq", determination=determination)
        ext1 = "fastq.gz" if r1_path.suffix.lower() == ".gz" else "fastq"
        ext2 = "fastq.gz" if r2_path.suffix.lower() == ".gz" else "fastq"
        _, key1 = generate_uuid_object_key(clean_study, "fastq", kind_ext=ext1)
        _, key2 = generate_uuid_object_key(clean_study, "fastq", kind_ext=ext2)
        dest1, dest2 = out_root / key1, out_root / key2
        _, sha1, sha2 = rewrite_fastq_pair(r1_path, r2_path, dest1, dest2)
        for src_p, key, sha, dest_p in (
            (r1_path, key1, sha1, dest1),
            (r2_path, key2, sha2, dest2),
        ):
            artifacts.append(
                ExportedArtifact(
                    object_key=key,
                    file_kind="fastq",
                    plaintext_sha256=sha,
                    provider_metadata=build_provider_object_metadata(sha, format_version=format_version),
                    output_path=dest_p,
                )
            )
            tier1_map.append(Tier1NameMapEntry(src_p.name, key, "fastq", sha))

    for qc_p in qc_json_files:
        qc_path = Path(qc_p)
        assert_file_kind_exportable("qc_json", determination=determination)
        _, key = generate_uuid_object_key(clean_study, "qc_json")
        dest = out_root / key
        _, sha = sanitize_qc_json_file(qc_path, dest, reject_unknown_keys=False)
        artifacts.append(
            ExportedArtifact(
                object_key=key,
                file_kind="qc_json",
                plaintext_sha256=sha,
                provider_metadata=build_provider_object_metadata(sha, format_version=format_version),
                output_path=dest,
            )
        )
        tier1_map.append(Tier1NameMapEntry(qc_path.name, key, "qc_json", sha))

    for h5_p in h5_files:
        h5_path = Path(h5_p)
        kind = "matrix" if cpg_policy is not None else "h5"
        assert_file_kind_exportable(kind, determination=determination)
        _, key = generate_uuid_object_key(clean_study, kind)
        dest = out_root / key
        sha, pol_res = sanitize_h5_file(h5_path, dest, cpg_policy=cpg_policy)
        artifacts.append(
            ExportedArtifact(
                object_key=key,
                file_kind=kind,
                plaintext_sha256=sha,
                provider_metadata=build_provider_object_metadata(sha, format_version=format_version),
                output_path=dest,
                cpg_policy_version=pol_res.policy_version if pol_res is not None else None,
            )
        )
        tier1_map.append(Tier1NameMapEntry(h5_path.name, key, kind, sha))

    batch = ExportBatch(
        batch_id=str(uuid.uuid4()),
        study_id=study_id,
        study_code=clean_study,
        determination_id=determination.determination_id if determination is not None else None,
        artifacts=tuple(artifacts),
        created_at_utc=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    )
    return batch, tuple(tier1_map)


def admit_intake_batch(
    *,
    study_id: int,
    study_code: str,
    artifacts: Sequence[ExportedArtifact],
    active_dua: bool,
    determination: Optional[DeidentificationDetermination],
    ledger: GateLedger,
    now_utc: Optional[datetime] = None,
) -> IntakeBatch:
    """``omics/IntakeBatch.Admit``: admit only when DUA, determination, keys, hashes, and parsing pass."""
    clean_study = validate_study_code(study_code)
    batch_id = str(uuid.uuid4())
    now = now_utc if now_utc is not None else datetime.now(timezone.utc)
    now_iso = now.isoformat().replace("+00:00", "Z")

    def _refuse(reason: str, file_kind: str = "manifest") -> IntakeBatch:
        safe_kind = file_kind if file_kind in FILE_KIND_CATALOG else "manifest"
        rec = ledger.append(
            GateRecord(
                record_id=str(uuid.uuid4()),
                batch_kind="intake",
                batch_id=batch_id,
                study_id=study_id,
                study_code=clean_study,
                determination_id=determination.determination_id if determination is not None else None,
                object_key=None,
                file_kind=safe_kind,
                plaintext_sha256=None,
                ciphertext_sha256=None,
                decision="refused",
                reason_code=reason,
                recorded_at_utc=now_iso,
            )
        )
        return IntakeBatch(
            batch_id=batch_id,
            study_id=study_id,
            study_code=clean_study,
            admitted=False,
            status="refused",
            reason_code=reason,
            gate_records=(rec,),
            admitted_at_utc=now_iso,
        )

    if not artifacts:
        return _refuse("batch_empty")

    if not active_dua:
        return _refuse("dua_missing_or_inactive")

    # Validate every artifact before admitting any (whole-batch gate).
    for art in artifacts:
        if not art.parse_ok:
            return _refuse("file_unparseable", art.file_kind)
        if not is_valid_storage_object_key(art.object_key) or art.object_key.split("/", 1)[0] != clean_study:
            return _refuse("invalid_uuid_object_key", art.file_kind)
        if not _SHA256_RE.match(art.plaintext_sha256.lower()):
            return _refuse("invalid_sha256", art.file_kind)
        if art.ciphertext_sha256 is not None and not _SHA256_RE.match(art.ciphertext_sha256.lower()):
            return _refuse("invalid_sha256", art.file_kind)
        try:
            assert_file_kind_exportable(art.file_kind, determination=determination, now_utc=now)
        except DeidExportError as exc:
            return _refuse(exc.reason_code, art.file_kind)
        # Provider metadata must contain ONLY content-sha256 and format-version.
        if set(art.provider_metadata.keys()) != {"content-sha256", "format-version"}:
            return _refuse("provider_metadata_disallowed", art.file_kind)
        if art.output_path.is_file():
            actual_sha = sha256_file(art.output_path)
            if art.ciphertext_sha256 is not None:
                # S4 client-side encrypted artifact: verify ciphertext digest & framing magic.
                if actual_sha != art.ciphertext_sha256.lower():
                    return _refuse("sha256_mismatch", art.file_kind)
                with art.output_path.open("rb") as fh:
                    if fh.read(8) != b"GLTHENC1":
                        return _refuse("ciphertext_header_invalid", art.file_kind)
            else:
                if actual_sha != art.plaintext_sha256.lower():
                    return _refuse("sha256_mismatch", art.file_kind)
                # Re-verify parseability of QC JSON / H5 / FASTQ on intake.
                try:
                    if art.file_kind == "qc_json":
                        raw = json.loads(art.output_path.read_text(encoding="utf-8"))
                        sanitize_qc_json(raw, reject_unknown_keys=True)
                    elif art.file_kind in {"h5", "matrix"}:
                        with h5py.File(art.output_path, "r") as fh:
                            for k in fh.attrs.keys():
                                if str(k) not in ALLOWED_H5_ATTRS:
                                    return _refuse("h5_disallowed_attribute", art.file_kind)
                    elif art.file_kind == "fastq":
                        seen = 0
                        for _ in _iter_fastq_records(art.output_path):
                            seen += 1
                            break
                        if seen == 0:
                            return _refuse("file_unparseable", art.file_kind)
                except DeidExportError as exc:
                    return _refuse(exc.reason_code, art.file_kind)
                except Exception:
                    return _refuse("file_unparseable", art.file_kind)

    created_records: List[GateRecord] = []
    for art in artifacts:
        rec = ledger.append(
            GateRecord(
                record_id=str(uuid.uuid4()),
                batch_kind="intake",
                batch_id=batch_id,
                study_id=study_id,
                study_code=clean_study,
                determination_id=determination.determination_id if determination is not None else None,
                object_key=art.object_key,
                file_kind=art.file_kind,
                plaintext_sha256=art.plaintext_sha256.lower(),
                ciphertext_sha256=art.ciphertext_sha256.lower() if art.ciphertext_sha256 else None,
                decision="admitted",
                reason_code="ok",
                recorded_at_utc=now_iso,
            )
        )
        created_records.append(rec)

    return IntakeBatch(
        batch_id=batch_id,
        study_id=study_id,
        study_code=clean_study,
        admitted=True,
        status="admitted",
        reason_code="ok",
        gate_records=tuple(created_records),
        admitted_at_utc=now_iso,
    )


def _load_determination_json(path: Path) -> DeidentificationDetermination:
    doc = json.loads(path.read_text(encoding="utf-8"))
    return DeidentificationDetermination(
        determination_id=int(doc["determination_id"]),
        study_id=int(doc["study_id"]),
        basis=doc["basis"],
        covered_file_kinds=tuple(doc["covered_file_kinds"]),
        conditions=str(doc["conditions"]),
        determined_at_utc=datetime.fromisoformat(str(doc["determined_at_utc"]).replace("Z", "+00:00")),
        review_due_at_utc=datetime.fromisoformat(str(doc["review_due_at_utc"]).replace("Z", "+00:00")),
        document_sha256=str(doc["document_sha256"]),
        status=doc.get("status", "active"),
        snp_policy_mode=str(doc.get("snp_policy_mode", "mask")),
        snp_reference_version=doc.get("snp_reference_version"),
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Partner-run CLI for O8 de-identification export."""
    parser = argparse.ArgumentParser(
        prog="goliath-deid-export",
        description="Prepare de-identified UUID-named FASTQ, QC JSON, and H5 export batches (HIPAA O8).",
    )
    parser.add_argument("--study-id", type=int, required=True)
    parser.add_argument("--study-code", required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument(
        "--tier1-map-out",
        type=Path,
        default=None,
        help="Partner-local Tier-1 file path for the original-name -> UUID map (must be outside --output-dir).",
    )
    parser.add_argument("--determination-json", type=Path, default=None)
    parser.add_argument("--fastq", type=Path, action="append", default=[])
    parser.add_argument("--fastq-pair", nargs=2, type=Path, action="append", default=[])
    parser.add_argument("--qc-json", type=Path, action="append", default=[])
    parser.add_argument("--h5", type=Path, action="append", default=[])
    parser.add_argument("--active-dua", action="store_true", default=False)
    args = parser.parse_args(argv)

    out_dir = args.output_dir.resolve()
    if args.tier1_map_out is not None:
        map_path = args.tier1_map_out.resolve()
        if out_dir == map_path or out_dir in map_path.parents:
            print("error:tier1_map_must_stay_outside_export_dir", file=sys.stderr)
            return 2

    det = _load_determination_json(args.determination_json) if args.determination_json else None
    batch, tier1_map = prepare_export_batch(
        study_id=args.study_id,
        study_code=args.study_code,
        output_dir=out_dir,
        determination=det,
        fastq_files=args.fastq,
        fastq_pairs=[(p[0], p[1]) for p in args.fastq_pair],
        qc_json_files=args.qc_json,
        h5_files=args.h5,
    )
    ledger = GateLedger()
    intake = admit_intake_batch(
        study_id=args.study_id,
        study_code=args.study_code,
        artifacts=batch.artifacts,
        active_dua=args.active_dua,
        determination=det,
        ledger=ledger,
    )

    if args.tier1_map_out is not None:
        args.tier1_map_out.parent.mkdir(parents=True, exist_ok=True)
        args.tier1_map_out.write_text(
            json.dumps(
                [
                    {
                        "original_filename": e.original_filename,
                        "object_key": e.object_key,
                        "file_kind": e.file_kind,
                        "plaintext_sha256": e.plaintext_sha256,
                    }
                    for e in tier1_map
                ],
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

    summary = {
        "batch_id": batch.batch_id,
        "study_id": batch.study_id,
        "study_code": batch.study_code,
        "admitted": intake.admitted,
        "reason_code": intake.reason_code,
        "gate_records": [
            {
                "record_id": r.record_id,
                "object_key": r.object_key,
                "file_kind": r.file_kind,
                "plaintext_sha256": r.plaintext_sha256,
                "decision": r.decision,
                "reason_code": r.reason_code,
                "recorded_at_utc": r.recorded_at_utc,
            }
            for r in intake.gate_records
        ],
    }
    print(json.dumps(summary, indent=2))
    return 0 if intake.admitted else 1


if __name__ == "__main__":
    raise SystemExit(main())
