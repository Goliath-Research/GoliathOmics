"""Sanity checks for Loyfer synthetic mixture benchmarks."""

from __future__ import annotations

from pathlib import Path

import pytest

from methyl_deconv.benchmark.loyfer_loso import benchmark_loyfer_one_donor


@pytest.mark.integration
def test_one_donor_mixture_houseman_near_one_hot(tmp_path: Path) -> None:
    cache = tmp_path / "loyfer_cache"
    if not Path("/tmp/loyfer_bench/beta").is_dir():
        pytest.skip("needs cached GEO betas under /tmp/loyfer_bench/beta")
    row = benchmark_loyfer_one_donor(
        Path("/tmp/loyfer_bench"),
        bundle="immune",
        scenario="blood_like",
        cell_type="Blood-T",
    )
    assert row is not None
    assert row.method == "houseman_loso_beta"
    assert row.metrics["pearson"] > 0.9