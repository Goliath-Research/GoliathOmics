"""Cryptographic integrity checks and restricted unpickling for ML model artifacts.

Prevents arbitrary code execution (RCE) from tampered pickle/joblib/NPZ model files
on shared storage (``/work``) or object stores by enforcing:

1. SHA-256 checksum verification against an explicit digest or ``<path>.sha256`` sidecar.
   Verification is mandatory (fail closed) whenever ``GOLIATH_REQUIRE_MODEL_CHECKSUM=1``,
   ``GOLIATH_REAL_DATA_TARGET=1``, or ``GOLIATH_ENV`` indicates production (``prod``,
   ``production``, ``*-prod``, ``*_prod``, ``*-production``, ``*_production``).
2. Restricted global allow-list during unpickling that blocks code-execution modules
   (``os``, ``posix``, ``nt``, ``subprocess``, ``builtins.eval/exec/open/__import__``,
   ``ctypes``, ``socket``, ``urllib``, etc.).
"""

from __future__ import annotations

import hashlib
import hmac
import io
import os
import pickle
import zipfile
from pathlib import Path
from typing import Any, Mapping, Optional

import numpy as np

CHECKSUM_SUFFIX = ".sha256"

_SAFE_BUILTINS = frozenset(
    {
        "bool",
        "bytearray",
        "bytes",
        "complex",
        "dict",
        "float",
        "frozenset",
        "int",
        "list",
        "range",
        "set",
        "slice",
        "str",
        "tuple",
    }
)

_SAFE_CODECS = frozenset({"encode"})

_ALLOWED_MODULE_PREFIXES: tuple[str, ...] = (
    "collections",
    "copyreg",
    "datetime",
    "decimal",
    "fractions",
    "joblib",
    "lightgbm",
    "math",
    "methyl_centroid",
    "methyl_classifier",
    "methyl_detector",
    "methyl_utils",
    "methyl_validation",
    "numbers",
    "numpy",
    "omics_features",
    "pandas",
    "pathlib",
    "re",
    "scipy",
    "sklearn",
    "xgboost",
    "catboost",
)

_BLOCKED_EXACT_MODULES = frozenset(
    {
        "numpy.ctypeslib",
        "numpy.f2py",
        "pandas.io.pickle",
        "scipy.io",
    }
)

_BLOCKED_GLOBALS = frozenset(
    {
        ("numpy", "load"),
        ("numpy.lib.npyio", "load"),
        ("pandas", "read_pickle"),
        ("pandas.io.pickle", "read_pickle"),
        ("joblib", "load"),
        ("joblib.numpy_pickle", "load"),
        ("pathlib", "Path"),
    }
)

# Allow pathlib value types (e.g. PosixPath), block raw pathlib.Path helper misuse.
_BLOCKED_TOP_LEVEL = frozenset(
    {
        "__builtin__",
        "builtins",
        "code",
        "commands",
        "ctypes",
        "dill",
        "cloudpickle",
        "ftplib",
        "http",
        "importlib",
        "marshal",
        "multiprocessing",
        "nt",
        "os",
        "pdb",
        "pickle",
        "pipes",
        "posix",
        "pty",
        "runpy",
        "shutil",
        "signal",
        "smtplib",
        "socket",
        "sqlite3",
        "subprocess",
        "sys",
        "tempfile",
        "threading",
        "urllib",
        "webbrowser",
    }
)


class ModelIntegrityError(RuntimeError):
    """Raised when a model artifact fails checksum verification or restricted unpickling."""


def _is_truthy(val: Any) -> bool:
    return str(val or "").strip().lower() in {"1", "true", "yes"}


def is_model_checksum_required(env: Optional[Mapping[str, str]] = None) -> bool:
    """Return True when missing model SHA-256 checksums must fail closed."""
    source = env if env is not None else os.environ
    if _is_truthy(source.get("GOLIATH_REQUIRE_MODEL_CHECKSUM")):
        return True
    if _is_truthy(source.get("GOLIATH_REAL_DATA_TARGET")):
        return True
    goliath_env = str(source.get("GOLIATH_ENV") or "").strip().lower()
    return goliath_env in {"production", "prod"} or goliath_env.endswith(
        ("-prod", "_prod", "-production", "_production")
    )


def compute_file_sha256(path: str | Path, *, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def checksum_sidecar_path(path: str | Path) -> Path:
    p = Path(path)
    return p.with_name(p.name + CHECKSUM_SUFFIX)


def write_model_checksum(path: str | Path) -> Path:
    """Compute SHA-256 for ``path`` and write ``<path>.sha256`` atomically."""
    p = Path(path)
    digest = compute_file_sha256(p)
    sidecar = checksum_sidecar_path(p)
    tmp = sidecar.with_name(f".{sidecar.name}.{os.getpid()}.tmp")
    tmp.write_text(f"{digest}  {p.name}\n", encoding="utf-8")
    os.replace(tmp, sidecar)
    return sidecar


def _read_sidecar_digest(sidecar: Path) -> str:
    content = sidecar.read_text(encoding="utf-8").strip()
    if not content:
        raise ModelIntegrityError(f"Empty model checksum file: {sidecar}")
    token = content.split()[0].strip().lower()
    if len(token) != 64 or any(c not in "0123456789abcdef" for c in token):
        raise ModelIntegrityError(f"Invalid SHA-256 digest in checksum file: {sidecar}")
    return token


def verify_model_checksum(
    path: str | Path,
    *,
    expected_sha256: Optional[str] = None,
    require_checksum: Optional[bool] = None,
    env: Optional[Mapping[str, str]] = None,
) -> str:
    """Verify SHA-256 of ``path`` against ``expected_sha256`` or its ``.sha256`` sidecar."""
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"Model artifact not found: {p}")

    sidecar = checksum_sidecar_path(p)
    target_digest: Optional[str] = None
    source_desc = "expected_sha256"

    if expected_sha256 is not None:
        target_digest = expected_sha256.strip().lower()
        if len(target_digest) != 64 or any(c not in "0123456789abcdef" for c in target_digest):
            raise ModelIntegrityError("expected_sha256 must be a 64-character hex string")
    elif sidecar.is_file():
        target_digest = _read_sidecar_digest(sidecar)
        source_desc = str(sidecar)

    must_have = is_model_checksum_required(env) if require_checksum is None else bool(require_checksum)
    if target_digest is None:
        if must_have:
            raise ModelIntegrityError(
                f"Missing required model checksum sidecar ({sidecar.name}) for {p.name}"
            )
        return compute_file_sha256(p)

    actual_digest = compute_file_sha256(p)
    if not hmac.compare_digest(actual_digest, target_digest):
        raise ModelIntegrityError(
            f"Model SHA-256 mismatch for {p.name} (checked against {source_desc})"
        )
    return actual_digest


def validate_unpickle_global(module: str, name: str) -> None:
    """Fail closed unless ``(module, name)`` is on the safe ML/scientific allow-list."""
    mod = str(module or "").strip()
    sym = str(name or "").strip()
    top = mod.split(".", 1)[0]

    if mod in {"builtins", "__builtin__"}:
        if sym in _SAFE_BUILTINS:
            return
        raise ModelIntegrityError(f"Blocked unsafe pickle global: {mod}.{sym}")

    if mod in {"_codecs", "codecs"}:
        if sym in _SAFE_CODECS:
            return
        raise ModelIntegrityError(f"Blocked unsafe pickle global: {mod}.{sym}")

    if mod == "copy_reg":
        return

    if top in _BLOCKED_TOP_LEVEL:
        raise ModelIntegrityError(f"Blocked unsafe pickle module: {mod}.{sym}")

    if mod in _BLOCKED_EXACT_MODULES or (mod, sym) in _BLOCKED_GLOBALS:
        raise ModelIntegrityError(f"Blocked unsafe pickle global: {mod}.{sym}")

    for prefix in _ALLOWED_MODULE_PREFIXES:
        if mod == prefix or mod.startswith(prefix + "."):
            return

    raise ModelIntegrityError(f"Disallowed pickle global outside ML allow-list: {mod}.{sym}")


class RestrictedModelUnpickler(pickle.Unpickler):
    """``pickle.Unpickler`` enforcing :func:`validate_unpickle_global`."""

    def find_class(self, module: str, name: str) -> Any:
        validate_unpickle_global(module, name)
        return super().find_class(module, name)


def safe_pickle_loads(data: bytes) -> Any:
    """Deserialize pickled bytes using :class:`RestrictedModelUnpickler`."""
    return RestrictedModelUnpickler(io.BytesIO(data)).load()


def safe_pickle_load(
    path: str | Path,
    *,
    expected_sha256: Optional[str] = None,
    require_checksum: Optional[bool] = None,
    env: Optional[Mapping[str, str]] = None,
) -> Any:
    """Verify SHA-256 and deserialize a pickle file with :class:`RestrictedModelUnpickler`."""
    verify_model_checksum(
        path,
        expected_sha256=expected_sha256,
        require_checksum=require_checksum,
        env=env,
    )
    with open(path, "rb") as f:
        return RestrictedModelUnpickler(f).load()


def safe_joblib_load(
    path: str | Path,
    *,
    expected_sha256: Optional[str] = None,
    require_checksum: Optional[bool] = None,
    env: Optional[Mapping[str, str]] = None,
) -> Any:
    """Verify SHA-256 and deserialize a joblib artifact with restricted globals."""
    verify_model_checksum(
        path,
        expected_sha256=expected_sha256,
        require_checksum=require_checksum,
        env=env,
    )
    import joblib.numpy_pickle as np_pickle

    class _RestrictedNumpyUnpickler(np_pickle.NumpyUnpickler):
        def find_class(self, module: str, name: str) -> Any:
            validate_unpickle_global(module, name)
            return super().find_class(module, name)

    with open(path, "rb") as f:
        with np_pickle._validate_fileobject_and_memmap(f, str(path), None) as (
            fobj,
            validated_mmap_mode,
        ):
            if isinstance(fobj, str):
                raise ModelIntegrityError(f"Unsupported legacy joblib format for {path}")
            unpickler = _RestrictedNumpyUnpickler(
                str(path),
                fobj,
                ensure_native_byte_order=True,
                mmap_mode=validated_mmap_mode,
            )
            return unpickler.load()


def _read_npy_safe(stream: io.IOBase, *, allow_pickle: bool) -> np.ndarray:
    from numpy.lib import format as npy_fmt

    version = npy_fmt.read_magic(stream)
    if version == (1, 0):
        shape, fortran_order, dtype = npy_fmt.read_array_header_1_0(stream)
    elif version == (2, 0):
        shape, fortran_order, dtype = npy_fmt.read_array_header_2_0(stream)
    else:
        raise ValueError(f"Unsupported .npy format version: {version!r}")

    if dtype.hasobject:
        if not allow_pickle:
            raise ValueError("Object arrays cannot be loaded when allow_pickle=False")
        obj = RestrictedModelUnpickler(stream).load()
        return np.asarray(obj, dtype=dtype).reshape(shape, order="F" if fortran_order else "C")

    stream.seek(0)
    return np.asarray(npy_fmt.read_array(stream, allow_pickle=False))


class _SafeNpzArchive:
    """Minimal context-manager mapping matching ``np.load()`` for ``.npz`` archives."""

    def __init__(self, path: str | Path, *, allow_pickle: bool) -> None:
        self._zf = zipfile.ZipFile(path, "r")
        self._allow_pickle = allow_pickle
        self.files = [
            name[:-4] if name.endswith(".npy") else name for name in self._zf.namelist()
        ]

    def __contains__(self, key: object) -> bool:
        return key in self.files

    def __getitem__(self, key: str) -> Any:
        member = key if key in self._zf.namelist() else f"{key}.npy"
        with self._zf.open(member, "r") as raw:
            buf = io.BytesIO(raw.read())
        return _read_npy_safe(buf, allow_pickle=self._allow_pickle)

    def close(self) -> None:
        self._zf.close()

    def __enter__(self) -> "_SafeNpzArchive":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


def safe_np_load(
    path: str | Path,
    *,
    allow_pickle: bool = False,
    expected_sha256: Optional[str] = None,
    require_checksum: Optional[bool] = None,
    env: Optional[Mapping[str, str]] = None,
) -> Any:
    """Verify SHA-256 and load ``.npy`` / ``.npz`` without unrestricted ``pickle.load``."""
    verify_model_checksum(
        path,
        expected_sha256=expected_sha256,
        require_checksum=require_checksum,
        env=env,
    )
    p = Path(path)
    if not allow_pickle:
        return np.load(p, allow_pickle=False)
    if zipfile.is_zipfile(p):
        return _SafeNpzArchive(p, allow_pickle=True)
    with open(p, "rb") as f:
        return _read_npy_safe(f, allow_pickle=True)


# ---------------------------------------------------------------------------
# Zero-pickle / safe non-pickle model persistence (JSON+NPZ and skops)
# ---------------------------------------------------------------------------

def save_json_npz_model(
    base_path: str | Path,
    *,
    metadata: Mapping[str, Any],
    arrays: Mapping[str, Any],
) -> tuple[Path, Path]:
    """Persist model weights + metadata with zero pickle (``.npz`` + ``.json`` + ``.sha256``)."""
    import json

    base = Path(base_path)
    npz_path = base if base.suffix == ".npz" else base.with_suffix(".npz")
    json_path = npz_path.with_suffix(".json")
    npz_path.parent.mkdir(parents=True, exist_ok=True)

    np_arrays: dict[str, np.ndarray] = {}
    for key, val in arrays.items():
        arr = np.asarray(val)
        if arr.dtype.hasobject:
            raise ModelIntegrityError(
                f"Refusing object-dtype array '{key}' in zero-pickle JSON+NPZ model format"
            )
        np_arrays[str(key)] = arr

    np.savez_compressed(npz_path, **np_arrays)
    json_path.write_text(json.dumps(dict(metadata), indent=2, sort_keys=True), encoding="utf-8")
    write_model_checksum(npz_path)
    write_model_checksum(json_path)
    return npz_path, json_path


def load_json_npz_model(
    base_path: str | Path,
    *,
    expected_npz_sha256: Optional[str] = None,
    expected_json_sha256: Optional[str] = None,
    require_checksum: Optional[bool] = None,
    env: Optional[Mapping[str, str]] = None,
) -> tuple[dict[str, Any], dict[str, np.ndarray]]:
    """Load zero-pickle JSON+NPZ model with SHA-256 verification and ``allow_pickle=False``."""
    import json

    base = Path(base_path)
    npz_path = base if base.suffix == ".npz" else base.with_suffix(".npz")
    json_path = npz_path.with_suffix(".json")

    verify_model_checksum(
        npz_path,
        expected_sha256=expected_npz_sha256,
        require_checksum=require_checksum,
        env=env,
    )
    verify_model_checksum(
        json_path,
        expected_sha256=expected_json_sha256,
        require_checksum=require_checksum,
        env=env,
    )
    metadata = json.loads(json_path.read_text(encoding="utf-8"))
    if not isinstance(metadata, dict):
        raise ModelIntegrityError(f"Expected JSON object metadata in {json_path}")
    with np.load(npz_path, allow_pickle=False) as archive:
        arrays = {key: np.asarray(archive[key]) for key in archive.files}
    return metadata, arrays


def save_skops_model(estimator: Any, path: str | Path) -> Path:
    """Persist a scikit-learn estimator in safe non-pickle ``.skops`` format + ``.sha256``."""
    import skops.io as sio

    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    sio.dump(estimator, p)
    write_model_checksum(p)
    return p


def load_skops_model(
    path: str | Path,
    *,
    expected_sha256: Optional[str] = None,
    require_checksum: Optional[bool] = None,
    env: Optional[Mapping[str, str]] = None,
) -> Any:
    """Verify SHA-256 and load a ``.skops`` model, validating every type against our allow-list."""
    verify_model_checksum(
        path,
        expected_sha256=expected_sha256,
        require_checksum=require_checksum,
        env=env,
    )
    import skops.io as sio

    untrusted = sio.get_untrusted_types(file=str(path))
    trusted: list[str] = []
    for fqname in untrusted:
        if "." in fqname:
            mod, sym = fqname.rsplit(".", 1)
            validate_unpickle_global(mod, sym)
            trusted.append(fqname)
        else:
            validate_unpickle_global("builtins", fqname)
            trusted.append(fqname)
    return sio.load(str(path), trusted=trusted)


def save_model_safe(obj: Any, path: str | Path) -> Path:
    """Save a model using non-pickle ``.skops`` when possible."""
    p = Path(path)
    if p.suffix.lower() == ".skops":
        return save_skops_model(obj, p)
    raise ModelIntegrityError(
        f"Unsupported safe model extension '{p.suffix}'; use '.skops' or save_json_npz_model()"
    )


def load_model_safe(
    path: str | Path,
    *,
    expected_sha256: Optional[str] = None,
    require_checksum: Optional[bool] = None,
    env: Optional[Mapping[str, str]] = None,
) -> Any:
    """Dispatch safe model loading by extension (prefers ``.skops`` / ``.npz`` over legacy pickle)."""
    p = Path(path)
    suffix = p.suffix.lower()
    if suffix == ".skops":
        return load_skops_model(
            p, expected_sha256=expected_sha256, require_checksum=require_checksum, env=env
        )
    if suffix == ".npz":
        return load_json_npz_model(
            p, expected_npz_sha256=expected_sha256, require_checksum=require_checksum, env=env
        )
    if suffix == ".joblib":
        return safe_joblib_load(
            p, expected_sha256=expected_sha256, require_checksum=require_checksum, env=env
        )
    return safe_pickle_load(
        p, expected_sha256=expected_sha256, require_checksum=require_checksum, env=env
    )

