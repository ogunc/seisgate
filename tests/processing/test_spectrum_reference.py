"""Response spectrum cross check against pyrotd (docs/processing.md#verification).

tests/fixtures/processing/psa_verification_set_pyrotd.json holds the 5 % damped PSA of the 24
motions of tools/spectrum_verification.py on the default grid, computed once by pyrotd (version and
settings in the file; recorded by tools/record_pyrotd_golden.py). The set is fixed by rule (seeds 1
to 12, two time steps), never by outcome: do not drop a motion or a period. The golden of the real
4615 is in the private folder. pyrotd is not a dependency: these tests only read the goldens.
"""

from __future__ import annotations

import json

import numpy as np
import pytest

from seisgate.models.record import Record
from seisgate.processing.intensity import intensity_measures
from seisgate.processing.spectra import DEFAULT_PERIODS, response_spectrum
from seisgate.providers import get_provider
from tests.support import load_fixture, load_real_fixture, needs_real_fixtures
from tools.spectrum_verification import (
    DAMPING,
    GOLDEN_PATH,
    Case,
    cases,
    errors,
    load_golden,
)

# The whole verification set, method exact.
SET_TOLERANCE_ALL = 0.01
SET_TOLERANCE_BAND = 0.005  # 0.1 s <= T <= 4 s
# The real record.
TOLERANCE_ALL = 0.02
TOLERANCE_BAND = 0.01  # 0.1 s <= T <= 4 s


def test_golden_is_the_whole_set() -> None:
    golden = json.loads(load_fixture("processing", GOLDEN_PATH.name))
    assert golden["reference"] == {"package": "pyrotd", "version": "0.6.1"}
    assert golden["units"] == "cm/s2"
    assert golden["periods"] == list(DEFAULT_PERIODS)
    assert list(golden["psa"]) == [case.key for case in cases()]
    assert [(c.seed, c.dt) for c in cases()] == [
        (seed, dt) for dt in (0.01, 0.005) for seed in range(1, 13)
    ]
    assert all(len(psa) == len(DEFAULT_PERIODS) for psa in golden["psa"].values())


@pytest.mark.parametrize("case", cases(), ids=lambda case: case.key)
def test_psa_agrees_with_pyrotd(case: Case) -> None:
    psa = np.array(response_spectrum(case.series(), damping=DAMPING).psa)
    found = errors(psa, load_golden()[case.key])
    assert found.worst <= SET_TOLERANCE_ALL, found
    assert found.band_worst <= SET_TOLERANCE_BAND, found


@needs_real_fixtures
def test_real_psa_agrees_with_pyrotd() -> None:
    golden = json.loads(load_real_fixture("processing", "psa_4615_h1_pyrotd.json"))
    assert golden["reference"] == {"package": "pyrotd", "version": "0.6.1"}
    assert golden["units"] == "cm/s2"
    assert golden["periods"] == list(DEFAULT_PERIODS)
    raw = load_real_fixture("tadas", "record_4615.zip")
    record = get_provider("tadas").parse(raw, "asc2-zip")
    psa = np.array(response_spectrum(record.components[0], damping=DAMPING).psa)
    found = errors(psa, np.array(golden["psa"]))
    assert found.worst <= TOLERANCE_ALL, found
    assert found.band_worst <= TOLERANCE_BAND, found


def test_measures_agree_with_search_row(tadas_long: Record) -> None:
    """The values of this record in its search row (search_small.json). For the real 4615 they are
    AFAD's own; for the synthetic 9901 they were computed by seisgate when the fixture was made.

    sa1, sa2, sa3 carry no period in the TADAS response; their values match seisgate's SA at
    0.3, 1.0 and 3.0 s, so those periods are inferred (docs/processing.md#verification)."""
    station = tadas_long.metadata.station_code
    load = load_real_fixture if station == "4615" else load_fixture
    rows = json.loads(load("tadas", "search_small.json"))
    row = next(r for r in rows if r["stationCode"] == station)
    record = tadas_long
    measures = {c.original_channel: c for c in intensity_measures(record).components}
    suffix = {"HNE": "e", "HNN": "n", "HNZ": "u"}
    for channel, m in measures.items():
        s = suffix[channel]
        assert m.arias.value * 100 == pytest.approx(row[f"arias{s}"], rel=1e-5)  # cm/s
        assert m.d5_95.duration_s == pytest.approx(row[f"t90{s}"], abs=0.01)
        ts = next(c for c in record.components if c.original_channel == channel)
        sa = response_spectrum(ts, [0.3, 1.0, 3.0]).sa
        for value, key in zip(sa, ("sa1", "sa2", "sa3"), strict=True):
            assert value == pytest.approx(row[f"{key}{s}"], rel=0.015), f"{channel} {key}"
    largest = {
        name: max(getattr(m, name).value for m in measures.values()) for name in ("pgv", "pgd")
    }  # the row holds one value per record, the largest component (H1 on the real 4615)
    assert largest["pgv"] == pytest.approx(row["pgv"], rel=0.005)
    assert largest["pgd"] == pytest.approx(row["pgd"], rel=0.001)
    assert max(m.pga.value for m in measures.values()) == pytest.approx(row["pga"], rel=0.01)
