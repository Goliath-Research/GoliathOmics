"""Mixture truths must cite primary FlowSorted sources (no placeholders)."""

from __future__ import annotations

import json
from pathlib import Path

TRUTH_PATH = (
    Path(__file__).resolve().parents[1]
    / "methyl_deconv"
    / "data"
    / "flowsorted_epic_mixture_truth_v1.json"
)


def test_epic_mixture_sources_are_primary() -> None:
    raw = json.loads(TRUTH_PATH.read_text(encoding="utf-8"))
    titles = raw.get("mixtures_by_geo_title") or {}
    sources = raw.get("mixture_sources") or {}
    assert len(titles) == 12
    for title in titles:
        src = sources.get(title)
        assert src, f"missing source for {title}"
        low = str(src).lower()
        assert "placeholder" not in low
        assert "dirichlet" not in low
        assert "flowsorted" in low or "gse110554" in low