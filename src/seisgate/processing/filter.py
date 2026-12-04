"""Butterworth filter: lowpass, highpass, bandpass (docs/processing.md#filter).

Second order sections (scipy.signal.butter(output="sos")), zero phase by default
(sosfiltfilt: forward and backward, so the magnitude response is squared and the effective
order doubles), causal with zero_phase=False (sosfilt). A Tukey taper (scipy.signal.windows.tukey,
`taper` = fraction of the record inside the cosine tapers, half at each end) is applied before
filtering. On a Record the double processing guard applies: if the provider already filtered,
the operation needs force=True.
"""

from __future__ import annotations

from typing import overload

import numpy as np
from scipy import signal

from seisgate.models.errors import ProcessingError, UnsupportedParameter
from seisgate.models.record import Record, TimeSeries
from seisgate.processing.provenance import (
    apply,
    guard,
    guarded_parameters,
    seisgate_step,
    with_values,
)

KINDS = ("lowpass", "highpass", "bandpass")
MAX_ORDER = 10


def _corners(kind: str, corners: float | tuple[float, ...] | list[float], dt: float) -> list[float]:
    """Corner frequencies in Hz, checked against kind and the Nyquist frequency of `dt`."""
    values = [float(c) for c in (corners if isinstance(corners, list | tuple) else [corners])]
    nyquist = 0.5 / dt
    expected = 2 if kind == "bandpass" else 1
    if len(values) != expected:
        raise UnsupportedParameter(
            "seisgate", ["corners"], f"{kind} needs {expected} corner frequency(ies), got {values}"
        )
    if any(not np.isfinite(c) or c <= 0 for c in values):
        raise UnsupportedParameter(
            "seisgate", ["corners"], f"corner frequencies must be positive, got {values}"
        )
    if any(c >= nyquist for c in values):
        raise UnsupportedParameter(
            "seisgate",
            ["corners"],
            f"corner frequency {max(values)} Hz is not below the Nyquist frequency "
            f"{nyquist:g} Hz of dt={dt:g} s",
        )
    if kind == "bandpass" and values[0] >= values[1]:
        raise UnsupportedParameter(
            "seisgate", ["corners"], f"bandpass corners must be (low, high), got {values}"
        )
    return values


def _filter(
    ts: TimeSeries, kind: str, corners: list[float], order: int, zero_phase: bool, taper: float
) -> TimeSeries:
    values = ts.to_numpy()
    if taper > 0:
        values = values * signal.windows.tukey(values.size, alpha=taper)
    sos = signal.butter(
        order, corners if kind == "bandpass" else corners[0], btype=kind, fs=1 / ts.dt, output="sos"
    )
    filtered = signal.sosfiltfilt(sos, values) if zero_phase else signal.sosfilt(sos, values)
    return with_values(ts, filtered)


def _check(kind: str, order: int, taper: float) -> None:
    if kind not in KINDS:
        raise UnsupportedParameter("seisgate", ["kind"], f"filter kind must be one of {KINDS}")
    if not 1 <= order <= MAX_ORDER:
        raise ProcessingError(f"filter order must be 1..{MAX_ORDER}, got {order}")
    if not 0 <= taper <= 1:
        raise ProcessingError(f"taper must be a fraction between 0 and 1, got {taper}")


@overload
def butterworth(
    data: TimeSeries,
    kind: str,
    corners: float | tuple[float, ...] | list[float],
    order: int = 4,
    zero_phase: bool = True,
    taper: float = 0.05,
    *,
    force: bool = False,
) -> TimeSeries: ...
@overload
def butterworth(
    data: Record,
    kind: str,
    corners: float | tuple[float, ...] | list[float],
    order: int = 4,
    zero_phase: bool = True,
    taper: float = 0.05,
    *,
    force: bool = False,
) -> Record: ...
def butterworth(
    data: TimeSeries | Record,
    kind: str,
    corners: float | tuple[float, ...] | list[float],
    order: int = 4,
    zero_phase: bool = True,
    taper: float = 0.05,
    *,
    force: bool = False,
) -> TimeSeries | Record:
    """Butterworth `kind` filter with corner(s) in Hz: one for lowpass and highpass, (low, high)
    for bandpass."""
    _check(kind, order, taper)
    if isinstance(data, TimeSeries):
        return _filter(data, kind, _corners(kind, corners, data.dt), order, zero_phase, taper)
    # every component is checked against its own Nyquist frequency; they share dt in practice
    checked = next(iter([_corners(kind, corners, ts.dt) for ts in data.components]))
    overridden = guard(data, "filter", force)
    parameters = {
        "type": "butterworth",
        "kind": kind,
        "corners_hz": checked,
        "order": order,
        "zero_phase": zero_phase,
        "taper": taper,
        "taper_window": "tukey",
        "implementation": "sosfiltfilt" if zero_phase else "sosfilt",
    }
    step = seisgate_step("filter", guarded_parameters(parameters, overridden), library="scipy")
    return apply(data, lambda ts: _filter(ts, kind, checked, order, zero_phase, taper), step)
