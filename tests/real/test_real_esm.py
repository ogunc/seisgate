"""ESM adapter against the real ESM responses (private folder, docs/providers/esm.md).

The real-number versions of the tests in tests/providers/test_esm*.py, plus the checks that make a
fresh recording show what changed: run these first after re-recording."""

from __future__ import annotations

import io
import json
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import pytest
import respx

from seisgate.models.record import AccelerationUnits, Component, Record, SearchQuery, StepSource
from seisgate.providers import get_provider
from seisgate.providers.base import Credentials, HealthStatus, Provider
from seisgate.providers.esm import adapter as esm_adapter
from tests.support import (
    FIXTURES_ROOT,
    fixture_metas,
    load_fixture,
    load_real_fixture,
    mount_fixtures,
    needs_real_fixtures,
    real_root,
)
from tests.test_fixture_data import contents
from tools import record_esm_fixtures as recorder

pytestmark = [pytest.mark.provider, needs_real_fixtures]

RECORD_ID = "INT-20230206_0000008.TK.4615..HN.MP"
HNE_MEMBER = "TK.4615..HNE.D.INT-20230206_0000008.ACC.MP.ASC"


@pytest.fixture
def esm() -> Provider:
    return get_provider("esm")


@pytest.fixture
def record(esm: Provider) -> Record:
    return esm.parse(load_real_fixture("esm", "record_one.zip"), "zip")


def hne_text() -> str:
    with zipfile.ZipFile(io.BytesIO(load_real_fixture("esm", "record_one.zip"))) as archive:
        return archive.read(HNE_MEMBER).decode("utf-8")


def test_real_responses_still_have_the_recorded_shape(esm: Provider) -> None:
    for name in ("flatfile_small.csv", "flatfile_station.csv"):
        text = load_real_fixture("esm", name).decode("utf-8")
        esm_adapter.check_flatfile_shape(esm_adapter.read_flatfile(text), text, esm)
    [event] = esm_adapter.check_event_shape(
        load_real_fixture("esm", "event_small.txt").decode("utf-8"), esm
    )
    assert event["ev_id"] == "INT-20230206_0000008"
    assert event["origin_time"] == "2023-02-06T01:17:35"
    assert event["mag_value"] == "7.7" and event["mag_type_code"] == "mw"
    lines = load_real_fixture("esm", "token_ok.txt").decode("utf-8").splitlines()
    assert lines[0] == esm_adapter.CLEARSIGN_START and lines[1].startswith("Hash: ")
    assert set(json.loads(lines[3])) == {"cn", "mail", "memberof", "valid_until"}
    assert lines[-1] == "-----END PGP SIGNATURE-----"


async def test_real_search_fetch_and_health_replay(esm: Provider) -> None:
    creds = Credentials(username="someone@example.org", password="x-y-z")  # type: ignore[arg-type]
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        mount_fixtures(router, "esm", real_root())
        result = await esm.search(esm.smoke_query())
        assert esm.smoke_record_id(result) == RECORD_ID
        record = await esm.fetch(RECORD_ID, creds)
        health = await esm.healthcheck()
    assert record.metadata.provider_record_id == RECORD_ID
    assert health.status is HealthStatus.OK
    assert result.total == 3 and not result.truncated
    assert [r.provider_record_id for r in result.records] == [
        "INT-20230206_0000008.KO.KHMN..HN.MP",
        "INT-20230206_0000008.TK.4615..HN.MP",
        "INT-20230206_0000008.TK.NAR..HN.MP",
    ]
    row = result.records[1]
    assert row.event_id == "INT-20230206_0000008"
    assert row.event_time == datetime(2023, 2, 6, 1, 17, 35, tzinfo=UTC)
    assert (row.magnitude, row.magnitude_type) == (7.7, "Mw")
    assert (row.station_code, row.vs30, row.site_class) == ("4615", 224.0, "C")
    assert row.epicentral_distance_km == pytest.approx(19.5437, abs=1e-4)
    assert row.rjb_km == 0.0 and row.rrup_km == pytest.approx(4.2103, abs=1e-4)
    assert row.instrument_type == "D"
    assert row.raw["quality_class"] == "BAD"
    assert row.raw["usgs_event_id"] == "us6000jllz"
    assert row.raw["u_hp"] == "0.03" and row.raw["u_lp"] == "40"


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        (recorder.STATION_QUERY, [RECORD_ID]),
        (recorder.VS30_EMPTY_QUERY, []),
        (recorder.BBOX_EMPTY_QUERY, []),
    ],
    ids=["event+station", "vs30-excludes-NAR", "bbox-excludes-epicenter"],
)
async def test_real_verified_filters(
    esm: Provider, query: SearchQuery, expected: list[str]
) -> None:
    """Replays of the live verification requests: each filter changed the server's answer."""
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        mount_fixtures(router, "esm", real_root())
        result = await esm.search(query)
    assert [r.provider_record_id for r in result.records] == expected


def test_real_requests_are_the_adapters() -> None:
    metas = {m.name: m for m in fixture_metas("esm", real_root())}
    recorded = dict(parse_qsl(urlsplit(metas["flatfile_small.csv"].url).query))
    assert recorded == esm_adapter.flatfile_params(esm_adapter.SMOKE_QUERY)
    health = dict(parse_qsl(urlsplit(metas["event_small.txt"].url).query))
    assert health == esm_adapter.HEALTH_PARAMS
    key = esm_adapter.RecordKey.parse(RECORD_ID)
    assert key is not None
    data = dict(parse_qsl(urlsplit(metas["record_one.zip"].url).query))
    assert data == esm_adapter.eventdata_params(key)


def test_real_dyna_component(esm: Provider) -> None:
    record = esm.parse(hne_text().encode("utf-8"), "dyna")
    meta = record.metadata
    assert meta.provider_record_id == RECORD_ID
    assert meta.event_id == "INT-20230206_0000008"
    assert meta.event_time == datetime(2023, 2, 6, 1, 17, 35, tzinfo=UTC)
    assert (meta.magnitude, meta.magnitude_type) == (7.7, "Mw")
    assert (meta.hypocenter_lat, meta.hypocenter_lon, meta.hypocenter_depth_km) == (
        37.2186,
        37.0726,
        9.0,
    )
    assert (meta.station_code, meta.station_name) == ("4615", None)
    assert (meta.station_lat, meta.station_lon) == (37.38676, 37.13803)
    assert meta.vs30 == 224.0 and meta.site_class == "C"
    assert meta.raw["SITE_CLASSIFICATION_EC8"] == "C (inferred from topography)"
    assert meta.instrument_type == "D"
    assert meta.epicentral_distance_km == 19.5
    [series] = record.components
    assert series.component is Component.H2 and series.original_channel == "HNE"
    assert series.dt == 0.005 and series.npts == 16000
    assert series.units is AccelerationUnits.CM_S2
    assert max(abs(v) for v in series.values) == pytest.approx(571.286626)


def test_real_joined_header_line(esm: Provider) -> None:
    text = hne_text()
    assert "DATABASE_VERSION: HEADER_FORMAT: DYNA 1.2\n" in text
    raw = esm.parse(text.encode("utf-8"), "dyna").metadata.raw
    assert raw["DATABASE_VERSION"] == "" and raw["HEADER_FORMAT"] == "DYNA 1.2"


def test_real_three_components_and_processing(record: Record) -> None:
    assert [c.component for c in record.components] == [Component.H1, Component.H2, Component.V]
    assert [c.original_channel for c in record.components] == ["HNN", "HNE", "HNZ"]
    assert {c.npts for c in record.components} == {16000}
    raw = record.metadata.raw
    assert raw["processing"] == {
        "baseline_correction": "BASELINE REMOVED",
        "filter_type": "BUTTERWORTH",
        "filter_order": "2",
        "low_cut_frequency_hz": "0.030",
        "high_cut_frequency_hz": "40.000",
        "processing": "manual (Paolucci et al., 2011)",
        "data_type": "ACCELERATION",
        "late_normal_triggered": "NT",
    }
    for stream in ("HNN", "HNE", "HNZ"):
        per = raw["per_component"][stream]
        assert (per["FILTER_TYPE"], per["LOW_CUT_FREQUENCY_HZ"], per["HIGH_CUT_FREQUENCY_HZ"]) == (
            "BUTTERWORTH",
            "0.030",
            "40.000",
        )
        assert per["BASELINE_CORRECTION"] == "BASELINE REMOVED"
    assert raw["per_component"]["HNE"]["PGA_CM/S^2"] == "571.286626"
    assert raw["DATA_LICENSE"] == "D (network default license)"
    baseline, butterworth = record.processing
    assert (baseline.operation, baseline.source) == ("baseline", StepSource.PROVIDER)
    assert baseline.parameters == {"method": "BASELINE REMOVED"}
    assert butterworth.parameters == {
        "type": "butterworth",
        "order": 2,
        "low_cut_hz": 0.03,
        "high_cut_hz": 40.0,
    }
    assert butterworth.note == "manual (Paolucci et al., 2011)"


def test_synthetic_files_have_the_real_layout() -> None:
    real = zipfile.ZipFile(io.BytesIO(load_real_fixture("esm", "record_one.zip")))
    synthetic = zipfile.ZipFile(io.BytesIO(load_fixture("esm", "record_one.zip")))
    for a, b in zip(real.infolist(), synthetic.infolist(), strict=True):
        assert [len(p) > 0 for p in a.filename.split(".")] == [
            len(p) > 0 for p in b.filename.split(".")
        ]
        real_keys = [x.partition(":")[0] for x in real.read(a).decode().split("\n") if ":" in x]
        lines = synthetic.read(b).decode().split("\n")
        assert real_keys == [x.partition(":")[0] for x in lines if ":" in x]
        assert len(real_keys) == 63
    for name in ("flatfile_small.csv", "flatfile_station.csv", "event_small.txt"):
        real_lines = load_real_fixture("esm", name).decode().splitlines()
        lines = load_fixture("esm", name).decode().splitlines()
        assert lines[0] == real_lines[0] and len(lines) == len(real_lines), name
        assert not set(lines[1:]) & set(real_lines[1:]), name


def test_repository_fixtures_are_what_the_generator_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools import make_esm_synthetic_fixtures as generator

    monkeypatch.setattr(generator, "OUT", tmp_path)
    assert generator.main() == 0
    written = sorted(p.name for p in tmp_path.iterdir())
    assert "record_one.zip" in written and "flatfile_small.csv" in written
    for name in written:
        made, kept = contents(tmp_path / name), contents(FIXTURES_ROOT / "esm" / name)
        assert list(made) == list(kept), name
        for member in list(made)[1:] if name.endswith(".zip") else made:  # not the ZIP bytes
            assert made[member] == kept[member], f"{name} {member}"
