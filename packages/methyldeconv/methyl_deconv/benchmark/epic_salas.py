"""Salas et al. 2018 FlowSorted.Blood.EPIC artificial mixtures (GSE110554)."""

from __future__ import annotations

import gzip
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

import numpy as np

from methyl_deconv.config import CellDeconvRuntimeParams
from methyl_deconv.core.hitimed import default_hierarchy_basis_path, hitimed_deconvolve, load_hierarchy_basis
from methyl_deconv.core.houseman import default_seed_basis_path, load_seed_basis, houseman_qp

from .metrics import summarize_errors
from .wgbs_beta_io import fetch_file

TRUTH_PATH = Path(__file__).resolve().parents[1] / "data" / "flowsorted_epic_mixture_truth_v1.json"
WELLS_PATH = Path(__file__).resolve().parents[1] / "data" / "gse110554_mix_wells.json"


@dataclass
class EpicRow:
    regime: str
    sample_id: str
    method: str
    n_markers: int
    runtime_sec: float
    metrics: Dict[str, float]


def _load_truth() -> Tuple[List[str], Dict[str, np.ndarray], Dict[str, str]]:
    raw = json.loads(TRUTH_PATH.read_text(encoding="utf-8"))
    order = list(raw["cell_type_order"])
    by_vid = {str(k): np.asarray(v, dtype=np.float64) for k, v in (raw.get("mixtures_by_vignette_id") or {}).items()}
    title_to_vid = {str(k): str(v) for k, v in (raw.get("mixtures_by_geo_title") or {}).items()}
    return order, by_vid, title_to_vid


def _column_map(header: Sequence[str]) -> Dict[str, Tuple[int, int]]:
    """Map array_well -> (methyl_col, unmethyl_col)."""
    out: Dict[str, Tuple[int, int]] = {}
    for i, col in enumerate(header):
        if col.endswith(" Methylated signal"):
            well = col.removesuffix(" Methylated signal")
            out.setdefault(well, (None, None))  # type: ignore[misc]
            m, u = out.get(well, (None, None))
            out[well] = (i, u if u is not None else None)
        elif col.endswith(" Unmethylated signal"):
            well = col.removesuffix(" Unmethylated signal")
            m, u = out.get(well, (None, None))
            out[well] = (m if m is not None else None, i)
    return {w: pair for w, pair in out.items() if pair[0] is not None and pair[1] is not None}


def _parse_mix_betas(signals_gz: Path, probe_ids: Sequence[str], wells: Sequence[str]) -> Dict[str, Dict[str, float]]:
    wanted = set(probe_ids)
    colmap = {}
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
            pid = parts[0].strip()
            if pid not in wanted:
                continue
            for well, (mi, ui) in well_cols.items():
                try:
                    m = float(parts[mi])
                    u = float(parts[ui])
                except (IndexError, ValueError):
                    continue
                denom = m + u
                if denom <= 0:
                    continue
                out[well][pid] = m / denom
    return out


def benchmark_epic_mixtures(cache_dir: Path) -> List[EpicRow]:
    raw = json.loads(TRUTH_PATH.read_text(encoding="utf-8"))
    signals_url = str(raw.get("signals_url"))
    signals_path = cache_dir / "GSE110554_signals.txt.gz"
    if not signals_path.is_file():
        fetch_file(signals_url, signals_path, timeout=3600)

    meta = json.loads(WELLS_PATH.read_text(encoding="utf-8"))
    order, truths_by_vid, title_to_vid = _load_truth()
    seed = load_seed_basis(default_seed_basis_path())
    hier = load_hierarchy_basis(default_hierarchy_basis_path())
    wells = [str(m["well"]) for m in meta]
    betas_by_well = _parse_mix_betas(signals_path, seed.probe_ids, wells)
    well_by_title = {str(m["title"]): str(m["well"]) for m in meta}
    M = np.asarray(seed.M, dtype=np.float64)
    runtime = CellDeconvRuntimeParams(
        method="hitimed",
        contexts=["CG"],
        marker_min_coverage=1,
        min_marker_fraction=0.01,
        analyte="buffy_coat",
    )
    root = hier.root_for_analyte("buffy_coat")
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
        y = np.array([beta_map.get(pid, np.nan) for pid in seed.probe_ids], dtype=np.float64)
        mask = np.isfinite(y)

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
        est_i = np.array([float(row.get(c, np.nan)) for c in order], dtype=np.float64)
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