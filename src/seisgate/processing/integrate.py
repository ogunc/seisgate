"""Integration by cumulative trapezoid (docs/processing.md#integration-and-peaks).

Acceleration becomes velocity, velocity becomes displacement, with the matching unit:
m/s2 -> m/s -> m and cm/s2 (or gal) -> cm/s -> cm. The first sample of the result is 0.
Acceleration in g has no velocity unit; convert it to m/s2 or cm/s2 first (units are never
converted implicitly).
"""

from __future__ import annotations

from typing import overload

from scipy.integrate import cumulative_trapezoid

from seisgate.models.errors import ProcessingError
from seisgate.models.record import Record, TimeSeries, Units
from seisgate.processing.provenance import apply, seisgate_step, with_values

INTEGRAL_UNITS = {
    Units.M_S2: Units.M_S,
    Units.CM_S2: Units.CM_S,
    Units.GAL: Units.CM_S,
    Units.M_S: Units.M,
    Units.CM_S: Units.CM,
}


def integral_units(units: Units) -> Units:
    if units is Units.G:
        raise ProcessingError(
            "cannot integrate acceleration in g: convert it to m/s2 or cm/s2 first"
        )
    if units not in INTEGRAL_UNITS:
        raise ProcessingError(f"cannot integrate {units.quantity.value} ({units.value})")
    return INTEGRAL_UNITS[units]


def _integrate(ts: TimeSeries) -> TimeSeries:
    target = integral_units(ts.units)
    values = cumulative_trapezoid(ts.to_numpy(), dx=ts.dt, initial=0.0)
    return with_values(ts, values, units=target)


@overload
def integrate(data: TimeSeries) -> TimeSeries: ...
@overload
def integrate(data: Record) -> Record: ...
def integrate(data: TimeSeries | Record) -> TimeSeries | Record:
    """The time integral of every component, in the next quantity's unit."""
    if isinstance(data, TimeSeries):
        return _integrate(data)
    sources = sorted({c.units for c in data.components})
    targets = sorted({integral_units(u).value for u in sources})  # refuse before building
    step = seisgate_step(
        "integrate",
        {
            "from": [u.value for u in sources],
            "to": targets,
            "method": "cumulative trapezoid",
            "initial_value": 0.0,
        },
        library="scipy",
    )
    return apply(data, _integrate, step)
