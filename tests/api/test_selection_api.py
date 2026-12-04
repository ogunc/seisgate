"""Target spectrum, scaling and selection routes, and the select CLI (docs/selection.md#api)."""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest
import respx
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from seisgate.cli import app as cli
from seisgate.models.record import Units
from seisgate.processing.export import from_at2, to_at2, to_json
from seisgate.processing.units import convert
from seisgate.providers import get_provider
from seisgate.selection import select as select_module
from tests.selection.support import RANGE, FakeProvider, FakeRecord, base_target
from tests.support import TADAS_LONG_PGA

Upstream = Callable[[str], respx.MockRouter]
Loader = Callable[[str, str], bytes]
TBDY = {"sds": 1.2, "sd1": 0.5}
USER_TARGET = base_target()
runner = CliRunner()


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeProvider:
    records = [
        FakeRecord(f"R{i:02d}", f"EV{i // 3}", 0.5 + 0.1 * i, distance_km=20.0 + i)
        for i in range(13)
    ]
    provider = FakeProvider(records, fetch_limit=12)
    real = select_module.get_provider
    monkeypatch.setattr(
        select_module, "get_provider", lambda name: provider if name == "fake" else real(name)
    )
    return provider


def selection_body(**changes: object) -> dict[str, object]:
    body: dict[str, object] = {
        "target": {"periods": list(USER_TARGET.periods), "ordinates": list(USER_TARGET.ordinates)},
        "analysis": "2D",
        "period_range": list(RANGE),
        "providers": ["fake"],
        "prefilter": {"min_magnitude": 6.0, "max_magnitude": 8.0},
        "scenario": {"magnitude": 7.0, "distance_km": 20.0},
    }
    body.update(changes)
    return body


def test_target_spectrum(client: TestClient) -> None:
    response = client.post(
        "/target-spectrum", json={"target": TBDY, "periods": [0.0, 1.0, 4.0, 8.0]}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["units"] == "g" and body["horizontal"] == pytest.approx(
        [0.48, 0.5, 0.125, 0.046875]
    )
    assert body["vertical"][:2] == pytest.approx([0.384, 0.96 * (5 / 36)])
    assert body["vertical"][2:] == [None, None]  # 2.3.5 defines SaeD up to TLD = 3 s only
    assert body["target"]["TB"] == pytest.approx(5 / 12)
    by_site = client.post(
        "/target-spectrum", json={"target": {"ss": 1.0, "s1": 0.3, "site_class": "ZC"}}
    )
    assert (
        by_site.json()["target"]["SDS"] == pytest.approx(1.2)
        and len(by_site.json()["periods"]) == 111
    )
    zf = client.post(
        "/target-spectrum", json={"target": {"ss": 1.0, "s1": 0.3, "site_class": "ZF"}}
    )
    assert zf.status_code == 400 and "2.3.3.2" in zf.json()["detail"]
    both = client.post("/target-spectrum", json={"target": {"sds": 1.0, "ss": 1.0}})
    assert both.status_code == 422


def test_scale_provider_record_and_upload(
    client: TestClient, offline_upstream: Upstream, fixture_loader: Loader
) -> None:
    offline_upstream("dummy")
    response = client.post(
        "/scale",
        json={"provider": "dummy", "record_id": "DUMMY-0001", "target": TBDY, "tp": 1.0},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["scale"]["factor"] > 0 and body["scale"]["period_range"] == [0.2, 1.5]
    assert body["components"] == ["H1"] and "record" not in body

    record = get_provider("tadas").parse(fixture_loader("tadas", "record_9901.zip"), "asc2-zip")
    scaled = client.post(
        "/scale",
        json={"record": json.loads(to_json(record)), "target": TBDY, "tp": 1.0,
              "analysis": "3D", "output": "record"},
    )  # fmt: skip
    assert scaled.status_code == 200, scaled.text
    out = scaled.json()
    assert out["scale"]["srss"] and out["scale"]["target_ratio"] == 1.3
    assert out["record"]["metadata"]["provider"] == "upload"
    assert out["record"]["processing"][-1]["operation"] == "scale"
    assert out["record"]["processing"][-1]["parameters"]["factor"] == out["scale"]["factor"]

    h1 = to_at2(convert(record, Units.G).components[0], ["title", "XX 9901"])
    at2 = client.post(
        "/scale", json={"at2": h1, "target": TBDY, "period_range": [0.2, 1.5], "output": "at2"}
    )
    assert at2.status_code == 200 and at2.headers["content-type"].startswith("text/plain")
    factor = float(at2.headers["x-seisgate-scale-factor"])
    back = from_at2(at2.content)
    assert max(abs(v) for v in back.components[0].values) == pytest.approx(
        factor * TADAS_LONG_PGA["9901"]["H1"] / 980.665, rel=1e-5
    )


def test_scale_bad_bodies(client: TestClient) -> None:
    assert client.post("/scale", json={"target": TBDY, "tp": 1.0}).status_code == 422
    assert (
        client.post("/scale", json={"at2": "x", "target": TBDY}).status_code == 422
    )  # neither tp nor range


def test_select_route(client: TestClient, fake: FakeProvider) -> None:
    response = client.post("/select", json=selection_body())
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "pass" and len(body["selected"]) == 11
    assert len(fake.fetch_calls) == 12  # default budget = the provider's fetch limit
    assert body["provider_calls"]["fake"] == {
        "search": 1, "fetch": 12, "fetch_budget": 12, "fetch_limit": 12,
    }  # fmt: skip
    assert body["compliance"]["rules"][-1]["rule"] == "2.5.2.1(a) mean spectrum"


def test_select_download_at2(client: TestClient, fake: FakeProvider) -> None:
    response = client.post("/select", json=selection_body(download="at2"))
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["x-seisgate-selection-status"] == "pass"
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    manifest = json.loads(archive.read("manifest.json"))
    assert len(manifest["records"]) == 11 and manifest["status"] == "pass"
    first = manifest["records"][0]
    assert first["record_id"] == "R00" and first["factor"] == pytest.approx(2.0)
    assert first["files"] == ["fake_R00_H1.AT2", "fake_R00_H2.AT2", "fake_R00_V.AT2"]
    assert len([n for n in archive.namelist() if n.endswith(".AT2")]) == 33
    scaled = from_at2(archive.read("fake_R00_H1.AT2"))
    assert max(abs(v) for v in scaled.components[0].values) == pytest.approx(0.3, rel=1e-6)


def test_select_reports_refusal(client: TestClient, fake: FakeProvider) -> None:
    fake.refuse_from_call = 2
    body = client.post("/select", json=selection_body()).json()
    assert body["status"] == "insufficient set" and len(fake.fetch_calls) == 2
    assert "ProviderRateLimited" in body["provider_errors"][0]


def test_upload_limit(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SEISGATE_MAX_UPLOAD_BYTES", "100")
    response = client.post("/scale", json={"at2": "x" * 500, "target": TBDY, "tp": 1.0})
    assert response.status_code == 413 and response.json()["error"] == "PayloadTooLarge"


def test_cli_target_spectrum() -> None:
    result = runner.invoke(cli, ["target-spectrum", "--sds", "1.2", "--sd1", "0.5"])
    assert result.exit_code == 0, result.output
    assert "TA=0.08333" in result.output and "TB=0.4167" in result.output
    rows = {line.split()[0]: line.split()[1:] for line in result.output.splitlines()[2:]}
    assert rows["0.000"] == ["0.4800", "0.3840"] and rows["8.000"] == ["0.0469", "-"]
    zf = runner.invoke(cli, ["target-spectrum", "--ss", "1", "--s1", "0.3", "--site-class", "ZF"])
    assert zf.exit_code == 2 and "site specific" in zf.output


def test_cli_select(fake: FakeProvider, tmp_path: Path) -> None:
    """The CLI takes TBDY parameters; wide factor bounds let every fake record through."""
    out = tmp_path / "result.json"
    result = runner.invoke(
        cli,
        ["select", "--provider", "fake", "--sds", "1.2", "--sd1", "0.5", "--analysis", "2D",
         "--tp", "1.0", "--min-magnitude", "6", "--max-magnitude", "8", "--budget", "12",
         "--factor-min", "0.01", "--factor-max", "100", "--json", str(out)],
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    assert "fake: 1 search, 12 fetch (budget 12, limit 12)" in result.output
    assert "status:" in result.output and "controlling period" in result.output
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["provider_calls"]["fake"]["fetch"] == 12
    assert len(fake.fetch_calls) == 12
    over = runner.invoke(
        cli, ["select", "--provider", "fake", "--sds", "1.2", "--sd1", "0.5", "--tp", "1.0",
              "--budget", "13"],
    )  # fmt: skip
    assert over.exit_code == 2 and "above its documented limit 12" in over.output
    assert len(fake.fetch_calls) == 12  # refused before any provider request
