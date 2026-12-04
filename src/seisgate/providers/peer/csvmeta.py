"""_SearchResults.csv of a PEER NGA-West2 time series ZIP (docs/providers/peer.md, Download ZIP
layout).

The file is a report of several sections separated by blank lines, each introduced by a
' -- <title> --' line. Only ' -- Summary of Metadata of Selected Records --' is read: a header row
('Result ID, Spectral Ordinate, Record Sequence Number, ...') and one row per record, comma
separated with a space after each comma, text fields in double quotes, '-' for no value. The
spectra sections are PEER's search and scaling output and are not imported.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field

from seisgate.models.errors import ProviderChanged
from seisgate.models.record import Component

PROVIDER = "peer"
FIXTURE = "import_small.zip"
CSV_NAME = "_SearchResults.csv"
METADATA_SECTION = "-- Summary of Metadata of Selected Records --"
REPORT_TITLE = "PEER Ground Motion Database, Time Series Search Report"

RSN = "Record Sequence Number"
EARTHQUAKE = "Earthquake Name"
YEAR = "Year"
STATION = "Station Name"
MAGNITUDE = "Magnitude"
MECHANISM = "Mechanism"
RJB = "Rjb (km)"
RRUP = "Rrup (km)"
VS30 = "Vs30 (m/sec)"
LUF = "Lowest Useable Frequency (Hz)"
SCALE_FACTOR = "Scale Factor"
FILE_COLUMNS = {
    Component.H1: "Horizontal-1 Acc. Filename",
    Component.H2: "Horizontal-2 Acc. Filename",
    Component.V: "Vertical Acc. Filename",
}
REQUIRED_COLUMNS = (
    RSN,
    EARTHQUAKE,
    YEAR,
    STATION,
    MAGNITUDE,
    MECHANISM,
    RJB,
    RRUP,
    VS30,
    LUF,
    *FILE_COLUMNS.values(),
)


@dataclass(frozen=True)
class PeerRow:
    """One record of the metadata section: every column verbatim (stripped, '-' as None) and
    the acceleration file name per component (None when PEER left the cell empty)."""

    rsn: int
    columns: dict[str, str | None]
    files: dict[Component, str] = field(default_factory=dict)

    def text(self, column: str) -> str | None:
        return self.columns.get(column)

    def number(self, column: str) -> float | None:
        value = self.columns.get(column)
        if value is None:
            return None
        try:
            return float(value)
        except ValueError:
            raise changed(
                f"column {column!r} of RSN {self.rsn} is not a number: {value!r}"
            ) from None


@dataclass(frozen=True)
class SearchReport:
    title: str | None
    rows: list[PeerRow]


def changed(detail: str) -> ProviderChanged:
    return ProviderChanged(PROVIDER, FIXTURE, f"{CSV_NAME}: {detail}")


def _cell(value: str) -> str | None:
    value = value.strip()
    return None if value in ("", "-") else value


def parse_search_results(text: str) -> SearchReport:
    """The report title line and one PeerRow per record of the metadata section.

    Raises ProviderChanged when the section, its header row or a required column is missing:
    that means PEER changed the layout, and the synthetic fixture must be regenerated from a
    fresh download (tools/make_peer_synthetic_fixture.py)."""
    lines = text.splitlines()
    title = next((line.strip() for line in lines if REPORT_TITLE in line), None)
    try:
        start = next(i for i, line in enumerate(lines) if line.strip() == METADATA_SECTION)
    except StopIteration:
        raise changed(f"no {METADATA_SECTION!r} section") from None
    section: list[str] = []
    for line in lines[start + 1 :]:
        if not line.strip():
            break
        section.append(line)
    if not section:
        raise changed("the metadata section has no header row")
    reader = csv.reader(io.StringIO("\n".join(section)), skipinitialspace=True)
    header = [name.strip() for name in next(reader)]
    missing = [name for name in REQUIRED_COLUMNS if name not in header]
    if missing:
        raise changed(f"metadata header lacks column(s) {missing}")
    rows = []
    for cells in reader:
        if len(cells) != len(header):
            raise changed(f"a metadata row has {len(cells)} cells, the header {len(header)}")
        columns = {name: _cell(value) for name, value in zip(header, cells, strict=True)}
        rsn_text = columns[RSN]
        if rsn_text is None or not rsn_text.isdigit():
            raise changed(f"{RSN} {rsn_text!r} is not a number")
        files = {
            component: name
            for component, column in FILE_COLUMNS.items()
            if (name := columns[column]) is not None
        }
        rows.append(PeerRow(rsn=int(rsn_text), columns=columns, files=files))
    return SearchReport(title=title, rows=rows)
