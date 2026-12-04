from collections.abc import Callable

import httpx
import pytest
import respx

from seisgate.models.errors import ProviderChanged, RecordNotFound, UnsupportedParameter
from seisgate.models.record import AccelerationUnits, Component, SearchQuery
from seisgate.providers import get_provider
from seisgate.providers.base import HealthStatus

pytestmark = pytest.mark.provider

BASE = "https://dummy.seisgate.invalid"


def test_parse_fixture(fixture_loader: Callable[[str, str], bytes]) -> None:
    record = get_provider("dummy").parse(fixture_loader("dummy", "record_DUMMY-0001.csv"), "csv")
    meta = record.metadata
    assert meta.provider_record_id == "DUMMY-0001"
    assert meta.magnitude == 5.4 and meta.magnitude_type == "Mw"
    assert (
        meta.event_time is not None and meta.event_time.isoformat() == "2026-01-15T03:04:05+00:00"
    )
    assert (meta.station_lat, meta.station_lon) == (39.95, 32.80)
    assert meta.raw == {"network": "XX"}
    assert [c.component for c in record.components] == [Component.H1, Component.H2, Component.V]
    assert [c.original_channel for c in record.components] == ["N", "E", "Z"]
    h1 = record.components[0]
    assert h1.dt == 0.01 and h1.npts == 200 and h1.units is AccelerationUnits.CM_S2


@pytest.mark.parametrize(
    "raw",
    [
        b"# record_id: X\n# dt: 0.01\nfoo,N\n1,2\n",  # renamed time column
        b"# dt: 0.01\n# units: g\ntime,N\n0,1\n",  # record_id header gone
        b"# record_id: X\n# dt: 0.01\n# units: furlongs\ntime,N\n0,1\n",  # unknown units
    ],
)
def test_parse_format_change_names_fixture(raw: bytes) -> None:
    with pytest.raises(ProviderChanged) as info:
        get_provider("dummy").parse(raw, "csv")
    assert "adapter needs update" in info.value.detail
    assert "fixture record_DUMMY-0001.csv; re-record" in info.value.detail


async def test_search_and_fetch_offline(
    offline_upstream: Callable[[str], respx.MockRouter],
) -> None:
    offline_upstream("dummy")
    provider = get_provider("dummy")
    result = await provider.search(SearchQuery(limit=1))
    assert result.total == 1 and not result.truncated
    assert result.records[0].raw == {"epi_dist_km": 6.7}
    record = await provider.fetch(result.records[0].provider_record_id)
    assert record.metadata.source_url == f"{BASE}/records/DUMMY-0001.csv"
    assert record.metadata.retrieved_at is not None
    assert (await provider.healthcheck()).status is HealthStatus.OK


async def test_search_maps_query_parameters() -> None:
    with respx.mock(assert_all_mocked=True) as router:
        route = router.get(f"{BASE}/search").respond(200, json={"count": 0, "records": []})
        await get_provider("dummy").search(
            SearchQuery(
                min_magnitude=5, max_magnitude=6.5, station_code="DMY01", event_id="E", limit=3
            )
        )
    params = dict(route.calls.last.request.url.params)
    assert params == {
        "minmag": "5.0",
        "maxmag": "6.5",
        "station": "DMY01",
        "event": "E",
        "limit": "3",
    }


async def test_search_shape_change_raises_provider_changed() -> None:
    with respx.mock(assert_all_mocked=True) as router:
        router.get(f"{BASE}/search").respond(200, json={"results": []})
        with pytest.raises(ProviderChanged, match=r"search_limit1.json"):
            await get_provider("dummy").search(SearchQuery())


async def test_unsupported_field_never_reaches_upstream() -> None:
    with respx.mock(assert_all_mocked=True) as router:
        with pytest.raises(UnsupportedParameter):
            await get_provider("dummy").search(SearchQuery(min_vs30=300))
        assert not router.calls


@pytest.mark.parametrize("record_id", ["NOPE-9", "../etc/passwd"])
async def test_fetch_missing_record(record_id: str) -> None:
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as router:
        router.get(f"{BASE}/records/NOPE-9.csv").respond(404)
        with pytest.raises(RecordNotFound):
            await get_provider("dummy").fetch(record_id)
        # An id that is not a plain token is refused before any request is made.
        assert router.calls.call_count == (1 if record_id == "NOPE-9" else 0)


async def test_healthcheck_down_when_unreachable() -> None:
    with respx.mock(assert_all_mocked=True) as router:
        router.get(f"{BASE}/status").mock(side_effect=httpx.ConnectError("no route"))
        health = await get_provider("dummy").healthcheck()
    assert health.status is HealthStatus.DOWN
