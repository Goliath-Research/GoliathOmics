#!/usr/bin/env python3
"""Build UXM/CelFiE worker bases from checksum-verified public UXM supplemental TSVs."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from methyl_deconv.benchmark.loyfer_public import rebuild_built_atlas


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=None,
        help="Cache for upstream TSVs (defaults to <output-dir>/../source_cache)",
    )
    parser.add_argument("-o", "--output-dir", type=Path, required=True)
    parser.add_argument(
        "--subset",
        choices=("immune", "plasma", "all"),
        default="immune",
        help="Cell-type columns to include (immune = blood benchmark subset)",
    )
    args = parser.parse_args()
    cache = args.cache_dir or (args.output_dir.parent / "source_cache")
    resolved = rebuild_built_atlas(args.output_dir, cache_dir=cache, subset=args.subset)
    payload = json.loads(resolved.uxm_basis.read_text(encoding="utf-8"))
    print(
        f"Wrote bases to {resolved.root} ({payload.get('n_markers')} markers, "
        f"{len(payload.get('cell_types') or [])} types, source=rebuilt_public)"
    )


if __name__ == "__main__":
    main()