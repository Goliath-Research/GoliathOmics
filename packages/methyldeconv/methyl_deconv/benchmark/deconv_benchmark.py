"""Real-data deconvolution benchmarks (LOSO Loyfer + Salas EPIC mixtures)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import numpy as np

from .epic_salas import EpicRow, benchmark_epic_mixtures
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
                scenario=r.bundle,
                method=r.method,
                holdout=r.holdout_gsm,
                sample_id=r.holdout_gsm,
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
                scenario="artificial_mix",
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
) -> Dict[str, Dict[str, float]]:
    grouped: Dict[str, List[BenchmarkRow]] = {}
    for r in rows:
        if r.regime != regime:
            continue
        if bundle is not None and r.bundle != bundle:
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


def run_full_benchmark(
    cache_dir: Path,
    *,
    max_per_type: int = 2,
    run_plasma_bundle: bool = True,
    run_epic: bool = True,
) -> Dict[str, Any]:
    rows: List[BenchmarkRow] = []
    rows.extend(_rows_from_loso(benchmark_loyfer_loso(cache_dir, bundle="immune", max_per_type=max_per_type)))
    if run_plasma_bundle:
        rows.extend(
            _rows_from_loso(
                benchmark_loyfer_loso(
                    cache_dir,
                    bundle="plasma",
                    max_per_type=max_per_type,
                    analyte="cfdna",
                )
            )
        )
    if run_epic:
        rows.extend(_rows_from_epic(benchmark_epic_mixtures(cache_dir)))

    immune_manifest = load_built_manifest()
    return {
        "methodology": "loyfer_loso_real_beta",
        "citation": immune_manifest.get("citation"),
        "epic_citation": "Salas et al. 2018 (GSE110554 artificial MIX samples)",
        "rows": aggregate_rows(rows),
        "summary_loyfer_loso_immune": summary_by_method(rows, regime="loyfer_loso", bundle="immune"),
        "summary_loyfer_loso_plasma": summary_by_method(rows, regime="loyfer_loso", bundle="plasma"),
        "summary_salas_epic_mix": summary_by_method(rows, regime="salas_epic_mix"),
    }