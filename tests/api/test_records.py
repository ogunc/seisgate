from collections.abc import Callable

import respx
from fastapi.testclient import TestClient

from seisgate.models.record import Record, SearchResult


def test_providers_lists_dummy(client: TestClient) -> None:
    names = [p["name"] for p in client.get("/providers").json()]
    assert "dummy" in names
    detail = client.get("/providers/dummy").json()
    assert detail["auth"] == "none"
    assert detail["status"] == "unknown"
    assert "limit" in detail["supported_query_fields"]


def test_search_route(
    client: TestClient, offline_upstream: Callable[[str], respx.MockRouter]
) -> None:
    offline_upstream("dummy")
    response = client.get("/search/dummy", params={"limit": 1})
    assert response.status_code == 200, response.text
    result = SearchResult.model_validate(response.json())
    assert [r.provider_record_id for r in result.records] == ["DUMMY-0001"]


def test_record_route(
    client: TestClient, offline_upstream: Callable[[str], respx.MockRouter]
) -> None:
    offline_upstream("dummy")
    response = client.get("/records/dummy/DUMMY-0001")
    assert response.status_code == 200, response.text
    record = Record.model_validate(response.json())
    assert record.metadata.provider == "dummy"
    assert len(record.components) == 3
    assert isinstance(response.json()["components"][0]["values"], list)


def test_search_unsupported_field_is_400(client: TestClient) -> None:
    response = client.get("/search/dummy", params={"min_vs30": 300})
    assert response.status_code == 400
    body = response.json()
    assert body["error"] == "UnsupportedParameter"
    assert body["provider"] == "dummy"
    assert "min_vs30" in body["detail"]


def test_search_unknown_query_parameter_is_rejected(client: TestClient) -> None:
    assert client.get("/search/dummy", params={"magnitude": 5}).status_code == 422


def test_record_not_found_is_404(client: TestClient) -> None:
    with respx.mock(assert_all_mocked=True) as router:
        router.get("https://dummy.seisgate.invalid/records/NOPE.csv").respond(404)
        response = client.get("/records/dummy/NOPE")
    assert response.status_code == 404
    assert response.json()["error"] == "RecordNotFound"


def test_unknown_provider_routes_are_404(client: TestClient) -> None:
    assert client.get("/search/nope").json()["error"] == "ProviderNotFound"
    assert client.get("/records/nope/1").status_code == 404
