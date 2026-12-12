"""
Map portal resource profile JSON into domain storage models.

``portal.resource_profile.profile_json`` for archive rows validates as
``SampleStorageDefaults``. Initial FASTQ ingress always uses laboratory
``fastqStorage`` from the study start request — never from portal profiles.
"""

from __future__ import annotations

import ipaddress
import os
from typing import Any, Mapping
from urllib.parse import urlparse

from pydantic import TypeAdapter

from .sample_storage import SampleStorageDefaults

DEFAULT_ARCHIVE_PROFILE_KEY = "goliath-samples"
DEFAULT_STORAGE_KEY = DEFAULT_ARCHIVE_PROFILE_KEY
ALLOW_INSECURE_LOOPBACK_ENV = "GOLIATH_ALLOW_INSECURE_LOOPBACK_API"

_SAMPLE_DEFAULTS_ADAPTER = TypeAdapter(SampleStorageDefaults)
_H5_DEFAULTS_ADAPTER = _SAMPLE_DEFAULTS_ADAPTER


def _is_loopback_host(hostname: str) -> bool:
    host = hostname.strip().lower().rstrip(".")
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate_tls_endpoint_url(
    raw_url: str,
    *,
    label: str = "endpoint",
) -> str:
    """Require HTTPS for endpoints; allow HTTP on loopback only with explicit opt-in."""
    url = str(raw_url).strip()
    if not url:
        raise ValueError(f"{label} URL is required")
    parsed = urlparse(url)
    scheme = (parsed.scheme or "").lower()
    host = parsed.hostname or ""
    if not host:
        raise ValueError(f"{label} URL must include a hostname: {url!r}")
    if scheme == "https":
        return url
    if scheme == "http":
        if _is_loopback_host(host):
            if os.environ.get(ALLOW_INSECURE_LOOPBACK_ENV, "").strip() == "1":
                return url
            raise ValueError(
                f"Refusing plaintext http:// {label} URL on loopback ({url!r}); "
                f"use https:// or set {ALLOW_INSECURE_LOOPBACK_ENV}=1 for local testing only"
            )
        raise ValueError(
            f"Refusing non-HTTPS {label} URL ({url!r}); TLS (https://) is required"
        )
    raise ValueError(
        f"Unsupported URL scheme {scheme!r} for {label} URL ({url!r}); https:// is required"
    )


def normalize_s3_endpoint_url(endpoint_url: str) -> str:
    url = str(endpoint_url).strip()
    if not url:
        raise ValueError("endpoint_url is required")
    if "://" not in url:
        url = f"https://{url}"
    return validate_tls_endpoint_url(url, label="S3 storage endpoint")


def profile_json_to_sample_storage(profile_json: Mapping[str, Any]) -> SampleStorageDefaults:
    """Validate portal profile JSON as instance-level sampleStorage defaults."""
    data = dict(profile_json)
    endpoint = data.get("endpointUrl")
    if isinstance(endpoint, str) and endpoint:
        data["endpointUrl"] = normalize_s3_endpoint_url(endpoint)
    return _SAMPLE_DEFAULTS_ADAPTER.validate_python(data)


def profile_json_to_h5_storage(profile_json: Mapping[str, Any]) -> SampleStorageDefaults:
    """Deprecated alias for ``profile_json_to_sample_storage``."""
    return profile_json_to_sample_storage(profile_json)


def profile_json_to_sample_storage_dict(profile_json: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and dump sampleStorage defaults with secrets revealed for workers."""
    from .fastq_storage import dump_storage_model

    return dump_storage_model(profile_json_to_sample_storage(profile_json))


def profile_json_to_h5_storage_dict(profile_json: Mapping[str, Any]) -> dict[str, Any]:
    return profile_json_to_sample_storage_dict(profile_json)
