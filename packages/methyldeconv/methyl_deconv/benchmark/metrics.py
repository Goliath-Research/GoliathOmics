"""Deconvolution benchmark metrics."""

from __future__ import annotations

from typing import Dict, Sequence

import numpy as np


def _finite_vec(x: Sequence[float]) -> np.ndarray:
    v = np.asarray(x, dtype=np.float64)
    mask = np.isfinite(v)
    return v[mask]


def rmse_per_type(true: np.ndarray, est: np.ndarray) -> float:
    diff = est - true
    mask = np.isfinite(true) & np.isfinite(est)
    if not np.any(mask):
        return float("nan")
    return float(np.sqrt(np.mean(np.square(diff[mask]))))


def pearson(true: np.ndarray, est: np.ndarray) -> float:
    mask = np.isfinite(true) & np.isfinite(est)
    if int(np.sum(mask)) < 2:
        return float("nan")
    t = true[mask]
    e = est[mask]
    if float(np.std(t)) == 0.0 or float(np.std(e)) == 0.0:
        return float("nan")
    return float(np.corrcoef(t, e)[0, 1])


def spearman(true: np.ndarray, est: np.ndarray) -> float:
    mask = np.isfinite(true) & np.isfinite(est)
    if int(np.sum(mask)) < 2:
        return float("nan")
    from scipy.stats import spearmanr

    rho, _ = spearmanr(true[mask], est[mask])
    return float(rho)


def mean_with_ci95(values: Sequence[float]) -> Dict[str, float]:
    arr = np.asarray([v for v in values if np.isfinite(v)], dtype=np.float64)
    if arr.size == 0:
        return {"n": 0.0, "mean": float("nan"), "ci95_low": float("nan"), "ci95_high": float("nan")}
    mean = float(np.mean(arr))
    if arr.size < 2:
        return {"n": float(arr.size), "mean": mean, "ci95_low": mean, "ci95_high": mean}
    from scipy import stats

    sem = float(stats.sem(arr))
    half = float(stats.t.ppf(0.975, arr.size - 1) * sem)
    return {"n": float(arr.size), "mean": mean, "ci95_low": mean - half, "ci95_high": mean + half}


def summarize_errors(
    cell_types: Sequence[str],
    true: np.ndarray,
    est: np.ndarray,
) -> Dict[str, float]:
    true = np.asarray(true, dtype=np.float64)
    est = np.asarray(est, dtype=np.float64)
    bias = float(np.nanmean(est - true))
    return {
        "rmse": rmse_per_type(true, est),
        "pearson": pearson(true, est),
        "spearman": spearman(true, est),
        "bias": bias,
        "l1": float(np.nansum(np.abs(est - true))),
    }