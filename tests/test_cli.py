from typing import Any

import pytest
from typer.testing import CliRunner

import seisgate
from seisgate.cli import app
from seisgate.providers import list_providers

runner = CliRunner()


def test_version() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert result.output.strip() == f"seisgate {seisgate.__version__}"


def test_providers_table() -> None:
    result = runner.invoke(app, ["providers"])
    assert result.exit_code == 0
    manifests = list_providers()
    if not manifests:
        assert "no providers registered" in result.output
    else:
        assert result.output.splitlines()[0].startswith("NAME")
        for manifest in manifests:
            assert manifest.name in result.output


def test_api_command_runs_uvicorn(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    monkeypatch.setattr("uvicorn.run", lambda *a, **kw: calls.append((a, kw)))
    result = runner.invoke(app, ["api", "--port", "8123"])
    assert result.exit_code == 0
    (args, kwargs) = calls[0]
    assert args == ("seisgate.api.app:create_app",)
    assert kwargs["factory"] is True
    assert kwargs["port"] == 8123
    assert kwargs["host"] == "127.0.0.1"
