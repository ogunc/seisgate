"""Unit conversion within one quantity (docs/processing.md#units).

g = 9.80665 m/s2; gal = cm/s2. Converting between quantities (acceleration to velocity, ...)
is not a unit conversion and raises ProcessingError; use integrate() for that.
"""

from __future__ import annotations

from typing import overload

from seisgate.models.errors import ProcessingError
from seisgate.models.record import Record, TimeSeries, Units
from seisgate.processing.provenance import apply, seisgate_step, with_values


def factor(source: Units, target: Units) -> float:
    """Multiply samples in `source` units by this to get `target` units."""
    if source.quantity is not target.quantity:
        raise ProcessingError(
            f"cannot convert {source.value} ({source.quantity.value}) to {target.value} "
            f"({target.quantity.value}): units of different quantities"
        )
    return source.si_factor / target.si_factor


def _convert(ts: TimeSeries, to: Units) -> TimeSeries:
    return with_values(ts, ts.to_numpy() * factor(ts.units, to), units=to)


@overload
def convert(data: TimeSeries, to: Units) -> TimeSeries: ...
@overload
def convert(data: Record, to: Units) -> Record: ...
def convert(data: TimeSeries | Record, to: Units) -> TimeSeries | Record:
    to = Units(to)
    if isinstance(data, TimeSeries):
        return _convert(data, to)
    sources = sorted({c.units.value for c in data.components})
    for source in sources:
        factor(Units(source), to)  # refuse before building anything
    step = seisgate_step("units", {"from": sources, "to": to.value})
    return apply(data, lambda ts: _convert(ts, to), step)
