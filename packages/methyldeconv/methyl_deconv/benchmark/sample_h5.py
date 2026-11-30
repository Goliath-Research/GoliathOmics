"""Build per-sample CpG H5 layouts for deconvolve_sample_* from real coverage tuples."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Dict, Iterable, List, Sequence, Tuple

import h5py
import numpy as np


def write_methyl_h5(
    path: Path,
    *,
    positions: np.ndarray,
    mC: np.ndarray,
    uC: np.ndarray,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.unlink(missing_ok=True)
    tnc = np.zeros(len(positions), dtype=np.uint8)
    with h5py.File(tmp, "w") as f:
        g = f.create_group("methylation_data")
        g.create_dataset("pos", data=positions.astype(np.uint32))
        g.create_dataset("mC", data=mC.astype(np.uint32))
        g.create_dataset("uC", data=uC.astype(np.uint32))
        g.create_dataset("tnc", data=tnc)
    tmp.replace(path)


def build_sample_h5_from_markers(
    sample_dir: Path,
    rows: Sequence[Tuple[str, int, int, int]],
) -> None:
    """Write {chrom}-CG.h5 from (chrom, pos, mC, uC) tuples at marker loci."""
    by_chrom: Dict[str, List[Tuple[int, int, int]]] = defaultdict(list)
    for chrom, pos, mc, uc in rows:
        by_chrom[str(chrom)].append((int(pos), int(mc), int(uc)))
    for chrom, triples in by_chrom.items():
        triples.sort(key=lambda t: t[0])
        pos = np.asarray([t[0] for t in triples], dtype=np.uint32)
        mc = np.asarray([t[1] for t in triples], dtype=np.uint32)
        uc = np.asarray([t[2] for t in triples], dtype=np.uint32)
        write_methyl_h5(sample_dir / f"{chrom}-CG.h5", positions=pos, mC=mc, uC=uc)