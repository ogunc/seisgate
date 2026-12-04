import logging
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path

import httpx
import pytest
import respx

from seisgate.models.errors import (
    ProviderAuthFailed,
    ProviderAuthRequired,
    ProviderNotFound,
    ProviderRateLimited,
    ProviderUnavailable,
    UnsupportedParameter,
)
from seisgate.models.record import Record, SearchQuery, SearchResult
from seisgate.providers import discover, get_manifest
from seisgate.providers.base import (
    USER_AGENT,
    Credentials,
    HealthStatus,
    HttpSession,
    Provider,
    ProviderHealth,
)
from seisgate.providers.manifest import ProviderManifest

BASE = "https://upstream.example.org"
SECRET_USER = "alice-user-7731"
SECRET_PASS = "pa55-very-secret-9912"
SECRET_TOKEN = "tok-abcdef-123456"


def make_manifest(**overrides: object) -> ProviderManifest:
    data: dict[str, object] = {
        "name": "fake",
        "display_name": "Fake",
        "homepage": BASE,
        "base_url": BASE,
        "auth": "none",
        "supported_query_fields": ["min_magnitude", "max_magnitude"],
        "last_verified": "2026-10-21",
        "fixtures_dir": "tests/fixtures/fake",
    }
    data.update(overrides)
    return ProviderManifest.model_validate(data)


class FakeProvider(Provider):
    def parse(self, raw: bytes, hint: str) -> Record:  # pragma: no cover - not exercised
        raise NotImplementedError

    async def healthcheck(self) -> ProviderHealth:
        return ProviderHealth(provider=self.name, status=HealthStatus.OK)

    async def _search(self, query: SearchQuery, creds: Credentials | None) -> SearchResult:
        async with self.session(creds) as http:
            await http.get("/search", params={"token": creds.token_value() if creds else None})
        return SearchResult()

    async def _fetch(self, record_id: str, creds: Credentials | None) -> Record:  # pragma: no cover
        raise NotImplementedError


# -- credentials -----------------------------------------------------------------------------


def all_creds() -> Credentials:
    return Credentials(username=SECRET_USER, password=SECRET_PASS, token=SECRET_TOKEN)  # type: ignore[arg-type]


def test_credentials_repr_masks_values() -> None:
    creds = all_creds()
    for text in (repr(creds), str(creds), f"{creds}", f"{creds!r}", creds.model_dump_json()):
        assert SECRET_USER not in text
        assert SECRET_PASS not in text
        assert SECRET_TOKEN not in text
    assert repr(creds) == "Credentials(username=***, password=***, token=***)"
    assert repr(Credentials()) == "Credentials(username=None, password=None, token=None)"
    assert creds.password_value() == SECRET_PASS
    assert creds.token_value() == SECRET_TOKEN


def test_credentials_masked_in_logging() -> None:
    record = logging.LogRecord(
        "x", logging.INFO, __file__, 1, "creds=%s %r", (all_creds(), all_creds()), None
    )
    message = record.getMessage()
    assert SECRET_PASS not in message and SECRET_USER not in message


# -- manifest and registry -------------------------------------------------------------------


def test_manifest_rejects_unknown_query_field() -> None:
    with pytest.raises(ValueError, match="unknown SearchQuery field"):
        make_manifest(supported_query_fields=["magnitude"])


def test_manifest_rejects_extra_keys_and_bad_names() -> None:
    with pytest.raises(ValueError):
        make_manifest(surprise=True)
    with pytest.raises(ValueError):
        make_manifest(name="Bad-Name")


def test_discover_validates_manifests(tmp_path: Path) -> None:
    folder = tmp_path / "fake"
    folder.mkdir()
    (folder / "manifest.yaml").write_text(
        "name: fake\ndisplay_name: Fake\nhomepage: https://e.org\nbase_url: https://e.org\n"
        "auth: none\nlast_verified: 2026-10-21\nfixtures_dir: tests/fixtures/fake\n",
        encoding="utf-8",
    )
    assert list(discover(tmp_path)) == ["fake"]

    (folder / "manifest.yaml").write_text("name: other\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="invalid provider manifest"):
        discover(tmp_path)


def test_discover_requires_name_to_match_folder(tmp_path: Path) -> None:
    folder = tmp_path / "folder_name"
    folder.mkdir()
    (folder / "manifest.yaml").write_text(
        "name: fake\ndisplay_name: Fake\nhomepage: https://e.org\nbase_url: https://e.org\n"
        "auth: none\nlast_verified: 2026-10-21\nfixtures_dir: x\n",
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="must match its folder"):
        discover(tmp_path)


def test_unknown_provider() -> None:
    with pytest.raises(ProviderNotFound):
        get_manifest("does_not_exist")


# -- provider rules --------------------------------------------------------------------------


async def test_unsupported_query_field_raises() -> None:
    provider = FakeProvider(make_manifest())
    with pytest.raises(UnsupportedParameter) as info:
        await provider.search(SearchQuery(min_magnitude=5, station_code="ANK", min_vs30=300))
    assert info.value.parameters == ["min_vs30", "station_code"]


@pytest.mark.parametrize(
    ("auth", "creds"),
    [
        ("user_credentials", None),
        ("user_credentials", Credentials(username="u")),
        ("api_token", Credentials(username="u", password="p")),  # type: ignore[arg-type]
    ],
)
async def test_missing_credentials_raise_auth_required(
    auth: str, creds: Credentials | None
) -> None:
    provider = FakeProvider(make_manifest(auth=auth))
    with pytest.raises(ProviderAuthRequired):
        await provider.search(SearchQuery(), creds)


# -- HttpSession -----------------------------------------------------------------------------


@respx.mock
async def test_session_sends_polite_user_agent() -> None:
    route = respx.get(f"{BASE}/ping").respond(200)
    async with HttpSession("fake", BASE) as http:
        await http.get("/ping")
    assert route.calls.last.request.headers["User-Agent"] == USER_AGENT


@pytest.mark.parametrize(
    ("status", "authenticated", "expected"),
    [
        (401, False, ProviderAuthRequired),
        (403, False, ProviderAuthRequired),
        (401, True, ProviderAuthFailed),
        (403, True, ProviderAuthFailed),
        (500, False, ProviderUnavailable),
        (503, True, ProviderUnavailable),
    ],
)
@respx.mock
async def test_session_maps_refusals(
    status: int, authenticated: bool, expected: type[Exception]
) -> None:
    respx.get(f"{BASE}/x").respond(status)
    async with HttpSession("fake", BASE, authenticated=authenticated) as http:
        with pytest.raises(expected):
            await http.get("/x")


@respx.mock
async def test_session_passes_through_retry_after_seconds() -> None:
    respx.get(f"{BASE}/x").respond(429, headers={"Retry-After": "120"})
    async with HttpSession("fake", BASE) as http:
        with pytest.raises(ProviderRateLimited) as info:
            await http.get("/x")
    assert info.value.retry_after == 120.0
    assert info.value.status_code == 429


@respx.mock
async def test_session_passes_through_retry_after_http_date() -> None:
    when = format_datetime(datetime.now(UTC) + timedelta(seconds=90), usegmt=True)
    respx.get(f"{BASE}/x").respond(429, headers={"Retry-After": when})
    async with HttpSession("fake", BASE) as http:
        with pytest.raises(ProviderRateLimited) as info:
            await http.get("/x")
    assert info.value.retry_after is not None and 0 < info.value.retry_after <= 90


@respx.mock
async def test_session_404_is_left_to_the_adapter() -> None:
    respx.get(f"{BASE}/x").respond(404)
    async with HttpSession("fake", BASE) as http:
        response = await http.get("/x")
    assert response.status_code == 404


@pytest.mark.parametrize("error", [httpx.ConnectError("boom"), httpx.ReadTimeout("slow")])
@respx.mock
async def test_session_maps_transport_errors(error: Exception) -> None:
    respx.get(f"{BASE}/x").mock(side_effect=error)
    async with HttpSession("fake", BASE) as http:
        with pytest.raises(ProviderUnavailable):
            await http.get("/x")


@respx.mock
async def test_session_never_logs_credentials(caplog: pytest.LogCaptureFixture) -> None:
    respx.get(f"{BASE}/search").respond(200)
    provider = FakeProvider(make_manifest())
    with caplog.at_level(logging.DEBUG):
        await provider.search(SearchQuery(), all_creds())
    assert caplog.records, "expected the session to log the request"
    assert SECRET_TOKEN not in caplog.text
    assert SECRET_PASS not in caplog.text


def test_manifest_import_kind_rules() -> None:
    peer_like = {
        "kind": "import",
        "operations": ["import"],
        "base_url": None,
        "auth": "none",
        "auth_required_for": [],
        "supported_query_fields": [],
    }
    manifest = make_manifest(**peer_like)
    assert manifest.is_import and manifest.base_url is None
    for bad in (
        {"operations": ["search", "fetch"]},
        {"auth": "user_credentials", "auth_required_for": ["fetch"]},
        {"auth_required_for": ["fetch"]},
        {"supported_query_fields": ["limit"]},
        {"fetch_limit": 10},
    ):
        with pytest.raises(ValueError, match="import provider"):
            make_manifest(**{**peer_like, **bad})


def test_manifest_live_kind_needs_base_url_and_no_import() -> None:
    assert make_manifest().kind == "live"
    assert make_manifest().operations == ["search", "fetch"]
    with pytest.raises(ValueError, match="needs a base_url"):
        make_manifest(base_url=None)
    with pytest.raises(ValueError, match="search and fetch"):
        make_manifest(operations=["import"])
