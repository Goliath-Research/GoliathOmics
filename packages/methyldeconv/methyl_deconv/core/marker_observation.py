"""Load marker-level observations from CpG H5 and optional read-level pattern sidecars."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

from methyl_utils.core.read_level_io import ReadLevelPatterns, load_read_level_patterns


def resolve_h5_path(sample_dir: Path, chrom: str, ctx: str) -> Optional[Path]:
    path = sample_dir / f"{chrom}-{ctx}.h5"
    if path.is_file():
        return path
    alt = sample_dir / f"chr{chrom}-{ctx}.h5"
    return alt if alt.is_file() else None


def resolve_pattern_path(sample_dir: Path, chrom: str, ctx: str) -> Optional[Path]:
    path = sample_dir / f"{chrom}-{ctx}.patterns.h5"
    if path.is_file():
        return path
    alt = sample_dir / f"chr{chrom}-{ctx}.patterns.h5"
    return alt if alt.is_file() else None


def _popcount(pattern_id: int) -> int:
    return int(bin(int(pattern_id)).count("1"))


def _tile_cpg_matrix(data: ReadLevelPatterns) -> np.ndarray:
    raw = np.asarray(data.tile_cpg_positions)
    if raw.ndim == 2:
        return raw.astype(np.uint32, copy=False)
    ts = int(data.tile_size)
    if raw.size == 0:
        return np.zeros((0, ts), dtype=np.uint32)
    return raw.reshape(-1, ts)


def find_tile_for_position(data: ReadLevelPatterns, pos: int) -> Optional[int]:
    mat = _tile_cpg_matrix(data)
    target = int(pos)
    for i, row in enumerate(mat):
        if target in row:
            return i
    starts = np.asarray(data.tile_start_pos, dtype=np.int64)
    if starts.size == 0:
        return None
    idx = int(np.searchsorted(starts, target, side="right") - 1)
    if 0 <= idx < data.n_tiles:
        return idx
    return None


def full_methyl_pattern_id(tile_size: int) -> int:
    ts = int(tile_size)
    if ts <= 0:
        return 0
    return (1 << ts) - 1


@lru_cache(maxsize=128)
def _load_patterns_cached(path: str) -> ReadLevelPatterns:
    return load_read_level_patterns(path)


def pattern_store_for_sample(
    sample_dir: Path,
) -> Dict[Tuple[str, str], ReadLevelPatterns]:
    """Return {(chrom, context): ReadLevelPatterns} for existing sidecars."""
    out: Dict[Tuple[str, str], ReadLevelPatterns] = {}
    for path in sample_dir.glob("*.patterns.h5"):
        name = path.name.removesuffix(".patterns.h5")
        if "-" not in name:
            continue
        chrom, ctx = name.split("-", 1)
        try:
            out[(chrom, ctx.upper())] = _load_patterns_cached(str(path.resolve()))
        except (OSError, ValueError):
            continue
    return out


def cpg_methylated_total(
    sample_dir: Path,
    chrom: str,
    ctx: str,
    pos: int,
    min_coverage: int,
) -> Tuple[float, float, bool]:
    """Return (methylated, total, observed) from marginal H5 at one CpG."""
    path = resolve_h5_path(sample_dir, chrom, ctx)
    if path is None:
        return float("nan"), float("nan"), False
    from methyl_utils import MethylSample

    want = np.asarray([int(pos)], dtype=np.uint32)
    sample = MethylSample.load_from_h5(path)
    vals, mask = sample.lookup_at_positions(want, min_coverage=int(min_coverage))
    if vals.size == 0 or not bool(mask[0]) or not np.isfinite(vals[0]):
        return float("nan"), float("nan"), False
    beta = float(vals[0])
    idx = MethylSample.position_indices_from_h5(path, want)
    if idx.size == 0:
        return float("nan"), float("nan"), False
    sub = MethylSample.load_from_h5(path, indices=idx)
    cov = float(np.asarray(sub.get_coverage(), dtype=np.float64)[0])
    if cov < int(min_coverage):
        return float("nan"), float("nan"), False
    methyl = beta * cov
    return float(methyl), float(cov), True


def read_level_um_methyl(
    patterns: ReadLevelPatterns,
    tile_idx: int,
) -> Tuple[float, float, int]:
    """Unmethylated fraction, methylated fraction, and supporting read count for a tile."""
    hist = patterns.tile_histogram(tile_idx)
    total = int(sum(hist.values()))
    if total <= 0:
        return float("nan"), float("nan"), 0
    um = float(hist.get(0, 0)) / float(total)
    full_m = full_methyl_pattern_id(patterns.tile_size)
    methyl = float(hist.get(full_m, 0)) / float(total)
    return um, methyl, total


def read_level_methylated_total(
    patterns: ReadLevelPatterns,
    tile_idx: int,
) -> Tuple[float, float, int]:
    """Methylated and total CpG observations for a pattern tile (fragment-level)."""
    hist = patterns.tile_histogram(tile_idx)
    total_reads = int(sum(hist.values()))
    if total_reads <= 0:
        return float("nan"), float("nan"), 0
    ts = int(patterns.tile_size)
    methyl = 0.0
    for pid, count in hist.items():
        methyl += float(count) * float(_popcount(pid))
    total = float(total_reads) * float(ts)
    return methyl, total, total_reads


def sample_has_read_level(sample_dir: Path) -> bool:
    return any(sample_dir.glob("*.patterns.h5"))


def input_mode_label(sample_dir: Path) -> str:
    return "read_level" if sample_has_read_level(sample_dir) else "cpg_level"