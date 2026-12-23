"""Unit tests for Stage 1 one-class natural-envelope & chemistry-calibration prototype."""

from __future__ import annotations

import json
from pathlib import Path

import h5py
import numpy as np

from omics_features.bacterial_envelope import (
    NaturalEnvelopeConfig,
    detect_sample_chemistry,
    estimate_chemistry_calibration,
    fit_natural_envelope,
    infer_chemistry_from_qc,
    infer_chemistry_from_references,
    run_bacterial_natural_envelope,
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

    cal_r9 = estimate_chemistry_calibration([0.08], [0.88], chemistry="R9.4.1")
    cal_r10 = estimate_chemistry_calibration([0.02], [0.98], chemistry="R10.4.1")

    def _r9_row(cond: str) -> dict[str, float]:
        d = cond_delta[cond]
        return {
            "m6A:GATC:2": float(np.clip(0.86 + rng.normal(0, 0.015), 0.0, 1.0)),
            "5mC:CCWGG:2": float(np.clip(0.87 + rng.normal(0, 0.015), 0.0, 1.0)),
            "m6A:NAT_RM1:2": float(np.clip(0.70 + d + rng.normal(0, 0.02), 0.0, 1.0)),
            "m4C:GCGGC:1": float(np.clip(0.72 + rng.normal(0, 0.02), 0.0, 1.0)),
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
            "m4C:GCGGC:1": 0.80,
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
    assert "m4C:GCGGC:1" in summary["envelope_motifs"]
    assert Path(summary["scores_csv"]).is_file()
    assert json.loads(Path(summary["summary_json"]).read_text(encoding="utf-8"))["claim_boundary"]

    by_id = {s["sample_id"]: s for s in summary["scores"]}
    assert by_id["LAB_CHEM_ONLY"]["decision"] == "in_natural_envelope"
    assert by_id["LAB_MG1655_WT_5kHz"]["decision"] == "outside_natural_envelope"
    assert "m6A:AACNNNNNNGTGC:2" in by_id["LAB_MG1655_WT_5kHz"]["novel_active_motifs"]
    assert "m6A:GCACNNNNNNGTT:3" in by_id["LAB_MG1655_WT_5kHz"]["novel_active_motifs"]
    assert "m6A:NAT_RM1:2" in by_id["LAB_MG1655_WT_5kHz"]["missing_conserved_motifs"]
    assert "m4C:GCGGC:1" in by_id["LAB_MG1655_WT_5kHz"]["missing_conserved_motifs"]
    assert h5py.is_hdf5(q_novel / "LAB_MG1655_WT_5kHz.motifs.h5")


def test_chemistry_detected_from_r9_r10_references_not_csv(tmp_path: Path) -> None:
    r9_ref = _write_motifs(
        tmp_path,
        "REF_MG1655_R9",
        {"m6A:GATC:2": 0.86, "5mC:CCWGG:2": 0.87, "m6A:NAT_RM1:2": 0.70},
    )
    r10_ref = _write_motifs(
        tmp_path,
        "REF_MG1655_R10",
        {"m6A:GATC:2": 0.96, "5mC:CCWGG:2": 0.98, "m6A:NAT_RM1:2": 0.78},
    )
    r9_sample = _write_motifs(
        tmp_path,
        "NEW_R9_LIKE",
        {"m6A:GATC:2": 0.85, "5mC:CCWGG:2": 0.88, "m6A:NAT_RM1:2": 0.69},
    )
    r10_sample = _write_motifs(
        tmp_path,
        "NEW_R10_LIKE",
        {"m6A:GATC:2": 0.97, "5mC:CCWGG:2": 0.97, "m6A:NAT_RM1:2": 0.77},
    )
    r9_profile = {"m6A:GATC:2": 0.86, "5mC:CCWGG:2": 0.87, "m6A:NAT_RM1:2": 0.70}
    r10_profile = {"m6A:GATC:2": 0.96, "5mC:CCWGG:2": 0.98, "m6A:NAT_RM1:2": 0.78}
    assert (
        infer_chemistry_from_references(
            list(r9_profile),
            np.asarray([0.85, 0.88, 0.69], dtype=np.float64),
            r9_profile=r9_profile,
            r10_profile=r10_profile,
        )
        == "R9.4.1"
    )
    cfg = {
        "r9_reference_dirs": [str(r9_ref)],
        "r10_reference_dirs": [str(r10_ref)],
    }
    assert detect_sample_chemistry(r9_sample, config=cfg) == "R9.4.1"
    assert detect_sample_chemistry(r10_sample, config=cfg) == "R10.4.1"


def test_project_runner_uses_partitions_references_and_motifs_h5(tmp_path: Path) -> None:
    rng = np.random.default_rng(11)
    conds = ["M9_25C", "M9_37C", "LB_37C", "M9_96h", "M9_42C"]

    def _natural_row(cond: str) -> dict[str, float]:
        delta = {"M9_25C": -0.04, "M9_37C": 0.0, "LB_37C": 0.06, "M9_96h": -0.08, "M9_42C": -0.16}[cond]
        return {
            "m6A:GATC:2": float(np.clip(0.86 + rng.normal(0, 0.01), 0.0, 1.0)),
            "5mC:CCWGG:2": float(np.clip(0.87 + rng.normal(0, 0.01), 0.0, 1.0)),
            "m6A:NAT_RM1:2": float(np.clip(0.70 + delta + rng.normal(0, 0.015), 0.0, 1.0)),
            "m4C:GCGGC:1": 0.72,
        }

    samples_root = tmp_path / "samples"
    samples_root.mkdir()
    refs_root = tmp_path / "references"
    refs_root.mkdir()
    r9_ref = _write_motifs(
        refs_root,
        "REF_MG1655_R9",
        {"m6A:GATC:2": 0.86, "5mC:CCWGG:2": 0.87, "m6A:NAT_RM1:2": 0.70},
    )
    r10_ref = _write_motifs(
        refs_root,
        "REF_MG1655_R10",
        {"m6A:GATC:2": 0.96, "5mC:CCWGG:2": 0.98, "m6A:AACNNNNNNGTGC:2": 0.92},
    )
    r9_wga = _write_motifs(
        refs_root,
        "CTRL_SC419_WGA",
        {"m6A:GATC:2": 0.08, "5mC:CCWGG:2": 0.10, "m6A:NAT_RM1:2": 0.09, "m4C:GCGGC:1": 0.11},
    )
    r10_wga = _write_motifs(
        refs_root,
        "CTRL_MG1655_WGA_5kHz",
        {"m6A:GATC:2": 0.02, "5mC:CCWGG:2": 0.03, "m6A:AACNNNNNNGTGC:2": 0.02},
    )

    natural_ids: list[str] = []
    train_ids: list[str] = []
    holdout_ids: list[str] = []
    meta_rows = ["sample_id,strain,growth_condition"]
    for strain in ("SC419", "SC452"):
        for cond in conds:
            sid = f"ENV_{strain}_{cond}"
            _write_motifs(samples_root, sid, _natural_row(cond))
            natural_ids.append(sid)
            meta_rows.append(f"{sid},{strain},{cond}")
            if cond == "M9_42C":
                holdout_ids.append(sid)
            else:
                train_ids.append(sid)
    for cond in conds:
        sid = f"ENV_SC469_{cond}"
        _write_motifs(samples_root, sid, _natural_row(cond))
        natural_ids.append(sid)
        holdout_ids.append(sid)
        meta_rows.append(f"{sid},SC469,{cond}")

    lab_id = "LAB_MG1655_WT_5kHz"
    _write_motifs(
        samples_root,
        lab_id,
        {
            "m6A:GATC:2": 0.96,
            "5mC:CCWGG:2": 0.98,
            "m6A:AACNNNNNNGTGC:2": 0.92,
            "m6A:GCACNNNNNNGTT:3": 0.95,
        },
    )
    meta_rows.append(f"{lab_id},MG1655,M9_37C")
    (tmp_path / "sample_metadata.csv").write_text("\n".join(meta_rows) + "\n", encoding="utf-8")
    (tmp_path / "laboratory_ids.csv").write_text(lab_id + "\n", encoding="utf-8")
    (tmp_path / "natural_ids.csv").write_text("\n".join(natural_ids) + "\n", encoding="utf-8")

    project = {
        "project_name": "envelope_stage1",
        "output_base": str(tmp_path / "out"),
        "samples_base_path": str(samples_root),
        "controls": {
            "label": "laboratory_propagated",
            "groups": [{"label": "laboratory", "sample_paths": ["laboratory_ids.csv"]}],
        },
        "diseases": {
            "label": "environmental_natural",
            "groups": [{"label": "environmental_natural", "sample_paths": ["natural_ids.csv"]}],
        },
        "comparisons": "control_vs_each_disease",
        "chromosomes": ["NC_000913.3"],
        "contexts": ["m6A", "m4C", "5mC"],
        "validation_partitions": {
            "development_train": [lab_id, *train_ids],
            "locked_test": holdout_ids,
        },
        "regulatory": {
            "primary_modality": "methylation",
            "primary_analyte": "bacterial_isolate",
        },
    }
    project_path = tmp_path / "project.json"
    project_path.write_text(json.dumps(project), encoding="utf-8")

    summary = run_bacterial_natural_envelope(
        project_path=project_path,
        output_dir=tmp_path / "envelope_out",
        config={
            "metadata_csv": "sample_metadata.csv",
            "apply_chemistry_calibration": True,
            "r9_reference_dirs": [str(r9_ref)],
            "r10_reference_dirs": [str(r10_ref)],
            "r9_wga_dirs": [str(r9_wga)],
            "r10_wga_dirs": [str(r10_wga)],
            "r9_bridge_dirs": [str(r9_ref)],
            "r10_bridge_dirs": [str(r10_ref)],
        },
    )
    assert summary["n_train"] == 8
    assert summary["n_holdout"] == 7
    assert summary["n_query"] == 1
    assert summary["feature_mode"] == "bacterial_natural_envelope"
    assert summary["chemistry_reference"]["r9_detected_from_references"] is True
    assert summary["chemistry_reference"]["r10_detected_from_references"] is True
    by_id = {s["sample_id"]: s for s in summary["scores"]}
    assert by_id[lab_id]["decision"] == "outside_natural_envelope"
    assert by_id[lab_id]["chemistry_applied"] == "R10.4.1"
    assert by_id[train_ids[0]]["chemistry_applied"] == "R9.4.1"
    assert "m4C:GCGGC:1" in summary["envelope_motifs"]
    assert "m4C:GCGGC:1" in by_id[lab_id]["missing_conserved_motifs"]
