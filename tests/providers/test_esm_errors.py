"""ESM error mapping for the open services (flatfile search, FDSN event)."""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest
import respx

from seisgate.models.errors import (
    ProviderChanged,
    ProviderRateLimited,
    ProviderUnavailable,
    UnsupportedParameter,
)
from seisgate.models.record import SearchQuery
from seisgate.providers import get_provider
from seisgate.providers.base import Provider

pytestmark = pytest.mark.provider

FLATFILE_URL = "https://esm-db.eu/esmws/flatfile/1/query"
Loader = Callable[[str, str], bytes]


@pytest.fixture
def esm() -> Provider:
    return get_provider("esm")


@pytest.fixture
def upstream() -> respx.MockRouter:
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as router:
        yield router


async def search(esm: Provider) -> object:
    return await esm.search(esm.smoke_query())


@pytest.mark.parametrize(
    "response",
    [httpx.Response(204), httpx.Response(200, content=b""), httpx.Response(200, content=b"\n")],
    ids=["204", "200-empty", "200-blank"],
)
async def test_no_content_is_an_empty_result(
    esm: Provider, upstream: respx.MockRouter, response: httpx.Response
) -> None:
    upstream.get(url__startswith=FLATFILE_URL).mock(return_value=response)
    result = await esm.search(esm.smoke_query())
    assert result.records == [] and result.total == 0


async def test_400_is_unsupported_parameter_with_esm_message(
    esm: Provider, upstream: respx.MockRouter, fixture_loader: Loader
) -> None:
    upstream.get(url__startswith=FLATFILE_URL).respond(
        400,
        content=fixture_loader("esm", "error_400.json"),  # recorded, text/html labelled JSON
        headers={"content-type": "text/html; charset=UTF-8"},
    )
    with pytest.raises(UnsupportedParameter) as info:
        await esm.search(SearchQuery(station_code="9901", min_vs30=200))
    assert info.value.status_code == 400
    assert 'function "try_funct" has failed in tornado' in info.value.detail
    assert info.value.parameters == ["min_vs30", "station_code"]


async def test_400_plain_text(esm: Provider, upstream: respx.MockRouter) -> None:
    upstream.get(url__startswith=FLATFILE_URL).respond(400, text="Error 400: bad starttime")
    with pytest.raises(UnsupportedParameter, match="bad starttime"):
        await search(esm)


async def test_429_is_rate_limited(esm: Provider, upstream: respx.MockRouter) -> None:
    route = upstream.get(url__startswith=FLATFILE_URL).respond(429, headers={"Retry-After": "60"})
    with pytest.raises(ProviderRateLimited) as info:
        await search(esm)
    assert info.value.retry_after == 60.0
    assert route.call_count == 1


@pytest.mark.parametrize(
    "failure",
    [
        httpx.Response(500),
        httpx.Response(503, text="Service Unavailable"),
        httpx.ConnectError("refused"),
        httpx.ReadTimeout("slow"),
    ],
    ids=["500", "503", "connect", "timeout"],
)
async def test_server_and_network_failures_are_unavailable(
    esm: Provider, upstream: respx.MockRouter, failure: object
) -> None:
    route = upstream.get(url__startswith=FLATFILE_URL)
    if isinstance(failure, httpx.Response):
        route.mock(return_value=failure)
    else:
        route.mock(side_effect=failure)
    with pytest.raises(ProviderUnavailable):
        await search(esm)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, html="<html><body>Maintenance</body></html>"),
        httpx.Response(404, html="<html>404 Not Found</html>"),
        httpx.Response(200, text="esm_event_id,event_time\nX,Y\n"),  # separator changed
    ],
    ids=["html", "moved", "comma-csv"],
)
async def test_unexpected_responses_are_changed(
    esm: Provider, upstream: respx.MockRouter, response: httpx.Response
) -> None:
    upstream.get(url__startswith=FLATFILE_URL).mock(return_value=response)
    with pytest.raises(ProviderChanged) as info:
        await search(esm)
    assert "fixture flatfile_small.csv; re-record" in info.value.detail
