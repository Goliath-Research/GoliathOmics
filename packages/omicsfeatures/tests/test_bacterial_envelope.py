"""Unit tests for Stage 1 one-class natural-envelope & chemistry-calibration prototype."""

from __future__ import annotations

import json
from pathlib import Path

import h5py
import numpy as np

from omics_features.bacterial_envelope import (
    NaturalEnvelopeConfig,
    estimate_chemistry_calibration,
    fit_natural_envelope,
    infer_chemistry_from_qc,
    run_natural_envelope_bringup,
)
from omics_features.feature_store import write_sample_features


def _write_motifs(tmp: Path, sample_id: str, values: dict[str, float]) -> Path:
    d = tmp / sample_id
    d.mkdir(parents=True, exist_ok=True)
    write_sample_features(
        sample_dir=d,
        sample_id=sample_id,
        kind="motifs",
        values=values,
        source="test",
    )
    return d


def test_chemistry_calibration_floor_ceiling_bridge_and_mask() -> None:
    assert infer_chemistry_from_qc(23.71) == "R9.4.1"
    assert infer_chemistry_from_qc(42.93) == "R10.4.1"
    assert infer_chemistry_from_qc(0.0) == "unknown"

    cal = estimate_chemistry_calibration(
        wga_values=[0.08, 0.10, 0.12],
        housekeeping_values=[0.88, 0.90, 0.92],
        chemistry="R10.4.1",
        bridge_r10={"m6A:AACNNNNNNGTGC:2": 0.95},
        bridge_r9={"m6A:AACNNNNNNGTGC:2": 0.85},
        excluded_marks=("m4C",),
    )
    fids = ["m6A:GATC:2", "5mC:CCWGG:2", "m6A:AACNNNNNNGTGC:2", "m4C:CCCC:2"]
    vals = np.asarray([0.90, 0.10, 0.90, 0.70], dtype=np.float64)
    out = cal.calibrate_vector(fids, vals)

    assert np.isclose(out[0], 1.0)
    assert np.isclose(out[1], 0.0)
    assert np.isclose(out[2], 0.90)  # (0.90-0.10)/0.80 - (0.95-0.85) = 0.90
    assert np.isnan(out[3])  # m4C masked


def test_within_strain_condition_shifts_and_metadata_free_inference() -> None:
    fids = ["m6A:GATC:2", "5mC:CCWGG:2", "m6A:RM_COND:2"]
    # Baseline M9_37C is ~0.60 on RM_COND; M9_42C drops by ~0.35 across both strains.
    X = np.asarray(
        [
            [0.95, 0.96, 0.60],  # SC419 M9_37C
            [0.94, 0.95, 0.25],  # SC419 M9_42C
            [0.96, 0.97, 0.58],  # SC452 M9_37C
            [0.95, 0.96, 0.23],  # SC452 M9_42C
        ],
        dtype=np.float64,
    )
    model = fit_natural_envelope(
        X,
        fids,
        strains=["SC419", "SC419", "SC452", "SC452"],
        conditions=["M9_37C", "M9_42C", "M9_37C", "M9_42C"],
        config=NaturalEnvelopeConfig(baseline_condition="M9_37C"),
    )
    assert np.isclose(model.condition_shifts["M9_42C"][2], -0.35)

    # Held-out strain SC469 at 42C scored WITHOUT condition metadata
    sc = model.score_sample(
        "ENV_SC469_42",
        fids,
        np.asarray([0.95, 0.96, 0.24], dtype=np.float64),
        group="natural_holdout",
        condition=None,
    )
    assert sc.best_inferred_condition == "M9_42C"
    assert sc.decision == "in_natural_envelope"


def test_stage1_1_vs_18_envelope_and_real_h5_roundtrip(tmp_path: Path) -> None:
    rng = np.random.default_rng(7)
    conds = ["M9_25C", "M9_37C", "M9_37C", "LB_37C", "M9_96h"]
    cond_delta = {"M9_25C": -0.05, "M9_37C": 0.0, "LB_37C": 0.08, "M9_96h": -0.10, "M9_42C": -0.18}

    cal_r9 = estimate_chemistry_calibration([0.08], [0.88], chemistry="R9.4.1", excluded_marks=("m4C",))
    cal_r10 = estimate_chemistry_calibration([0.02], [0.98], chemistry="R10.4.1", excluded_marks=("m4C",))

    def _r9_row(cond: str) -> dict[str, float]:
        d = cond_delta[cond]
        return {
            "m6A:GATC:2": float(np.clip(0.86 + rng.normal(0, 0.015), 0.0, 1.0)),
            "5mC:CCWGG:2": float(np.clip(0.87 + rng.normal(0, 0.015), 0.0, 1.0)),
            "m6A:NAT_RM1:2": float(np.clip(0.70 + d + rng.normal(0, 0.02), 0.0, 1.0)),
            "m4C:NOISE:1": float(np.clip(0.40 + rng.normal(0, 0.1), 0.0, 1.0)),
        }

    train_dirs: list[Path] = []
    train_strains: list[str] = []
    train_conds: list[str] = []
    for strain in ("SC419", "SC452"):
        for idx, cond in enumerate(conds):
            sid = f"ENV_{strain}_{cond}_{idx}"
            train_dirs.append(_write_motifs(tmp_path, sid, _r9_row(cond)))
            train_strains.append(strain)
            train_conds.append(cond)

    # 8 locked holdouts: 42C on SC419/SC452 + all 6 conditions on SC469
    holdout_dirs: list[Path] = []
    for strain in ("SC419", "SC452"):
        holdout_dirs.append(_write_motifs(tmp_path, f"ENV_{strain}_M9_42C", _r9_row("M9_42C")))
    for idx, cond in enumerate(conds + ["M9_42C"]):
        holdout_dirs.append(_write_motifs(tmp_path, f"ENV_SC469_{cond}_{idx}", _r9_row(cond)))

    # Query 1: same natural profile shifted to R10.4.1 chemistry scale -> stays in envelope after calibration
    q_same = _write_motifs(
        tmp_path,
        "LAB_CHEM_ONLY",
        {
            "m6A:GATC:2": 0.96,
            "5mC:CCWGG:2": 0.98,
            "m6A:NAT_RM1:2": 0.77,
            "m4C:NOISE:1": 0.01,
        },
    )
    # Query 2: LAB_MG1655-like profile with novel EcoKI Type I motifs -> flagged outside envelope
    q_novel = _write_motifs(
        tmp_path,
        "LAB_MG1655_WT_5kHz",
        {
            "m6A:GATC:2": 0.96,
            "5mC:CCWGG:2": 0.98,
            "m6A:AACNNNNNNGTGC:2": 0.92,
            "m6A:GCACNNNNNNGTT:3": 0.95,
        },
    )

    out_dir = tmp_path / "envelope_out"
    summary = run_natural_envelope_bringup(
        natural_train_dirs=train_dirs,
        natural_holdout_dirs=holdout_dirs,
        query_dirs=[q_same, q_novel],
        train_strains=train_strains,
        train_conditions=train_conds,
        train_calibrations=[cal_r9] * len(train_dirs),
        holdout_calibrations=[cal_r9] * len(holdout_dirs),
        query_calibrations=[cal_r10, cal_r10],
        output_dir=out_dir,
    )

    assert summary["n_train"] == 10
    assert summary["n_holdout"] == 8
    assert summary["n_query"] == 2
    assert "m4C:NOISE:1" not in summary["envelope_motifs"]
    assert Path(summary["scores_csv"]).is_file()
    assert json.loads(Path(summary["summary_json"]).read_text(encoding="utf-8"))["claim_boundary"]

    by_id = {s["sample_id"]: s for s in summary["scores"]}
    assert by_id["LAB_CHEM_ONLY"]["decision"] == "in_natural_envelope"
    assert by_id["LAB_MG1655_WT_5kHz"]["decision"] == "outside_natural_envelope"
    assert "m6A:AACNNNNNNGTGC:2" in by_id["LAB_MG1655_WT_5kHz"]["novel_active_motifs"]
    assert "m6A:GCACNNNNNNGTT:3" in by_id["LAB_MG1655_WT_5kHz"]["novel_active_motifs"]
    assert "m6A:NAT_RM1:2" in by_id["LAB_MG1655_WT_5kHz"]["missing_conserved_motifs"]
    assert h5py.is_hdf5(q_novel / "LAB_MG1655_WT_5kHz.motifs.h5")
