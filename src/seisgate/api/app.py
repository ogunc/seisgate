"""FastAPI application factory and error handling."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

import seisgate
from seisgate.api.openapi_docs import TAGS, add_component_schemas, document_validation_errors
from seisgate.api.routes import health, imports, process, providers, records, selection
from seisgate.models.errors import (
    MethodNotAllowed,
    PayloadTooLarge,
    RequestInvalid,
    RouteNotFound,
    SeisgateError,
)
from seisgate.settings import env_name, get_settings

logger = logging.getLogger("seisgate.api")


DESCRIPTION = (
    "seisgate retrieves strong motion earthquake records from official providers (AFAD TADAS, "
    "ESM) on your parameters, normalizes them into one canonical record model with provenance, "
    "and processes them: units, baseline, filter, resampling, intensity measures, response "
    "spectra, and TBDY 2018 record selection and amplitude scaling.\n\n"
    "**A free API, not free data.** Provider credentials are supplied per request "
    "(X-Provider-Username, X-Provider-Password, X-Provider-Token), used for that request only "
    "and never stored. Provider limits and refusals are passed through unchanged and never "
    "retried; no record file is cached.\n\n"
    "Every error has a stable `code`; see the error dictionary in docs/api.md."
)


def error_response(exc: SeisgateError) -> JSONResponse:
    headers = {}
    retry_after = getattr(exc, "retry_after", None)
    if retry_after is not None:
        headers["Retry-After"] = str(round(retry_after))
    return JSONResponse(exc.to_dict(), status_code=exc.status_code, headers=headers)


async def seisgate_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, SeisgateError)
    return error_response(exc)


async def validation_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """FastAPI's 422 in the error dictionary shape; `errors` keeps FastAPI's list."""
    assert isinstance(exc, RequestValidationError)
    errors = [
        {
            "loc": list(e.get("loc", ())),
            "msg": str(e.get("msg", "")),
            "type": str(e.get("type", "")),
        }
        for e in exc.errors()
    ]
    summary = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in errors[:5])
    return error_response(RequestInvalid(summary or "invalid request", errors))


async def http_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """Starlette's routing errors (unknown path, wrong method) in the dictionary shape."""
    assert isinstance(exc, StarletteHTTPException)
    if exc.status_code == 404:
        return error_response(RouteNotFound(f"no route {request.method} {request.url.path}"))
    if exc.status_code == 405:
        return error_response(
            MethodNotAllowed(f"{request.method} is not allowed on {request.url.path}")
        )
    error = SeisgateError(str(exc.detail))
    response = error_response(error)
    response.status_code = exc.status_code
    return response


async def unexpected_error_handler(request: Request, exc: Exception) -> JSONResponse:
    # Never echo the exception text: it could contain upstream payloads. Log the type only.
    logger.error("unhandled %s on %s %s", type(exc).__name__, request.method, request.url.path)
    return error_response(SeisgateError("internal error"))


# Routes that take an uploaded record (Record JSON or AT2) or archive get max_upload_bytes;
# every other body max_body_bytes. POST /select takes an upload only as multipart (a PEER ZIP).
UPLOAD_PATHS = frozenset({"/process", "/scale"})
UPLOAD_PREFIXES = ("/import/",)
MULTIPART_UPLOAD_PATHS = frozenset({"/select"})


def takes_upload(scope: Scope) -> bool:
    path = scope["path"]
    if path in UPLOAD_PATHS or path.startswith(UPLOAD_PREFIXES):
        return True
    content_type = dict(scope["headers"]).get(b"content-type", b"")
    return path in MULTIPART_UPLOAD_PATHS and content_type.startswith(b"multipart/form-data")


class BodyLimitMiddleware:
    """Refuses request bodies above the size settings with 413 payload_too_large: by the
    declared Content-Length before reading, and by counting the bytes actually received (a
    chunked body cannot slip past)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] not in ("POST", "PUT", "PATCH"):
            await self.app(scope, receive, send)
            return
        settings = get_settings()
        upload = takes_upload(scope)
        setting = "max_upload_bytes" if upload else "max_body_bytes"
        limit = getattr(settings, setting)

        def too_large(size: str) -> PayloadTooLarge:
            return PayloadTooLarge(
                f"request body of {size} bytes exceeds {limit} bytes "
                f"(setting {setting}, {env_name(setting)})"
            )

        declared = dict(scope["headers"]).get(b"content-length", b"")
        if declared.isdigit() and int(declared) > limit:
            await error_response(too_large(declared.decode()))(scope, receive, send)
            return
        # Read the body here, at most limit + 1 bytes, then replay it to the app. (Raising from
        # inside the app's own body read would surface as FastAPI's generic 400.)
        chunks: list[bytes] = []
        received = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body = message.get("body", b"")
            received += len(body)
            if received > limit:
                await error_response(too_large(f"more than {limit}"))(scope, receive, send)
                return
            chunks.append(body)
            if not message.get("more_body", False):
                break
        buffered = b"".join(chunks)
        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": buffered, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


def create_app() -> FastAPI:
    app = FastAPI(
        title="seisgate",
        version=seisgate.__version__,
        description=DESCRIPTION,
        license_info={"name": "MIT", "identifier": "MIT"},
        openapi_tags=TAGS,
    )

    def openapi() -> dict[str, Any]:
        if app.openapi_schema is None:
            schema = get_openapi(
                title=app.title,
                version=app.version,
                description=app.description,
                routes=app.routes,
                tags=app.openapi_tags,
                license_info=app.license_info,
            )
            add_component_schemas(schema, selection.SelectRequest)
            app.openapi_schema = document_validation_errors(schema)
        return app.openapi_schema

    app.openapi = openapi  # type: ignore[method-assign]
    app.add_exception_handler(SeisgateError, seisgate_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_error_handler)
    app.add_exception_handler(Exception, unexpected_error_handler)
    app.add_middleware(BodyLimitMiddleware)
    origins = get_settings().cors_origins
    if origins:  # CORS is off unless an allow list is configured (SEISGATE_CORS_ORIGINS)
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_methods=["GET", "POST"],
            allow_headers=["*"],
            expose_headers=["Retry-After", "X-Seisgate-Provenance", "X-Seisgate-Scale-Factor",
                            "X-Seisgate-Selection-Status", "Content-Disposition"],
        )  # fmt: skip
    app.include_router(health.router)
    app.include_router(providers.router)
    app.include_router(records.router)
    app.include_router(process.router)
    app.include_router(imports.router)
    app.include_router(selection.router)
    return app
