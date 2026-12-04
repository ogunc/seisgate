"""TBDY 2018 Section 2.5 compliance (docs/selection.md#tbdy-2018-compliance-rules)."""

from __future__ import annotations

import numpy as np
import pytest

from seisgate.models.errors import ProcessingError
from seisgate.models.record import Component
from seisgate.selection.compliance import ScaledSet, check_compliance, period_range_from_tp
from seisgate.selection.scaling import period_grid
from seisgate.selection.target import TBDYSpectrum
from tests.selection.support import spectrum_from

TARGET = TBDYSpectrum.from_sds_sd1(1.2, 0.5)
TP = 1.0
GRID = period_grid(*period_range_from_tp(TP))


def one_component_set(n: int, level: float = 1.0, events: int | None = None) -> list[ScaledSet]:
    """n records whose PSA is `level` times the target; event ids e0, e1, ... (3 per event by
    default)."""
    spectrum = spectrum_from(level * TARGET.evaluate(GRID), GRID)
    return [
        ScaledSet(set_id=f"r{i}", event_id=f"e{i // (events or 3)}", factor=1.0, spectra=[spectrum])
        for i in range(n)
    ]


def two_component_set(n: int, level: float, factor: float) -> list[ScaledSet]:
    h1 = spectrum_from(level * TARGET.evaluate(GRID), GRID, component=Component.H1)
    h2 = spectrum_from(level * TARGET.evaluate(GRID), GRID, component=Component.H2)
    return [
        ScaledSet(set_id=f"s{i}", event_id=f"e{i // 3}", factor=factor, spectra=[h1, h2])
        for i in range(n)
    ]


def test_period_range_from_tp() -> None:
    assert period_range_from_tp(1.0) == (0.2, 1.5)
    assert period_range_from_tp(2.0) == pytest.approx((0.4, 3.0))
    with pytest.raises(ProcessingError):
        period_range_from_tp(0.0)


def test_eleven_spectra_equal_to_target_pass_2d_at_ratio_one() -> None:
    report = check_compliance(one_component_set(11), TARGET, "2D", tp=TP)
    assert report.passed and report.status == "pass"
    assert report.controlling_ratio == pytest.approx(1.0, abs=1e-12)
    assert report.required_ratio == 1.0 and report.common_factor_to_pass == 1.0
    assert report.period_range == (0.2, 1.5) and len(report.periods) == 50
    assert [r.rule for r in report.rules] == [
        "2.5.1.3 number of records",
        "2.5.1.3 records per earthquake",
        "2.5.2.1(a) mean spectrum",
    ]
    assert report.factors == {f"r{i}": 1.0 for i in range(11)}


def test_2d_fails_slightly_below_target() -> None:
    report = check_compliance(one_component_set(11, level=0.99), TARGET, "2D", tp=TP)
    assert not report.passed and report.status == "fail"
    assert report.controlling_ratio == pytest.approx(0.99)
    assert report.common_factor_to_pass == pytest.approx(1 / 0.99)


def test_3d_needs_1_3_times_target() -> None:
    """Components equal to target / sqrt(2): SRSS equals the target, ratio 1.0 < 1.3, fails.
    Components equal to the target: SRSS = sqrt(2) target. Scaled by exactly 1.3 / sqrt(2) the
    set sits on the 1.3 limit and passes; any smaller factor fails."""
    at_target = check_compliance(two_component_set(11, 1 / np.sqrt(2), 1.0), TARGET, "3D", tp=TP)
    assert not at_target.passed and at_target.controlling_ratio == pytest.approx(1.0)
    assert at_target.common_factor_to_pass == pytest.approx(1.3)
    limit = 1.3 / np.sqrt(2)
    on_limit = check_compliance(two_component_set(11, 1.0, limit), TARGET, "3D", tp=TP)
    assert on_limit.passed and on_limit.controlling_ratio == pytest.approx(1.3, abs=1e-12)
    below = check_compliance(two_component_set(11, 1.0, limit * 0.999), TARGET, "3D", tp=TP)
    assert not below.passed
    assert below.rules[-1].rule == "2.5.2.1(b) mean SRSS spectrum"


def test_more_than_three_from_one_event_fails() -> None:
    sets = one_component_set(11, events=4)  # e0 has r0..r3
    report = check_compliance(sets, TARGET, "2D", tp=TP)
    event_rule = report.rules[1]
    assert not event_rule.passed and "e0" in event_rule.detail
    assert not report.passed and report.status == "fail"


def test_ten_records_fail_the_size_rule() -> None:
    report = check_compliance(one_component_set(10), TARGET, "2D", tp=TP)
    assert not report.rules[0].passed and "10 records, at least 11" in report.rules[0].detail
    assert report.status == "insufficient set"
    assert report.rules[2].passed  # the spectrum itself is fine


def test_explicit_range_and_bad_inputs() -> None:
    sets = one_component_set(11)
    report = check_compliance(sets, TARGET, "2D", period_range=(0.3, 1.2))
    assert report.period_range == (0.3, 1.2) and report.passed
    for kwargs in ({}, {"tp": 1.0, "period_range": (0.2, 1.5)}):
        with pytest.raises(ProcessingError, match="exactly one"):
            check_compliance(sets, TARGET, "2D", **kwargs)  # type: ignore[arg-type]
    with pytest.raises(ProcessingError, match="two horizontal"):
        check_compliance(sets, TARGET, "3D", tp=TP)
    with pytest.raises(ProcessingError, match="'2D' or '3D'"):
        check_compliance(sets, TARGET, "1D", tp=TP)  # type: ignore[arg-type]
