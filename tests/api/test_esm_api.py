"""GET /search/esm: open (no credentials), status codes and JSON error bodies."""

from __future__ import annotations

import base64
from collections.abc import Callable

import respx
from fastapi.testclient import TestClient

from seisgate.models.record import SearchResult

FLATFILE_URL = "https://esm-db.eu/esmws/flatfile/1/query"
SMOKE_PARAMS = {
    "start_time": "2023-02-06T01:00:00Z",
    "end_time": "2023-02-06T02:00:00Z",
    "min_magnitude": 7.5,
    "max_magnitude": 8.0,
    "min_distance_km": 0,
    "max_distance_km": 25,
}
ERROR_KEYS = {"code", "message", "error", "provider", "detail", "retry_after", "user_action"}


def test_search_without_credentials(
    client: TestClient, offline_upstream: Callable[[str], respx.MockRouter]
) -> None:
    offline_upstream("esm")
    response = client.get("/search/esm", params=SMOKE_PARAMS)
    assert response.status_code == 200, response.text
    assert SearchResult.model_validate(response.json()).total == 3


def test_search_empty(client: TestClient) -> None:
    with respx.mock(assert_all_mocked=True) as router:
        router.get(url__startswith=FLATFILE_URL).respond(204)
        response = client.get("/search/esm", params={"start_time": "1900-01-01T00:00:00Z"})
    assert response.status_code == 200
    assert response.json()["records"] == []


def test_search_unsupported_field(client: TestClient) -> None:
    with respx.mock(assert_all_mocked=True) as router:
        response = client.get("/search/esm", params={"limit": 5})
        assert not router.calls
    assert response.status_code == 400
    body = response.json()
    assert set(body) == ERROR_KEYS and body["error"] == "UnsupportedParameter"


def test_search_esm_400(client: TestClient) -> None:
    with respx.mock(assert_all_mocked=True) as router:
        router.get(url__startswith=FLATFILE_URL).respond(
            400, json={"http_code": 400, "http_label": "Bad Request", "exit_message": "bad value"}
        )
        response = client.get("/search/esm", params={"station_code": "X"})
    assert response.status_code == 400
    body = response.json()
    assert body["error"] == "UnsupportedParameter" and body["provider"] == "esm"
    assert "bad value" in body["detail"]


def test_search_rate_limited(client: TestClient) -> None:
    with respx.mock(assert_all_mocked=True) as router:
        router.get(url__startswith=FLATFILE_URL).respond(429, headers={"Retry-After": "30"})
        response = client.get("/search/esm", params=SMOKE_PARAMS)
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "30"
    assert response.json()["error"] == "ProviderRateLimited"


def test_search_unavailable(client: TestClient) -> None:
    with respx.mock(assert_all_mocked=True) as router:
        router.get(url__startswith=FLATFILE_URL).respond(503)
        response = client.get("/search/esm", params=SMOKE_PARAMS)
    assert response.status_code == 502
    assert response.json()["error"] == "ProviderUnavailable"


def test_search_changed(client: TestClient) -> None:
    with respx.mock(assert_all_mocked=True) as router:
        router.get(url__startswith=FLATFILE_URL).respond(200, html="<html>new site</html>")
        response = client.get("/search/esm", params=SMOKE_PARAMS)
    assert response.status_code == 502
    body = response.json()
    assert body["error"] == "ProviderChanged"
    assert "fixture flatfile_small.csv; re-record" in body["detail"]


def test_providers_lists_esm(client: TestClient) -> None:
    esm = client.get("/providers/esm").json()
    assert esm["auth"] == "user_credentials_or_token"
    assert esm["auth_required_for"] == ["fetch"]
    assert "min_vs30" in esm["supported_query_fields"]


def test_token_header_through_the_api(
    client: TestClient, fixture_loader: Callable[[str, str], bytes]
) -> None:
    """X-Provider-Token (base64 clearsign) downloads with one upstream request; account and
    token together are refused before any request."""
    text = fixture_loader("esm", "token_ok.txt").decode("utf-8").strip()
    header = base64.b64encode(text.encode()).decode()
    record_id = "SYN-20230206_0000001.XX.9901..HN.MP"
    with respx.mock(assert_all_mocked=True) as router:
        data = router.post(url__startswith="https://esm-db.eu/esmws/eventdata/1/query").respond(
            200, content=fixture_loader("esm", "record_one.zip")
        )
        response = client.get(f"/records/esm/{record_id}", headers={"X-Provider-Token": header})
        assert response.status_code == 200, response.text
        assert len(router.calls) == 1 and data.call_count == 1
        both = client.get(
            f"/records/esm/{record_id}",
            headers={"X-Provider-Token": header, "X-Provider-Username": "a@b.c",
                     "X-Provider-Password": "p"},
        )  # fmt: skip
        assert both.status_code == 400 and both.json()["code"] == "unsupported_parameter"
        assert len(router.calls) == 1
    assert header not in response.text and header not in both.text
