"""Cross check: TADAS and ESM records of the same ground motion agree, offline.

  synthetic  tadas/record_9901.zip and esm/record_one.zip: one motion of tools/synthetic_motion.py
             rendered at 0.01 s and 0.005 s, each with its own band-pass
  real       (private folder) tadas/record_4615.zip and esm/record_one.zip: two live recordings of
             station TK.4615, Mw 7.7 Kahramanmaras, 2023-02-06

Numbers and tolerances: docs/providers/esm.md#cross-check-with-tadas; before and after
resampling: docs/processing.md#verification.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from seisgate.models.record import Record, Units
from seisgate.processing.resample import resample
from seisgate.processing.units import convert
from seisgate.providers import get_provider
from tests.support import load_fixture, load_real_fixture, needs_real_fixtures

pytestmark = pytest.mark.provider


@dataclass(frozen=True)
class Pair:
    station: str
    network: str
    tadas: bytes
    esm: bytes


# Origin times come from different catalogs (real: AFAD 01:17:32, ISC via ESM 01:17:35).
EVENT_TIME_TOLERANCE_S = 5.0
# PGA of one recording after two independent processings (real: high-pass 0.025 Hz vs 0.030 Hz,
# 100 Hz vs 200 Hz sampling): relative difference per component.
PGA_RELATIVE_TOLERANCE = 0.05


@pytest.fixture(params=["synthetic", pytest.param("real", marks=needs_real_fixtures)])
def pair(request: pytest.FixtureRequest) -> Pair:
    if request.param == "synthetic":
        return Pair(
            "9901",
            "XX",
            load_fixture("tadas", "record_9901.zip"),
            load_fixture("esm", "record_one.zip"),
        )
    return Pair(
        "4615",
        "TK",
        load_real_fixture("tadas", "record_4615.zip"),
        load_real_fixture("esm", "record_one.zip"),
    )


@pytest.fixture
def tadas_record(pair: Pair) -> Record:
    return get_provider("tadas").parse(pair.tadas, "asc2-zip")


@pytest.fixture
def esm_record(pair: Pair) -> Record:
    return get_provider("esm").parse(pair.esm, "zip")


def pga_cm_s2(record: Record) -> dict[str, float]:
    aligned = convert(record, Units.CM_S2)
    return {c.component.value: max(abs(v) for v in c.values) for c in aligned.components}


def test_same_station_event_and_components(
    pair: Pair, tadas_record: Record, esm_record: Record
) -> None:
    tadas, esm = tadas_record.metadata, esm_record.metadata
    assert tadas.station_code == esm.station_code == pair.station
    assert esm.provider_record_id.split(".")[1] == pair.network
    difference = abs((tadas.event_time - esm.event_time).total_seconds())
    assert difference <= EVENT_TIME_TOLERANCE_S, f"origin times {difference} s apart"
    assert len(tadas_record.components) == len(esm_record.components) == 3
    assert [c.component for c in tadas_record.components] == [
        c.component for c in esm_record.components
    ]


def test_pga_per_component_agrees(tadas_record: Record, esm_record: Record) -> None:
    tadas, esm = pga_cm_s2(tadas_record), pga_cm_s2(esm_record)
    assert set(tadas) == set(esm) == {"H1", "H2", "V"}
    for component in tadas:
        relative = abs(tadas[component] - esm[component]) / esm[component]
        assert relative <= PGA_RELATIVE_TOLERANCE, (
            f"{component}: TADAS {tadas[component]:.3f} vs ESM {esm[component]:.3f} cm/s^2 "
            f"({relative:.1%})"
        )


def test_same_sampling_interval_after_resampling(tadas_record: Record, esm_record: Record) -> None:
    """The providers serve different rates (TADAS 0.01 s, ESM 0.005 s). Resampling ESM to the
    TADAS dt makes them agree, and PGA still agrees within the same tolerance."""
    tadas_dt = {c.dt for c in tadas_record.components}
    assert tadas_dt == {0.01} and {c.dt for c in esm_record.components} == {0.005}
    resampled = resample(esm_record, 0.01)
    assert {c.dt for c in resampled.components} == tadas_dt
    assert resampled.processing[-1].parameters["down"] == 2
    tadas, esm = pga_cm_s2(tadas_record), pga_cm_s2(resampled)
    for component in tadas:
        relative = abs(tadas[component] - esm[component]) / esm[component]
        assert relative <= PGA_RELATIVE_TOLERANCE, (
            f"{component}: TADAS {tadas[component]:.3f} vs resampled ESM "
            f"{esm[component]:.3f} cm/s^2 ({relative:.1%})"
        )
