"""Provider smoke checks shared by the live tests and `seisgate doctor`.

One healthcheck, one smoke search and one smoke fetch per provider, nothing more: the live
pytest suite (tests/live/test_live_smoke.py) and the nightly doctor run call the same functions
here, so there is one implementation of what "the provider still works" means.

Credentials come from SEISGATE_<NAME>_USERNAME (or _EMAIL), _PASSWORD and _TOKEN. They are
passed to the provider for that call only and never printed or written: check messages are
exception details, which never contain credentials.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar

import seisgate
from seisgate.models.errors import ProviderChanged, SeisgateError
from seisgate.models.record import Record, SearchResult
from seisgate.models.status import (
    Check,
    ProviderState,
    ProviderStatus,
    StatusFile,
    classify,
    deciding_check,
)
from seisgate.providers import get_provider, list_providers
from seisgate.providers.base import (
    IMPORT_ONLY_NOTE,
    Credentials,
    HealthStatus,
    Provider,
    ProviderHealth,
)
from seisgate.providers.manifest import AuthType

logger = logging.getLogger("seisgate.doctor")

T = TypeVar("T")
# ProviderChanged's message names its fixture; a healthcheck reports it only in its detail.
_FIXTURE_IN_DETAIL = re.compile(r"\(detected by fixture ([^;)]+);")


class SmokeCheckFailed(AssertionError):
    """A smoke check got an answer that is not an error but is not usable either."""


def live_provider_names() -> list[str]:
    """Every registered provider with a live upstream (synthetic and import providers have
    nothing to search or fetch)."""
    return [m.name for m in list_providers() if not m.synthetic and not m.is_import]


def doctor_provider_names() -> list[str]:
    """What `seisgate doctor` checks by default: every real provider, import providers
    included (they report their kind, never a live result)."""
    return [m.name for m in list_providers() if not m.synthetic]


def env_credentials(name: str, environ: Mapping[str, str] | None = None) -> Credentials | None:
    env = os.environ if environ is None else environ
    prefix = f"SEISGATE_{name.upper()}_"
    values = {field: env.get(prefix + field.upper()) for field in ("username", "password", "token")}
    values["username"] = values["username"] or env.get(prefix + "EMAIL")
    if not any(values.values()):
        return None
    return Credentials.model_validate(values)


def credentials_needed(provider: Provider, operation: str) -> bool:
    manifest = provider.manifest
    return manifest.auth is not AuthType.NONE and operation in manifest.auth_required_for


async def smoke_healthcheck(provider: Provider) -> ProviderHealth:
    return await provider.healthcheck()


async def smoke_search(provider: Provider, creds: Credentials | None) -> SearchResult:
    result = await provider.search(provider.smoke_query(), creds)
    if not result.records:
        raise SmokeCheckFailed(f"{provider.name} smoke search returned no records")
    return result


async def smoke_fetch(
    provider: Provider, result: SearchResult, creds: Credentials | None
) -> Record:
    record = await provider.fetch(provider.smoke_record_id(result), creds)
    if not isinstance(record, Record) or not record.components:
        raise SmokeCheckFailed(f"{provider.name} smoke fetch returned a record without components")
    return record


async def _timed(name: str, work: Callable[[], Awaitable[T]]) -> tuple[Check, T | None, str | None]:
    """Run one check; return the Check, the value (None on failure) and a detecting fixture."""
    started = time.perf_counter()

    def done(**fields: Any) -> Check:
        duration = round((time.perf_counter() - started) * 1000, 1)
        return Check(name=name, duration_ms=duration, **fields)

    try:
        value = await work()
    except ProviderChanged as exc:
        return done(passed=False, error_code=exc.code, message=exc.detail), None, exc.fixture
    except SeisgateError as exc:
        return done(passed=False, error_code=exc.code, message=exc.detail), None, None
    except Exception as exc:  # an unexpected failure is exactly what doctor must report
        return done(passed=False, message=f"{type(exc).__name__}: {exc}"), None, None
    return done(passed=True), value, None


async def check_provider(
    name: str,
    *,
    live: bool,
    environ: Mapping[str, str] | None = None,
    previous: ProviderStatus | None = None,
) -> ProviderStatus:
    """Healthcheck, then (live) one smoke search and one smoke fetch.

    A failed healthcheck stops there: the provider is broken and further requests would only
    add load. A failed search leaves nothing to fetch. Without the credentials a fetch needs,
    the fetch is not attempted and is recorded as provider_auth_required (degraded).

    An import provider has no live endpoint: only its healthcheck (no request, always ok) runs,
    with or without `live`, so a nightly run never makes it degraded or broken."""
    provider = get_provider(name)
    checks: list[Check] = []
    fixture: str | None = None
    if provider.manifest.is_import:
        live = False

    health_check, health, _ = await _timed("healthcheck", lambda: smoke_healthcheck(provider))
    if health is not None and health.status is not HealthStatus.OK:
        found = _FIXTURE_IN_DETAIL.search(health.detail or "")
        fixture = found.group(1) if found else None
        health_check = health_check.model_copy(
            update={
                "passed": False,
                "error_code": "provider_changed" if found else None,
                "message": f"healthcheck {health.status.value}: {health.detail}",
            }
        )
    checks.append(health_check)

    if live and health_check.passed:
        creds = env_credentials(name, environ)
        search_check, result, fixture = await _timed(
            "search", lambda: smoke_search(provider, creds)
        )
        checks.append(search_check)
        if result is not None:
            if credentials_needed(provider, "fetch") and creds is None:
                checks.append(
                    Check(
                        name="fetch",
                        passed=False,
                        duration_ms=0.0,
                        error_code="provider_auth_required",
                        message=f"no SEISGATE_{name.upper()}_* credentials in this environment; "
                        "fetch not attempted",
                    )
                )
            else:
                fetch_check, _, fixture = await _timed(
                    "fetch", lambda: smoke_fetch(provider, result, creds)
                )
                checks.append(fetch_check)

    state = classify(checks)
    now = datetime.now(UTC)
    decider = deciding_check(checks, state)
    return ProviderStatus(
        provider=name,
        state=state,
        last_checked=now,
        last_ok=now if state is ProviderState.OK else (previous.last_ok if previous else None),
        checks=checks,
        failing_check=decider.name if decider else None,
        detecting_fixture=fixture if state is ProviderState.BROKEN else None,
        seisgate_version=seisgate.__version__,
        manifest_last_verified=provider.manifest.last_verified,
        kind=provider.manifest.kind,
        note=f"{IMPORT_ONLY_NOTE}; not live checked" if provider.manifest.is_import else None,
    )


async def run_doctor(
    names: Sequence[str],
    *,
    live: bool,
    environ: Mapping[str, str] | None = None,
    previous: StatusFile | None = None,
) -> StatusFile:
    """Check `names` one after another (never in parallel) and merge into `previous`, so a
    provider checked earlier keeps its entry and last_ok carries over."""
    providers = dict(previous.providers) if previous else {}
    registered = {m.name for m in list_providers()}
    providers = {k: v for k, v in providers.items() if k in registered}
    for name in names:
        providers[name] = await check_provider(
            name, live=live, environ=environ, previous=providers.get(name)
        )
    return StatusFile(
        generated_at=datetime.now(UTC),
        seisgate_version=seisgate.__version__,
        providers=providers,
    )


def exit_code(states: Sequence[ProviderState]) -> int:
    """0 when every state is ok, 1 when any is degraded, 2 when any is broken."""
    if ProviderState.BROKEN in states:
        return 2
    if ProviderState.DEGRADED in states:
        return 1
    return 0


def read_status_file(path: Path) -> StatusFile | None:
    """The status file, or None when it is missing or malformed (malformed is logged)."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        logger.warning("provider status file %s unreadable: %s", path, exc)
        return None
    try:
        return StatusFile.model_validate_json(text)
    except ValueError as exc:
        logger.warning("provider status file %s malformed, treated as unknown: %s", path, exc)
        return None


def write_status_file(status: StatusFile, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(status.model_dump(mode="json"), indent=2, sort_keys=True)
    path.write_text(text + "\n", encoding="utf-8", newline="\n")
