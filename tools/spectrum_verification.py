"""The response spectrum verification set (docs/processing.md, Verification set).

The set is fixed by rule, never by outcome: H1 of the default synthetic motion
(tools/synthetic_motion.py) with seeds 1 to 12, each sampled at dt 0.01 s and 0.005 s (24 motions),
5 % damping, seisgate's default period grid. tests/processing/test_spectrum_reference.py compares
seisgate with the pyrotd golden of the whole set (tools/record_pyrotd_golden.py).

    python -m tools.spectrum_verification [--method M] [--interpolation I]   errors per motion
    python -m tools.spectrum_verification --closed-form   pyrotd golden against the closed form

The closed form reference is independent of seisgate.processing and of pyrotd: the input of seeds
1, 2 and 3 at dt 0.01 s, zero padded like pyrotd's, is interpolated onto a very fine grid by zero
padding its Fourier spectrum, and the oscillator's exact solution for piecewise linear
acceleration is evaluated on that grid.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from scipy import signal

from seisgate.models.record import Component, TimeSeries, Units
from seisgate.processing.spectra import DEFAULT_PERIODS, response_spectrum
from tools.synthetic_motion import Motion, render

GOLDEN_PATH = (
    Path(__file__).resolve().parent.parent
    / "tests/fixtures/processing/psa_verification_set_pyrotd.json"
)
SEEDS = range(1, 13)
DTS = (0.01, 0.005)
DURATION = 60.0
PGA = (300.0, 250.0, 150.0)  # cm/s2
DAMPING = 0.05
PADDING_FACTOR = 4
CLOSED_FORM_SEEDS = (1, 2, 3)
CLOSED_FORM_DT = 0.01
FINE_STEPS_PER_PERIOD = 512
FINE_STEPS_PER_DT = 8  # at least this many fine steps per input step


@dataclass(frozen=True)
class Case:
    seed: int
    dt: float

    @property
    def key(self) -> str:
        return f"seed{self.seed:02d}_dt{self.dt:g}"

    def series(self) -> TimeSeries:
        values = render(Motion(self.seed, DURATION, PGA), self.dt)["H1"]
        return TimeSeries.from_numpy(values, dt=self.dt, units=Units.CM_S2, component=Component.H1)


def cases() -> list[Case]:
    return [Case(seed, dt) for dt in DTS for seed in SEEDS]


def load_golden() -> dict[str, np.ndarray]:
    golden = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    assert golden["periods"] == list(DEFAULT_PERIODS)
    return {key: np.array(psa) for key, psa in golden["psa"].items()}


@dataclass(frozen=True)
class Errors:
    """Absolute relative differences from a reference, as ratios; band is 0.1 to 4 s."""

    worst: float
    worst_period: float
    mean: float
    band_worst: float
    band_worst_period: float
    band_mean: float


def errors(psa: np.ndarray, reference: np.ndarray) -> Errors:
    periods = np.array(DEFAULT_PERIODS)
    relative = np.abs(psa - reference) / reference
    band = (periods >= 0.1) & (periods <= 4.0)
    inside = np.where(band, relative, 0.0)
    return Errors(
        float(relative.max()),
        float(periods[np.argmax(relative)]),
        float(relative.mean()),
        float(inside.max()),
        float(periods[np.argmax(inside)]),
        float(relative[band].mean()),
    )


def error_rows(**options: Any) -> Iterator[tuple[Case, Errors]]:
    """`options` go to response_spectrum."""
    golden = load_golden()
    for case in cases():
        psa = np.array(response_spectrum(case.series(), damping=DAMPING, **options).psa)
        yield case, errors(psa, golden[case.key])


def table(**options: Any) -> str:
    lines = [
        "| Motion | Worst | at T (s) | Mean | Worst, 0.1-4 s | at T (s) | Mean, 0.1-4 s |",
        "|--------|-------|----------|------|----------------|----------|---------------|",
    ]
    for case, e in error_rows(**options):
        lines.append(
            f"| seed {case.seed}, dt {case.dt:g} s | {e.worst:.3%} | {e.worst_period:.4g} | "
            f"{e.mean:.3%} | {e.band_worst:.3%} | {e.band_worst_period:.4g} | {e.band_mean:.3%} |"
        )
    return "\n".join(lines)


# -- closed form reference ---------------------------------------------------------------------


def fine_input(values: np.ndarray, factor: int) -> np.ndarray:
    """`values` on a grid `factor` times finer (Fourier zero padding: the band limited signal)."""
    n = values.size
    spectrum = np.fft.rfft(values)
    if n % 2 == 0:
        spectrum[-1] *= 0.5  # the Nyquist line splits between positive and negative frequency
    return np.asarray(np.fft.irfft(spectrum, n * factor) * factor)


def closed_form_sd(ag: np.ndarray, dt: float, period: float, zeta: float) -> float:
    """max |u| at the grid points; exact for acceleration that is linear between them.

    Over one step tau with load p0 + s tau (p = -ag) the solution is
    u = C + D tau + exp(-zeta w tau) (a cos wd tau + b sin wd tau), with D = s / w^2,
    C = p0 / w^2 - 2 zeta s / w^3, a = u0 - C, b = (v0 - D + zeta w a) / wd."""
    w = 2 * np.pi / period
    wd = w * np.sqrt(1 - zeta**2)
    e, c, s = np.exp(-zeta * w * dt), np.cos(wd * dt), np.sin(wd * dt)

    def step(u0: float, v0: float, p0: float, p1: float) -> tuple[float, float]:
        slope = (p1 - p0) / dt
        d = slope / w**2
        k = p0 / w**2 - 2 * zeta * slope / w**3
        a = u0 - k
        b = (v0 - d + zeta * w * a) / wd
        u1 = k + d * dt + e * (a * c + b * s)
        v1 = d + e * ((b * wd - zeta * w * a) * c - (a * wd + zeta * w * b) * s)
        return u1, v1

    # one step is linear in (u0, v0, p0, p1); eliminating v leaves a second order filter for u
    (a11, a21), (a12, a22) = step(1, 0, 0, 0), step(0, 1, 0, 0)
    (b1, d1), (b2, d2) = step(0, 0, 1, 0), step(0, 0, 0, 1)
    num = [b2, b1 - a22 * b2 + a12 * d2, a12 * d1 - a22 * b1]
    den = [1.0, -(a11 + a22), a11 * a22 - a12 * a21]
    p = -ag
    # at rest at the first sample: u[0] = 0 and u[1] = b1 p[0] + b2 p[1]
    first = b1 * p[0] + b2 * p[1]
    zi = np.array([-num[0] * p[0], first - num[0] * p[1] - num[1] * p[0]])
    u, _ = signal.lfilter(num, den, p, zi=zi)
    return float(np.max(np.abs(u)))


def closed_form_psa(ts: TimeSeries, periods: np.ndarray, zeta: float) -> np.ndarray:
    values = ts.to_numpy()
    padded = np.concatenate([values, np.zeros((PADDING_FACTOR - 1) * values.size)])
    fine: dict[int, np.ndarray] = {}
    out = []
    for period in periods:
        need = max(FINE_STEPS_PER_DT, FINE_STEPS_PER_PERIOD * ts.dt / period)
        factor = int(2 ** np.ceil(np.log2(need)))
        if factor not in fine:
            fine.clear()
            fine[factor] = fine_input(padded, factor)
        sd = closed_form_sd(fine[factor], ts.dt / factor, float(period), zeta)
        out.append((2 * np.pi / period) ** 2 * sd)
    return np.array(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--closed-form", action="store_true")
    parser.add_argument("--method")
    parser.add_argument("--interpolation")
    args = parser.parse_args(argv)
    if args.closed_form:
        golden = load_golden()
        for seed in CLOSED_FORM_SEEDS:
            case = Case(seed, CLOSED_FORM_DT)
            exact = closed_form_psa(case.series(), np.array(DEFAULT_PERIODS), DAMPING)
            e = errors(golden[case.key], exact)
            print(
                f"{case.key}: pyrotd against the closed form: worst {e.worst:.4%} at "
                f"{e.worst_period:.4g} s, mean {e.mean:.4%}; 0.1-4 s worst {e.band_worst:.4%}"
            )
        return 0
    options = {"method": args.method, "input_interpolation": args.interpolation}
    print(table(**{key: value for key, value in options.items() if value}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
