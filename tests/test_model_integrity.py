"""Unit tests for methyl_utils.model_integrity (safe unpickling + SHA-256 verification)."""

from __future__ import annotations

import os
import pickle
from pathlib import Path

import numpy as np
import pytest

from methyl_utils.model_integrity import (
    ModelIntegrityError,
    is_model_checksum_required,
    load_json_npz_model,
    load_model_safe,
    load_skops_model,
    safe_joblib_load,
    safe_np_load,
    safe_pickle_load,
    safe_pickle_loads,
    save_json_npz_model,
    save_skops_model,
    verify_model_checksum,
    write_model_checksum,
)


class _ExploitOsSystem:
    def __reduce__(self):
        return (os.system, ("echo PWNED",))


class _ExploitEval:
    def __reduce__(self):
        return (eval, ("1+1",))


def test_is_model_checksum_required_matches_prod_variants() -> None:
    assert is_model_checksum_required({}) is False
    assert is_model_checksum_required({"GOLIATH_ENV": "development"}) is False
    assert is_model_checksum_required({"GOLIATH_ENV": "production"}) is True
    assert is_model_checksum_required({"GOLIATH_ENV": "goliath-prod"}) is True
    assert is_model_checksum_required({"GOLIATH_ENV": "omics_production"}) is True
    assert is_model_checksum_required({"GOLIATH_REAL_DATA_TARGET": "1"}) is True
    assert is_model_checksum_required({"GOLIATH_REQUIRE_MODEL_CHECKSUM": "1"}) is True


def test_restricted_unpickler_blocks_rce_payloads() -> None:
    for bad in (_ExploitOsSystem(), _ExploitEval()):
        raw = pickle.dumps(bad)
        with pytest.raises(ModelIntegrityError, match="Blocked unsafe pickle"):
            safe_pickle_loads(raw)


def test_safe_pickle_load_and_sha256_sidecar(tmp_path: Path) -> None:
    payload = {"weights": np.array([1.0, 2.5, 3.0], dtype=np.float32), "labels": ["a", "b"]}
    model_path = tmp_path / "model.pkl"
    model_path.write_bytes(pickle.dumps(payload))

    # Fails closed in goliath-prod without sidecar.
    with pytest.raises(ModelIntegrityError, match="Missing required model checksum"):
        safe_pickle_load(model_path, env={"GOLIATH_ENV": "goliath-prod"})

    # Succeeds once sidecar is written.
    sidecar = write_model_checksum(model_path)
    assert sidecar.is_file()
    loaded = safe_pickle_load(model_path, env={"GOLIATH_ENV": "goliath-prod"})
    assert loaded["labels"] == ["a", "b"]
    np.testing.assert_array_equal(loaded["weights"], payload["weights"])

    # Tampering fails closed even outside production when sidecar exists.
    model_path.write_bytes(model_path.read_bytes() + b"x")
    with pytest.raises(ModelIntegrityError, match="SHA-256 mismatch"):
        verify_model_checksum(model_path, env={})


def test_safe_np_load_blocks_pickled_exploit_and_loads_valid_npz(tmp_path: Path) -> None:
    good = tmp_path / "good.npz"
    np.savez_compressed(
        good,
        positions=np.array([10, 20], dtype=np.uint32),
        names=np.asarray(["cov1", "cov2"], dtype=object),
    )
    write_model_checksum(good)
    with safe_np_load(good, allow_pickle=True, env={"GOLIATH_ENV": "goliath-prod"}) as data:
        np.testing.assert_array_equal(data["positions"], np.array([10, 20], dtype=np.uint32))
        assert data["names"].tolist() == ["cov1", "cov2"]

    evil = tmp_path / "evil.npz"
    np.savez_compressed(evil, boom=np.asarray([_ExploitOsSystem()], dtype=object))
    with pytest.raises(ModelIntegrityError, match="Blocked unsafe pickle"):
        with safe_np_load(evil, allow_pickle=True, env={}) as data:
            _ = data["boom"]


def test_safe_joblib_load_with_sklearn_and_blocks_exploit(tmp_path: Path) -> None:
    import joblib
    from sklearn.linear_model import LogisticRegression

    X = np.array([[0.0, 1.0], [1.0, 0.0], [0.1, 0.9], [0.9, 0.1]])
    y = np.array([0, 1, 0, 1])
    clf = LogisticRegression().fit(X, y)
    path = tmp_path / "clf.joblib"
    joblib.dump(clf, path, compress=3)
    write_model_checksum(path)

    loaded = safe_joblib_load(path, env={"GOLIATH_ENV": "goliath-prod"})
    np.testing.assert_array_equal(loaded.predict(X), clf.predict(X))

    evil = tmp_path / "evil.joblib"
    joblib.dump(_ExploitOsSystem(), evil)
    with pytest.raises(ModelIntegrityError, match="Blocked unsafe pickle"):
        safe_joblib_load(evil, env={})


def test_zero_pickle_json_npz_model_round_trip_and_tamper_check(tmp_path: Path) -> None:
    npz_path, json_path = save_json_npz_model(
        tmp_path / "safe_linear",
        metadata={"model_type": "logistic", "features": ["f1", "f2"]},
        arrays={"coef": np.array([[0.5, -1.2]], dtype=np.float64), "intercept": np.array([0.1])},
    )
    assert npz_path.is_file() and json_path.is_file()
    meta, arrays = load_json_npz_model(npz_path, env={"GOLIATH_ENV": "goliath-prod"})
    assert meta["model_type"] == "logistic"
    np.testing.assert_array_equal(arrays["coef"], np.array([[0.5, -1.2]], dtype=np.float64))

    # Rejects object-dtype arrays outright.
    with pytest.raises(ModelIntegrityError, match="Refusing object-dtype"):
        save_json_npz_model(
            tmp_path / "bad_obj",
            metadata={},
            arrays={"bad": np.asarray([object()], dtype=object)},
        )

    # Tampering caught by SHA-256 sidecar.
    json_path.write_text('{"tampered": true}\n', encoding="utf-8")
    with pytest.raises(ModelIntegrityError, match="SHA-256 mismatch"):
        load_json_npz_model(npz_path, env={"GOLIATH_ENV": "goliath-prod"})


def test_skops_model_round_trip_via_load_model_safe(tmp_path: Path) -> None:
    pytest.importorskip("skops")
    from sklearn.linear_model import LogisticRegression

    X = np.array([[0.0, 1.0], [1.0, 0.0], [0.1, 0.9], [0.9, 0.1]])
    y = np.array([0, 1, 0, 1])
    clf = LogisticRegression().fit(X, y)
    path = save_skops_model(clf, tmp_path / "tabular-model.skops")
    loaded = load_model_safe(path, env={"GOLIATH_ENV": "goliath-prod"})
    np.testing.assert_array_equal(loaded.predict(X), clf.predict(X))
    assert type(load_skops_model(path, env={"GOLIATH_ENV": "goliath-prod"})) is LogisticRegression
