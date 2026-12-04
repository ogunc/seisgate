"""seisgate doctor and the provider state rules (offline: respx replays the recorded fixtures)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import respx
from typer.testing import CliRunner

from seisgate.cli import app
from seisgate.doctor import exit_code, read_status_file
from seisgate.models.status import (
    Check,
    ProviderState,
    ProviderStatus,
    StatusFile,
    classify,
    deciding_check,
)
from seisgate.providers import get_manifest
from tests.support import mount_fixtures

runner = CliRunner()


def ok(name: str) -> Check:
    return Check(name=name, passed=True, duration_ms=1.0)


def failed(name: str, code: str | None) -> Check:
    return Check(name=name, passed=False, duration_ms=1.0, error_code=code, message="x")


# -- state rules ------------------------------------------------------------------------------


def test_classify_unknown_when_nothing_checked() -> None:
    assert classify([]) is ProviderState.UNKNOWN


def test_classify_ok_when_every_check_passes() -> None:
    assert classify([ok("healthcheck"), ok("search"), ok("fetch")]) is ProviderState.OK


@pytest.mark.parametrize(
    "code", ["provider_rate_limited", "provider_auth_required", "provider_unavailable"]
)
def test_classify_degraded_on_a_passed_through_refusal(code: str) -> None:
    checks = [ok("healthcheck"), ok("search"), failed("fetch", code)]
    assert classify(checks) is ProviderState.DEGRADED
    assert deciding_check(checks, ProviderState.DEGRADED) == checks[2]


@pytest.mark.parametrize(
    "code", ["provider_changed", "record_not_found", "provider_auth_failed", None]
)
def test_classify_broken_on_change_or_unexpected_failure(code: str | None) -> None:
    assert classify([ok("healthcheck"), failed("search", code)]) is ProviderState.BROKEN


def test_classify_broken_when_healthcheck_fails_even_with_a_refusal() -> None:
    checks = [failed("healthcheck", "provider_rate_limited")]
    assert classify(checks) is ProviderState.BROKEN


def test_broken_wins_over_degraded_and_names_the_breaking_check() -> None:
    checks = [ok("healthcheck"), failed("search", "provider_rate_limited")]
    checks.append(failed("fetch", "provider_changed"))
    assert classify(checks) is ProviderState.BROKEN
    assert deciding_check(checks, ProviderState.BROKEN) == checks[2]


def test_exit_codes() -> None:
    assert exit_code([ProviderState.OK, ProviderState.OK]) == 0
    assert exit_code([ProviderState.OK, ProviderState.DEGRADED]) == 1
    assert exit_code([ProviderState.DEGRADED, ProviderState.BROKEN]) == 2


# -- doctor command ---------------------------------------------------------------------------


@pytest.fixture
def no_env_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real environment may hold ESM credentials; these tests must not see them."""
    for name in ("esm", "tadas", "dummy"):
        for field in ("USERNAME", "EMAIL", "PASSWORD", "TOKEN"):
            monkeypatch.delenv(f"SEISGATE_{name.upper()}_{field}", raising=False)


@pytest.fixture
def router(no_env_credentials: None) -> Iterator[respx.MockRouter]:
    """Routes added by a test before mount_fixtures() take precedence over the fixtures."""
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as mock:
        yield mock


def doctor(out: Path, *args: str) -> tuple[int, StatusFile, str]:
    result = runner.invoke(app, ["doctor", "--out", str(out), *args])
    status = StatusFile.model_validate_json(out.read_text(encoding="utf-8"))
    return result.exit_code, status, result.output


def test_dummy_ok(router: respx.MockRouter, tmp_path: Path) -> None:
    mount_fixtures(router, "dummy")
    code, status, output = doctor(tmp_path / "s.json", "--provider", "dummy", "--live")
    assert code == 0
    entry = status.providers["dummy"]
    assert entry.state is ProviderState.OK
    assert [c.name for c in entry.checks] == ["healthcheck", "search", "fetch"]
    assert all(c.passed for c in entry.checks)
    assert entry.last_ok == entry.last_checked
    assert entry.manifest_last_verified == get_manifest("dummy").last_verified
    assert output.splitlines()[0].split()[:2] == ["PROVIDER", "STATE"]


def test_tadas_ok_from_fixtures(router: respx.MockRouter, tmp_path: Path) -> None:
    mount_fixtures(router, "tadas")
    code, status, _ = doctor(tmp_path / "s.json", "--provider", "tadas", "--live")
    assert code == 0
    assert status.providers["tadas"].state is ProviderState.OK
    assert status.providers["tadas"].failing_check is None


def test_import_provider_is_ok_without_live_checks(
    router: respx.MockRouter, tmp_path: Path
) -> None:
    code, status, output = doctor(tmp_path / "s.json", "--provider", "peer", "--live")
    assert code == 0
    entry = status.providers["peer"]
    assert entry.state is ProviderState.OK and entry.kind == "import"
    assert [c.name for c in entry.checks] == ["healthcheck"]
    assert entry.note and "not live checked" in entry.note
    assert not router.calls, "an import provider is never contacted"
    row = next(line for line in output.splitlines() if line.startswith("peer"))
    assert row.split()[:3] == ["peer", "ok", "import"]


def test_default_doctor_names_include_import_providers_but_live_smoke_does_not() -> None:
    from seisgate.doctor import doctor_provider_names, live_provider_names

    assert "peer" in doctor_provider_names() and "peer" not in live_provider_names()
    assert "dummy" not in doctor_provider_names()


def test_no_live_runs_only_the_healthcheck(router: respx.MockRouter, tmp_path: Path) -> None:
    mount_fixtures(router, "tadas")
    code, status, _ = doctor(tmp_path / "s.json", "--provider", "tadas", "--no-live")
    assert code == 0
    assert [c.name for c in status.providers["tadas"].checks] == ["healthcheck"]


def test_esm_without_credentials_is_degraded_not_broken(
    router: respx.MockRouter, tmp_path: Path
) -> None:
    mount_fixtures(router, "esm")
    code, status, output = doctor(tmp_path / "s.json", "--provider", "esm", "--live")
    assert code == 1
    entry = status.providers["esm"]
    assert entry.state is ProviderState.DEGRADED
    fetch = entry.checks[-1]
    assert (fetch.name, fetch.passed) == ("fetch", False)
    assert fetch.error_code == "provider_auth_required"
    assert entry.failing_check == "fetch"
    assert entry.detecting_fixture is None
    # the fetch was not attempted: no eventdata or token request
    assert not any("eventdata" in str(c.request.url) for c in router.calls)
    assert "provider_auth_required" in output


def test_rate_limited_search_is_degraded(router: respx.MockRouter, tmp_path: Path) -> None:
    router.get(url__regex=r".*/esmws/flatfile/1/query.*").mock(
        return_value=httpx.Response(429, headers={"Retry-After": "30"})
    )
    mount_fixtures(router, "esm")
    code, status, _ = doctor(tmp_path / "s.json", "--provider", "esm", "--live")
    assert code == 1
    entry = status.providers["esm"]
    assert entry.state is ProviderState.DEGRADED
    assert [c.name for c in entry.checks] == ["healthcheck", "search"]
    assert entry.checks[1].error_code == "provider_rate_limited"


def test_changed_search_shape_is_broken_and_names_the_fixture(
    router: respx.MockRouter, tmp_path: Path
) -> None:
    router.post(url__regex=r".*/Waveforms/GetWaveforms$").mock(
        return_value=httpx.Response(200, json={"rows": []})
    )
    mount_fixtures(router, "tadas")
    code, status, output = doctor(tmp_path / "s.json", "--provider", "tadas", "--live")
    assert code == 2
    entry = status.providers["tadas"]
    assert entry.state is ProviderState.BROKEN
    assert entry.failing_check == "search"
    assert entry.checks[1].error_code == "provider_changed"
    assert entry.detecting_fixture == "search_small.json"
    assert "provider_changed" in output


def test_failed_healthcheck_is_broken_and_stops(router: respx.MockRouter, tmp_path: Path) -> None:
    router.post(url__regex=r".*/Proxy/Login$").mock(
        return_value=httpx.Response(200, text="<html>maintenance</html>")
    )
    mount_fixtures(router, "tadas")
    code, status, _ = doctor(tmp_path / "s.json", "--provider", "tadas", "--live")
    assert code == 2
    entry = status.providers["tadas"]
    assert entry.state is ProviderState.BROKEN
    assert [c.name for c in entry.checks] == ["healthcheck"]
    assert entry.detecting_fixture == "guest_login.json"
    assert len(router.calls) == 1  # no search or fetch after a failed healthcheck


def test_last_ok_carries_over_and_other_providers_are_kept(
    router: respx.MockRouter, tmp_path: Path
) -> None:
    out = tmp_path / "s.json"
    earlier = datetime(2026, 10, 1, 3, 17, tzinfo=UTC)
    previous = StatusFile(
        generated_at=earlier,
        seisgate_version="0.0.9",
        providers={
            "tadas": ProviderStatus(provider="tadas", state=ProviderState.OK, last_ok=earlier),
            "esm": ProviderStatus(provider="esm", state=ProviderState.OK, last_ok=earlier),
            "retired": ProviderStatus(provider="retired"),
        },
    )
    out.write_text(previous.model_dump_json(), encoding="utf-8")
    router.post(url__regex=r".*/Waveforms/GetWaveforms$").mock(return_value=httpx.Response(500))
    mount_fixtures(router, "tadas")
    code, status, _ = doctor(out, "--provider", "tadas", "--live")
    assert code == 1  # 500 is provider_unavailable: a refusal, degraded
    assert status.providers["tadas"].last_ok == earlier
    assert status.providers["esm"] == previous.providers["esm"]
    assert "retired" not in status.providers  # no longer registered


def test_json_output_validates_against_the_model(router: respx.MockRouter, tmp_path: Path) -> None:
    mount_fixtures(router, "dummy")
    out = str(tmp_path / "s.json")
    result = runner.invoke(app, ["doctor", "--provider", "dummy", "--live", "--json", "--out", out])
    assert result.exit_code == 0
    printed = StatusFile.model_validate(json.loads(result.output))
    assert printed == read_status_file(tmp_path / "s.json")


def test_unknown_provider_is_refused(tmp_path: Path) -> None:
    result = runner.invoke(app, ["doctor", "--provider", "nope", "--out", str(tmp_path / "s.json")])
    assert result.exit_code == 2
    assert not (tmp_path / "s.json").exists()


def test_status_file_reader_tolerates_missing_and_malformed(tmp_path: Path) -> None:
    assert read_status_file(tmp_path / "missing.json") is None
    (tmp_path / "bad.json").write_text("{not json", encoding="utf-8")
    assert read_status_file(tmp_path / "bad.json") is None
