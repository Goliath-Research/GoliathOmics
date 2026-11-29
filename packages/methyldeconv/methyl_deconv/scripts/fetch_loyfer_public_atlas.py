#!/usr/bin/env python3
"""Fetch Loyfer/UXM public supplemental atlas files (checksum-verified, not committed)."""

from __future__ import annotations

import argparse
from pathlib import Path

from methyl_deconv.benchmark.loyfer_public import fetch_all, load_asset_manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "-o",
        "--output-dir",
        type=Path,
        default=Path.home() / ".cache" / "goliath" / "loyfer_atlas",
        help="Download destination",
    )
    args = parser.parse_args()
    manifest, assets = load_asset_manifest()
    print(manifest.get("license_note", ""))
    paths = fetch_all(args.output_dir)
    for name, p in paths.items():
        print(f"OK {name}: {p}")


if __name__ == "__main__":
    main()