"""Generic record routes, served by whichever provider adapter the path names."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query

from seisgate.api.deps import provider_credentials
from seisgate.api.openapi_docs import FETCH, SEARCH, error_responses, merge, ok
from seisgate.models.record import Record, SearchQuery, SearchResult
from seisgate.providers import get_provider
from seisgate.providers.base import Credentials

router = APIRouter()

CredentialsDep = Annotated[Credentials | None, Depends(provider_credentials)]
ProviderName = Annotated[
    str, Path(description="Provider name from GET /providers.", examples=["tadas", "esm"])
]
RecordId = Annotated[
    str,
    Path(
        description="The provider's record id, as its search returns it (provider_record_id).",
        examples=["20230206013000_9901", "SYN-20230206_0000001.XX.9901..HN.MP"],
    ),
]

SEARCH_EXAMPLE = {
    "records": [
        {
            "provider": "tadas",
            "provider_record_id": "20230206013000_9901",
            "event_id": "90001",
            "event_time": "2023-02-06T01:30:00Z",
            "magnitude": 7.6,
            "magnitude_type": "Mw",
            "station_code": "9901",
            "epicentral_distance_km": 12.5,
            "raw": {"pga": 468.948529},
        }
    ],
    "total": 1,
    "truncated": False,
    "provider_notes": ["Filters applied server side by TADAS: ..."],
}
RECORD_EXAMPLE = {
    "metadata": {
        "provider": "tadas",
        "provider_record_id": "20230206013000_9901",
        "event_time": "2023-02-06T01:30:00Z",
        "magnitude": 7.6,
        "magnitude_type": "Mw",
        "station_code": "9901",
        "raw": {"PROCESSING": "Automatic Paolucci et al., 2011"},
    },
    "components": [
        {"dt": 0.01, "values": [0.194315, 0.220587, 0.191515], "units": "cm/s2", "component": "H1",
         "original_channel": "HNN"},
    ],
    "processing": [
        {"operation": "filter", "source": "provider",
         "parameters": {"type": "butterworth", "order": 1, "low_cut_hz": 0.04,
                        "high_cut_hz": 35.0}},
    ],
}  # fmt: skip


@router.get(
    "/search/{provider}",
    tags=["search"],
    summary="Search one provider",
    description="Query parameters are SearchQuery fields (times in ISO 8601, UTC). A field the "
    "provider does not list in supported_query_fields is refused with 400 "
    "unsupported_parameter, never silently ignored. Credentials (X-Provider-* headers) are "
    "needed only where the provider's auth_required_for includes search; they are used for "
    "this request only. Provider limits apply as listed in GET /providers; refusals pass "
    "through unchanged. Example: GET /search/tadas?start_time=2023-02-06T01:00:00Z&"
    "end_time=2023-02-06T02:00:00Z&min_magnitude=7.5&max_distance_km=25",
    responses=merge(ok(SEARCH_EXAMPLE), error_responses(*SEARCH)),
)
async def search(
    provider: ProviderName, query: Annotated[SearchQuery, Query()], creds: CredentialsDep
) -> SearchResult:
    return await get_provider(provider).search(query, creds)


@router.get(
    "/records/{provider}/{record_id}",
    tags=["records"],
    summary="Fetch one record",
    description="Downloads one record through the provider and returns it as a canonical "
    "Record: metadata, components with explicit units, and the provenance of what the "
    "provider already did to it. Credentials: per request, for providers that need them on "
    "fetch (ESM: account or X-Provider-Token). One download per call; no record is cached or "
    "stored.",
    responses=merge(ok(RECORD_EXAMPLE), error_responses(*FETCH)),
)
async def record(provider: ProviderName, record_id: RecordId, creds: CredentialsDep) -> Record:
    return await get_provider(provider).fetch(record_id, creds)
