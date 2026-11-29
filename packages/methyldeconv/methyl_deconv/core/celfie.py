"""CelFiE-style EM deconvolution from methylated/total counts (read-level or CpG fallback)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from ..config import CellDeconvRuntimeParams
from .marker_observation import (
    cpg_methylated_total,
    find_tile_for_position,
    pattern_store_for_sample,
    read_level_methylated_total,
)


@dataclass(frozen=True)
class CelfieBasis:
    cell_types: Tuple[str, ...]
    probe_ids: Tuple[str, ...]
    chroms: Tuple[str, ...]
    contexts: Tuple[str, ...]
    positions: np.ndarray
    P: np.ndarray  # (n_regions, K) methylation probability per pure cell type
    provenance: Dict[str, Any]


def load_celfie_basis(path: str | Path) -> CelfieBasis:
    p = Path(path)
    raw = json.loads(p.read_text(encoding="utf-8"))
    kind = str(raw.get("basis_kind") or "")
    if kind not in ("celfie", "celfie_atlas"):
        raise ValueError(f"CelFiE basis must set basis_kind=celfie_atlas: {p}")
    markers = raw.get("markers") or []
    if not markers:
        raise ValueError(f"CelFiE basis has no markers: {p}")
    cell_types = tuple(str(c) for c in (raw.get("cell_types") or []))
    if not cell_types:
        # seed-style basis
        cell_types = tuple(
            str(c) for c in (markers[0].get("betas") or markers[0].get("signals") or {}).keys()
        )
    probe_ids: List[str] = []
    chroms: List[str] = []
    contexts: List[str] = []
    positions: List[int] = []
    rows: List[List[float]] = []
    for m in markers:
        betas = m.get("betas") or m.get("signals")
        if not betas:
            raise ValueError(f"Marker {m.get('marker_id')} missing betas/signals: {p}")
        probe_ids.append(str(m.get("marker_id") or m.get("probe_id")))
        chroms.append(str(m["chrom"]))
        ctx = str(m.get("context") or "CG").strip().upper() or "CG"
        contexts.append(ctx)
        positions.append(int(m["pos"]))
        rows.append([float(np.clip(betas[ct], 0.0, 1.0)) for ct in cell_types])
    provenance = {
        "celfie_basis_path": str(p.resolve()),
        "citation": raw.get("citation"),
        "genome_build": raw.get("genome_build"),
        "coordinate_convention": raw.get("coordinate_convention"),
        "n_markers": len(markers),
        "cell_types": list(cell_types),
        "source_package": raw.get("source_package"),
    }
    return CelfieBasis(
        cell_types=cell_types,
        probe_ids=tuple(probe_ids),
        chroms=tuple(chroms),
        contexts=tuple(contexts),
        positions=np.asarray(positions, dtype=np.int64),
        P=np.asarray(rows, dtype=np.float64),
        provenance=provenance,
    )


def _binom_prob(m: int, t: int, p: float) -> float:
    p = float(np.clip(p, 1e-12, 1.0 - 1e-12))
    if t <= 0:
        return 1.0
    from math import lgamma

    # log-space binomial for stability
    log_c = lgamma(t + 1) - lgamma(m + 1) - lgamma(t - m + 1)
    return float(np.exp(log_c + m * np.log(p) + (t - m) * np.log(1.0 - p)))


def celfie_em(
    P: np.ndarray,
    methylated: np.ndarray,
    total: np.ndarray,
    *,
    include_unknown: bool = True,
    p_unknown: float = 0.5,
    max_iter: int = 200,
    tol: float = 1e-8,
    n_restarts: int = 3,
    rng_seed: int = 0,
) -> Tuple[np.ndarray, int, float]:
    """
    EM for a binomial mixture over regions.

    ``P`` is (n_regions, K); returned weights length K or K+1 if unknown is included
    (unknown is the last entry).
    """
    P = np.asarray(P, dtype=np.float64)
    methyl = np.asarray(methylated, dtype=np.int64)
    totals = np.asarray(total, dtype=np.int64)
    n_reg, k = P.shape
    if methyl.shape != (n_reg,) or totals.shape != (n_reg,):
        raise ValueError("Region count mismatch for CelFiE EM")

    n_comp = int(k + (1 if include_unknown else 0))
    rng = np.random.default_rng(int(rng_seed))

    def _run(w_init: np.ndarray) -> Tuple[np.ndarray, int, float]:
        w = np.asarray(w_init, dtype=np.float64)
        w = w / float(np.sum(w))
        loglik = -np.inf
        n_iter = 0
        for n_iter in range(1, int(max_iter) + 1):
            resp = np.zeros((n_reg, n_comp), dtype=np.float64)
            for j in range(n_reg):
                m_j = int(methyl[j])
                t_j = int(totals[j])
                if t_j <= 0:
                    continue
                mix_p = []
                for kk in range(k):
                    mix_p.append(w[kk] * _binom_prob(m_j, t_j, P[j, kk]))
                if include_unknown:
                    mix_p.append(w[k] * _binom_prob(m_j, t_j, p_unknown))
                s = float(np.sum(mix_p))
                if s <= 0.0:
                    resp[j, :] = 1.0 / float(n_comp)
                else:
                    resp[j, :] = np.asarray(mix_p, dtype=np.float64) / s

            w_new = resp.sum(axis=0)
            if float(w_new.sum()) > 0.0:
                w_new = w_new / float(w_new.sum())

            new_loglik = 0.0
            for j in range(n_reg):
                m_j = int(methyl[j])
                t_j = int(totals[j])
                if t_j <= 0:
                    continue
                p_mix = 0.0
                for kk in range(k):
                    p_mix += w_new[kk] * P[j, kk]
                if include_unknown:
                    p_mix += w_new[k] * float(p_unknown)
                new_loglik += np.log(_binom_prob(m_j, t_j, p_mix) + 1e-300)

            if abs(new_loglik - loglik) < tol:
                loglik = new_loglik
                w = w_new
                break
            loglik = new_loglik
            w = w_new
        return w, n_iter, float(loglik)

    best_w = np.full(n_comp, 1.0 / float(n_comp), dtype=np.float64)
    best_iter = 0
    best_ll = -np.inf
    for attempt in range(max(1, int(n_restarts))):
        if attempt == 0:
            w0 = np.full(n_comp, 1.0 / float(n_comp), dtype=np.float64)
        else:
            w0 = rng.dirichlet(np.ones(n_comp))
        w_try, n_it, ll = _run(w0)
        if ll > best_ll:
            best_ll = ll
            best_w = w_try
            best_iter = n_it
    return best_w, best_iter, float(best_ll)


def _observe_region(
    sample_dir: Path,
    chrom: str,
    ctx: str,
    pos: int,
    cfg: CellDeconvRuntimeParams,
    patterns,
) -> Tuple[int, int, bool, str]:
    if patterns is not None:
        tile_idx = find_tile_for_position(patterns, int(pos))
        if tile_idx is not None:
            methyl, total, n_reads = read_level_methylated_total(patterns, tile_idx)
            if n_reads > 0 and np.isfinite(methyl) and np.isfinite(total) and total > 0:
                return int(round(methyl)), int(round(total)), True, "read_level"

    methyl_f, total_f, ok = cpg_methylated_total(sample_dir, chrom, ctx, pos, cfg.marker_min_coverage)
    if ok and total_f > 0:
        return int(round(methyl_f)), int(round(total_f)), True, "cpg_level"
    return 0, 0, False, "cpg_level"


def deconvolve_sample_celfie(
    sample_dir: str | Path,
    basis: CelfieBasis,
    cfg: CellDeconvRuntimeParams,
) -> Dict[str, Any]:
    sample_dir = Path(sample_dir)
    pattern_by_key = pattern_store_for_sample(sample_dir)
    methyl: List[int] = []
    total: List[int] = []
    row_idx: List[int] = []
    input_modes: set[str] = set()

    for i, (chrom, ctx, pos) in enumerate(zip(basis.chroms, basis.contexts, basis.positions)):
        patterns = pattern_by_key.get((chrom, ctx))
        m_j, t_j, ok, mode = _observe_region(sample_dir, chrom, ctx, int(pos), cfg, patterns)
        if ok and t_j > 0:
            methyl.append(m_j)
            total.append(t_j)
            row_idx.append(i)
            input_modes.add(mode)

    n_obs = len(row_idx)
    frac = float(n_obs) / float(basis.P.shape[0]) if basis.P.shape[0] else 0.0
    row: Dict[str, Any] = {
        "n_markers_total": int(basis.P.shape[0]),
        "n_markers_observed": n_obs,
        "marker_fraction": frac,
        "input_mode": "+".join(sorted(input_modes)) if input_modes else "none",
    }

    if frac < float(cfg.min_marker_fraction) or n_obs < len(basis.cell_types):
        for ct in basis.cell_types:
            row[ct] = float("nan")
        if cfg.celfie_include_unknown:
            row["unknown"] = float("nan")
        row["qp_status"] = "insufficient_markers"
        return row

    P_obs = basis.P[row_idx]
    w, n_iter, loglik = celfie_em(
        P_obs,
        np.asarray(methyl, dtype=np.int64),
        np.asarray(total, dtype=np.int64),
        include_unknown=bool(cfg.celfie_include_unknown),
        p_unknown=float(cfg.celfie_unknown_methylation),
        max_iter=int(cfg.celfie_max_em_iterations),
    )
    for ct, weight in zip(basis.cell_types, w[: len(basis.cell_types)]):
        row[ct] = float(weight)
    if cfg.celfie_include_unknown and w.size > len(basis.cell_types):
        row["unknown"] = float(w[len(basis.cell_types)])
    row["em_iterations"] = int(n_iter)
    row["em_loglik"] = float(loglik)
    row["qp_status"] = "ok"
    return row