from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel, Field

import seisgate
from seisgate.api.openapi_docs import ok

router = APIRouter(tags=["system"])


class HealthResponse(BaseModel):
    status: str = Field(description="Always 'ok' when the API answers.", examples=["ok"])
    version: str = Field(description="seisgate version.", examples=[seisgate.__version__])


@router.get(
    "/health",
    summary="Service health",
    description="Answers when the API process is up. It does not call any provider; provider "
    "status is listed by GET /providers. Used by the Docker HEALTHCHECK.",
    responses=ok({"status": "ok", "version": seisgate.__version__}),
)
def health() -> HealthResponse:
    return HealthResponse(status="ok", version=seisgate.__version__)
