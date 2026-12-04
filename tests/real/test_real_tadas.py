"""TADAS adapter against the real AFAD responses (private folder, docs/providers/tadas.md).

The real-number versions of the tests in tests/providers/test_tadas.py, plus the checks that make a
fresh recording show what changed: run these first after re-recording."""

from __future__ import annotations

import io
import json
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import pytest
import respx

from seisgate.models.record import AccelerationUnits, Component, Record, StepSource
from seisgate.providers import get_provider
from seisgate.providers.base import Provider
from seisgate.providers.tadas import adapter as tadas_adapter
from tests.support import (
    FIXTURES_ROOT,
    fixture_metas,
    load_real_fixture,
    mount_fixtures,
    needs_real_fixtures,
    real_root,
)
from tests.test_fixture_data import contents

pytestmark = [pytest.mark.provider, needs_real_fixtures]

RECORD_ID = "20230206011732_4632"


@pytest.fixture
def tadas() -> Provider:
    return get_provider("tadas")


@pytest.fixture
def record(tadas: Provider) -> Record:
    return tadas.parse(load_real_fixture("tadas", "record_one.zip"), "asc2-zip")


def test_real_responses_still_have_the_recorded_shape(tadas: Provider) -> None:
    rows = json.loads(load_real_fixture("tadas", "search_small.json"))
    assert rows
    tadas_adapter.check_search_shape(rows, tadas)
    login = json.loads(load_real_fixture("tadas", "guest_login.json"))
    assert login["token"] == "REDACTED"
    for meta in fixture_metas("tadas", real_root()):
        if meta.parse_hint:
            parsed = tadas.parse(meta.body(), meta.parse_hint)
            assert len(parsed.components) == 3, meta.name


async def test_real_search_and_fetch_replay(tadas: Provider) -> None:
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        mount_fixtures(router, "tadas", real_root())
        result = await tadas.search(tadas.smoke_query())
        assert tadas.smoke_record_id(result) == RECORD_ID
        fetched = await tadas.fetch(RECORD_ID)
        empty = await tadas.search(tadas_adapter.EMPTY_QUERY)
    assert fetched.metadata.provider_record_id == RECORD_ID
    assert empty.records == [] and empty.total == 0
    assert result.total == 6 and not result.truncated
    ids = {r.provider_record_id for r in result.records}
    stations = ("4615", "4616", "4629", "4630", "4632", "NAR")
    assert ids == {f"20230206011732_{s}" for s in stations}
    row = next(r for r in result.records if r.provider_record_id == "20230206011732_4616")
    assert row.event_id == "17966"
    assert row.event_time == datetime(2023, 2, 6, 1, 17, 32, tzinfo=UTC)
    assert (row.magnitude, row.magnitude_type) == (7.7, "Mw")
    assert (row.hypocenter_lat, row.hypocenter_lon, row.hypocenter_depth_km) == (
        37.288,
        37.043,
        8.6,
    )
    assert row.station_code == "4616"
    assert row.epicentral_distance_km == pytest.approx(20.5418, abs=1e-4)
    assert row.rjb_km is not None and row.rrup_km is not None
    assert row.source_url == "https://tadas.afad.gov.tr/waveform-detail/327907"
    assert row.raw["eaEventId"] == 543428 and row.raw["pga"] > 0
    assert all(
        r.epicentral_distance_km is not None and r.epicentral_distance_km <= 25
        for r in result.records
    )


def test_real_requests_are_the_adapters() -> None:
    metas = {m.name: m for m in fixture_metas("tadas", real_root())}
    assert metas["search_small.json"].request_json == tadas_adapter.SMOKE_BODY
    assert metas["search_empty.json"].request_json == tadas_adapter.EMPTY_BODY
    assert metas["record_one.zip"].request_json == tadas_adapter.download_body(RECORD_ID)


def test_real_record_metadata(record: Record) -> None:
    meta = record.metadata
    assert meta.provider == "tadas"
    assert meta.provider_record_id == RECORD_ID
    assert meta.event_time == datetime(2023, 2, 6, 1, 17, 32, tzinfo=UTC)
    assert (meta.magnitude, meta.magnitude_type) == (7.7, "Mw")
    assert (meta.hypocenter_lat, meta.hypocenter_lon, meta.hypocenter_depth_km) == (
        37.288,
        37.043,
        8.6,
    )
    assert meta.station_code == "4632"
    assert meta.station_name is None  # STATION_NAME is empty in the file
    assert (meta.station_lat, meta.station_lon) == (37.256028, 36.773694)
    assert meta.vs30 == 428.0
    assert meta.site_class == "B"
    assert meta.instrument_type == "sensor = ACEBOX/SARA | digitizer ="
    assert meta.epicentral_distance_km == 24.09


def test_real_record_components(record: Record) -> None:
    assert [c.component for c in record.components] == [Component.H1, Component.H2, Component.V]
    assert [c.original_channel for c in record.components] == ["HNN", "HNE", "HNZ"]
    per_component = record.metadata.raw["per_component"]
    for series in record.components:
        assert series.dt == 0.01
        assert series.units is AccelerationUnits.CM_S2
        assert series.npts == int(per_component[series.original_channel]["NDATA"])
    assert record.components[1].npts == 4331  # HNE, NDATA from the header
    assert record.components[1].values[:3] == [0.0, -2.694683, -5.382827]


@pytest.mark.parametrize("name", ["record_one.zip", "record_4615.zip"])
def test_real_provider_processing_steps(tadas: Provider, name: str) -> None:
    """AFAD's own processing, from the header: baseline removed, Butterworth 0.025-40 Hz."""
    steps = tadas.parse(load_real_fixture("tadas", name), "asc2-zip").processing
    assert [(s.operation, s.source) for s in steps] == [
        ("baseline", StepSource.PROVIDER),
        ("filter", StepSource.PROVIDER),
    ]
    baseline, butterworth = steps
    assert baseline.parameters == {"method": "BASELINE REMOVED"}
    assert butterworth.parameters == {
        "type": "butterworth",
        "order": 1,
        "low_cut_hz": 0.025,
        "high_cut_hz": 40.0,
    }
    assert all(s.components == [] and s.timestamp is None for s in steps)
    assert butterworth.note == "Automatic Paolucci et al., 2011"


def test_real_unmodeled_header_fields(record: Record) -> None:
    raw = record.metadata.raw
    assert raw["HEADER_FORMAT"] == "DYNA 1.2"
    assert raw["NETWORK"] == "TK"
    assert raw["LOCATION"] == "Pazarck_Kahramanmaras_Turkiye"
    assert raw["DATA_LICENSE"] == "U (unknown license)"
    assert raw["DATA_CITATION"].startswith("Turkish Accelerometric Archive")
    assert raw["PROCESSING"] == "Automatic Paolucci et al., 2011"
    assert raw["STATION_ELEVATION_M"] == "507.0"
    assert raw["MAGNITUDE_L_REFERENCE"] == ""
    assert raw["per_component"]["HNE"]["PGA_CM/S^2"] == "304.100"


def test_synthetic_zip_has_the_real_layout() -> None:
    """Member names, header keys and their order, line counts and sample format."""
    from tests.support import load_fixture

    for real_name, synthetic_name in (
        ("record_one.zip", "record_one.zip"),
        ("record_4615.zip", "record_9901.zip"),
    ):
        real = zipfile.ZipFile(io.BytesIO(load_real_fixture("tadas", real_name)))
        synthetic = zipfile.ZipFile(io.BytesIO(load_fixture("tadas", synthetic_name)))
        pairs = list(zip(real.infolist(), synthetic.infolist(), strict=True))
        for a, b in pairs:
            assert a.filename.split("_", 2)[2] == b.filename.split("_", 2)[2]
            real_lines = real.read(a).decode().split("\n")
            lines = synthetic.read(b).decode().split("\n")
            real_keys = [x.partition(":")[0] for x in real_lines if ":" in x]
            assert real_keys == [x.partition(":")[0] for x in lines if ":" in x]
            count = len(real_keys)
            shared = set(real_lines[count:-1]) & set(lines[count:-1])
            assert len(shared) < 0.2 * len(lines)  # chance hits of short numbers only
            assert all(len(x.partition(".")[2]) == 6 for x in lines[count:-1])


def test_repository_fixtures_are_what_the_generator_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools import make_tadas_synthetic_fixtures as generator

    monkeypatch.setattr(generator, "OUT", tmp_path)
    assert generator.main() == 0
    written = sorted(p.name for p in tmp_path.iterdir())
    assert "record_9901.zip" in written and "search_small.json" in written
    for name in written:
        made, kept = contents(tmp_path / name), contents(FIXTURES_ROOT / "tadas" / name)
        assert list(made) == list(kept), name
        for member in list(made)[1:] if name.endswith(".zip") else made:  # not the ZIP bytes
            assert made[member] == kept[member], f"{name} {member}"
