"""Salas et al. 2018 FlowSorted.Blood.EPIC artificial mixtures (GSE110554)."""

from __future__ import annotations

import gzip
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Sequence, Tuple, cast

import numpy as np

from methyl_deconv.config import CellDeconvRuntimeParams
from methyl_deconv.core.hitimed import default_hierarchy_basis_path, hitimed_deconvolve, load_hierarchy_basis
from methyl_deconv.core.houseman import default_seed_basis_path, load_seed_basis, houseman_qp

from .metrics import summarize_errors
from .wgbs_beta_io import fetch_file

TRUTH_PATH = Path(__file__).resolve().parents[1] / "data" / "flowsorted_epic_mixture_truth_v1.json"
WELLS_PATH = Path(__file__).resolve().parents[1] / "data" / "gse110554_mix_wells.json"
MANIFEST_PATH = Path(__file__).resolve().parents[1] / "data" / "gse110554_reference_manifest.json"


@dataclass
class EpicRow:
    regime: str
    sample_id: str
    method: str
    n_markers: int
    runtime_sec: float
    metrics: Dict[str, float]


def _load_truth() -> Tuple[List[str], Dict[str, np.ndarray], Dict[str, str]]:
    raw = cast(Dict[str, object], json.loads(TRUTH_PATH.read_text(encoding="utf-8")))
    order = list(cast(List[str], raw["cell_type_order"]))
    by_vid = {
        str(k): np.asarray(v, dtype=np.float64)
        for k, v in (cast(Dict[str, object], raw.get("mixtures_by_vignette_id")) or {}).items()
    }
    title_to_vid = {
        str(k): str(v) for k, v in (cast(Dict[str, object], raw.get("mixtures_by_geo_title")) or {}).items()
    }
    return order, by_vid, title_to_vid


def _column_map(header: Sequence[str]) -> Dict[str, Tuple[int, int]]:
    """Map array_well -> (methyl_col, unmethyl_col)."""
    methyl: Dict[str, int] = {}
    unmethyl: Dict[str, int] = {}
    for i, col in enumerate(header):
        if col.endswith(" Methylated signal"):
            methyl[col.removesuffix(" Methylated signal")] = i
        elif col.endswith(" Unmethylated signal"):
            unmethyl[col.removesuffix(" Unmethylated signal")] = i
    out: Dict[str, Tuple[int, int]] = {}
    for well in set(methyl) | set(unmethyl):
        mi = methyl.get(well)
        ui = unmethyl.get(well)
        if mi is not None and ui is not None:
            out[well] = (mi, ui)
    return out


def _normalize_probe_id(probe_id: str) -> str:
    return probe_id.strip().lower()


def _parse_mix_betas(signals_gz: Path, probe_ids: Sequence[str], wells: Sequence[str]) -> Dict[str, Dict[str, float]]:
    wanted = {_normalize_probe_id(p) for p in probe_ids}
    canon = {_normalize_probe_id(p): str(p) for p in probe_ids}
    out: Dict[str, Dict[str, float]] = {w: {} for w in wells}
    with gzip.open(signals_gz, "rt", encoding="utf-8", errors="replace") as f:
        header = f.readline().rstrip("\n").split("\t")
        colmap = _column_map(header)
        well_cols = {w: colmap[w] for w in wells if w in colmap}
        if not well_cols:
            raise ValueError(f"No signal columns for mixture wells in {signals_gz}")
        for line in f:
            parts = line.rstrip("\n").split("\t")
            if not parts:
                continue
            pid = _normalize_probe_id(parts[0])
            if pid not in wanted:
                continue
            key = canon[pid]
            for well, (mi, ui) in well_cols.items():
                try:
                    m = float(parts[mi])
                    u = float(parts[ui])
                except (IndexError, ValueError):
                    continue
                denom = m + u
                if denom <= 0:
                    continue
                out[well][key] = m / denom
    return out


def _observation_vector(
    beta_map: Dict[str, float], probe_ids: Sequence[str]
) -> Tuple[np.ndarray, np.ndarray]:
    y = np.array([beta_map.get(pid, np.nan) for pid in probe_ids], dtype=np.float64)
    return y, np.isfinite(y)


def benchmark_epic_mixtures(cache_dir: Path) -> List[EpicRow]:
    raw = cast(Dict[str, object], json.loads(TRUTH_PATH.read_text(encoding="utf-8")))
    signals_url = str(raw.get("signals_url"))
    signals_path = cache_dir / "GSE110554_signals.txt.gz"
    if not signals_path.is_file():
        fetch_file(signals_url, signals_path, timeout=3600)

    order, truths_by_vid, title_to_vid = _load_truth()
    seed = load_seed_basis(default_seed_basis_path())
    hier = load_hierarchy_basis(default_hierarchy_basis_path())
    wells_meta = json.loads(WELLS_PATH.read_text(encoding="utf-8"))
    wells = [str(m["well"]) for m in wells_meta]
    betas_by_well = _parse_mix_betas(signals_path, seed.probe_ids, wells)
    well_by_title = {str(m["title"]): str(m["well"]) for m in wells_meta}
    M = np.asarray(seed.M, dtype=np.float64)
    runtime = CellDeconvRuntimeParams(
        method="hitimed",
        contexts=["CG"],
        marker_min_coverage=1,
        min_marker_fraction=0.01,
        analyte="buffy_coat",
    )
    root = hier.root_for_analyte("buffy_coat")
    leaf_order = hier.leaf_order(root)

    rows: List[EpicRow] = []
    for title, vid in title_to_vid.items():
        well = well_by_title.get(title)
        if not well:
            continue
        true = truths_by_vid.get(vid)
        if true is None:
            continue
        beta_map = betas_by_well.get(well) or {}
        if len(beta_map) < len(seed.probe_ids) // 3:
            continue
        y, mask = _observation_vector(beta_map, seed.probe_ids)

        t0 = time.perf_counter()
        est_h = houseman_qp(M[mask], y[mask])
        rt_h = time.perf_counter() - t0
        rows.append(
            EpicRow(
                regime="salas_epic_mix",
                sample_id=title,
                method="houseman",
                n_markers=int(np.sum(mask)),
                runtime_sec=float(rt_h),
                metrics=summarize_errors(order, true, est_h),
            )
        )

        t1 = time.perf_counter()
        row = hitimed_deconvolve(beta_map, hier, root, runtime)
        est_i = np.array([float(row.get(c, np.nan)) for c in leaf_order], dtype=np.float64)
        rt_i = time.perf_counter() - t1
        if row.get("qp_status") == "ok":
            rows.append(
                EpicRow(
                    regime="salas_epic_mix",
                    sample_id=title,
                    method="hitimed",
                    n_markers=int(np.sum(mask)),
                    runtime_sec=float(rt_i),
                    metrics=summarize_errors(order, true, est_i),
                )
            )
    return rows


def benchmark_epic_purified(cache_dir: Path, *, min_one_hot: float = 0.75) -> List[EpicRow]:
    """Houseman on sorted reference samples should return ~one-hot compositions."""
    if not MANIFEST_PATH.is_file():
        raise FileNotFoundError(f"Missing purified manifest: {MANIFEST_PATH}")
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    purified = [m for m in manifest if m.get("kind") == "purified"]
    if not purified:
        return []

    raw = cast(Dict[str, object], json.loads(TRUTH_PATH.read_text(encoding="utf-8")))
    signals_url = str(raw.get("signals_url"))
    signals_path = cache_dir / "GSE110554_signals.txt.gz"
    if not signals_path.is_file():
        fetch_file(signals_url, signals_path, timeout=3600)

    seed = load_seed_basis(default_seed_basis_path())
    order = list(seed.cell_types)
    wells = [str(m["well"]) for m in purified]
    betas_by_well = _parse_mix_betas(signals_path, seed.probe_ids, wells)
    M = np.asarray(seed.M, dtype=np.float64)

    rows: List[EpicRow] = []
    for entry in purified:
        well = str(entry["well"])
        truth_type = str(entry.get("cell_type_truth") or entry.get("cell_type_inferred"))
        if truth_type not in order:
            continue
        truth = np.zeros(len(order), dtype=np.float64)
        truth[order.index(truth_type)] = 1.0
        beta_map = betas_by_well.get(well) or {}
        if len(beta_map) < len(seed.probe_ids) // 3:
            continue
        y, mask = _observation_vector(beta_map, seed.probe_ids)
        est = houseman_qp(M[mask], y[mask])
        rows.append(
            EpicRow(
                regime="salas_epic_purified",
                sample_id=well,
                method="houseman",
                n_markers=int(np.sum(mask)),
                runtime_sec=0.0,
                metrics={
                    **summarize_errors(order, truth, est),
                    "one_hot_max": float(np.max(est)),
                },
            )
        )
        if float(np.max(est)) < float(min_one_hot):
            raise ValueError(
                f"Purified sanity failed for {well} ({truth_type}): max fraction {np.max(est):.3f}"
            )
    return rows