"""ESM adapter tests, offline against the synthetic tests/fixtures/esm (docs/providers/esm.md).

The DYNA tests read record_one.zip: the layout of a live eventdata download (P2b.2) with invented
values. The real responses are tested in tests/real/test_real_esm.py.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from seisgate.models.errors import ProviderAuthRequired, ProviderChanged
from seisgate.models.record import AccelerationUnits, Component, StepSource
from seisgate.providers import get_provider
from seisgate.providers.base import Credentials, Provider

pytestmark = pytest.mark.provider

Loader = Callable[[str, str], bytes]
RECORD_ID = "SYN-20230206_0000001.XX.9901..HN.MP"
HNE_MEMBER = "XX.9901..HNE.D.SYN-20230206_0000001.ACC.MP.ASC"


@pytest.fixture
def esm() -> Provider:
    return get_provider("esm")


def record_zip(fixture_loader: Loader) -> bytes:
    return fixture_loader("esm", "record_one.zip")


def dyna_text(fixture_loader: Loader) -> str:
    """The HNE component file of the synthetic download."""
    with zipfile.ZipFile(io.BytesIO(record_zip(fixture_loader))) as archive:
        return archive.read(HNE_MEMBER).decode("utf-8")


def make_zip(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buffer.getvalue()


# -- manifest and auth scope -------------------------------------------------------------------


def test_manifest(esm: Provider) -> None:
    manifest = esm.manifest
    assert manifest.auth == "user_credentials_or_token"
    assert manifest.auth_required_for == ["fetch"]
    assert any("1000 data" in line for line in manifest.known_limits)
    assert {f.split(":")[0] for f in manifest.formats} == {
        "dyna_1.2_ascii",
        "asdf",
        "miniseed",
        "sac",
    }


def test_fetch_requires_credentials_but_search_does_not(esm: Provider) -> None:
    esm.check_credentials(None, "search")  # open
    with pytest.raises(ProviderAuthRequired):
        esm.check_credentials(None, "fetch")
    with pytest.raises(ProviderAuthRequired):
        esm.check_credentials(Credentials(username="me@example.org"), "fetch")
    esm.check_credentials(
        Credentials(username="me@example.org", password="pw"),  # type: ignore[arg-type]
        "fetch",
    )


# -- parse() -----------------------------------------------------------------------------------


def test_parse_dyna_component(esm: Provider, fixture_loader: Loader) -> None:
    record = esm.parse(dyna_text(fixture_loader).encode("utf-8"), "dyna")
    meta = record.metadata
    assert meta.provider == "esm"
    assert meta.provider_record_id == RECORD_ID
    assert meta.event_id == "SYN-20230206_0000001"
    assert meta.event_time == datetime(2023, 2, 6, 1, 30, 3, tzinfo=UTC)
    assert (meta.magnitude, meta.magnitude_type) == (7.6, "Mw")
    assert (meta.hypocenter_lat, meta.hypocenter_lon, meta.hypocenter_depth_km) == (
        40.01,
        30.02,
        9.5,
    )
    # ESM writes the unknown station name as the literal text "None"
    assert (meta.station_code, meta.station_name) == ("9901", None)
    assert (meta.station_lat, meta.station_lon) == (40.10563, 30.05019)
    assert meta.vs30 == 360.0 and meta.site_class == "B"
    assert meta.raw["SITE_CLASSIFICATION_EC8"] == "B (inferred from topography)"
    assert meta.instrument_type == "D"  # INSTRUMENT is empty, INSTRUMENT_ANALOG/DIGITAL is D
    assert meta.epicentral_distance_km == 11.9
    [series] = record.components
    assert series.component is Component.H2 and series.original_channel == "HNE"
    assert series.dt == 0.005 and series.npts == 16000
    assert series.units is AccelerationUnits.CM_S2  # as in the file; no conversion here
    assert max(abs(v) for v in series.values) == pytest.approx(410.093325)


def test_processing_fields_kept_for_p4(esm: Provider, fixture_loader: Loader) -> None:
    """The filter parameters of the header, under the keys P4 reads (docs/providers/esm.md)."""
    raw = esm.parse(record_zip(fixture_loader), "zip").metadata.raw
    assert raw["processing"] == {
        "baseline_correction": "BASELINE REMOVED",
        "filter_type": "BUTTERWORTH",
        "filter_order": "2",
        "low_cut_frequency_hz": "0.050",
        "high_cut_frequency_hz": "38.000",
        "processing": "manual (Paolucci et al., 2011)",
        "data_type": "ACCELERATION",
        "late_normal_triggered": "NT",
    }
    for stream in ("HNN", "HNE", "HNZ"):
        per = raw["per_component"][stream]
        assert (per["FILTER_TYPE"], per["LOW_CUT_FREQUENCY_HZ"], per["HIGH_CUT_FREQUENCY_HZ"]) == (
            "BUTTERWORTH",
            "0.050",
            "38.000",
        )
        assert per["BASELINE_CORRECTION"] == "BASELINE REMOVED"
    assert raw["per_component"]["HNE"]["PGA_CM/S^2"] == "410.093325"
    assert raw["DATA_LICENSE"] == "S (synthetic, no provider data)"
    assert "STATION_CODE" not in raw and "FILTER_TYPE" not in raw


def test_provider_processing_steps(esm: Provider, fixture_loader: Loader) -> None:
    """ESM's manual processing, from the DYNA header: baseline removed, Butterworth order 2,
    0.05-38 Hz, the same on all three components."""
    steps = esm.parse(record_zip(fixture_loader), "zip").processing
    assert [(s.operation, s.source) for s in steps] == [
        ("baseline", StepSource.PROVIDER),
        ("filter", StepSource.PROVIDER),
    ]
    baseline, butterworth = steps
    assert baseline.parameters == {"method": "BASELINE REMOVED"}
    assert butterworth.parameters == {
        "type": "butterworth",
        "order": 2,
        "low_cut_hz": 0.05,
        "high_cut_hz": 38.0,
    }
    assert all(s.components == [] and s.timestamp is None for s in steps)
    assert butterworth.note == "manual (Paolucci et al., 2011)"


def test_provider_steps_per_component_when_files_differ(
    esm: Provider, fixture_loader: Loader
) -> None:
    text = dyna_text(fixture_loader)
    other = text.replace("STREAM: HNE", "STREAM: HNN").replace(
        "LOW_CUT_FREQUENCY_HZ: 0.050", "LOW_CUT_FREQUENCY_HZ: 0.070"
    )
    steps = esm.parse(make_zip({"e.asc": text.encode(), "n.asc": other.encode()}), "zip").processing
    filters = [s for s in steps if s.operation == "filter"]
    assert sorted((s.components[0], s.parameters["low_cut_hz"]) for s in filters) == [
        (Component.H1, 0.07),
        (Component.H2, 0.05),
    ]
    [baseline] = [s for s in steps if s.operation == "baseline"]
    assert baseline.components == []


def test_joined_header_line_is_split(esm: Provider, fixture_loader: Loader) -> None:
    """Live files carry "DATABASE_VERSION: HEADER_FORMAT: DYNA 1.2" on one line."""
    text = dyna_text(fixture_loader)
    assert "DATABASE_VERSION: HEADER_FORMAT: DYNA 1.2\n" in text
    raw = esm.parse(text.encode("utf-8"), "dyna").metadata.raw
    assert raw["DATABASE_VERSION"] == "" and raw["HEADER_FORMAT"] == "DYNA 1.2"
    joined = "DATABASE_VERSION: HEADER_FORMAT:"
    split = text.replace(joined, "DATABASE_VERSION: 3.0\nHEADER_FORMAT:")
    raw = esm.parse(split.encode("utf-8"), "dyna").metadata.raw
    assert raw["DATABASE_VERSION"] == "3.0" and raw["HEADER_FORMAT"] == "DYNA 1.2"


@pytest.mark.parametrize(
    ("stream", "component"),
    [("HNN", Component.H1), ("HN1", Component.H1), ("HNE", Component.H2), ("HN2", Component.H2),
     ("HNZ", Component.V), ("HN3", Component.V)],
)  # fmt: skip
def test_orientation_mapping(
    esm: Provider, fixture_loader: Loader, stream: str, component: Component
) -> None:
    raw = dyna_text(fixture_loader).replace("STREAM: HNE", f"STREAM: {stream}").encode()
    [series] = esm.parse(raw, "dyna").components
    assert series.component is component and series.original_channel == stream


def test_parse_zip_merges_three_components(esm: Provider, fixture_loader: Loader) -> None:
    record = esm.parse(record_zip(fixture_loader), "zip")
    assert [c.component for c in record.components] == [Component.H1, Component.H2, Component.V]
    assert [c.original_channel for c in record.components] == ["HNN", "HNE", "HNZ"]
    assert {c.npts for c in record.components} == {16000}
    assert record.metadata.provider_record_id == RECORD_ID
    assert set(record.metadata.raw["per_component"]) == {"HNN", "HNE", "HNZ"}


# -- malformed input ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        (lambda t: t.replace("EVENT_ID: SYN-20230206_0000001", "EVENT_ID:"), "lacks EVENT_ID"),
        (lambda t: t.replace("NDATA: 16000", "NDATA: 15999"), "NDATA is 15999"),
        (lambda t: t.replace("UNITS: cm/s^2", "UNITS: cm/s"), "not an acceleration unit"),
        (lambda t: t.replace("HEADER_FORMAT: DYNA 1.2", "HEADER_FORMAT: DYNA 2.0"), "DYNA 2.0"),
        (lambda t: t.replace("STREAM: HNE", "STREAM: HNX"), "orientation"),
        (lambda t: t + "not-a-number\n", "expected a sample"),
    ],
)
def test_malformed_dyna_raises_provider_changed(
    esm: Provider, fixture_loader: Loader, mutate: Callable[[str], str], reason: str
) -> None:
    with pytest.raises(ProviderChanged) as info:
        esm.parse(mutate(dyna_text(fixture_loader)).encode("utf-8"), "dyna")
    assert "adapter needs update" in info.value.detail
    assert "fixture record_one.zip; re-record" in info.value.detail
    assert reason in info.value.detail


@pytest.mark.parametrize(
    "raw",
    [b"Error 401: Unauthorized", b"<html></html>", make_zip({"readme.txt": b"nothing"})],
)
def test_non_zip_download_raises_provider_changed(esm: Provider, raw: bytes) -> None:
    with pytest.raises(ProviderChanged, match=r"fixture record_one\.zip"):
        esm.parse(raw, "zip")


def test_mixed_records_in_zip_rejected(esm: Provider, fixture_loader: Loader) -> None:
    text = dyna_text(fixture_loader)
    other = text.replace("STATION_CODE: 9901", "STATION_CODE: 9906").replace("HNE", "HNN")
    with pytest.raises(ProviderChanged, match="different records"):
        esm.parse(make_zip({"a.asc": text.encode(), "b.asc": other.encode()}), "zip")
