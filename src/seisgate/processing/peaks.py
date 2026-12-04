"""Peak ground acceleration, velocity and displacement per component
(docs/processing.md#integration-and-peaks).

PGA is the largest absolute acceleration sample. PGV and PGD come from integrating the
acceleration by cumulative trapezoid; by default the mean of the velocity is removed before
the second integration (velocity_baseline="mean"), so a small acceleration offset does not
grow into a displacement drift. Peaks are reported in the record's units: cm/s2, cm/s, cm or
m/s2, m/s, m; a record in g reports PGA in g and PGV, PGD in m/s and m. A measurement does not
change the record, so no ProcessingStep is appended; the method is part of the result.
"""

from __future__ import annotations

from typing import Literal

import numpy as np
from pydantic import BaseModel

from seisgate.models.errors import ProcessingError
from seisgate.models.record import Component, Quantity, Record, TimeSeries, Units
from seisgate.processing.baseline import remove_mean
from seisgate.processing.integrate import integrate
from seisgate.processing.units import convert


class Peak(BaseModel):
    value: float  # largest absolute sample
    signed_value: float  # the sample itself, with its sign
    time_s: float  # seconds after the first sample
    units: Units


class ComponentPeaks(BaseModel):
    component: Component
    original_channel: str | None = None
    pga: Peak
    pgv: Peak
    pgd: Peak


class PeakValues(BaseModel):
    components: list[ComponentPeaks]
    method: dict[str, str]


def _peak(ts: TimeSeries) -> Peak:
    values = ts.to_numpy()
    index = int(np.argmax(np.abs(values)))
    return Peak(
        value=float(abs(values[index])),
        signed_value=float(values[index]),
        time_s=index * ts.dt,
        units=ts.units,
    )


def component_peaks(
    acceleration: TimeSeries, velocity_baseline: Literal["mean", "none"] = "mean"
) -> ComponentPeaks:
    if acceleration.units.quantity is not Quantity.ACCELERATION:
        raise ProcessingError(
            f"peak values need acceleration, got {acceleration.units.value} for "
            f"{acceleration.component.value}"
        )
    pga = _peak(acceleration)
    source = convert(acceleration, Units.M_S2) if acceleration.units is Units.G else acceleration
    velocity = integrate(source)
    if velocity_baseline == "mean":
        velocity = remove_mean(velocity)
    displacement = integrate(velocity)
    return ComponentPeaks(
        component=acceleration.component,
        original_channel=acceleration.original_channel,
        pga=pga,
        pgv=_peak(velocity),
        pgd=_peak(displacement),
    )


def peak_values(record: Record, velocity_baseline: Literal["mean", "none"] = "mean") -> PeakValues:
    """PGA, PGV, PGD (with the time of each peak) for every component of an acceleration
    record."""
    if velocity_baseline not in ("mean", "none"):
        raise ProcessingError(
            f"velocity_baseline must be 'mean' or 'none', got {velocity_baseline}"
        )
    return PeakValues(
        components=[component_peaks(ts, velocity_baseline) for ts in record.components],
        method={
            "integration": "cumulative trapezoid, initial value 0",
            "velocity_baseline": velocity_baseline,
            "g_records": "PGV and PGD in m/s and m (acceleration converted to m/s2 first)",
        },
    )
