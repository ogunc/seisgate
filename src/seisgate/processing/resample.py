"""Rational resampling with an anti alias FIR filter (docs/processing.md#resample).

dt_new / dt must be a ratio down/up of small integers (within 1e-9 relative, up and down at
most MAX_RATE). scipy.signal.resample_poly upsamples by `up`, filters and downsamples by
`down`. The FIR is seisgate's own design, longer and sharper than resample_poly's default
(41 taps, Kaiser beta 5 for a factor 2, which leaves about 1e-3 passband ripple): firwin with
2 * HALF_LENGTH * max(up, down) + 1 taps, Kaiser beta KAISER_BETA, cutoff at the lower of the
two Nyquist frequencies. For a factor 2 that is 129 taps, passband flat within 1e-6 up to 0.8
of the lower Nyquist frequency and -122 dB in the stopband.
"""

from __future__ import annotations

from fractions import Fraction
from typing import overload

import numpy as np
from scipy import signal

from seisgate.models.errors import ProcessingError
from seisgate.models.record import Record, TimeSeries
from seisgate.processing.provenance import apply, seisgate_step, with_values

MAX_RATE = 1000
RATIO_TOLERANCE = 1e-9
HALF_LENGTH = 32
KAISER_BETA = 12.0


def factors(dt: float, dt_new: float) -> tuple[int, int]:
    """(up, down) with dt_new = dt * down / up; ProcessingError if the ratio is not rational."""
    if not np.isfinite(dt_new) or dt_new <= 0:
        raise ProcessingError(f"dt must be positive, got {dt_new}")
    ratio = dt_new / dt
    fraction = Fraction(ratio).limit_denominator(MAX_RATE)
    if (
        abs(float(fraction) - ratio) > RATIO_TOLERANCE * ratio
        or max(fraction.numerator, fraction.denominator) > MAX_RATE
    ):
        raise ProcessingError(
            f"dt {dt:g} s -> {dt_new:g} s is not a rational factor up/down with up, down <= "
            f"{MAX_RATE} (ratio {ratio!r})"
        )
    return fraction.denominator, fraction.numerator


def anti_alias_filter(up: int, down: int) -> np.ndarray:
    max_rate = max(up, down)
    return np.asarray(
        signal.firwin(2 * HALF_LENGTH * max_rate + 1, 1 / max_rate, window=("kaiser", KAISER_BETA))
    )


def _resample(ts: TimeSeries, dt_new: float) -> TimeSeries:
    up, down = factors(ts.dt, dt_new)
    if up == down == 1:
        return ts.model_copy()
    values = signal.resample_poly(ts.to_numpy(), up, down, window=anti_alias_filter(up, down))
    return with_values(ts, values, dt=dt_new)


@overload
def resample(data: TimeSeries, dt_new: float) -> TimeSeries: ...
@overload
def resample(data: Record, dt_new: float) -> Record: ...
def resample(data: TimeSeries | Record, dt_new: float) -> TimeSeries | Record:
    """Resample to the sampling interval `dt_new` (seconds)."""
    if isinstance(data, TimeSeries):
        return _resample(data, dt_new)
    dts = sorted({c.dt for c in data.components})
    up, down = factors(dts[0], dt_new)  # validate before building anything
    taps = 2 * HALF_LENGTH * max(up, down) + 1
    step = seisgate_step(
        "resample",
        {
            "dt_from": dts[0] if len(dts) == 1 else dts,
            "dt_to": dt_new,
            "up": up,
            "down": down,
            "anti_alias_filter": {
                "design": "scipy.signal.firwin",
                "taps": taps,
                "window": ["kaiser", KAISER_BETA],
                "cutoff": "lower Nyquist frequency",
            },
            "implementation": "scipy.signal.resample_poly",
        },
        library="scipy",
    )
    return apply(data, lambda ts: _resample(ts, dt_new), step)
