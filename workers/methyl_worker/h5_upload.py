"""H5 upload entrypoint (delegates to ``sample_archive``, enforcing O14/O8/O15)."""

from __future__ import annotations

from methyl_domain.cpg_matrix_policy import CpgMatrixPolicy
from methyl_domain.deid_export import DeidentificationDetermination, GateLedger

from .sample_archive import (
    archive_from_task_input,
    upload_from_task_input,
    upload_h5_files,
    upload_h5_from_task_input,
)

__all__ = [
    "CpgMatrixPolicy",
    "DeidentificationDetermination",
    "GateLedger",
    "upload_h5_files",
    "upload_from_task_input",
    "upload_h5_from_task_input",
    "archive_from_task_input",
]
