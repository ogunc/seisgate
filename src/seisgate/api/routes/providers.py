"""GET /providers: manifests plus the provider status from the status file (docs/api.md).

The status file (SEISGATE_PROVIDER_STATUS_FILE, written by `seisgate doctor`, published nightly
on the provider-status branch) is read at request time and reused for
SEISGATE_PROVIDER_STATUS_CACHE_S seconds, so a nightly update shows without a restart. seisgate
never fetches the file itself: a deployment mounts or updates it.
"""

from __future__ import annotations

import time
from datetime import date
from pathlib import Path as FilePath
from typing import Annotated

from fastapi import APIRouter, Path
from pydantic import BaseModel, Field

from seisgate.api.openapi_docs import PROVIDER_LOOKUP, error_responses, merge, ok
from seisgate.doctor import read_status_file
from seisgate.models.status import ProviderState, ProviderStatus, StatusFile
from seisgate.providers import get_manifest, list_providers
from seisgate.providers.manifest import AuthType, ProviderManifest
from seisgate.settings import get_settings

router = APIRouter(tags=["providers"])

# path -> (monotonic time read, parsed file or None)
_status_cache: dict[str, tuple[float, StatusFile | None]] = {}


def clear_status_cache() -> None:
    _status_cache.clear()


def provider_statuses() -> dict[str, ProviderStatus]:
    """The status file's entries, read at most once per cache period; {} when missing or
    malformed (malformed is logged by read_status_file)."""
    settings = get_settings()
    path = settings.provider_status_file
    now = time.monotonic()
    cached = _status_cache.get(path)
    if cached is None or now - cached[0] >= settings.provider_status_cache_s:
        cached = (now, read_status_file(FilePath(path)))
        _status_cache[path] = cached
    return cached[1].providers if cached[1] is not None else {}


class ProviderInfo(BaseModel):
    name: str = Field(description="Provider name used in every route path.")
    display_name: str
    homepage: str
    kind: str = Field(
        default="live",
        description="live (seisgate searches and fetches) or import (the user downloads from "
        "the provider and imports the archive; seisgate never contacts it).",
    )
    operations: list[str] = Field(
        default_factory=lambda: ["search", "fetch"],
        description="search and fetch for a live provider, import for an import provider.",
    )
    auth: AuthType = Field(
        description="none, user_credentials, api_token or user_credentials_or_token."
    )
    auth_required_for: list[str] = Field(
        description="Operations (search, fetch) that need the user's credentials or token."
    )
    supported_query_fields: list[str] = Field(
        description="SearchQuery fields this provider applies; others are refused with 400."
    )
    known_limits: list[str] = Field(description="Limits copied from the provider's documents.")
    formats: list[str] = Field(description="Native file formats the provider returns.")
    last_verified: date = Field(description="When the adapter was last checked against it.")
    fetch_limit: int | None = Field(
        default=None, description="Most records one selection may download from it."
    )
    status: ProviderState = Field(
        default=ProviderState.UNKNOWN,
        description="ok, degraded, broken, or unknown when the status file has no entry.",
    )
    health: ProviderStatus | None = Field(
        default=None,
        description="The last seisgate doctor result (last_checked, last_ok, checks, "
        "failing_check, detecting_fixture); null without a status file entry.",
    )

    @classmethod
    def from_manifest(
        cls, manifest: ProviderManifest, health: ProviderStatus | None = None
    ) -> ProviderInfo:
        return cls(
            status=health.state if health else ProviderState.UNKNOWN,
            health=health,
            name=manifest.name,
            display_name=manifest.display_name,
            homepage=str(manifest.homepage),
            kind=manifest.kind,
            operations=list(manifest.operations),
            auth=manifest.auth,
            auth_required_for=(
                [] if manifest.auth is AuthType.NONE else list(manifest.auth_required_for)
            ),
            supported_query_fields=manifest.supported_query_fields,
            known_limits=manifest.known_limits,
            formats=manifest.formats,
            last_verified=manifest.last_verified,
            fetch_limit=manifest.fetch_limit,
        )


TADAS_EXAMPLE = {
    "name": "tadas",
    "display_name": "AFAD TADAS",
    "homepage": "https://tadas.afad.gov.tr",
    "kind": "live",
    "operations": ["search", "fetch"],
    "auth": "none",
    "auth_required_for": [],
    "supported_query_fields": ["start_time", "end_time", "min_magnitude", "max_magnitude",
                               "min_distance_km", "max_distance_km"],
    "known_limits": ["Guest access: at most 10 records per download request ..."],
    "formats": ["asc2: ZIP with one ESM style ASCII file per component"],
    "last_verified": "2026-10-21",
    "fetch_limit": 10,
    "status": "ok",
    "health": {
        "provider": "tadas",
        "state": "ok",
        "last_checked": "2026-10-21T03:17:42Z",
        "last_ok": "2026-10-21T03:17:42Z",
        "checks": [
            {"name": "healthcheck", "passed": True, "duration_ms": 589.0, "error_code": None,
             "message": None},
            {"name": "search", "passed": True, "duration_ms": 1048.0, "error_code": None,
             "message": None},
            {"name": "fetch", "passed": True, "duration_ms": 3756.0, "error_code": None,
             "message": None},
        ],
        "failing_check": None,
        "detecting_fixture": None,
        "seisgate_version": "0.1.0",
        "manifest_last_verified": "2026-10-21",
        "kind": "live",
        "note": None,
    },
}  # fmt: skip
ProviderName = Annotated[
    str, Path(description="Provider name from GET /providers.", examples=["tadas", "esm"])
]


@router.get(
    "/providers",
    summary="List providers",
    description="Every registered provider with its kind (live, or import: records the user "
    "downloaded from the provider and imports), its authentication model (per request, never "
    "stored), the SearchQuery fields it supports, its documented limits (including the "
    "selection fetch limit), when its adapter was last verified, and its status from the "
    "last `seisgate doctor` run (the status file; `unknown` without one). Makes no provider "
    "request.",
    responses=ok([TADAS_EXAMPLE]),
)
def providers() -> list[ProviderInfo]:
    statuses = provider_statuses()
    return [ProviderInfo.from_manifest(m, statuses.get(m.name)) for m in list_providers()]


@router.get(
    "/providers/{name}",
    summary="One provider",
    description="The same information as GET /providers for one provider. Makes no provider "
    "request.",
    responses=merge(ok(TADAS_EXAMPLE), error_responses(*PROVIDER_LOOKUP)),
)
def provider(name: ProviderName) -> ProviderInfo:
    manifest = get_manifest(name)
    return ProviderInfo.from_manifest(manifest, provider_statuses().get(manifest.name))
