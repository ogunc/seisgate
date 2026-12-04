"""Deterministic synthetic ground motion, the one source of every synthetic record fixture.

A `Motion` is a made up three component acceleration history, defined in continuous time as an
envelope times a sum of sines with seeded random phases, so it can be sampled at any time step:

- quiet lead in (a thousandth of the strong phase), build up, strong phase, decaying coda;
- band limited: sines between F_MIN and F_MAX with a smooth acceleration source spectrum, then a
  zero phase Butterworth band-pass (the envelope would otherwise leak below F_MIN);
- zero mean over the rendered window (the band-pass removes the zero frequency exactly).

`render(motion, dt, npts, band)` samples the same underlying motion at 0.01 s or 0.005 s, each
with its own band-pass, the way two providers process one recording. `motion.pga` is the peak of
each component rendered at REFERENCE_DT with the DEFAULT_BAND; other renderings of the motion
differ from it by the (small) effect of their sampling and band-pass.

Nothing here comes from a provider record; the shapes and numbers are invented.
"""

from __future__ import annotations

import functools
from dataclasses import dataclass

import numpy as np

COMPONENTS = ("H1", "H2", "V")
REFERENCE_DT = 0.005
F_MIN, F_MAX = 0.1, 15.0  # sines, Hz
SINES = 240
QUIET = 1e-3  # level of the lead in, relative to the strong phase


@dataclass(frozen=True)
class Band:
    """Zero phase Butterworth band-pass: corners in Hz and order."""

    low: float
    high: float
    order: int = 2

    def gain(self, frequencies: np.ndarray) -> np.ndarray:
        """Amplitude of the filter applied forwards and backwards, zero at f = 0."""
        f = np.where(frequencies == 0, 1.0, frequencies)
        low = 1 / (1 + (self.low / f) ** (2 * self.order))
        high = 1 / (1 + (f / self.high) ** (2 * self.order))
        return np.where(frequencies == 0, 0.0, low * high)


DEFAULT_BAND = Band(0.05, 35.0)


@dataclass(frozen=True)
class Motion:
    """An invented motion; times in s, pga per component (H1, H2, V) in any acceleration unit."""

    seed: int
    duration: float
    pga: tuple[float, float, float]
    onset: float = 5.0
    rise: float = 4.0
    strong: float = 8.0
    decay: float = 6.0
    corner: float = 0.8  # Hz; below it the spectrum falls off, lower means longer periods

    def __post_init__(self) -> None:
        if self.onset + self.rise + self.strong >= self.duration:
            raise ValueError("the strong phase does not fit into the duration")


def envelope(motion: Motion, t: np.ndarray) -> np.ndarray:
    since = t - motion.onset
    rise = np.clip(since / motion.rise, 0, 1) ** 2
    after = np.clip(since - motion.rise - motion.strong, 0, None)
    return QUIET + (1 - QUIET) * rise * np.exp(-after / motion.decay)


def sines(motion: Motion, component: int, t: np.ndarray) -> np.ndarray:
    rng = np.random.default_rng([motion.seed, component])
    edges = np.geomspace(F_MIN, F_MAX, SINES + 1)
    frequencies = edges[:-1] + rng.random(SINES) * np.diff(edges)
    phases = rng.uniform(0, 2 * np.pi, SINES)
    source = (frequencies / motion.corner) ** 2 / (1 + (frequencies / motion.corner) ** 2)
    source /= 1 + (frequencies / 8.0) ** 4
    amplitudes = source * np.sqrt(np.diff(edges)) * rng.uniform(0.6, 1.4, SINES)
    out = np.zeros_like(t)
    for a, f, p in zip(amplitudes, frequencies, phases, strict=True):
        out += a * np.sin(2 * np.pi * f * t + p)
    return out


def shape(motion: Motion, component: int, dt: float, npts: int, band: Band) -> np.ndarray:
    t = np.arange(npts) * dt
    spectrum = np.fft.rfft(envelope(motion, t) * sines(motion, component, t))
    filtered = np.fft.irfft(spectrum * band.gain(np.fft.rfftfreq(npts, dt)), npts)
    return np.asarray(filtered)


@functools.lru_cache(maxsize=256)
def scale(motion: Motion, component: int) -> float:
    """What turns the unit shape into the requested PGA (reference rendering)."""
    npts = round(motion.duration / REFERENCE_DT)
    reference = shape(motion, component, REFERENCE_DT, npts, DEFAULT_BAND)
    return float(motion.pga[component] / np.max(np.abs(reference)))


def render(
    motion: Motion, dt: float, npts: int | None = None, band: Band = DEFAULT_BAND
) -> dict[str, np.ndarray]:
    """The three components sampled at `dt`; npts defaults to the motion's whole duration. The
    time axis always starts at the motion's t = 0, so renderings line up."""
    if npts is None:
        npts = round(motion.duration / dt)
    if npts * dt > motion.duration * (1 + 1e-9):
        raise ValueError("npts is longer than the motion")
    return {
        name: scale(motion, i) * shape(motion, i, dt, npts, band)
        for i, name in enumerate(COMPONENTS)
    }
