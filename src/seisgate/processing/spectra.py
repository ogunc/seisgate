"""Elastic response spectra of SDOF oscillators (docs/processing.md#response-spectra).

For each period T (omega = 2 pi / T) and damping ratio zeta, the relative displacement u of a
unit mass oscillator under ground acceleration ag solves

    u'' + 2 zeta omega u' + omega^2 u = -ag,     at rest at the first sample.

method="exact" (default): the recurrence of Nigam and Jennings (1969), exact for acceleration that
is linear between its samples, for all periods in one pass through time. Because the response peak
falls between samples, every input interval is subdivided in n equal steps, n per period band
(`subdivision`), and the response is evaluated at each of them. input_interpolation says what the
input is between its samples: "bandlimited" (default: seisgate's band limited FIR, as in
resample.py, then linear between the finer points) or "linear" (straight lines between the
original samples; that low-pass filters the record, docs/processing.md).

method="newmark": Newmark beta (beta, gamma; average acceleration 1/4, 1/2 by default,
unconditionally stable), kept as an option. Its update is a linear time invariant recurrence on
(u, v),

    M x[n+1] = N x[n] + P0 p[n] + P1 p[n+1],     p = -ag,

run per period with scipy.signal.lfilter on the band limited input, upsampled by
n = ceil(40 dt / T) when dt > T / 40. `newmark_reference` is the same algorithm as the textbook
time loop; the tests check both agree. Newmark lengthens the period slightly (frequency warping),
which costs up to 2 % where the spectrum is steep (docs/processing.md#verification-set).

Outputs per period: SD (max |u|), SV (max |u'|), SA (max |absolute acceleration| = max
|2 zeta omega u' + omega^2 u|), PSV = omega SD, PSA = omega^2 SD. At T = 0 the oscillator is rigid:
SA = PSA = PGA and SD = SV = PSV = 0. SA and PSA are in the input acceleration unit; SV, PSV and
SD in the matching velocity and displacement unit (m/s and m for input in g).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel
from scipy import linalg, signal

from seisgate.models.errors import ProcessingError
from seisgate.models.record import (
    Component,
    ProcessingStep,
    Quantity,
    Record,
    TimeSeries,
    Units,
)
from seisgate.processing.integrate import integral_units
from seisgate.processing.provenance import seisgate_step
from seisgate.processing.resample import anti_alias_filter

# Discrete periods users of TBDY 2018 and ASCE 7 style spectra expect to find on the grid.
ANCHOR_PERIODS = (0.02, 0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 4.0)
SUBSTEP_RATIO = 40  # newmark: sub step when dt > T / SUBSTEP_RATIO (T/10: 16 % off, P4.11)
METHODS = ("exact", "newmark")
INTERPOLATIONS = ("bandlimited", "linear")
Method = Literal["exact", "newmark"]
InputInterpolation = Literal["bandlimited", "linear"]
BETA, GAMMA = 0.25, 0.5  # newmark: average acceleration
# exact: subdivision so that a period has at least STEPS_PER_PERIOD steps. Error bounds known in
# advance for a response at the oscillator's own period: a peak between two steps is read at most
# 1 - cos(pi / 64) = 0.12 % low, and straight lines between the steps damp the input at that
# frequency by at most (pi / 64)^2 / 3 = 0.08 %.
STEPS_PER_PERIOD = 64
# ... and at most this many steps per sample: input at the Nyquist frequency is then resolved
# by 128 steps per cycle, and an oscillator stiffer than that only follows the input.
MAX_SUBDIVISION = 64
CHUNK = 2048  # input intervals processed at a time (bounds the memory of long records)


def default_periods() -> list[float]:
    """100 log spaced periods from 0.01 s to 10 s plus ANCHOR_PERIODS, sorted, unique."""
    grid = np.logspace(-2, 1, 100)
    merged = np.unique(np.round(np.concatenate([grid, ANCHOR_PERIODS]), 10))
    return [float(t) for t in merged]


DEFAULT_PERIODS = tuple(default_periods())


class ResponseSpectrum(BaseModel):
    component: Component
    original_channel: str | None = None
    periods: list[float]
    damping: float
    sd: list[float]
    sv: list[float]
    sa: list[float]
    psv: list[float]
    psa: list[float]
    input_units: Units
    acceleration_units: Units
    velocity_units: Units
    displacement_units: Units
    step: ProcessingStep


def subdivision(dt: float, period: float) -> int:
    """Steps per input interval of the exact method: the power of two (1 to MAX_SUBDIVISION) that
    gives at least STEPS_PER_PERIOD steps per period. A band is the periods sharing one value."""
    n = 1
    while n < MAX_SUBDIVISION and n * period < STEPS_PER_PERIOD * dt * (1 - 1e-9):
        n *= 2
    return n


def upsample(ag: np.ndarray, n: int, interpolation: str) -> np.ndarray:
    """`ag` at n points per interval, (npts - 1) n + 1 values from the first to the last sample."""
    if n == 1:
        return ag
    size = (ag.size - 1) * n + 1
    if interpolation == "linear":
        return np.asarray(np.interp(np.arange(size) / n, np.arange(ag.size), ag))
    return np.asarray(signal.resample_poly(ag, n, 1, window=anti_alias_filter(n, 1))[:size])


def exact_coefficients(theta: np.ndarray, zeta: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(E, B0, B1) of y[k+1] = E y[k] + B0 p[k] + B1 p[k+1] for theta = omega h, shapes (P, 2, 2),
    (P, 2), (P, 2); y = (omega^2 u, omega u') under the load p = -ag, linear over the step h.

    The Nigam and Jennings coefficients, from the exponential of the system augmented with the
    load and its slope: their closed form cancels (theta^-3) at small theta, this does not."""
    augmented = np.zeros((theta.size, 4, 4))
    augmented[:, 0, 1] = theta
    augmented[:, 1, 0] = -theta
    augmented[:, 1, 1] = -2 * zeta * theta
    augmented[:, 1, 2] = theta
    augmented[:, 2, 3] = 1.0  # p' = p1 - p0 over the unit step
    exponential = linalg.expm(augmented)
    b1 = exponential[:, :2, 3]
    return exponential[:, :2, :2], exponential[:, :2, 2] - b1, b1


class _Band:
    """The periods sharing one subdivision n. With x = (load at the n + 1 points of an interval,
    y1 and y2 at its start), the states at its n steps are x @ gain: `gain` has shape
    (P, n + 3, 2 n), y1 at steps 1..n in the first n columns and y2 in the others."""

    def __init__(
        self, load: np.ndarray, n: int, columns: np.ndarray, theta: np.ndarray, zeta: float
    ) -> None:
        self.load, self.n, self.columns = load, n, columns
        e, b0, b1 = exact_coefficients(theta, zeta)
        state = np.zeros((theta.size, 2, n + 3))  # the state after k steps in terms of x
        state[:, :, n + 1 :] = np.eye(2)
        self.gain = np.empty((theta.size, n + 3, 2 * n))
        for k in range(n):
            state = e @ state
            state[:, :, k] += b0
            state[:, :, k + 1] += b1
            self.gain[:, :, k] = state[:, 0]
            self.gain[:, :, n + k] = state[:, 1]
        self.final = state  # (P, 2, n + 3): the whole interval

    def points(self, first: int, last: int) -> np.ndarray:
        """x of the intervals first..last-1, shape (intervals, n + 3); the states still zero."""
        rows = np.arange(first, last)[:, None] * self.n + np.arange(self.n + 1)
        x = np.zeros((last - first, self.n + 3))
        x[:, : self.n + 1] = self.load[rows]
        return x


def exact_response(
    ag: np.ndarray, dt: float, periods: np.ndarray, zeta: float, interpolation: str
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """max |u|, max |u'| and max |absolute acceleration| per period (all > 0).

    One pass through time with arrays over periods: the state at the input samples follows the
    recurrence of the whole interval; the states at the subdivision points follow from it and from
    the input points of the interval by matrix products."""
    omega = 2 * np.pi / periods
    steps = np.array([subdivision(dt, period) for period in periods])
    bands = []
    for n in sorted(set(steps.tolist())):
        columns = np.flatnonzero(steps == n)
        load = -upsample(ag, n, interpolation)
        bands.append(_Band(load, n, columns, omega[columns] * dt / n, zeta))
    transition = np.empty((4, periods.size))  # whole interval: e11, e12, e21, e22
    for band in bands:
        transition[:, band.columns] = band.final[:, :, -2:].reshape(-1, 4).T
    e11, e12, e21, e22 = transition
    y1, y2 = np.zeros(periods.size), np.zeros(periods.size)
    peaks = np.zeros((3, periods.size))  # of y1, y2 and y1 + 2 zeta y2
    for first in range(0, ag.size - 1, CHUNK):
        last = min(first + CHUNK, ag.size - 1)
        points = [band.points(first, last) for band in bands]
        forcing = np.zeros((2, last - first, periods.size))
        for band, x in zip(bands, points, strict=True):
            forcing[0][:, band.columns] = x @ band.final[:, 0].T
            forcing[1][:, band.columns] = x @ band.final[:, 1].T
        states = np.empty((2, last - first + 1, periods.size))
        states[:, 0] = y1, y2
        for k in range(last - first):
            y1, y2 = e11 * y1 + e12 * y2 + forcing[0, k], e21 * y1 + e22 * y2 + forcing[1, k]
            states[0, k + 1], states[1, k + 1] = y1, y2
        for band, x in zip(bands, points, strict=True):
            for row, column in enumerate(band.columns):
                if band.n == 1:
                    u, v = states[0, 1:, column], states[1, 1:, column]
                else:
                    x[:, -2:] = states[:, :-1, column].T
                    response = x @ band.gain[row]
                    u, v = response[:, : band.n], response[:, band.n :]
                for peak, values in zip(peaks, (u, v, u + 2 * zeta * v), strict=True):
                    peak[column] = max(peak[column], np.max(values), -np.min(values))
    return peaks[0] / omega**2, peaks[1] / omega, peaks[2]


def substeps(dt: float, period: float) -> int:
    return max(1, math.ceil(SUBSTEP_RATIO * dt / period - 1e-9))


def _system(
    omega: float, zeta: float, dt: float, beta: float, gamma: float
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(A, B0, B1) of x[n+1] = A x[n] + B0 p[n] + B1 p[n+1], x = (u, v), unit mass."""
    k, c = omega**2, 2 * zeta * omega
    m_mat = np.array(
        [[1 + beta * dt**2 * k, beta * dt**2 * c], [gamma * dt * k, 1 + gamma * dt * c]]
    )
    n_mat = np.array(
        [
            [1 - (0.5 - beta) * dt**2 * k, dt - (0.5 - beta) * dt**2 * c],
            [-(1 - gamma) * dt * k, 1 - (1 - gamma) * dt * c],
        ]
    )
    inv = np.linalg.inv(m_mat)
    return (
        inv @ n_mat,
        inv @ np.array([(0.5 - beta) * dt**2, (1 - gamma) * dt]),
        inv @ np.array([beta * dt**2, gamma * dt]),
    )


def sdof_response(
    p: np.ndarray, omega: float, zeta: float, dt: float, beta: float, gamma: float
) -> tuple[np.ndarray, np.ndarray]:
    """Relative displacement and velocity of one oscillator under load p (= -ag), at rest before
    p[0]; Newmark recurrence run as a discrete state space system through lfilter."""
    a_mat, b0, b1 = _system(omega, zeta, dt, beta, gamma)
    # x[n] = xi[n] + B1 p[n];  xi[n+1] = A xi[n] + (A B1 + B0) p[n]
    b_mat = (a_mat @ b1 + b0).reshape(2, 1)
    padded = np.concatenate([[0.0], p])  # at rest, p = 0, one step before the record
    out = []
    for row in range(2):
        num, den = signal.ss2tf(
            a_mat, b_mat, np.eye(2)[row : row + 1], b1[row : row + 1].reshape(1, 1)
        )
        out.append(signal.lfilter(num[0], den, padded)[1:])
    return out[0], out[1]


def newmark_reference(
    ag: np.ndarray, dt: float, periods: np.ndarray, zeta: float, beta: float, gamma: float
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Textbook Newmark time loop vectorized over periods (no sub stepping): max |u|, max |v|,
    max |absolute acceleration|. Kept as the reference the fast path is tested against."""
    omega = 2 * np.pi / periods
    k, c = omega**2, 2 * zeta * omega
    u = np.zeros_like(omega)
    v = np.zeros_like(omega)
    a = np.zeros_like(omega)  # p[-1] = 0: at rest
    sd, sv, sa = np.zeros_like(omega), np.zeros_like(omega), np.zeros_like(omega)
    denominator = 1 + gamma * dt * c + beta * dt**2 * k
    for p_next in -ag:
        u_pred = u + dt * v + (0.5 - beta) * dt**2 * a
        v_pred = v + (1 - gamma) * dt * a
        a = (p_next - c * v_pred - k * u_pred) / denominator
        u = u_pred + beta * dt**2 * a
        v = v_pred + gamma * dt * a
        np.maximum(sd, np.abs(u), out=sd)
        np.maximum(sv, np.abs(v), out=sv)
        np.maximum(sa, np.abs(c * v + k * u), out=sa)
    return sd, sv, sa


def _check(
    ts: TimeSeries, periods: Sequence[float], damping: float, method: str, interpolation: str
) -> np.ndarray:
    if ts.units.quantity is not Quantity.ACCELERATION:
        raise ProcessingError(
            f"a response spectrum needs acceleration, got {ts.units.value} "
            f"({ts.units.quantity.value})"
        )
    if method not in METHODS:
        raise ProcessingError(f"method must be one of {METHODS}, got {method!r}")
    if interpolation not in INTERPOLATIONS:
        raise ProcessingError(
            f"input_interpolation must be one of {INTERPOLATIONS}, got {interpolation!r}"
        )
    if method == "newmark" and interpolation != "bandlimited":
        raise ProcessingError("method newmark upsamples its input band limited only")
    if not 0 <= damping < 1:
        raise ProcessingError(f"damping must be a ratio in [0, 1), got {damping}")
    grid = np.asarray(periods, dtype=float)
    if grid.ndim != 1 or grid.size == 0 or np.any(~np.isfinite(grid)) or np.any(grid < 0):
        raise ProcessingError("periods must be a non empty list of finite values >= 0 s")
    return grid


def _newmark_response(
    ag: np.ndarray, dt: float, periods: np.ndarray, zeta: float, beta: float, gamma: float
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """max |u|, max |u'| and max |absolute acceleration| per period (all > 0)."""
    sd, sv, sa = (np.zeros(periods.size) for _ in range(3))
    upsampled: dict[int, np.ndarray] = {}
    for i, period in enumerate(periods):
        n = substeps(dt, period)
        if n not in upsampled:
            upsampled[n] = (
                signal.resample_poly(ag, n, 1, window=anti_alias_filter(n, 1)) if n > 1 else ag
            )
        omega = 2 * np.pi / period
        u, v = sdof_response(-upsampled[n], omega, zeta, dt / n, beta, gamma)
        sd[i] = np.max(np.abs(u))
        sv[i] = np.max(np.abs(v))
        sa[i] = np.max(np.abs(2 * zeta * omega * v + omega**2 * u))
    return sd, sv, sa


def response_spectrum(
    ts: TimeSeries,
    periods: Sequence[float] | None = None,
    damping: float = 0.05,
    method: str = "exact",
    beta: float = BETA,
    gamma: float = GAMMA,
    input_interpolation: str = "bandlimited",
) -> ResponseSpectrum:
    """Elastic response spectrum of one acceleration component."""
    grid = _check(
        ts, DEFAULT_PERIODS if periods is None else periods, damping, method, input_interpolation
    )
    if method != "newmark" and (beta, gamma) != (BETA, GAMMA):
        raise ProcessingError("beta and gamma belong to method newmark")
    acceleration = ts.to_numpy()
    # integrate in SI for g records (no velocity unit for g), otherwise in the record's system
    si = ts.units is Units.G
    ag = acceleration * ts.units.si_factor if si else acceleration
    velocity_units = Units.M_S if si else integral_units(ts.units)
    displacement_units = integral_units(velocity_units)
    pga = float(np.max(np.abs(acceleration)))
    sd, sv, sa = (np.zeros(grid.size) for _ in range(3))
    elastic = np.flatnonzero(grid > 0)
    parameters: dict[str, Any] = {"method": method, "input_interpolation": input_interpolation}
    if method == "exact":
        rule, division = (
            f"power of two n with at least {STEPS_PER_PERIOD} steps per period, at most "
            f"{MAX_SUBDIVISION} per sample",
            subdivision,
        )
        implementation = (
            "Nigam and Jennings recurrence for piecewise linear acceleration, one pass over "
            "time for all periods"
        )
        response = exact_response(ag, ts.dt, grid[elastic], damping, input_interpolation)
    else:
        parameters |= {"beta": beta, "gamma": gamma}
        rule, division = (
            f"dt > T/{SUBSTEP_RATIO}: input upsampled by n = ceil({SUBSTEP_RATIO} dt/T) with "
            "the band limited FIR of resample.py (resample_poly)",
            substeps,
        )
        implementation = (
            "Newmark recurrence as a discrete state space system, scipy.signal.lfilter per period"
        )
        response = _newmark_response(ag, ts.dt, grid[elastic], damping, beta, gamma)
    for values, result in zip((sd, sv, sa), response, strict=True):
        values[elastic] = result
    if si:
        sa = sa / ts.units.si_factor
    sa[grid == 0] = pga  # rigid oscillator: SD = SV = 0
    used_substeps = {
        f"{period:g}": n for period in grid[elastic] if (n := division(ts.dt, period)) > 1
    }
    omegas = np.where(grid > 0, 2 * np.pi / np.where(grid > 0, grid, 1.0), 0.0)
    psv = omegas * sd
    psa = omegas**2 * sd
    if si:
        psa = psa / ts.units.si_factor
    psa = np.where(grid == 0, pga, psa)
    step = seisgate_step(
        "response_spectrum",
        {
            **parameters,
            "damping": damping,
            "n_periods": int(grid.size),
            "period_range_s": [float(grid.min()), float(grid.max())],
            "default_grid": periods is None,
            "substep_rule": rule,
            "substeps": used_substeps,
            "implementation": implementation,
        },
        library="scipy",
    )
    return ResponseSpectrum(
        component=ts.component,
        original_channel=ts.original_channel,
        periods=grid.tolist(),
        damping=damping,
        sd=sd.tolist(),
        sv=sv.tolist(),
        sa=sa.tolist(),
        psv=psv.tolist(),
        psa=psa.tolist(),
        input_units=ts.units,
        acceleration_units=ts.units,
        velocity_units=velocity_units,
        displacement_units=displacement_units,
        step=step,
    )


def response_spectra(
    record: Record,
    periods: Sequence[float] | None = None,
    damping: float = 0.05,
    method: str = "exact",
    beta: float = BETA,
    gamma: float = GAMMA,
    input_interpolation: str = "bandlimited",
) -> list[ResponseSpectrum]:
    """One spectrum per component. A measurement: the record is not changed and gains no step;
    each spectrum carries the step describing how it was computed."""
    return [
        response_spectrum(ts, periods, damping, method, beta, gamma, input_interpolation)
        for ts in record.components
    ]
