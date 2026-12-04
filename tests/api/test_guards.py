"""Request guards at their boundaries: the limit passes, the limit plus one fails
(docs/api.md#guards-and-limits). Settings are overridden through their SEISGATE_ variables."""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Callable, Iterator
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from seisgate.api.app import create_app
from seisgate.models.record import Component, TimeSeries, Units
from seisgate.processing.export import to_at2
from seisgate.selection import select as select_module
from seisgate.settings import Settings, get_settings
from tests.selection.support import FakeProvider, FakeRecord, base_target

TBDY = {"sds": 1.2, "sd1": 0.5}


@pytest.fixture
def small_at2() -> str:
    t = np.arange(400) * 0.01
    ts = TimeSeries.from_numpy(
        0.1 * np.sin(2 * np.pi * 2 * t) * np.exp(-t), dt=0.01, units=Units.G, component=Component.H1
    )
    return to_at2(ts, ["title", "guard test"])


def post_exact(client: TestClient, path: str, body: dict[str, Any]) -> tuple[int, int]:
    """(status, body size) for the exact bytes sent."""
    raw = json.dumps(body).encode()
    response = client.post(path, content=raw, headers={"content-type": "application/json"})
    return response.status_code, len(raw)


def test_defaults() -> None:
    assert Settings() == get_settings({})
    s = get_settings({})
    assert (s.max_body_bytes, s.max_upload_bytes) == (1024 * 1024, 50 * 1024 * 1024)
    assert (s.max_operations, s.max_periods, s.min_period_s, s.max_damping) == (
        20,
        1000,
        0.005,
        0.5,
    )
    assert (s.max_fetch_total, s.provider_timeout_s, s.cors_origins) == (50, 30.0, [])
    assert s.max_import_uncompressed_bytes == 256 * 1024 * 1024
    with pytest.raises(ValueError, match="SEISGATE_MAX_OPERATIONS"):
        get_settings({"SEISGATE_MAX_OPERATIONS": "zero"})


def test_json_body_limit(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    body = {"target": TBDY, "periods": [0.1, 0.2, 0.5]}
    size = len(json.dumps(body).encode())
    monkeypatch.setenv("SEISGATE_MAX_BODY_BYTES", str(size))
    assert post_exact(client, "/target-spectrum", body)[0] == 200
    monkeypatch.setenv("SEISGATE_MAX_BODY_BYTES", str(size - 1))
    response = client.post(
        "/target-spectrum", content=json.dumps(body), headers={"content-type": "application/json"}
    )
    assert response.status_code == 413
    assert response.json()["code"] == "payload_too_large"
    assert "SEISGATE_MAX_BODY_BYTES" in response.json()["detail"]


def test_chunked_body_is_counted(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """No Content-Length: the bytes received are counted."""
    raw = json.dumps({"target": TBDY, "periods": [0.1] * 50}).encode()
    monkeypatch.setenv("SEISGATE_MAX_BODY_BYTES", str(len(raw) - 1))

    def chunks() -> Iterator[bytes]:
        yield raw[:100]
        yield raw[100:]

    response = client.post(
        "/target-spectrum", content=chunks(), headers={"content-type": "application/json"}
    )
    assert response.status_code == 413 and response.json()["code"] == "payload_too_large"


def test_upload_limit(client: TestClient, small_at2: str, monkeypatch: pytest.MonkeyPatch) -> None:
    body = {"at2": small_at2, "outputs": ["peaks"]}
    size = len(json.dumps(body).encode())
    monkeypatch.setenv("SEISGATE_MAX_UPLOAD_BYTES", str(size))
    monkeypatch.setenv("SEISGATE_MAX_BODY_BYTES", "10")  # uploads use the upload limit
    assert post_exact(client, "/process", body)[0] == 200
    monkeypatch.setenv("SEISGATE_MAX_UPLOAD_BYTES", str(size - 1))
    status, _ = post_exact(client, "/process", body)
    assert status == 413


def test_operation_count(client: TestClient, small_at2: str) -> None:
    at_limit = client.post(
        "/process", json={"at2": small_at2, "operations": ["baseline:mean"] * 20}
    )
    assert at_limit.status_code == 200, at_limit.text
    over = client.post("/process", json={"at2": small_at2, "operations": ["baseline:mean"] * 21})
    assert over.status_code == 400
    assert (
        over.json()["code"] == "limit_exceeded"
        and "SEISGATE_MAX_OPERATIONS" in over.json()["detail"]
    )


def test_period_count(client: TestClient, small_at2: str) -> None:
    periods = np.logspace(-2, 1, 1001).tolist()
    ok = client.post(
        "/process",
        json={"at2": small_at2, "outputs": ["spectrum"], "spectrum": {"periods": periods[:1000]}},
    )
    assert ok.status_code == 200, ok.text
    assert len(ok.json()["spectrum"][0]["periods"]) == 1000
    over = client.post(
        "/process",
        json={"at2": small_at2, "outputs": ["spectrum"], "spectrum": {"periods": periods}},
    )
    assert over.status_code == 400 and over.json()["code"] == "limit_exceeded"
    target = client.post("/target-spectrum", json={"target": TBDY, "periods": periods})
    assert target.status_code == 400 and "SEISGATE_MAX_PERIODS" in target.json()["detail"]


@pytest.mark.parametrize(("period", "status"), [(0.0, 200), (0.005, 200), (0.0049, 400)])
def test_min_period(client: TestClient, small_at2: str, period: float, status: int) -> None:
    response = client.post(
        "/process",
        json={"at2": small_at2, "outputs": ["spectrum"], "spectrum": {"periods": [period, 1.0]}},
    )
    assert response.status_code == status, response.text


@pytest.mark.parametrize(("damping", "status"), [(0.5, 200), (0.51, 400)])
def test_max_damping(client: TestClient, small_at2: str, damping: float, status: int) -> None:
    response = client.post(
        "/process",
        json={"at2": small_at2, "outputs": ["spectrum"],
              "spectrum": {"periods": [0.2, 1.0], "damping": damping}},
    )  # fmt: skip
    assert response.status_code == status, response.text


@pytest.fixture
def two_fakes(monkeypatch: pytest.MonkeyPatch) -> dict[str, FakeProvider]:
    fakes = {
        name: FakeProvider(
            [FakeRecord(f"{name}{i}", f"E{name}{i}", 1.0) for i in range(4)],
            name=name,
            fetch_limit=4,
        )
        for name in ("fa", "fb")
    }
    real = select_module.get_provider
    monkeypatch.setattr(select_module, "get_provider", lambda n: fakes.get(n) or real(n))
    return fakes


def selection(budget: dict[str, int]) -> dict[str, Any]:
    target = base_target()
    return {
        "target": {"periods": list(target.periods), "ordinates": list(target.ordinates)},
        "analysis": "2D",
        "period_range": [0.2, 1.5],
        "providers": ["fa", "fb"],
        "fetch_budget": budget,
        "factor_bounds": [0.01, 100],
    }


def test_fetch_budget_limits(
    client: TestClient, two_fakes: dict[str, FakeProvider], monkeypatch: pytest.MonkeyPatch
) -> None:
    over_limit = client.post("/select", json=selection({"fa": 5, "fb": 1}))
    assert over_limit.status_code == 400 and over_limit.json()["code"] == "limit_exceeded"
    assert "above its documented limit 4" in over_limit.json()["detail"]
    monkeypatch.setenv("SEISGATE_MAX_FETCH_TOTAL", "6")
    at_total = client.post("/select", json=selection({"fa": 4, "fb": 2}))
    assert at_total.status_code == 200, at_total.text
    assert at_total.json()["provider_calls"]["fa"]["fetch"] == 4
    over_total = client.post("/select", json=selection({"fa": 4, "fb": 3}))
    assert (
        over_total.status_code == 400 and "SEISGATE_MAX_FETCH_TOTAL" in over_total.json()["detail"]
    )
    assert len(two_fakes["fb"].fetch_calls) == 2  # the refused request fetched nothing


def test_selection_period_range_minimum(
    client: TestClient, two_fakes: dict[str, FakeProvider]
) -> None:
    body = selection({"fa": 1, "fb": 1}) | {"period_range": [0.004, 1.5]}
    response = client.post("/select", json=body)
    assert response.status_code == 400 and "SEISGATE_MIN_PERIOD_S" in response.json()["detail"]


def test_provider_timeout_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    from seisgate.providers import get_provider

    tadas = get_provider("tadas")
    session = tadas.session()
    assert session._client.timeout.connect == 30.0 and session._client.timeout.read == 30.0
    monkeypatch.setenv("SEISGATE_PROVIDER_TIMEOUT_S", "5")
    session = tadas.session()
    assert session._client.timeout.connect == 5.0 and session._client.timeout.read == 5.0


def test_cors_off_by_default_and_allow_list(monkeypatch: pytest.MonkeyPatch) -> None:
    preflight: Callable[[TestClient], Any] = lambda c: c.options(  # noqa: E731
        "/target-spectrum",
        headers={"Origin": "https://a.example", "Access-Control-Request-Method": "POST"},
    )
    with TestClient(create_app()) as plain:
        assert "access-control-allow-origin" not in preflight(plain).headers
    monkeypatch.setenv("SEISGATE_CORS_ORIGINS", "https://a.example, https://b.example")
    with TestClient(create_app()) as cors:
        response = preflight(cors)
        assert response.headers["access-control-allow-origin"] == "https://a.example"
        other = cors.options(
            "/target-spectrum",
            headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"},
        )
        assert "access-control-allow-origin" not in other.headers


def test_import_uncompressed_size(
    client: TestClient, fixture_loader: Callable[[str, str], bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = fixture_loader("peer", "import_small.zip")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        size = sum(info.file_size for info in archive.infolist())
    files = {"file": ("records.zip", raw, "application/zip")}
    monkeypatch.setenv("SEISGATE_MAX_IMPORT_UNCOMPRESSED_BYTES", str(size))
    assert client.post("/import/peer", files=files).status_code == 200
    monkeypatch.setenv("SEISGATE_MAX_IMPORT_UNCOMPRESSED_BYTES", str(size - 1))
    response = client.post("/import/peer", files=files)
    assert response.status_code == 400
    body = response.json()
    assert body["code"] == "limit_exceeded"
    assert "SEISGATE_MAX_IMPORT_UNCOMPRESSED_BYTES" in body["detail"]
