"""Export formats: PEER NGA AT2, CSV, JSON, and a PEER AT2/VT2/DT2 reader
(docs/processing.md#export-formats).

Exports do not change the data, so they append no ProcessingStep; the JSON export carries the
full provenance. Units are never converted here: AT2 is defined in g, so to_at2 refuses other
units and asks for an explicit conversion.
"""

from __future__ import annotations

import csv
import io
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass

from seisgate.models.errors import ProcessingError
from seisgate.models.record import (
    Component,
    Quantity,
    Record,
    RecordMetadata,
    TimeSeries,
    Units,
)

AT2_TITLE = "PEER NGA STRONG MOTION DATABASE RECORD"
AT2_UNITS_LINE = "ACCELERATION TIME SERIES IN UNITS OF G"
VALUES_PER_LINE = 5
FIELD_WIDTH = 15
MANTISSA_DIGITS = 7
LINE_WIDTH = VALUES_PER_LINE * FIELD_WIDTH  # 75: value lines and the NPTS line are padded to it
NPTS_DT = re.compile(r"NPTS\s*=\s*(\d+)\s*,?\s*DT\s*=\s*([0-9.Ee+-]+)", re.IGNORECASE)


def fortran_e(value: float, digits: int = MANTISSA_DIGITS, width: int = FIELD_WIDTH) -> str:
    """Fortran E<width>.<digits> as PEER writes it: '   .1234567E-02', '  -.1234567E+03'."""
    if not math.isfinite(value):
        raise ProcessingError(f"cannot write {value} to AT2")
    if value == 0:
        return f"{'.' + '0' * digits + 'E+00':>{width}}"
    exponent = math.floor(math.log10(abs(value))) + 1
    mantissa = round(abs(value) / 10.0**exponent, digits)
    if mantissa >= 1.0:  # rounding carried into the next decade
        mantissa, exponent = mantissa / 10, exponent + 1
    digits_text = f"{mantissa:.{digits}f}"[1:]  # '.1234567'
    sign = "-" if value < 0 else ""
    return f"{sign}{digits_text}E{exponent:+03d}".rjust(width)


def _dt_text(dt: float) -> str:
    """'.0100' as PEER writes DT (four decimals), more digits only when four would round."""
    text = f"{dt:.4f}" if round(dt, 4) == dt else repr(dt)
    return text[1:] if text.startswith("0.") else text


def at2_description(record: Record, component: Component) -> str:
    """The AT2 second line from record metadata: event, date, station, component."""
    meta = record.metadata
    ts = record.component(component)
    parts = [
        meta.event_id or f"{meta.provider} {meta.provider_record_id}",
        meta.event_time.strftime("%m/%d/%Y") if meta.event_time else "unknown date",
        meta.station_code or "unknown station",
        (ts.original_channel if ts and ts.original_channel else component.value),
    ]
    return ", ".join(parts)


def at2_npts_line(npts: int, dt: float) -> str:
    """'NPTS=   8000, DT=   .0050 SEC,' padded to 75 characters, as in PEER's own files."""
    return f"NPTS={npts:>7d}, DT={_dt_text(dt):>8} SEC,".ljust(LINE_WIDTH)


def to_at2(ts: TimeSeries, header_lines: Sequence[str], *, newline: str = "\n") -> str:
    """PEER NGA AT2 text for one acceleration component in g, in the layout of PEER's own
    files (docs/processing.md#peer-at2): the NPTS and DT line and a last value line with fewer
    than five values are padded with spaces to 75 characters.

    header_lines: the title line and the event/station line (two strings; one string is taken
    as the event/station line under the default title). The units line and the NPTS/DT line are
    written from the series itself. newline: PEER's files use CRLF; the default LF suits text
    written through a text mode file, which converts it on Windows.
    """
    if ts.units is not Units.G:
        raise ProcessingError(
            f"AT2 holds acceleration in g; convert {ts.units.value} to g first (units:to=g)"
        )
    lines = list(header_lines)
    if len(lines) == 1:
        lines = [AT2_TITLE, lines[0]]
    if len(lines) != 2 or any("\n" in line or "\r" in line for line in lines):
        raise ProcessingError("header_lines must be the title line and the event/station line")
    if newline not in ("\n", "\r\n"):
        raise ProcessingError("newline must be LF or CRLF")
    out = [*lines, AT2_UNITS_LINE, at2_npts_line(ts.npts, ts.dt)]
    values = ts.values
    for start in range(0, len(values), VALUES_PER_LINE):
        line = "".join(fortran_e(v) for v in values[start : start + VALUES_PER_LINE])
        out.append(line.ljust(LINE_WIDTH))
    return newline.join(out) + newline


def _at2_units(line: str) -> Units:
    """Units from the third header line of a PEER AT2 (acceleration), VT2 (velocity) or DT2
    (displacement) file, e.g. 'VELOCITY TIME SERIES IN UNITS OF CM/S'."""
    text = line.upper()
    if "ACCELERATION" in text:
        if re.search(r"UNITS OF G\b", text):
            return Units.G
        if re.search(r"CM/S(EC)?(/S(EC)?|\^?2|\*\*2)", text):
            return Units.CM_S2
        if re.search(r"\bM/S(EC)?(/S(EC)?|\^?2|\*\*2)", text):
            return Units.M_S2
    elif "VELOCITY" in text:
        if re.search(r"UNITS OF CM/S(EC)?\s*$", text):
            return Units.CM_S
        if re.search(r"UNITS OF M/S(EC)?\s*$", text):
            return Units.M_S
    elif "DISPLACEMENT" in text:
        if re.search(r"UNITS OF CM\s*$", text):
            return Units.CM
        if re.search(r"UNITS OF M\s*$", text):
            return Units.M
    else:
        raise ProcessingError(f"not a PEER time series file: {line.strip()!r}")
    raise ProcessingError(f"unknown AT2 units line: {line.strip()!r}")


@dataclass(frozen=True)
class At2Text:
    """One PEER time series file (AT2, VT2 or DT2) as read: the four header lines verbatim
    (trailing spaces removed) and the samples."""

    title: str
    description: str
    units_line: str
    npts_line: str
    units: Units
    dt: float
    values: list[float]

    def series(self, component: Component, original_channel: str | None = None) -> TimeSeries:
        return TimeSeries(
            dt=self.dt,
            values=self.values,
            units=self.units,
            component=component,
            original_channel=original_channel,
        )


def read_at2(text: str | bytes) -> At2Text:
    """Read a PEER AT2, VT2 or DT2 file: four header lines (title, event and station, units,
    NPTS and DT), then whitespace separated values. Raises ProcessingError naming what does
    not match that layout."""
    if isinstance(text, bytes):
        text = text.decode("utf-8", errors="replace")
    lines = text.splitlines()
    if len(lines) < 4:
        raise ProcessingError("AT2 file has fewer than four header lines")
    title, description, units_line, npts_line = (line.strip() for line in lines[:4])
    match = NPTS_DT.search(npts_line)
    if match:
        npts, dt = int(match.group(1)), float(match.group(2))
    else:  # older layout: "<npts> <dt>"
        try:
            npts_text, dt_text = npts_line.replace(",", " ").split()[:2]
            npts, dt = int(npts_text), float(dt_text)
        except ValueError as exc:
            raise ProcessingError(f"cannot read NPTS and DT from {npts_line!r}") from exc
    units = _at2_units(units_line)
    try:
        values = [float(v) for line in lines[4:] for v in line.split()]
    except ValueError as exc:
        raise ProcessingError(f"AT2 data is not numeric: {exc}") from exc
    if len(values) != npts:
        raise ProcessingError(f"AT2 says NPTS={npts} but holds {len(values)} values")
    return At2Text(title, description, units_line, npts_line, units, dt, values)


def from_at2(
    text: str | bytes,
    *,
    component: Component = Component.H1,
    record_id: str | None = None,
) -> Record:
    """Read a PEER AT2 file (four header lines, then whitespace separated values) into a
    one-component Record (provider 'at2'). The header lines are kept in metadata.raw."""
    at2 = read_at2(text)
    if at2.units.quantity is not Quantity.ACCELERATION:
        raise ProcessingError(f"not an AT2 acceleration file: {at2.units_line!r}")
    metadata = RecordMetadata(
        provider="at2",
        provider_record_id=record_id or at2.description or at2.title,
        raw={
            "at2_title": at2.title,
            "at2_description": at2.description,
            "at2_units_line": at2.units_line,
        },
    )
    return Record(metadata=metadata, components=[at2.series(component)])


def to_csv(record: Record) -> str:
    """One time column (s) and one column per component; the header row names the units."""
    dts = {c.dt for c in record.components}
    if len(dts) != 1:
        raise ProcessingError(f"components have different dt {sorted(dts)}; resample first")
    dt = dts.pop()
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(
        ["time_s", *(f"{c.component.value} ({c.units.value})" for c in record.components)]
    )
    npts = max(c.npts for c in record.components)
    for i in range(npts):
        writer.writerow(
            [
                repr(round(i * dt, 12)),
                *(repr(c.values[i]) if i < c.npts else "" for c in record.components),
            ]
        )
    return buffer.getvalue()


def to_json(record: Record) -> str:
    """The canonical Record JSON, provenance included."""
    return record.model_dump_json()


def from_json(text: str | bytes) -> Record:
    return Record.model_validate_json(text)


def at2_files(record: Record, stem: str, title: str = AT2_TITLE) -> dict[str, str]:
    """AT2 text per component (AT2 holds one): {'<stem>.AT2': ...} for a single component,
    {'<stem>_H1.AT2': ..., '<stem>_H2.AT2': ..., '<stem>_V.AT2': ...} otherwise."""
    files = {}
    for ts in record.components:
        name = f"{stem}.AT2" if len(record.components) == 1 else f"{stem}_{ts.component.value}.AT2"
        files[name] = to_at2(ts, [title, at2_description(record, ts.component)])
    return files
