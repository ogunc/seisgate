"""Generate the synthetic PEER fixture tests/fixtures/peer/import_small.zip from a real download.

PEER data is not redistributed, so the repository's PEER fixture is synthetic. This script reads
a real NGA-West2 time series ZIP that the user downloaded (it stays outside the repository) and
writes a ZIP with the same layout and invented content:

- the first two records of the real _SearchResults.csv, with their real file names (AT2, VT2
  and DT2 for H1, H2 and V);
- _SearchResults.csv with the real section titles, header rows and note lines, the metadata
  rows replaced by invented values, and the spectra sections reduced to the two records with
  generated ordinates on the real period grid;
- every time series file with the real title and units lines, an invented event and station
  line (the component label kept), the NPTS and DT line rebuilt in the real line's field widths,
  and generated samples written in the real value layout (field width, values per line, last
  line padding, line ending), all measured from the real files.

No sample value, metadata value or spectral ordinate of the real download is written.

Usage:
    python -m tools.make_peer_synthetic_fixture <real PEER ZIP> [--out tests/fixtures/peer]
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import re
import sys
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = REPO_ROOT / "tests" / "fixtures" / "peer"
NAME = "import_small.zip"
CSV_NAME = "_SearchResults.csv"
METADATA_SECTION = "-- Summary of Metadata of Selected Records --"
REPORT_TITLE = "PEER Ground Motion Database, Time Series Search Report"
FILE_COLUMN = "Horizontal-1 Acc. Filename"
RECORDS = 2
NPTS = (1203, 1001)  # one ends on a full line, one on a partial line, as in real downloads
ZIP_TIME = (2015, 5, 13, 0, 0, 0)
NPTS_LINE = re.compile(r"^NPTS=(?P<npts> *\d+), DT=(?P<dt> *[\d.]+) SEC,(?P<pad> *)$")

# Invented metadata, one row per synthetic record (same cell formats as PEER's rows).
INVENTED = [
    {
        "Earthquake Name": '"Synthetic Event-01"',
        "Year": "2001",
        "Station Name": '"Synthetic Station A"',
        "Magnitude": "6.6",
        "Mechanism": "strike slip",
        "Rjb (km)": "12.5",
        "Rrup (km)": "14.25",
        "Vs30 (m/sec)": "360.0",
        "Lowest Useable Frequency (Hz)": "0.25",
        "5-75% Duration (sec)": "5.5",
        "5-95% Duration (sec)": "12.0",
        "Arias Intensity (m/sec)": "0.4",
        "event_date": "3/4/2001",
    },
    {
        "Earthquake Name": '"Synthetic Event-02"',
        "Year": "2002",
        "Station Name": '"Synthetic Station B"',
        "Magnitude": "7.1",
        "Mechanism": "Reverse",
        "Rjb (km)": "20.0",
        "Rrup (km)": "21.5",
        "Vs30 (m/sec)": "520.5",
        "Lowest Useable Frequency (Hz)": "0.1",
        "5-75% Duration (sec)": "4.0",
        "5-95% Duration (sec)": "9.5",
        "Arias Intensity (m/sec)": "0.2",
        "event_date": "5/6/2002",
    },
]


@dataclass(frozen=True)
class ValueLayout:
    """How PEER writes samples, measured from the real files."""

    width: int
    per_line: int
    pad_last_line: bool
    newline: bytes


def peer_e(value: float, width: int) -> str:
    """Fortran E<width>.7 ('   .1234567E-02'); written independently of processing.export so
    the fixture checks the AT2 writer instead of copying it."""
    if value == 0:
        return ".0000000E+00".rjust(width)
    text = f"{abs(value):.6E}"  # '1.234567E-03'
    digits = text[0] + text[2:8]
    exponent = int(text[9:]) + 1
    return f"{'-' if value < 0 else ''}.{digits}E{exponent:+03d}".rjust(width)


def measure_layout(files: dict[str, bytes]) -> ValueLayout:
    newline = b"\r\n" if all(b"\r\n" in raw for raw in files.values()) else b"\n"
    first = files[sorted(files)[0]].split(newline)[4].decode()
    per_line = len(first.split())
    width = len(first) // per_line
    if width * per_line != len(first):
        raise SystemExit(f"unexpected value line layout: {first!r}")
    pad: bool | None = None
    for raw in files.values():
        lines = [line for line in raw.split(newline)[4:] if line]
        if len(lines[-1].split()) < per_line:
            pad = len(lines[-1]) == len(first)
            break
    if pad is None:
        raise SystemExit("no real file ends on a partial line; cannot tell the padding rule")
    return ValueLayout(width=width, per_line=per_line, pad_last_line=pad, newline=newline)


def signal(seed: int, npts: int, dt: float, peak_g: float) -> np.ndarray:
    """A made up acceleration in g: windowed sum of sines plus seeded noise."""
    rng = np.random.default_rng(seed)
    t = np.arange(npts) * dt
    duration = t[-1]
    envelope = (t / (0.15 * duration)) ** 2 * np.exp(-t / (0.2 * duration))
    waves = sum(
        rng.uniform(0.3, 1.0) * np.sin(2 * np.pi * f * t + rng.uniform(0, 2 * np.pi))
        for f in (0.7, 1.9, 4.3, 8.1)
    )
    acc = envelope * (waves + 0.3 * rng.standard_normal(npts))
    acc -= np.linspace(acc[0], acc[-1], npts)
    return np.asarray(acc / np.max(np.abs(acc)) * peak_g)


def integrate(values: np.ndarray, dt: float) -> np.ndarray:
    out = np.zeros_like(values)
    out[1:] = np.cumsum((values[1:] + values[:-1]) * dt / 2)
    return out


def write_series(
    header: list[str], npts_line: str, values: np.ndarray, layout: ValueLayout
) -> bytes:
    lines = [*header, npts_line]
    line_len = layout.width * layout.per_line
    for start in range(0, len(values), layout.per_line):
        text = "".join(peer_e(v, layout.width) for v in values[start : start + layout.per_line])
        lines.append(text.ljust(line_len) if layout.pad_last_line else text)
    return layout.newline.join(line.encode("ascii") for line in lines) + layout.newline


def rebuild_npts_line(real: str, npts: int, dt_text: str) -> str:
    match = NPTS_LINE.match(real)
    if not match:
        raise SystemExit(f"unexpected NPTS line in the real file: {real!r}")
    npts_width, dt_width = len(match["npts"]), len(match["dt"])
    line = f"NPTS={npts:>{npts_width}d}, DT={dt_text:>{dt_width}} SEC,"
    return line.ljust(len(real))


def metadata_rows(lines: list[str]) -> tuple[int, list[str], list[list[str]]]:
    start = next(i for i, line in enumerate(lines) if line.strip() == METADATA_SECTION)
    header_line = lines[start + 1]
    rows = []
    for line in lines[start + 2 :]:
        if not line.strip():
            break
        rows.append(line)
    header = next(csv.reader([header_line], skipinitialspace=True))
    return start + 1, header, [next(csv.reader([r], skipinitialspace=True)) for r in rows]


def synthetic_csv(text: str, rsns: list[int], real_rows: list[str]) -> str:
    """The real report with invented values (see the module docstring)."""
    lines = text.split("\n")
    header_index, header, _ = metadata_rows(lines)
    out: list[str] = []
    i = 0
    period_section = None
    while i < len(lines):
        line = lines[i]
        if REPORT_TITLE in line:
            out.append(re.sub(r"\d{4}-\d{2}-\d{2}", "2000-01-01", line))
        elif i == header_index:
            out.append(line)
            for n, (rsn, real_row, invented) in enumerate(
                zip(rsns, real_rows, INVENTED, strict=True), start=1
            ):
                cells = {name: "-" for name in header}
                cells.update({k: v for k, v in invented.items() if k in cells})
                cells["Result ID"] = str(n)
                cells["Spectral Ordinate"] = "SRSS"
                cells["Record Sequence Number"] = str(rsn)
                cells["Scale Factor"] = "1.0"
                cells["Initial-search Scale Factor"] = "1.0"
                # the three file name cells verbatim, with PEER's own spacing
                tail = real_row[real_row.index(f"RSN{rsn}_") :]
                head = header[: header.index(FILE_COLUMN)]
                out.append(", ".join(cells[name] for name in head) + ", " + tail)
            while lines[i + 1].strip():
                i += 1  # skip the real rows
        elif line.startswith("Period (sec),"):
            columns = line.split(",")
            keep = [
                j
                for j, name in enumerate(columns)
                if not name.startswith("RSN-") or int(name[4:].split()[0]) in rsns
            ]
            out.append(",".join(columns[j] for j in keep))
            period_section = keep
        elif period_section is not None and line[:1].isdigit():
            period = float(line.split(",")[0])
            values = [
                0.3 * (1 + 0.1 * k) * math.exp(-period / (0.5 + 0.2 * k))
                for k in range(len(period_section) - 1)
            ]
            out.append(line.split(",")[0] + "".join(f",{v:.8f}" for v in values))
        else:
            period_section = None if not line.strip() else period_section
            out.append(line)
        i += 1
    return "\n".join(out)


def build(real_zip: Path) -> tuple[bytes, list[int]]:
    with zipfile.ZipFile(real_zip) as archive:
        members = {info.filename: archive.read(info) for info in archive.infolist()}
    csv_text = members[CSV_NAME].decode("utf-8")
    lines = csv_text.split("\n")
    header_index, header, rows = metadata_rows(lines)
    raw_rows = lines[header_index + 1 : header_index + 1 + len(rows)]
    chosen = rows[:RECORDS]
    rsns = [int(r[header.index("Record Sequence Number")]) for r in chosen]
    series_files = {n: b for n, b in members.items() if n != CSV_NAME}
    layout = measure_layout(series_files)

    out: dict[str, bytes] = {}
    for index, (rsn, invented, npts) in enumerate(zip(rsns, INVENTED, NPTS, strict=True)):
        stems = sorted({n.rsplit(".", 1)[0] for n in series_files if n.startswith(f"RSN{rsn}_")})
        for k, stem in enumerate(stems):
            real_lines = series_files[stem + ".AT2"].decode("ascii").split("\r\n")
            label = real_lines[1].rsplit(",", 1)[1].strip()
            dt_text = NPTS_LINE.match(real_lines[3])["dt"].strip()  # type: ignore[index]
            dt = float(dt_text)
            event = invented["Earthquake Name"].strip('"')
            station = invented["Station Name"].strip('"')
            description = f"{event}, {invented['event_date']}, {station}, {label}"
            acc = signal(seed=100 * index + k, npts=npts, dt=dt, peak_g=0.15 + 0.05 * k)
            vel = integrate(acc * 980.665, dt)
            disp = integrate(vel, dt)
            for ext, values in ((".AT2", acc), (".VT2", vel), (".DT2", disp)):
                real = series_files[stem + ext].decode("ascii").split("\r\n")
                npts_line = rebuild_npts_line(real[3], npts, dt_text)
                out[stem + ext] = write_series(
                    [real[0], description, real[2]], npts_line, values, layout
                )
    out[CSV_NAME] = synthetic_csv(csv_text, rsns, raw_rows[:RECORDS]).encode("utf-8")

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        order = [n for n in members if n in out]  # PEER's member order
        for name in order:
            archive.writestr(zipfile.ZipInfo(name, ZIP_TIME), out[name], zipfile.ZIP_DEFLATED)
    return buffer.getvalue(), rsns


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("real_zip", type=Path, help="a real PEER NGA-West2 time series ZIP")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument(
        "--layout-from", help="when the real ZIP was downloaded (default: its file date)"
    )
    args = parser.parse_args(argv)
    body, rsns = build(args.real_zip)
    modified = datetime.fromtimestamp(args.real_zip.stat().st_mtime, UTC)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / NAME).write_bytes(body)
    meta = {
        "provider": "peer",
        "name": NAME,
        "method": "GET",
        "url": "https://ngawest2.berkeley.edu/spectras/new?sourceDb_flag=1",
        "status": 200,
        "headers": {"content-type": "application/zip"},
        "parse_hint": "zip",
        "replay": False,
        "data": "synthetic",
        "layout_from": args.layout_from or modified.date().isoformat(),
        "reason": "provider data is not redistributed",
        "note": (
            "Generated by tools/make_peer_synthetic_fixture.py from the layout of a real "
            "NGA-West2 time series ZIP (not in the repository): real file names, section "
            "titles, header rows and header line layouts; invented metadata, generated "
            f"samples and spectra. Records RSN {rsns[0]} and RSN {rsns[1]}, three components "
            "each, AT2, VT2 and DT2. The url is PEER's search page, where a user downloads "
            "such a ZIP in their browser; seisgate never requests it."
        ),
    }
    (args.out / f"{NAME}.meta.json").write_text(
        json.dumps(meta, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    print(f"wrote {args.out / NAME} ({len(body)} bytes, RSN {rsns})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
