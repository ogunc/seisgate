"""Runtime settings: request guards, provider timeout, status file, CORS (docs/api.md).

Each setting has a default and can be overridden by an environment variable named
SEISGATE_<FIELD NAME IN CAPITALS>, e.g. SEISGATE_MAX_OPERATIONS=30. Lists are comma separated.
Settings are read from the environment on every call to get_settings(), so a change takes
effect without restarting tests; the API reads them per request.

pydantic-settings is not a dependency: this module validates the same way with plain pydantic.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, Field, ValidationError, field_validator

ENV_PREFIX = "SEISGATE_"
MB = 1024 * 1024


class Settings(BaseModel):
    max_body_bytes: int = Field(
        default=1 * MB, gt=0, description="Largest JSON body for routes that take no upload."
    )
    max_upload_bytes: int = Field(
        default=50 * MB,
        gt=0,
        description="Largest body for POST /process, POST /scale, POST /import/{provider} and "
        "a multipart POST /select.",
    )
    max_import_uncompressed_bytes: int = Field(
        default=256 * MB,
        gt=0,
        description="Largest total uncompressed size of an imported archive (e.g. a PEER ZIP).",
    )
    max_operations: int = Field(default=20, gt=0, description="Operations per process request.")
    max_periods: int = Field(default=1000, gt=0, description="Periods in one spectrum request.")
    min_period_s: float = Field(
        default=0.005, gt=0, description="Smallest non-zero spectral period (T = 0 is allowed)."
    )
    max_damping: float = Field(default=0.5, gt=0, lt=1, description="Largest damping ratio.")
    max_fetch_total: int = Field(
        default=50, gt=0, description="Sum of fetch budgets over all providers in one selection."
    )
    provider_timeout_s: float = Field(
        default=30.0, gt=0, description="Connect and read timeout of every provider request."
    )
    provider_status_file: str = Field(
        default="status/providers.json",
        description="Status file written by seisgate doctor; relative to the working directory.",
    )
    provider_status_cache_s: float = Field(
        default=60.0, ge=0, description="How long /providers reuses the status file it read."
    )
    cors_origins: list[str] = Field(
        default_factory=list, description="CORS allow list; empty means CORS is off."
    )

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split(cls, value: Any) -> Any:
        if isinstance(value, str):
            return [part.strip() for part in value.split(",") if part.strip()]
        return value


def env_name(field: str) -> str:
    return f"{ENV_PREFIX}{field.upper()}"


def get_settings(environ: Mapping[str, str] | None = None) -> Settings:
    env = os.environ if environ is None else environ
    values = {f: env[env_name(f)] for f in Settings.model_fields if env_name(f) in env}
    try:
        return Settings.model_validate(values)
    except ValidationError as exc:
        names = ", ".join(env_name(str(e["loc"][0])) for e in exc.errors())
        raise ValueError(f"invalid seisgate setting(s) {names}: {exc}") from exc
