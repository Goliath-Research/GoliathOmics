"""Regression: CelFiE production path with celfie_include_unknown=False."""

from __future__ import annotations

import json
from pathlib import Path

import h5py
import numpy as np
import pytest

from methyl_deconv.config import CellDeconvRuntimeParams
from methyl_deconv.core.celfie import deconvolve_sample_celfie, load_celfie_basis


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


def test_celfie_unknown_false_recovers_positive_pearson(tmp_path: Path) -> None:
    basis = load_celfie_basis(_synthetic_celfie_basis(tmp_path))
    true = np.array([0.4, 0.35, 0.25], dtype=np.float64)
    sample_dir = tmp_path / "mix"
    positions = basis.positions.astype(np.uint32)
    betas = np.array([float(np.dot(basis.P[i], true)) for i in range(len(positions))])
    _write_sample_h5(sample_dir / "1-CG.h5", positions, betas, cov=120)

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
    assert float(np.sum(est)) == pytest.approx(1.0, abs=1e-4)
    corr = float(np.corrcoef(true, est)[0, 1])
    assert corr > 0.85, f"unexpectedly low Pearson ({corr}) — check CelFiE weight mapping"