"""Amplitude scale factors and the scale operation (docs/selection.md#scaling).

Amplitude scaling only: one constant factor per record (or per two component set), no
spectral matching. Record PSA (ResponseSpectrum.psa, in its acceleration unit) is converted to
g explicitly before it is compared with a target in g. The factor uses the spectrum's own
periods inside the period range (at least MIN_PERIODS); selection computes spectra on
`period_grid(t_min, t_max)` so no interpolation is involved.

- method "lsq" (default): minimizes sum (ln(f S) - ln(T))^2, so ln f = mean(ln T - ln S); misfit
  is the RMS of the log residuals after scaling (dimensionless; 0.1 is about 10 % scatter).
- method "linear": minimizes sum (f S - T)^2, so f = sum(S T) / sum(S^2); misfit is the RMS of
  the relative residuals (f S - T) / T after scaling.
Bounds on the factor are the caller's business (selection), not checked here.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

import numpy as np
from pydantic import BaseModel

from seisgate.models.errors import ProcessingError
from seisgate.models.record import Record, Units
from seisgate.processing.provenance import apply, seisgate_step, with_values
from seisgate.processing.spectra import ResponseSpectrum
from seisgate.selection.target import TargetSpectrum

Method = Literal["lsq", "linear"]
METHODS = ("lsq", "linear")
GRID_POINTS = 50
MIN_PERIODS = 5
RANGE_TOLERANCE = 1e-9


class ScaleFactor(BaseModel):
    factor: float
    misfit: float
    method: Method
    period_range: tuple[float, float]
    n_periods: int
    srss: bool = False
    target_ratio: float = 1.0


def period_grid(t_min: float, t_max: float, n: int = GRID_POINTS) -> list[float]:
    """The documented scaling grid: n log spaced periods from t_min to t_max inclusive."""
    if not 0 < t_min < t_max:
        raise ProcessingError(f"period range must satisfy 0 < min < max, got {t_min}, {t_max}")
    return [float(t) for t in np.logspace(np.log10(t_min), np.log10(t_max), n)]


def psa_in_g(spectrum: ResponseSpectrum) -> np.ndarray:
    return np.asarray(spectrum.psa) * spectrum.acceleration_units.si_factor / Units.G.si_factor


def periods_in_range(periods: Sequence[float], period_range: tuple[float, float]) -> np.ndarray:
    t_min, t_max = period_range
    if not 0 < t_min < t_max:
        raise ProcessingError(f"period range must satisfy 0 < min < max, got {period_range}")
    t = np.asarray(periods)
    mask = (t >= t_min * (1 - RANGE_TOLERANCE)) & (t <= t_max * (1 + RANGE_TOLERANCE))
    if mask.sum() < MIN_PERIODS:
        raise ProcessingError(
            f"the spectrum has {int(mask.sum())} periods in {t_min:g}-{t_max:g} s; at least "
            f"{MIN_PERIODS} are needed (compute it on selection.scaling.period_grid)"
        )
    return mask


def _fit(psa: np.ndarray, target: np.ndarray, method: Method) -> tuple[float, float]:
    if np.any(psa <= 0) or np.any(target <= 0):
        raise ProcessingError("spectral ordinates must be positive to scale")
    if method == "lsq":
        log_factor = float(np.mean(np.log(target) - np.log(psa)))
        residual = np.log(psa) + log_factor - np.log(target)
        return float(np.exp(log_factor)), float(np.sqrt(np.mean(residual**2)))
    if method == "linear":
        factor = float(np.sum(psa * target) / np.sum(psa**2))
        relative = (factor * psa - target) / target
        return factor, float(np.sqrt(np.mean(relative**2)))
    raise ProcessingError(f"method must be one of {METHODS}, got {method!r}")


def scale_factor(
    record_spectrum: ResponseSpectrum,
    target: TargetSpectrum,
    period_range: tuple[float, float],
    method: Method = "lsq",
    target_ratio: float = 1.0,
) -> ScaleFactor:
    """One factor f for a single component so that f * PSA best fits target_ratio * target over
    the period range."""
    mask = periods_in_range(record_spectrum.periods, period_range)
    periods = np.asarray(record_spectrum.periods)[mask]
    goal = target_ratio * target.evaluate(periods)
    factor, misfit = _fit(psa_in_g(record_spectrum)[mask], goal, method)
    return ScaleFactor(
        factor=factor,
        misfit=misfit,
        method=method,
        period_range=period_range,
        n_periods=int(mask.sum()),
        target_ratio=target_ratio,
    )


def srss_psa(spectrum_h1: ResponseSpectrum, spectrum_h2: ResponseSpectrum) -> np.ndarray:
    """SRSS of the two horizontal PSA spectra, in g (TBDY 2018 2.5.2.1(b) resultant spectrum)."""
    if spectrum_h1.periods != spectrum_h2.periods:
        raise ProcessingError("the two component spectra must share their period grid")
    return np.sqrt(psa_in_g(spectrum_h1) ** 2 + psa_in_g(spectrum_h2) ** 2)


def scale_factor_srss(
    spectrum_h1: ResponseSpectrum,
    spectrum_h2: ResponseSpectrum,
    target: TargetSpectrum,
    period_range: tuple[float, float],
    method: Method = "lsq",
    target_ratio: float = 1.0,
) -> ScaleFactor:
    """One factor for a two component set, fitted on the SRSS of the two spectra (the same
    factor scales both components, TBDY 2018 2.5.2.1(b)). For TBDY 3D sets pass
    target_ratio=1.3."""
    srss = srss_psa(spectrum_h1, spectrum_h2)
    mask = periods_in_range(spectrum_h1.periods, period_range)
    periods = np.asarray(spectrum_h1.periods)[mask]
    factor, misfit = _fit(srss[mask], target_ratio * target.evaluate(periods), method)
    return ScaleFactor(
        factor=factor,
        misfit=misfit,
        method=method,
        period_range=period_range,
        n_periods=int(mask.sum()),
        srss=True,
        target_ratio=target_ratio,
    )


def apply_scale(record: Record, factor: float, note: str | None = None) -> Record:
    """A new Record with every component multiplied by `factor` and a "scale" step; units
    unchanged."""
    if not np.isfinite(factor) or factor <= 0:
        raise ProcessingError(f"scale factor must be positive and finite, got {factor}")
    step = seisgate_step("scale", {"factor": factor}, note=note)
    return apply(record, lambda ts: with_values(ts, ts.to_numpy() * factor), step)
