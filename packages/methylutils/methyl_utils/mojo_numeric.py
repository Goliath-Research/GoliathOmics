"""Bridge from methylutils to GoliathAlign ``numeric/`` kernels.

Resolves ``GOLIATH_ALIGN_ROOT``, ``MOJO_ALIGN_ROOT``, ``/opt/goliath-align``,
``/opt/mojo-align``, or sibling ``../GoliathAlign`` / ``../mojo-align``.
``gpu_backend=mojo`` is fail-closed: missing tree or DeviceContext (when a GPU
is required) raises; there is no silent CuPy fallback.
"""

from __future__ import annotations

import os
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional, Tuple

import numpy as np

_KERNELS: Any = None


def _candidate_roots() -> list[Path]:
    roots: list[Path] = []
    for env_key in ("GOLIATH_ALIGN_ROOT", "MOJO_ALIGN_ROOT"):
        env = os.environ.get(env_key, "").strip()
        if env:
            roots.append(Path(env))
    roots.append(Path("/opt/goliath-align"))
    roots.append(Path("/opt/mojo-align"))
    here = Path(__file__).resolve()
    for parent in here.parents:
        for sibling_name in ("GoliathAlign", "mojo-align"):
            sibling = parent.parent / sibling_name
            if sibling.is_dir():
                roots.append(sibling)
    return roots


def find_mojo_align_root() -> Optional[Path]:
    """Return the GoliathAlign checkout or staged tree if numeric kernels are present."""
    for root in _candidate_roots():
        if not root.is_dir():
            continue
        if (root / "numeric" / "python" / "centroid_kernels.py").is_file():
            return root
        if (root / "engine" / "centroid_kernels.py").is_file():
            return root
        if (root / "centroid_kernels.py").is_file():
            return root
    return None


def mojo_numeric_available() -> bool:
    return find_mojo_align_root() is not None


@lru_cache(maxsize=1)
def _load_kernels():
    root = find_mojo_align_root()
    if root is None:
        raise RuntimeError(
            "gpu_backend=mojo requires GoliathAlign numeric kernels. "
            "Set GOLIATH_ALIGN_ROOT (or MOJO_ALIGN_ROOT) or place a sibling "
            "GoliathAlign checkout with numeric/python/centroid_kernels.py."
        )
    python_dir = root / "numeric" / "python"
    gpu_common = root / "gpu-common" / "python"
    staged = root / "engine"
    flat = root
    if gpu_common.is_dir():
        sys.path.insert(0, str(gpu_common))
    for path in (python_dir, staged, flat):
        if (path / "centroid_kernels.py").is_file():
            sys.path.insert(0, str(path))
            break
    import centroid_kernels  # type: ignore

    return centroid_kernels


@lru_cache(maxsize=1)
def _load_math_kernels():
    root = find_mojo_align_root()
    if root is None:
        raise RuntimeError(
            "gpu_backend=mojo math kernels require GoliathAlign numeric/. "
            "Set GOLIATH_ALIGN_ROOT (or MOJO_ALIGN_ROOT)."
        )
    python_dir = root / "numeric" / "python"
    staged = root / "engine"
    flat = root
    for path in (python_dir, staged, flat):
        if (path / "math_kernels.py").is_file():
            sys.path.insert(0, str(path))
            break
    import math_kernels  # type: ignore

    return math_kernels


@lru_cache(maxsize=1)
def _load_downstream_kernels():
    root = find_mojo_align_root()
    if root is None:
        raise RuntimeError(
            "gpu_backend=mojo downstream kernels require GoliathAlign numeric/. "
            "Set GOLIATH_ALIGN_ROOT (or MOJO_ALIGN_ROOT)."
        )
    python_dir = root / "numeric" / "python"
    staged = root / "engine"
    flat = root
    for path in (python_dir, staged, flat):
        if (path / "downstream_kernels.py").is_file():
            sys.path.insert(0, str(path))
            break
    import downstream_kernels  # type: ignore

    return downstream_kernels


def probe_mojo_device() -> str:
    return _load_kernels().probe_device()


def require_mojo_numeric() -> None:
    """Import the numeric package and fail closed if a GPU DeviceContext is required."""
    kernels = _load_kernels()
    kernels.require_device()


def merge_centroid_positions(
    existing_pos: np.ndarray,
    existing_size: int,
    sample_pos: np.ndarray,
) -> Tuple[np.ndarray, np.ndarray, int]:
    """Return ``(merged_pos, is_new, n_new)`` matching MethylCentroidBuilder merge."""
    return _load_kernels().merge_centroid_positions(
        existing_pos, existing_size, sample_pos
    )


def scatter_add_u32(acc: np.ndarray, idx: np.ndarray, values: np.ndarray) -> None:
    _load_kernels().scatter_add_u32(acc, idx, values)


def scatter_add_f32(acc: np.ndarray, idx: np.ndarray, values: np.ndarray) -> None:
    _load_kernels().scatter_add_f32(acc, idx, values)


def bin_histogram_add(
    bin_counts: np.ndarray, pos_idx: np.ndarray, bin_idx: np.ndarray
) -> None:
    _load_kernels().bin_histogram_add(bin_counts, pos_idx, bin_idx)


def digitize_bins(mean: np.ndarray, bin_edges: np.ndarray) -> np.ndarray:
    return _load_kernels().digitize_bins(mean, bin_edges)


def digamma(x: np.ndarray) -> np.ndarray:
    return _load_math_kernels().digamma(x)


def trigamma(x: np.ndarray) -> np.ndarray:
    return _load_math_kernels().trigamma(x)


def betaln(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    return _load_math_kernels().betaln(a, b)


def norm_sf(x: np.ndarray) -> np.ndarray:
    return _load_math_kernels().norm_sf(x)


def linear_interp_on_grid(
    query: np.ndarray, grid: np.ndarray, values: np.ndarray
) -> np.ndarray:
    return _load_math_kernels().linear_interp_on_grid(query, grid, values)


def cdf_linear_interp_batch(
    cdf_at_edges: np.ndarray, bin_edges: np.ndarray, grid: np.ndarray
) -> np.ndarray:
    return _load_math_kernels().cdf_linear_interp_batch(cdf_at_edges, bin_edges, grid)


def histograms_to_dense(
    n_tiles: int,
    n_states: int,
    row_tile_slot: np.ndarray,
    row_pattern_id: np.ndarray,
    row_count: np.ndarray,
) -> np.ndarray:
    return _load_math_kernels().histograms_to_dense(
        n_tiles, n_states, row_tile_slot, row_pattern_id, row_count
    )


def fit_ising_batch(
    hist_dense: np.ndarray,
    design_s: np.ndarray,
    *,
    max_iter: int = 50,
    tol: float = 1e-6,
    l2: float = 1e-4,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    return _load_math_kernels().fit_ising_batch(
        hist_dense, design_s, max_iter=max_iter, tol=tol, l2=l2
    )


def pairwise_distance_matrix(
    samples_pos: list[np.ndarray] | tuple[np.ndarray, ...],
    samples_mc: list[np.ndarray] | tuple[np.ndarray, ...],
    samples_uc: list[np.ndarray] | tuple[np.ndarray, ...],
    metric: str,
) -> Tuple[np.ndarray, list[int]]:
    return _load_downstream_kernels().pairwise_distance_matrix(
        samples_pos, samples_mc, samples_uc, metric
    )


def site_matrix_scatter(
    unique_pos: np.ndarray,
    n_reads: int,
    row_idx: np.ndarray,
    pos_vals: np.ndarray,
    meth_vals: np.ndarray,
) -> np.ndarray:
    return _load_downstream_kernels().site_matrix_scatter(
        unique_pos, n_reads, row_idx, pos_vals, meth_vals
    )


def adjacent_pearson_r2_p(
    mat: np.ndarray,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    return _load_downstream_kernels().adjacent_pearson_r2_p(mat)


def weighted_moments(
    values: np.ndarray, weights: np.ndarray
) -> Tuple[float, float, float, float]:
    return _load_downstream_kernels().weighted_moments(values, weights)


def bh_qvalues(pvalues: np.ndarray) -> np.ndarray:
    return _load_downstream_kernels().bh_qvalues(pvalues)


def signed_stouffer(zscores: np.ndarray, weights: np.ndarray) -> float:
    return _load_downstream_kernels().signed_stouffer(zscores, weights)
