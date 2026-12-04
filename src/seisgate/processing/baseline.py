"""Baseline correction: mean removal, linear and polynomial detrend (docs/processing.md#baseline).

The polynomial is fitted by least squares over the sample times (numpy Polynomial.fit, which
maps time onto [-1, 1] for a well conditioned fit) and subtracted. Mean removal is order 0,
linear detrend order 1. On a Record the double processing guard applies: if the provider
already removed the baseline, the operation needs force=True.
"""

from __future__ import annotations

from typing import overload

import numpy as np
from numpy.polynomial import Polynomial

from seisgate.models.errors import ProcessingError
from seisgate.models.record import Record, TimeSeries
from seisgate.processing.provenance import (
    apply,
    guard,
    guarded_parameters,
    seisgate_step,
    with_values,
)

MAX_ORDER = 10


def _detrend(ts: TimeSeries, order: int) -> TimeSeries:
    values = ts.to_numpy()
    if values.size <= order:
        raise ProcessingError(f"cannot fit order {order} to {values.size} samples")
    t = np.arange(values.size) * ts.dt
    fit = Polynomial.fit(t, values, order)
    return with_values(ts, values - fit(t))


def _baseline(
    data: TimeSeries | Record, order: int, method: str, force: bool
) -> TimeSeries | Record:
    if not 0 <= order <= MAX_ORDER:
        raise ProcessingError(f"polynomial order must be 0..{MAX_ORDER}, got {order}")
    if isinstance(data, TimeSeries):
        return _detrend(data, order)
    overridden = guard(data, "baseline", force)
    step = seisgate_step(
        "baseline", guarded_parameters({"method": method, "order": order}, overridden)
    )
    return apply(data, lambda ts: _detrend(ts, order), step)


@overload
def remove_mean(data: TimeSeries, *, force: bool = False) -> TimeSeries: ...
@overload
def remove_mean(data: Record, *, force: bool = False) -> Record: ...
def remove_mean(data: TimeSeries | Record, *, force: bool = False) -> TimeSeries | Record:
    """Subtract the mean."""
    return _baseline(data, 0, "mean", force)


@overload
def detrend_linear(data: TimeSeries, *, force: bool = False) -> TimeSeries: ...
@overload
def detrend_linear(data: Record, *, force: bool = False) -> Record: ...
def detrend_linear(data: TimeSeries | Record, *, force: bool = False) -> TimeSeries | Record:
    """Subtract the least squares straight line."""
    return _baseline(data, 1, "linear", force)


@overload
def detrend_polynomial(data: TimeSeries, order: int, *, force: bool = False) -> TimeSeries: ...
@overload
def detrend_polynomial(data: Record, order: int, *, force: bool = False) -> Record: ...
def detrend_polynomial(
    data: TimeSeries | Record, order: int, *, force: bool = False
) -> TimeSeries | Record:
    """Subtract the least squares polynomial of the given order (0..10)."""
    return _baseline(data, order, "polynomial", force)
