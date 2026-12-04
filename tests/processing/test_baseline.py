"""Baseline correction and the double processing guard (docs/processing.md#baseline)."""

from __future__ import annotations

from collections.abc import Callable

import numpy as np
import pytest

from seisgate.models.errors import AlreadyProcessed, ProcessingError
from seisgate.models.record import Component, Record, StepSource, TimeSeries, Units
from seisgate.processing.baseline import detrend_linear, detrend_polynomial, remove_mean
from seisgate.providers import get_provider

Loader = Callable[[str, str], bytes]
DT = 0.01
T = np.arange(4000) * DT


@pytest.fixture
def tadas_record(fixture_loader: Loader) -> Record:
    return get_provider("tadas").parse(fixture_loader("tadas", "record_one.zip"), "asc2-zip")


def series(values: np.ndarray) -> TimeSeries:
    return TimeSeries.from_numpy(values, dt=DT, units=Units.CM_S2, component=Component.H1)


def slope(values: np.ndarray) -> float:
    return float(np.polyfit(T, values, 1)[0])


def test_remove_mean_recovers_zero_mean() -> None:
    signal = np.sin(2 * np.pi * 1.3 * T) + 7.25
    out = remove_mean(series(signal)).to_numpy()
    assert abs(out.mean()) < 1e-10
    np.testing.assert_allclose(out, signal - signal.mean(), atol=1e-12)


def test_detrend_linear_recovers_zero_mean_and_zero_trend() -> None:
    """Offset 3.2 cm/s2 and slope 0.7 cm/s2 per s on a 1.3 Hz sine."""
    signal = np.sin(2 * np.pi * 1.3 * T) + 3.2 + 0.7 * T
    out = detrend_linear(series(signal)).to_numpy()
    assert abs(out.mean()) < 1e-10
    assert abs(slope(out)) < 1e-10
    pure_line = detrend_linear(series(3.2 + 0.7 * T)).to_numpy()
    assert np.max(np.abs(pure_line)) < 1e-10


def test_detrend_polynomial_removes_a_cubic() -> None:
    cubic = 0.5 - 0.2 * T + 0.03 * T**2 - 0.001 * T**3
    out = detrend_polynomial(series(cubic), 3).to_numpy()
    assert np.max(np.abs(out)) < 1e-10
    sine = np.sin(2 * np.pi * 1.3 * T)
    residual = detrend_polynomial(series(sine + cubic), 3).to_numpy()
    assert abs(residual.mean()) < 1e-10 and abs(slope(residual)) < 1e-10


@pytest.mark.parametrize("order", [-1, 11])
def test_order_out_of_range_rejected(order: int) -> None:
    with pytest.raises(ProcessingError, match="order"):
        detrend_polynomial(series(np.ones(10)), order)


def test_input_not_mutated() -> None:
    original = series(np.linspace(1, 2, 50))
    values = list(original.values)
    detrend_linear(original)
    assert original.values == values


def test_guard_refuses_on_provider_baseline(tadas_record: Record) -> None:
    """TADAS already removed the baseline (provider step from the header)."""
    for operation in (remove_mean, detrend_linear):
        with pytest.raises(AlreadyProcessed, match="provider baseline: method=BASELINE REMOVED"):
            operation(tadas_record)
    with pytest.raises(AlreadyProcessed) as info:
        detrend_polynomial(tadas_record, 2)
    assert info.value.status_code == 400 and "force=true" in info.value.detail


def test_guard_passes_with_force(tadas_record: Record) -> None:
    out = detrend_linear(tadas_record, force=True)
    step = out.processing[-1]
    assert (step.operation, step.source) == ("baseline", StepSource.SEISGATE)
    assert step.parameters["method"] == "linear" and step.parameters["force"] is True
    assert "BASELINE REMOVED" in step.parameters["overrides"]
    assert out.processing[:-1] == tadas_record.processing
    for ts in out.components:
        assert abs(ts.to_numpy().mean()) < 1e-9


def test_no_guard_without_provider_step(tadas_record: Record) -> None:
    raw = tadas_record.model_copy(update={"processing": []})
    out = remove_mean(raw)
    assert out.processing[-1].parameters == {"method": "mean", "order": 0}
