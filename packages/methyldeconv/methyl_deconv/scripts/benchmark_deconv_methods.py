#!/usr/bin/env python3
"""Compare Houseman, HiTIMED, UXM, and CelFiE on Loyfer + IDOL reference regimes."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from methyl_deconv.benchmark.deconv_benchmark import run_full_benchmark


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-dir", type=Path, default=Path.home() / ".cache" / "goliath" / "loyfer_atlas")
    parser.add_argument("--output-json", type=Path, required=True)
    parser.add_argument(
        "--max-per-type",
        type=int,
        default=3,
        help="Max GEO samples per cell type in synthetic mixture cohort",
    )
    parser.add_argument(
        "--mixes-per-scenario",
        type=int,
        default=4,
        help="Synthetic mixture replicates per Loyfer scenario",
    )
    parser.add_argument("--skip-plasma", action="store_true")
    parser.add_argument("--skip-epic", action="store_true")
    args = parser.parse_args()
    result = run_full_benchmark(
        args.cache_dir,
        max_per_type=int(args.max_per_type),
        run_plasma_bundle=not args.skip_plasma,
        run_epic=not args.skip_epic,
        mixes_per_scenario=int(args.mixes_per_scenario),
    )
    args.output_json.parent.mkdir(parents=True, exist_ok=True)
    args.output_json.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"Wrote {args.output_json}")


if __name__ == "__main__":
    main()