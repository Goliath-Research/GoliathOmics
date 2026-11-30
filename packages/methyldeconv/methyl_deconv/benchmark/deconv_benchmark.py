"""Real-data deconvolution benchmarks (Loyfer synthetic mixes + Salas EPIC mixtures)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from .epic_salas import EpicRow, benchmark_epic_all, benchmark_epic_purified
from .loyfer_loso import LosoRow, benchmark_loyfer_loso
from .loyfer_public import load_built_manifest
from .metrics import mean_with_ci95


@dataclass
class BenchmarkRow:
    regime: str
    bundle: Optional[str]
    scenario: str
    method: str
    holdout: Optional[str]
    sample_id: Optional[str]
    n_markers: int
    runtime_sec: float
    metrics: Dict[str, float]


def _rows_from_loso(items: Sequence[LosoRow]) -> List[BenchmarkRow]:
    out: List[BenchmarkRow] = []
    for r in items:
        out.append(
            BenchmarkRow(
                regime=r.regime,
                bundle=r.bundle,
                scenario=r.scenario,
                method=r.method,
                holdout=r.holdout_gsm,
                sample_id=r.mix_id,
                n_markers=r.n_markers,
                runtime_sec=r.runtime_sec,
                metrics=r.metrics,
            )
        )
    return out


def _rows_from_epic(items: Sequence[EpicRow]) -> List[BenchmarkRow]:
    out: List[BenchmarkRow] = []
    for r in items:
        out.append(
            BenchmarkRow(
                regime=r.regime,
                bundle=None,
                scenario=r.regime,
                method=r.method,
                holdout=None,
                sample_id=r.sample_id,
                n_markers=r.n_markers,
                runtime_sec=r.runtime_sec,
                metrics=r.metrics,
            )
        )
    return out


def aggregate_rows(rows: Sequence[BenchmarkRow]) -> List[Dict[str, Any]]:
    return [
        {
            "regime": r.regime,
            "bundle": r.bundle,
            "scenario": r.scenario,
            "method": r.method,
            "holdout": r.holdout,
            "sample_id": r.sample_id,
            "n_markers": r.n_markers,
            "runtime_sec": r.runtime_sec,
            **r.metrics,
        }
        for r in rows
    ]


def summary_by_method(
    rows: Sequence[BenchmarkRow],
    *,
    regime: str,
    bundle: Optional[str] = None,
    scenario: Optional[str] = None,
) -> Dict[str, Dict[str, float]]:
    grouped: Dict[str, List[BenchmarkRow]] = {}
    for r in rows:
        if r.regime != regime:
            continue
        if bundle is not None and r.bundle != bundle:
            continue
        if scenario is not None and r.scenario != scenario:
            continue
        grouped.setdefault(r.method, []).append(r)
    summary: Dict[str, Dict[str, float]] = {}
    for method, group in grouped.items():
        rmse_ci = mean_with_ci95([g.metrics["rmse"] for g in group])
        pear_ci = mean_with_ci95([g.metrics["pearson"] for g in group])
        spea_ci = mean_with_ci95([g.metrics["spearman"] for g in group])
        bias_ci = mean_with_ci95([g.metrics["bias"] for g in group])
        rt_ci = mean_with_ci95([g.runtime_sec for g in group])
        summary[method] = {
            "rmse": rmse_ci["mean"],
            "rmse_ci95_low": rmse_ci["ci95_low"],
            "rmse_ci95_high": rmse_ci["ci95_high"],
            "pearson": pear_ci["mean"],
            "pearson_ci95_low": pear_ci["ci95_low"],
            "pearson_ci95_high": pear_ci["ci95_high"],
            "spearman": spea_ci["mean"],
            "spearman_ci95_low": spea_ci["ci95_low"],
            "spearman_ci95_high": spea_ci["ci95_high"],
            "bias": bias_ci["mean"],
            "runtime_sec": rt_ci["mean"],
            "n_replicates": rmse_ci["n"],
        }
    return summary


def conclusions_table(rows: Sequence[BenchmarkRow]) -> List[Dict[str, str]]:
    """Guarded method recommendations from snapshot summaries (not clinical)."""
    epic = summary_by_method(rows, regime="salas_epic_mix_noob")
    blood = summary_by_method(rows, regime="loyfer_synthetic_mix", scenario="blood_like")
    cfdna = summary_by_method(rows, regime="loyfer_synthetic_mix", scenario="cfdna_like")
    tissue = summary_by_method(rows, regime="loyfer_synthetic_mix", scenario="tissue_like")

    def _pick(summary: Dict[str, Dict[str, float]], *, higher_pearson: bool = True) -> str:
        if not summary:
            return "inconclusive"
        scored: List[Tuple[float, str]] = []
        for method, stats in summary.items():
            pear = stats.get("pearson", float("nan"))
            pear_lo = stats.get("pearson_ci95_low", float("nan"))
            rmse = stats.get("rmse", float("nan"))
            if not np.isfinite(pear) or not np.isfinite(pear_lo) or not np.isfinite(rmse):
                continue
            if float(pear_lo) <= 0.0:
                continue
            score = float(pear) - float(rmse) if higher_pearson else -float(rmse)
            scored.append((score, method))
        if not scored:
            return "inconclusive"
        return max(scored)[1]

    return [
        {
            "sample_type": "buffy_coat_epic",
            "recommended_method": _pick(epic),
            "evidence": "Salas GSE110554 artificial mixes (12); DNA-weight truth from FlowSorted.Blood.EPIC colData; noob betas vs IDOL (primary); raw in summary_salas_epic_mix_raw.",
            "uncertainty": "IDOL reference derives from the same Salas purified samples used here, so flat Houseman vs IDOL is favored by construction; HiTIMED hierarchy/tumor claims are not tested. Compare pearson_ci in summary_salas_epic_mix_noob.",
        },
        {
            "sample_type": "wgb_s_blood_tissue",
            "recommended_method": _pick(blood),
            "evidence": "Loyfer immune bundle synthetic count mixtures (blood_like).",
            "uncertainty": "UXM/CelFiE rows are CpG-fallback unless PAT fragments are wired.",
        },
        {
            "sample_type": "wgb_s_cfdna",
            "recommended_method": _pick(cfdna),
            "evidence": "Loyfer plasma-v1 bundle synthetic mixtures (cfdna_like).",
            "uncertainty": "Plasma atlas types with 0 GEO donors omitted from mixes; see cohort caps.",
        },
        {
            "sample_type": "wgb_s_tissue",
            "recommended_method": _pick(tissue),
            "evidence": "Loyfer plasma bundle tissue_like mixtures.",
            "uncertainty": "Not cross-comparable to EPIC IDOL; widen max_per_type for tighter CIs.",
        },
    ]


def run_full_benchmark(
    cache_dir: Path,
    *,
    max_per_type: int = 5,
    run_plasma_bundle: bool = True,
    run_epic: bool = True,
    mixes_per_scenario: int = 6,
) -> Dict[str, Any]:
    rows: List[BenchmarkRow] = []
    rows.extend(
        _rows_from_loso(
            benchmark_loyfer_loso(
                cache_dir,
                bundle="all",
                max_per_type=max_per_type,
                mixes_per_scenario=mixes_per_scenario,
            )
        )
    )
    if run_epic:
        rows.extend(_rows_from_epic(benchmark_epic_all(cache_dir)))
        rows.extend(_rows_from_epic(benchmark_epic_purified(cache_dir, beta_mode="noob")))

    immune_manifest = load_built_manifest()
    return {
        "methodology": "loyfer_synthetic_mix_real_beta",
        "max_per_type": int(max_per_type),
        "mixes_per_scenario": int(mixes_per_scenario),
        "citation": immune_manifest.get("citation"),
        "epic_citation": "Salas et al. 2018 (GSE110554 artificial MIX samples)",
        "rows": aggregate_rows(rows),
        "summary_loyfer_mix_blood": summary_by_method(
            rows, regime="loyfer_synthetic_mix", scenario="blood_like"
        ),
        "summary_loyfer_mix_cfdna": summary_by_method(
            rows, regime="loyfer_synthetic_mix", scenario="cfdna_like"
        ),
        "summary_loyfer_mix_tissue": summary_by_method(
            rows, regime="loyfer_synthetic_mix", scenario="tissue_like"
        ),
        "summary_salas_epic_mix_raw": summary_by_method(rows, regime="salas_epic_mix_raw"),
        "summary_salas_epic_mix_noob": summary_by_method(rows, regime="salas_epic_mix_noob"),
        "summary_salas_epic_purified": summary_by_method(rows, regime="salas_epic_purified_noob"),
        "conclusions": conclusions_table(rows),
    }