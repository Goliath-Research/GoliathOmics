"""Stage 1 one-class natural-envelope and R9/R10 chemistry-calibration prototype.

Designed for the DHS271-002 Phase I bring-up lock (n_lab=1 vs. n_natural=18 across
six growth conditions). Uses only stdlib, NumPy, and h5py (via ``feature_store``)
so it runs identically inside GoliathOmics and GoliathAlign environments.

A one-class natural-envelope score is a feasibility and nuisance-calibration tool —
not a validated two-class origin classifier. Upgrading to a supervised residual
classifier requires the matched multi-strain, multi-condition laboratory panel
(18 vs. 18).
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import h5py
import numpy as np

from .feature_store import find_feature_h5, read_feature_datasets

ENVELOPE_CSV_FILENAME = "bacterial_envelope_scores.csv"
ENVELOPE_JSON_FILENAME = "bacterial_envelope_summary.json"
CLAIM_BOUNDARY = (
    "Stage 1 one-class natural-envelope feasibility score (n_lab=1). "
    "Not a validated two-class origin classifier."
)


def _motif_context(feature_id: str) -> str:
    return str(feature_id).split(":", 1)[0]


def infer_chemistry_from_qc(median_qscore: float) -> str:
    """Infer sequencing chemistry tier from per-read median Phred Q-score."""
    if not np.isfinite(median_qscore) or median_qscore <= 0.0:
        return "unknown"
    return "R10.4.1" if median_qscore >= 30.0 else "R9.4.1"


@dataclass(frozen=True)
class ChemistryCalibration:
    """Per-chemistry floor/ceiling calibration and optional matched-strain bridge."""

    chemistry: str = "unknown"
    wga_floor: float = 0.0
    housekeeping_ceiling: float = 1.0
    bridge_offsets: Dict[str, float] = field(default_factory=dict)
    excluded_marks: Tuple[str, ...] = ()

    def calibrate_vector(
        self, feature_ids: Sequence[str], values: np.ndarray
    ) -> np.ndarray:
        """Apply floor/ceiling scaling, subtract bridge offsets, and mask marks."""
        raw = np.asarray(values, dtype=np.float64)
        span = max(float(self.housekeeping_ceiling - self.wga_floor), 1e-6)
        out = np.full(raw.shape, np.nan, dtype=np.float64)
        excluded = set(self.excluded_marks)
        for j, fid in enumerate(feature_ids):
            if _motif_context(fid) in excluded:
                continue
            v = raw[j]
            if not np.isfinite(v):
                continue
            scaled = (v - self.wga_floor) / span
            if fid in self.bridge_offsets:
                scaled -= float(self.bridge_offsets[fid])
            out[j] = float(np.clip(scaled, 0.0, 1.0))
        return out


def estimate_chemistry_calibration(
    wga_values: Sequence[float],
    housekeeping_values: Sequence[float],
    *,
    chemistry: str = "unknown",
    bridge_r10: Optional[Mapping[str, float]] = None,
    bridge_r9: Optional[Mapping[str, float]] = None,
    excluded_marks: Tuple[str, ...] = (),
) -> ChemistryCalibration:
    """Estimate WGA zero floor, Dam/Dcm ceiling, and optional R10-R9 bridge offsets."""
    wga_arr = np.asarray(wga_values, dtype=np.float64)
    wga_valid = wga_arr[np.isfinite(wga_arr)]
    floor = float(np.median(wga_valid)) if wga_valid.size > 0 else 0.0

    hk_arr = np.asarray(housekeeping_values, dtype=np.float64)
    hk_valid = hk_arr[np.isfinite(hk_arr)]
    ceiling = float(np.median(hk_valid)) if hk_valid.size > 0 else 1.0
    if ceiling <= floor:
        ceiling = floor + 1e-6

    offsets: Dict[str, float] = {}
    if bridge_r10 and bridge_r9:
        for fid in sorted(set(bridge_r10) & set(bridge_r9)):
            v10 = float(bridge_r10[fid])
            v9 = float(bridge_r9[fid])
            if np.isfinite(v10) and np.isfinite(v9):
                offsets[fid] = v10 - v9

    return ChemistryCalibration(
        chemistry=chemistry,
        wga_floor=floor,
        housekeeping_ceiling=ceiling,
        bridge_offsets=offsets,
        excluded_marks=tuple(excluded_marks),
    )


@dataclass(frozen=True)
class NaturalEnvelopeConfig:
    """Configuration for the Stage 1 natural-envelope anomaly prototype."""

    min_scale: float = 0.05
    active_threshold: float = 0.5
    in_dist_z: float = 2.0
    anomaly_z: float = 3.5
    min_shared_motifs: int = 1
    baseline_condition: str = "M9_37C"
    housekeeping_motifs: Tuple[str, ...] = ("m6A:GATC:2", "5mC:CCWGG:2")
    excluded_marks: Tuple[str, ...] = ("m4C",)


@dataclass(frozen=True)
class EnvelopeScore:
    """Per-sample score against the natural-isolate methylation envelope."""

    sample_id: str
    group: str
    distance: float
    in_dist_threshold: float
    anomaly_threshold: float
    decision: str
    best_inferred_condition: str
    n_shared_motifs: int
    novel_active_motifs: Tuple[str, ...]
    missing_conserved_motifs: Tuple[str, ...]
    chemistry_applied: str
    claim_boundary: str = CLAIM_BOUNDARY

    def to_dict(self) -> Dict[str, Any]:
        return {
            "sample_id": self.sample_id,
            "group": self.group,
            "distance": None if not np.isfinite(self.distance) else round(float(self.distance), 6),
            "in_dist_threshold": round(float(self.in_dist_threshold), 6),
            "anomaly_threshold": round(float(self.anomaly_threshold), 6),
            "decision": self.decision,
            "best_inferred_condition": self.best_inferred_condition,
            "n_shared_motifs": int(self.n_shared_motifs),
            "novel_active_motifs": list(self.novel_active_motifs),
            "missing_conserved_motifs": list(self.missing_conserved_motifs),
            "chemistry_applied": self.chemistry_applied,
            "claim_boundary": self.claim_boundary,
        }


def _safe_nanmedian(arr: np.ndarray, *, axis: int = 0) -> np.ndarray:
    """Compute column-wise median without RuntimeWarning on all-NaN columns."""
    out = np.full(arr.shape[1 - axis], np.nan, dtype=np.float64)
    if axis == 0:
        for j in range(arr.shape[1]):
            col = arr[:, j]
            valid = col[np.isfinite(col)]
            if valid.size > 0:
                out[j] = float(np.median(valid))
    else:
        for i in range(arr.shape[0]):
            row = arr[i, :]
            valid = row[np.isfinite(row)]
            if valid.size > 0:
                out[i] = float(np.median(valid))
    return out


def _safe_nanmean(arr: np.ndarray, *, axis: int = 0) -> np.ndarray:
    out = np.full(arr.shape[1 - axis], np.nan, dtype=np.float64)
    if axis == 0:
        for j in range(arr.shape[1]):
            col = arr[:, j]
            valid = col[np.isfinite(col)]
            if valid.size > 0:
                out[j] = float(np.mean(valid))
    else:
        for i in range(arr.shape[0]):
            row = arr[i, :]
            valid = row[np.isfinite(row)]
            if valid.size > 0:
                out[i] = float(np.mean(valid))
    return out


def _safe_nanstd(arr: np.ndarray, *, axis: int = 0, ddof: int = 1) -> np.ndarray:
    out = np.zeros(arr.shape[1 - axis], dtype=np.float64)
    if axis == 0:
        for j in range(arr.shape[1]):
            col = arr[:, j]
            valid = col[np.isfinite(col)]
            if valid.size > ddof:
                out[j] = float(np.std(valid, ddof=ddof))
    else:
        for i in range(arr.shape[0]):
            row = arr[i, :]
            valid = row[np.isfinite(row)]
            if valid.size > ddof:
                out[i] = float(np.std(valid, ddof=ddof))
    return out


def _rms_z_distance(vec: np.ndarray, center: np.ndarray, scale: np.ndarray) -> Tuple[float, int]:
    mask = np.isfinite(vec) & np.isfinite(center) & np.isfinite(scale) & (scale > 0.0)
    n_shared = int(np.sum(mask))
    if n_shared == 0:
        return float("nan"), 0
    z = (vec[mask] - center[mask]) / scale[mask]
    return float(np.sqrt(np.mean(z * z))), n_shared


def _apply_excluded_marks(
    feature_ids: Sequence[str],
    values: np.ndarray,
    excluded_marks: Tuple[str, ...],
) -> np.ndarray:
    out = np.asarray(values, dtype=np.float64).copy()
    excluded = set(excluded_marks)
    for j, fid in enumerate(feature_ids):
        if _motif_context(fid) in excluded:
            out[j] = np.nan
    return out


@dataclass
class NaturalEnvelopeModel:
    """One-class natural-isolate methylation envelope with within-strain condition shifts."""

    feature_ids: List[str]
    center: np.ndarray
    scale: np.ndarray
    presence_rate: np.ndarray
    condition_shifts: Dict[str, np.ndarray]
    train_distances: np.ndarray
    in_dist_threshold: float
    anomaly_threshold: float
    config: NaturalEnvelopeConfig

    def score_sample(
        self,
        sample_id: str,
        feature_ids: Sequence[str],
        values: np.ndarray,
        *,
        group: str = "query",
        calibration: Optional[ChemistryCalibration] = None,
        condition: Optional[str] = None,
    ) -> EnvelopeScore:
        chem_label = calibration.chemistry if calibration is not None else "none"
        vals = (
            calibration.calibrate_vector(feature_ids, values)
            if calibration is not None
            else _apply_excluded_marks(feature_ids, values, self.config.excluded_marks)
        )
        # Ensure model-level excluded_marks are always respected even if calibration omits them.
        vals = _apply_excluded_marks(feature_ids, vals, self.config.excluded_marks)

        by_id = {str(fid): float(vals[j]) for j, fid in enumerate(feature_ids)}
        vec = np.asarray([by_id.get(fid, np.nan) for fid in self.feature_ids], dtype=np.float64)
        hk_set = set(self.config.housekeeping_motifs)
        env_set = set(self.feature_ids)

        # Novel active motifs: active in query, non-housekeeping, absent or rare (<0.1) in natural envelope.
        novel: List[str] = []
        for fid, v in sorted(by_id.items()):
            if _motif_context(fid) in self.config.excluded_marks or fid in hk_set:
                continue
            if not np.isfinite(v) or v < self.config.active_threshold:
                continue
            if fid not in env_set:
                novel.append(fid)
            else:
                j = self.feature_ids.index(fid)
                if float(self.presence_rate[j]) < 0.1:
                    novel.append(fid)

        # Missing conserved motifs: conserved (>=0.9) in natural envelope, non-housekeeping, absent/low (<0.2) in query.
        missing: List[str] = []
        for j, fid in enumerate(self.feature_ids):
            if fid in hk_set:
                continue
            if float(self.presence_rate[j]) >= 0.9:
                v = by_id.get(fid, np.nan)
                if not np.isfinite(v) or v < 0.2:
                    missing.append(fid)

        # Distance calculation with condition shift subtraction.
        if condition is not None and condition in self.condition_shifts:
            adj = vec - self.condition_shifts[condition]
            dist, n_shared = _rms_z_distance(adj, self.center, self.scale)
            best_cond = condition
        elif self.condition_shifts:
            best_cond = self.config.baseline_condition
            best_dist = float("nan")
            best_n = 0
            candidates: List[Tuple[str, np.ndarray]] = [
                (self.config.baseline_condition, np.zeros_like(self.center))
            ]
            for cond_name in sorted(self.condition_shifts):
                if cond_name != self.config.baseline_condition:
                    candidates.append((cond_name, self.condition_shifts[cond_name]))
            for cond_name, shift in candidates:
                d_c, n_c = _rms_z_distance(vec - shift, self.center, self.scale)
                if n_c > 0 and (not np.isfinite(best_dist) or d_c < best_dist):
                    best_dist = d_c
                    best_cond = cond_name
                    best_n = n_c
            dist, n_shared = best_dist, best_n
        else:
            dist, n_shared = _rms_z_distance(vec, self.center, self.scale)
            best_cond = condition or "none"

        if n_shared < self.config.min_shared_motifs or not np.isfinite(dist):
            decision = "abstain"
        elif dist > self.anomaly_threshold or bool(novel) or bool(missing):
            decision = "outside_natural_envelope"
        elif dist > self.in_dist_threshold:
            decision = "abstain"
        else:
            decision = "in_natural_envelope"

        return EnvelopeScore(
            sample_id=str(sample_id),
            group=str(group),
            distance=float(dist),
            in_dist_threshold=float(self.in_dist_threshold),
            anomaly_threshold=float(self.anomaly_threshold),
            decision=decision,
            best_inferred_condition=best_cond,
            n_shared_motifs=n_shared,
            novel_active_motifs=tuple(novel),
            missing_conserved_motifs=tuple(missing),
            chemistry_applied=chem_label,
        )


def fit_natural_envelope(
    X: np.ndarray,
    feature_ids: Sequence[str],
    *,
    strains: Optional[Sequence[str]] = None,
    conditions: Optional[Sequence[str]] = None,
    calibrations: Optional[Sequence[Optional[ChemistryCalibration]]] = None,
    config: Optional[NaturalEnvelopeConfig] = None,
) -> NaturalEnvelopeModel:
    """Fit a Stage 1 one-class natural-isolate envelope and within-strain condition shifts."""
    cfg = config or NaturalEnvelopeConfig()
    X_raw = np.asarray(X, dtype=np.float64)
    if X_raw.ndim != 2:
        raise ValueError(f"Expected 2D matrix (n_samples, n_features), got shape {X_raw.shape}")
    n_samples, n_feat = X_raw.shape
    if n_samples == 0:
        raise ValueError("fit_natural_envelope requires at least one natural training sample")
    if len(feature_ids) != n_feat:
        raise ValueError("len(feature_ids) must match X.shape[1]")

    keep_idx = [j for j, fid in enumerate(feature_ids) if _motif_context(fid) not in set(cfg.excluded_marks)]
    kept_ids = [str(feature_ids[j]) for j in keep_idx]
    if not kept_ids:
        raise ValueError("No motifs remain after applying excluded_marks")

    X_cal = np.full((n_samples, len(kept_ids)), np.nan, dtype=np.float64)
    for i in range(n_samples):
        cal = calibrations[i] if calibrations is not None else None
        row = (
            cal.calibrate_vector(feature_ids, X_raw[i])
            if cal is not None
            else _apply_excluded_marks(feature_ids, X_raw[i], cfg.excluded_marks)
        )
        X_cal[i] = row[keep_idx]

    # Estimate within-strain condition shifts relative to baseline_condition (cancels strain & chemistry).
    condition_shifts: Dict[str, np.ndarray] = {}
    if strains is not None and conditions is not None:
        if len(strains) != n_samples or len(conditions) != n_samples:
            raise ValueError("strains and conditions must have length n_samples")
        by_sc: Dict[Tuple[str, str], List[np.ndarray]] = {}
        unique_strains = sorted(set(strains))
        unique_conds = sorted(set(conditions))
        for i in range(n_samples):
            by_sc.setdefault((str(strains[i]), str(conditions[i])), []).append(X_cal[i])

        baseline_by_strain: Dict[str, np.ndarray] = {}
        for st in unique_strains:
            key = (st, cfg.baseline_condition)
            if key in by_sc:
                baseline_by_strain[st] = _safe_nanmean(np.vstack(by_sc[key]), axis=0)

        for cond in unique_conds:
            if cond == cfg.baseline_condition:
                condition_shifts[cond] = np.zeros(len(kept_ids), dtype=np.float64)
                continue
            deltas: List[np.ndarray] = []
            for st in unique_strains:
                key = (st, cond)
                if key in by_sc and st in baseline_by_strain:
                    cond_mean = _safe_nanmean(np.vstack(by_sc[key]), axis=0)
                    deltas.append(cond_mean - baseline_by_strain[st])
            if deltas:
                shift = _safe_nanmean(np.vstack(deltas), axis=0)
                shift = np.where(np.isfinite(shift), shift, 0.0)
                condition_shifts[cond] = shift

    # Residualize training matrix by estimated condition shifts before computing envelope center/scale.
    X_adj = X_cal.copy()
    if conditions is not None and condition_shifts:
        for i in range(n_samples):
            c = str(conditions[i])
            if c in condition_shifts:
                X_adj[i] = X_adj[i] - condition_shifts[c]

    center = _safe_nanmedian(X_adj, axis=0)
    center = np.where(np.isfinite(center), center, 0.0)
    std = _safe_nanstd(X_adj, axis=0, ddof=1)
    scale = np.maximum(std, float(cfg.min_scale))

    presence_rate = np.zeros(len(kept_ids), dtype=np.float64)
    for j in range(len(kept_ids)):
        col = X_cal[:, j]
        valid = col[np.isfinite(col)]
        if valid.size > 0:
            presence_rate[j] = float(np.mean(valid >= cfg.active_threshold))

    train_dists: List[float] = []
    for i in range(n_samples):
        d_i, _ = _rms_z_distance(X_adj[i], center, scale)
        train_dists.append(d_i if np.isfinite(d_i) else 0.0)
    train_dist_arr = np.asarray(train_dists, dtype=np.float64)

    return NaturalEnvelopeModel(
        feature_ids=kept_ids,
        center=center,
        scale=scale,
        presence_rate=presence_rate,
        condition_shifts=condition_shifts,
        train_distances=train_dist_arr,
        in_dist_threshold=float(cfg.in_dist_z),
        anomaly_threshold=float(cfg.anomaly_z),
        config=cfg,
    )


def _read_motifs_dir(sample_dir: str | Path, *, kind: str = "motifs") -> Tuple[str, List[str], np.ndarray]:
    path = find_feature_h5(sample_dir, kind=kind)
    if path is None:
        raise FileNotFoundError(f"No *.{kind}.h5 found under {sample_dir}")
    suffix = f".{kind}.h5"
    sample_id = path.name[: -len(suffix)] if path.name.endswith(suffix) else path.stem
    with h5py.File(path, "r") as fh:
        fids, vals = read_feature_datasets(fh)
    return sample_id, [str(f) for f in fids], np.asarray(vals, dtype=np.float64)


def run_natural_envelope_bringup(
    *,
    natural_train_dirs: Sequence[str | Path],
    output_dir: str | Path,
    natural_holdout_dirs: Sequence[str | Path] = (),
    query_dirs: Sequence[str | Path] = (),
    train_strains: Optional[Sequence[str]] = None,
    train_conditions: Optional[Sequence[str]] = None,
    holdout_conditions: Optional[Sequence[Optional[str]]] = None,
    query_conditions: Optional[Sequence[Optional[str]]] = None,
    train_calibrations: Optional[Sequence[Optional[ChemistryCalibration]]] = None,
    holdout_calibrations: Optional[Sequence[Optional[ChemistryCalibration]]] = None,
    query_calibrations: Optional[Sequence[Optional[ChemistryCalibration]]] = None,
    config: Optional[NaturalEnvelopeConfig] = None,
    kind: str = "motifs",
) -> Dict[str, Any]:
    """Fit Stage 1 natural envelope from ``.motifs.h5`` files and score holdouts/queries."""
    cfg = config or NaturalEnvelopeConfig()
    if not natural_train_dirs:
        raise ValueError("natural_train_dirs must be non-empty")

    train_records = [_read_motifs_dir(d, kind=kind) for d in natural_train_dirs]
    union_fids = sorted({fid for _, fids, _ in train_records for fid in fids})
    X_train = np.full((len(train_records), len(union_fids)), np.nan, dtype=np.float64)
    fid_idx = {fid: j for j, fid in enumerate(union_fids)}
    for i, (_sid, fids, vals) in enumerate(train_records):
        for fid, v in zip(fids, vals):
            X_train[i, fid_idx[fid]] = float(v)

    model = fit_natural_envelope(
        X_train,
        union_fids,
        strains=train_strains,
        conditions=train_conditions,
        calibrations=train_calibrations,
        config=cfg,
    )

    scores: List[EnvelopeScore] = []
    for i, (sid, fids, vals) in enumerate(train_records):
        cal = train_calibrations[i] if train_calibrations is not None else None
        cond = train_conditions[i] if train_conditions is not None else None
        scores.append(
            model.score_sample(sid, fids, vals, group="natural_train", calibration=cal, condition=cond)
        )

    holdout_scores: List[EnvelopeScore] = []
    for i, d in enumerate(natural_holdout_dirs):
        sid, fids, vals = _read_motifs_dir(d, kind=kind)
        cal = holdout_calibrations[i] if holdout_calibrations is not None else None
        cond = holdout_conditions[i] if holdout_conditions is not None else None
        sc = model.score_sample(sid, fids, vals, group="natural_holdout", calibration=cal, condition=cond)
        holdout_scores.append(sc)
        scores.append(sc)

    query_scores: List[EnvelopeScore] = []
    for i, d in enumerate(query_dirs):
        sid, fids, vals = _read_motifs_dir(d, kind=kind)
        cal = query_calibrations[i] if query_calibrations is not None else None
        cond = query_conditions[i] if query_conditions is not None else None
        sc = model.score_sample(sid, fids, vals, group="query", calibration=cal, condition=cond)
        query_scores.append(sc)
        scores.append(sc)

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / ENVELOPE_CSV_FILENAME
    json_path = out_dir / ENVELOPE_JSON_FILENAME

    fieldnames = [
        "sample_id",
        "group",
        "distance",
        "in_dist_threshold",
        "anomaly_threshold",
        "decision",
        "best_inferred_condition",
        "n_shared_motifs",
        "novel_active_motifs",
        "missing_conserved_motifs",
        "chemistry_applied",
    ]
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for sc in scores:
            row = sc.to_dict()
            writer.writerow(
                {
                    "sample_id": row["sample_id"],
                    "group": row["group"],
                    "distance": "" if row["distance"] is None else row["distance"],
                    "in_dist_threshold": row["in_dist_threshold"],
                    "anomaly_threshold": row["anomaly_threshold"],
                    "decision": row["decision"],
                    "best_inferred_condition": row["best_inferred_condition"],
                    "n_shared_motifs": row["n_shared_motifs"],
                    "novel_active_motifs": ";".join(row["novel_active_motifs"]),
                    "missing_conserved_motifs": ";".join(row["missing_conserved_motifs"]),
                    "chemistry_applied": row["chemistry_applied"],
                }
            )

    def _rate(items: Sequence[EnvelopeScore], label: str) -> Optional[float]:
        if not items:
            return None
        return round(sum(1 for s in items if s.decision == label) / len(items), 6)

    summary: Dict[str, Any] = {
        "stage": "stage1_one_class_natural_envelope",
        "claim_boundary": CLAIM_BOUNDARY,
        "n_train": len(train_records),
        "n_holdout": len(holdout_scores),
        "n_query": len(query_scores),
        "envelope_motifs": list(model.feature_ids),
        "excluded_marks": list(cfg.excluded_marks),
        "learned_conditions": sorted(model.condition_shifts.keys()),
        "holdout_in_envelope_rate": _rate(holdout_scores, "in_natural_envelope"),
        "holdout_abstain_rate": _rate(holdout_scores, "abstain"),
        "holdout_false_alarm_rate": _rate(holdout_scores, "outside_natural_envelope"),
        "scores_csv": str(csv_path),
        "summary_json": str(json_path),
        "scores": [s.to_dict() for s in scores],
        "exported_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    json_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary
