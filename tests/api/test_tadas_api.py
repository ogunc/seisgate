"""GET /search/tadas and GET /records/tadas/{id}: status codes and JSON error bodies."""

from __future__ import annotations

from collections.abc import Callable

import respx
from fastapi.testclient import TestClient

from seisgate.models.record import Record, SearchResult

LOGIN_URL = "https://tadas.afad.gov.tr/Proxy/Login"
SEARCH_URL = "https://ivmeservis.afad.gov.tr/Waveforms/GetWaveforms"
DOWNLOAD_URL = "https://ivmeprocessguest.afad.gov.tr/ExportData"
RECORD_ID = "20230206013000_9902"
SMOKE_PARAMS = {
    "start_time": "2023-02-06T01:00:00Z",
    "end_time": "2023-02-06T01:59:59.999Z",
    "min_magnitude": 7.5,
    "max_magnitude": 8.0,
    "min_distance_km": 0,
    "max_distance_km": 25,
}
ERROR_KEYS = {"code", "message", "error", "provider", "detail", "retry_after", "user_action"}


def test_search_ok(client: TestClient, offline_upstream: Callable[[str], respx.MockRouter]) -> None:
    offline_upstream("tadas")
    response = client.get("/search/tadas", params=SMOKE_PARAMS)
    assert response.status_code == 200, response.text
    result = SearchResult.model_validate(response.json())
    assert result.total == 6


def test_record_ok(client: TestClient, offline_upstream: Callable[[str], respx.MockRouter]) -> None:
    offline_upstream("tadas")
    response = client.get(f"/records/tadas/{RECORD_ID}")
    assert response.status_code == 200, response.text
    record = Record.model_validate(response.json())
    assert len(record.components) == 3


def test_search_unsupported_field(client: TestClient) -> None:
    with respx.mock(assert_all_mocked=True) as router:
        response = client.get("/search/tadas", params={"min_vs30": 300})
        assert not router.calls
    assert response.status_code == 400
    body = response.json()
    assert set(body) == ERROR_KEYS
    assert body["error"] == "UnsupportedParameter" and body["provider"] == "tadas"


def test_search_rate_limited(client: TestClient) -> None:
    with respx.mock(assert_all_mocked=True) as router:
        router.post(LOGIN_URL).respond(200, json={"token": "t"})
        router.post(SEARCH_URL).respond(429, headers={"Retry-After": "300"})
        response = client.get("/search/tadas", params=SMOKE_PARAMS)
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "300"
    body = response.json()
    assert body["error"] == "ProviderRateLimited"
    assert body["retry_after"] == 300.0


def test_search_changed(client: TestClient) -> None:
    with respx.mock(assert_all_mocked=True) as router:
        router.post(LOGIN_URL).respond(200, json={"token": "t"})
        router.post(SEARCH_URL).respond(
            200, content=b"<html>maintenance</html>", headers={"content-type": "text/html"}
        )
        response = client.get("/search/tadas", params=SMOKE_PARAMS)
    assert response.status_code == 502
    body = response.json()
    assert body["error"] == "ProviderChanged"
    assert "adapter needs update" in body["detail"]
    assert "fixture search_small.json; re-record" in body["detail"]


def test_guest_handshake_failure(client: TestClient) -> None:
    with respx.mock(assert_all_mocked=True) as router:
        router.post(LOGIN_URL).respond(403)
        response = client.get(f"/records/tadas/{RECORD_ID}")
    assert response.status_code == 502
    assert response.json()["error"] == "ProviderUnavailable"


def test_record_not_downloadable(client: TestClient) -> None:
    """AFAD's JSON {"Result": n} instead of a ZIP: listed but no file (P6.1: own error code)."""
    with respx.mock(assert_all_mocked=True) as router:
        router.post(LOGIN_URL).respond(200, json={"token": "t"})
        router.post(DOWNLOAD_URL).respond(200, json={"Result": 101})
        response = client.get("/records/tadas/20230206013000_9999")
    assert response.status_code == 404
    body = response.json()
    assert set(body) == ERROR_KEYS
    assert body["error"] == "RecordNotDownloadable" and body["provider"] == "tadas"
    assert body["code"] == "record_not_downloadable"


def test_record_not_found(client: TestClient) -> None:
    with respx.mock(assert_all_mocked=True) as router:
        router.post(LOGIN_URL).respond(200, json={"token": "t"})
        router.post(DOWNLOAD_URL).respond(404)
        response = client.get("/records/tadas/20230206013000_9999")
    assert response.status_code == 404
    body = response.json()
    assert body["error"] == "RecordNotFound" and body["code"] == "record_not_found"


def test_malformed_record_id_is_not_found_without_upstream(client: TestClient) -> None:
    with respx.mock(assert_all_mocked=True) as router:
        response = client.get("/records/tadas/not-a-record")
        assert not router.calls
    assert response.status_code == 404


def test_providers_lists_tadas(client: TestClient) -> None:
    listed = {p["name"]: p for p in client.get("/providers").json()}
    tadas = listed["tadas"]
    assert tadas == client.get("/providers/tadas").json()
    assert tadas["display_name"] == "AFAD TADAS"
    assert tadas["auth"] == "none"
    assert tadas["auth_required_for"] == []
    assert tadas["status"] == "unknown"
    assert set(tadas["supported_query_fields"]) == {
        "start_time",
        "end_time",
        "min_magnitude",
        "max_magnitude",
        "min_distance_km",
        "max_distance_km",
    }
    assert any("10 records" in line for line in tadas["known_limits"])
