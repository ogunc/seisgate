"""Processing routes (docs/processing.md#api) on the dummy provider and uploaded synthetic data."""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Callable

import pytest
import respx
from fastapi.testclient import TestClient
from httpx import Response

from seisgate.models.record import Record, Units
from seisgate.processing.export import from_at2, to_at2, to_json
from seisgate.processing.units import convert
from seisgate.providers import get_provider
from seisgate.settings import get_settings

Loader = Callable[[str, str], bytes]
Upstream = Callable[[str], respx.MockRouter]
FULL_PIPELINE = ["units:to=g", "baseline:linear", "filter:bandpass,0.1,25"]


@pytest.fixture
def tadas_9901(fixture_loader: Loader) -> Record:
    return get_provider("tadas").parse(fixture_loader("tadas", "record_9901.zip"), "asc2-zip")


@pytest.fixture
def h1_at2(tadas_9901: Record) -> str:
    ts = convert(tadas_9901, Units.G).components[0]
    return to_at2(ts, ["PEER NGA STRONG MOTION DATABASE RECORD", "XX 9901, 02/06/2023, HNN"])


def operations(body: dict[str, object]) -> list[tuple[str, str]]:
    steps = body["provenance"]
    assert isinstance(steps, list)
    return [(s["source"], s["operation"]) for s in steps]


def test_full_pipeline_on_provider_record(client: TestClient, offline_upstream: Upstream) -> None:
    offline_upstream("dummy")
    response = client.post(
        "/process/dummy/DUMMY-0001",
        json={
            "operations": FULL_PIPELINE,
            "force": True,
            "outputs": ["record", "peaks", "intensity", "spectrum"],
            "spectrum": {"periods": [0.0, 0.1, 1.0], "damping": 0.05},
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"provenance", "record", "peaks", "intensity", "spectrum"}
    assert operations(body) == [
        ("seisgate", "units"),
        ("seisgate", "baseline"),
        ("seisgate", "filter"),
    ]
    record = Record.model_validate(body["record"])
    assert record.metadata.provider == "dummy"
    assert [s.operation for s in record.processing] == ["units", "baseline", "filter"]
    assert "force" not in record.processing[1].parameters  # dummy has no provider steps
    assert all(c.units is Units.G for c in record.components)
    spectra = body["spectrum"]
    assert len(spectra) == len(record.components)
    assert spectra[0]["periods"] == [0.0, 0.1, 1.0] and spectra[0]["acceleration_units"] == "g"
    assert spectra[0]["psa"][0] == body["peaks"]["components"][0]["pga"]["value"]
    measures = body["intensity"]["components"][0]
    assert set(measures) >= {"pga", "pgv", "pgd", "arias", "d5_75", "d5_95", "cav"}
    assert measures["arias"]["units"] == "m/s"


def test_spectrum_method_and_interpolation(client: TestClient, h1_at2: str) -> None:
    def spectrum(**options: object) -> Response:
        options = {"periods": [0.1, 1.0], **options}
        body = {"at2": h1_at2, "outputs": ["spectrum"], "spectrum": options}
        return client.post("/process", json=body)

    default = spectrum().json()["spectrum"][0]
    assert default["step"]["parameters"]["method"] == "exact"
    assert default["step"]["parameters"]["input_interpolation"] == "bandlimited"
    linear = spectrum(input_interpolation="linear").json()["spectrum"][0]
    assert linear["step"]["parameters"]["input_interpolation"] == "linear"
    assert linear["psa"][0] != default["psa"][0]
    newmark = spectrum(method="newmark").json()["spectrum"][0]
    assert newmark["step"]["parameters"]["method"] == "newmark"
    assert newmark["psa"][0] == pytest.approx(default["psa"][0], rel=0.02)
    refused = spectrum(method="newmark", input_interpolation="linear")
    assert (refused.status_code, refused.json()["code"]) == (400, "processing_error")
    assert spectrum(method="nigam").status_code == 422


def test_uploaded_at2_multipart(client: TestClient, h1_at2: str) -> None:
    request = {
        "operations": ["units:to=cm/s2", "baseline:linear", "filter:bandpass,0.1,25"],
        "force": True,
        "outputs": ["record", "spectrum", "intensity"],
    }
    response = client.post(
        "/process",
        files={"file": ("xx9901_hnn.AT2", h1_at2.encode(), "text/plain")},
        data={"request": json.dumps(request)},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    record = Record.model_validate(body["record"])
    assert record.metadata.provider == "upload"
    assert record.metadata.raw["original_provider"] == "at2"
    assert record.metadata.provider_record_id == "xx9901_hnn"
    assert [op for _, op in operations(body)] == ["units", "baseline", "filter"]
    assert len(body["spectrum"][0]["periods"]) == 110  # default grid
    assert body["spectrum"][0]["acceleration_units"] == "cm/s2"


def test_uploaded_record_json_keeps_provider_steps_and_guard(
    client: TestClient, tadas_9901: Record
) -> None:
    payload = json.loads(to_json(tadas_9901))
    refused = client.post("/process", json={"record": payload, "operations": ["filter:lowpass,20"]})
    assert refused.status_code == 400
    assert refused.json()["error"] == "AlreadyProcessed"
    assert "provider filter" in refused.json()["detail"]
    forced = client.post(
        "/process",
        json={"record": payload, "operations": ["filter:lowpass,20"], "force": True},
    )
    assert forced.status_code == 200, forced.text
    assert operations(forced.json()) == [
        ("provider", "baseline"),
        ("provider", "filter"),
        ("seisgate", "filter"),
    ]


def test_at2_download_is_a_zip_of_three_files(client: TestClient, tadas_9901: Record) -> None:
    response = client.post(
        "/process",
        json={
            "record": json.loads(to_json(tadas_9901)),
            "operations": ["units:g"],
            "outputs": ["at2"],
        },
    )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/zip"
    assert 'filename="upload.zip"' in response.headers["content-disposition"]
    steps = json.loads(response.headers["x-seisgate-provenance"])
    assert steps[-1].startswith("seisgate units:")
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    names = sorted(archive.namelist())
    assert names == ["upload_H1.AT2", "upload_H2.AT2", "upload_V.AT2"]
    back = from_at2(archive.read("upload_V.AT2"))
    assert back.components[0].npts == 12000 and back.components[0].units is Units.G


def test_single_file_and_mixed_outputs(client: TestClient, h1_at2: str, tadas_9901: Record) -> None:
    csv_response = client.post("/process", json={"at2": h1_at2, "outputs": ["csv"]})
    assert csv_response.status_code == 200, csv_response.text
    assert csv_response.headers["content-type"].startswith("text/csv")
    assert csv_response.text.splitlines()[0] == "time_s,H1 (g)"
    one_at2 = client.post("/process", json={"at2": h1_at2, "outputs": ["at2"]})
    assert one_at2.headers["content-type"].startswith("text/plain")
    assert 'filename="upload.AT2"' in one_at2.headers["content-disposition"]
    mixed = client.post(
        "/process",
        json={"record": json.loads(to_json(tadas_9901)), "outputs": ["csv", "peaks"]},
    )
    archive = zipfile.ZipFile(io.BytesIO(mixed.content))
    assert sorted(archive.namelist()) == ["result.json", "upload.csv"]
    assert set(json.loads(archive.read("result.json"))) == {"provenance", "peaks"}


def test_unknown_operation_lists_the_known_ones(client: TestClient, h1_at2: str) -> None:
    response = client.post("/process", json={"at2": h1_at2, "operations": ["smooth:3"]})
    assert response.status_code == 400
    assert response.json()["error"] == "ProcessingError"
    for name in ("units", "baseline", "filter", "resample", "integrate"):
        assert name in response.json()["detail"]


def test_processing_errors_are_400(client: TestClient, h1_at2: str, tadas_9901: Record) -> None:
    corner = client.post(
        "/process", json={"at2": h1_at2, "operations": ["filter:lowpass,80"], "force": True}
    )
    assert corner.status_code == 400 and "Nyquist" in corner.json()["detail"]
    at2_needs_g = client.post(
        "/process", json={"record": json.loads(to_json(tadas_9901)), "outputs": ["at2"]}
    )
    assert at2_needs_g.status_code == 400 and "to g first" in at2_needs_g.json()["detail"]


def test_bad_bodies(client: TestClient, h1_at2: str) -> None:
    assert client.post("/process", json={"outputs": ["record"]}).status_code == 422
    assert client.post("/process", json={"at2": h1_at2, "outputs": ["movie"]}).status_code == 422
    assert (
        client.post(
            "/process", content=b"{nope", headers={"content-type": "application/json"}
        ).status_code
        == 400
    )
    no_file = client.post("/process", files={"other": ("x.txt", b"1")})
    assert no_file.status_code == 400


def test_provider_errors_keep_their_mapping(client: TestClient) -> None:
    with respx.mock(assert_all_mocked=True) as router:
        router.get("https://dummy.seisgate.invalid/records/NOPE.csv").respond(404)
        response = client.post("/process/dummy/NOPE", json={"outputs": ["record"]})
    assert response.status_code == 404 and response.json()["error"] == "RecordNotFound"


def test_upload_limit(client: TestClient, h1_at2: str, monkeypatch: pytest.MonkeyPatch) -> None:
    assert get_settings().max_upload_bytes == 50 * 1024 * 1024
    monkeypatch.setenv("SEISGATE_MAX_UPLOAD_BYTES", "10000")
    response = client.post("/process", json={"at2": h1_at2})
    assert response.status_code == 413
    assert response.json()["error"] == "PayloadTooLarge"
    multipart = client.post("/process", files={"file": ("big.AT2", h1_at2.encode())})
    assert multipart.status_code == 413


def test_openapi_renders(client: TestClient) -> None:
    response = client.get("/openapi.json")
    assert response.status_code == 200
    schema = response.json()
    assert "/process" in schema["paths"] and "/process/{provider}/{record_id}" in schema["paths"]
    content = schema["paths"]["/process"]["post"]["requestBody"]["content"]
    assert {"application/json", "multipart/form-data"} <= set(content)
    for name in ("ProcessRequest", "ProcessResult", "Record", "ResponseSpectrum"):
        assert name in schema["components"]["schemas"]
    assert client.get("/docs").status_code == 200
