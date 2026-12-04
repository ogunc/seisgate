"""PEER import through the API and the CLI: POST /import/{provider}, a PEER ZIP in POST /process
and in POST /select, seisgate import and seisgate select --records (synthetic fixture)."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from seisgate.cli import app as cli
from seisgate.processing.export import from_at2, from_json
from tests.support import FIXTURES_ROOT

ZIP_PATH = FIXTURES_ROOT / "peer" / "import_small.zip"
TARGET = {"sds": 0.5, "sd1": 0.2}
runner = CliRunner()


@pytest.fixture(scope="module")
def peer_zip() -> bytes:
    return ZIP_PATH.read_bytes()


def without(raw: bytes, prefix: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw)) as src, zipfile.ZipFile(buffer, "w") as dst:
        for name in src.namelist():
            if not name.startswith(prefix):
                dst.writestr(name, src.read(name))
    return buffer.getvalue()


def files(raw: bytes, name: str = "UnscaledAccRecord1.zip") -> dict[str, tuple[str, bytes, str]]:
    return {"file": (name, raw, "application/zip")}


# -- POST /import/{provider} -------------------------------------------------------------------


def test_import_multipart(client: TestClient, peer_zip: bytes) -> None:
    response = client.post("/import/peer", files=files(peer_zip))
    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 2 and body["warnings"] == []
    first, second = body["records"]
    assert first["metadata"]["provider"] == "peer"
    assert [first["metadata"]["provider_record_id"], second["metadata"]["provider_record_id"]] == [
        "20",
        "57",
    ]
    assert [c["component"] for c in first["components"]] == ["H1", "H2", "V"]
    assert len(first["provider_series"]) == 6
    assert {s["operation"] for s in first["processing"]} == {"baseline", "filter"}


def test_import_raw_body(client: TestClient, peer_zip: bytes) -> None:
    response = client.post(
        "/import/peer", content=peer_zip, headers={"content-type": "application/zip"}
    )
    assert response.status_code == 200 and response.json()["count"] == 2


def test_import_warnings(client: TestClient, peer_zip: bytes) -> None:
    body = client.post("/import/peer", files=files(without(peer_zip, "RSN57_"))).json()
    assert body["count"] == 1
    assert body["warnings"] == ["RSN 57 is in _SearchResults.csv but has no files"]


@pytest.mark.parametrize(
    ("path", "status", "code"),
    [
        ("/import/tadas", 400, "unsupported_parameter"),
        ("/import/nope", 404, "provider_not_found"),
    ],
)
def test_import_needs_an_import_provider(
    client: TestClient, peer_zip: bytes, path: str, status: int, code: str
) -> None:
    response = client.post(path, files=files(peer_zip))
    assert response.status_code == status and response.json()["code"] == code


def test_bad_zip_is_import_invalid(client: TestClient) -> None:
    response = client.post("/import/peer", files=files(b"this is not a zip"))
    assert response.status_code == 400
    body = response.json()
    assert body["code"] == "import_invalid" and body["provider"] == "peer"
    assert "not a readable ZIP" in body["detail"]
    empty = client.post("/import/peer", content=b"", headers={"content-type": "application/zip"})
    assert empty.status_code == 400 and empty.json()["code"] == "import_invalid"


def test_changed_layout_is_provider_changed(client: TestClient, peer_zip: bytes) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(peer_zip)) as src, zipfile.ZipFile(buffer, "w") as dst:
        for name in src.namelist():
            body = src.read(name)
            if name == "_SearchResults.csv":
                body = body.replace(b", Vs30 (m/sec),", b", VS30,")
            dst.writestr(name, body)
    response = client.post("/import/peer", files=files(buffer.getvalue()))
    assert response.status_code == 502
    assert response.json()["code"] == "provider_changed"
    assert "import_small.zip" in response.json()["detail"]


def test_oversize_upload_is_413(
    client: TestClient, peer_zip: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SEISGATE_MAX_UPLOAD_BYTES", str(len(peer_zip) // 2))
    response = client.post("/import/peer", files=files(peer_zip))
    assert response.status_code == 413 and response.json()["code"] == "payload_too_large"


# -- POST /process with a PEER ZIP ------------------------------------------------------------


def test_process_from_zip_by_rsn(client: TestClient, peer_zip: bytes) -> None:
    response = client.post(
        "/process",
        files=files(peer_zip),
        data={"record_id": "57", "request": json.dumps({"outputs": ["record", "peaks"]})},
    )
    assert response.status_code == 200
    body = response.json()
    record = body["record"]
    assert record["metadata"]["provider"] == "upload"
    assert record["metadata"]["raw"]["original_provider"] == "peer"
    assert record["metadata"]["provider_record_id"] == "57"
    assert [p["component"] for p in body["peaks"]["components"]] == ["H1", "H2", "V"]


def test_process_from_zip_refuses_a_second_filter(client: TestClient, peer_zip: bytes) -> None:
    request = {"operations": ["filter:bandpass,0.1,25"], "outputs": ["peaks"]}
    response = client.post(
        "/process", files=files(peer_zip), data={"record_id": "20", "request": json.dumps(request)}
    )
    assert response.status_code == 400 and response.json()["code"] == "already_processed"


@pytest.mark.parametrize(
    ("record_id", "status", "code"),
    [(None, 400, "processing_error"), ("999", 404, "record_not_found")],
)
def test_process_from_zip_needs_a_known_rsn(
    client: TestClient, peer_zip: bytes, record_id: str | None, status: int, code: str
) -> None:
    data = {"record_id": record_id} if record_id else {}
    response = client.post("/process", files=files(peer_zip), data=data)
    assert response.status_code == status and response.json()["code"] == code


# -- POST /select with uploaded records -------------------------------------------------------


def select_request(**changes: object) -> str:
    return json.dumps({"target": TARGET, "tp": 1.0, "providers": [], **changes})


def test_select_with_the_zip_alone(client: TestClient, peer_zip: bytes) -> None:
    response = client.post(
        "/select",
        data={"request": select_request()},
        files={"uploaded_records": ("records.zip", peer_zip, "application/zip")},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "insufficient set"
    assert [(s["provider"], s["record_id"]) for s in body["selected"]] == [
        ("peer", "20"),
        ("peer", "57"),
    ]
    for chosen in body["selected"]:
        assert chosen["final_factor"] > 0 and chosen["within_bounds"]
        assert chosen["final_factor"] == pytest.approx(
            chosen["individual_factor"] * body["common_factor"]
        )
    assert body["provider_calls"] == {}
    assert any("2 uploaded records, no provider calls, no fetch budget" in n for n in body["notes"])


def test_select_download_at2_with_uploaded_records(client: TestClient, peer_zip: bytes) -> None:
    response = client.post(
        "/select",
        data={"request": select_request(download="at2")},
        files={"uploaded_records": ("records.zip", peer_zip, "application/zip")},
    )
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        names = sorted(archive.namelist())
        manifest = json.loads(archive.read("manifest.json"))
        scaled = from_at2(archive.read("peer_20_H1.AT2"))
    assert "peer_57_V.AT2" in names
    assert [r["record_id"] for r in manifest["records"]] == ["20", "57"]
    assert scaled.components[0].npts == 1203


def test_select_refuses_an_import_provider_as_live_provider(client: TestClient) -> None:
    response = client.post("/select", json=json.loads(select_request(providers=["peer"])))
    assert response.status_code == 400
    assert "import provider" in response.json()["detail"]
    nothing = client.post("/select", json=json.loads(select_request()))
    assert nothing.status_code == 400
    assert "at least one provider or uploaded records" in nothing.json()["detail"]


def test_select_multipart_needs_a_request_part(client: TestClient, peer_zip: bytes) -> None:
    response = client.post(
        "/select", files={"uploaded_records": ("records.zip", peer_zip, "application/zip")}
    )
    assert response.status_code == 400 and response.json()["code"] == "processing_error"


# -- CLI ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("fmt", ["json", "at2", "csv"])
def test_cli_import(tmp_path: Path, fmt: str) -> None:
    result = runner.invoke(
        cli, ["import", "peer", str(ZIP_PATH), "--out", str(tmp_path), "--format", fmt]
    )
    assert result.exit_code == 0, result.output
    assert "imported 2 records" in result.output
    written = sorted(p.name for p in tmp_path.iterdir())
    if fmt == "at2":
        assert len(written) == 6 and "peer_57_V.AT2" in written
    else:
        assert written == [f"peer_20.{fmt}", f"peer_57.{fmt}"]
    if fmt == "json":
        record = from_json((tmp_path / "peer_20.json").read_bytes())
        assert record.metadata.provider == "peer" and len(record.provider_series) == 6


def test_cli_import_refuses_a_live_provider(tmp_path: Path) -> None:
    result = runner.invoke(cli, ["import", "tadas", str(ZIP_PATH), "--out", str(tmp_path)])
    assert result.exit_code == 2 and "not an import provider" in result.output


def test_cli_select_with_records(tmp_path: Path) -> None:
    out = tmp_path / "selection.json"
    result = runner.invoke(
        cli,
        ["select", "--records", str(ZIP_PATH), "--sds", "0.5", "--sd1", "0.2", "--tp", "1.0",
         "--json", str(out)],
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    assert "status: insufficient set (2 of 11)" in result.output
    selected = json.loads(out.read_text(encoding="utf-8"))["selected"]
    assert [s["record_id"] for s in selected] == ["20", "57"]
