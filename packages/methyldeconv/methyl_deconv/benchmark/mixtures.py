"""In-silico mixture scenarios from Loyfer atlas references."""

from __future__ import annotations

from typing import Dict, List, Tuple

import numpy as np


def blood_like_weights(cell_types: List[str], rng: np.random.Generator) -> np.ndarray:
    immune = {
        "Blood-T",
        "Blood-NK",
        "Blood-B",
        "Blood-Mono+Macro",
        "Blood-Granul",
        "Eryth-prog",
    }
    w = np.zeros(len(cell_types), dtype=np.float64)
    for i, ct in enumerate(cell_types):
        if ct in immune:
            w[i] = 1.0
    if float(w.sum()) <= 0:
        w[:] = 1.0
    w = w / w.sum()
    noise = rng.dirichlet(np.full(len(cell_types), 4.0))
    mask = np.array([ct in immune for ct in cell_types], dtype=np.float64)
    if float(mask.sum()) > 0:
        noise = noise * mask
        if float(noise.sum()) > 0:
            noise = noise / noise.sum()
    return np.asarray(0.85 * w + 0.15 * noise, dtype=np.float64)


def cfdna_like_weights(cell_types: List[str], rng: np.random.Generator) -> np.ndarray:
    w = blood_like_weights(cell_types, rng) * 0.92
    for i, ct in enumerate(cell_types):
        if ct in {"Liver-Hep", "Pancreas-Alpha", "Colon-Ep", "Lung-Ep-Alveo"}:
            w[i] += 0.04
    s = float(w.sum())
    return w / s if s > 0 else np.full(len(cell_types), 1.0 / len(cell_types))


def tissue_like_weights(cell_types: List[str], rng: np.random.Generator) -> np.ndarray:
    epithelial = {c for c in cell_types if "Ep" in c or c.startswith("Liver") or c.startswith("Pancreas")}
    stromal = {c for c in cell_types if "Fibro" in c or c in {"Endothel", "Smooth-Musc", "Skeletal-Musc"}}
    w = np.zeros(len(cell_types), dtype=np.float64)
    for i, ct in enumerate(cell_types):
        if ct in epithelial:
            w[i] += 0.55
        elif ct in stromal:
            w[i] += 0.35
        elif ct.startswith("Blood"):
            w[i] += 0.1
    if float(w.sum()) <= 0:
        return rng.dirichlet(np.ones(len(cell_types)))
    w = w / w.sum()
    blended = rng.dirichlet(np.full(len(cell_types), 2.0)) * 0.4 + w * 0.6
    return np.asarray(blended, dtype=np.float64)


SCENARIOS = {
    "blood_like": blood_like_weights,
    "cfdna_like": cfdna_like_weights,
    "tissue_like": tissue_like_weights,
}


def locto_reference(M: np.ndarray, holdout_index: int) -> Tuple[np.ndarray, np.ndarray, int]:
    """Leave-one-cell-type-out: reference drops held-out column (LOCTO proxy for sample LOSO)."""
    hold = int(holdout_index)
    keep = [i for i in range(M.shape[1]) if i != hold]
    return M[:, keep], M[:, hold], hold