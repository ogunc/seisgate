"""Arias intensity, significant duration, CAV (docs/processing.md#intensity-measures)."""

from __future__ import annotations

from collections.abc import Callable

import numpy as np
import pytest

from seisgate.models.errors import ProcessingError
from seisgate.models.record import STANDARD_GRAVITY, Component, Record, TimeSeries, Units
from seisgate.processing.integrate import integrate
from seisgate.processing.intensity import (
    arias_intensity,
    cav,
    intensity_measures,
    significant_duration,
    significant_duration_5_95,
)
from seisgate.processing.units import convert

Loader = Callable[[str, str], bytes]


def accel(values: np.ndarray, dt: float, units: Units = Units.CM_S2) -> TimeSeries:
    return TimeSeries.from_numpy(values, dt=dt, units=units, component=Component.H1)


def test_arias_of_constant_acceleration() -> None:
    """a = 0.5 m/s2 (50 cm/s2) for 10 s: Ia = pi / (2 g) * 0.25 * 10 m/s."""
    dt = 0.01
    ts = accel(np.full(1001, 50.0), dt)
    expected = np.pi / (2 * STANDARD_GRAVITY) * 0.5**2 * 10.0
    result = arias_intensity(ts)
    assert result.value == pytest.approx(expected, rel=1e-12)
    assert result.units is Units.M_S
    assert result.husid[0] == 0.0 and result.husid[-1] == 1.0
    assert ts.values[0] == 50.0  # input untouched
    # same physical record in g and in m/s2: same Arias intensity
    for units in (Units.G, Units.M_S2):
        assert arias_intensity(convert(ts, units)).value == pytest.approx(expected, rel=1e-12)


def test_significant_duration_of_constant_acceleration() -> None:
    """Uniform energy: the Husid curve is a straight line, D5-75 = 0.70 T and D5-95 = 0.90 T."""
    ts = accel(np.full(1001, 50.0), 0.01)
    d575 = significant_duration(ts)
    assert (d575.start_s, d575.end_s) == (pytest.approx(0.5), pytest.approx(7.5))
    assert d575.duration_s == pytest.approx(7.0)
    assert significant_duration_5_95(ts).duration_s == pytest.approx(9.0)


def test_cav_of_rectangular_pulse() -> None:
    """|a| = 30 cm/s2 over 200 samples at dt 0.005 s (1 s) inside zeros: trapezoid CAV is
    30 * 1 = 30 cm/s exactly (half samples at both edges add one more sample width)."""
    dt = 0.005
    values = np.zeros(2000)
    values[500:700] = -30.0
    result = cav(accel(values, dt))
    assert result.value == pytest.approx(30.0 * 200 * dt, rel=1e-12)
    assert result.units == "cm/s"
    assert cav(convert(accel(values, dt), Units.G)).units == "m/s"


def test_tadas_long_measures(tadas_long: Record) -> None:
    measures = intensity_measures(tadas_long)
    length = (tadas_long.components[0].npts - 1) * tadas_long.components[0].dt
    for c in measures.components:
        assert c.arias.units == "m/s" and np.isfinite(c.arias.value) and c.arias.value > 0
        assert 0 < c.d5_95.duration_s < length
        assert 0 < c.d5_75.duration_s < c.d5_95.duration_s
        assert c.d5_75.start_s == c.d5_95.start_s
        assert c.cav.units == "cm/s" and c.cav.value > 0
        assert (c.pga.units, c.pgv.units, c.pgd.units) == (Units.CM_S2, Units.CM_S, Units.CM)
    husid = arias_intensity(tadas_long.components[0]).husid
    assert husid[-1] == 1.0 and bool(np.all(np.diff(husid) >= 0))


@pytest.mark.parametrize(("lo", "hi"), [(0.75, 0.05), (-0.1, 0.5), (0.05, 1.5)])
def test_bad_duration_bounds(tadas_long: Record, lo: float, hi: float) -> None:
    with pytest.raises(ProcessingError, match="lo"):
        significant_duration(tadas_long.components[0], lo, hi)


def test_velocity_and_silent_input_rejected(tadas_long: Record) -> None:
    with pytest.raises(ProcessingError, match="need acceleration"):
        intensity_measures(integrate(tadas_long))
    with pytest.raises(ProcessingError, match="no energy"):
        arias_intensity(accel(np.zeros(10), 0.01))
