#!/usr/bin/env python3
"""Build UXM and/or CelFiE basis JSON from an operator-supplied Loyfer-style WGBS atlas.

Workers never run this script. Atlas values must come from the operator export; this
tool only validates and re-packages them for ``methyl_deconv``.

Operator atlas contract (Loyfer-2023 WGBS atlas export or equivalent):

    {
      "citation": "Loyfer et al., Nature 2023",
      "genome_build": "hg38",
      "coordinate_convention": "1-based",
      "cell_types": ["TypeA", "TypeB", ...],
      "markers": [
        {
          "marker_id": "region1",
          "chrom": "1",
          "pos": 12345,
          "context": "CG",
          "polarity": "U",
          "signals": {"TypeA": 0.92, "TypeB": 0.11, ...}
        },
        {
          "marker_id": "region2",
          "polarity": "M",
          "signals": {"TypeA": 0.05, "TypeB": 0.88, ...}
        }
      ]
    }

For CelFiE, the same ``signals`` are interpreted as methylation probabilities
(``betas`` in the emitted JSON). U/M polarity is ignored in CelFiE output.

Run offline, then set ``actionConfig.cell_deconvolution.uxm_basis_path`` and/or
``celfie_basis_path`` on cfDNA / tissue profiles.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List


def _load_atlas(path: Path) -> Dict[str, Any]:
    raw: Dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    markers = raw.get("markers") or []
    if not markers:
        raise SystemExit(f"Atlas has no markers: {path}")
    cell_types = raw.get("cell_types")
    if not cell_types:
        cell_types = list((markers[0].get("signals") or markers[0].get("betas") or {}).keys())
    if not cell_types:
        raise SystemExit(f"Atlas missing cell_types: {path}")
    raw["cell_types"] = cell_types
    return raw


def build_uxm(atlas: Dict[str, Any], atlas_path: Path) -> Dict[str, Any]:
    cell_types = list(atlas["cell_types"])
    out_markers: List[Dict[str, Any]] = []
    for m in atlas.get("markers") or []:
        pol = str(m.get("polarity") or "").strip().upper()
        if pol not in ("U", "M"):
            raise SystemExit(
                f"UXM atlas marker {m.get('marker_id')} requires polarity U|M (no defaults)."
            )
        signals = m.get("signals") or m.get("betas")
        if not signals:
            raise SystemExit(f"Marker {m.get('marker_id')} missing signals")
        for ct in cell_types:
            if ct not in signals:
                raise SystemExit(f"Marker {m.get('marker_id')} missing signal for cell type {ct}")
        out_m = {
            "marker_id": m.get("marker_id") or m.get("probe_id"),
            "chrom": m["chrom"],
            "pos": int(m["pos"]),
            "context": m.get("context", "CG"),
            "polarity": pol,
            "signals": {ct: float(signals[ct]) for ct in cell_types},
        }
        if m.get("cpg_index") is not None:
            out_m["cpg_index"] = int(m["cpg_index"])
        out_markers.append(out_m)
    return {
        "schema_version": 1,
        "basis_kind": "uxm_atlas",
        "source_package": "Loyfer-style operator atlas (UXM)",
        "citation": atlas.get("citation"),
        "genome_build": atlas.get("genome_build", "hg38"),
        "coordinate_convention": atlas.get("coordinate_convention", "1-based"),
        "atlas_source_path": str(atlas_path.resolve()),
        "cell_types": cell_types,
        "n_markers": len(out_markers),
        "markers": out_markers,
    }


def build_celfie(atlas: Dict[str, Any], atlas_path: Path) -> Dict[str, Any]:
    cell_types = list(atlas["cell_types"])
    out_markers: List[Dict[str, Any]] = []
    for m in atlas.get("markers") or []:
        signals = m.get("signals") or m.get("betas")
        if not signals:
            raise SystemExit(f"Marker {m.get('marker_id')} missing signals/betas")
        for ct in cell_types:
            if ct not in signals:
                raise SystemExit(f"Marker {m.get('marker_id')} missing signal for cell type {ct}")
        out_m = {
            "marker_id": m.get("marker_id") or m.get("probe_id"),
            "chrom": m["chrom"],
            "pos": int(m["pos"]),
            "context": m.get("context", "CG"),
            "betas": {ct: float(np_clip(signals[ct])) for ct in cell_types},
        }
        if m.get("cpg_index") is not None:
            out_m["cpg_index"] = int(m["cpg_index"])
        out_markers.append(out_m)
    return {
        "schema_version": 1,
        "basis_kind": "celfie_atlas",
        "source_package": "Loyfer-style operator atlas (CelFiE)",
        "citation": atlas.get("citation"),
        "genome_build": atlas.get("genome_build", "hg38"),
        "coordinate_convention": atlas.get("coordinate_convention", "1-based"),
        "atlas_source_path": str(atlas_path.resolve()),
        "cell_types": cell_types,
        "n_markers": len(out_markers),
        "markers": out_markers,
    }


def np_clip(x: Any) -> float:
    v = float(x)
    return max(0.0, min(1.0, v))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--atlas", type=Path, required=True, help="Operator Loyfer atlas JSON")
    parser.add_argument(
        "--emit",
        choices=("uxm", "celfie", "both"),
        default="both",
        help="Which worker basis JSON files to write",
    )
    parser.add_argument("-o", "--output-dir", type=Path, required=True)
    parser.add_argument("--uxm-name", default="loyfer_uxm_basis.json")
    parser.add_argument("--celfie-name", default="loyfer_celfie_basis.json")
    args = parser.parse_args()

    if not args.atlas.is_file():
        raise SystemExit(f"Atlas not found: {args.atlas}")
    atlas = _load_atlas(args.atlas)
    args.output_dir.mkdir(parents=True, exist_ok=True)

    if args.emit in ("uxm", "both"):
        uxm = build_uxm(atlas, args.atlas)
        uxm_path = args.output_dir / args.uxm_name
        uxm_path.write_text(json.dumps(uxm, indent=2), encoding="utf-8")
        print(f"Wrote UXM basis {uxm_path} ({uxm['n_markers']} markers)")
    if args.emit in ("celfie", "both"):
        celfie = build_celfie(atlas, args.atlas)
        celfie_path = args.output_dir / args.celfie_name
        celfie_path.write_text(json.dumps(celfie, indent=2), encoding="utf-8")
        print(f"Wrote CelFiE basis {celfie_path} ({celfie['n_markers']} markers)")


if __name__ == "__main__":
    main()