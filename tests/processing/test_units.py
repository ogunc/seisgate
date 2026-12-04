"""Unit conversion (docs/processing.md#units)."""

from __future__ import annotations

from collections.abc import Callable

import numpy as np
import pytest

from seisgate.models.errors import ProcessingError
from seisgate.models.record import (
    STANDARD_GRAVITY,
    Component,
    Quantity,
    Record,
    StepSource,
    TimeSeries,
    Units,
)
from seisgate.processing.units import convert, factor
from tests.support import TADAS_LONG_PGA

Loader = Callable[[str, str], bytes]


def series(values: list[float], units: Units) -> TimeSeries:
    return TimeSeries(dt=0.01, values=values, units=units, component=Component.H1)


def test_quantities() -> None:
    assert {u for u in Units if u.quantity is Quantity.ACCELERATION} == {
        Units.G,
        Units.M_S2,
        Units.CM_S2,
        Units.GAL,
    }
    assert {u for u in Units if u.quantity is Quantity.VELOCITY} == {Units.M_S, Units.CM_S}
    assert {u for u in Units if u.quantity is Quantity.DISPLACEMENT} == {Units.M, Units.CM}


@pytest.mark.parametrize(
    ("source", "target", "expected"),
    [
        (Units.G, Units.M_S2, 9.80665),
        (Units.G, Units.CM_S2, 980.665),
        (Units.GAL, Units.CM_S2, 1.0),
        (Units.M_S2, Units.GAL, 100.0),
        (Units.M_S, Units.CM_S, 100.0),
        (Units.CM, Units.M, 0.01),
    ],
)
def test_factors(source: Units, target: Units, expected: float) -> None:
    assert factor(source, target) == pytest.approx(expected, rel=1e-15)


@pytest.mark.parametrize(
    "units",
    [
        (Units.G, Units.CM_S2, Units.M_S2, Units.GAL, Units.G),
        (Units.M_S, Units.CM_S, Units.M_S),
        (Units.M, Units.CM, Units.M),
    ],
)
def test_round_trips(units: tuple[Units, ...]) -> None:
    rng = np.random.default_rng(1)
    original = series(rng.normal(size=500).tolist(), units[0])
    current = original
    for target in units[1:]:
        current = convert(current, target)
        assert current.units is target
    np.testing.assert_allclose(current.to_numpy(), original.to_numpy(), rtol=1e-13, atol=0)


@pytest.mark.parametrize(
    ("source", "target"),
    [(Units.G, Units.M_S), (Units.CM_S2, Units.CM), (Units.M_S, Units.M), (Units.CM, Units.GAL)],
)
def test_cross_quantity_rejected(source: Units, target: Units) -> None:
    with pytest.raises(ProcessingError, match="different quantities"):
        convert(series([1.0, 2.0], source), target)


def test_tadas_long_cm_s2_to_g(tadas_long: Record) -> None:
    """PGA in g equals the known cm/s2 numbers (real 4615: P2b) divided by 980.665."""
    in_g = convert(tadas_long, Units.G)
    for ts in in_g.components:
        assert ts.units is Units.G
        pga_g = float(np.max(np.abs(ts.to_numpy())))
        pga = TADAS_LONG_PGA[str(tadas_long.metadata.station_code)][ts.component.value]
        expected = pga / (100 * STANDARD_GRAVITY)
        assert pga_g == pytest.approx(expected, rel=1e-6)
    assert in_g.components[0].npts == tadas_long.components[0].npts


def test_record_conversion_appends_step_and_leaves_input(tadas_long: Record) -> None:
    before = tadas_long.model_dump()
    converted = convert(tadas_long, Units.M_S2)
    assert tadas_long.model_dump() == before  # input not mutated
    assert converted.processing[:-1] == tadas_long.processing
    step = converted.processing[-1]
    assert (step.operation, step.source) == ("units", StepSource.SEISGATE)
    assert step.parameters == {"from": ["cm/s2"], "to": "m/s2"}
    assert step.library == "numpy" and step.library_version and step.timestamp


def test_record_cross_quantity_rejected_without_step(tadas_long: Record) -> None:
    with pytest.raises(ProcessingError):
        convert(tadas_long, Units.CM_S)
