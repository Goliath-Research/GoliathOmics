"""UXM-style fragment/CpG marker proportions against an operator-supplied WGBS atlas."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple

import numpy as np

from ..config import CellDeconvRuntimeParams
from .houseman import houseman_qp
from .marker_observation import (
    cpg_methylated_total,
    find_tile_for_position,
    pattern_store_for_sample,
    read_level_um_methyl,
)


Polarity = Literal["U", "M"]


@dataclass(frozen=True)
class UxmBasis:
    cell_types: Tuple[str, ...]
    probe_ids: Tuple[str, ...]
    chroms: Tuple[str, ...]
    contexts: Tuple[str, ...]
    polarities: Tuple[Polarity, ...]
    positions: np.ndarray
    M: np.ndarray  # (n_markers, n_cell_types) expected signal per polarity
    provenance: Dict[str, Any]


_ALLOWED_ANALYTES = frozenset({"cfdna", "tissue"})


def _normalize_analyte(analyte: Optional[str]) -> str:
    key = str(analyte or "").strip().lower()
    try:
        from methyl_utils.analyte_profiles import normalize_primary_analyte

        canonical = normalize_primary_analyte(key)
        if canonical:
            key = canonical
    except Exception:
        pass
    return key


def load_uxm_basis(path: str | Path) -> UxmBasis:
    p = Path(path)
    raw = json.loads(p.read_text(encoding="utf-8"))
    if str(raw.get("basis_kind") or "") not in ("uxm", "uxm_atlas"):
        raise ValueError(f"UXM basis must set basis_kind=uxm_atlas: {p}")
    markers = raw.get("markers") or []
    if not markers:
        raise ValueError(f"UXM basis has no markers: {p}")
    cell_types = tuple(str(c) for c in (raw.get("cell_types") or []))
    if not cell_types:
        raise ValueError(f"UXM basis missing cell_types: {p}")
    probe_ids: List[str] = []
    chroms: List[str] = []
    contexts: List[str] = []
    polarities: List[Polarity] = []
    positions: List[int] = []
    rows: List[List[float]] = []
    for m in markers:
        pol = str(m.get("polarity") or "").strip().upper()
        if pol not in ("U", "M"):
            raise ValueError(f"Marker {m.get('marker_id')} missing polarity U|M in {p}")
        signals = m.get("signals") or m.get("betas")
        if not signals:
            raise ValueError(f"Marker {m.get('marker_id')} missing signals (no fabricated defaults): {p}")
        probe_ids.append(str(m.get("marker_id") or m.get("probe_id")))
        chroms.append(str(m["chrom"]))
        ctx = str(m.get("context") or "CG").strip().upper() or "CG"
        contexts.append(ctx)
        polarities.append(pol)  # type: ignore[arg-type]
        positions.append(int(m["pos"]))
        rows.append([float(signals[ct]) for ct in cell_types])
    provenance = {
        "uxm_basis_path": str(p.resolve()),
        "citation": raw.get("citation"),
        "genome_build": raw.get("genome_build"),
        "coordinate_convention": raw.get("coordinate_convention"),
        "n_markers": len(markers),
        "cell_types": list(cell_types),
        "source_package": raw.get("source_package"),
    }
    return UxmBasis(
        cell_types=cell_types,
        probe_ids=tuple(probe_ids),
        chroms=tuple(chroms),
        contexts=tuple(contexts),
        polarities=tuple(polarities),
        positions=np.asarray(positions, dtype=np.int64),
        M=np.asarray(rows, dtype=np.float64),
        provenance=provenance,
    )


def _observe_marker(
    sample_dir: Path,
    chrom: str,
    ctx: str,
    pos: int,
    polarity: Polarity,
    cfg: CellDeconvRuntimeParams,
    patterns,
) -> Tuple[float, bool, str]:
    tile_idx: Optional[int] = None
    if patterns is not None:
        tile_idx = find_tile_for_position(patterns, pos)
    if patterns is not None and tile_idx is not None:
        um, methyl, n_reads = read_level_um_methyl(patterns, tile_idx)
        if n_reads > 0:
            if polarity == "U" and np.isfinite(um):
                return float(um), True, "read_level"
            if polarity == "M" and np.isfinite(methyl):
                return float(methyl), True, "read_level"

    methyl, total, ok = cpg_methylated_total(sample_dir, chrom, ctx, pos, cfg.marker_min_coverage)
    if not ok or total <= 0.0:
        return float("nan"), False, "cpg_level"
    beta = methyl / total
    signal = (1.0 - beta) if polarity == "U" else beta
    return float(signal), True, "cpg_level"


def deconvolve_sample_uxm(
    sample_dir: str | Path,
    basis: UxmBasis,
    cfg: CellDeconvRuntimeParams,
) -> Dict[str, Any]:
    analyte = _normalize_analyte(cfg.analyte)
    if analyte and analyte not in _ALLOWED_ANALYTES:
        raise ValueError(
            f"UXM supports analyte cfdna or tissue only (got {cfg.analyte!r}). "
            f"Use houseman or hitimed for buffy_coat."
        )

    sample_dir = Path(sample_dir)
    pattern_by_key = pattern_store_for_sample(sample_dir)
    y = np.full(basis.M.shape[0], np.nan, dtype=np.float64)
    observed = np.zeros(basis.M.shape[0], dtype=bool)
    input_modes: set[str] = set()

    for i, (chrom, ctx, pos, pol) in enumerate(
        zip(basis.chroms, basis.contexts, basis.positions, basis.polarities)
    ):
        patterns = pattern_by_key.get((chrom, ctx))
        val, ok, mode = _observe_marker(sample_dir, chrom, ctx, int(pos), pol, cfg, patterns)
        if ok and np.isfinite(val):
            y[i] = val
            observed[i] = True
            input_modes.add(mode)

    n_obs = int(np.sum(observed))
    frac = float(n_obs) / float(basis.M.shape[0]) if basis.M.shape[0] else 0.0
    row: Dict[str, Any] = {
        "n_markers_total": int(basis.M.shape[0]),
        "n_markers_observed": n_obs,
        "marker_fraction": frac,
        "input_mode": "+".join(sorted(input_modes)) if input_modes else "none",
    }
    if frac < float(cfg.min_marker_fraction) or n_obs < len(basis.cell_types):
        for ct in basis.cell_types:
            row[ct] = float("nan")
        row["qp_status"] = "insufficient_markers"
        return row

    omega = houseman_qp(basis.M[observed], y[observed], use_gpu=cfg.use_gpu)
    for ct, w in zip(basis.cell_types, omega):
        row[ct] = float(w)
    row["qp_status"] = "ok"
    return row