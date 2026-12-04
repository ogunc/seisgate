"""Target spectra: TBDY 2018 elastic design spectra and user defined spectra
(docs/selection.md#target-spectra).

TBDY 2018 (Türkiye Bina Deprem Yönetmeliği, Resmî Gazete 18 March 2018), Section 2.3:
- Eq. (2.1), 2.3.2.2:  SDS = SS FS,  SD1 = S1 F1
- 2.3.3.1, Tables 2.1 and 2.2: site coefficients FS and F1 by site class (ZA to ZE); "linear
  interpolation may be used for intermediate values" of SS and S1. Outside the tabulated range
  the end columns apply (they read SS <= 0.25, SS >= 1.50, S1 <= 0.10, S1 >= 0.60).
- 2.3.3.2: ZF requires a site specific response analysis (16.5): no coefficients.
- 2.3.4.1, Eq. (2.2) and (2.3): horizontal elastic design spectrum Sae(T) in g with
  TA = 0.2 SD1/SDS, TB = SD1/SDS and TL = 6 s (the code says TL shall be taken as 6 s).
- 2.3.5, Eq. (2.5) and (2.6): vertical elastic design spectrum SaeD(T) in g with TAD = TA/3,
  TBD = TB/3, TLD = TL/2. The code defines it only for 0 <= T <= TLD; seisgate returns NaN
  beyond TLD rather than inventing a branch.
All ordinates are in g; every target exposes `evaluate(periods) -> ndarray` in g and `units`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

import numpy as np

from seisgate.models.errors import ProcessingError
from seisgate.models.record import Quantity, Units

# Table 2.1, short period site coefficient FS, columns SS = 0.25 (<=), 0.50, 0.75, 1.00, 1.25,
# 1.50 (>=).
SS_COLUMNS = (0.25, 0.50, 0.75, 1.00, 1.25, 1.50)
FS_TABLE = {
    "ZA": (0.8, 0.8, 0.8, 0.8, 0.8, 0.8),
    "ZB": (0.9, 0.9, 0.9, 0.9, 0.9, 0.9),
    "ZC": (1.3, 1.3, 1.2, 1.2, 1.2, 1.2),
    "ZD": (1.6, 1.4, 1.2, 1.1, 1.0, 1.0),
    "ZE": (2.4, 1.7, 1.3, 1.1, 0.9, 0.8),
}
# Table 2.2, 1.0 s site coefficient F1, columns S1 = 0.10 (<=), 0.20, 0.30, 0.40, 0.50,
# 0.60 (>=).
S1_COLUMNS = (0.10, 0.20, 0.30, 0.40, 0.50, 0.60)
F1_TABLE = {
    "ZA": (0.8, 0.8, 0.8, 0.8, 0.8, 0.8),
    "ZB": (0.8, 0.8, 0.8, 0.8, 0.8, 0.8),
    "ZC": (1.5, 1.5, 1.5, 1.5, 1.5, 1.4),
    "ZD": (2.4, 2.2, 2.0, 1.9, 1.8, 1.7),
    "ZE": (4.2, 3.3, 2.8, 2.4, 2.2, 2.0),
}
SITE_CLASSES = ("ZA", "ZB", "ZC", "ZD", "ZE", "ZF")
TL_TBDY = 6.0  # 2.3.4.1: TL = 6 s
# Periods the target-spectrum CLI prints by default (T = 0, corners of common spectra).
ANCHOR_PERIODS_TABLE = (
    0.0,
    0.02,
    0.05,
    0.1,
    0.2,
    0.3,
    0.5,
    0.75,
    1.0,
    1.5,
    2.0,
    3.0,
    4.0,
    6.0,
    8.0,
)


class TargetSpectrum(Protocol):
    @property
    def units(self) -> str: ...

    def evaluate(self, periods: Sequence[float] | np.ndarray) -> np.ndarray: ...

    def describe(self) -> dict[str, Any]: ...


def _site_class(site_class: str) -> str:
    code = site_class.strip().upper()
    if code == "ZF":
        raise ProcessingError(
            "site class ZF: TBDY 2018 2.3.3.2 requires a site specific response analysis "
            "(16.5); no FS or F1 coefficients exist"
        )
    if code not in FS_TABLE:
        raise ProcessingError(f"unknown site class {site_class!r}; one of {SITE_CLASSES}")
    return code


def site_coefficient_fs(ss: float, site_class: str) -> float:
    """FS from Table 2.1, linear interpolation in SS (2.3.3.1)."""
    if ss < 0:
        raise ProcessingError(f"SS must be >= 0, got {ss}")
    return float(np.interp(ss, SS_COLUMNS, FS_TABLE[_site_class(site_class)]))


def site_coefficient_f1(s1: float, site_class: str) -> float:
    """F1 from Table 2.2, linear interpolation in S1 (2.3.3.1)."""
    if s1 < 0:
        raise ProcessingError(f"S1 must be >= 0, got {s1}")
    return float(np.interp(s1, S1_COLUMNS, F1_TABLE[_site_class(site_class)]))


def _periods(periods: Sequence[float] | np.ndarray) -> np.ndarray:
    grid = np.asarray(periods, dtype=float)
    if np.any(~np.isfinite(grid)) or np.any(grid < 0):
        raise ProcessingError("periods must be finite and >= 0 s")
    return grid


@dataclass(frozen=True)
class TBDYSpectrum:
    """TBDY 2018 horizontal elastic design spectrum (Eq. 2.2), ordinates in g."""

    sds: float
    sd1: float
    tl: float = TL_TBDY
    site_class: str | None = None
    ss: float | None = None
    s1: float | None = None
    fs: float | None = None
    f1: float | None = None
    units: str = field(default="g", init=False)

    def __post_init__(self) -> None:
        if not (self.sds > 0 and self.sd1 > 0 and self.tl > 0):
            raise ProcessingError("SDS, SD1 and TL must be positive")
        if self.tb >= self.tl:
            raise ProcessingError(f"TB = SD1/SDS = {self.tb:g} s must be below TL = {self.tl:g} s")

    @classmethod
    def from_sds_sd1(cls, sds: float, sd1: float, tl: float = TL_TBDY) -> TBDYSpectrum:
        return cls(sds=sds, sd1=sd1, tl=tl)

    @classmethod
    def from_ss_s1(cls, ss: float, s1: float, site_class: str, tl: float = TL_TBDY) -> TBDYSpectrum:
        """Eq. (2.1) with FS and F1 from Tables 2.1 and 2.2."""
        fs, f1 = site_coefficient_fs(ss, site_class), site_coefficient_f1(s1, site_class)
        return cls(
            sds=ss * fs,
            sd1=s1 * f1,
            tl=tl,
            site_class=site_class.strip().upper(),
            ss=ss,
            s1=s1,
            fs=fs,
            f1=f1,
        )

    @property
    def ta(self) -> float:
        return 0.2 * self.sd1 / self.sds  # Eq. (2.3)

    @property
    def tb(self) -> float:
        return self.sd1 / self.sds  # Eq. (2.3)

    def evaluate(self, periods: Sequence[float] | np.ndarray) -> np.ndarray:
        """Sae(T) in g, Eq. (2.2)."""
        t = _periods(periods)
        return np.select(
            [t <= self.ta, t <= self.tb, t <= self.tl],
            [
                (0.4 + 0.6 * t / self.ta) * self.sds,
                np.full_like(t, self.sds),
                self.sd1 / np.where(t > 0, t, 1.0),
            ],
            default=self.sd1 * self.tl / np.where(t > 0, t, 1.0) ** 2,
        )

    def vertical(self) -> TBDYVerticalSpectrum:
        return TBDYVerticalSpectrum(self)

    def describe(self) -> dict[str, Any]:
        info: dict[str, Any] = {
            "type": "TBDY 2018 horizontal elastic design spectrum (2.3.4, Eq. 2.2)",
            "SDS": self.sds,
            "SD1": self.sd1,
            "TA": self.ta,
            "TB": self.tb,
            "TL": self.tl,
            "units": self.units,
        }
        if self.site_class is not None:
            info.update(
                {"SS": self.ss, "S1": self.s1, "site_class": self.site_class, "FS": self.fs,
                 "F1": self.f1}
            )  # fmt: skip
        return info


@dataclass(frozen=True)
class TBDYVerticalSpectrum:
    """TBDY 2018 vertical elastic design spectrum (2.3.5, Eq. 2.5 and 2.6), in g. Defined for
    0 <= T <= TLD only; NaN beyond."""

    horizontal: TBDYSpectrum
    units: str = field(default="g", init=False)

    @property
    def tad(self) -> float:
        return self.horizontal.ta / 3  # Eq. (2.6)

    @property
    def tbd(self) -> float:
        return self.horizontal.tb / 3  # Eq. (2.6)

    @property
    def tld(self) -> float:
        return self.horizontal.tl / 2  # Eq. (2.6)

    def evaluate(self, periods: Sequence[float] | np.ndarray) -> np.ndarray:
        t = _periods(periods)
        sds = self.horizontal.sds
        return np.select(
            [t <= self.tad, t <= self.tbd, t <= self.tld],
            [
                (0.32 + 0.48 * t / self.tad) * sds,
                np.full_like(t, 0.8 * sds),
                0.8 * sds * self.tbd / np.where(t > 0, t, 1.0),
            ],
            default=np.nan,
        )

    def describe(self) -> dict[str, Any]:
        return {
            "type": "TBDY 2018 vertical elastic design spectrum (2.3.5, Eq. 2.5)",
            "SDS": self.horizontal.sds,
            "TAD": self.tad,
            "TBD": self.tbd,
            "TLD": self.tld,
            "defined_up_to_s": self.tld,
            "units": self.units,
        }


@dataclass(frozen=True)
class UserSpectrum:
    """A spectrum from (period, ordinate) pairs, interpolated log-log, returned in g.

    Periods strictly increasing and >= 0, ordinates > 0, in `units` (an acceleration unit, g
    by default). A leading T = 0 point is joined linearly to the next period (log 0 does not
    exist). No extrapolation: periods outside the given range raise."""

    periods: tuple[float, ...]
    ordinates: tuple[float, ...]
    input_units: str = "g"
    units: str = field(default="g", init=False)

    def __post_init__(self) -> None:
        t, s = np.asarray(self.periods, float), np.asarray(self.ordinates, float)
        if t.ndim != 1 or t.size < 2 or t.size != s.size:
            raise ProcessingError("a user spectrum needs at least two (period, ordinate) pairs")
        if np.any(~np.isfinite(t)) or t[0] < 0 or np.any(np.diff(t) <= 0):
            raise ProcessingError("user spectrum periods must be >= 0 and strictly increasing")
        if np.any(~np.isfinite(s)) or np.any(s <= 0):
            raise ProcessingError("user spectrum ordinates must be positive")
        try:
            unit = Units(self.input_units)
        except ValueError:
            raise ProcessingError(f"unknown unit {self.input_units!r}") from None
        if unit.quantity is not Quantity.ACCELERATION:
            raise ProcessingError(f"spectral ordinates must be accelerations, got {unit.value}")

    @classmethod
    def from_pairs(
        cls, periods: Sequence[float], ordinates: Sequence[float], units: str = "g"
    ) -> UserSpectrum:
        return cls(tuple(float(p) for p in periods), tuple(float(o) for o in ordinates), units)

    def evaluate(self, periods: Sequence[float] | np.ndarray) -> np.ndarray:
        grid = _periods(periods)
        t, s = np.asarray(self.periods), np.asarray(self.ordinates)
        if grid.size and (grid.min() < t[0] - 1e-12 or grid.max() > t[-1] + 1e-12):
            raise ProcessingError(
                f"user spectrum is defined for {t[0]:g} to {t[-1]:g} s; no extrapolation"
            )
        # periods within the tolerance just outside the knots are clamped onto them
        grid = np.clip(grid, t[0], t[-1])
        g_factor = Units(self.input_units).si_factor / Units.G.si_factor
        out = np.zeros_like(grid)
        positive = t > 0
        tp, sp = t[positive], s[positive]
        in_log = grid >= tp[0]
        out[in_log] = np.exp(np.interp(np.log(grid[in_log]), np.log(tp), np.log(sp)))
        if not positive[0]:  # T = 0 point: linear up to the first positive period
            out[~in_log] = np.interp(grid[~in_log], [0.0, tp[0]], [s[0], sp[0]])
        return out * g_factor

    def describe(self) -> dict[str, Any]:
        return {
            "type": "user defined spectrum, log-log interpolation",
            "n_points": len(self.periods),
            "period_range_s": [self.periods[0], self.periods[-1]],
            "input_units": self.input_units,
            "units": self.units,
        }
