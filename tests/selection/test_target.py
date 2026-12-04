"""TBDY 2018 target spectra (docs/selection.md#target-spectra).

Expected values are worked out by hand from TBDY 2018 Eq. (2.2), (2.3), (2.5), (2.6) and
Tables 2.1, 2.2 (Resmî Gazete, 18 March 2018); docs/selection.md#verification lists them next
to seisgate's output.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from seisgate.models.errors import ProcessingError
from seisgate.selection.target import (
    TBDYSpectrum,
    UserSpectrum,
    site_coefficient_f1,
    site_coefficient_fs,
)

# (SDS, SD1) -> {T: Sae(T)} by hand. Set 1: TA = 0.2*0.5/1.2 = 1/12 s, TB = 0.5/1.2 = 5/12 s.
# Set 2: TA = 0.2*0.2/0.6 = 1/15 s, TB = 0.2/0.6 = 1/3 s. TL = 6 s for both.
HORIZONTAL = {
    (1.2, 0.5): {
        0.0: 0.4 * 1.2,  # 0.48
        1 / 12: 1.2,  # TA
        5 / 12: 1.2,  # TB
        1.0: 0.5,  # SD1 / 1.0
        6.0: 0.5 / 6,  # TL: 0.083333
        8.0: 0.5 * 6 / 64,  # SD1 TL / T^2: 0.046875
        0.05: (0.4 + 0.6 * 0.05 * 12) * 1.2,  # rising branch: 0.912
    },
    (0.6, 0.2): {
        0.0: 0.24,
        1 / 15: 0.6,
        1 / 3: 0.6,
        1.0: 0.2,
        6.0: 0.2 / 6,  # 0.033333
        8.0: 0.2 * 6 / 64,  # 0.01875
    },
}
# Vertical for set 1: TAD = TA/3 = 1/36 s, TBD = TB/3 = 5/36 s, TLD = TL/2 = 3 s.
VERTICAL = {
    0.0: 0.32 * 1.2,  # 0.384
    1 / 36: 0.8 * 1.2,  # TAD: 0.96
    5 / 36: 0.96,  # TBD
    1.0: 0.96 * (5 / 36) / 1.0,  # 0.133333
    3.0: 0.96 * (5 / 36) / 3.0,  # TLD: 0.044444
}


@pytest.mark.parametrize(("sds", "sd1"), list(HORIZONTAL))
def test_horizontal_hand_ordinates(sds: float, sd1: float) -> None:
    spectrum = TBDYSpectrum.from_sds_sd1(sds, sd1)
    expected = HORIZONTAL[(sds, sd1)]
    values = spectrum.evaluate(list(expected))
    for (period, value), got in zip(expected.items(), values, strict=True):
        assert got == pytest.approx(value, rel=1e-12), f"T={period}"
    assert spectrum.units == "g"
    assert spectrum.ta == pytest.approx(0.2 * sd1 / sds) and spectrum.tb == pytest.approx(sd1 / sds)


def test_horizontal_is_continuous_at_corners() -> None:
    spectrum = TBDYSpectrum.from_sds_sd1(1.2, 0.5)
    for corner in (spectrum.ta, spectrum.tb, spectrum.tl):
        below, at, above = spectrum.evaluate([corner * (1 - 1e-9), corner, corner * (1 + 1e-9)])
        assert below == pytest.approx(at, rel=1e-6) and above == pytest.approx(at, rel=1e-6)


def test_vertical_anchor_points() -> None:
    vertical = TBDYSpectrum.from_sds_sd1(1.2, 0.5).vertical()
    assert (vertical.tad, vertical.tbd, vertical.tld) == pytest.approx((1 / 36, 5 / 36, 3.0))
    values = vertical.evaluate(list(VERTICAL))
    for (period, value), got in zip(VERTICAL.items(), values, strict=True):
        assert got == pytest.approx(value, rel=1e-12), f"T={period}"
    beyond = vertical.evaluate([3.5, 10.0])
    assert np.all(np.isnan(beyond))  # 2.3.5 defines SaeD only up to TLD


@pytest.mark.parametrize(
    ("site_class", "ss", "fs"),
    [("ZA", 0.25, 0.8), ("ZB", 1.0, 0.9), ("ZC", 0.75, 1.2), ("ZD", 0.5, 1.4), ("ZD", 1.25, 1.0),
     ("ZE", 0.25, 2.4), ("ZE", 1.5, 0.8),
     ("ZD", 0.6, 1.4 + (1.2 - 1.4) * (0.6 - 0.5) / 0.25),  # interpolated: 1.32
     ("ZE", 0.1, 2.4), ("ZE", 2.0, 0.8)],  # end columns read SS <= 0.25 and SS >= 1.50
)  # fmt: skip
def test_table_2_1(site_class: str, ss: float, fs: float) -> None:
    assert site_coefficient_fs(ss, site_class) == pytest.approx(fs, rel=1e-12)


@pytest.mark.parametrize(
    ("site_class", "s1", "f1"),
    [("ZA", 0.1, 0.8), ("ZB", 0.6, 0.8), ("ZC", 0.6, 1.4), ("ZD", 0.2, 2.2), ("ZE", 0.3, 2.8),
     ("ZE", 0.45, 2.3),  # interpolated between 2.4 (0.40) and 2.2 (0.50)
     ("ZD", 0.05, 2.4), ("ZE", 0.9, 2.0)],
)  # fmt: skip
def test_table_2_2(site_class: str, s1: float, f1: float) -> None:
    assert site_coefficient_f1(s1, site_class) == pytest.approx(f1, rel=1e-12)


def test_from_ss_s1() -> None:
    """ZC, SS = 1.0, S1 = 0.3: FS = 1.2, F1 = 1.5, SDS = 1.2, SD1 = 0.45 (Eq. 2.1)."""
    spectrum = TBDYSpectrum.from_ss_s1(1.0, 0.3, "zc")
    assert (spectrum.fs, spectrum.f1) == (1.2, 1.5)
    assert spectrum.sds == pytest.approx(1.2) and spectrum.sd1 == pytest.approx(0.45)
    assert spectrum.describe()["site_class"] == "ZC"


def test_zf_and_unknown_class_raise() -> None:
    with pytest.raises(ProcessingError, match=r"ZF.*2\.3\.3\.2"):
        TBDYSpectrum.from_ss_s1(1.0, 0.3, "ZF")
    with pytest.raises(ProcessingError, match="unknown site class"):
        site_coefficient_fs(1.0, "ZX")


@pytest.mark.parametrize(("sds", "sd1"), [(0.0, 0.5), (1.0, -0.1), (0.1, 1.0)])
def test_invalid_parameters(sds: float, sd1: float) -> None:
    with pytest.raises(ProcessingError):
        TBDYSpectrum.from_sds_sd1(sds, sd1)


def test_user_spectrum_log_log() -> None:
    spectrum = UserSpectrum.from_pairs([0.1, 1.0, 10.0], [1.0, 0.5, 0.05])
    # log-log: halfway in log T between 0.1 and 1.0 is sqrt(0.1); ordinate sqrt(1.0 * 0.5)
    assert spectrum.evaluate([math.sqrt(0.1)])[0] == pytest.approx(math.sqrt(0.5), rel=1e-12)
    assert spectrum.evaluate([0.1, 1.0, 10.0]).tolist() == pytest.approx([1.0, 0.5, 0.05])
    assert spectrum.units == "g"


def test_user_spectrum_units_zero_period_and_range() -> None:
    cm = UserSpectrum.from_pairs([0.0, 0.2, 2.0], [490.3325, 980.665, 98.0665], units="cm/s2")
    assert cm.evaluate([0.0, 0.1, 0.2]).tolist() == pytest.approx([0.5, 0.75, 1.0])
    with pytest.raises(ProcessingError, match="no extrapolation"):
        cm.evaluate([3.0])
    for periods, ordinates, units in (
        ([1.0], [0.5], "g"),
        ([1.0, 0.5], [0.5, 0.4], "g"),
        ([0.1, 1.0], [0.5, -1.0], "g"),
        ([0.1, 1.0], [0.5, 0.4], "cm/s"),
    ):
        with pytest.raises(ProcessingError):
            UserSpectrum.from_pairs(periods, ordinates, units)


def test_user_spectrum_periods_at_the_knots_within_tolerance() -> None:
    """A period a hair below the first knot (np.logspace gives 0.19999999999999998 for 0.2)
    takes the knot value; it was left uninitialised before this test existed."""
    spectrum = UserSpectrum.from_pairs([0.2, 1.5], [0.8, 0.3])
    below, above = 0.2 * (1 - 1e-15), 1.5 * (1 + 1e-15)
    assert spectrum.evaluate([below, above]).tolist() == pytest.approx([0.8, 0.3], rel=1e-12)
