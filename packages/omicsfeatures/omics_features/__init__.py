"""Shared samples-x-features seam for MethylPipeline omics packs."""

from .feature_store import (
    feature_h5_path,
    find_feature_h5,
    read_sample_features,
    write_sample_features,
)
from .matrix import load_feature_matrix
from .de_select import DeSelectConfig, run_de_select, select_de_features
from .bacterial_motif import BacterialMotifCompareConfig, run_bacterial_motif_compare
from .bacterial_envelope import (
    BacterialNaturalEnvelopeConfig,
    ChemistryCalibration,
    ChemistryReferenceBundle,
    EnvelopeScore,
    NaturalEnvelopeConfig,
    NaturalEnvelopeModel,
    build_reference_calibrations,
    calibrate_sample_from_motifs,
    detect_sample_chemistry,
    estimate_chemistry_calibration,
    fit_natural_envelope,
    infer_chemistry_from_qc,
    infer_chemistry_from_references,
    load_chemistry_references,
    load_envelope_metadata,
    run_bacterial_natural_envelope,
    run_natural_envelope_bringup,
)

__all__ = [
    "feature_h5_path",
    "find_feature_h5",
    "read_sample_features",
    "write_sample_features",
    "load_feature_matrix",
    "DeSelectConfig",
    "select_de_features",
    "run_de_select",
    "BacterialMotifCompareConfig",
    "run_bacterial_motif_compare",
    "BacterialNaturalEnvelopeConfig",
    "ChemistryCalibration",
    "ChemistryReferenceBundle",
    "EnvelopeScore",
    "NaturalEnvelopeConfig",
    "NaturalEnvelopeModel",
    "build_reference_calibrations",
    "calibrate_sample_from_motifs",
    "detect_sample_chemistry",
    "estimate_chemistry_calibration",
    "fit_natural_envelope",
    "infer_chemistry_from_qc",
    "infer_chemistry_from_references",
    "load_chemistry_references",
    "load_envelope_metadata",
    "run_bacterial_natural_envelope",
    "run_natural_envelope_bringup",
]
