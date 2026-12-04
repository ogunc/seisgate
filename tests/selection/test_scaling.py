"""Amplitude scale factors (docs/selection.md#scaling)."""

from __future__ import annotations

from collections.abc import Callable

import numpy as np
import pytest

from seisgate.models.errors import ProcessingError
from seisgate.models.record import Record, StepSource, Units
from seisgate.processing.spectra import response_spectrum
from seisgate.selection.scaling import (
    apply_scale,
    period_grid,
    scale_factor,
    scale_factor_srss,
    srss_psa,
)
from seisgate.selection.target import TBDYSpectrum, UserSpectrum
from tests.selection.support import spectrum_from
from tests.support import TADAS_LONG_PGA

Loader = Callable[[str, str], bytes]
TARGET = TBDYSpectrum.from_sds_sd1(1.2, 0.5)
RANGE = (0.2, 1.5)


@pytest.fixture
def grid() -> list[float]:
    return period_grid(*RANGE)


def test_period_grid() -> None:
    grid = period_grid(0.2, 1.5)
    assert len(grid) == 50 and grid[0] == pytest.approx(0.2) and grid[-1] == pytest.approx(1.5)
    assert np.allclose(np.diff(np.log(grid)), np.log(1.5 / 0.2) / 49)


@pytest.mark.parametrize("method", ["lsq", "linear"])
def test_identity_and_double(grid: list[float], method: str) -> None:
    same = spectrum_from(TARGET.evaluate(grid), grid)
    result = scale_factor(same, TARGET, RANGE, method=method)  # type: ignore[arg-type]
    assert abs(result.factor - 1.0) <= 1e-12 and result.misfit <= 1e-12
    double = spectrum_from(2 * TARGET.evaluate(grid), grid, units=Units.CM_S2)
    result = scale_factor(double, TARGET, RANGE, method=method)  # type: ignore[arg-type]
    assert result.factor == pytest.approx(0.5, abs=1e-12) and result.misfit <= 1e-12
    assert result.n_periods == 50 and result.method == method


def test_lsq_and_linear_differ_on_a_shape_mismatch(grid: list[float]) -> None:
    tilted = spectrum_from(TARGET.evaluate(grid) * np.linspace(0.5, 2.0, len(grid)), grid)
    lsq = scale_factor(tilted, TARGET, RANGE, method="lsq")
    linear = scale_factor(tilted, TARGET, RANGE, method="linear")
    assert lsq.misfit > 0.1 and linear.misfit > 0.1 and lsq.factor != pytest.approx(linear.factor)


def test_srss_pair(grid: list[float]) -> None:
    """Two components each equal to the target: SRSS is sqrt(2) times the target."""
    h = spectrum_from(TARGET.evaluate(grid), grid)
    assert srss_psa(h, h) == pytest.approx(np.sqrt(2) * TARGET.evaluate(grid))
    plain = scale_factor_srss(h, h, TARGET, RANGE)
    assert plain.factor == pytest.approx(1 / np.sqrt(2), abs=1e-12) and plain.srss
    tbdy_3d = scale_factor_srss(h, h, TARGET, RANGE, target_ratio=1.3)
    assert tbdy_3d.factor == pytest.approx(1.3 / np.sqrt(2), abs=1e-12)
    assert tbdy_3d.misfit <= 1e-12


def test_range_needs_periods(grid: list[float]) -> None:
    h = spectrum_from(TARGET.evaluate(grid), grid)
    with pytest.raises(ProcessingError, match="at least 5"):
        scale_factor(h, TARGET, (2.0, 3.0))
    with pytest.raises(ProcessingError, match="0 < min < max"):
        scale_factor(h, TARGET, (1.5, 0.2))


def test_user_target(grid: list[float]) -> None:
    user = UserSpectrum.from_pairs([0.1, 2.0], [1.0, 1.0])
    result = scale_factor(spectrum_from(np.full(len(grid), 0.25), grid), user, RANGE)
    assert result.factor == pytest.approx(4.0)


def test_apply_scale_on_tadas_record(tadas_long: Record) -> None:
    record = tadas_long
    pga = TADAS_LONG_PGA[str(record.metadata.station_code)]["H1"]
    scaled = apply_scale(record, 2.0)
    for before, after in zip(record.components, scaled.components, strict=True):
        assert max(abs(v) for v in after.values) == pytest.approx(
            2 * max(abs(v) for v in before.values), rel=1e-15
        )
        assert after.units is before.units is Units.CM_S2
    step = scaled.processing[-1]
    assert (step.operation, step.source, step.parameters) == (
        "scale",
        StepSource.SEISGATE,
        {"factor": 2.0},
    )
    assert scaled.processing[:-1] == record.processing  # input provenance kept, input unchanged
    assert response_spectrum(scaled.components[0], [0.0]).psa[0] == pytest.approx(2 * pga, rel=1e-6)
    for bad in (0.0, -1.0, float("nan")):
        with pytest.raises(ProcessingError):
            apply_scale(record, bad)
