"""Loyfer atlas manifest, verify, and ensure_loyfer_built_atlas fallback."""

from __future__ import annotations

from pathlib import Path

import pytest

from methyl_deconv.benchmark.loyfer_public import (
    BUILT_MANIFEST_PATH,
    ensure_loyfer_built_atlas,
    load_built_manifest,
    provisioned_atlas_dir,
    rebuild_built_atlas,
    verify_built_atlas_dir,
)


@pytest.mark.integration
def test_rebuild_matches_committed_manifest(tmp_path: Path) -> None:
    out = tmp_path / "bundle"
    cache = tmp_path / "cache"
    rebuild_built_atlas(out, cache_dir=cache, subset="immune")
    assert verify_built_atlas_dir(out)
    manifest = load_built_manifest()
    for name, spec in (manifest.get("files") or {}).items():
        assert (out / name).is_file()
        assert str(spec.get("sha256", "")).lower()


def test_ensure_prefers_verified_local_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bundle = tmp_path / "built"
    cache = tmp_path / "source"
    rebuild_built_atlas(bundle, cache_dir=cache)
    monkeypatch.setenv("WORK_ROOT", str(tmp_path / "empty_work"))
    resolved = ensure_loyfer_built_atlas(dest=bundle, cache_dir=cache)
    assert resolved.source == "local_cache"
    assert resolved.uxm_basis.is_file()


def test_provisioned_path_template() -> None:
    manifest = load_built_manifest()
    dest = provisioned_atlas_dir()
    assert "deconv/loyfer/immune-v1" in str(dest)
    assert manifest["inventory_prefix"] == "deconv/loyfer/immune-v1"