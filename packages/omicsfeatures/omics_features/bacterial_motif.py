"""Cohort comparison of bacterial RM-system motifs and phasevarion switching.

Built on ``omics_features`` (per-sample ``{sample_id}.motifs.h5`` emitted by
``GoliathAlign`` ``MojoMotifProfile``). Compares canonical IUPAC motif
identities (``{context}:{motif_iupac}:{mod_pos}``) across cohorts — working both
within a single assembly and cross-strain / cross-species where genomic coordinates
do not align.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from .de_select import (
    DeSelectConfig,
    _cross_validated_balanced_accuracy,
)
from .matrix import load_feature_matrix

COMPARE_CSV_FILENAME = "bacterial_motif_compare.csv"
COMPARE_JSON_FILENAME = "bacterial_motif_compare.json"


class BacterialMotifCompareConfig(BaseModel):
    """Configuration for cohort RM motif and phasevarion differential analysis."""

    model_config = ConfigDict(extra="ignore")

    kind: str = "motifs"
    feature_mode: str = "bacterial_motif"
    active_threshold: float = Field(default=0.5, ge=0.0, le=1.0)
    inactive_threshold: float = Field(default=0.2, ge=0.0, le=1.0)
    min_delta: float = Field(default=0.2, ge=0.0, le=1.0)
    fdr_alpha: float = Field(default=0.05, gt=0.0, le=1.0)
    phasevarion_std_threshold: float = Field(default=0.25, ge=0.0, le=1.0)
    phasevarion_range_threshold: float = Field(default=0.5, ge=0.0, le=1.0)
    cross_strain_mode: bool = False
    classifier_method: str = Field(default="logistic_regression")
    cv_folds: int = Field(default=5, ge=2)
    random_state: int = Field(default=13)

    @classmethod
    def from_resolved(cls, cfg: Optional[Dict[str, Any]]) -> "BacterialMotifCompareConfig":
        return cls(**cfg) if isinstance(cfg, dict) else cls()


def _welch_column(a: np.ndarray, b: np.ndarray) -> Tuple[float, float]:
    """Return (t_stat, two_sided_p) ignoring NaNs, matching scipy when available."""
    a_valid = a[np.isfinite(a)]
    b_valid = b[np.isfinite(b)]
    if len(a_valid) == 0 or len(b_valid) == 0:
        return 0.0, float("nan")
    try:
        from scipy import stats  # type: ignore

        t_stat, p_val = stats.ttest_ind(b_valid, a_valid, equal_var=False)
        t_f = 0.0 if not math.isfinite(float(t_stat)) else float(t_stat)
        p_f = float("nan") if not math.isfinite(float(p_val)) else float(p_val)
        return t_f, p_f
    except Exception:
        mean_a = float(np.mean(a_valid))
        mean_b = float(np.mean(b_valid))
        var_a = float(np.var(a_valid, ddof=1)) if len(a_valid) > 1 else 0.0
        var_b = float(np.var(b_valid, ddof=1)) if len(b_valid) > 1 else 0.0
        se = math.sqrt(var_a / len(a_valid) + var_b / len(b_valid))
        if se <= 0.0:
            return (0.0, 1.0 if mean_a == mean_b else 0.0)
        t_val = (mean_b - mean_a) / se
        # Normal approximation fallback only when scipy is absent.
        p_val = math.erfc(abs(t_val) / math.sqrt(2.0))
        return float(t_val), float(max(0.0, min(1.0, p_val)))


def _benjamini_hochberg(p_values: Sequence[float]) -> List[float]:
    """Compute Benjamini-Hochberg adjusted FDR values preserving NaN entries."""
    n = len(p_values)
    out = [float("nan")] * n
    valid = [(i, float(p)) for i, p in enumerate(p_values) if p is not None and math.isfinite(float(p))]
    if not valid:
        return out
    m = len(valid)
    ordered = sorted(valid, key=lambda pair: pair[1])
    raw_adj = [0.0] * m
    for rank_idx, (_, p_val) in enumerate(ordered, start=1):
        raw_adj[rank_idx - 1] = (p_val * m) / rank_idx
    running = 1.0
    for idx in range(m - 1, -1, -1):
        running = min(running, raw_adj[idx])
        orig_i = ordered[idx][0]
        out[orig_i] = float(max(0.0, min(1.0, running)))
    return out


def _group_stats(col: np.ndarray) -> Tuple[float, float, float, int]:
    valid = col[np.isfinite(col)]
    if len(valid) == 0:
        return 0.0, 0.0, 0.0, 0
    mean_v = float(np.mean(valid))
    std_v = float(np.std(valid, ddof=1)) if len(valid) > 1 else 0.0
    range_v = float(np.max(valid) - np.min(valid)) if len(valid) > 1 else 0.0
    return mean_v, std_v, range_v, int(len(valid))


def _parse_motif_id(feature_id: str) -> Tuple[str, str, str]:
    parts = str(feature_id).split(":", 2)
    if len(parts) == 3:
        return parts[0], parts[1], parts[2]
    if len(parts) == 2:
        return parts[0], parts[1], ""
    return "", feature_id, ""


def _classify_rm_status(
    *,
    control_mean: float,
    disease_mean: float,
    delta: float,
    bh_fdr: float,
    is_phasevarion: bool,
    cfg: BacterialMotifCompareConfig,
) -> str:
    if is_phasevarion:
        return "phase_variable"
    if control_mean <= cfg.inactive_threshold and disease_mean >= cfg.active_threshold:
        return "gain_in_disease"
    if control_mean >= cfg.active_threshold and disease_mean <= cfg.inactive_threshold:
        return "loss_in_disease"
    sig = math.isfinite(bh_fdr) and bh_fdr <= cfg.fdr_alpha
    if abs(delta) >= cfg.min_delta and sig:
        return "differential"
    if control_mean >= cfg.active_threshold and disease_mean >= cfg.active_threshold:
        return "conserved_active"
    return "conserved_inactive"


def _resolve_two_groups_for_motifs(
    project_path: str, comparison: Optional[str]
) -> Tuple[str, List[str], str, List[str]]:
    """Resolve two groups without enforcing methylation-locus ``{chrom}-{ctx}.h5`` QC."""
    from methyl_utils import load_project

    project = load_project(project_path)
    groups = project.get_resolved_groups(require_h5=False)
    if not groups:
        raise RuntimeError(f"project {project_path} resolved no groups")
    label_to_paths = {str(label): [str(p) for p in paths] for label, paths in groups}
    labels = list(label_to_paths.keys())
    control_tokens = ("healthy", "control", "normal", "laboratory", "lab")

    control_label: Optional[str] = None
    disease_label: Optional[str] = None
    if comparison and "_vs_" in comparison:
        left, _, right = comparison.partition("_vs_")
        if left in label_to_paths and right in label_to_paths:
            control_label, disease_label = left, right
    if control_label is None:
        control_label = next(
            (lab for lab in labels if any(tok in lab.lower() for tok in control_tokens)),
            labels[0],
        )
    if disease_label is None:
        remaining = [lab for lab in labels if lab != control_label]
        if comparison and comparison in label_to_paths and comparison != control_label:
            disease_label = comparison
        elif remaining:
            disease_label = remaining[0]
        else:
            raise RuntimeError("could not resolve a disease group distinct from control")
    return control_label, label_to_paths[control_label], disease_label, label_to_paths[disease_label]


def run_bacterial_motif_compare(
    *,
    project_path: Optional[str | Path] = None,
    output_dir: str | Path,
    comparison: Optional[str] = None,
    config: Optional[Dict[str, Any] | BacterialMotifCompareConfig] = None,
    control_dirs: Optional[Sequence[str | Path]] = None,
    disease_dirs: Optional[Sequence[str | Path]] = None,
    control_label: Optional[str] = None,
    disease_label: Optional[str] = None,
    csv_filename: str = COMPARE_CSV_FILENAME,
    results_filename: str = COMPARE_JSON_FILENAME,
) -> Dict[str, Any]:
    """Compare bacterial RM-motif methylation profiles across cohorts."""
    cfg = (
        config
        if isinstance(config, BacterialMotifCompareConfig)
        else BacterialMotifCompareConfig.from_resolved(config)
    )
    if control_dirs is not None and disease_dirs is not None:
        c_label = control_label or "control"
        d_label = disease_label or "disease"
        c_dirs = [str(p) for p in control_dirs]
        d_dirs = [str(p) for p in disease_dirs]
    else:
        if not project_path:
            raise RuntimeError(
                "run_bacterial_motif_compare requires project_path or explicit control_dirs/disease_dirs"
            )
        c_label, c_dirs, d_label, d_dirs = _resolve_two_groups_for_motifs(
            str(project_path), comparison
        )

    if not c_dirs or not d_dirs:
        raise RuntimeError("run_bacterial_motif_compare requires samples in both cohorts")

    all_dirs = list(c_dirs) + list(d_dirs)
    X, feature_ids, sample_ids = load_feature_matrix(
        all_dirs,
        kind=cfg.kind,
        transform="none",
        normalize="none",
        impute="none",
        missing_fill=float("nan"),
    )
    n_c = len(c_dirs)
    y = np.asarray([0] * n_c + [1] * len(d_dirs))
    X_c = X[:n_c]
    X_d = X[n_c:]

    p_vals: List[float] = []
    rows_raw: List[Dict[str, Any]] = []
    for j, fid in enumerate(feature_ids):
        col_c = X_c[:, j]
        col_d = X_d[:, j]
        c_mean, c_std, c_range, c_n = _group_stats(col_c)
        d_mean, d_std, d_range, d_n = _group_stats(col_d)
        delta = d_mean - c_mean
        t_stat, p_val = _welch_column(col_c, col_d)
        p_vals.append(p_val)
        context, motif_iupac, mod_pos = _parse_motif_id(fid)
        is_pv = (
            max(c_std, d_std) >= cfg.phasevarion_std_threshold
            or max(c_range, d_range) >= cfg.phasevarion_range_threshold
        )
        rows_raw.append(
            {
                "feature_id": fid,
                "context": context,
                "motif_iupac": motif_iupac,
                "mod_pos": mod_pos,
                "control_mean": c_mean,
                "disease_mean": d_mean,
                "control_std": c_std,
                "disease_std": d_std,
                "control_range": c_range,
                "disease_range": d_range,
                "control_n_present": c_n,
                "disease_n_present": d_n,
                "delta_methylation": delta,
                "t_stat": t_stat,
                "p_value": p_val,
                "is_phasevarion": bool(is_pv),
            }
        )

    fdrs = _benjamini_hochberg(p_vals)
    for row, fdr in zip(rows_raw, fdrs):
        row["bh_fdr"] = fdr
        row["rm_status"] = _classify_rm_status(
            control_mean=row["control_mean"],
            disease_mean=row["disease_mean"],
            delta=row["delta_methylation"],
            bh_fdr=fdr,
            is_phasevarion=row["is_phasevarion"],
            cfg=cfg,
        )

    df = pd.DataFrame(rows_raw)
    if not df.empty:
        df["abs_delta"] = df["delta_methylation"].abs()
        df = df.sort_values(["abs_delta", "feature_id"], ascending=[False, True]).drop(
            columns=["abs_delta"]
        )
        df = df.reset_index(drop=True)
        df.insert(0, "rank", np.arange(1, len(df) + 1))

    X_model = np.nan_to_num(X, nan=0.0)
    de_cfg = DeSelectConfig(
        kind=cfg.kind,
        feature_mode=cfg.feature_mode,
        classifier_method=cfg.classifier_method,
        cv_folds=cfg.cv_folds,
        random_state=cfg.random_state,
    )
    bal_acc_raw = _cross_validated_balanced_accuracy(X_model, y, de_cfg) if X_model.shape[1] > 0 else float("nan")
    balanced_accuracy = None if not math.isfinite(bal_acc_raw) else float(bal_acc_raw)

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / csv_filename
    df.to_csv(csv_path, index=False)

    n_differential = int(
        sum(
            1
            for r in rows_raw
            if r["rm_status"] in {"gain_in_disease", "loss_in_disease", "differential"}
        )
    )
    n_phasevarion = int(sum(1 for r in rows_raw if r["is_phasevarion"]))
    n_gain = int(sum(1 for r in rows_raw if r["rm_status"] == "gain_in_disease"))
    n_loss = int(sum(1 for r in rows_raw if r["rm_status"] == "loss_in_disease"))

    results: Dict[str, Any] = {
        "comparison": comparison or f"{c_label}_vs_{d_label}",
        "control_label": c_label,
        "disease_label": d_label,
        "n_control": len(c_dirs),
        "n_disease": len(d_dirs),
        "n_motifs_compared": len(feature_ids),
        "n_differential_motifs": n_differential,
        "n_phasevarion_motifs": n_phasevarion,
        "n_gain_motifs": n_gain,
        "n_loss_motifs": n_loss,
        "cross_strain_mode": bool(cfg.cross_strain_mode),
        "balanced_accuracy": balanced_accuracy,
        "motif_compare_csv": str(csv_path),
        "results_json": str(out_dir / results_filename),
        "feature_mode": "bacterial_motif",
        "sample_ids": list(sample_ids),
        "exported_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    (out_dir / results_filename).write_text(
        json.dumps(results, indent=2) + "\n", encoding="utf-8"
    )
    return results
