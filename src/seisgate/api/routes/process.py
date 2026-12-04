"""Processing routes (docs/processing.md#api).

POST /process/{provider}/{record_id}   fetch through the provider, then process
POST /process                          process an uploaded record (JSON or AT2)

Both take a ProcessRequest: operations (CLI syntax, applied in order), outputs, force and
spectrum options. JSON outputs (record, peaks, intensity, spectrum) come back as one JSON body
with each output under its key and the provenance always present. A file output (at2, csv)
comes back as a download: one file when that is all there is, otherwise a ZIP (AT2 for a
three component record is three files, and JSON outputs requested alongside files go into the
ZIP as result.json). Errors use the seisgate error JSON: ProcessingError and AlreadyProcessed
400, provider errors as mapped by the adapters, bodies above the max_upload_bytes setting 413
(enforced for every route by the body limit middleware in api/app.py).
"""

from __future__ import annotations

import io
import json
import zipfile
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Path, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, ValidationError, model_validator
from starlette.datastructures import UploadFile

from seisgate.api.deps import provider_credentials
from seisgate.api.openapi_docs import FETCH, IMPORT, PROCESS, UPLOAD, error_responses, merge
from seisgate.api.routes.imports import import_provider
from seisgate.models.errors import ProcessingError, RecordNotFound, SeisgateError
from seisgate.models.record import Record
from seisgate.processing.export import from_at2
from seisgate.processing.pipeline import ProcessOutcome, ProcessRequest, ProcessResult, process
from seisgate.processing.provenance import describe
from seisgate.providers import get_provider
from seisgate.providers.base import Credentials

router = APIRouter(tags=["process"])

CredentialsDep = Annotated[Credentials | None, Depends(provider_credentials)]

UPLOAD_PROVIDER = "upload"
ZIP_MAGIC = b"PK\x03\x04"

PROCESS_REQUEST_EXAMPLE = {
    "operations": ["units:to=g", "baseline:linear", "filter:bandpass,0.1,25"],
    "outputs": ["record", "peaks", "spectrum"],
    "force": True,
    "spectrum": {"periods": [0.1, 0.2, 0.5, 1.0, 2.0], "damping": 0.05},
}
AT2_EXAMPLE = (
    "PEER NGA STRONG MOTION DATABASE RECORD\n"
    "XX 9901, 02/06/2023, HNN\n"
    "ACCELERATION TIME SERIES IN UNITS OF G\n"
    "NPTS=     3, DT=   .0100 SEC\n"
    "   .1234567E-02  -.2345678E-02   .3456789E-02\n"
)
PROCESS_RESULT_EXAMPLE = {
    "provenance": [
        {"operation": "baseline", "source": "provider",
         "parameters": {"method": "BASELINE REMOVED"}},
        {"operation": "units", "source": "seisgate", "parameters": {"from": ["cm/s2"], "to": "g"},
         "library": "numpy", "library_version": "2.5.4"},
    ],
    "peaks": {"components": [{"component": "H1", "pga": {"value": 0.4782, "signed_value": 0.4782,
              "time_s": 21.44, "units": "g"}}]},
}  # fmt: skip


def file_responses(*errors: type[SeisgateError]) -> dict[int | str, dict[str, Any]]:
    return merge(
        {
            200: {
                "model": ProcessResult,
                "description": "JSON outputs (one key per output, provenance always present), "
                "or the requested file(s): one AT2 or CSV file, or a ZIP when there are several "
                "files or files plus JSON outputs (result.json). File downloads carry the "
                "provenance in the X-Seisgate-Provenance header.",
                "content": {
                    "application/json": {"example": PROCESS_RESULT_EXAMPLE},
                    "application/zip": {},
                    "text/csv": {},
                    "text/plain": {"description": "one PEER AT2 file"},
                },
            }
        },
        error_responses(*errors),
    )


class UploadRequest(ProcessRequest):
    """ProcessRequest plus the record: canonical Record JSON or the text of a PEER AT2 file."""

    model_config = ConfigDict(extra="forbid")

    record: Record | None = None
    at2: str | None = None

    @model_validator(mode="after")
    def _one_record(self) -> UploadRequest:
        if (self.record is None) == (self.at2 is None):
            raise ValueError("give exactly one of 'record' or 'at2'")
        return self


def _provenance_header(outcome: ProcessOutcome) -> str:
    """The provenance as one header value for file downloads (ASCII, one line per step)."""
    lines = [describe(step) for step in outcome.record.processing]
    return json.dumps(lines, ensure_ascii=True)


def _respond(outcome: ProcessOutcome, stem: str) -> Response:
    if not outcome.files:
        return JSONResponse(outcome.result.model_dump(mode="json", exclude_none=True))
    headers = {"X-Seisgate-Provenance": _provenance_header(outcome)}
    json_parts = outcome.result.model_dump(mode="json", exclude_none=True)
    has_json = set(json_parts) - {"provenance"}
    if len(outcome.files) == 1 and not has_json:
        [(name, (content, media_type))] = outcome.files.items()
        headers["Content-Disposition"] = f'attachment; filename="{name}"'
        return Response(content, media_type=media_type, headers=headers)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, (content, _) in outcome.files.items():
            archive.writestr(name, content)
        if has_json:
            archive.writestr("result.json", json.dumps(json_parts))
    headers["Content-Disposition"] = f'attachment; filename="{stem}.zip"'
    return Response(buffer.getvalue(), media_type="application/zip", headers=headers)


def _safe_stem(text: str) -> str:
    stem = "".join(c if c.isalnum() or c in "-_." else "_" for c in text).strip("._")
    return stem[:80] or "record"


@router.post(
    "/process/{provider}/{record_id}",
    summary="Fetch and process a provider record",
    description="Fetches one record through the provider (credentials from the X-Provider-* "
    "headers, used for this request only), applies the operations in order (CLI syntax, e.g. "
    "'units:to=g', 'baseline:linear', 'filter:bandpass,0.1,25', 'resample:dt=0.01', "
    "'integrate') and returns the requested outputs. Baseline and filter refuse to repeat what "
    "the provider already did unless force is true (already_processed). One provider download "
    "per call; its limits and refusals pass through unchanged.",
    responses=file_responses(*FETCH, *PROCESS),
    response_model=None,
)
async def process_provider_record(
    provider: Annotated[str, Path(description="Provider name.", examples=["tadas"])],
    record_id: Annotated[
        str,
        Path(description="Record id from the provider's search.", examples=["20230206013000_9901"]),
    ],
    request: Annotated[
        ProcessRequest,
        Body(
            openapi_examples={
                "units_filter_spectrum": {
                    "summary": "Convert to g, detrend, band-pass (forced), peaks and spectrum",
                    "value": PROCESS_REQUEST_EXAMPLE,
                },
                "at2": {
                    "summary": "AT2 download (ZIP of 3 files)",
                    "value": {"operations": ["units:to=g"], "outputs": ["at2"]},
                },
            }
        ),
    ],
    creds: CredentialsDep,
) -> Response:
    record = await get_provider(provider).fetch(record_id, creds)
    stem = _safe_stem(f"{provider}_{record_id}")
    return _respond(process(record, request, stem), stem)


async def _read_body(request: Request) -> bytes:
    """The raw body; its size is limited by the body limit middleware (max_upload_bytes)."""
    return b"".join([chunk async for chunk in request.stream()])


def validated(model: type[BaseModel], data: Any) -> Any:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise RequestValidationError(exc.errors(include_url=False)) from None


async def _from_multipart(request: Request, body: bytes) -> tuple[Record, ProcessRequest, str]:
    async def replay() -> dict[str, Any]:
        return {"type": "http.request", "body": body, "more_body": False}

    form = await Request(request.scope, receive=replay).form()
    upload = form.get("file")
    if not isinstance(upload, UploadFile):
        raise ProcessingError("multipart upload needs a 'file' part (AT2 or Record JSON)")
    content = await upload.read()
    name = upload.filename or "record"
    options = form.get("request")
    if options is not None and not isinstance(options, str):
        raise ProcessingError("the 'request' part must be JSON text")
    try:
        parsed = json.loads(options) if options else {}
    except json.JSONDecodeError as exc:
        raise ProcessingError(f"the 'request' part is not valid JSON: {exc.msg}") from None
    process_request = validated(ProcessRequest, parsed)
    if name.lower().endswith(".zip") or content[:4] == ZIP_MAGIC:
        record_id = form.get("record_id")
        provider = form.get("provider") or "peer"
        if not isinstance(record_id, str | None) or not isinstance(provider, str):
            raise ProcessingError("'record_id' and 'provider' must be text fields")
        record = _from_archive(content, provider, record_id)
        name = f"{provider}_{record.metadata.provider_record_id}"
    elif name.lower().endswith(".at2"):
        record = from_at2(content, record_id=name.rsplit(".", 1)[0])
    elif content.lstrip()[:1] == b"{":
        record = validated(Record, json.loads(content))
    else:
        raise ProcessingError(
            f"{name}: expected a PEER .AT2 file, a PEER time series .zip or a Record JSON file"
        )
    return record, process_request, name.rsplit(".", 1)[0]


def _from_archive(content: bytes, provider: str, record_id: str | None) -> Record:
    """One record of an import provider's archive (PEER ZIP): the one named by record_id (the
    RSN for PEER), or the only one."""
    records, _ = import_provider(provider).import_report(content)
    if record_id is None:
        if len(records) != 1:
            ids = [r.metadata.provider_record_id for r in records]
            raise ProcessingError(
                f"the archive holds {len(records)} records {ids}: name one in 'record_id'"
            )
        return records[0]
    for record in records:
        if record.metadata.provider_record_id == record_id.strip():
            return record
    raise RecordNotFound(provider, record_id, f"record {record_id!r} is not in the archive")


def _as_upload(record: Record) -> Record:
    """Uploaded records report provider 'upload'; the original provider stays in raw."""
    original = record.metadata.provider
    raw = {**record.metadata.raw, "original_provider": original}
    metadata = record.metadata.model_copy(update={"provider": UPLOAD_PROVIDER, "raw": raw})
    return record.model_copy(update={"metadata": metadata})


@router.post(
    "/process",
    summary="Process an uploaded record",
    description="Processes a record you upload instead of fetching one: a JSON body with "
    "'record' (canonical Record JSON) or 'at2' (PEER AT2 text) plus the ProcessRequest fields, "
    "or multipart with a 'file' part (.AT2, Record JSON, or a PEER time series .zip with a "
    "'record_id' part naming the RSN to process) and an optional 'request' part "
    "(ProcessRequest as JSON text). The result reports provider 'upload' (the original "
    "provider stays in raw.original_provider). No provider is called. Uploads above the "
    "documented limit are refused with 413 payload_too_large.",
    responses=file_responses(*PROCESS, *UPLOAD, *IMPORT, RecordNotFound),
    response_model=None,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "example": {
                        "at2": AT2_EXAMPLE,
                        "operations": ["baseline:linear"],
                        "outputs": ["peaks", "intensity"],
                    },
                    "schema": {
                        "allOf": [
                            {"$ref": "#/components/schemas/ProcessRequest"},
                            {
                                "type": "object",
                                "properties": {
                                    "record": {"$ref": "#/components/schemas/Record"},
                                    "at2": {"type": "string", "description": "AT2 file text"},
                                },
                            },
                        ]
                    },
                },
                "multipart/form-data": {
                    "example": {
                        "file": "(binary: xx9901_hnn.AT2)",
                        "request": '{"operations": ["units:to=cm/s2"], "outputs": ["spectrum"]}',
                    },
                    "schema": {
                        "type": "object",
                        "required": ["file"],
                        "properties": {
                            "file": {
                                "type": "string",
                                "format": "binary",
                                "description": "PEER .AT2 file, Record JSON file, or PEER "
                                "time series .zip",
                            },
                            "record_id": {
                                "type": "string",
                                "description": "With a .zip: the record to process (PEER: "
                                "the RSN); optional when the ZIP holds one record",
                            },
                            "request": {
                                "type": "string",
                                "description": "ProcessRequest as JSON text (optional)",
                            },
                        },
                    },
                },
            },
        }
    },
)
async def process_upload(request: Request) -> Response:
    """Process an uploaded record: JSON body {record | at2, operations, outputs, force,
    spectrum} or multipart (file + optional request JSON). At most 50 MB."""
    body = await _read_body(request)
    content_type = request.headers.get("content-type", "")
    if content_type.startswith("multipart/form-data"):
        record, process_request, stem = await _from_multipart(request, body)
    else:
        try:
            data = json.loads(body or b"null")
        except json.JSONDecodeError as exc:
            raise ProcessingError(f"body is not valid JSON: {exc.msg}") from None
        upload = validated(UploadRequest, data)
        record = upload.record or from_at2(upload.at2 or "")
        process_request = ProcessRequest.model_validate(
            upload.model_dump(exclude={"record", "at2"})
        )
        stem = "upload"
    stem = _safe_stem(stem)
    return _respond(process(_as_upload(record), process_request, stem), stem)
