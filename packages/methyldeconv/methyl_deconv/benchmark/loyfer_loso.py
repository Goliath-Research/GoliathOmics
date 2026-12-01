"""Leave-one-sample-out Loyfer benchmarks on real GEO hg38.beta observations."""

from __future__ import annotations

import json
import time
import urllib.error
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple, cast

import numpy as np

from methyl_deconv.config import CellDeconvRuntimeParams
from methyl_deconv.core.celfie import deconvolve_sample_celfie, load_celfie_basis
from methyl_deconv.core.houseman import houseman_qp
from methyl_deconv.core.uxm import deconvolve_sample_uxm, load_uxm_basis
from methyl_deconv.scripts.build_loyfer_atlas_basis import build_celfie, build_uxm

from .loyfer_public import ensure_loyfer_built_atlas
from .metrics import summarize_errors
from .mixtures import SCENARIOS
from .sample_h5 import build_sample_h5_from_markers
from .wgbs_beta_io import (
    MixedBetaFile,
    build_mixed_beta_map,
    fetch_file,
    read_beta_pair,
    uxm_cpg_signal,
)

GEO_INDEX = Path(__file__).resolve().parents[1] / "data" / "gse186458_sample_index.json"


@dataclass
class LosoRow:
    regime: str
    bundle: str
    scenario: str
    mix_id: str
    holdout_gsm: str
    holdout_type: str
    method: str
    n_markers: int
    runtime_sec: float
    metrics: Dict[str, float]


def _marker_cpg_index(marker: Dict[str, Any]) -> int:
    raw = marker.get("cpg_index")
    if raw is None:
        raw = marker.get("startCpG")
    if raw is None:
        raise ValueError("marker missing cpg_index (hg38 CpG index, not genomic pos)")
    return int(raw)


def _est_vector_for_cell_types(row: Dict[str, Any], cell_types: Sequence[str]) -> np.ndarray:
    return np.array([float(row.get(ct, np.nan)) for ct in cell_types], dtype=np.float64)


def _load_geo_index() -> List[Dict[str, Any]]:
    raw = cast(Dict[str, Any], json.loads(GEO_INDEX.read_text(encoding="utf-8")))
    return cast(List[Dict[str, Any]], raw["samples"])


def _group_samples(samples: Sequence[Dict[str, Any]], cell_types: Sequence[str]) -> Dict[str, List[Dict[str, Any]]]:
    allow = set(cell_types)
    out: Dict[str, List[Dict[str, Any]]] = {ct: [] for ct in cell_types}
    for s in samples:
        ct = s.get("atlas_type")
        if ct in allow:
            out[str(ct)].append(s)
    return out


def _beta_cache_path(cache_dir: Path, gsm: str) -> Path:
    return cache_dir / "beta" / f"{gsm}.hg38.beta"


def _operator_by_id(op_path: Path) -> Dict[str, Dict[str, Any]]:
    markers = json.loads(op_path.read_text(encoding="utf-8")).get("markers") or []
    return {str(m["marker_id"]): m for m in markers}


def _operator_by_id_from_markers(atlas: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {str(m["marker_id"]): m for m in (atlas.get("markers") or [])}


def _apply_loso_to_atlas(
    atlas: Dict[str, Any],
    uxm_basis,
    celfie_basis,
    M_u: np.ndarray,
    M_c: np.ndarray,
    cell_types: Sequence[str],
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    op = json.loads(json.dumps(atlas))
    markers = list(op.get("markers") or [])
    op_by_id = _operator_by_id_from_markers(op)
    u_mask = np.asarray([str(p).upper() == "U" for p in uxm_basis.polarities])
    M_u_only = M_u[u_mask]
    u_i = 0
    c_i = 0
    for pol, pid in zip(uxm_basis.polarities, uxm_basis.probe_ids):
        m = op_by_id.get(str(pid))
        if m is None or pol != "U":
            continue
        for j, ct in enumerate(cell_types):
            m.setdefault("signals", {})[ct] = float(M_u_only[u_i, j])
        u_i += 1
    for i, pid in enumerate(celfie_basis.probe_ids):
        m = op_by_id.get(str(pid))
        if m is None:
            continue
        for j, ct in enumerate(cell_types):
            m.setdefault("signals", {})[ct] = float(M_c[c_i, j])
        c_i += 1
    uxm_json = build_uxm(op, Path("/work/genomes/deconv/loyfer/operator_loyfer_atlas.json"))
    celfie_json = build_celfie(op, Path("/work/genomes/deconv/loyfer/operator_loyfer_atlas.json"))
    return uxm_json, celfie_json


def _read_observation(beta_source: Path | MixedBetaFile, cpg_index: int) -> Tuple[int, int]:
    if isinstance(beta_source, MixedBetaFile):
        return beta_source.read(cpg_index)
    return read_beta_pair(beta_source, cpg_index)


def _sample_h5_rows(
    op_by_id: Dict[str, Dict[str, Any]],
    uxm_basis,
    beta_source: Path | MixedBetaFile,
) -> List[Tuple[str, int, int, int]]:
    rows: List[Tuple[str, int, int, int]] = []
    for pid, pol, pos in zip(uxm_basis.probe_ids, uxm_basis.polarities, uxm_basis.positions):
        m = op_by_id.get(str(pid))
        if m is None:
            continue
        cpg_i = _marker_cpg_index(m)
        cov, mc = _read_observation(beta_source, cpg_i)
        uc = max(0, cov - mc)
        rows.append((str(m["chrom"]), int(pos), int(mc), int(uc)))
    return rows


def _marker_cpg_indices(op_by_id: Dict[str, Dict[str, Any]], basis) -> List[int]:
    out: List[int] = []
    for pid in basis.probe_ids:
        m = op_by_id.get(str(pid))
        if m is None:
            continue
        out.append(_marker_cpg_index(m))
    return sorted(set(out))


LOYFER_MIX_SCENARIOS: Dict[str, Tuple[str, str, str]] = {
    "blood_like": ("immune", "tissue", "blood_like"),
    "cfdna_like": ("plasma", "cfdna", "cfdna_like"),
    "tissue_like": ("plasma", "tissue", "tissue_like"),
}


def _fetch_sample_beta(sample: Dict[str, Any], dest: Path) -> None:
    if dest.is_file():
        return
    for key in ("beta_hg38_https", "beta_hg38_url"):
        url = sample.get(key)
        if not url:
            continue
        try:
            fetch_file(str(url), dest, timeout=1800)
            if dest.is_file():
                return
        except (urllib.error.HTTPError, urllib.error.URLError, OSError):
            continue
    raise RuntimeError(f"Unable to fetch beta for {sample.get('gsm')}")


def _ensure_beta_files(
    samples: Sequence[Dict[str, Any]],
    cache_dir: Path,
) -> None:
    for s in samples:
        bp = _beta_cache_path(cache_dir, s["gsm"])
        _fetch_sample_beta(s, bp)


def _loso_by_types(
    by_type: Dict[str, List[Dict[str, Any]]],
    *,
    holdout_gsms: Sequence[str],
) -> Dict[str, List[Dict[str, Any]]]:
    hold = set(holdout_gsms)
    return {
        ct: [s for s in pool if s["gsm"] not in hold]
        for ct, pool in by_type.items()
    }


def _run_mixture_holdout(
    *,
    cache_dir: Path,
    bundle: str,
    scenario: str,
    analyte: str,
    mix_id: str,
    truth: np.ndarray,
    holdout_gsms: Sequence[str],
    mixed_beta: MixedBetaFile,
    resolved,
    cell_types: Sequence[str],
    atlas_raw: Dict[str, Any],
    uxm_basis,
    celfie_basis,
    op_by_id: Dict[str, Dict[str, Any]],
    by_type: Dict[str, List[Dict[str, Any]]],
    u_mask: np.ndarray,
    runtime: CellDeconvRuntimeParams,
) -> List[LosoRow]:
    ref_by_type = _loso_by_types(by_type, holdout_gsms=holdout_gsms)
    rows: List[LosoRow] = []
    holdout_label = "+".join(sorted(holdout_gsms))

    M_u = _loso_reference_columns(
        op_by_id,
        uxm_basis,
        use_uxm_u=True,
        by_type=ref_by_type,
        cell_types=cell_types,
        holdout_gsm="__none__",
        cache_dir=cache_dir,
    )
    M_c = _loso_reference_columns(
        op_by_id,
        celfie_basis,
        use_uxm_u=False,
        by_type=ref_by_type,
        cell_types=cell_types,
        holdout_gsm="__none__",
        cache_dir=cache_dir,
    )

    y_u = np.full(int(np.sum(u_mask)), np.nan, dtype=np.float64)
    u_pids = [pid for pid, ok in zip(uxm_basis.probe_ids, u_mask) if ok]
    for i, pid in enumerate(u_pids):
        m = op_by_id.get(str(pid))
        if m is None:
            continue
        cov, mc = _read_observation(mixed_beta, _marker_cpg_index(m))
        if cov > 0:
            y_u[i] = uxm_cpg_signal(cov, mc, str(m.get("polarity") or "U").upper())

    M_u_only = M_u[u_mask]
    obs_mask = np.isfinite(y_u)
    t0 = time.perf_counter()
    est_h = (
        houseman_qp(M_u_only[obs_mask], y_u[obs_mask])
        if int(np.sum(obs_mask)) >= len(cell_types)
        else np.full(len(cell_types), np.nan)
    )
    rt_h = time.perf_counter() - t0
    rows.append(
        LosoRow(
            regime="loyfer_synthetic_mix",
            bundle=bundle,
            scenario=scenario,
            mix_id=mix_id,
            holdout_gsm=holdout_label,
            holdout_type=scenario,
            method="houseman_loso_beta",
            n_markers=int(np.sum(obs_mask)),
            runtime_sec=float(rt_h),
            metrics=summarize_errors(cell_types, truth, est_h),
        )
    )

    sample_tmp = cache_dir / "samples" / mix_id.replace("/", "_")
    if sample_tmp.is_dir():
        for child in sample_tmp.iterdir():
            child.unlink(missing_ok=True)
    else:
        sample_tmp.mkdir(parents=True, exist_ok=True)
    build_sample_h5_from_markers(sample_tmp, _sample_h5_rows(op_by_id, uxm_basis, mixed_beta))

    uxm_json, celfie_json = _apply_loso_to_atlas(
        atlas_raw, uxm_basis, celfie_basis, M_u, M_c, cell_types
    )
    loso_dir = cache_dir / "loso_bases" / mix_id.replace("/", "_")
    loso_dir.mkdir(parents=True, exist_ok=True)
    uxm_path = loso_dir / "uxm.json"
    celfie_path = loso_dir / "celfie.json"
    uxm_path.write_text(json.dumps(uxm_json, indent=2), encoding="utf-8")
    celfie_path.write_text(json.dumps(celfie_json, indent=2), encoding="utf-8")
    uxm_loso = load_uxm_basis(uxm_path)
    celfie_loso = load_celfie_basis(celfie_path)

    t1 = time.perf_counter()
    row_u = deconvolve_sample_uxm(sample_tmp, uxm_loso, runtime.model_copy(update={"method": "uxm"}))
    est_u = _est_vector_for_cell_types(row_u, cell_types)
    rt_u = time.perf_counter() - t1
    if row_u.get("qp_status") == "ok":
        rows.append(
            LosoRow(
                regime="loyfer_synthetic_mix",
                bundle=bundle,
                scenario=scenario,
                mix_id=mix_id,
                holdout_gsm=holdout_label,
                holdout_type=scenario,
                method="uxm_cpg_fallback",
                n_markers=int(row_u.get("n_markers_observed") or 0),
                runtime_sec=float(rt_u),
                metrics=summarize_errors(cell_types, truth, est_u),
            )
        )

    t2 = time.perf_counter()
    row_c = deconvolve_sample_celfie(
        sample_tmp,
        celfie_loso,
        runtime.model_copy(update={"method": "celfie"}),
    )
    est_c = _est_vector_for_cell_types(row_c, cell_types)
    rt_c = time.perf_counter() - t2
    if row_c.get("qp_status") == "ok":
        rows.append(
            LosoRow(
                regime="loyfer_synthetic_mix",
                bundle=bundle,
                scenario=scenario,
                mix_id=mix_id,
                holdout_gsm=holdout_label,
                holdout_type=scenario,
                method="celfie_cpg_fallback",
                n_markers=int(row_c.get("n_markers_observed") or 0),
                runtime_sec=float(rt_c),
                metrics=summarize_errors(cell_types, truth, est_c),
            )
        )
    return rows


def _loso_reference_columns(
    op_by_id: Dict[str, Dict[str, Any]],
    basis,
    *,
    use_uxm_u: bool,
    by_type: Dict[str, List[Dict[str, Any]]],
    cell_types: Sequence[str],
    holdout_gsm: str,
    cache_dir: Path,
) -> np.ndarray:
    n_rows = int(basis.M.shape[0] if use_uxm_u else basis.P.shape[0])
    M = np.zeros((n_rows, len(cell_types)), dtype=np.float64)
    probe_ids = basis.probe_ids
    for i, pid in enumerate(probe_ids):
        m = op_by_id.get(str(pid))
        if m is None:
            continue
        cpg_i = _marker_cpg_index(m)
        pol = str(m.get("polarity") or "U").upper()
        for j, ct in enumerate(cell_types):
            pool = (
                by_type.get(ct, [])
                if holdout_gsm == "__none__"
                else [s for s in by_type.get(ct, []) if s["gsm"] != holdout_gsm]
            )
            if not pool:
                continue
            vals: List[float] = []
            for s in pool:
                bp = _beta_cache_path(cache_dir, s["gsm"])
                if not bp.is_file():
                    _fetch_sample_beta(s, bp)
                cov, mc = read_beta_pair(bp, cpg_i)
                if cov <= 0:
                    continue
                if use_uxm_u:
                    vals.append(uxm_cpg_signal(cov, mc, pol))
                else:
                    vals.append(float(mc) / float(cov))
            if vals:
                M[i, j] = float(np.mean(vals))
    return np.nan_to_num(M, nan=0.5)


def benchmark_loyfer_one_donor(
    cache_dir: Path,
    *,
    bundle: str = "immune",
    scenario: str = "blood_like",
    cell_type: str,
) -> LosoRow | None:
    """100% single held-out donor; sanity for LOSO reference + beta I/O."""
    if scenario not in LOYFER_MIX_SCENARIOS:
        return None
    mix_bundle, mix_analyte, _ = LOYFER_MIX_SCENARIOS[scenario]
    if bundle not in ("all", mix_bundle):
        return None
    resolved = ensure_loyfer_built_atlas(
        dest=cache_dir / f"built_{mix_bundle}",
        cache_dir=cache_dir / "source",
        subset=mix_bundle,
    )
    manifest_name = f"loyfer_built_atlas_{mix_bundle}_v1.manifest.json"
    manifest = json.loads((resolved.root / manifest_name).read_text(encoding="utf-8"))
    cell_types = list(manifest.get("cell_types") or [])
    if cell_type not in cell_types:
        return None
    atlas_raw = json.loads(resolved.operator_atlas.read_text(encoding="utf-8"))
    uxm_basis = load_uxm_basis(resolved.uxm_basis)
    celfie_basis = load_celfie_basis(resolved.celfie_basis)
    op_by_id = _operator_by_id(resolved.operator_atlas)
    u_mask = np.asarray([str(p).upper() == "U" for p in uxm_basis.polarities])
    by_type = _group_samples(_load_geo_index(), cell_types)
    if not by_type.get(cell_type, []):
        return None
    pick = by_type[cell_type][0]
    _ensure_beta_files([pick], cache_dir)
    truth = np.zeros(len(cell_types), dtype=np.float64)
    truth[cell_types.index(cell_type)] = 1.0
    gsm = str(pick["gsm"])
    sources = [(_beta_cache_path(cache_dir, gsm), 1.0)]
    mixed = build_mixed_beta_map(sources, _marker_cpg_indices(op_by_id, uxm_basis))
    runtime = CellDeconvRuntimeParams(
        method="uxm",
        contexts=["CG"],
        marker_min_coverage=1,
        min_marker_fraction=0.25,
        analyte=mix_analyte,
        celfie_include_unknown=False,
    )
    rows = _run_mixture_holdout(
        cache_dir=cache_dir,
        bundle=mix_bundle,
        scenario=scenario,
        analyte=mix_analyte,
        mix_id="sanity_one",
        truth=truth,
        holdout_gsms=[gsm],
        mixed_beta=mixed,
        resolved=resolved,
        cell_types=cell_types,
        atlas_raw=atlas_raw,
        uxm_basis=uxm_basis,
        celfie_basis=celfie_basis,
        op_by_id=op_by_id,
        by_type=by_type,
        u_mask=u_mask,
        runtime=runtime,
    )
    for row in rows:
        if row.method == "houseman_loso_beta":
            return row
    return None


def benchmark_loyfer_loso(
    cache_dir: Path,
    *,
    bundle: str = "immune",
    max_per_type: int = 2,
    analyte: str = "tissue",
    scenarios: Sequence[str] | None = None,
    mixes_per_scenario: int = 4,
) -> List[LosoRow]:
    """Synthetic WGBS mixtures from held-out GEO samples (count-weighted)."""
    selected = scenarios or tuple(LOYFER_MIX_SCENARIOS.keys())
    all_rows: List[LosoRow] = []
    rng = np.random.default_rng(2025)
    for scenario in selected:
        if scenario not in LOYFER_MIX_SCENARIOS:
            continue
        mix_bundle, mix_analyte, weight_key = LOYFER_MIX_SCENARIOS[scenario]
        if bundle != "all" and mix_bundle != bundle:
            continue
        resolved = ensure_loyfer_built_atlas(
            dest=cache_dir / f"built_{mix_bundle}",
            cache_dir=cache_dir / "source",
            subset=mix_bundle,
        )
        manifest_name = f"loyfer_built_atlas_{mix_bundle}_v1.manifest.json"
        manifest = json.loads((resolved.root / manifest_name).read_text(encoding="utf-8"))
        cell_types = list(manifest.get("cell_types") or [])
        atlas_raw = json.loads(resolved.operator_atlas.read_text(encoding="utf-8"))
        uxm_basis = load_uxm_basis(resolved.uxm_basis)
        celfie_basis = load_celfie_basis(resolved.celfie_basis)
        op_by_id = _operator_by_id(resolved.operator_atlas)
        u_mask = np.asarray([str(p).upper() == "U" for p in uxm_basis.polarities])
        weight_fn = SCENARIOS[weight_key]

        samples = _load_geo_index()
        by_type = _group_samples(samples, cell_types)
        cohort: List[Dict[str, Any]] = []
        for ct in cell_types:
            cohort.extend(by_type.get(ct, [])[: int(max_per_type)])
        _ensure_beta_files(cohort, cache_dir)

        runtime = CellDeconvRuntimeParams(
            method="uxm",
            contexts=["CG"],
            marker_min_coverage=1,
            min_marker_fraction=0.25,
            analyte=mix_analyte if analyte == "tissue" else mix_analyte,
            celfie_include_unknown=False,
        )
        cpg_markers = _marker_cpg_indices(op_by_id, uxm_basis)

        for mix_idx in range(int(mixes_per_scenario)):
            weights = np.asarray(weight_fn(cell_types, rng), dtype=np.float64)
            for j, ct in enumerate(cell_types):
                if not by_type.get(ct, []):
                    weights[j] = 0.0
            if float(np.sum(weights)) <= 0:
                continue
            weights = weights / float(np.sum(weights))
            truth = np.zeros(len(cell_types), dtype=np.float64)
            sources: List[Tuple[Path, float]] = []
            hold_gsms: List[str] = []
            for j, ct in enumerate(cell_types):
                if weights[j] < 0.02:
                    continue
                pool = by_type.get(ct, [])[: int(max_per_type)]
                if not pool:
                    continue
                pick = pool[mix_idx % len(pool)]
                hold_gsms.append(str(pick["gsm"]))
                w = float(weights[j])
                sources.append((_beta_cache_path(cache_dir, pick["gsm"]), w))
                truth[j] = w
            if len(sources) < 2:
                continue
            tw = float(np.sum(truth))
            if tw > 0:
                truth = truth / tw
            mixed = build_mixed_beta_map(sources, cpg_markers)
            mix_id = f"{scenario}_{mix_idx:02d}"
            all_rows.extend(
                _run_mixture_holdout(
                    cache_dir=cache_dir,
                    bundle=mix_bundle,
                    scenario=scenario,
                    analyte=mix_analyte,
                    mix_id=mix_id,
                    truth=truth,
                    holdout_gsms=hold_gsms,
                    mixed_beta=mixed,
                    resolved=resolved,
                    cell_types=cell_types,
                    atlas_raw=atlas_raw,
                    uxm_basis=uxm_basis,
                    celfie_basis=celfie_basis,
                    op_by_id=op_by_id,
                    by_type=by_type,
                    u_mask=u_mask,
                    runtime=runtime,
                )
            )
    return all_rows