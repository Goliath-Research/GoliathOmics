"""Run method comparison benchmarks on Loyfer and IDOL references."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from methyl_deconv.config import CellDeconvRuntimeParams
from methyl_deconv.core.celfie import celfie_em, load_celfie_basis
from methyl_deconv.core.hitimed import hitimed_deconvolve, load_hierarchy_basis
from methyl_deconv.core.houseman import default_seed_basis_path, houseman_qp, load_seed_basis
from methyl_deconv.core.uxm import UxmBasis, load_uxm_basis

from .metrics import summarize_errors
from .mixtures import SCENARIOS, locto_reference


def _uxm_signal_matrix(basis: UxmBasis) -> np.ndarray:
    """Per-marker UXM observation signal under pure cell types (diagnostic mix sim)."""
    return np.asarray(basis.M, dtype=np.float64)


def _celfie_p_matrix(basis) -> np.ndarray:
    return np.asarray(basis.P, dtype=np.float64)


def _houseman_m(basis: SeedBasis) -> np.ndarray:
    return np.asarray(basis.M, dtype=np.float64)


def simulate_mixture_y(M: np.ndarray, w: np.ndarray, rng: np.random.Generator, *, noise: float = 0.01) -> np.ndarray:
    M = np.nan_to_num(M, nan=0.5)
    y = M @ w
    if noise > 0:
        y = y + rng.normal(0.0, noise, size=y.shape)
    return np.clip(y, 0.0, 1.0)


def simulate_counts_from_beta(beta: float, total: int, rng: np.random.Generator) -> Tuple[int, int]:
    t = max(1, int(total))
    m = int(rng.binomial(t, float(np.clip(beta, 0.0, 1.0))))
    return m, t


@dataclass
class BenchmarkRow:
    regime: str
    scenario: str
    method: str
    coverage: int
    locto_holdout: Optional[str]
    n_markers: int
    runtime_sec: float
    metrics: Dict[str, float]


RUNTIME_DEFAULTS = CellDeconvRuntimeParams(
    contexts=["CG"],
    marker_min_coverage=1,
    min_marker_fraction=0.3,
    use_gpu=False,
)


def _est_from_houseman(M: np.ndarray, y: np.ndarray, use_gpu: Optional[bool] = None) -> np.ndarray:
    return houseman_qp(M, y, use_gpu=use_gpu)


def _est_from_celfie(basis, methyl: np.ndarray, total: np.ndarray, runtime: CellDeconvRuntimeParams) -> np.ndarray:
    return _est_from_celfie_from_P(basis.P, methyl, total, runtime, n_types=len(basis.cell_types))


def _est_from_celfie_from_P(
    P: np.ndarray,
    methyl: np.ndarray,
    total: np.ndarray,
    runtime: CellDeconvRuntimeParams,
    *,
    n_types: int,
) -> np.ndarray:
    w, _, _ = celfie_em(
        P,
        methyl,
        total,
        include_unknown=runtime.celfie_include_unknown,
        p_unknown=runtime.celfie_unknown_methylation,
        n_restarts=5,
    )
    return w[: int(n_types)]


def benchmark_loyfer_wgbs(
    uxm_basis: UxmBasis,
    celfie_basis,
    *,
    cell_types: Sequence[str],
    n_replicates: int,
    coverage_levels: Sequence[int],
    rng: np.random.Generator,
    max_markers: Optional[int] = None,
) -> List[BenchmarkRow]:
    """Regime A: WGBS Loyfer markers; Houseman projection on same M as CelFiE betas."""
    pol = np.asarray(uxm_basis.polarities)
    u_mask = pol == "U"
    M_uxm_all = _uxm_signal_matrix(uxm_basis)[u_mask]
    M_cel = _celfie_p_matrix(celfie_basis)
    n_mark = M_cel.shape[0]
    if M_uxm_all.shape[0] != n_mark:
        n_use = min(M_uxm_all.shape[0], n_mark)
        M_uxm_all = M_uxm_all[:n_use]
        M_cel = M_cel[:n_use]
        n_mark = n_use
    M_uxm = M_uxm_all
    M_house = M_cel
    if max_markers is not None and n_mark > max_markers:
        idx = rng.choice(n_mark, size=int(max_markers), replace=False)
        idx = np.sort(idx)
        M_house = M_house[idx]
        M_uxm = M_uxm[idx]
        M_cel = M_cel[idx]

    rows: List[BenchmarkRow] = []
    ct_list = list(cell_types)
    for scenario_name, scenario_fn in SCENARIOS.items():
        for rep in range(n_replicates):
            w = scenario_fn(ct_list, rng)
            y_uxm = simulate_mixture_y(M_uxm, w, rng)
            y_house = simulate_mixture_y(M_house, w, rng)
            for cov in coverage_levels:
                t0 = time.perf_counter()
                est_h = _est_from_houseman(M_house, y_house)
                rt_h = time.perf_counter() - t0

                t1 = time.perf_counter()
                est_u = _est_from_houseman(M_uxm, y_uxm)
                rt_u = time.perf_counter() - t1

                methyl = np.zeros(M_cel.shape[0], dtype=np.int64)
                total = np.zeros(M_cel.shape[0], dtype=np.int64)
                for j in range(M_cel.shape[0]):
                    m_j, t_j = simulate_counts_from_beta(float(M_cel[j] @ w), cov, rng)
                    methyl[j] = m_j
                    total[j] = t_j
                t2 = time.perf_counter()
                runtime = RUNTIME_DEFAULTS.model_copy(
                    update={"celfie_include_unknown": scenario_name == "cfdna_like"}
                )
                P_use = M_cel
                est_c = _est_from_celfie_from_P(
                    P_use, methyl, total, runtime, n_types=len(cell_types)
                )
                rt_c = time.perf_counter() - t2

                for method, est, rt in (
                    ("houseman_loyfer_matched", est_h, rt_h),
                    ("uxm", est_u, rt_u),
                    ("celfie", est_c, rt_c),
                ):
                    rows.append(
                        BenchmarkRow(
                            regime="loyfer_wgbs",
                            scenario=scenario_name,
                            method=method,
                            coverage=int(cov),
                            locto_holdout=None,
                            n_markers=int(M_house.shape[0]),
                            runtime_sec=float(rt),
                            metrics=summarize_errors(ct_list, w, est),
                        )
                    )
    return rows


def benchmark_locto(
    uxm_basis: UxmBasis,
    celfie_basis,
    *,
    cell_types: Sequence[str],
    holdout_index: int,
    scenario: str,
    coverage: int,
    rng: np.random.Generator,
) -> List[BenchmarkRow]:
    """LOCTO: reference excludes one cell type; mixture still includes it."""
    M_cel = _celfie_p_matrix(celfie_basis)
    M_uxm = _uxm_signal_matrix(uxm_basis)
    M_ref, _, hold = locto_reference(M_cel, holdout_index)
    ref_types = [ct for i, ct in enumerate(cell_types) if i != hold]
    w_full = SCENARIOS[scenario](list(cell_types), rng)
    w_ref = np.array([w_full[i] for i in range(len(cell_types)) if i != hold], dtype=np.float64)
    if float(w_ref.sum()) > 0:
        w_ref = w_ref / float(w_ref.sum())
    y = simulate_mixture_y(M_cel, w_full, rng)
    est = _est_from_houseman(M_ref, y)
    hold_name = cell_types[hold]
    rows = [
        BenchmarkRow(
            regime="loyfer_wgbs_locto",
            scenario=scenario,
            method="houseman_loyfer_matched",
            coverage=coverage,
            locto_holdout=hold_name,
            n_markers=int(M_ref.shape[0]),
            runtime_sec=0.0,
            metrics=summarize_errors(ref_types, w_ref, est),
        )
    ]
    return rows


def benchmark_idol_epic(
    *,
    n_replicates: int,
    rng: np.random.Generator,
) -> List[BenchmarkRow]:
    """Regime B: packaged FlowSorted IDOL EPIC basis (Houseman + HiTIMED buffy tree)."""
    seed = load_seed_basis(default_seed_basis_path())
    hier = load_hierarchy_basis(None)
    M = _houseman_m(seed)
    ct = list(seed.cell_types)
    runtime = RUNTIME_DEFAULTS.model_copy(update={"method": "hitimed", "analyte": "buffy_coat"})
    root = hier.root_for_analyte("buffy_coat")
    rows: List[BenchmarkRow] = []
    for _ in range(n_replicates):
        w = rng.dirichlet(np.ones(len(ct)))
        y = simulate_mixture_y(M, w, rng, noise=0.005)
        t0 = time.perf_counter()
        est_h = _est_from_houseman(M, y, use_gpu=False)
        rt_h = time.perf_counter() - t0
        rows.append(
            BenchmarkRow(
                regime="idol_epic",
                scenario="buffy_uniform",
                method="houseman",
                coverage=0,
                locto_holdout=None,
                n_markers=int(M.shape[0]),
                runtime_sec=float(rt_h),
                metrics=summarize_errors(ct, w, est_h),
            )
        )
        beta_map = {pid: float(y[i]) for i, pid in enumerate(seed.probe_ids)}
        t1 = time.perf_counter()
        row = hitimed_deconvolve(beta_map, hier, root, runtime)
        est = np.array([float(row.get(c, np.nan)) for c in ct], dtype=np.float64)
        rt_i = time.perf_counter() - t1
        if row.get("qp_status") == "ok":
            rows.append(
                BenchmarkRow(
                    regime="idol_epic",
                    scenario="buffy_uniform",
                    method="hitimed",
                    coverage=0,
                    locto_holdout=None,
                    n_markers=int(M.shape[0]),
                    runtime_sec=float(rt_i),
                    metrics=summarize_errors(ct, w, est),
                )
            )
    return rows


def aggregate_rows(rows: Sequence[BenchmarkRow]) -> List[Dict[str, Any]]:
    return [
        {
            "regime": r.regime,
            "scenario": r.scenario,
            "method": r.method,
            "coverage": r.coverage,
            "locto_holdout": r.locto_holdout,
            "n_markers": r.n_markers,
            "runtime_sec": r.runtime_sec,
            **r.metrics,
        }
        for r in rows
    ]


def mean_by_method(rows: Sequence[BenchmarkRow], *, regime: str, scenario: Optional[str] = None) -> Dict[str, Dict[str, float]]:
    out: Dict[str, List[BenchmarkRow]] = {}
    for r in rows:
        if r.regime != regime:
            continue
        if scenario is not None and r.scenario != scenario:
            continue
        out.setdefault(r.method, []).append(r)
    summary: Dict[str, Dict[str, float]] = {}
    for method, group in out.items():
        rmse = float(np.nanmean([g.metrics["rmse"] for g in group]))
        pear = float(np.nanmean([g.metrics["pearson"] for g in group]))
        spea = float(np.nanmean([g.metrics["spearman"] for g in group]))
        bias = float(np.nanmean([g.metrics["bias"] for g in group]))
        rt = float(np.nanmean([g.runtime_sec for g in group]))
        summary[method] = {"rmse": rmse, "pearson": pear, "spearman": spea, "bias": bias, "runtime_sec": rt}
    return summary


def run_full_benchmark(
    cache_dir: Path,
    *,
    n_replicates: int = 12,
    max_markers: int = 120,
    coverage_levels: Sequence[int] = (10, 40, 120),
) -> Dict[str, Any]:
    from .loyfer_public import ensure_loyfer_built_atlas, load_built_manifest

    resolved = ensure_loyfer_built_atlas(dest=cache_dir / "built", cache_dir=cache_dir / "source")
    uxm_basis = load_uxm_basis(resolved.uxm_basis)
    celfie_basis = load_celfie_basis(resolved.celfie_basis)
    cell_types = list(load_built_manifest().get("cell_types") or [])
    rng = np.random.default_rng(42)
    rows: List[BenchmarkRow] = []
    rows.extend(
        benchmark_loyfer_wgbs(
            uxm_basis,
            celfie_basis,
            cell_types=cell_types,
            n_replicates=n_replicates,
            coverage_levels=coverage_levels,
            rng=rng,
            max_markers=max_markers,
        )
    )
    rows.extend(benchmark_idol_epic(n_replicates=max(4, n_replicates // 3), rng=rng))
    for hold in range(min(3, len(cell_types))):
        rows.extend(
            benchmark_locto(
                uxm_basis,
                celfie_basis,
                cell_types=cell_types,
                holdout_index=hold,
                scenario="blood_like",
                coverage=40,
                rng=rng,
            )
        )
    return {
        "citation": load_built_manifest().get("citation"),
        "atlas_source": resolved.source,
        "cell_types": cell_types,
        "n_markers_full": int(getattr(uxm_basis, "M", np.empty((0, 0))).shape[0]),
        "max_markers_benchmark": max_markers,
        "rows": aggregate_rows(rows),
        "summary_loyfer_wgbs": mean_by_method(rows, regime="loyfer_wgbs"),
        "summary_by_scenario": {
            scen: mean_by_method(rows, regime="loyfer_wgbs", scenario=scen) for scen in SCENARIOS
        },
        "summary_idol_epic": mean_by_method(rows, regime="idol_epic"),
    }