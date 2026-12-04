"""Provider status: the result of `seisgate doctor`, served by /providers (docs/api.md).

A status file (status/providers.json, published nightly on the provider-status branch) holds one
ProviderStatus per provider. `classify` is the single place that turns check results into a
state; the runbook (docs/runbook-provider-change.md) explains what each state asks of a
maintainer.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from enum import StrEnum

from pydantic import BaseModel, Field

# Refusals seisgate passes through unchanged. A smoke check failing with one of these means the
# provider (or this environment) refused, not that the adapter is wrong: degraded, not broken.
PASSTHROUGH_CODES = frozenset(
    {"provider_rate_limited", "provider_auth_required", "provider_unavailable"}
)
CHECK_NAMES = ("healthcheck", "search", "fetch")


class ProviderState(StrEnum):
    OK = "ok"
    DEGRADED = "degraded"
    BROKEN = "broken"
    UNKNOWN = "unknown"


class Check(BaseModel):
    name: str = Field(description="healthcheck, search or fetch.")
    passed: bool
    duration_ms: float
    error_code: str | None = Field(
        default=None, description="Error dictionary code of the failure (docs/api.md)."
    )
    message: str | None = Field(default=None, description="What failed, without credentials.")


class ProviderStatus(BaseModel):
    provider: str
    kind: str = Field(
        default="live",
        description="live, or import: no live endpoint, only the healthcheck runs and it is "
        "never degraded or broken by a nightly run.",
    )
    state: ProviderState = ProviderState.UNKNOWN
    last_checked: datetime | None = Field(default=None, description="UTC; null if never.")
    last_ok: datetime | None = Field(default=None, description="UTC of the last ok state.")
    checks: list[Check] = Field(default_factory=list)
    failing_check: str | None = Field(
        default=None, description="The check that decided a degraded or broken state."
    )
    detecting_fixture: str | None = Field(
        default=None,
        description="Fixture name from ProviderChanged: re-record into SEISGATE_REAL_FIXTURES_DIR, "
        "then regenerate synthetic fixtures.",
    )
    seisgate_version: str | None = None
    manifest_last_verified: date | None = None
    note: str | None = Field(default=None, description="e.g. why live checks did not run.")


class StatusFile(BaseModel):
    generated_at: datetime
    seisgate_version: str
    providers: dict[str, ProviderStatus] = Field(default_factory=dict)


def classify(checks: Sequence[Check]) -> ProviderState:
    """The state rules (docs/runbook-provider-change.md, Signals):

    - unknown: nothing was checked;
    - broken: the healthcheck failed, or any check failed with something other than a
      passed through refusal (ProviderChanged, a record error, an unexpected exception);
    - degraded: the healthcheck passed and every failing check is a passed through refusal
      (rate limited, auth required because this environment has no credentials, unavailable);
    - ok: every check passed.
    """
    if not checks:
        return ProviderState.UNKNOWN
    failed = [c for c in checks if not c.passed]
    if not failed:
        return ProviderState.OK
    if any(c.name == "healthcheck" for c in failed):
        return ProviderState.BROKEN
    if all(c.error_code in PASSTHROUGH_CODES for c in failed):
        return ProviderState.DEGRADED
    return ProviderState.BROKEN


def deciding_check(checks: Sequence[Check], state: ProviderState) -> Check | None:
    """The failing check that explains `state`: the first non refusal failure when broken."""
    failed = [c for c in checks if not c.passed]
    if state is ProviderState.BROKEN:
        for check in failed:
            if check.name == "healthcheck" or check.error_code not in PASSTHROUGH_CODES:
                return check
    return failed[0] if failed else None
