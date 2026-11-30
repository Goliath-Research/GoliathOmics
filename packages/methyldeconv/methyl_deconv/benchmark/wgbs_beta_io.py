"""Read Loyfer-style wgbs_tools hg38.beta uint8 pairs (coverage, methylated)."""

from __future__ import annotations

import hashlib
import urllib.request
from pathlib import Path
from typing import Tuple


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch_file(url: str, dest: Path, *, timeout: int = 600) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and dest.stat().st_size > 0:
        return dest
    req = urllib.request.Request(url, headers={"User-Agent": "GoliathOmics-methyldeconv-benchmark/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp, dest.open("wb") as out:
        while True:
            chunk = resp.read(1 << 20)
            if not chunk:
                break
            out.write(chunk)
    return dest


def read_beta_pair(beta_path: Path, cpg_index: int) -> Tuple[int, int]:
    """Return (coverage, methylated_count) at global hg38 CpG index (1-based startCpG from atlas)."""
    idx = int(cpg_index)
    if idx < 1:
        return 0, 0
    offset = (idx - 1) * 2
    with beta_path.open("rb") as f:
        f.seek(offset)
        raw = f.read(2)
    if len(raw) < 2:
        return 0, 0
    cov = int(raw[0])
    mc = int(raw[1])
    return cov, mc


def uxm_cpg_signal(cov: int, mc: int, polarity: str) -> float:
    """CpG-level UXM signal fallback (matches marker_observation conversion)."""
    if cov <= 0:
        return float("nan")
    beta = float(mc) / float(cov)
    if polarity == "U":
        return float(1.0 - beta)
    return beta