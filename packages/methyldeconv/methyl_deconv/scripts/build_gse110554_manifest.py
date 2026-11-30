#!/usr/bin/env python3
"""Build GSE110554 purified/mixture manifest from GEO signals + IDOL compTable (dev tool)."""

from __future__ import annotations

import argparse
import gzip
import json
import urllib.request
from pathlib import Path
from typing import Dict, List, Tuple

import numpy as np
import pyreadr

from methyl_deconv.benchmark.wgbs_beta_io import fetch_file
from methyl_deconv.core.houseman import houseman_qp, load_seed_basis

COMP_URL = (
    "https://github.com/immunomethylomics/FlowSorted.Blood.EPIC/"
    "raw/devel/data/IDOLOptimizedCpGs.compTable.rda"
)


def _column_map(header: List[str]) -> Dict[str, Tuple[int, int]]:
    methyl: Dict[str, int] = {}
    unmethyl: Dict[str, int] = {}
    for i, col in enumerate(header):
        if col.endswith(" Methylated signal"):
            methyl[col.removesuffix(" Methylated signal")] = i
        elif col.endswith(" Unmethylated signal"):
            unmethyl[col.removesuffix(" Unmethylated signal")] = i
    out: Dict[str, Tuple[int, int]] = {}
    for well in set(methyl) | set(unmethyl):
        mi = methyl.get(well)
        ui = unmethyl.get(well)
        if mi is not None and ui is not None:
            out[well] = (mi, ui)
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--signals", type=Path, required=True, help="GSE110554_signals.txt.gz path")
    parser.add_argument("--wells-json", type=Path, required=True, help="gse110554_mix_wells.json")
    parser.add_argument("-o", "--output", type=Path, required=True)
    parser.add_argument("--workdir", type=Path, default=Path("/tmp/flowsorted_rebuild"))
    args = parser.parse_args()

    args.workdir.mkdir(parents=True, exist_ok=True)
    comp_path = args.workdir / "IDOLOptimizedCpGs.compTable.rda"
    if not comp_path.is_file():
        urllib.request.urlretrieve(COMP_URL, comp_path)
    comp = pyreadr.read_r(str(comp_path))["IDOLOptimizedCpGs.compTable"]
    comp.index = comp.index.astype(str)
    seed = load_seed_basis()
    M_ref = np.array([comp.loc[pid].values for pid in seed.probe_ids if pid in comp.index])

    wells_mix = json.loads(args.wells_json.read_text(encoding="utf-8"))
    title_by_well = {str(m["well"]): str(m["title"]) for m in wells_mix}
    gsm_by_well = {str(m["well"]): str(m["gsm"]) for m in wells_mix}

    with gzip.open(args.signals, "rt", encoding="utf-8", errors="replace") as f:
        header = f.readline().rstrip("\n").split("\t")
    colmap = _column_map(header)
    wanted = set(seed.probe_ids)
    betas: Dict[str, Dict[str, float]] = {w: {} for w in colmap}
    with gzip.open(args.signals, "rt", encoding="utf-8", errors="replace") as f:
        f.readline()
        for line in f:
            parts = line.rstrip("\n").split("\t")
            pid = parts[0].strip()
            if pid not in wanted:
                continue
            for well, (mi, ui) in colmap.items():
                try:
                    m = float(parts[mi])
                    u = float(parts[ui])
                except (IndexError, ValueError):
                    continue
                denom = m + u
                if denom > 0:
                    betas[well][pid] = m / denom

    manifest: List[Dict[str, object]] = []
    order = list(seed.cell_types)
    for well in sorted(colmap):
        y = np.array([betas[well].get(pid, np.nan) for pid in seed.probe_ids])
        mask = np.isfinite(y)
        est = houseman_qp(M_ref[mask], y[mask])
        dom = order[int(np.argmax(est))]
        row: Dict[str, object] = {
            "well": well,
            "cell_type_inferred": dom,
            "houseman_max_fraction": float(np.max(est)),
        }
        if well in title_by_well:
            row["title"] = title_by_well[well]
            row["gsm"] = gsm_by_well[well]
            row["kind"] = "mixture"
        else:
            row["kind"] = "purified"
            row["cell_type_truth"] = dom
        manifest.append(row)
    args.output.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"Wrote {args.output} ({len(manifest)} wells)")


if __name__ == "__main__":
    main()