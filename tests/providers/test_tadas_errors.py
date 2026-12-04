"""TADAS error mapping: each upstream failure ends as one seisgate error."""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest
import respx

from seisgate.models.errors import (
    ProviderChanged,
    ProviderRateLimited,
    ProviderUnavailable,
    RecordNotFound,
)
from seisgate.providers import get_provider
from seisgate.providers.base import HealthStatus, Provider

pytestmark = pytest.mark.provider

LOGIN_URL = "https://tadas.afad.gov.tr/Proxy/Login"
SEARCH_URL = "https://ivmeservis.afad.gov.tr/Waveforms/GetWaveforms"
DOWNLOAD_URL = "https://ivmeprocessguest.afad.gov.tr/ExportData"
RECORD_ID = "20230206013000_9902"

F5_REFUSAL = (
    b"<html><head><title>Request Rejected</title></head><body>"
    b"The requested URL was rejected. Please consult with your administrator.<br><br>"
    b"Your support ID is: 1234567890</body></html>"
)
MAINTENANCE = b"<!DOCTYPE html><html><body><h1>Bakim calismasi</h1></body></html>"


@pytest.fixture
def tadas() -> Provider:
    return get_provider("tadas")


@pytest.fixture
def upstream() -> respx.MockRouter:
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as router:
        yield router


def login_ok(router: respx.MockRouter) -> respx.Route:
    return router.post(LOGIN_URL).respond(200, json={"token": "t"})


async def search(tadas: Provider) -> object:
    return await tadas.search(tadas.smoke_query())


# -- guest handshake ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(403),
        httpx.Response(401),
        httpx.Response(400, json={"message": "bad request"}),
        httpx.Response(200, content=b"null", headers={"content-type": "application/json"}),
        httpx.Response(200, json={"token": ""}),
        httpx.Response(503),
    ],
    ids=["403", "401", "400", "null", "empty-token", "503"],
)
async def test_guest_handshake_failure_is_unavailable(
    tadas: Provider, upstream: respx.MockRouter, response: httpx.Response
) -> None:
    upstream.post(LOGIN_URL).mock(return_value=response)
    search_route = upstream.post(SEARCH_URL)
    with pytest.raises(ProviderUnavailable):
        await search(tadas)
    assert not search_route.called  # nothing else is attempted without a session


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, content=MAINTENANCE, headers={"content-type": "text/html"}),
        httpx.Response(200, json={"user": "GuestUser"}),
        httpx.Response(200, content=b"not json", headers={"content-type": "application/json"}),
    ],
    ids=["html-page", "no-token-field", "not-json"],
)
async def test_unexpected_login_response_is_changed(
    tadas: Provider, upstream: respx.MockRouter, response: httpx.Response
) -> None:
    upstream.post(LOGIN_URL).mock(return_value=response)
    with pytest.raises(ProviderChanged, match=r"fixture guest_login\.json"):
        await search(tadas)


# -- rate limits and refusals ------------------------------------------------------------------


async def test_429_is_rate_limited_with_retry_after(
    tadas: Provider, upstream: respx.MockRouter
) -> None:
    login_ok(upstream)
    route = upstream.post(SEARCH_URL).respond(429, headers={"Retry-After": "120"})
    with pytest.raises(ProviderRateLimited) as info:
        await search(tadas)
    assert info.value.retry_after == 120.0
    assert route.call_count == 1  # never retried


@pytest.mark.parametrize("status", [200, 403])
async def test_refusal_page_is_rate_limited(
    tadas: Provider, upstream: respx.MockRouter, status: int
) -> None:
    login_ok(upstream)
    route = upstream.post(SEARCH_URL).respond(
        status, content=F5_REFUSAL, headers={"content-type": "text/html"}
    )
    with pytest.raises(ProviderRateLimited) as info:
        await search(tadas)
    assert info.value.retry_after is None
    assert "passed through unchanged" in info.value.detail
    assert route.call_count == 1


async def test_refused_login_is_rate_limited(tadas: Provider, upstream: respx.MockRouter) -> None:
    upstream.post(LOGIN_URL).respond(429)
    with pytest.raises(ProviderRateLimited):
        await tadas.fetch(RECORD_ID)


# -- not found -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "response",
    [httpx.Response(200, json={"Result": 101}), httpx.Response(404)],
    ids=["result-101", "404"],
)
async def test_unknown_record_is_not_found(
    tadas: Provider, upstream: respx.MockRouter, response: httpx.Response
) -> None:
    login_ok(upstream)
    upstream.post(DOWNLOAD_URL).mock(return_value=response)
    with pytest.raises(RecordNotFound) as info:
        await tadas.fetch("20230206013000_9999")
    assert info.value.status_code == 404


# -- changed response shape ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, content=MAINTENANCE, headers={"content-type": "text/html"}),
        httpx.Response(404, content=b"<html>Not Found</html>"),
        httpx.Response(200, json={"data": []}),
    ],
    ids=["html", "moved", "envelope"],
)
async def test_unexpected_search_response_is_changed(
    tadas: Provider, upstream: respx.MockRouter, response: httpx.Response
) -> None:
    login_ok(upstream)
    upstream.post(SEARCH_URL).mock(return_value=response)
    with pytest.raises(ProviderChanged) as info:
        await search(tadas)
    assert "fixture search_small.json; re-record" in info.value.detail


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, content=MAINTENANCE, headers={"content-type": "text/html"}),
        httpx.Response(200, json=["unexpected"]),
        httpx.Response(410),
    ],
    ids=["html", "json-list", "gone"],
)
async def test_unexpected_download_is_changed(
    tadas: Provider, upstream: respx.MockRouter, response: httpx.Response
) -> None:
    login_ok(upstream)
    upstream.post(DOWNLOAD_URL).mock(return_value=response)
    with pytest.raises(ProviderChanged, match=r"fixture record_one\.zip"):
        await tadas.fetch(RECORD_ID)


# -- network errors: one polite retry at most --------------------------------------------------


async def test_one_retry_after_network_error(
    tadas: Provider, upstream: respx.MockRouter, fixture_loader: Callable[[str, str], bytes]
) -> None:
    login_ok(upstream)
    route = upstream.post(DOWNLOAD_URL).mock(
        side_effect=[
            httpx.ConnectError("reset"),
            httpx.Response(200, content=fixture_loader("tadas", "record_one.zip")),
        ]
    )
    record = await tadas.fetch(RECORD_ID)
    assert record.metadata.provider_record_id == RECORD_ID
    assert route.call_count == 2


async def test_second_network_error_is_unavailable(
    tadas: Provider, upstream: respx.MockRouter
) -> None:
    login_ok(upstream)
    route = upstream.post(SEARCH_URL).mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(ProviderUnavailable):
        await search(tadas)
    assert route.call_count == 2


@pytest.mark.parametrize("status", [400, 403, 429, 500])
async def test_http_errors_are_never_retried(
    tadas: Provider, upstream: respx.MockRouter, status: int
) -> None:
    login = upstream.post(LOGIN_URL).respond(status)
    with pytest.raises((ProviderUnavailable, ProviderRateLimited)):
        await search(tadas)
    assert login.call_count == 1


# -- healthcheck -------------------------------------------------------------------------------


async def test_healthcheck_ok_from_fixture(
    tadas: Provider, offline_upstream: Callable[[str], respx.MockRouter]
) -> None:
    router = offline_upstream("tadas")
    health = await tadas.healthcheck()
    assert health.status is HealthStatus.OK
    assert health.http_status == 200
    assert health.latency_ms is not None and health.latency_ms >= 0
    assert len(router.calls) == 1  # one cheap request


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (httpx.Response(429), HealthStatus.DEGRADED),
        (httpx.Response(200, content=b"<html></html>"), HealthStatus.DEGRADED),
        (httpx.Response(503), HealthStatus.DOWN),
        (httpx.Response(200, content=b"null"), HealthStatus.DOWN),
    ],
    ids=["refused", "changed", "server-error", "no-session"],
)
async def test_healthcheck_never_raises(
    tadas: Provider, upstream: respx.MockRouter, response: httpx.Response, expected: HealthStatus
) -> None:
    upstream.post(LOGIN_URL).mock(return_value=response)
    health = await tadas.healthcheck()
    assert health.status is expected
    assert health.detail
