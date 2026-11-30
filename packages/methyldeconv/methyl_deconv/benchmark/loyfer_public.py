"""Fetch and parse Loyfer/UXM public supplemental atlas tables (no data in git)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, cast

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
CHECKSUM_PATH = DATA_DIR / "loyfer_public_checksums.json"
BUILT_MANIFEST_IMMUNE = DATA_DIR / "loyfer_built_atlas_immune_v1.manifest.json"
BUILT_MANIFEST_PLASMA = DATA_DIR / "loyfer_built_atlas_plasma_v1.manifest.json"
BUILT_MANIFEST_PATH = BUILT_MANIFEST_IMMUNE
REFERENCE_FIXTURE = (
    Path(__file__).resolve().parents[4]
    / "workflow_engine"
    / "domain"
    / "fixtures"
    / "reference_assets"
    / "loyfer-wgbs-atlas-immune-v1.json"
)

def _atlas_int_field(row: Dict[str, str], *keys: str) -> int:
    for key in keys:
        val = row.get(key)
        if val not in (None, ""):
            return int(val)
    raise ValueError(f"atlas row missing integer field among {keys!r}")


META_COLS = frozenset(
    {
        "chr",
        "start",
        "end",
        "startCpG",
        "endCpG",
        "target",
        "name",
        "direction",
    }
)

BLOOD_IMMUNE_TYPES = (
    "Blood-T",
    "Blood-NK",
    "Blood-B",
    "Blood-Mono+Macro",
    "Blood-Granul",
    "Eryth-prog",
)

PLASMA_CFDA_TYPES = (
    "Blood-Granul",
    "Blood-Mono+Macro",
    "Blood-T",
    "Blood-B",
    "Blood-NK",
    "Eryth-prog",
    "Megakaryocytes",
    "Liver-Hep",
    "Endothel",
    "Lung-Ep-Alveo",
    "Colon-Ep",
    "Pancreas-Alpha",
)


@dataclass(frozen=True)
class LoyferAsset:
    name: str
    url: str
    sha256: str


def load_asset_manifest(path: Optional[Path] = None) -> Tuple[Dict[str, Any], List[LoyferAsset]]:
    p = path or CHECKSUM_PATH
    raw: Dict[str, Any] = json.loads(p.read_text(encoding="utf-8"))
    assets = [
        LoyferAsset(name=str(a["name"]), url=str(a["url"]), sha256=str(a["sha256"]).lower())
        for a in raw.get("assets") or []
    ]
    return raw, assets


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch_asset(asset: LoyferAsset, dest: Path, *, timeout: int = 120) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(asset.url, headers={"User-Agent": "GoliathOmics-methyldeconv-benchmark/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp, dest.open("wb") as out:
        out.write(resp.read())
    got = sha256_file(dest)
    if got.lower() != asset.sha256.lower():
        dest.unlink(missing_ok=True)
        raise ValueError(f"Checksum mismatch for {asset.name}: expected {asset.sha256}, got {got}")
    return dest


def fetch_all(dest_dir: Path) -> Dict[str, Path]:
    _, assets = load_asset_manifest()
    out: Dict[str, Path] = {}
    for a in assets:
        suffix = ".tsv"
        path = dest_dir / f"{a.name}{suffix}"
        if path.is_file() and sha256_file(path).lower() == a.sha256.lower():
            out[a.name] = path
            continue
        out[a.name] = fetch_asset(a, path)
    return out


def parse_atlas_u25_tsv(path: Path, *, cell_types: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """Parse Atlas.U25.l4.*.full.tsv into operator atlas JSON."""
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines:
        raise ValueError(f"Empty atlas: {path}")
    header = lines[0].split("\t")
    ct_cols = [h for h in header if h not in META_COLS]
    if cell_types is not None:
        ct_cols = [c for c in ct_cols if c in set(cell_types)]
    markers: List[Dict[str, Any]] = []
    for line in lines[1:]:
        if not line.strip():
            continue
        parts = line.split("\t")
        row = dict(zip(header, parts))
        pol = str(row.get("direction") or "U").strip().upper()
        chrom = str(row["chr"]).replace("chr", "")
        cpg_index = _atlas_int_field(row, "startCpG", "start")
        genomic_pos = _atlas_int_field(row, "start", "startCpG")
        signals = {}
        for ct in ct_cols:
            raw_val = row.get(ct, "")
            if raw_val in ("", "NA", "nan", "NaN"):
                signals[ct] = float("nan")
            else:
                signals[ct] = float(raw_val)
        mid = str(row.get("name") or f"{chrom}:{genomic_pos}")
        markers.append(
            {
                "marker_id": mid,
                "chrom": chrom,
                "pos": genomic_pos,
                "cpg_index": cpg_index,
                "context": "CG",
                "polarity": pol,
                "signals": signals,
            }
        )
        # Complementary M proxy for UXM (methylated-fragment fraction from U-atlas complement).
        if pol == "U":
            markers.append(
                {
                    "marker_id": f"{mid}_M",
                    "chrom": chrom,
                    "pos": genomic_pos,
                    "cpg_index": cpg_index,
                    "context": "CG",
                    "polarity": "M",
                    "signals": {ct: float(1.0 - signals[ct]) for ct in ct_cols},
                }
            )
    return {
        "citation": "Loyfer et al., Nature 2023 (UXM supplemental Atlas.U25)",
        "genome_build": "hg38",
        "coordinate_convention": "1-based",
        "source_package": "nloyfer/UXM_deconv supplemental",
        "cell_types": list(ct_cols),
        "markers": markers,
    }


def immune_subset_cell_types() -> Tuple[str, ...]:
    return BLOOD_IMMUNE_TYPES


def plasma_cfdna_subset_cell_types() -> Tuple[str, ...]:
    return PLASMA_CFDA_TYPES


def write_operator_atlas_json(atlas: Dict[str, Any], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(atlas, indent=2), encoding="utf-8")
    return path


def work_root() -> Path:
    root = os.environ.get("METHYL_WORK_ROOT") or os.environ.get("WORK_ROOT") or "/work"
    return Path(root)


def provisioned_atlas_dir(subset: str = "immune") -> Path:
    manifest = load_built_manifest(_manifest_path_for_subset(subset))
    template = str(manifest.get("provisioned_dest_root") or "")
    return Path(template.replace("{work_root}", str(work_root())))


@dataclass(frozen=True)
class ResolvedLoyferAtlas:
    root: Path
    operator_atlas: Path
    uxm_basis: Path
    celfie_basis: Path
    source: str  # qnap_provisioned | local_cache | rebuilt_public


def load_built_manifest(path: Optional[Path] = None) -> Dict[str, Any]:
    p = path or BUILT_MANIFEST_PATH
    return cast(Dict[str, Any], json.loads(p.read_text(encoding="utf-8")))


def load_reference_fixture() -> Dict[str, Any]:
    if not REFERENCE_FIXTURE.is_file():
        return {}
    return cast(Dict[str, Any], json.loads(REFERENCE_FIXTURE.read_text(encoding="utf-8")))


def verify_built_atlas_dir(root: Path, *, manifest: Optional[Dict[str, Any]] = None) -> bool:
    manifest = manifest or load_built_manifest()
    files = manifest.get("files") or {}
    manifest_name = str(manifest.get("manifest_filename") or BUILT_MANIFEST_IMMUNE.name)
    manifest_on_disk = root / manifest_name
    if not manifest_on_disk.is_file():
        return False
    for name, spec in files.items():
        path = root / str(name)
        if not path.is_file():
            return False
        want = str(spec.get("sha256") or "").lower()
        if want and sha256_file(path).lower() != want:
            return False
    return True


def _manifest_path_for_subset(subset: str) -> Path:
    if subset == "plasma":
        return BUILT_MANIFEST_PLASMA
    return BUILT_MANIFEST_IMMUNE


def rebuild_built_atlas(
    dest: Path,
    *,
    cache_dir: Optional[Path] = None,
    subset: str = "immune",
) -> ResolvedLoyferAtlas:
    cache = cache_dir or (dest.parent / "source_cache")
    manifest_path = _manifest_path_for_subset(subset)
    manifest = load_built_manifest(manifest_path)
    paths = fetch_all(cache)
    if subset == "immune":
        ctypes: Optional[Sequence[str]] = immune_subset_cell_types()
    elif subset == "plasma":
        ctypes = plasma_cfdna_subset_cell_types()
    else:
        ctypes = None
    atlas = parse_atlas_u25_tsv(paths["atlas_u25_hg38_full"], cell_types=ctypes)
    dest.mkdir(parents=True, exist_ok=True)
    op = dest / "operator_loyfer_atlas.json"
    write_operator_atlas_json(atlas, op)
    from methyl_deconv.scripts.build_loyfer_atlas_basis import build_celfie, build_uxm

    logical_root = str(manifest.get("provisioned_dest_root") or "").replace("{work_root}", "/work")
    logical_op = Path(logical_root) / "operator_loyfer_atlas.json"

    uxm_path = dest / "loyfer_uxm_basis.json"
    celfie_path = dest / "loyfer_celfie_basis.json"
    uxm_path.write_text(json.dumps(build_uxm(atlas, logical_op), indent=2), encoding="utf-8")
    celfie_path.write_text(json.dumps(build_celfie(atlas, logical_op), indent=2), encoding="utf-8")
    shutil.copy2(manifest_path, dest / manifest_path.name)
    if not verify_built_atlas_dir(dest, manifest=manifest):
        raise ValueError(
            "Rebuilt Loyfer atlas bundle failed manifest verification; "
            "update loyfer_built_atlas_immune_v1.manifest.json file checksums."
        )
    return ResolvedLoyferAtlas(
        root=dest,
        operator_atlas=op,
        uxm_basis=uxm_path,
        celfie_basis=celfie_path,
        source="rebuilt_public",
    )


def ensure_loyfer_built_atlas(
    dest: Optional[Path] = None,
    *,
    cache_dir: Optional[Path] = None,
    subset: str = "immune",
) -> ResolvedLoyferAtlas:
    """Resolve built UXM/CelFiE bases: QNAP-provisioned tree, then local dest, else public rebuild."""
    manifest_path = _manifest_path_for_subset(subset)
    manifest = load_built_manifest(manifest_path)
    candidates: List[Tuple[str, Path]] = []
    prov = provisioned_atlas_dir(subset)
    candidates.append(("qnap_provisioned", prov))
    if dest is not None:
        candidates.append(("local_cache", dest))
    else:
        candidates.append(("local_cache", Path.home() / ".cache" / "goliath" / "loyfer_atlas_built"))

    for source, path in candidates:
        if verify_built_atlas_dir(path, manifest=manifest):
            return ResolvedLoyferAtlas(
                root=path,
                operator_atlas=path / "operator_loyfer_atlas.json",
                uxm_basis=path / "loyfer_uxm_basis.json",
                celfie_basis=path / "loyfer_celfie_basis.json",
                source=source,
            )

    fallback = dest or (Path.home() / ".cache" / "goliath" / "loyfer_atlas_built")
    return rebuild_built_atlas(fallback, cache_dir=cache_dir, subset=subset)