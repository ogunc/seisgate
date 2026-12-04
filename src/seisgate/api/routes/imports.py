"""Import routes (docs/api.md#import).

POST /import/{provider}   an archive the user downloaded from an import provider (PEER: the
                          NGA-West2 time series ZIP) in, canonical Records out

seisgate never contacts an import provider: the user signs in and downloads in their own
browser, under the provider's limits and terms, and uploads the archive here. The upload is
limited by max_upload_bytes (body limit middleware) and its unpacked size by
max_import_uncompressed_bytes.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Path, Request
from pydantic import BaseModel, Field
from starlette.datastructures import UploadFile

from seisgate.api.openapi_docs import (
    IMPORT,
    INVALID,
    PROVIDER_LOOKUP,
    UPLOAD,
    error_responses,
    merge,
    ok,
)
from seisgate.models.errors import ImportInvalid, ProcessingError, UnsupportedParameter
from seisgate.models.record import Record
from seisgate.providers import get_provider
from seisgate.providers.base import ImportProvider

router = APIRouter(tags=["import"])


class ImportResult(BaseModel):
    records: list[Record] = Field(description="One canonical Record per record of the archive.")
    count: int = Field(description="Number of records.")
    warnings: list[str] = Field(
        default_factory=list,
        description="What did not line up in the archive, e.g. records listed in PEER's "
        "_SearchResults.csv without files, or AT2 files without a row.",
    )


IMPORT_EXAMPLE = {
    "records": [
        {
            "metadata": {
                "provider": "peer",
                "provider_record_id": "20",
                "event_id": "Synthetic Event-01",
                "magnitude": 6.6,
                "station_name": "Synthetic Station A",
                "vs30": 360.0,
                "rjb_km": 12.5,
                "rrup_km": 14.25,
                "raw": {"rsn": 20, "year": "2001", "mechanism": "strike slip",
                        "lowest_usable_frequency_hz": 0.25},
            },
            "components": [{"component": "H1", "dt": 0.005, "units": "g",
                            "original_channel": "44", "values": [0.0, 1.1e-05, "..."]}],
            "processing": [
                {"operation": "baseline", "source": "provider",
                 "parameters": {"processed_by": "PEER", "method": "NGA-West2 processing"}},
                {"operation": "filter", "source": "provider",
                 "note": "processed by PEER, filter corners per record in flatfile; lowest "
                 "usable frequency = 0.25 Hz"},
            ],
            "provider_series": [{"component": "H1", "dt": 0.005, "units": "cm/s",
                                 "values": ["..."]}],
        }
    ],
    "count": 1,
    "warnings": ["RSN 57 is in _SearchResults.csv but has no files"],
}  # fmt: skip


def import_provider(name: str) -> ImportProvider:
    provider = get_provider(name)
    if not isinstance(provider, ImportProvider):
        raise UnsupportedParameter(
            name,
            ["import"],
            f"{name} is a live provider: use GET /search/{name} and GET /records/{name}/{{id}}",
        )
    return provider


async def archive_from(request: Request, body: bytes, provider: str, field: str = "file") -> bytes:
    """The archive: the raw body (application/zip or application/octet-stream) or the `field`
    part of a multipart form."""
    content_type = request.headers.get("content-type", "")
    if not content_type.startswith("multipart/form-data"):
        if not body:
            raise ImportInvalid(provider, "empty body: send the archive as the body or a 'file'")
        return body

    async def replay() -> dict[str, object]:
        return {"type": "http.request", "body": body, "more_body": False}

    form = await Request(request.scope, receive=replay).form()
    upload = form.get(field)
    if not isinstance(upload, UploadFile):
        raise ProcessingError(f"multipart upload needs a '{field}' part (the archive)")
    return await upload.read()


@router.post(
    "/import/{provider}",
    summary="Import an archive downloaded from an import provider",
    description="Turns an archive you downloaded yourself into canonical Records. For PEER "
    "(kind import): sign in at ngawest2.berkeley.edu in your browser, search, download the "
    "time series ZIP, and upload it unchanged, as the body (application/zip) or as the 'file' "
    "part of a multipart form. seisgate never signs in to PEER or downloads from it; PEER's "
    "own download limits (about 200 records per two weeks, 400 per month) apply to your "
    "account. Each record has its three acceleration components in g, PEER's velocity and "
    "displacement as provider_series, and PEER's processing as provider steps. warnings list "
    "records of _SearchResults.csv without files and files without a row. No provider is "
    "called. Uploads above max_upload_bytes are refused with 413; archives that unpack to "
    "more than max_import_uncompressed_bytes with 400 limit_exceeded.",
    responses=merge(
        ok(IMPORT_EXAMPLE, "The imported records."),
        error_responses(*IMPORT, *PROVIDER_LOOKUP, *INVALID, *UPLOAD),
    ),
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/zip": {"schema": {"type": "string", "format": "binary"}},
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "required": ["file"],
                        "properties": {
                            "file": {
                                "type": "string",
                                "format": "binary",
                                "description": "The archive, e.g. PEER's time series ZIP",
                            }
                        },
                    },
                    "example": {"file": "(binary: UnscaledAccRecord12345.zip)"},
                },
            },
        }
    },
)
async def import_archive(
    provider: Annotated[str, Path(description="An import provider.", examples=["peer"])],
    request: Request,
) -> ImportResult:
    """Import an archive (PEER: the NGA-West2 time series ZIP) into Records."""
    adapter = import_provider(provider)
    body = b"".join([chunk async for chunk in request.stream()])
    raw = await archive_from(request, body, provider)
    records, warnings = adapter.import_report(raw)
    return ImportResult(records=records, count=len(records), warnings=warnings)
