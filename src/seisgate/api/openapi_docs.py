"""OpenAPI building blocks shared by the routes: the error body, error responses grouped by HTTP
status and listing the dictionary codes, and tag descriptions (docs/api.md)."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from pydantic import BaseModel, Field

from seisgate.models.errors import (
    AlreadyProcessed,
    ImportInvalid,
    LimitExceeded,
    PayloadTooLarge,
    ProcessingError,
    ProviderAuthFailed,
    ProviderAuthRequired,
    ProviderChanged,
    ProviderError,
    ProviderNotFound,
    ProviderRateLimited,
    ProviderUnavailable,
    RecordNotDownloadable,
    RecordNotFound,
    RequestInvalid,
    SeisgateError,
    UnsupportedParameter,
)

TAGS = [
    {"name": "system", "description": "Service health."},
    {
        "name": "providers",
        "description": "Registered providers: authentication, supported search fields, "
        "documented limits and the date each adapter was last verified.",
    },
    {
        "name": "search",
        "description": "Search one provider's catalogue with the common SearchQuery fields.",
    },
    {"name": "records", "description": "Fetch one record as a canonical Record."},
    {
        "name": "process",
        "description": "Processing (units, baseline, filter, resample, integrate) and outputs "
        "(record, peaks, intensity measures, response spectra, AT2, CSV).",
    },
    {
        "name": "import",
        "description": "Import archives you downloaded from an import provider (PEER "
        "NGA-West2 time series ZIP) as canonical Records; seisgate never contacts the provider.",
    },
    {
        "name": "selection",
        "description": "TBDY 2018 target spectra, amplitude scaling and bounded record selection.",
    },
]


class ErrorBody(BaseModel):
    """The JSON body of every error response (docs/api.md#error-dictionary)."""

    code: str = Field(description="Stable error code, e.g. provider_rate_limited.")
    message: str = Field(description="One line description of the error class.")
    error: str = Field(description="Exception class name (kept from the first API version).")
    provider: str | None = Field(default=None, description="Provider involved, if any.")
    detail: str = Field(description="What happened in this request.")
    retry_after: float | None = Field(
        default=None, description="Seconds to wait (rate limits); also the Retry-After header."
    )
    user_action: str = Field(description="What the caller can do about it.")


def _example(cls: type[SeisgateError]) -> dict[str, Any]:
    return {
        "code": cls.code,
        "message": cls.message,
        "error": cls.__name__,
        "provider": "tadas" if issubclass(cls, ProviderError) else None,
        "detail": cls.__doc__.strip().splitlines()[0] if cls.__doc__ else cls.message,
        "retry_after": 30.0 if cls is ProviderRateLimited else None,
        "user_action": cls.user_action,
    }


def error_responses(*classes: type[SeisgateError]) -> dict[int | str, dict[str, Any]]:
    """`responses=` entries: one per HTTP status, listing every code that status can carry."""
    by_status: dict[int, list[type[SeisgateError]]] = defaultdict(list)
    for cls in classes:
        if cls not in by_status[cls.status_code]:
            by_status[cls.status_code].append(cls)
    out: dict[int | str, dict[str, Any]] = {}
    for status, members in sorted(by_status.items()):
        codes = ", ".join(f"`{c.code}`" for c in members)
        out[status] = {
            "model": ErrorBody,
            "description": f"Error codes: {codes} (docs/api.md#error-dictionary).",
            "content": {"application/json": {"example": _example(members[0])}},
        }
    return out


def merge(*parts: dict[int | str, dict[str, Any]]) -> dict[int | str, dict[str, Any]]:
    merged: dict[int | str, dict[str, Any]] = {}
    for part in parts:
        for status, spec in part.items():
            if status in merged:
                codes = [merged[status].get("description", ""), spec.get("description", "")]
                merged[status] = {**merged[status], **spec, "description": " ".join(codes)}
            else:
                merged[status] = spec
    return merged


def ok(
    example: Any, description: str = "Success.", media: str = "application/json"
) -> dict[int | str, dict[str, Any]]:
    return {200: {"description": description, "content": {media: {"example": example}}}}


# Error sets reused by routes.
INVALID = (RequestInvalid,)
PROVIDER_LOOKUP = (ProviderNotFound,)
PROVIDER_CALL = (
    ProviderNotFound,
    ProviderAuthRequired,
    ProviderAuthFailed,
    ProviderRateLimited,
    ProviderUnavailable,
    ProviderChanged,
)
SEARCH = (*PROVIDER_CALL, UnsupportedParameter, RequestInvalid)
FETCH = (*PROVIDER_CALL, RecordNotFound, RecordNotDownloadable, UnsupportedParameter)
PROCESS = (ProcessingError, AlreadyProcessed, UnsupportedParameter, RequestInvalid, LimitExceeded)
UPLOAD = (PayloadTooLarge,)
IMPORT = (ImportInvalid, ProviderChanged, UnsupportedParameter, ProcessingError, LimitExceeded)


def add_component_schemas(schema: dict[str, Any], *models: type[BaseModel]) -> dict[str, Any]:
    """Add request models that routes read by hand (multipart or JSON) to the components, so
    their hand written requestBody can $ref them; existing components are kept."""
    from pydantic.json_schema import models_json_schema

    _, defs = models_json_schema(
        [(m, "validation") for m in models], ref_template="#/components/schemas/{model}"
    )
    components = schema.setdefault("components", {}).setdefault("schemas", {})
    for name, definition in defs.get("$defs", {}).items():
        components.setdefault(name, definition)
    return schema


def document_validation_errors(schema: dict[str, Any]) -> dict[str, Any]:
    """FastAPI documents its own 422 body on every route with parameters; seisgate answers 422
    with the error dictionary shape (`request_invalid`), so the schema says that instead."""
    example = {**_example(RequestInvalid), "errors": [
        {"loc": ["body", "target", "sds"], "msg": "Input should be greater than 0",
         "type": "greater_than"}
    ]}  # fmt: skip
    for item in schema.get("paths", {}).values():
        for op in item.values():
            responses = op.get("responses", {}) if isinstance(op, dict) else {}
            if "422" in responses:
                responses["422"] = {
                    "description": "Error codes: `request_invalid` (docs/api.md#error-dictionary).",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorBody"},
                            "example": example,
                        }
                    },
                }
    return schema
