from typing import Annotated

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient

import seisgate
from seisgate.api.app import create_app
from seisgate.api.deps import provider_credentials
from seisgate.models.errors import (
    ProviderAuthFailed,
    ProviderChanged,
    ProviderRateLimited,
    RecordNotFound,
    SeisgateError,
    UnsupportedParameter,
)
from seisgate.providers.base import Credentials


def test_health(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": seisgate.__version__}


def test_providers_list(client: TestClient) -> None:
    response = client.get("/providers")
    assert response.status_code == 200
    body = response.json()
    assert isinstance(body, list)
    for item in body:
        assert item["status"] == "unknown"
        assert {"name", "auth", "supported_query_fields", "known_limits", "last_verified"} <= set(
            item
        )


def test_unknown_provider_is_404_json(client: TestClient) -> None:
    response = client.get("/providers/nope")
    assert response.status_code == 404
    assert response.json() == {
        "code": "provider_not_found",
        "message": "Unknown provider",
        "error": "ProviderNotFound",
        "provider": "nope",
        "detail": "unknown provider 'nope'",
        "retry_after": None,
        "user_action": "Use a provider name from GET /providers.",
    }


@pytest.fixture
def raising_client() -> TestClient:
    app = create_app()
    errors: dict[str, Exception] = {
        "rate": ProviderRateLimited("esm", retry_after=42),
        "auth": ProviderAuthFailed("peer"),
        "changed": ProviderChanged("tadas", "search.json"),
        "missing": RecordNotFound("esm", "R9"),
        "param": UnsupportedParameter("esm", ["min_vs30"]),
        "base": SeisgateError("boom"),
        "bare": RuntimeError("secret upstream payload"),
    }

    @app.get("/raise/{kind}")
    def raise_(kind: str) -> None:
        raise errors[kind]

    @app.get("/echo-creds")
    def echo(
        creds: Annotated[Credentials | None, Depends(provider_credentials)],
    ) -> dict[str, object]:
        if creds is None:
            return {"creds": None}
        return {
            "repr": repr(creds),
            "username": creds.username_value(),
            "has_password": creds.password is not None,
            "has_token": creds.token is not None,
        }

    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize(
    ("kind", "status", "error", "provider"),
    [
        ("rate", 429, "ProviderRateLimited", "esm"),
        ("auth", 401, "ProviderAuthFailed", "peer"),
        ("changed", 502, "ProviderChanged", "tadas"),
        ("missing", 404, "RecordNotFound", "esm"),
        ("param", 400, "UnsupportedParameter", "esm"),
        ("base", 500, "SeisgateError", None),
        ("bare", 500, "SeisgateError", None),
    ],
)
def test_error_handlers(
    raising_client: TestClient, kind: str, status: int, error: str, provider: str | None
) -> None:
    response = raising_client.get(f"/raise/{kind}")
    assert response.status_code == status
    body = response.json()
    assert set(body) == {
        "code", "message", "error", "provider", "detail", "retry_after", "user_action",
    }  # fmt: skip
    assert body["error"] == error
    assert body["provider"] == provider
    assert "secret upstream payload" not in response.text


def test_rate_limit_passes_retry_after(raising_client: TestClient) -> None:
    response = raising_client.get("/raise/rate")
    assert response.json()["retry_after"] == 42
    assert response.headers["Retry-After"] == "42"


def test_credentials_from_headers(raising_client: TestClient) -> None:
    assert raising_client.get("/echo-creds").json() == {"creds": None}
    response = raising_client.get(
        "/echo-creds",
        headers={
            "X-Provider-Username": "u1",
            "X-Provider-Password": "hunter2",
            "X-Provider-Token": "t0k",
        },
    )
    body = response.json()
    assert body["username"] == "u1"
    assert body["has_password"] and body["has_token"]
    assert "hunter2" not in body["repr"] and "t0k" not in body["repr"]
