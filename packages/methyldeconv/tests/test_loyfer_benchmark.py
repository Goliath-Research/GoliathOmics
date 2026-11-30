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
    assert raw.get("methodology") == "loyfer_loso_real_beta"
    assert raw.get("summary_loyfer_loso_immune")
    assert raw.get("summary_salas_epic_mix")
    for method, stats in raw["summary_loyfer_loso_immune"].items():
        assert "rmse" in stats, method
        assert "rmse_ci95_low" in stats
        assert stats["rmse"] >= 0.0