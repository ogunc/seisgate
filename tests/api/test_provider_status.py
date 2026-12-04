"""/providers reports the provider status from the status file (SEISGATE_PROVIDER_STATUS_FILE)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from seisgate.api.routes.providers import clear_status_cache
from seisgate.models.status import Check, ProviderState, ProviderStatus, StatusFile

CHECKED = datetime(2026, 10, 1, 3, 17, tzinfo=UTC)
LAST_OK = datetime(2026, 9, 30, 3, 17, tzinfo=UTC)


def status_file(state: ProviderState = ProviderState.BROKEN) -> StatusFile:
    return StatusFile(
        generated_at=CHECKED,
        seisgate_version="0.1.0",
        providers={
            "tadas": ProviderStatus(
                provider="tadas",
                state=state,
                last_checked=CHECKED,
                last_ok=LAST_OK,
                checks=[
                    Check(name="healthcheck", passed=True, duration_ms=500.0),
                    Check(
                        name="search",
                        passed=False,
                        duration_ms=900.0,
                        error_code="provider_changed",
                        message="tadas adapter needs update",
                    ),
                ],
                failing_check="search",
                detecting_fixture="search_small.json",
                seisgate_version="0.1.0",
            )
        },
    )


@pytest.fixture
def status_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "providers.json"
    monkeypatch.setenv("SEISGATE_PROVIDER_STATUS_FILE", str(path))
    clear_status_cache()
    return path


def by_name(client: TestClient) -> dict[str, dict]:
    response = client.get("/providers")
    assert response.status_code == 200
    return {p["name"]: p for p in response.json()}


def test_without_a_status_file_every_status_is_unknown(
    client: TestClient, status_path: Path
) -> None:
    for info in by_name(client).values():
        assert info["status"] == "unknown"
        assert info["health"] is None


def test_status_file_entries_are_served(client: TestClient, status_path: Path) -> None:
    status_path.write_text(status_file().model_dump_json(), encoding="utf-8")
    providers = by_name(client)
    tadas = providers["tadas"]
    assert tadas["status"] == "broken"
    health = tadas["health"]
    assert health["failing_check"] == "search"
    assert health["detecting_fixture"] == "search_small.json"
    assert health["last_ok"].startswith("2026-09-30T03:17")
    assert providers["esm"]["status"] == "unknown"  # no entry in the file
    one = client.get("/providers/tadas").json()
    assert one["status"] == "broken"
    assert one["health"] == health


def test_a_stale_file_is_served_with_its_own_last_checked(
    client: TestClient, status_path: Path
) -> None:
    status_path.write_text(status_file(ProviderState.OK).model_dump_json(), encoding="utf-8")
    health = client.get("/providers/tadas").json()["health"]
    assert health["last_checked"].startswith("2026-10-01T03:17")  # weeks old, served as is


def test_malformed_file_is_logged_and_treated_as_unknown(
    client: TestClient, status_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    status_path.write_text('{"providers": "not a mapping"', encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="seisgate.doctor"):
        info = client.get("/providers/tadas").json()
    assert info["status"] == "unknown"
    assert "malformed" in caplog.text


def test_file_is_reread_after_the_cache_period(
    client: TestClient, status_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    status_path.write_text(status_file(ProviderState.OK).model_dump_json(), encoding="utf-8")
    assert client.get("/providers/tadas").json()["status"] == "ok"
    status_path.write_text(status_file(ProviderState.BROKEN).model_dump_json(), encoding="utf-8")
    assert client.get("/providers/tadas").json()["status"] == "ok"  # cached (60 s default)
    monkeypatch.setenv("SEISGATE_PROVIDER_STATUS_CACHE_S", "0")
    assert client.get("/providers/tadas").json()["status"] == "broken"


def test_import_provider_shows_kind_and_operations(client: TestClient, status_path: Path) -> None:
    providers = by_name(client)
    peer = providers["peer"]
    assert peer["kind"] == "import" and peer["operations"] == ["import"]
    assert peer["auth"] == "none" and peer["auth_required_for"] == []
    assert peer["supported_query_fields"] == []
    assert any("200 records every two weeks" in limit for limit in peer["known_limits"])
    assert providers["tadas"]["kind"] == "live"
    assert providers["tadas"]["operations"] == ["search", "fetch"]
