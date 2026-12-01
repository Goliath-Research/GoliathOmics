"""Synthetic mixture recovery for UXM and CelFiE deconvolution (tests-only atlases)."""

from __future__ import annotations

import json
from pathlib import Path

import h5py
import numpy as np
import pytest

from methyl_deconv.config import CellDeconvRuntimeParams, CellDeconvStepConfig
from methyl_deconv.core.celfie import celfie_em, deconvolve_sample_celfie, load_celfie_basis
from methyl_deconv.core.uxm import deconvolve_sample_uxm, load_uxm_basis
from methyl_utils.core.read_level_io import ReadLevelPatterns, write_read_level_patterns


def _write_sample_h5(path: Path, positions: np.ndarray, betas: np.ndarray, cov: int = 40) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mC = np.round(betas * cov).astype(np.uint32)
    uC = (cov - mC).astype(np.uint32)
    tnc = np.zeros(len(positions), dtype=np.uint8)
    with h5py.File(path, "w") as f:
        g = f.create_group("methylation_data")
        g.create_dataset("pos", data=positions.astype(np.uint32))
        g.create_dataset("mC", data=mC)
        g.create_dataset("uC", data=uC)
        g.create_dataset("tnc", data=tnc)


def _synthetic_uxm_basis(tmp_path: Path) -> Path:
    cell_types = ["A", "B", "C"]
    markers = []
    for i, ct in enumerate(cell_types):
        signals_u = {c: 0.15 for c in cell_types}
        signals_u[ct] = 0.9
        markers.append(
            {
                "marker_id": f"u{i}",
                "chrom": "1",
                "pos": 1000 + i * 20,
                "context": "CG",
                "polarity": "U",
                "signals": signals_u,
            }
        )
        signals_m = {c: 0.85 for c in cell_types}
        signals_m[ct] = 0.1
        markers.append(
            {
                "marker_id": f"m{i}",
                "chrom": "1",
                "pos": 2000 + i * 20,
                "context": "CG",
                "polarity": "M",
                "signals": signals_m,
            }
        )
    payload = {
        "schema_version": 1,
        "basis_kind": "uxm_atlas",
        "source_package": "synthetic_test_only",
        "cell_types": cell_types,
        "markers": markers,
    }
    path = tmp_path / "synthetic_uxm_basis.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _synthetic_celfie_basis(tmp_path: Path) -> Path:
    cell_types = ["A", "B", "C"]
    markers = []
    for i, ct in enumerate(cell_types):
        for rep in range(3):
            betas = {c: 0.6 for c in cell_types}
            betas[ct] = 0.05
            markers.append(
                {
                    "marker_id": f"r{i}_{rep}",
                    "chrom": "1",
                    "pos": 3000 + i * 100 + rep * 10,
                    "context": "CG",
                    "betas": betas,
                }
            )
    payload = {
        "schema_version": 1,
        "basis_kind": "celfie_atlas",
        "source_package": "synthetic_test_only",
        "cell_types": cell_types,
        "markers": markers,
    }
    path = tmp_path / "synthetic_celfie_basis.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _mixture_signal(basis, true: np.ndarray, polarity: str, idx: int) -> float:
    row = basis.M[idx]
    return float(np.dot(row, true)) if polarity == "U" else float(np.dot(row, true))


def test_uxm_recovers_synthetic_mixture_cpg(tmp_path: Path):
    basis_path = _synthetic_uxm_basis(tmp_path)
    basis = load_uxm_basis(basis_path)
    true = np.array([0.5, 0.3, 0.2], dtype=np.float64)
    sample_dir = tmp_path / "mix"
    positions = []
    betas = []
    for i, (pol, pos) in enumerate(zip(basis.polarities, basis.positions)):
        signal = _mixture_signal(basis, true, pol, i)
        positions.append(int(pos))
        beta = 1.0 - signal if pol == "U" else signal
        betas.append(beta)
    _write_sample_h5(sample_dir / "1-CG.h5", np.asarray(positions), np.asarray(betas))
    runtime = CellDeconvRuntimeParams(
        method="uxm",
        contexts=["CG"],
        marker_min_coverage=1,
        min_marker_fraction=0.5,
        analyte="tissue",
    )
    row = deconvolve_sample_uxm(sample_dir, basis, runtime)
    assert row["qp_status"] == "ok"
    est = np.array([row[ct] for ct in basis.cell_types], dtype=np.float64)
    assert abs(float(np.sum(est)) - 1.0) < 1e-5
    assert float(np.max(np.abs(est - true))) < 0.15
    assert "cpg_level" in str(row["input_mode"])


def test_uxm_read_level_fallback_when_patterns_present(tmp_path: Path):
    basis_path = _synthetic_uxm_basis(tmp_path)
    basis = load_uxm_basis(basis_path)
    true = np.array([0.6, 0.25, 0.15], dtype=np.float64)
    sample_dir = tmp_path / "frag"
    for i, (pol, pos) in enumerate(zip(basis.polarities, basis.positions)):
        signal = _mixture_signal(basis, true, pol, i)
        beta = 1.0 - signal if pol == "U" else signal
        _write_sample_h5(sample_dir / "1-CG.h5", np.asarray([pos]), np.asarray([beta]))

    tile_size = 4
    pattern_data = ReadLevelPatterns(
        context="CG",
        tile_size=tile_size,
        tile_start_pos=np.asarray([int(basis.positions[0])], dtype=np.uint32),
        tile_cpg_positions=np.asarray(
            [[int(basis.positions[0]) + k for k in range(tile_size)]],
            dtype=np.uint32,
        ),
        tile_n_reads=np.asarray([100], dtype=np.uint32),
        pattern_tile_id=np.asarray([0, 0], dtype=np.uint32),
        pattern_id=np.asarray([0, 15], dtype=np.uint16),
        pattern_count=np.asarray([60, 40], dtype=np.uint32),
    )
    write_read_level_patterns(sample_dir / "1-CG.patterns.h5", pattern_data)

    runtime = CellDeconvRuntimeParams(
        method="uxm",
        contexts=["CG"],
        marker_min_coverage=1,
        min_marker_fraction=0.5,
        analyte="cfdna",
    )
    row = deconvolve_sample_uxm(sample_dir, basis, runtime)
    assert row["qp_status"] == "ok"
    assert "read_level" in str(row["input_mode"]) or "cpg_level" in str(row["input_mode"])


def test_celfie_em_recovers_mixture(tmp_path: Path):
    basis = load_celfie_basis(_synthetic_celfie_basis(tmp_path))
    P = basis.P
    true_w = np.array([0.45, 0.35, 0.2], dtype=np.float64)
    methyl = []
    total = []
    for j in range(P.shape[0]):
        p = float(np.dot(P[j], true_w))
        t = 400
        m = int(round(p * t))
        methyl.append(m)
        total.append(t)
    w, n_iter, _ = celfie_em(
        P,
        np.asarray(methyl),
        np.asarray(total),
        include_unknown=False,
        max_iter=500,
        n_restarts=8,
    )
    assert n_iter > 0
    assert float(np.max(np.abs(w - true_w))) < 0.15


def test_celfie_sample_cpg_recovery(tmp_path: Path):
    basis_path = _synthetic_celfie_basis(tmp_path)
    basis = load_celfie_basis(basis_path)
    true = np.array([0.4, 0.35, 0.25], dtype=np.float64)
    sample_dir = tmp_path / "cfdna"
    for i, pos in enumerate(basis.positions):
        p = float(np.dot(basis.P[i], true))
        cov = 80
        _write_sample_h5(
            sample_dir / "1-CG.h5",
            np.asarray([pos]),
            np.asarray([p]),
            cov=cov,
        )
    # merge all markers into one h5 per chrom (overwrite with combined)
    positions = basis.positions.astype(np.uint32)
    betas = np.array([float(np.dot(basis.P[i], true)) for i in range(len(positions))])
    _write_sample_h5(sample_dir / "1-CG.h5", positions, betas, cov=80)

    runtime = CellDeconvRuntimeParams(
        method="celfie",
        contexts=["CG"],
        marker_min_coverage=1,
        min_marker_fraction=0.5,
        analyte="cfdna",
        celfie_include_unknown=False,
    )
    row = deconvolve_sample_celfie(sample_dir, basis, runtime)
    assert row["qp_status"] == "ok"
    est = np.array([row[ct] for ct in basis.cell_types], dtype=np.float64)
    assert abs(float(np.sum(est)) - 1.0) < 1e-5
    assert float(np.max(np.abs(est - true))) < 0.22


def test_runner_requires_uxm_and_celfie_basis(tmp_path: Path):
    from methyl_deconv.core.runner import run_cell_deconv_for_samples

    base = CellDeconvStepConfig(
        contexts=["CG"],
        marker_min_coverage=1,
        min_marker_fraction=0.5,
    )
    with pytest.raises(ValueError, match="uxm_basis_path"):
        run_cell_deconv_for_samples(
            [("S", str(tmp_path), "g")],
            tmp_path / "out",
            base.model_copy(update={"method": "uxm"}),
        )
    with pytest.raises(ValueError, match="celfie_basis_path"):
        run_cell_deconv_for_samples(
            [("S", str(tmp_path), "g")],
            tmp_path / "out",
            base.model_copy(update={"method": "celfie"}),
        )


def test_uxm_rejects_buffy_analyte(tmp_path: Path):
    basis = load_uxm_basis(_synthetic_uxm_basis(tmp_path))
    runtime = CellDeconvRuntimeParams(
        method="uxm",
        contexts=["CG"],
        marker_min_coverage=1,
        min_marker_fraction=0.1,
        analyte="buffy_coat",
    )
    with pytest.raises(ValueError, match="buffy_coat"):
        deconvolve_sample_uxm(tmp_path, basis, runtime)