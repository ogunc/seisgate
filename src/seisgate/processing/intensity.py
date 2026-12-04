"""Arias intensity, significant duration, CAV (docs/processing.md#intensity-measures).

Arias intensity Ia = pi / (2 g) * integral a(t)^2 dt, always in m/s: the acceleration is
converted to m/s2 inside the computation (the input is not changed). The Husid curve is the
running integral normalized to end at exactly 1. Significant duration D(lo-hi) is the time
between the Husid curve first reaching lo and first reaching hi, linearly interpolated between
samples. CAV = integral |a(t)| dt, in the velocity unit matching the input (cm/s for cm/s2 or
gal, m/s for m/s2 and for g). Integrals use the trapezoid rule. Measurements: no step is
appended.
"""

from __future__ import annotations

from typing import Literal

import numpy as np
from pydantic import BaseModel
from scipy.integrate import cumulative_trapezoid

from seisgate.models.errors import ProcessingError
from seisgate.models.record import (
    STANDARD_GRAVITY,
    Component,
    Quantity,
    Record,
    TimeSeries,
    Units,
)
from seisgate.processing.integrate import integral_units
from seisgate.processing.peaks import Peak, component_peaks


class Measure(BaseModel):
    value: float
    units: str


class AriasIntensity(BaseModel):
    value: float
    units: Units = Units.M_S
    husid: list[float]  # normalized cumulative Arias intensity, 0 .. 1, one value per sample
    dt: float


class SignificantDuration(BaseModel):
    lo: float
    hi: float
    start_s: float  # seconds after the first sample
    end_s: float
    duration_s: float


class ComponentIntensity(BaseModel):
    component: Component
    original_channel: str | None = None
    pga: Peak
    pgv: Peak
    pgd: Peak
    arias: Measure
    d5_75: SignificantDuration
    d5_95: SignificantDuration
    cav: Measure


class IntensityMeasures(BaseModel):
    components: list[ComponentIntensity]
    method: dict[str, str]


def _acceleration(ts: TimeSeries) -> np.ndarray:
    if ts.units.quantity is not Quantity.ACCELERATION:
        raise ProcessingError(
            f"intensity measures need acceleration, got {ts.units.value} for {ts.component.value}"
        )
    if ts.npts < 2:
        raise ProcessingError("intensity measures need at least two samples")
    return ts.to_numpy()


def arias_intensity(ts: TimeSeries) -> AriasIntensity:
    """Arias intensity in m/s and the normalized Husid curve."""
    a_si = _acceleration(ts) * ts.units.si_factor  # m/s2, a new array
    running = cumulative_trapezoid(a_si**2, dx=ts.dt, initial=0.0)
    total = float(running[-1])
    if total <= 0:
        raise ProcessingError(f"{ts.component.value} has no energy (all samples zero)")
    husid = running / total
    husid[-1] = 1.0
    return AriasIntensity(
        value=np.pi / (2 * STANDARD_GRAVITY) * total, husid=husid.tolist(), dt=ts.dt
    )


def _crossing(husid: np.ndarray, level: float, dt: float) -> float:
    """First time the (non decreasing) Husid curve reaches `level`, linearly interpolated."""
    index = int(np.searchsorted(husid, level, side="left"))
    if index == 0:
        return 0.0
    before, after = husid[index - 1], husid[index]
    fraction = (level - before) / (after - before) if after > before else 0.0
    return (index - 1 + fraction) * dt


def significant_duration(
    ts: TimeSeries, lo: float = 0.05, hi: float = 0.75, *, arias: AriasIntensity | None = None
) -> SignificantDuration:
    """Time between the Husid curve reaching lo and hi (fractions, 0 <= lo < hi <= 1)."""
    if not 0 <= lo < hi <= 1:
        raise ProcessingError(f"need 0 <= lo < hi <= 1, got lo={lo}, hi={hi}")
    curve = np.asarray((arias or arias_intensity(ts)).husid)
    start, end = _crossing(curve, lo, ts.dt), _crossing(curve, hi, ts.dt)
    return SignificantDuration(lo=lo, hi=hi, start_s=start, end_s=end, duration_s=end - start)


def significant_duration_5_95(ts: TimeSeries) -> SignificantDuration:
    return significant_duration(ts, 0.05, 0.95)


def cav(ts: TimeSeries) -> Measure:
    """Cumulative absolute velocity in the velocity unit matching the input."""
    values = np.abs(_acceleration(ts))
    if ts.units is Units.G:
        values, units = values * ts.units.si_factor, Units.M_S
    else:
        units = integral_units(ts.units)
    return Measure(value=float(np.trapezoid(values, dx=ts.dt)), units=units.value)


def component_intensity(
    ts: TimeSeries, velocity_baseline: Literal["mean", "none"] = "mean"
) -> ComponentIntensity:
    peaks = component_peaks(ts, velocity_baseline)
    arias = arias_intensity(ts)
    return ComponentIntensity(
        component=ts.component,
        original_channel=ts.original_channel,
        pga=peaks.pga,
        pgv=peaks.pgv,
        pgd=peaks.pgd,
        arias=Measure(value=arias.value, units=Units.M_S.value),
        d5_75=significant_duration(ts, 0.05, 0.75, arias=arias),
        d5_95=significant_duration(ts, 0.05, 0.95, arias=arias),
        cav=cav(ts),
    )


def intensity_measures(
    record: Record, velocity_baseline: Literal["mean", "none"] = "mean"
) -> IntensityMeasures:
    """PGA, PGV, PGD, Arias intensity, D5-75, D5-95 and CAV per component, each with its unit."""
    return IntensityMeasures(
        components=[component_intensity(ts, velocity_baseline) for ts in record.components],
        method={
            "peaks": "as peak_values (cumulative trapezoid, velocity_baseline="
            f"{velocity_baseline})",
            "arias": "pi / (2 g) * trapezoid integral of a^2, a in m/s2, g = 9.80665 m/s2",
            "significant_duration": "Husid curve crossings, linearly interpolated",
            "cav": "trapezoid integral of |a|",
        },
    )
