"""Neutral platform env resolution with legacy fallbacks."""

from __future__ import annotations

import pytest

from methyl_worker.platform_env import (
    resolve_api_base,
    resolve_arc_env_path,
    resolve_database_url_override,
    resolve_work_root,
)


def test_resolve_api_base_defaults_to_https(monkeypatch) -> None:
    monkeypatch.delenv("WORKER_API_BASE", raising=False)
    monkeypatch.delenv("GOLIATH_API_BASE", raising=False)
    monkeypatch.delenv("METHYL_API_BASE", raising=False)
    monkeypatch.delenv("GOLIATH_ALLOW_INSECURE_LOOPBACK_API", raising=False)
    assert resolve_api_base() == "https://localhost:8080/v1"


def test_resolve_api_base_prefers_goliath(monkeypatch) -> None:
    monkeypatch.delenv("WORKER_API_BASE", raising=False)
    monkeypatch.setenv("GOLIATH_API_BASE", "https://gw.example/v1")
    monkeypatch.delenv("METHYL_API_BASE", raising=False)
    assert resolve_api_base() == "https://gw.example/v1"


def test_resolve_api_base_legacy_methyl(monkeypatch) -> None:
    monkeypatch.delenv("WORKER_API_BASE", raising=False)
    monkeypatch.delenv("GOLIATH_API_BASE", raising=False)
    monkeypatch.setenv("METHYL_API_BASE", "https://legacy/v1")
    assert resolve_api_base() == "https://legacy/v1"


def test_resolve_api_base_refuses_http_non_loopback_and_unopted_loopback(monkeypatch) -> None:
    monkeypatch.delenv("WORKER_API_BASE", raising=False)
    monkeypatch.delenv("METHYL_API_BASE", raising=False)
    monkeypatch.delenv("GOLIATH_ALLOW_INSECURE_LOOPBACK_API", raising=False)

    monkeypatch.setenv("GOLIATH_API_BASE", "http://gw.example/v1")
    with pytest.raises(ValueError, match="Refusing non-HTTPS"):
        resolve_api_base()

    monkeypatch.setenv("GOLIATH_API_BASE", "http://127.0.0.1:8080/v1")
    with pytest.raises(ValueError, match="GOLIATH_ALLOW_INSECURE_LOOPBACK_API=1"):
        resolve_api_base()

    monkeypatch.setenv("GOLIATH_ALLOW_INSECURE_LOOPBACK_API", "1")
    assert resolve_api_base() == "http://127.0.0.1:8080/v1"

    monkeypatch.setenv("GOLIATH_API_BASE", "http://gw.example/v1")
    with pytest.raises(ValueError, match="Refusing non-HTTPS"):
        resolve_api_base()


def test_resolve_database_url_override(monkeypatch) -> None:
    monkeypatch.setenv("WF_DATABASE_URL", "postgresql://u:p@h/db")
    assert resolve_database_url_override() == "postgresql://u:p@h/db"


def test_resolve_work_root_goliath(monkeypatch) -> None:
    monkeypatch.setenv("GOLIATH_WORK_ROOT", "/data/work")
    monkeypatch.delenv("METHYL_WORK_ROOT", raising=False)
    assert str(resolve_work_root()) == "/data/work"


def test_resolve_arc_env_default() -> None:
    assert str(resolve_arc_env_path()).endswith("goliath/arc.env")
