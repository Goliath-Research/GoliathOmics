"""Pydantic step config for pipeline.cell_deconvolution (resolved via actionConfig)."""

from __future__ import annotations

from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class CellDeconvStepConfig(BaseModel):
    """Schema-facing actionConfig (tunable knobs default to None until site/profile set them)."""

    model_config = ConfigDict(extra="ignore")

    output_dir: Optional[str] = Field(
        default=None,
        description="Output directory; default {project_root}/cell_fractions.",
    )
    method: Optional[Literal["houseman", "hitimed", "uxm", "celfie"]] = Field(
        default=None,
        description=(
            "Deconvolution method. 'houseman' (default) runs one flat FlowSorted/IDOL "
            "projection; 'hitimed' runs the analyte-driven hierarchical tree; 'uxm' runs "
            "UXM-style U/M marker projection against a Loyfer WGBS atlas; 'celfie' runs "
            "read-level (or CpG-fallback) EM for cfDNA. Operator-set per profile/site."
        ),
    )
    seed_basis_path: Optional[str] = Field(
        default=None,
        description=(
            "Path to FlowSorted/IDOL seed basis JSON (markers × cell-type betas) for the "
            "'houseman' method. Operator-set per site/profile; defaults to packaged "
            "flowsorted_blood_epic_idol_v1.json."
        ),
    )
    hierarchy_basis_path: Optional[str] = Field(
        default=None,
        description=(
            "Path to hierarchical (v2) basis JSON for the 'hitimed' method. Operator-set "
            "per site/profile; defaults to the packaged hierarchy basis. The tree used is "
            "selected by analyte via the basis' analyte_trees map."
        ),
    )
    uxm_basis_path: Optional[str] = Field(
        default=None,
        description=(
            "Path to UXM atlas basis JSON (basis_kind=uxm_atlas) for method=uxm. "
            "Built offline from operator-supplied Loyfer/Moss WGBS atlases; required for UXM."
        ),
    )
    celfie_basis_path: Optional[str] = Field(
        default=None,
        description=(
            "Path to CelFiE atlas basis JSON (basis_kind=celfie_atlas) for method=celfie. "
            "Built offline from operator-supplied atlases; required for CelFiE."
        ),
    )
    celfie_include_unknown: Optional[bool] = Field(
        default=None,
        description=(
            "When method=celfie, include an optional unknown methylation component in EM. "
            "Defaults to true for cfDNA analyte when unset."
        ),
    )
    celfie_unknown_methylation: Optional[float] = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description=(
            "Fixed methylation probability for the unknown CelFiE component when "
            "celfie_include_unknown is true. Default 0.5 when unset."
        ),
    )
    celfie_max_em_iterations: Optional[int] = Field(
        default=None,
        ge=1,
        le=10_000,
        description="CelFiE EM iteration cap (default 200 when unset).",
    )
    analyte: Optional[str] = Field(
        default=None,
        description=(
            "Analyte selecting the hierarchical tree (buffy_coat | cfdna | tissue) for the "
            "'hitimed' method. Defaults to the project regulatory primary_analyte."
        ),
    )
    contexts: Optional[List[Literal["CG", "CHG", "CHH"]]] = Field(
        default=None,
        description=(
            "Methylation contexts to read from sample H5. "
            "Required in site/profile actionConfig.cell_deconvolution (no code default)."
        ),
    )
    marker_min_coverage: Optional[int] = Field(
        default=None,
        ge=1,
        description=(
            "Minimum coverage at a marker CpG for inclusion in Y. "
            "Required in site/profile actionConfig.cell_deconvolution (no code default)."
        ),
    )
    min_marker_fraction: Optional[float] = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description=(
            "Minimum fraction of seed markers observed (with coverage) required to emit Ω; "
            "below this, proportions are NaN. "
            "Required in site/profile actionConfig.cell_deconvolution (no code default)."
        ),
    )
    use_gpu: Optional[bool] = Field(
        default=None,
        description=(
            "Prefer MethylUtils CuPy/GPU backend when available (honors METHYL_DISABLE_GPU). "
            "Operator-set per profile/site; same pattern as centroid use_gpu."
        ),
    )
    sample_id_column: str = Field(
        default="sample_id",
        description="Column name for sample identifier in cell_fractions.csv.",
    )

    def require_runtime(self) -> "CellDeconvRuntimeParams":
        """Validate operator-required knobs and return a typed runtime model (no code defaults)."""
        return CellDeconvRuntimeParams.from_step_config(self)


class CellDeconvRuntimeParams(BaseModel):
    """Resolved deconvolution knobs after site/profile merge; science thresholds are required."""

    model_config = ConfigDict(extra="forbid")

    method: Literal["houseman", "hitimed", "uxm", "celfie"] = Field(
        default="houseman",
        description="Resolved deconvolution method (default houseman).",
    )
    contexts: List[Literal["CG", "CHG", "CHH"]] = Field(
        min_length=1,
        description="Methylation contexts to read from sample H5.",
    )
    marker_min_coverage: int = Field(
        ge=1,
        description="Minimum coverage at a marker CpG for inclusion in Y.",
    )
    min_marker_fraction: float = Field(
        ge=0.0,
        le=1.0,
        description="Minimum fraction of seed markers observed required to emit Ω.",
    )
    use_gpu: Optional[bool] = Field(
        default=None,
        description="Prefer MethylUtils CuPy/GPU when available.",
    )
    analyte: Optional[str] = Field(
        default=None,
        description="Analyte selecting the hierarchical tree for the hitimed method.",
    )
    sample_id_column: str = Field(
        default="sample_id",
        description="Column name for sample identifier in cell_fractions.csv.",
    )
    celfie_include_unknown: bool = Field(
        default=True,
        description="Include unknown methylation component in CelFiE EM.",
    )
    celfie_unknown_methylation: float = Field(
        default=0.5,
        ge=0.0,
        le=1.0,
        description="Methylation probability for CelFiE unknown component.",
    )
    celfie_max_em_iterations: int = Field(
        default=200,
        ge=1,
        le=10_000,
        description="CelFiE EM iteration cap.",
    )

    @classmethod
    def from_step_config(cls, cfg: CellDeconvStepConfig) -> "CellDeconvRuntimeParams":
        missing = [
            name
            for name, value in (
                ("contexts", cfg.contexts),
                ("marker_min_coverage", cfg.marker_min_coverage),
                ("min_marker_fraction", cfg.min_marker_fraction),
            )
            if value is None
        ]
        if missing:
            raise ValueError(
                "cell_deconvolution requires operator-set config (site/profile actionConfig): "
                f"missing {', '.join(missing)}"
            )
        method = str(cfg.method or "houseman")
        include_unknown = True
        if cfg.celfie_include_unknown is not None:
            include_unknown = bool(cfg.celfie_include_unknown)
        elif method == "celfie":
            analyte = str(cfg.analyte or "").strip().lower()
            include_unknown = analyte in ("cfdna", "plasma", "")
        return cls(
            method=method,  # type: ignore[arg-type]
            contexts=list(cfg.contexts),
            marker_min_coverage=int(cfg.marker_min_coverage),
            min_marker_fraction=float(cfg.min_marker_fraction),
            use_gpu=cfg.use_gpu,
            analyte=cfg.analyte,
            sample_id_column=str(cfg.sample_id_column or "sample_id"),
            celfie_include_unknown=include_unknown,
            celfie_unknown_methylation=float(
                cfg.celfie_unknown_methylation
                if cfg.celfie_unknown_methylation is not None
                else 0.5
            ),
            celfie_max_em_iterations=int(
                cfg.celfie_max_em_iterations if cfg.celfie_max_em_iterations is not None else 200
            ),
        )
