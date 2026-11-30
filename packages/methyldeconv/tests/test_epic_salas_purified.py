"""Salas EPIC purified reference sanity (requires cached GSE110554 signals)."""

from __future__ import annotations

from pathlib import Path

import pytest

from methyl_deconv.benchmark.epic_salas import benchmark_epic_purified

SIGNALS = Path.home() / ".cache" / "goliath" / "loyfer_bench" / "GSE110554_signals.txt.gz"
TMP_SIGNALS = Path("/tmp/loyfer_bench/GSE110554_signals.txt.gz")


@pytest.mark.slow
def test_epic_purified_houseman_one_hot() -> None:
    cache = SIGNALS.parent if SIGNALS.is_file() else TMP_SIGNALS.parent
    if not (SIGNALS.is_file() or TMP_SIGNALS.is_file()):
        pytest.skip("GSE110554 signals not cached; run benchmark once to download")
    rows = benchmark_epic_purified(cache, min_one_hot=0.75, beta_mode="noob")
    assert len(rows) >= 30
    max_fracs = [r.metrics["one_hot_max"] for r in rows]
    assert sum(1 for v in max_fracs if v >= 0.75) >= len(max_fracs) - 2