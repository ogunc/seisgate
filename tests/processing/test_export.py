"""AT2, CSV and JSON export and the AT2 reader (docs/processing.md#export-formats)."""

from __future__ import annotations

import csv
import io
from collections.abc import Callable

import numpy as np
import pytest

from seisgate.models.errors import ProcessingError
from seisgate.models.record import Component, Record, StepSource, TimeSeries, Units
from seisgate.processing.export import (
    at2_description,
    fortran_e,
    from_at2,
    from_json,
    to_at2,
    to_csv,
    to_json,
)
from seisgate.processing.resample import resample
from seisgate.processing.units import convert

Loader = Callable[[str, str], bytes]

# Shape of a PEER NGA AT2 file (values made up), as the format describes it.
PEER_SAMPLE = """PEER NGA STRONG MOTION DATABASE RECORD
Imperial Valley-06, 10/15/1979, El Centro Array #6, 230
ACCELERATION TIME SERIES IN UNITS OF G
NPTS=     7, DT=   .0050 SEC
   .1234567E-02  -.2345678E-02   .3456789E-02  -.4567890E-02   .5678901E-02
  -.6789012E-02   .7890123E-02
"""


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (0.001234567, "   .1234567E-02"),
        (-0.002345678, "  -.2345678E-02"),
        (0.0, "   .0000000E+00"),
        (123.4567, "   .1234567E+03"),
        (0.99999999, "   .1000000E+01"),  # rounding carries into the next decade
    ],
)
def test_fortran_e(value: float, text: str) -> None:
    assert fortran_e(value) == text and len(text) == 15


def test_reads_peer_layout() -> None:
    record = from_at2(PEER_SAMPLE)
    [ts] = record.components
    assert (ts.npts, ts.dt, ts.units, ts.component) == (7, 0.005, Units.G, Component.H1)
    assert ts.values[:2] == [0.001234567, -0.002345678]
    assert record.metadata.provider == "at2"
    assert record.metadata.raw["at2_description"].startswith("Imperial Valley-06")
    assert record.processing == []


def test_reads_older_numeric_npts_line() -> None:
    text = PEER_SAMPLE.replace("NPTS=     7, DT=   .0050 SEC", "7 0.005")
    assert from_at2(text).components[0].npts == 7


@pytest.mark.parametrize(
    ("mutate", "match"),
    [
        (lambda t: t.replace("NPTS=     7", "NPTS=     8"), "NPTS=8 but holds 7"),
        (lambda t: t.replace("UNITS OF G", "UNITS OF FURLONGS"), "unknown AT2 units"),
        (
            lambda t: t.replace(
                "ACCELERATION TIME SERIES IN UNITS OF G", "VELOCITY TIME SERIES IN UNITS OF CM/S"
            ),
            "not an AT2 acceleration",
        ),
        (lambda t: t.replace("ACCELERATION", "VELOCITY"), "unknown AT2 units"),
        (lambda t: t.replace("ACCELERATION", "JERK"), "not a PEER time series"),
        (lambda t: "\n".join(t.splitlines()[:3]), "fewer than four"),
        (lambda t: t + "abc\n", "not numeric"),
    ],
)
def test_malformed_at2_rejected(mutate: Callable[[str], str], match: str) -> None:
    with pytest.raises(ProcessingError, match=match):
        from_at2(mutate(PEER_SAMPLE))


def test_at2_round_trip_and_layout(tadas_long: Record) -> None:
    station = str(tadas_long.metadata.station_code)
    in_g = convert(tadas_long, Units.G)
    ts = in_g.components[0]
    text = to_at2(
        ts, ["PEER NGA STRONG MOTION DATABASE RECORD", at2_description(in_g, ts.component)]
    )
    lines = text.splitlines()
    assert lines[0] == "PEER NGA STRONG MOTION DATABASE RECORD"
    event = {"9901": "20230206013000", "4615": "20230206011732"}[station]
    assert lines[1] == f"tadas {event}_{station}, 02/06/2023, {station}, HNN"
    assert lines[2] == "ACCELERATION TIME SERIES IN UNITS OF G"
    assert lines[3] == "NPTS=  12000, DT=   .0100 SEC,".ljust(75)  # PEER pads it to 75
    data = lines[4:]
    assert len(data) == 12000 // 5
    for line in data:
        assert len(line) == 75 and len(line.split()) == 5
    back = from_at2(text).components[0]
    assert (back.npts, back.dt, back.units) == (ts.npts, ts.dt, Units.G)
    # seven mantissa digits (.1234567E-02), as PEER writes them: half a unit in the 7th digit
    # of a mantissa >= 0.1 is at most 5e-7 relative
    np.testing.assert_allclose(back.to_numpy(), ts.to_numpy(), rtol=5e-7, atol=0)


def test_at2_last_line_holds_the_remainder() -> None:
    ts = TimeSeries(dt=0.01, values=[0.1] * 7, units=Units.G, component=Component.V)
    lines = to_at2(ts, ["event, station"]).splitlines()
    assert lines[0] == "PEER NGA STRONG MOTION DATABASE RECORD"
    assert [len(line.split()) for line in lines[4:]] == [5, 2]


def test_at2_refuses_units_other_than_g(tadas_long: Record) -> None:
    with pytest.raises(ProcessingError, match="convert cm/s2 to g first"):
        to_at2(tadas_long.components[0], ["title", "line"])


def test_csv(tadas_long: Record) -> None:
    text = to_csv(tadas_long)
    rows = list(csv.reader(io.StringIO(text)))
    assert rows[0] == ["time_s", "H1 (cm/s2)", "H2 (cm/s2)", "V (cm/s2)"]
    assert len(rows) == 1 + 12000
    assert rows[1][0] == "0.0" and float(rows[2][0]) == 0.01
    assert [float(v) for v in rows[1][1:]] == [c.values[0] for c in tadas_long.components]


def test_csv_refuses_mixed_dt(tadas_long: Record, fixture_loader: Loader) -> None:
    mixed = tadas_long.model_copy(
        update={"components": [tadas_long.components[0], resample(tadas_long.components[1], 0.005)]}
    )
    with pytest.raises(ProcessingError, match="resample first"):
        to_csv(mixed)


def test_json_round_trip_keeps_provenance(tadas_long: Record) -> None:
    processed = convert(tadas_long, Units.G)
    back = from_json(to_json(processed))
    assert back == processed
    assert [s.source for s in back.processing] == [
        StepSource.PROVIDER,
        StepSource.PROVIDER,
        StepSource.SEISGATE,
    ]
