"""The generator behind every synthetic record fixture (tools/synthetic_motion.py)."""

from __future__ import annotations

import numpy as np
import pytest

from tools.synthetic_motion import (
    COMPONENTS,
    DEFAULT_BAND,
    F_MAX,
    REFERENCE_DT,
    Band,
    Motion,
    render,
    scale,
)

MOTION = Motion(seed=7, duration=60.0, pga=(300.0, 250.0, 120.0))


def test_deterministic_and_seeded() -> None:
    first = render(MOTION, 0.01)
    scale.cache_clear()
    again = render(MOTION, 0.01)
    other = render(Motion(seed=8, duration=60.0, pga=MOTION.pga), 0.01)
    for name in COMPONENTS:
        assert np.array_equal(first[name], again[name])
        assert not np.allclose(first[name], other[name])
    assert not np.allclose(first["H1"] / 300, first["H2"] / 250)  # components differ


def test_requested_pga_dt_and_npts() -> None:
    for dt, expected in ((0.01, 6000), (0.005, 12000)):
        for values in render(MOTION, dt).values():
            assert values.size == expected
    assert render(MOTION, 0.01, npts=4321)["V"].size == 4321
    reference = render(MOTION, REFERENCE_DT)
    for name, pga in zip(COMPONENTS, MOTION.pga, strict=True):
        assert np.max(np.abs(reference[name])) == pytest.approx(pga, rel=1e-12)


def test_renderings_show_the_same_motion() -> None:
    """0.01 s and 0.005 s samples coincide where both exist, up to the band-pass differences."""
    coarse, fine = render(MOTION, 0.01), render(MOTION, 0.005)
    for name, pga in zip(COMPONENTS, MOTION.pga, strict=True):
        assert np.max(np.abs(coarse[name] - fine[name][::2])) < 1e-3 * pga
        assert np.max(np.abs(coarse[name])) == pytest.approx(pga, rel=0.05)
    other = render(MOTION, 0.005, band=Band(0.04, 30.0, 1))
    for name in COMPONENTS:
        assert not np.allclose(other[name], fine[name])
        assert np.max(np.abs(other[name])) == pytest.approx(np.max(np.abs(fine[name])), rel=0.1)


def test_zero_mean_and_band_limited() -> None:
    dt = 0.005
    for values in render(MOTION, dt).values():
        peak = np.max(np.abs(values))
        assert abs(values.mean()) < 1e-12 * peak
        power = np.abs(np.fft.rfft(values)) ** 2
        f = np.fft.rfftfreq(values.size, dt)
        assert power[f > 1.5 * F_MAX].sum() < 1e-6 * power.sum()
        assert power[f < 0.5 * DEFAULT_BAND.low].sum() < 1e-3 * power.sum()


def test_quiet_lead_in_build_up_strong_phase_and_coda() -> None:
    dt = 0.01
    rms = []
    for start, end in ((1.0, 4.0), (6.0, 8.0), (9.0, 17.0), (30.0, 40.0), (50.0, 58.0)):
        part = render(MOTION, dt)["H1"][int(start / dt) : int(end / dt)]
        rms.append(float(np.sqrt(np.mean(part**2))))
    lead, build, strong, coda, end = rms
    assert lead < 0.02 * strong and lead < build < strong
    assert end < coda < 0.2 * strong


def test_refuses_impossible_requests() -> None:
    with pytest.raises(ValueError, match="longer than the motion"):
        render(MOTION, 0.01, npts=6001)
    with pytest.raises(ValueError, match="does not fit"):
        Motion(seed=1, duration=10.0, pga=(1.0, 1.0, 1.0))
