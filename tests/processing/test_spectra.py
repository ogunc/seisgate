"""Response spectra against closed form solutions (docs/processing.md#response-spectra)."""

from __future__ import annotations

from collections.abc import Callable

import numpy as np
import pytest

from seisgate.models.errors import ProcessingError
from seisgate.models.record import Component, Record, StepSource, TimeSeries, Units
from seisgate.processing.integrate import integrate
from seisgate.processing.peaks import peak_values
from seisgate.processing.spectra import (
    ANCHOR_PERIODS,
    DEFAULT_PERIODS,
    METHODS,
    exact_coefficients,
    newmark_reference,
    response_spectra,
    response_spectrum,
    subdivision,
    upsample,
)
from seisgate.processing.units import convert
from tools.spectrum_verification import closed_form_sd

Loader = Callable[[str, str], bytes]


def accel(values: np.ndarray, dt: float, units: Units = Units.CM_S2) -> TimeSeries:
    return TimeSeries.from_numpy(values, dt=dt, units=units, component=Component.H1)


def test_default_grid() -> None:
    assert 100 <= len(DEFAULT_PERIODS) <= 115
    assert DEFAULT_PERIODS[0] == 0.01 and DEFAULT_PERIODS[-1] == 10.0
    assert list(DEFAULT_PERIODS) == sorted(set(DEFAULT_PERIODS))
    for anchor in ANCHOR_PERIODS:
        assert anchor in DEFAULT_PERIODS


@pytest.mark.parametrize("method", METHODS)
def test_harmonic_steady_state(method: str) -> None:
    """ag = A sin(W t), switched on slowly so no transient remains; the peak relative
    displacement is the closed form steady state amplitude A / w^2 / sqrt((1-r^2)^2+(2 z r)^2)."""
    amplitude, forcing_period, zeta, dt = 100.0, 0.5, 0.05, 0.001
    t = np.arange(int(120 / dt)) * dt
    ramp = np.clip(t / 60.0, 0, 1)
    ramp = 0.5 - 0.5 * np.cos(np.pi * ramp)  # smooth onset over 60 s (>> 1 / (zeta omega))
    ts = accel(amplitude * ramp * np.sin(2 * np.pi / forcing_period * t), dt)
    periods = [forcing_period, 0.5 * forcing_period, 2.0 * forcing_period]
    spectrum = response_spectrum(ts, periods, damping=zeta, method=method)
    for period, sd in zip(periods, spectrum.sd, strict=True):
        omega, r = 2 * np.pi / period, period / forcing_period
        expected = amplitude / omega**2 / np.hypot(1 - r**2, 2 * zeta * r)
        assert sd == pytest.approx(expected, rel=0.01), f"T={period}: {sd} vs {expected}"


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize(
    ("period", "expected_ratio"),
    [(5.0, 2 * np.sin(np.pi * 0.1)), (2.0, 2 * np.sin(np.pi * 0.25)),
     (1.25, 2 * np.sin(np.pi * 0.4)), (0.5, 2.0), (0.25, 2.0)],
)  # fmt: skip
def test_rectangular_pulse_shock_spectrum(
    period: float, expected_ratio: float, method: str
) -> None:
    """Undamped shock spectrum of a rectangular pulse of duration td: max |u| / (a0 / w^2) is
    2 sin(pi td / T) for td / T < 1/2 and 2 otherwise."""
    a0, td, dt = 50.0, 0.5, 0.0005
    values = np.zeros(int(20 / dt))
    start = int(1.0 / dt)
    values[start : start + round(td / dt)] = a0
    spectrum = response_spectrum(accel(values, dt), [period], damping=0.0, method=method)
    omega = 2 * np.pi / period
    assert spectrum.sd[0] / (a0 / omega**2) == pytest.approx(expected_ratio, rel=0.02)


@pytest.mark.parametrize("method", METHODS)
def test_zero_period_is_pga_exactly(tadas_long: Record, method: str) -> None:
    for ts in tadas_long.components:
        spectrum = response_spectrum(ts, [0.0, 0.1, 1.0], method=method)
        pga = max(abs(v) for v in ts.values)
        assert spectrum.psa[0] == pga and spectrum.sa[0] == pga
        assert spectrum.sd[0] == spectrum.sv[0] == spectrum.psv[0] == 0.0


@pytest.mark.parametrize("method", METHODS)
def test_pseudo_spectra_follow_sd(tadas_long: Record, method: str) -> None:
    spectrum = response_spectrum(tadas_long.components[0], method=method)
    for period, sd, psv, psa in zip(
        spectrum.periods, spectrum.sd, spectrum.psv, spectrum.psa, strict=True
    ):
        omega = 2 * np.pi / period
        assert abs(psa - omega**2 * sd) <= 1e-12 * psa
        assert abs(psv - omega * sd) <= 1e-12 * psv


def test_tadas_long_spectrum(tadas_long: Record) -> None:
    for spectrum in response_spectra(tadas_long):
        for series in (spectrum.sd, spectrum.sv, spectrum.sa, spectrum.psv, spectrum.psa):
            assert all(np.isfinite(series)) and min(series) > 0
        assert (
            spectrum.acceleration_units,
            spectrum.velocity_units,
            spectrum.displacement_units,
        ) == (
            Units.CM_S2,
            Units.CM_S,
            Units.CM,
        )
        assert spectrum.step.operation == "response_spectrum"
        assert spectrum.step.source is StepSource.SEISGATE
        assert spectrum.step.parameters["substeps"]["0.01"] == 64  # dt 0.01 s, 64 steps per T
    assert tadas_long.processing[-1].operation == "filter"  # measurement: record unchanged


def test_long_period_psa_tends_to_pgd_omega_squared(tadas_long: Record) -> None:
    """For T >> record length the oscillator mass stays put: SD -> PGD, PSA -> w^2 PGD.
    Measured on the real 4615: SD/PGD at T = 1000 s: 1.0027 (H1), 1.0018 (H2), 1.0032 (V); at
    10 s, the end of the default grid, 1.25 to 1.87, because the record has energy there. True
    SA does not follow: at long periods it is dominated by the damping term 2 zeta w SV."""
    peaks = peak_values(tadas_long, velocity_baseline="none")
    for ts, peak in zip(tadas_long.components, peaks.components, strict=True):
        spectrum = response_spectrum(ts, [1000.0])
        omega = 2 * np.pi / 1000.0
        assert spectrum.psa[0] == pytest.approx(omega**2 * peak.pgd.value, rel=0.005)


def test_units_for_g_and_si(tadas_long: Record) -> None:
    cm = response_spectrum(tadas_long.components[0], [0.2, 1.0])
    g = response_spectrum(convert(tadas_long, Units.G).components[0], [0.2, 1.0])
    assert (g.acceleration_units, g.velocity_units, g.displacement_units) == (
        Units.G,
        Units.M_S,
        Units.M,
    )
    np.testing.assert_allclose(g.psa, np.array(cm.psa) / 980.665, rtol=1e-9)
    np.testing.assert_allclose(g.sd, np.array(cm.sd) / 100, rtol=1e-9)


def test_fast_path_matches_reference_loop(tadas_long: Record) -> None:
    ts = tadas_long.components[0]
    periods = np.array([0.4, 1.0, 3.0, 10.0])  # no sub stepping at dt 0.01 s (T >= 40 dt)
    sd, sv, sa = newmark_reference(ts.to_numpy(), ts.dt, periods, 0.05, 0.25, 0.5)
    spectrum = response_spectrum(ts, periods.tolist(), method="newmark")
    np.testing.assert_allclose(spectrum.sd, sd, rtol=1e-9)
    np.testing.assert_allclose(spectrum.sv, sv, rtol=1e-9)
    np.testing.assert_allclose(spectrum.sa, sa, rtol=1e-9)


@pytest.mark.parametrize(
    ("dt", "period", "expected"),
    [(0.01, 0.64, 1), (0.01, 0.6399, 2), (0.01, 0.32, 2), (0.01, 0.1, 8), (0.01, 0.02, 32),
     (0.01, 0.01, 64), (0.01, 0.001, 64), (0.005, 0.32, 1), (0.02, 0.01, 64)],
)  # fmt: skip
def test_subdivision_bands(dt: float, period: float, expected: int) -> None:
    assert subdivision(dt, period) == expected


@pytest.mark.parametrize("zeta", [0.0, 0.05, 0.2])
@pytest.mark.parametrize("interpolation", ["linear", "bandlimited"])
def test_exact_is_the_closed_form_on_the_subdivided_input(
    tadas_long: Record, zeta: float, interpolation: str
) -> None:
    """The recurrence, its subdivision points and its chunks against the textbook closed form
    evaluated on the whole subdivided input by one filter (tools/spectrum_verification.py)."""
    ts = tadas_long.components[0]
    periods = [0.01, 0.05, 0.2, 0.5, 1.0, 5.0]
    spectrum = response_spectrum(ts, periods, zeta, input_interpolation=interpolation)
    for period, sd in zip(periods, spectrum.sd, strict=True):
        n = subdivision(ts.dt, period)
        fine = upsample(ts.to_numpy(), n, interpolation)
        assert sd == pytest.approx(closed_form_sd(fine, ts.dt / n, period, zeta), rel=1e-6)


def test_exact_coefficients_at_small_theta() -> None:
    """theta -> 0: y1 gains theta^2 (p0 / 3 + p1 / 6), where the closed form would cancel."""
    for theta in (1e-3, 1e-5, 1e-7):
        e, b0, b1 = exact_coefficients(np.array([theta]), 0.0)
        np.testing.assert_allclose(b0[0, 0], theta**2 / 3, rtol=1e-5)
        np.testing.assert_allclose(b1[0, 0], theta**2 / 6, rtol=1e-5)
        np.testing.assert_allclose(e[0], [[1, theta], [-theta, 1]], atol=2 * theta**2)


def test_linear_input_interpolation_is_exact_for_a_ramp() -> None:
    """Undamped response to ag = a t is u = -a (t - sin(w t) / w) / w^2, on any step."""
    dt, a, periods = 0.05, 3.0, [0.1, 0.5, 2.0]
    t = np.arange(41) * dt
    spectrum = response_spectrum(accel(a * t, dt), periods, 0.0, input_interpolation="linear")
    for period, sd in zip(periods, spectrum.sd, strict=True):
        omega, n = 2 * np.pi / period, subdivision(dt, period)
        fine = np.arange(40 * n + 1) * dt / n
        expected = np.max(np.abs(a * (fine - np.sin(omega * fine) / omega) / omega**2))
        assert sd == pytest.approx(expected, rel=1e-9)


def test_step_records_how_the_spectrum_was_computed(tadas_long: Record) -> None:
    ts = tadas_long.components[0]
    exact = response_spectrum(ts, [0.0, 0.1, 1.0], input_interpolation="linear").step.parameters
    assert (exact["method"], exact["input_interpolation"]) == ("exact", "linear")
    assert exact["substeps"] == {"0.1": 8} and "beta" not in exact
    newmark = response_spectrum(ts, [0.0, 0.1, 1.0], method="newmark").step.parameters
    assert (newmark["method"], newmark["beta"], newmark["gamma"]) == ("newmark", 0.25, 0.5)
    assert newmark["substeps"] == {"0.1": 4}


def test_velocity_input_rejected(tadas_long: Record) -> None:
    with pytest.raises(ProcessingError, match="needs acceleration"):
        response_spectrum(integrate(tadas_long).components[0])


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [({"damping": 1.0}, "damping"), ({"periods": [-1.0]}, "periods"), ({"periods": []}, "periods"),
     ({"method": "nigam-jennings"}, "method"), ({"input_interpolation": "cubic"}, "interpolation"),
     ({"method": "newmark", "input_interpolation": "linear"}, "newmark"),
     ({"beta": 1 / 6}, "beta and gamma")],
)  # fmt: skip
def test_bad_parameters(tadas_long: Record, kwargs: dict[str, object], match: str) -> None:
    with pytest.raises(ProcessingError, match=match):
        response_spectrum(tadas_long.components[0], **kwargs)  # type: ignore[arg-type]
