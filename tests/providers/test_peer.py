"""PEER import provider: the time series ZIP parser (docs/providers/peer.md).

The repository fixture import_small.zip is synthetic (PEER data is not redistributed): real file
names and layouts, invented values, made by tools/make_peer_synthetic_fixture.py. The last test
runs against a real PEER download when SEISGATE_PEER_SAMPLE_ZIP points at one (local only).
"""

from __future__ import annotations

import io
import math
import os
import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest

from seisgate.models.errors import AlreadyProcessed, ImportInvalid, ProviderChanged
from seisgate.models.record import Component, Quantity, Record, StepSource, Units
from seisgate.processing.filter import butterworth
from seisgate.processing.units import convert
from seisgate.providers import get_provider
from seisgate.providers.peer.adapter import PeerProvider, import_zip
from tests.support import fixture_metas, load_fixture

FIXTURE = "import_small.zip"
CSV = "_SearchResults.csv"
SAMPLE_ENV = "SEISGATE_PEER_SAMPLE_ZIP"
PEER_DT = {0.001, 0.002, 0.0025, 0.004, 0.005, 0.01, 0.02, 0.025}


@pytest.fixture
def raw() -> bytes:
    return load_fixture("peer", FIXTURE)


@pytest.fixture
def peer() -> PeerProvider:
    provider = get_provider("peer")
    assert isinstance(provider, PeerProvider)
    return provider


def rezip(raw: bytes, change: Callable[[dict[str, bytes]], None]) -> bytes:
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    change(members)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, body in members.items():
            archive.writestr(name, body)
    return buffer.getvalue()


def test_fixture_is_marked_synthetic() -> None:
    [meta] = [m for m in fixture_metas("peer") if m.name == FIXTURE]
    assert meta.data == "synthetic"
    assert meta.extra["reason"] == "provider data is not redistributed"
    assert meta.parse_hint == "zip" and not meta.replay


def test_import_records_components_and_series(raw: bytes) -> None:
    result = import_zip(raw)
    assert result.warnings == []
    assert [r.metadata.provider_record_id for r in result.records] == ["20", "57"]
    first, second = result.records
    for record, npts, dt in ((first, 1203, 0.005), (second, 1001, 0.01)):
        assert [c.component for c in record.components] == [Component.H1, Component.H2, Component.V]
        for ts in record.components:
            assert (ts.npts, ts.dt, ts.units) == (npts, dt, Units.G)
        series = record.provider_series
        assert [(s.component, s.units) for s in series] == [
            (c, u) for c in Component for u in (Units.CM_S, Units.CM)
        ]
        assert {s.units.quantity for s in series} == {Quantity.VELOCITY, Quantity.DISPLACEMENT}
        assert all(s.npts == npts and s.dt == dt for s in series)
    assert [c.original_channel for c in first.components] == ["44", "314", "UP"]
    assert [c.original_channel for c in second.components] == ["21", "291", "DWN"]


def test_import_metadata(raw: bytes) -> None:
    meta = import_zip(raw).records[0].metadata
    assert meta.provider == "peer"
    assert meta.event_id == "Synthetic Event-01"
    assert meta.station_name == "Synthetic Station A"
    assert (meta.magnitude, meta.vs30, meta.rjb_km, meta.rrup_km) == (6.6, 360.0, 12.5, 14.25)
    raw_meta = meta.raw
    assert raw_meta["rsn"] == 20 and raw_meta["year"] == "2001"
    assert raw_meta["earthquake_name"] == "Synthetic Event-01"
    assert raw_meta["event_date"] == "3/4/2001"
    assert raw_meta["mechanism"] == "strike slip"
    assert raw_meta["lowest_usable_frequency_hz"] == 0.25
    assert raw_meta["imported_from"] == "peer_zip"
    assert raw_meta["files"]["H1"] == [
        "RSN20_NCALIF.FH_H-FRN044.AT2",
        "RSN20_NCALIF.FH_H-FRN044.VT2",
        "RSN20_NCALIF.FH_H-FRN044.DT2",
    ]
    header = raw_meta["at2_headers"]["V"]
    assert header["title"] == "PEER NGA STRONG MOTION DATABASE RECORD"
    assert header["units_line"] == "ACCELERATION TIME SERIES IN UNITS OF G"
    assert header["npts_line"] == "NPTS=   1203, DT=   .0050 SEC,"
    assert raw_meta["peer_csv"]["Record Sequence Number"] == "20"
    assert raw_meta["peer_csv"]["Tp-Pulse Period (sec)"] is None  # '-' in the CSV
    assert "NGA-West2" in raw_meta["peer_report"]


def test_provider_steps_record_peer_processing(raw: bytes) -> None:
    record = import_zip(raw).records[1]
    steps = {s.operation: s for s in record.processing}
    assert set(steps) == {"baseline", "filter"}
    assert all(s.source is StepSource.PROVIDER for s in steps.values())
    assert steps["filter"].parameters["lowest_usable_frequency_hz"] == 0.1
    assert steps["filter"].note == (
        "processed by PEER, filter corners per record in flatfile; lowest usable frequency = 0.1 Hz"
    )


def test_double_processing_guard_and_series_dropped(raw: bytes) -> None:
    record = import_zip(raw).records[0]
    with pytest.raises(AlreadyProcessed):
        butterworth(record, "bandpass", (0.1, 25.0))
    converted = convert(record, Units.CM_S2)
    assert converted.provider_series == []  # they describe the record before the operation
    assert record.provider_series  # the input is not mutated


def test_parse_hints(peer: PeerProvider, raw: bytes) -> None:
    record = peer.parse(raw, "zip")
    assert record.metadata.provider_record_id == "20"
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        at2 = archive.read("RSN57_SFERN_ORRDWN.AT2")
    one = peer.parse(at2, "at2")
    assert one.metadata.provider == "peer"
    assert [(c.component, c.original_channel, c.npts) for c in one.components] == [
        (Component.H1, "DWN", 1001)
    ]
    with pytest.raises(ValueError, match="unknown parse hint"):
        peer.parse(raw, "csv")


def test_warnings_for_rows_without_files_and_files_without_rows(raw: bytes) -> None:
    def drop_rsn57_add_stray(members: dict[str, bytes]) -> None:
        for name in [n for n in members if n.startswith("RSN57_")]:
            del members[name]
        members["RSN999_EXTRA.AT2"] = members["RSN20_NCALIF.FH_H-FRN044.AT2"]

    result = import_zip(rezip(raw, drop_rsn57_add_stray))
    assert [r.metadata.provider_record_id for r in result.records] == ["20"]
    assert result.warnings == [
        "RSN 57 is in _SearchResults.csv but has no files",
        "AT2 files without a _SearchResults.csv row: ['RSN999_EXTRA.AT2']",
    ]


def test_missing_component_file_is_a_warning(raw: bytes) -> None:
    result = import_zip(rezip(raw, lambda m: m.pop("RSN20_NCALIF.FH_H-FRN-UP.AT2")))
    first = result.records[0]
    assert [c.component for c in first.components] == [Component.H1, Component.H2]
    assert result.warnings == [
        "RSN 20: files missing from the ZIP: ['RSN20_NCALIF.FH_H-FRN-UP.AT2']"
    ]


@pytest.mark.parametrize(
    ("column", "renamed"),
    [
        ("Vs30 (m/sec)", "Vs30"),
        ("Record Sequence Number", "RSN"),
        ("Horizontal-1 Acc. Filename", "H1 File"),
    ],
)
def test_csv_losing_a_required_column_is_a_provider_change(
    raw: bytes, column: str, renamed: str
) -> None:
    def rename(members: dict[str, bytes]) -> None:
        # in the metadata header row only (the search criteria repeat some names)
        members[CSV] = members[CSV].replace(f", {column},".encode(), f", {renamed},".encode())

    with pytest.raises(ProviderChanged) as info:
        import_zip(rezip(raw, rename))
    assert info.value.fixture == FIXTURE
    assert column in info.value.detail


def test_csv_losing_the_metadata_section_is_a_provider_change(raw: bytes) -> None:
    def retitle(members: dict[str, bytes]) -> None:
        members[CSV] = members[CSV].replace(b"Summary of Metadata", b"Selected Records")

    with pytest.raises(ProviderChanged, match="no '-- Summary of Metadata"):
        import_zip(rezip(raw, retitle))


def test_at2_losing_the_npts_dt_line_is_a_provider_change(raw: bytes) -> None:
    name = "RSN20_NCALIF.FH_H-FRN314.AT2"

    def drop_npts_line(members: dict[str, bytes]) -> None:
        lines = members[name].split(b"\r\n")
        members[name] = b"\r\n".join(lines[:3] + lines[4:])

    with pytest.raises(ProviderChanged) as info:
        import_zip(rezip(raw, drop_npts_line))
    assert info.value.fixture == FIXTURE
    assert name in info.value.detail and "NPTS" in info.value.detail


@pytest.mark.parametrize(
    ("body", "match"),
    [
        (b"not a zip", "not a readable ZIP"),
        (None, "no _SearchResults.csv"),
        (b"", "no AT2 files"),
    ],
)
def test_archives_that_are_not_peer_zips(raw: bytes, body: bytes | None, match: str) -> None:
    if body == b"not a zip":
        archive = body
    elif body is None:
        archive = rezip(raw, lambda m: m.pop(CSV))
    else:
        archive = rezip(raw, lambda m: [m.pop(n) for n in list(m) if n.endswith(".AT2")])
    with pytest.raises(ImportInvalid, match=match):
        import_zip(archive)


@pytest.mark.skipif(
    not os.environ.get(SAMPLE_ENV) or not Path(os.environ[SAMPLE_ENV]).is_file(),
    reason=f"local only: set {SAMPLE_ENV} to a real PEER NGA-West2 time series ZIP",
)
def test_real_peer_download(peer: PeerProvider) -> None:
    """A real download (never in the repository): every CSV row imports with three
    components, plausible values and PEER's usual time steps."""
    raw = Path(os.environ[SAMPLE_ENV]).read_bytes()
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        names = archive.namelist()
    result = import_zip(raw)
    assert result.warnings == []
    assert len(result.records) == sum(n.endswith(".AT2") for n in names) // 3
    for record in result.records:
        Record.model_validate_json(record.model_dump_json())
        assert len(record.components) == 3
        assert len(record.provider_series) == 6
        for ts in record.components:
            assert ts.units is Units.G and ts.dt in PEER_DT and ts.npts > 100
            assert all(math.isfinite(v) for v in ts.values)
            assert 0 < max(abs(v) for v in ts.values) < 3
        meta = record.metadata
        assert meta.magnitude and meta.vs30 and meta.rrup_km is not None
        assert meta.raw["lowest_usable_frequency_hz"] > 0
