#!/usr/bin/env python3
"""Refresh GSE110554 mixture truth + optional noob betas via R (dev-time)."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPTS = Path(__file__).resolve().parent
DATA = Path(__file__).resolve().parents[1] / "data"
DEFAULT_RDA = Path("/tmp/FsBlood_EPIC.rda")
R_EXPORT_TRUTH = SCRIPTS / "r" / "export_flowsorted_truth.R"
R_EXPORT_NOOB = SCRIPTS / "r" / "export_gse110554_noob_betas_idol.R"
TRUTH_OUT = DATA / "flowsorted_epic_mixture_truth_v1.json"
NOOB_OUT = DATA / "GSE110554_noob_betas_idol.tsv.gz"


def _run_r(script: Path, *args: str) -> None:
    cmd = ["Rscript", str(script), *args]
    subprocess.run(cmd, check=True)


def _merge_truth(export_path: Path) -> None:
    raw = json.loads(export_path.read_text(encoding="utf-8"))
    order = list(raw["cell_type_order"])
    by_title: dict[str, list[float]] = {}
    by_vid: dict[str, list[float]] = {}
    sources: dict[str, str] = {}
    by_well: dict[str, str] = {}
    for mix in raw["mixtures"]:
        title = str(mix["geo_title"])
        vid = str(mix["vignette_id"])
        props = [float(x) for x in mix["proportions"]]
        if len(props) != len(order):
            raise ValueError(f"Bad proportion length for {title}")
        if abs(sum(props) - 1.0) > 0.02:
            raise ValueError(f"Proportions for {title} sum to {sum(props)}")
        src = str(mix["source"])
        if not src or "placeholder" in src.lower():
            raise ValueError(f"Missing primary source for {title}")
        by_title[title] = props
        by_vid[vid] = props
        sources[title] = src
        sources[vid] = src
        by_well[title] = str(mix["array_well"])
    out = {
        "gse": "GSE110554",
        "citation": raw.get("citation"),
        "cell_type_order": order,
        "mixtures_by_geo_title": by_title,
        "mixtures_by_vignette_id": by_vid,
        "array_well_by_geo_title": by_well,
        "mixture_sources": sources,
        "provenance": {
            "primary": "FlowSorted.Blood.EPIC ExperimentHub EH1136 colData DNA-weight %",
            "r_export_script": "export_flowsorted_truth.R",
        },
        "signals_url": (
            "https://www.ncbi.nlm.nih.gov/geo/download/?acc=GSE110554"
            "&format=file&file=GSE110554_signals.txt.gz"
        ),
        "noob_betas_path": "GSE110554_noob_betas_idol.tsv.gz",
    }
    TRUTH_OUT.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rda", type=Path, default=DEFAULT_RDA)
    parser.add_argument("--skip-noob", action="store_true")
    args = parser.parse_args()
    if not args.rda.is_file():
        raise SystemExit(f"Missing FlowSorted rda: {args.rda}")
    tmp = Path("/tmp/flowsorted_normalmix.json")
    _run_r(R_EXPORT_TRUTH, str(args.rda), str(tmp))
    _merge_truth(tmp)
    if not args.skip_noob:
        probe_rda = Path("/tmp/IDOLOptimizedCpGs.rda")
        NOOB_OUT.parent.mkdir(parents=True, exist_ok=True)
        _run_r(R_EXPORT_NOOB, str(args.rda), str(probe_rda), str(NOOB_OUT))
    print(f"Updated {TRUTH_OUT}")


if __name__ == "__main__":
    main()