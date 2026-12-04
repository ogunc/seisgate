"""Live smoke tests: one healthcheck, one search and one fetch per real provider.

Run with `pytest -m live`. Never part of the offline CI; the nightly provider health workflow
runs the same checks through `seisgate doctor --live` (one implementation: seisgate/doctor.py).
Providers needing credentials read them from SEISGATE_<NAME>_USERNAME (or SEISGATE_<NAME>_EMAIL,
e.g. for ESM, whose account name is an e-mail address), SEISGATE_<NAME>_PASSWORD and
SEISGATE_<NAME>_TOKEN and are skipped for the operations that need them when these are not set.
The values are never printed. Synthetic providers (no real upstream) are not collected.
"""

from __future__ import annotations

import pytest

from seisgate.doctor import (
    credentials_needed,
    env_credentials,
    live_provider_names,
    smoke_fetch,
    smoke_healthcheck,
    smoke_search,
)
from seisgate.providers import get_provider
from seisgate.providers.base import Credentials, HealthStatus

LIVE_PROVIDERS = live_provider_names()

# Live operations that cannot be verified yet, with the roadmap step that will verify them.
PENDING: dict[tuple[str, str], str] = {}

pytestmark = [
    pytest.mark.live,
    pytest.mark.provider,
    pytest.mark.parametrize("name", LIVE_PROVIDERS),
]


def credentials_or_skip(name: str, operation: str) -> Credentials | None:
    creds = env_credentials(name)
    if credentials_needed(get_provider(name), operation) and creds is None:
        reason = PENDING.get((name, operation))
        pytest.skip(reason or f"set SEISGATE_{name.upper()}_* to run {name} {operation} live")
    return creds


async def test_live_healthcheck(name: str) -> None:
    health = await smoke_healthcheck(get_provider(name))
    assert health.status is HealthStatus.OK, health.detail


async def test_live_search(name: str) -> None:
    await smoke_search(get_provider(name), credentials_or_skip(name, "search"))


async def test_live_fetch(name: str) -> None:
    creds = credentials_or_skip(name, "fetch")
    provider = get_provider(name)
    await smoke_fetch(provider, await smoke_search(provider, creds), creds)
