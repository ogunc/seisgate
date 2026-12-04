"""ESM search over the open flatfile service, offline against fixtures in the recorded layout."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone

import pytest
import respx

from seisgate.models.errors import ProviderChanged
from seisgate.models.record import SearchQuery
from seisgate.providers import get_provider
from seisgate.providers.base import Provider
from seisgate.providers.esm import adapter as esm_adapter
from tools import make_esm_synthetic_fixtures as generator
from tools import record_esm_fixtures as recorder

pytestmark = pytest.mark.provider

Loader = Callable[[str, str], bytes]
Upstream = Callable[[str], respx.MockRouter]


@pytest.fixture
def esm() -> Provider:
    return get_provider("esm")


def test_query_mapping() -> None:
    plus3 = timezone(timedelta(hours=3))
    params = esm_adapter.flatfile_params(
        SearchQuery(
            start_time=datetime(2023, 2, 6, 4, 30, tzinfo=plus3),
            min_magnitude=6.0,
            max_distance_km=50.5,
            min_vs30=180.0,
            station_code="9901",
            event_id="SYN-20230206_0000001",
            min_lat=36.0,
            max_lat=38.0,
            min_lon=35.0,
            max_lon=39.0,
        )
    )
    assert params == {
        "starttime": "2023-02-06T01:30:00",  # converted to UTC
        "min-magnitude": "6",
        "max-epicentral-distance": "50.5",
        "min-vs30": "180",
        "station": "9901",
        "eventid": "SYN-20230206_0000001",
        "min-event-latitude": "36",
        "max-event-latitude": "38",
        "min-event-longitude": "35",
        "max-event-longitude": "39",
    }
    assert "contains-string" not in params  # answered HTTP 400 (error_400.json)


def test_manifest_fields_match_mapping(esm: Provider) -> None:
    assert set(esm.manifest.supported_query_fields) == set(esm_adapter.QUERY_FIELDS)


async def test_search_small(esm: Provider, offline_upstream: Upstream) -> None:
    router = offline_upstream("esm")
    result = await esm.search(esm.smoke_query())  # no credentials: search is open
    assert result.total == 3 and not result.truncated
    ids = [r.provider_record_id for r in result.records]
    assert ids == [
        "SYN-20230206_0000001.XX.9904..HN.MP",
        "SYN-20230206_0000001.XX.9901..HN.MP",
        "SYN-20230206_0000001.XX.9906..HN.MP",
    ]
    row = result.records[1]
    assert row.event_id == "SYN-20230206_0000001"
    assert row.event_time == datetime(2023, 2, 6, 1, 30, 3, tzinfo=UTC)
    assert (row.magnitude, row.magnitude_type) == (7.6, "Mw")
    assert (row.station_code, row.vs30, row.site_class) == ("9901", 360.0, "B")
    assert row.epicentral_distance_km == pytest.approx(11.9, abs=1e-4)
    assert row.rjb_km == 5.95 and row.rrup_km == pytest.approx(6.6635, abs=1e-4)
    assert row.instrument_type == "D"
    assert row.raw["quality_class"] == "BAD"
    assert row.raw["usgs_event_id"] == "synthetic0001"
    assert row.raw["u_hp"] == "0.05" and row.raw["u_lp"] == "38"
    assert "station_code" not in row.raw
    notes = " ".join(result.provider_notes)
    assert "applied server side" in notes and "No filter was applied locally" in notes
    assert "max-epicentral-distance=25" in notes
    [call] = router.calls
    assert "authorization" not in call.request.headers


async def test_search_empty_is_204(esm: Provider, offline_upstream: Upstream) -> None:
    offline_upstream("esm")
    result = await esm.search(esm_adapter.EMPTY_QUERY)
    assert result.records == [] and result.total == 0


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        (generator.STATION_QUERY, ["SYN-20230206_0000001.XX.9901..HN.MP"]),
        (recorder.VS30_EMPTY_QUERY, []),
        (recorder.BBOX_EMPTY_QUERY, []),
    ],
    ids=["event+station", "vs30-excludes-NAR", "bbox-excludes-epicenter"],
)
async def test_verified_filters(
    esm: Provider, offline_upstream: Upstream, query: SearchQuery, expected: list[str]
) -> None:
    """The verification requests; the two empty answers are the recorded ones, the station row is
    synthetic (the real replays: tests/real/test_real_esm.py)."""
    offline_upstream("esm")
    result = await esm.search(query)
    assert [r.provider_record_id for r in result.records] == expected


def test_esm_flatfile_shape(esm: Provider, fixture_loader: Loader) -> None:
    """Change detection: the recorded flatfile still has every column the mapper reads."""
    text = fixture_loader("esm", "flatfile_small.csv").decode("utf-8")
    rows = esm_adapter.read_flatfile(text)
    esm_adapter.check_flatfile_shape(rows, text, esm)

    header, *body = text.splitlines()
    for column in esm_adapter.REQUIRED_COLUMNS:
        changed_header = ";".join(c for c in header.split(";") if c != column)
        with pytest.raises(ProviderChanged) as info:
            changed = "\n".join([changed_header, *body])
            esm_adapter.check_flatfile_shape(esm_adapter.read_flatfile(changed), changed, esm)
        assert column in info.value.detail
        assert "fixture flatfile_small.csv; re-record" in info.value.detail
    with pytest.raises(ProviderChanged, match="HTML"):
        esm_adapter.check_flatfile_shape([], "<html></html>", esm)
    comma = text.replace(";", ",")
    with pytest.raises(ProviderChanged):  # separator changed
        esm_adapter.check_flatfile_shape(esm_adapter.read_flatfile(comma), comma, esm)


def test_esm_event_shape(esm: Provider, fixture_loader: Loader) -> None:
    """Change detection for the FDSN event text the healthcheck reads."""
    text = fixture_loader("esm", "event_small.txt").decode("utf-8")
    [event] = esm_adapter.check_event_shape(text, esm)
    assert event["ev_id"] == "SYN-20230206_0000001"
    assert event["origin_time"] == "2023-02-06T01:30:03"
    assert event["mag_value"] == "7.6" and event["mag_type_code"] == "mw"
    for column in esm_adapter.EVENT_COLUMNS:
        changed = text.replace(column, column.upper(), 1)
        with pytest.raises(ProviderChanged) as info:
            esm_adapter.check_event_shape(changed, esm)
        assert "fixture event_small.txt; re-record" in info.value.detail
    with pytest.raises(ProviderChanged):
        esm_adapter.check_event_shape("<html>maintenance</html>", esm)


def test_smoke_query_matches_recorded_fixture() -> None:
    from urllib.parse import parse_qsl, urlsplit

    from tests.support import fixture_metas

    metas = {m.name: m for m in fixture_metas("esm")}
    recorded = dict(parse_qsl(urlsplit(metas["flatfile_small.csv"].url).query))
    assert recorded == esm_adapter.flatfile_params(esm_adapter.SMOKE_QUERY)
    health = dict(parse_qsl(urlsplit(metas["event_small.txt"].url).query))
    assert health == esm_adapter.HEALTH_PARAMS
