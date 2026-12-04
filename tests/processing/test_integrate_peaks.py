"""Integration and peak values (docs/processing.md#integration-and-peaks)."""

from __future__ import annotations

from collections.abc import Callable

import numpy as np
import pytest

from seisgate.models.errors import ProcessingError
from seisgate.models.record import Component, Record, StepSource, TimeSeries, Units
from seisgate.processing.integrate import integrate
from seisgate.processing.peaks import peak_values
from seisgate.processing.units import convert
from tests.support import TADAS_LONG_PGA

Loader = Callable[[str, str], bytes]

DT = 0.0005
FREQUENCY = 0.5
OMEGA = 2 * np.pi * FREQUENCY
T = np.arange(int(20 / DT) + 1) * DT
AMPLITUDE = 150.0  # cm/s2


def sine_acceleration(units: Units = Units.CM_S2) -> TimeSeries:
    return TimeSeries.from_numpy(
        AMPLITUDE * np.sin(OMEGA * T), dt=DT, units=units, component=Component.H1
    )


def test_sine_acceleration_integrates_to_analytic_velocity_and_displacement() -> None:
    velocity = integrate(sine_acceleration())
    assert velocity.units is Units.CM_S
    expected_v = AMPLITUDE / OMEGA * (1 - np.cos(OMEGA * T))
    error_v = np.max(np.abs(velocity.to_numpy() - expected_v)) / np.max(np.abs(expected_v))
    assert error_v < 1e-6, f"velocity relative error {error_v:.2e}"
    displacement = integrate(velocity)
    assert displacement.units is Units.CM
    expected_d = AMPLITUDE / OMEGA * (T - np.sin(OMEGA * T) / OMEGA)
    error_d = np.max(np.abs(displacement.to_numpy() - expected_d)) / np.max(np.abs(expected_d))
    assert error_d < 1e-6, f"displacement relative error {error_d:.2e}"


@pytest.mark.parametrize(
    ("units", "expected"),
    [
        (Units.M_S2, Units.M_S),
        (Units.GAL, Units.CM_S),
        (Units.M_S, Units.M),
        (Units.CM_S, Units.CM),
    ],
)
def test_integral_units(units: Units, expected: Units) -> None:
    assert integrate(sine_acceleration(units)).units is expected


@pytest.mark.parametrize(
    ("units", "match"), [(Units.G, "convert it to m/s2"), (Units.CM, "cannot")]
)
def test_g_and_displacement_cannot_be_integrated(units: Units, match: str) -> None:
    with pytest.raises(ProcessingError, match=match):
        integrate(sine_acceleration(units))


def test_record_integration_step(tadas_long: Record) -> None:
    velocity = integrate(tadas_long)
    step = velocity.processing[-1]
    assert (step.operation, step.source, step.library) == (
        "integrate",
        StepSource.SEISGATE,
        "scipy",
    )
    assert step.parameters["from"] == ["cm/s2"] and step.parameters["to"] == ["cm/s"]
    assert all(c.units is Units.CM_S for c in velocity.components)
    assert all(c.units is Units.CM_S2 for c in tadas_long.components)  # input unchanged


def test_peak_values_on_tadas_long(tadas_long: Record) -> None:
    expected = TADAS_LONG_PGA[str(tadas_long.metadata.station_code)]
    peaks = peak_values(tadas_long)
    assert [p.component for p in peaks.components] == [Component.H1, Component.H2, Component.V]
    for p in peaks.components:
        assert p.pga.value == pytest.approx(expected[p.component.value], abs=5e-4)
        assert p.pga.units is Units.CM_S2
        assert (p.pgv.units, p.pgd.units) == (Units.CM_S, Units.CM)
        for peak in (p.pga, p.pgv, p.pgd):
            assert np.isfinite(peak.value) and peak.value > 0
            assert 0 <= peak.time_s <= 120.0
    assert peaks.method["velocity_baseline"] == "mean"


def test_peak_values_in_g(tadas_long: Record) -> None:
    in_g = peak_values(convert(tadas_long, Units.G))
    in_cm = peak_values(tadas_long)
    for g, cm in zip(in_g.components, in_cm.components, strict=True):
        assert g.pga.units is Units.G and g.pga.value == pytest.approx(cm.pga.value / 980.665)
        assert g.pgv.units is Units.M_S and g.pgv.value == pytest.approx(cm.pgv.value / 100)
        assert g.pgd.units is Units.M and g.pgd.value == pytest.approx(cm.pgd.value / 100)


def test_peak_values_need_acceleration(tadas_long: Record) -> None:
    with pytest.raises(ProcessingError, match="need acceleration"):
        peak_values(integrate(tadas_long))
