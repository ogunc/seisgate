from datetime import UTC, datetime, timedelta, timezone

import numpy as np
import pytest
from pydantic import ValidationError

from seisgate.models.errors import (
    ProviderAuthFailed,
    ProviderAuthRequired,
    ProviderChanged,
    ProviderError,
    ProviderNotFound,
    ProviderRateLimited,
    ProviderUnavailable,
    RecordNotFound,
    SeisgateError,
    UnsupportedParameter,
)
from seisgate.models.record import (
    AccelerationUnits,
    Component,
    ProcessingStep,
    Record,
    RecordMetadata,
    SearchQuery,
    SearchResult,
    StepSource,
    TimeSeries,
)


def make_record() -> Record:
    meta = RecordMetadata(
        provider="dummy",
        provider_record_id="R1",
        event_id="E1",
        event_time=datetime(2023, 2, 6, 1, 17, 34, tzinfo=UTC),
        magnitude=7.8,
        magnitude_type="Mw",
        hypocenter_lat=37.2,
        hypocenter_lon=37.0,
        hypocenter_depth_km=8.6,
        station_code="4614",
        station_lat=37.5,
        station_lon=36.9,
        vs30=450.0,
        site_class="ZC",
        epicentral_distance_km=31.2,
        raw={"extra": [1, 2]},
    )
    comps = [
        TimeSeries(
            dt=0.01,
            values=[0.0, 1.5, -2.0],
            units=AccelerationUnits.CM_S2,
            component=c,
            original_channel=ch,
        )
        for c, ch in [(Component.H1, "N"), (Component.H2, "E"), (Component.V, "U")]
    ]
    return Record(metadata=meta, components=comps)


def test_record_json_round_trip() -> None:
    record = make_record()
    restored = Record.model_validate_json(record.model_dump_json())
    assert restored == record
    assert restored.component(Component.V) is not None
    assert restored.components[0].npts == 3


def test_naive_datetimes_become_utc() -> None:
    meta = RecordMetadata(provider="p", provider_record_id="x", event_time=datetime(2020, 1, 1, 3))
    assert meta.event_time is not None and meta.event_time.tzinfo == UTC
    plus3 = timezone(timedelta(hours=3))
    meta = RecordMetadata(
        provider="p", provider_record_id="x", event_time=datetime(2020, 1, 1, 3, tzinfo=plus3)
    )
    assert meta.event_time == datetime(2020, 1, 1, 0, tzinfo=UTC)


def test_duplicate_components_rejected() -> None:
    ts = TimeSeries(dt=0.01, values=[0.0], units="g", component="H1")
    with pytest.raises(ValidationError):
        Record(metadata=RecordMetadata(provider="p", provider_record_id="x"), components=[ts, ts])


def test_numpy_helpers() -> None:
    ts = TimeSeries.from_numpy(
        np.array([1.0, 2.0]), dt=0.005, units=AccelerationUnits.G, component=Component.V
    )
    assert ts.values == [1.0, 2.0]
    assert isinstance(ts.values[0], float)
    np.testing.assert_array_equal(ts.to_numpy(), [1.0, 2.0])
    assert ts.duration == pytest.approx(0.005)


def test_search_query_round_trip_and_set_fields() -> None:
    q = SearchQuery(min_magnitude=5.0, max_magnitude=7.0, station_code="ANK")
    assert SearchQuery.model_validate_json(q.model_dump_json()) == q
    assert q.set_fields() == {"min_magnitude", "max_magnitude", "station_code"}
    assert SearchQuery().set_fields() == set()


def test_search_query_rejects_unknown_fields_and_bad_ranges() -> None:
    with pytest.raises(ValidationError):
        SearchQuery(magnitude=5)  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        SearchQuery(min_magnitude=7, max_magnitude=5)


def test_search_result_round_trip() -> None:
    result = SearchResult(records=[make_record().metadata], total=1, provider_notes=["note"])
    assert SearchResult.model_validate_json(result.model_dump_json()) == result
    assert result.truncated is False


@pytest.mark.parametrize(
    ("exc", "status"),
    [
        (SeisgateError(), 500),
        (ProviderError("p"), 502),
        (ProviderAuthRequired("p"), 401),
        (ProviderAuthFailed("p"), 401),
        (ProviderRateLimited("p", retry_after=30), 429),
        (ProviderUnavailable("p"), 502),
        (ProviderChanged("p", "search.json"), 502),
        (RecordNotFound("p", "R1"), 404),
        (UnsupportedParameter("p", ["vs30"]), 400),
        (ProviderNotFound("nope"), 404),
    ],
)
def test_error_status_mapping(exc: SeisgateError, status: int) -> None:
    assert exc.status_code == status
    body = exc.to_dict()
    assert body["error"] == type(exc).__name__
    assert set(body) == {
        "code", "message", "error", "provider", "detail", "retry_after", "user_action",
    }  # fmt: skip


def test_error_details() -> None:
    changed = ProviderChanged("tadas", "search_page1.json")
    assert "adapter needs update" in changed.detail
    assert "fixture search_page1.json; re-record" in changed.detail
    limited = ProviderRateLimited("esm", retry_after=12.0)
    assert limited.to_dict()["retry_after"] == 12.0
    assert limited.to_dict()["provider"] == "esm"
    assert issubclass(ProviderChanged, ProviderError)


def test_record_processing_defaults_empty_and_round_trips() -> None:
    record = make_record()
    assert record.processing == []
    step = ProcessingStep(
        operation="filter",
        parameters={"type": "butterworth", "low_cut_hz": 0.025, "high_cut_hz": 40.0},
        source=StepSource.SEISGATE,
        library="scipy",
        library_version="1.0",
        timestamp=datetime(2026, 1, 1, 12, 0),
        components=[Component.H1],
        note="test",
    )
    assert step.timestamp is not None and step.timestamp.tzinfo is UTC
    processed = record.model_copy(update={"processing": [step]})
    again = Record.model_validate_json(processed.model_dump_json())
    assert again.processing == [step]
    assert again.processing[0].source is StepSource.SEISGATE
