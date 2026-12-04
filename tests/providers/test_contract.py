"""Contract tests run against every registered provider, fully offline.

A provider passes when its manifest is valid, every recorded native record fixture parses into a
valid Record, unsupported query fields are refused, and credentials never reach the logs while
it searches and fetches against its recorded fixtures. An import provider (manifest kind import)
has no search or fetch: the search and fetch tests are replaced by one that checks both are
refused and that its healthcheck makes no request.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date, datetime
from typing import Any

import pytest
import respx

from seisgate.models.errors import UnsupportedParameter
from seisgate.models.record import Record, SearchQuery
from seisgate.providers import PROVIDERS_DIR, get_manifest, get_provider, list_providers
from seisgate.providers.base import Credentials, HealthStatus, ImportProvider
from seisgate.providers.manifest import AuthType, load_manifest
from tests.support import FAKE_PASSWORD, FAKE_TOKEN, FAKE_USERNAME, REPO_ROOT, fixture_metas

PROVIDER_NAMES = [m.name for m in list_providers()]

# Contract tests a provider is known to fail while its adapter is still being built, with the
# roadmap step that completes it. Applied as xfail(strict=True), so an entry turns into a
# failure as soon as the test passes and must then be deleted. Empty outside an unfinished phase.
IN_PROGRESS: dict[str, dict[str, str]] = {}


def mark_in_progress(request: pytest.FixtureRequest, name: str) -> None:
    reason = IN_PROGRESS.get(request.node.originalname, {}).get(name)
    if reason:
        request.applymarker(pytest.mark.xfail(reason=reason, strict=True))


pytestmark = [
    pytest.mark.provider,
    pytest.mark.parametrize("name", PROVIDER_NAMES),
]

# One valid sample value per SearchQuery field, used to probe unsupported fields.
SAMPLE_VALUES: dict[str, Any] = {
    "start_time": datetime(2020, 1, 1),
    "end_time": datetime(2020, 1, 2),
    "min_magnitude": 5.0,
    "max_magnitude": 7.0,
    "min_distance_km": 0.0,
    "max_distance_km": 100.0,
    "min_vs30": 180.0,
    "max_vs30": 760.0,
    "station_code": "ABC",
    "event_id": "E1",
    "min_lat": 36.0,
    "max_lat": 42.0,
    "min_lon": 26.0,
    "max_lon": 45.0,
    "page": 1,
    "limit": 10,
}


def test_sample_values_cover_every_query_field(name: str) -> None:
    assert set(SAMPLE_VALUES) == set(SearchQuery.model_fields)


def test_manifest_valid(name: str) -> None:
    manifest = load_manifest(PROVIDERS_DIR / name / "manifest.yaml")
    assert manifest.name == name
    assert manifest.last_verified <= date.today()
    assert (REPO_ROOT / manifest.fixtures_dir).is_dir(), f"missing {manifest.fixtures_dir}"
    assert manifest.formats, "manifest must list the native formats the provider returns"


def test_fixtures_have_metadata(name: str, request: pytest.FixtureRequest) -> None:
    mark_in_progress(request, name)
    metas = fixture_metas(name)
    assert metas, f"tests/fixtures/{name} has no recorded fixtures"
    for meta in metas:
        assert meta.provider == name
        assert meta.body_path.is_file(), f"{meta.name}.meta.json has no body file"


def test_parse_recorded_fixtures(name: str, request: pytest.FixtureRequest) -> None:
    mark_in_progress(request, name)
    provider = get_provider(name)
    record_fixtures = [m for m in fixture_metas(name) if m.parse_hint]
    assert record_fixtures, f"{name} needs at least one fixture with a parse_hint"
    for meta in record_fixtures:
        record = provider.parse(meta.body(), meta.parse_hint or "")
        assert isinstance(record, Record), meta.name
        Record.model_validate_json(record.model_dump_json())
        assert record.metadata.provider == name, meta.name
        assert all(ts.npts > 0 for ts in record.components), meta.name


async def test_unsupported_query_field_raises(name: str) -> None:
    provider = get_provider(name)
    unsupported = sorted(
        set(SearchQuery.model_fields) - set(provider.manifest.supported_query_fields)
    )
    if not unsupported:
        pytest.skip(f"{name} supports every SearchQuery field")
    for field in unsupported:
        query = SearchQuery(**{field: SAMPLE_VALUES[field]})
        with pytest.raises(UnsupportedParameter) as info:
            await provider.search(query, None)
        assert info.value.parameters == [field]


async def test_credentials_never_logged(
    name: str,
    offline_upstream: Callable[[str], respx.MockRouter],
    fake_credentials: Credentials,
    caplog: pytest.LogCaptureFixture,
    request: pytest.FixtureRequest,
) -> None:
    mark_in_progress(request, name)
    if get_manifest(name).is_import:
        pytest.skip(f"{name} is an import provider: no search or fetch")
    offline_upstream(name)
    provider = get_provider(name)
    creds = fake_credentials
    if provider.manifest.auth is AuthType.USER_CREDENTIALS_OR_TOKEN:
        # account or token, never both: the account form here; each provider's own tests cover
        # its token path (for ESM: test_esm_fetch.py)
        creds = Credentials(username=FAKE_USERNAME, password=FAKE_PASSWORD)  # type: ignore[arg-type]
    with caplog.at_level(logging.DEBUG):
        result = await provider.search(provider.smoke_query(), creds)
        assert result.records, f"{name} search fixture returned no records"
        record = await provider.fetch(provider.smoke_record_id(result), creds)
        logging.getLogger("seisgate.test").debug("credentials in use: %r %s", creds, creds)
    assert record.metadata.provider == name
    for secret in (FAKE_USERNAME, FAKE_PASSWORD, FAKE_TOKEN):
        assert secret not in caplog.text


async def test_import_provider_refuses_search_and_fetch(
    name: str, respx_mock: respx.MockRouter
) -> None:
    provider = get_provider(name)
    if not provider.manifest.is_import:
        pytest.skip(f"{name} is a live provider")
    assert isinstance(provider, ImportProvider)
    assert provider.manifest.operations == ["import"]
    with pytest.raises(UnsupportedParameter, match="import provider"):
        await provider.search(SearchQuery(), None)
    with pytest.raises(UnsupportedParameter, match="import provider"):
        await provider.fetch("1", None)
    health = await provider.healthcheck()
    assert health.status is HealthStatus.OK
    assert not respx_mock.calls, "an import provider must never make a request"
