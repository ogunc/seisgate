"""Provider manifest: the static, human maintained description of one provider adapter.

Each provider folder contains a manifest.yaml validated by ProviderManifest at import time.
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator, model_validator

from seisgate.models.record import SearchQuery

Operation = Literal["search", "fetch"]
OPERATIONS: tuple[Operation, ...] = ("search", "fetch")
# A live provider is searched and fetched over HTTP; an import provider has no live endpoint:
# the user downloads files from the provider themselves and hands them to seisgate (PEER).
ProviderKind = Literal["live", "import"]
ProviderOperation = Literal["search", "fetch", "import"]


class AuthType(StrEnum):
    NONE = "none"
    USER_CREDENTIALS = "user_credentials"
    API_TOKEN = "api_token"
    # the user's account (username + password) or a token the provider issued for it; never both
    USER_CREDENTIALS_OR_TOKEN = "user_credentials_or_token"


class ProviderManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    display_name: str
    homepage: HttpUrl
    kind: ProviderKind = "live"
    operations: list[ProviderOperation] = Field(
        default_factory=lambda: list[ProviderOperation](OPERATIONS),
        description="What seisgate does with this provider: search and fetch (live), or import "
        "(files the user downloaded from the provider).",
    )
    base_url: HttpUrl | None = Field(default=None, description="Required for live providers.")
    auth: AuthType
    auth_required_for: list[Operation] = Field(
        default_factory=lambda: list(OPERATIONS),
        description="Operations that need the user's credentials when auth is not 'none'.",
    )
    supported_query_fields: list[str] = Field(default_factory=list)
    known_limits: list[str] = Field(
        default_factory=list,
        description="Request rate, page size and quotas, copied from the provider's documentation.",
    )
    fetch_limit: int | None = Field(
        default=None,
        ge=1,
        description="The most records seisgate fetches from this provider for one request that "
        "needs several downloads (selection), taken from known_limits. None: seisgate's own "
        "conservative cap applies (seisgate.selection.select.DEFAULT_FETCH_LIMIT).",
    )
    formats: list[str] = Field(default_factory=list, description="Native file formats returned.")
    last_verified: date = Field(description="Date the fixtures were last re-recorded and checked.")
    fixtures_dir: str = Field(description="Fixture folder relative to the repository root.")
    synthetic: bool = Field(
        default=False,
        description="True for example providers with no real upstream; live smoke tests skip them.",
    )

    @model_validator(mode="after")
    def _auth_scope(self) -> ProviderManifest:
        if self.auth is not AuthType.NONE and not self.auth_required_for:
            raise ValueError(f"auth {self.auth.value} needs at least one auth_required_for entry")
        return self

    @model_validator(mode="after")
    def _kind_rules(self) -> ProviderManifest:
        if self.kind == "live":
            if self.base_url is None:
                raise ValueError("a live provider needs a base_url")
            if not self.operations or "import" in self.operations:
                raise ValueError("a live provider's operations are search and fetch")
            return self
        # import: seisgate never talks to the provider, so nothing to authenticate or query
        if self.operations != ["import"]:
            raise ValueError("an import provider's operations must be [import]")
        if self.auth is not AuthType.NONE or self.auth_required_for:
            raise ValueError("an import provider has auth none and auth_required_for []")
        if self.supported_query_fields or self.fetch_limit is not None:
            raise ValueError("an import provider has no supported_query_fields and no fetch_limit")
        return self

    @property
    def is_import(self) -> bool:
        return self.kind == "import"

    @field_validator("supported_query_fields")
    @classmethod
    def _known_fields(cls, fields: list[str]) -> list[str]:
        unknown = sorted(set(fields) - set(SearchQuery.model_fields))
        if unknown:
            raise ValueError(f"unknown SearchQuery field(s) in supported_query_fields: {unknown}")
        return fields


def load_manifest(path: Path) -> ProviderManifest:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: manifest must be a mapping")
    return ProviderManifest.model_validate(data)
