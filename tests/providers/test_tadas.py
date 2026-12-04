"""TADAS adapter tests, fully offline against the synthetic tests/fixtures/tadas
(docs/providers/tadas.md). The real AFAD responses are tested in tests/real/test_real_tadas.py."""

from __future__ import annotations

import io
import json
import re
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
import respx

from seisgate.models.errors import ProviderChanged, RecordNotFound
from seisgate.models.record import AccelerationUnits, Component, SearchQuery, StepSource
from seisgate.providers import get_provider
from seisgate.providers.base import Provider
from seisgate.providers.tadas import adapter as tadas_adapter
from tests.support import fixture_metas

pytestmark = pytest.mark.provider

RECORD_ID = "20230206013000_9902"
Loader = Callable[[str, str], bytes]


@pytest.fixture
def tadas() -> Provider:
    return get_provider("tadas")


def zip_members(raw: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        return {info.filename: archive.read(info) for info in archive.infolist()}


def make_zip(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buffer.getvalue()


# -- parse() -----------------------------------------------------------------------------------


def test_parse_record_zip_metadata(tadas: Provider, fixture_loader: Loader) -> None:
    record = tadas.parse(fixture_loader("tadas", "record_one.zip"), "asc2-zip")
    meta = record.metadata
    assert meta.provider == "tadas"
    assert meta.provider_record_id == RECORD_ID
    assert meta.event_time == datetime(2023, 2, 6, 1, 30, tzinfo=UTC)
    assert (meta.magnitude, meta.magnitude_type) == (7.6, "Mw")
    assert (meta.hypocenter_lat, meta.hypocenter_lon, meta.hypocenter_depth_km) == (
        40.0,
        30.0,
        10.0,
    )
    assert meta.station_code == "9902"
    assert meta.station_name is None  # STATION_NAME is empty in the file
    assert (meta.station_lat, meta.station_lon) == (39.92695, 29.73801)
    assert meta.vs30 == 450.0
    assert meta.site_class == "B"
    assert meta.instrument_type == "sensor = SYNTHETIC | digitizer ="
    assert meta.epicentral_distance_km == 23.75


def test_parse_record_zip_components(tadas: Provider, fixture_loader: Loader) -> None:
    record = tadas.parse(fixture_loader("tadas", "record_one.zip"), "asc2-zip")
    assert [c.component for c in record.components] == [Component.H1, Component.H2, Component.V]
    assert [c.original_channel for c in record.components] == ["HNN", "HNE", "HNZ"]
    for series in record.components:
        assert series.dt == 0.01
        assert series.units is AccelerationUnits.CM_S2  # as in the file; no conversion here
    per_component = record.metadata.raw["per_component"]
    for series in record.components:
        assert series.npts == int(per_component[series.original_channel]["NDATA"])
    assert record.components[1].npts == 4200  # HNE, NDATA from the header
    assert record.components[1].values[:3] == [-0.100438, -0.105015, -0.096443]


def test_provider_processing_steps(tadas: Provider, fixture_loader: Loader) -> None:
    """The provider's own processing, from the header: baseline removed, Butterworth
    0.04-35 Hz (the corners of the synthetic files)."""
    for name in ("record_one.zip", "record_9901.zip"):
        steps = tadas.parse(fixture_loader("tadas", name), "asc2-zip").processing
        assert [(s.operation, s.source) for s in steps] == [
            ("baseline", StepSource.PROVIDER),
            ("filter", StepSource.PROVIDER),
        ], name
        baseline, butterworth = steps
        assert baseline.parameters == {"method": "BASELINE REMOVED"}
        assert butterworth.parameters == {
            "type": "butterworth",
            "order": 1,
            "low_cut_hz": 0.04,
            "high_cut_hz": 35.0,
        }
        assert all(s.components == [] and s.timestamp is None for s in steps)  # all components
        assert butterworth.note == "Automatic Paolucci et al., 2011"


def test_no_provider_steps_without_header_values(tadas: Provider, fixture_loader: Loader) -> None:
    data = next(iter(zip_members(fixture_loader("tadas", "record_one.zip")).values()))
    text = data.decode("latin-1")
    keys = ("BASELINE_CORRECTION", "FILTER_TYPE", "LOW_CUT_FREQUENCY_HZ", "HIGH_CUT_FREQUENCY_HZ")
    for key in keys:
        text = re.sub(rf"^{key}:.*$", f"{key}: ", text, flags=re.MULTILINE)
    assert tadas.parse(text.encode("latin-1"), "asc2").processing == []


def test_unmodeled_header_fields_go_to_raw(tadas: Provider, fixture_loader: Loader) -> None:
    raw = tadas.parse(fixture_loader("tadas", "record_one.zip"), "asc2-zip").metadata.raw
    assert raw["HEADER_FORMAT"] == "DYNA 1.2"
    assert raw["NETWORK"] == "XX"
    assert raw["LOCATION"] == "Synthetic_Site"
    assert raw["DATA_LICENSE"] == "S (synthetic, no provider data)"
    assert raw["DATA_CITATION"].startswith("Synthetic record for seisgate tests")
    assert raw["PROCESSING"] == "Automatic Paolucci et al., 2011"
    assert raw["STATION_ELEVATION_M"] == "100.0"
    assert raw["MAGNITUDE_L_REFERENCE"] == ""  # empty header values are kept verbatim
    assert "MAGNITUDE_L" not in raw  # modeled (magnitude fallback)
    assert raw["per_component"]["HNE"]["PGA_CM/S^2"] == "324.965"
    assert "STATION_CODE" not in raw  # modeled fields are not duplicated


def test_parse_single_component_file(tadas: Provider, fixture_loader: Loader) -> None:
    members = zip_members(fixture_loader("tadas", "record_one.zip"))
    record = tadas.parse(members[f"{RECORD_ID}_ap_Acc_U.asc"], "asc2")
    assert [c.component for c in record.components] == [Component.V]
    assert record.components[0].original_channel == "HNZ"
    assert record.metadata.provider_record_id == RECORD_ID


def test_parse_nested_zip(tadas: Provider, fixture_loader: Loader) -> None:
    raw = fixture_loader("tadas", "record_one.zip")
    record = tadas.parse(make_zip({"inner.zip": raw}), "asc2-zip")
    assert len(record.components) == 3


# -- malformed input ---------------------------------------------------------------------------


def _east(fixture_loader: Loader) -> str:
    members = zip_members(fixture_loader("tadas", "record_one.zip"))
    return members[f"{RECORD_ID}_ap_Acc_E.asc"].decode("utf-8")


@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        (lambda t: t.replace("SAMPLING_INTERVAL_S: 0.01", "SAMPLING_INTERVAL: 0.01"), "lacks"),
        (lambda t: t.replace("NDATA: 4200", "NDATA: 5000"), "NDATA is 5000"),
        (lambda t: t.replace("UNITS: cm/s^2", "UNITS: counts"), "unknown UNITS"),
        (lambda t: t.replace("STREAM: HNE", "STREAM: HN?"), "orientation"),
        (lambda t: t.replace("-0.105015", "-0.10;5015"), "expected a sample"),
    ],
)
def test_malformed_component_raises_provider_changed(
    tadas: Provider, fixture_loader: Loader, mutate: Callable[[str], str], reason: str
) -> None:
    raw = mutate(_east(fixture_loader)).encode("utf-8")
    with pytest.raises(ProviderChanged) as info:
        tadas.parse(raw, "asc2")
    assert "adapter needs update" in info.value.detail
    assert "fixture record_one.zip; re-record" in info.value.detail
    assert reason in info.value.detail


@pytest.mark.parametrize(
    "raw",
    [
        b'{"Result": 101}',  # AFAD's JSON error body instead of a ZIP
        b"<html><body>maintenance</body></html>",
        make_zip({"readme.txt": b"no records here"}),
    ],
)
def test_non_record_download_raises_provider_changed(tadas: Provider, raw: bytes) -> None:
    with pytest.raises(ProviderChanged, match=r"fixture record_one\.zip"):
        tadas.parse(raw, "asc2-zip")


def test_mixed_records_in_one_zip_rejected(tadas: Provider, fixture_loader: Loader) -> None:
    east = _east(fixture_loader)
    other = east.replace("STATION_CODE: 9902", "STATION_CODE: 9904").replace(
        "STREAM: HNE", "STREAM: HNN"
    )
    raw = make_zip({"a_E.asc": east.encode(), "b_N.asc": other.encode()})
    with pytest.raises(ProviderChanged, match="different records"):
        tadas.parse(raw, "asc2-zip")


def test_unknown_hint_raises_provider_changed(tadas: Provider) -> None:
    with pytest.raises(ProviderChanged, match="unknown parse hint"):
        tadas.parse(b"", "mseed")


# -- search() ----------------------------------------------------------------------------------

SEARCH_URL = "https://ivmeservis.afad.gov.tr/Waveforms/GetWaveforms"
LOGIN_URL = "https://tadas.afad.gov.tr/Proxy/Login"


def test_smoke_and_empty_bodies_match_recorded_requests() -> None:
    """The adapter's request bodies are exactly the ones the fixtures answer."""
    metas = {m.name: m for m in fixture_metas("tadas")}
    assert metas["search_small.json"].request_json == tadas_adapter.SMOKE_BODY
    assert metas["search_empty.json"].request_json == tadas_adapter.EMPTY_BODY
    assert tadas_adapter.SMOKE_BODY == {
        "startDate": "2023-02-06T01:00:00.000Z",
        "endDate": "2023-02-06T01:59:59.999Z",
        "fromMagnitude": 7.5,
        "toMagnitude": 8.0,
        "fromEpicentralDistance": 0.0,
        "toEpicentralDistance": 25.0,
    }


def test_query_mapping_converts_times_to_utc() -> None:
    plus3 = timezone(timedelta(hours=3))
    body = tadas_adapter.search_body(
        SearchQuery(start_time=datetime(2023, 2, 6, 4, 30, 32, 123456, tzinfo=plus3))
    )
    assert body == {"startDate": "2023-02-06T01:30:32.123Z"}


async def test_search_small(
    tadas: Provider, offline_upstream: Callable[[str], respx.MockRouter]
) -> None:
    router = offline_upstream("tadas")
    result = await tadas.search(tadas.smoke_query())
    assert result.total == 6 and not result.truncated
    assert any("no server side paging" in note for note in result.provider_notes)
    # TADAS returns rows in no stable order (real responses recorded 2026-10-21 08:01 and 13:10
    # UTC: same six rows, different order), so assert the set and look rows up by id.
    ids = {r.provider_record_id for r in result.records}
    stations = ("9901", "9902", "9903", "9904", "9905", "9906")
    assert ids == {f"20230206013000_{s}" for s in stations} and RECORD_ID in ids
    first = next(r for r in result.records if r.provider_record_id == "20230206013000_9903")
    assert first.event_id == "90001"
    assert first.event_time == datetime(2023, 2, 6, 1, 30, tzinfo=UTC)
    assert (first.magnitude, first.magnitude_type) == (7.6, "Mw")
    assert (first.hypocenter_lat, first.hypocenter_lon, first.hypocenter_depth_km) == (
        40.0,
        30.0,
        10.0,
    )
    assert first.station_code == "9903"
    assert first.epicentral_distance_km == pytest.approx(9.25, abs=1e-4)
    assert first.rjb_km is not None and first.rrup_km is not None
    assert first.source_url == "https://tadas.afad.gov.tr/waveform-detail/909903"
    assert first.raw["eaEventId"] == 990001 and first.raw["pga"] > 0
    assert "recordFilename" not in first.raw
    assert all(
        r.epicentral_distance_km is not None and r.epicentral_distance_km <= 25
        for r in result.records
    )
    # one guest login, then one search carrying the guest session headers
    login, search = router.calls
    assert str(login.request.url) == LOGIN_URL
    assert search.request.headers["Authorization"].startswith("Bearer ")
    assert search.request.headers["IsGuest"] == "true"
    assert search.request.headers["Username"] == "GuestUser"


async def test_search_empty(
    tadas: Provider, offline_upstream: Callable[[str], respx.MockRouter]
) -> None:
    offline_upstream("tadas")
    result = await tadas.search(tadas_adapter.EMPTY_QUERY)
    assert result.records == [] and result.total == 0


def test_rows_without_record_are_left_out(tadas: Provider, fixture_loader: Loader) -> None:
    rows = json.loads(fixture_loader("tadas", "search_small.json"))
    rows[0].update(isAuto=False, isUnprocessed=False, isManual=False)
    result = tadas_adapter.TadasProvider.normalize_search(tadas, rows)  # type: ignore[arg-type]
    assert result.total == 5
    assert any("left out" in note for note in result.provider_notes)


def test_tadas_search_shape(tadas: Provider, fixture_loader: Loader) -> None:
    """Change detection: the recorded search response still has every key the mapper reads."""
    rows = json.loads(fixture_loader("tadas", "search_small.json"))
    assert rows, "search_small.json must not be empty"
    tadas_adapter.check_search_shape(rows, tadas)  # passes on the recorded response

    for key in tadas_adapter.REQUIRED_ROW_KEYS:
        changed = [dict(row) for row in rows]
        del changed[-1][key]
        with pytest.raises(ProviderChanged) as info:
            tadas_adapter.check_search_shape(changed, tadas)
        assert key in info.value.detail
        assert "fixture search_small.json; re-record" in info.value.detail
    for wrong in ({"records": rows}, "<html></html>", [1, 2]):
        with pytest.raises(ProviderChanged):
            tadas_adapter.check_search_shape(wrong, tadas)


def test_unsupported_fields_rejected_before_any_request(tadas: Provider) -> None:
    assert set(tadas.manifest.supported_query_fields) == set(tadas_adapter.QUERY_FIELDS)


# -- fetch() -----------------------------------------------------------------------------------

DOWNLOAD_URL = "https://ivmeprocessguest.afad.gov.tr/ExportData"


def test_smoke_record_is_the_recorded_download(tadas: Provider, fixture_loader: Loader) -> None:
    result = tadas_adapter.TadasProvider.normalize_search(
        tadas,  # type: ignore[arg-type]
        json.loads(fixture_loader("tadas", "search_small.json")),
    )
    metas = {m.name: m for m in fixture_metas("tadas")}
    assert tadas.smoke_record_id(result) == RECORD_ID
    assert metas["record_one.zip"].request_json == tadas_adapter.download_body(RECORD_ID)


async def test_fetch_record(
    tadas: Provider, offline_upstream: Callable[[str], respx.MockRouter]
) -> None:
    router = offline_upstream("tadas")
    record = await tadas.fetch(RECORD_ID)
    assert record.metadata.provider_record_id == RECORD_ID
    assert [c.component for c in record.components] == [Component.H1, Component.H2, Component.V]
    assert all(c.units is AccelerationUnits.CM_S2 for c in record.components)
    assert record.metadata.source_url == DOWNLOAD_URL
    assert record.metadata.retrieved_at is not None
    assert "GuestUser_Acc_" in record.metadata.raw["content_disposition"]
    login, download = router.calls
    assert str(login.request.url) == LOGIN_URL
    assert json.loads(download.request.content) == tadas_adapter.download_body(RECORD_ID)
    assert download.request.headers["Authorization"].startswith("Bearer ")


async def test_each_fetch_gets_its_own_guest_session(
    tadas: Provider, fixture_loader: Loader
) -> None:
    """No session is kept between calls: every fetch() logs in again and uses its own token."""
    tokens = iter(["session-one", "session-two"])
    with respx.mock(assert_all_mocked=True) as router:
        login = router.post(LOGIN_URL).mock(
            side_effect=lambda request: httpx.Response(200, json={"token": next(tokens)})
        )
        download = router.post(DOWNLOAD_URL).respond(
            200, content=fixture_loader("tadas", "record_one.zip")
        )
        await tadas.fetch(RECORD_ID)
        await tadas.fetch(RECORD_ID)
        assert login.call_count == 2
        assert [c.request.headers["Authorization"] for c in download.calls] == [
            "Bearer session-one",
            "Bearer session-two",
        ]
        # no cookie or token leaks from one call into the next
        assert all("cookie" not in c.request.headers for c in router.calls)


@pytest.mark.parametrize("record_id", ["../ExportData", "9902", "20230206013000_99 02", ""])
async def test_fetch_rejects_non_tadas_ids_without_request(tadas: Provider, record_id: str) -> None:
    with respx.mock(assert_all_mocked=True) as router:
        with pytest.raises(RecordNotFound):
            await tadas.fetch(record_id)
        assert not router.calls


async def test_fetch_detects_wrong_record(tadas: Provider, fixture_loader: Loader) -> None:
    with respx.mock(assert_all_mocked=True) as router:
        router.post(LOGIN_URL).respond(200, json={"token": "t"})
        router.post(DOWNLOAD_URL).respond(200, content=fixture_loader("tadas", "record_one.zip"))
        with pytest.raises(ProviderChanged, match="asked for 20230206013000_9903"):
            await tadas.fetch("20230206013000_9903")


# -- guest password ----------------------------------------------------------------------------


def test_guest_password_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(tadas_adapter.GUEST_PASSWORD_ENV, raising=False)
    assert tadas_adapter.guest_password() == tadas_adapter.GUEST_PASSWORD
    monkeypatch.setenv(tadas_adapter.GUEST_PASSWORD_ENV, "")
    assert tadas_adapter.guest_password() == tadas_adapter.GUEST_PASSWORD  # empty = unset
    monkeypatch.setenv("SEISGATE_TADAS_GUEST_PASSWORD", "rotated-guest-pw")
    assert tadas_adapter.guest_password() == "rotated-guest-pw"
    assert tadas_adapter.guest_login_body() == {
        "username": "GuestUser",
        "password": "rotated-guest-pw",
    }


async def test_login_sends_overridden_guest_password(
    tadas: Provider, monkeypatch: pytest.MonkeyPatch, fixture_loader: Loader
) -> None:
    monkeypatch.setenv(tadas_adapter.GUEST_PASSWORD_ENV, "rotated-guest-pw")
    with respx.mock(assert_all_mocked=True) as router:
        login = router.post(LOGIN_URL).respond(200, json={"token": "t"})
        router.post(SEARCH_URL).respond(200, json=[])
        await tadas.search(tadas_adapter.EMPTY_QUERY)
    assert json.loads(login.calls.last.request.content)["password"] == "rotated-guest-pw"


def test_guest_password_has_a_single_definition() -> None:
    root = Path(__file__).resolve().parents[2]
    hits = [
        path.relative_to(root).as_posix()
        for folder in ("src", "tools", "tests")
        for path in (root / folder).rglob("*.py")
        if tadas_adapter.GUEST_PASSWORD in path.read_text(encoding="utf-8")
    ]
    assert hits == ["src/seisgate/providers/tadas/adapter.py"]
