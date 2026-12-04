"""Rational resampling (docs/processing.md#resample)."""

from __future__ import annotations

import numpy as np
import pytest

from seisgate.models.errors import ProcessingError
from seisgate.models.record import Component, Record, RecordMetadata, StepSource, TimeSeries, Units
from seisgate.processing.resample import factors, resample


def band_limited(dt: float, seconds: float, top_hz: float) -> TimeSeries:
    """Three tones up to `top_hz` under a Gaussian envelope (zero at both ends)."""
    t = np.arange(int(seconds / dt)) * dt
    envelope = np.exp(-(((t - seconds / 2) / (seconds / 8)) ** 2))
    values = envelope * (
        np.sin(2 * np.pi * 1.1 * t)
        + 0.5 * np.sin(2 * np.pi * 4.3 * t)
        + 0.3 * np.sin(2 * np.pi * top_hz * t)
    )
    return TimeSeries.from_numpy(values, dt=dt, units=Units.CM_S2, component=Component.H1)


def pga(ts: TimeSeries) -> float:
    return float(np.max(np.abs(ts.to_numpy())))


@pytest.mark.parametrize(
    ("dt", "dt_new", "expected"),
    [(0.005, 0.01, (1, 2)), (0.01, 0.005, (2, 1)), (0.01, 0.02, (1, 2)), (0.02, 0.005, (4, 1)),
     (0.01, 0.0125, (4, 5)), (0.005, 0.005, (1, 1))],
)  # fmt: skip
def test_factors(dt: float, dt_new: float, expected: tuple[int, int]) -> None:
    assert factors(dt, dt_new) == expected


@pytest.mark.parametrize("dt_new", [0.01 * np.pi, 0.0100001, 0.0, -0.01])
def test_irrational_or_invalid_ratio_rejected(dt_new: float) -> None:
    with pytest.raises(ProcessingError):
        factors(0.01, dt_new)


def test_downsample_2_to_1_keeps_pga() -> None:
    """200 Hz to 100 Hz; the top tone (13 Hz) is well below the new Nyquist (50 Hz)."""
    original = band_limited(0.005, 80.0, 13.0)
    down = resample(original, 0.01)
    assert down.dt == 0.01 and down.npts == original.npts // 2
    assert abs(pga(down) / pga(original) - 1) < 0.005


def test_upsample_and_back_returns_original() -> None:
    original = band_limited(0.01, 60.0, 9.7)
    back = resample(resample(original, 0.005), 0.01)
    assert back.npts == original.npts
    error = np.max(np.abs(back.to_numpy() - original.to_numpy())) / pga(original)
    assert error < 1e-6, f"relative error {error:.2e}"


def test_record_step_and_purity() -> None:
    meta = RecordMetadata(provider="test", provider_record_id="R")
    record = Record(metadata=meta, components=[band_limited(0.005, 10.0, 13.0)])
    before = record.model_dump()
    out = resample(record, 0.01)
    assert record.model_dump() == before
    step = out.processing[-1]
    assert (step.operation, step.source, step.library) == ("resample", StepSource.SEISGATE, "scipy")
    assert (step.parameters["dt_from"], step.parameters["dt_to"]) == (0.005, 0.01)
    assert (step.parameters["up"], step.parameters["down"]) == (1, 2)
    assert step.parameters["anti_alias_filter"]["taps"] == 129
    assert step.parameters["anti_alias_filter"]["window"] == ["kaiser", 12.0]
    assert out.components[0].dt == 0.01
