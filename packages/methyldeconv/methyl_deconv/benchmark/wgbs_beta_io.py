"""Read Loyfer-style wgbs_tools hg38.beta uint8 pairs (methylated, coverage)."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, List, Sequence, Tuple


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _fetch_with_curl(url: str, dest: Path, *, timeout: int) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    cmd = [
        "curl",
        "-fsSL",
        "--retry",
        "5",
        "--retry-delay",
        "3",
        "-A",
        "GoliathOmics-methyldeconv-benchmark/1.0",
        "-m",
        str(int(timeout)),
        "-o",
        str(tmp),
        url,
    ]
    subprocess.run(cmd, check=True)
    if tmp.stat().st_size <= 0:
        tmp.unlink(missing_ok=True)
        raise OSError(f"curl downloaded empty file from {url}")
    tmp.replace(dest)


def fetch_file(url: str, dest: Path, *, timeout: int = 600, attempts: int = 4) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file():
        if dest.stat().st_size > 0:
            return dest
        dest.unlink(missing_ok=True)
    headers = {"User-Agent": "GoliathOmics-methyldeconv-benchmark/1.0"}
    last_err: BaseException | None = None
    for attempt in range(int(attempts)):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp, dest.open("wb") as out:
                shutil.copyfileobj(resp, out, length=1 << 20)
            if dest.stat().st_size > 0:
                return dest
            dest.unlink(missing_ok=True)
        except (urllib.error.HTTPError, urllib.error.URLError, OSError, TimeoutError) as exc:
            last_err = exc
            dest.unlink(missing_ok=True)
            time.sleep(min(30, 2**attempt))
    try:
        _fetch_with_curl(url, dest, timeout=timeout)
        return dest
    except (OSError, subprocess.CalledProcessError) as exc:
        last_err = exc
    dest.unlink(missing_ok=True)
    if last_err is not None:
        raise last_err
    raise OSError(f"fetch failed for {url}")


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
    mc = int(raw[0])
    cov = int(raw[1])
    if cov > 0 and mc > cov:
        mc = min(mc, cov)
    return cov, mc


def mix_beta_pair(sources: Sequence[Tuple[Path, float]], cpg_index: int) -> Tuple[int, int]:
    """DNA-weighted sum of coverage and methylated counts across pure beta files."""
    cov_f = 0.0
    mc_f = 0.0
    for path, weight in sources:
        if weight <= 0.0:
            continue
        cov, mc = read_beta_pair(path, cpg_index)
        if cov <= 0:
            continue
        cov_f += float(weight) * float(cov)
        mc_f += float(weight) * float(mc)
    return int(round(cov_f)), int(round(mc_f))


class MixedBetaFile:
    """In-memory beta observations for synthetic mixtures (sparse CpG map)."""

    def __init__(self, pairs: Dict[int, Tuple[int, int]]) -> None:
        self._pairs = pairs

    def read(self, cpg_index: int) -> Tuple[int, int]:
        return self._pairs.get(int(cpg_index), (0, 0))


def build_mixed_beta_map(
    sources: Sequence[Tuple[Path, float]],
    cpg_indices: Sequence[int],
) -> MixedBetaFile:
    pairs: Dict[int, Tuple[int, int]] = {}
    for cpg in cpg_indices:
        cov, mc = mix_beta_pair(sources, int(cpg))
        if cov > 0:
            pairs[int(cpg)] = (cov, mc)
    return MixedBetaFile(pairs)


def uxm_cpg_signal(cov: int, mc: int, polarity: str) -> float:
    """CpG-level UXM signal fallback (matches marker_observation conversion)."""
    if cov <= 0:
        return float("nan")
    beta = float(mc) / float(cov)
    if polarity == "U":
        return float(1.0 - beta)
    return beta