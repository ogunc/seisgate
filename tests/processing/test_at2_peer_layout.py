"""The AT2 writer against PEER's own file layout (docs/processing.md#peer-at2, P3.4).

The synthetic PEER fixture carries the layout of a real NGA-West2 download (its files were
written by tools/make_peer_synthetic_fixture.py with its own formatter, from widths measured on
the real files), so reading and rewriting each of its AT2 files must give the same bytes. When
SEISGATE_PEER_SAMPLE_ZIP names a real PEER download (local only, never in the repository), every
real AT2 file is checked the same way.
"""

from __future__ import annotations

import io
import os
import zipfile
from pathlib import Path

import pytest

from seisgate.models.errors import ProcessingError
from seisgate.models.record import Component, TimeSeries, Units
from seisgate.processing.export import read_at2, to_at2
from tests.support import load_fixture

SAMPLE_ENV = "SEISGATE_PEER_SAMPLE_ZIP"


def at2_members(raw: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        return {n: archive.read(n) for n in archive.namelist() if n.endswith(".AT2")}


def rewrite(raw: bytes, newline: str = "\r\n") -> bytes:
    at2 = read_at2(raw)
    return to_at2(at2.series(Component.H1), [at2.title, at2.description], newline=newline).encode(
        "ascii"
    )


FIXTURE_AT2 = at2_members(load_fixture("peer", "import_small.zip"))


@pytest.mark.parametrize("name", sorted(FIXTURE_AT2))
def test_rewrite_matches_the_fixture_byte_for_byte(name: str) -> None:
    assert rewrite(FIXTURE_AT2[name]) == FIXTURE_AT2[name]


def test_layout_rules() -> None:
    raw = FIXTURE_AT2["RSN57_SFERN_ORR021.AT2"]  # 1001 values: the last line holds one
    lines = to_at2(read_at2(raw).series(Component.H1), ["t", "d"]).split("\n")
    assert lines[-1] == ""  # ends with a line ending
    lines = lines[:-1]
    assert lines[2] == "ACCELERATION TIME SERIES IN UNITS OF G"
    assert lines[3] == "NPTS=   1001, DT=   .0100 SEC,".ljust(75)
    assert all(len(line) == 75 for line in lines[3:])
    assert [len(line.split()) for line in lines[4:]] == [5] * 200 + [1]
    assert lines[-1].startswith("  ") and lines[-1].endswith(" " * 60)


def test_line_endings() -> None:
    ts = TimeSeries(dt=0.005, values=[0.0, 1e-3], units=Units.G, component=Component.H1)
    lf = to_at2(ts, ["event, station"])
    assert "\r" not in lf and lf.endswith("\n")
    assert to_at2(ts, ["event, station"], newline="\r\n") == lf.replace("\n", "\r\n")
    with pytest.raises(ProcessingError, match="LF or CRLF"):
        to_at2(ts, ["event, station"], newline="\r")


@pytest.mark.skipif(
    not os.environ.get(SAMPLE_ENV) or not Path(os.environ[SAMPLE_ENV]).is_file(),
    reason=f"local only: set {SAMPLE_ENV} to a real PEER NGA-West2 time series ZIP",
)
def test_real_peer_at2_round_trip_byte_for_byte() -> None:
    real = at2_members(Path(os.environ[SAMPLE_ENV]).read_bytes())
    assert real
    for name, raw in real.items():
        assert rewrite(raw) == raw, name
        assert rewrite(raw, "\n") == raw.replace(b"\r\n", b"\n"), name
