"""Provider refusals pass through unchanged, end to end (docs/api.md#passthrough-guarantee).

Every case goes through the FastAPI app with respx standing in for the provider. Each asserts
the error code and status, and counts upstream requests to prove nothing is retried.
"""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

Loader = Callable[[str, str], bytes]

TADAS_LOGIN = "https://tadas.afad.gov.tr/Proxy/Login"
TADAS_SEARCH = "https://ivmeservis.afad.gov.tr/Waveforms/GetWaveforms"
TADAS_DOWNLOAD = "https://ivmeprocessguest.afad.gov.tr/ExportData"
TADAS_ID = "20230206013000_9907"
ESM_FLATFILE = "https://esm-db.eu/esmws/flatfile/1/query"
ESM_TOKEN = "https://esm-db.eu/esmws/generate-signed-message/1/query"
ESM_EVENTDATA = "https://esm-db.eu/esmws/eventdata/1/query"
ESM_ID = "SYN-20230206_0000001.XX.9901..HN.MP"
ESM_CREDS = {"X-Provider-Username": "someone@example.org", "X-Provider-Password": "wrong-pass"}
TADAS_SEARCH_PARAMS = {"start_time": "2023-02-06T01:00:00Z", "end_time": "2023-02-06T02:00:00Z"}
ESM_SEARCH_PARAMS = {"start_time": "2023-02-06T01:00:00Z", "end_time": "2023-02-06T02:00:00Z"}


@pytest.fixture
def upstream() -> respx.MockRouter:
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as router:
        yield router


def total_calls(router: respx.MockRouter) -> int:
    return len(router.calls)


def test_tadas_result_106_is_record_not_downloadable(
    client: TestClient, upstream: respx.MockRouter, fixture_loader: Loader
) -> None:
    """tests/fixtures/tadas/download_result106.json is built from the response shape P5 reported
    live (HTTP 200, {"Result": 106}); P5 did not keep the raw bytes (see its meta.json)."""
    upstream.post(TADAS_LOGIN).respond(200, json={"token": "guest"})
    download = upstream.post(TADAS_DOWNLOAD).respond(
        200,
        headers={"content-type": "application/json"},
        content=fixture_loader("tadas", "download_result106.json"),
    )
    for path in (f"/records/tadas/{TADAS_ID}", f"/process/tadas/{TADAS_ID}"):
        before = download.call_count
        response = client.get(path) if path.startswith("/records") else client.post(path, json={})
        assert response.status_code == 404, response.text
        body = response.json()
        assert (body["code"], body["provider"]) == ("record_not_downloadable", "tadas")
        assert "Result 106" in body["detail"]
        assert download.call_count == before + 1  # one download, no retry


def test_esm_wrong_password_on_token_passes_through(
    client: TestClient, upstream: respx.MockRouter, fixture_loader: Loader
) -> None:
    """tests/fixtures/esm/token_bad_password.json, recorded live in P2b: HTTP 403 with
    {"exit_message": "ERROR: unauthorized"}."""
    token = upstream.post(ESM_TOKEN).respond(
        403,
        headers={"content-type": "text/html; charset=UTF-8"},
        content=fixture_loader("esm", "token_bad_password.json"),
    )
    eventdata = upstream.post(url__startswith=ESM_EVENTDATA)
    response = client.post(f"/process/esm/{ESM_ID}", json={}, headers=ESM_CREDS)
    assert response.status_code == 401
    body = response.json()
    assert (body["code"], body["provider"]) == ("provider_auth_failed", "esm")
    assert "ERROR: unauthorized" in body["detail"]
    assert token.call_count == 1 and not eventdata.called and total_calls(upstream) == 1
    assert "wrong-pass" not in response.text


@pytest.mark.parametrize("operation", ["search", "fetch"])
def test_tadas_429_retry_after(
    client: TestClient, upstream: respx.MockRouter, operation: str
) -> None:
    upstream.post(TADAS_LOGIN).respond(200, json={"token": "guest"})
    url = TADAS_SEARCH if operation == "search" else TADAS_DOWNLOAD
    refused = upstream.post(url).respond(429, headers={"Retry-After": "30"})
    response = (
        client.get("/search/tadas", params=TADAS_SEARCH_PARAMS)
        if operation == "search"
        else client.get(f"/records/tadas/{TADAS_ID}")
    )
    assert_429(response, "tadas")
    assert refused.call_count == 1  # the refused request was made exactly once
    assert total_calls(upstream) == 2  # guest login + that one request


@pytest.mark.parametrize("operation", ["search", "fetch"])
def test_esm_429_retry_after(
    client: TestClient, upstream: respx.MockRouter, operation: str, fixture_loader: Loader
) -> None:
    if operation == "search":
        refused = upstream.get(url__startswith=ESM_FLATFILE).respond(
            429, headers={"Retry-After": "30"}
        )
        response = client.get("/search/esm", params=ESM_SEARCH_PARAMS)
        expected_total = 1
    else:
        upstream.post(ESM_TOKEN).respond(200, content=fixture_loader("esm", "token_ok.txt"))
        refused = upstream.post(url__startswith=ESM_EVENTDATA).respond(
            429, headers={"Retry-After": "30"}
        )
        response = client.get(f"/records/esm/{ESM_ID}", headers=ESM_CREDS)
        expected_total = 2  # token + the one refused download
    assert_429(response, "esm")
    assert refused.call_count == 1
    assert total_calls(upstream) == expected_total


def assert_429(response: httpx.Response, provider: str) -> None:
    assert response.status_code == 429, response.text
    body = response.json()
    assert body["code"] == "provider_rate_limited" and body["provider"] == provider
    assert body["retry_after"] == 30
    assert response.headers["Retry-After"] == "30"


@pytest.mark.parametrize(
    ("provider", "path", "route"),
    [
        ("tadas", "/search/tadas", TADAS_SEARCH),
        ("esm", "/search/esm", ESM_FLATFILE),
    ],
)
def test_503_is_unavailable_without_retry(
    client: TestClient, upstream: respx.MockRouter, provider: str, path: str, route: str
) -> None:
    upstream.post(TADAS_LOGIN).respond(200, json={"token": "guest"})
    target = (
        upstream.post(route) if provider == "tadas" else upstream.get(url__startswith=route)
    ).respond(503)
    response = client.get(path, params=TADAS_SEARCH_PARAMS)
    assert response.status_code == 502
    body = response.json()
    assert (body["code"], body["provider"]) == ("provider_unavailable", provider)
    assert target.call_count == 1  # a 5xx is an answer: never retried


@pytest.mark.parametrize("failure", [httpx.ConnectError("refused"), httpx.ReadTimeout("slow")])
def test_network_failure_is_unavailable_and_retried_at_most_once(
    client: TestClient, upstream: respx.MockRouter, failure: Exception
) -> None:
    """The convention allows one retry after a network level failure; seisgate currently makes
    none, which is within it."""
    target = upstream.get(url__startswith=ESM_FLATFILE).mock(side_effect=failure)
    response = client.get("/search/esm", params=ESM_SEARCH_PARAMS)
    assert response.status_code == 502
    assert response.json()["code"] == "provider_unavailable"
    assert target.call_count <= 2 and target.call_count == 1
