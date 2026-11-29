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
    assert raw.get("n_markers_full", 0) > 100
    assert raw.get("summary_loyfer_wgbs")
    assert raw.get("summary_idol_epic")
    for method, stats in raw["summary_loyfer_wgbs"].items():
        assert "rmse" in stats, method
        assert stats["rmse"] >= 0.0