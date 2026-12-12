"""SNP-overlapping CpG matrix de-identification policy (HIPAA O15).

Per-CpG matrices entering the results tier can carry limited genotype information
at CpGs overlapping common SNPs. ``CpgMatrixPolicy`` loads a versioned common-variant
reference asset per genome build, refuses per-CpG matrices for studies that do not
require them, masks or flags overlapping CpGs per the study's determination policy,
and records the applied policy version alongside every stored matrix.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import FrozenSet, Literal, Mapping, Optional, Tuple

import h5py
import numpy as np

GenomeBuild = Literal["GRCh38", "GRCh37", "T2T-CHM13"]
SnpAction = Literal["mask", "flag", "refuse"]

VALID_GENOME_BUILDS: FrozenSet[str] = frozenset({"GRCh38", "GRCh37", "T2T-CHM13"})
VALID_SNP_ACTIONS: FrozenSet[str] = frozenset({"mask", "flag", "refuse"})

_ASSETS_DIR = Path(__file__).resolve().parent / "reference_assets" / "common_snp_cpgs"


class CpgMatrixPolicyError(ValueError):
    """Raised when a per-CpG matrix violates O15 policy (closed reason code only)."""

    def __init__(self, reason_code: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"cpg_matrix_policy_refused:{reason_code}")


def normalize_chrom(chrom: str) -> str:
    """Normalize chromosome name (e.g. ``1`` -> ``chr1``, ``chr21`` -> ``chr21``)."""
    clean = str(chrom).strip()
    if not clean:
        raise CpgMatrixPolicyError("invalid_chromosome")
    if clean.lower().startswith("chr"):
        return "chr" + clean[3:]
    return "chr" + clean


@dataclass(frozen=True)
class CommonVariantReference:
    """Versioned common-SNP CpG overlap reference asset for one genome build."""

    genome_build: str
    reference_version: str
    loci: FrozenSet[Tuple[str, int]]
    asset_sha256: str
    synthetic: bool = True

    def contains(self, chrom: str, pos: int) -> bool:
        return (normalize_chrom(chrom), int(pos)) in self.loci


def load_common_variant_reference(
    genome_build: str,
    *,
    asset_path: Optional[Path] = None,
) -> CommonVariantReference:
    """Load the versioned common-SNP CpG reference asset for ``genome_build``."""
    if genome_build not in VALID_GENOME_BUILDS:
        raise CpgMatrixPolicyError("unsupported_genome_build")
    path = asset_path if asset_path is not None else _ASSETS_DIR / f"{genome_build}.v1.json"
    if not path.is_file():
        raise CpgMatrixPolicyError("snp_reference_asset_missing")
    raw_bytes = path.read_bytes()
    doc = json.loads(raw_bytes.decode("utf-8"))
    if doc.get("genome_build") != genome_build:
        raise CpgMatrixPolicyError("snp_reference_genome_build_mismatch")
    loci: set[Tuple[str, int]] = set()
    for entry in doc.get("loci", []):
        loci.add((normalize_chrom(str(entry["chrom"])), int(entry["pos"])))
    return CommonVariantReference(
        genome_build=genome_build,
        reference_version=str(doc["reference_version"]),
        loci=frozenset(loci),
        asset_sha256=hashlib.sha256(raw_bytes).hexdigest(),
        synthetic=bool(doc.get("synthetic", False)),
    )


@dataclass(frozen=True)
class CpgMatrixPolicyResult:
    """Outcome of applying ``CpgMatrixPolicy.apply`` to a per-CpG dataset."""

    genome_build: str
    policy_version: str
    reference_version: str
    snp_action: str
    total_cpgs: int
    snp_overlapping_cpgs: int
    masked_cpgs: int
    flagged_cpgs: int
    positions: np.ndarray
    mC: np.ndarray
    uC: np.ndarray
    snp_flag: np.ndarray
    beta: Optional[np.ndarray] = None
    output_sha256: Optional[str] = None
    applied_at_utc: str = ""

    def to_metadata(self) -> dict[str, object]:
        return {
            "genome_build": self.genome_build,
            "cpg_policy_version": self.policy_version,
            "snp_reference_version": self.reference_version,
            "snp_action": self.snp_action,
            "total_cpgs": self.total_cpgs,
            "snp_overlapping_cpgs": self.snp_overlapping_cpgs,
            "masked_cpgs": self.masked_cpgs,
            "flagged_cpgs": self.flagged_cpgs,
            "applied_at_utc": self.applied_at_utc,
        }


@dataclass(frozen=True)
class CpgMatrixPolicy:
    """Python implementation of Meta class ``omics/CpgMatrixPolicy`` with ``apply``."""

    study_id: int
    genome_build: GenomeBuild = "GRCh38"
    allow_per_cpg_matrix: bool = False
    snp_action: SnpAction = "mask"
    policy_version: str = "cpg-policy-v1"
    reference: Optional[CommonVariantReference] = None

    def _resolve_reference(self) -> CommonVariantReference:
        if self.reference is not None:
            if self.reference.genome_build != self.genome_build:
                raise CpgMatrixPolicyError("snp_reference_genome_build_mismatch")
            return self.reference
        return load_common_variant_reference(self.genome_build)

    def assert_allowed(self) -> None:
        if self.genome_build not in VALID_GENOME_BUILDS:
            raise CpgMatrixPolicyError("unsupported_genome_build")
        if self.snp_action not in VALID_SNP_ACTIONS:
            raise CpgMatrixPolicyError("invalid_snp_action")
        if not self.allow_per_cpg_matrix or self.snp_action == "refuse":
            raise CpgMatrixPolicyError("per_cpg_matrix_not_allowed_for_study")

    def apply(
        self,
        *,
        chrom: str,
        positions: np.ndarray,
        mC: np.ndarray,
        uC: np.ndarray,
        beta: Optional[np.ndarray] = None,
    ) -> CpgMatrixPolicyResult:
        """Apply SNP-overlap masking or flagging per determination policy (O15)."""
        self.assert_allowed()
        ref = self._resolve_reference()
        norm_chrom = normalize_chrom(chrom)

        pos_arr = np.asarray(positions, dtype=np.uint32).copy()
        mc_arr = np.asarray(mC, dtype=np.uint32).copy()
        uc_arr = np.asarray(uC, dtype=np.uint32).copy()
        beta_arr = np.asarray(beta, dtype=np.float64).copy() if beta is not None else None

        if len(pos_arr) != len(mc_arr) or len(pos_arr) != len(uc_arr):
            raise CpgMatrixPolicyError("cpg_array_length_mismatch")
        if beta_arr is not None and len(beta_arr) != len(pos_arr):
            raise CpgMatrixPolicyError("cpg_array_length_mismatch")

        overlap_mask = np.array(
            [(norm_chrom, int(p)) in ref.loci for p in pos_arr],
            dtype=bool,
        )
        snp_flag = overlap_mask.astype(np.uint8)
        overlap_count = int(np.sum(overlap_mask))
        masked_count = 0
        flagged_count = 0

        if self.snp_action == "mask":
            mc_arr[overlap_mask] = 0
            uc_arr[overlap_mask] = 0
            if beta_arr is not None:
                beta_arr[overlap_mask] = np.nan
            masked_count = overlap_count
        elif self.snp_action == "flag":
            flagged_count = overlap_count

        return CpgMatrixPolicyResult(
            genome_build=self.genome_build,
            policy_version=self.policy_version,
            reference_version=ref.reference_version,
            snp_action=self.snp_action,
            total_cpgs=int(len(pos_arr)),
            snp_overlapping_cpgs=overlap_count,
            masked_cpgs=masked_count,
            flagged_cpgs=flagged_count,
            positions=pos_arr,
            mC=mc_arr,
            uC=uc_arr,
            snp_flag=snp_flag,
            beta=beta_arr,
            applied_at_utc=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        )

    def apply_to_h5_file(
        self,
        input_path: Path,
        output_path: Path,
        *,
        chrom: Optional[str] = None,
        extra_allowed_attrs: Optional[Mapping[str, str]] = None,
    ) -> CpgMatrixPolicyResult:
        """Apply O15 policy to a methylation HDF5 file and record policy version attributes."""
        self.assert_allowed()
        in_path = Path(input_path)
        out_path = Path(output_path)
        if not in_path.is_file():
            raise CpgMatrixPolicyError("input_h5_missing")

        try:
            with h5py.File(in_path, "r") as src:
                grp = src["methylation_data"] if "methylation_data" in src else src
                if not isinstance(grp, h5py.Group):
                    raise CpgMatrixPolicyError("invalid_h5_structure")
                pos_key = "pos" if "pos" in grp else ("positions" if "positions" in grp else None)
                if pos_key is None or "mC" not in grp or "uC" not in grp:
                    raise CpgMatrixPolicyError("invalid_h5_structure")
                positions = np.asarray(grp[pos_key][...], dtype=np.uint32)
                mc = np.asarray(grp["mC"][...], dtype=np.uint32)
                uc = np.asarray(grp["uC"][...], dtype=np.uint32)
                tnc = np.asarray(grp["tnc"][...], dtype=np.uint8) if "tnc" in grp else np.zeros(len(positions), dtype=np.uint8)
                beta = np.asarray(grp["beta"][...], dtype=np.float64) if "beta" in grp else None
                detected_chrom = chrom or str(src.attrs.get("chrom") or "").strip()
        except CpgMatrixPolicyError:
            raise
        except Exception as exc:
            raise CpgMatrixPolicyError("h5_unparseable") from exc

        if not detected_chrom:
            # Infer chromosome from filename like "1-CG.h5" or "chr1-CG.h5" if present.
            stem = in_path.stem
            detected_chrom = stem.split("-", 1)[0] if "-" in stem else "chr1"

        res = self.apply(chrom=detected_chrom, positions=positions, mC=mc, uC=uc, beta=beta)

        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = out_path.with_suffix(out_path.suffix + ".tmp")
        with h5py.File(tmp, "w") as dst:
            dst.attrs["format_version"] = "1.0"
            dst.attrs["genome_build"] = res.genome_build
            dst.attrs["chrom"] = normalize_chrom(detected_chrom)
            dst.attrs["cpg_policy_version"] = res.policy_version
            dst.attrs["snp_reference_version"] = res.reference_version
            dst.attrs["snp_action"] = res.snp_action
            dst.attrs["processed_at_utc"] = res.applied_at_utc
            if extra_allowed_attrs:
                for k, v in extra_allowed_attrs.items():
                    dst.attrs[k] = v

            g = dst.create_group("methylation_data")
            g.create_dataset("pos", data=res.positions)
            g.create_dataset("mC", data=res.mC)
            g.create_dataset("uC", data=res.uC)
            g.create_dataset("tnc", data=tnc)
            g.create_dataset("snp_flag", data=res.snp_flag)
            if res.beta is not None:
                g.create_dataset("beta", data=res.beta)

        tmp.replace(out_path)
        sha256_hex = hashlib.sha256(out_path.read_bytes()).hexdigest()
        return CpgMatrixPolicyResult(
            genome_build=res.genome_build,
            policy_version=res.policy_version,
            reference_version=res.reference_version,
            snp_action=res.snp_action,
            total_cpgs=res.total_cpgs,
            snp_overlapping_cpgs=res.snp_overlapping_cpgs,
            masked_cpgs=res.masked_cpgs,
            flagged_cpgs=res.flagged_cpgs,
            positions=res.positions,
            mC=res.mC,
            uC=res.uC,
            snp_flag=res.snp_flag,
            beta=res.beta,
            output_sha256=sha256_hex,
            applied_at_utc=res.applied_at_utc,
        )
