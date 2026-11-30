"""hg38.beta pair decoding."""

from __future__ import annotations

from pathlib import Path

from methyl_deconv.benchmark.wgbs_beta_io import read_beta_pair, uxm_cpg_signal


def test_read_beta_pair_mc_not_exceed_cov(tmp_path: Path) -> None:
    path = tmp_path / "x.hg38.beta"
    path.write_bytes(bytes([5, 20]))  # methylated=5, coverage=20
    cov, mc = read_beta_pair(path, 1)
    assert cov == 20
    assert mc == 5
    assert 0.0 <= uxm_cpg_signal(cov, mc, "U") <= 1.0