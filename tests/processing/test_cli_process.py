"""seisgate process (docs/processing.md#cli), with typer's runner on the synthetic 9901 fixtures."""

from __future__ import annotations

import csv
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

from seisgate.cli import app
from seisgate.models.errors import ProcessingError
from seisgate.models.record import StepSource, Units
from seisgate.processing.export import from_at2, from_json, to_json
from seisgate.processing.pipeline import parse_operation, run
from seisgate.providers import get_provider

Loader = Callable[[str, str], bytes]
runner = CliRunner()


@pytest.fixture
def tadas_json(tmp_path: Path, fixture_loader: Loader) -> Path:
    record = get_provider("tadas").parse(fixture_loader("tadas", "record_9901.zip"), "asc2-zip")
    path = tmp_path / "tadas_9901.json"
    path.write_text(to_json(record), encoding="utf-8")
    return path


@pytest.fixture
def esm_json(tmp_path: Path, fixture_loader: Loader) -> Path:
    record = get_provider("esm").parse(fixture_loader("esm", "record_one.zip"), "zip")
    path = tmp_path / "esm_9901.json"
    path.write_text(to_json(record), encoding="utf-8")
    return path


def test_parse_operation() -> None:
    op = parse_operation("filter:bandpass,0.1,25,order=2")
    assert (op.name, op.args, op.kwargs) == ("filter", ["bandpass", "0.1", "25"], {"order": "2"})
    assert parse_operation("integrate").args == []
    for bad in ("smooth:3", "filter:order=2,lowpass"):
        with pytest.raises(ProcessingError):
            parse_operation(bad)


def test_full_chain_to_json(tadas_json: Path, tmp_path: Path) -> None:
    out = tmp_path / "out.json"
    result = runner.invoke(
        app,
        [
            "process", str(tadas_json),
            "--op", "units:to=g", "--op", "baseline:linear", "--op", "filter:bandpass,0.1,25",
            "--op", "resample:dt=0.02", "--out", str(out), "--format", "json", "--force",
        ],
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    record = from_json(out.read_bytes())
    operations = [(s.source, s.operation) for s in record.processing]
    assert operations == [
        (StepSource.PROVIDER, "baseline"),
        (StepSource.PROVIDER, "filter"),
        (StepSource.SEISGATE, "units"),
        (StepSource.SEISGATE, "baseline"),
        (StepSource.SEISGATE, "filter"),
        (StepSource.SEISGATE, "resample"),
    ]
    assert all(c.units is Units.G and c.dt == 0.02 and c.npts == 6000 for c in record.components)
    assert "provenance:" in result.output
    assert "  6. seisgate resample:" in result.output
    assert "force=True" in result.output


def test_guard_without_force_fails_cleanly(tadas_json: Path, tmp_path: Path) -> None:
    out = tmp_path / "never.json"
    result = runner.invoke(
        app, ["process", str(tadas_json), "--op", "filter:lowpass,25", "--out", str(out)]
    )
    assert result.exit_code == 2
    assert "already applied it (provider filter: type=butterworth" in result.output
    assert not out.exists()


def test_csv_output(esm_json: Path, tmp_path: Path) -> None:
    out = tmp_path / "out.csv"
    result = runner.invoke(
        app,
        ["process", str(esm_json), "--op", "resample:0.01", "--out", str(out), "--format", "csv"],
    )
    assert result.exit_code == 0, result.output
    rows = list(csv.reader(out.open(encoding="utf-8")))
    assert rows[0] == ["time_s", "H1 (cm/s2)", "H2 (cm/s2)", "V (cm/s2)"]
    assert len(rows) == 1 + 8000


def test_at2_output_one_file_per_component_and_back(tadas_json: Path, tmp_path: Path) -> None:
    out = tmp_path / "xx9901.AT2"
    result = runner.invoke(
        app, ["process", str(tadas_json), "--op", "units:g", "--out", str(out), "--format", "at2"]
    )
    assert result.exit_code == 0, result.output
    files = sorted(tmp_path.glob("xx9901_*.AT2"))
    assert [f.name for f in files] == ["xx9901_H1.AT2", "xx9901_H2.AT2", "xx9901_V.AT2"]
    again = runner.invoke(app, ["process", str(files[0]), "--op", "units:to=cm/s2"])
    assert again.exit_code == 0, again.output
    assert "1. seisgate units: from=['g'], to=cm/s2" in again.output
    assert from_at2(files[0].read_bytes()).components[0].npts == 12000


def test_at2_needs_g(tadas_json: Path, tmp_path: Path) -> None:
    result = runner.invoke(
        app, ["process", str(tadas_json), "--out", str(tmp_path / "x.AT2"), "--format", "at2"]
    )
    assert result.exit_code == 2 and "convert cm/s2 to g first" in result.output


@pytest.mark.parametrize(
    ("operation", "match"),
    [
        ("units:to=furlong", "unknown unit"),
        ("baseline:cubic", "baseline method"),
        ("baseline:polynomial", "needs order"),
        ("filter:bandpass,0.1,250", "Nyquist"),
        ("filter:lowpass,25,ripple=1", "unknown filter option"),
        ("resample:dt=0.0123456789", "not a rational factor"),
        ("integrate:twice", "takes no arguments"),
    ],
)
def test_bad_operations_report_errors(tadas_json: Path, operation: str, match: str) -> None:
    result = runner.invoke(app, ["process", str(tadas_json), "--op", operation, "--force"])
    assert result.exit_code == 2
    assert match in result.output


def test_run_is_pure(tadas_json: Path) -> None:
    record = from_json(tadas_json.read_bytes())
    before = record.model_dump()
    out = run(record, ["units:to=m/s2", "integrate"])
    assert record.model_dump() == before
    assert all(c.units is Units.M_S for c in out.components)
