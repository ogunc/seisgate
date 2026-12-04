"""Butterworth filter (docs/processing.md#filter)."""

from __future__ import annotations

from collections.abc import Callable

import numpy as np
import pytest

from seisgate.models.errors import AlreadyProcessed, ProcessingError, UnsupportedParameter
from seisgate.models.record import Component, Record, StepSource, TimeSeries, Units
from seisgate.processing.filter import butterworth
from seisgate.providers import get_provider

Loader = Callable[[str, str], bytes]
DT = 0.005  # 200 Hz, Nyquist 100 Hz
T = np.arange(int(60 / DT)) * DT
LOW, HIGH = 0.5, 20.0


@pytest.fixture
def esm_record(fixture_loader: Loader) -> Record:
    return get_provider("esm").parse(fixture_loader("esm", "record_one.zip"), "zip")


def series(values: np.ndarray, dt: float = DT) -> TimeSeries:
    return TimeSeries.from_numpy(values, dt=dt, units=Units.CM_S2, component=Component.H1)


def amplitude(values: np.ndarray, frequency: float) -> float:
    """Least squares amplitude of one tone over the middle half (away from the tapers)."""
    middle = slice(values.size // 4, 3 * values.size // 4)
    t = T[middle]
    basis = np.column_stack([np.sin(2 * np.pi * frequency * t), np.cos(2 * np.pi * frequency * t)])
    coef, *_ = np.linalg.lstsq(basis, values[middle], rcond=None)
    return float(np.hypot(*coef))


def two_tones() -> np.ndarray:
    return np.sin(2 * np.pi * LOW * T) + np.sin(2 * np.pi * HIGH * T)


def test_lowpass_keeps_low_tone_and_attenuates_high_tone() -> None:
    out = butterworth(series(two_tones()), "lowpass", 5.0).to_numpy()
    low, high = amplitude(out, LOW), amplitude(out, HIGH)
    assert abs(low - 1.0) < 0.01, f"0.5 Hz amplitude {low}"
    attenuation_db = -20 * np.log10(high)
    assert attenuation_db > 40, f"20 Hz attenuated by {attenuation_db:.1f} dB"


def test_highpass_and_bandpass() -> None:
    high = butterworth(series(two_tones()), "highpass", 5.0).to_numpy()
    assert abs(amplitude(high, HIGH) - 1.0) < 0.01 and amplitude(high, LOW) < 0.01
    band = butterworth(series(two_tones()), "bandpass", (10.0, 30.0)).to_numpy()
    assert abs(amplitude(band, HIGH) - 1.0) < 0.01 and amplitude(band, LOW) < 0.01


def test_zero_phase_has_no_delay_and_causal_has() -> None:
    tone = np.sin(2 * np.pi * LOW * T)
    zero = butterworth(series(tone), "lowpass", 2.0).to_numpy()
    causal = butterworth(series(tone), "lowpass", 2.0, zero_phase=False).to_numpy()
    middle = slice(T.size // 4, 3 * T.size // 4)
    assert np.max(np.abs(zero[middle] - tone[middle])) < 0.01
    assert np.max(np.abs(causal[middle] - tone[middle])) > 0.05


@pytest.mark.parametrize(
    ("kind", "corners", "match"),
    [
        ("lowpass", 100.0, "not below the Nyquist frequency 100 Hz"),
        ("lowpass", 150.0, "Nyquist"),
        ("bandpass", (0.1, 120.0), "Nyquist"),
        ("bandpass", (25.0, 0.1), r"\(low, high\)"),
        ("bandpass", 5.0, "needs 2 corner"),
        ("highpass", -1.0, "positive"),
        ("notch", 5.0, "kind must be one of"),
    ],
)
def test_invalid_corners_rejected(
    kind: str, corners: float | tuple[float, float], match: str
) -> None:
    with pytest.raises(UnsupportedParameter, match=match) as info:
        butterworth(series(two_tones()), kind, corners)
    assert info.value.status_code == 400


@pytest.mark.parametrize(("order", "taper"), [(0, 0.05), (11, 0.05), (4, -0.1), (4, 1.5)])
def test_invalid_order_or_taper_rejected(order: int, taper: float) -> None:
    with pytest.raises(ProcessingError):
        butterworth(series(two_tones()), "lowpass", 5.0, order=order, taper=taper)


def test_guard_on_esm_record(esm_record: Record) -> None:
    """The provider already band-passed the record (Butterworth order 2, 0.05-38 Hz)."""
    with pytest.raises(AlreadyProcessed, match="provider filter: type=butterworth, order=2"):
        butterworth(esm_record, "bandpass", (0.1, 25.0))
    out = butterworth(esm_record, "bandpass", (0.1, 25.0), force=True)
    step = out.processing[-1]
    assert (step.operation, step.source, step.library) == ("filter", StepSource.SEISGATE, "scipy")
    assert step.parameters["corners_hz"] == [0.1, 25.0] and step.parameters["order"] == 4
    assert step.parameters["force"] is True and "low_cut_hz=0.05" in step.parameters["overrides"]
    assert out.processing[:-1] == esm_record.processing
    assert [c.npts for c in out.components] == [c.npts for c in esm_record.components]


def test_record_without_provider_filter_is_not_guarded(esm_record: Record) -> None:
    raw = esm_record.model_copy(update={"processing": []})
    out = butterworth(raw, "lowpass", 25.0)
    assert out.processing[-1].parameters["kind"] == "lowpass" and "force" not in (
        out.processing[-1].parameters
    )
