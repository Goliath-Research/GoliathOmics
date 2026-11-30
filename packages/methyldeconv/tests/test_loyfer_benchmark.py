"""Smoke checks for committed benchmark snapshot."""

from __future__ import annotations

import json
from pathlib import Path

SNAPSHOT = (
    Path(__file__).resolve().parents[1]
    / "methyl_deconv"
    / "data"
    / "benchmark_loyfer_v1.snapshot.json"
)


def test_benchmark_snapshot_structure() -> None:
    assert SNAPSHOT.is_file(), "Run benchmark_deconv_methods before committing snapshot"
    raw = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    assert raw.get("methodology") == "loyfer_synthetic_mix_real_beta"
    assert "summary_loyfer_mix_blood" in raw
    assert raw.get("summary_salas_epic_mix_noob")
    assert raw.get("conclusions")
    for method, stats in raw["summary_loyfer_mix_blood"].items():
        assert "rmse" in stats, method
        assert "rmse_ci95_low" in stats
        assert stats["rmse"] >= 0.0