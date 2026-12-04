"""PEER NGA-West2 import provider: a time series ZIP the user downloaded into Records.

seisgate never contacts PEER: sign-in is behind a Cloudflare Turnstile CAPTCHA
(docs/providers/peer.md). The user signs in, searches and downloads the time series ZIP in their
own browser, within PEER's limits and terms, and imports it here.

ZIP layout (docs/providers/peer.md, Download ZIP layout): _SearchResults.csv (csvmeta.py) names
three acceleration files per record (Horizontal-1, Horizontal-2, Vertical), e.g.
RSN20_NCALIF.FH_H-FRN044.AT2; the velocity (.VT2) and displacement (.DT2) files share the stem.
Each file has PEER's four header lines (title; event, date, station, component; units; NPTS and
DT), then five values per line (processing/export.read_at2).
"""

from __future__ import annotations

import io
import posixpath
import zipfile
from dataclasses import dataclass, field
from typing import Any

from seisgate.guards import check_import_size
from seisgate.models.errors import ImportInvalid, ProcessingError, ProviderChanged
from seisgate.models.record import (
    Component,
    ProcessingStep,
    Quantity,
    Record,
    RecordMetadata,
    StepSource,
    TimeSeries,
)
from seisgate.processing.export import At2Text, read_at2
from seisgate.providers.base import ImportProvider
from seisgate.providers.peer import csvmeta
from seisgate.providers.peer.csvmeta import FIXTURE, PeerRow

ACCELERATION_EXT = ".AT2"
SERIES_EXTS = (".VT2", ".DT2")  # velocity, displacement; same stem as the AT2
# NGA-West2 processing (Ancheta et al. 2014, PEER report 2013/03): every record is baseline
# corrected and acausally Butterworth filtered with corners chosen per record and component;
# the corners are in the NGA-West2 flatfile, the ZIP gives only the lowest usable frequency.
NGA_WEST2_REFERENCE = "Ancheta et al. (2014), NGA-West2 database, PEER report 2013/03"


@dataclass
class PeerImport:
    """Records of one ZIP and what did not line up between _SearchResults.csv and the files."""

    records: list[Record] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _changed(name: str, exc: ProcessingError) -> ProviderChanged:
    return ProviderChanged(csvmeta.PROVIDER, FIXTURE, f"{name}: {exc.detail}")


def _read(archive: dict[str, bytes], name: str) -> At2Text:
    try:
        return read_at2(archive[name])
    except ProcessingError as exc:
        raise _changed(name, exc) from None


def _channel(at2: At2Text) -> str | None:
    """PEER's component label: the last field of the event and station line ('44', 'UP')."""
    parts = [p.strip() for p in at2.description.split(",")]
    return (parts[-1] or None) if len(parts) > 1 else None


def provider_steps(lowest_usable_hz: float | None) -> list[ProcessingStep]:
    luf = f"{lowest_usable_hz:g} Hz" if lowest_usable_hz is not None else "not given"
    return [
        ProcessingStep(
            operation="baseline",
            parameters={"processed_by": "PEER", "method": "NGA-West2 processing"},
            source=StepSource.PROVIDER,
            note=f"baseline corrected by PEER in NGA-West2 processing ({NGA_WEST2_REFERENCE})",
        ),
        ProcessingStep(
            operation="filter",
            parameters={
                "processed_by": "PEER",
                "corners": "per record in the NGA-West2 flatfile",
                "lowest_usable_frequency_hz": lowest_usable_hz,
            },
            source=StepSource.PROVIDER,
            note="processed by PEER, filter corners per record in flatfile; lowest usable "
            f"frequency = {luf}",
        ),
    ]


def _metadata(row: PeerRow, report_title: str | None, first: At2Text) -> RecordMetadata:
    date = [p.strip() for p in first.description.split(",")]
    raw: dict[str, Any] = {
        "imported_from": "peer_zip",
        "rsn": row.rsn,
        "earthquake_name": row.text(csvmeta.EARTHQUAKE),
        "year": row.text(csvmeta.YEAR),
        "event_date": date[1] if len(date) > 2 else None,
        "mechanism": row.text(csvmeta.MECHANISM),
        "lowest_usable_frequency_hz": row.number(csvmeta.LUF),
        "search_scale_factor": row.text(csvmeta.SCALE_FACTOR),
        "scale_factor_note": "PEER's search scale factor; the files are unscaled, as recorded",
        "peer_report": report_title,
        "peer_csv": row.columns,
    }
    return RecordMetadata(
        provider=csvmeta.PROVIDER,
        provider_record_id=str(row.rsn),
        event_id=row.text(csvmeta.EARTHQUAKE),
        magnitude=row.number(csvmeta.MAGNITUDE),
        station_name=row.text(csvmeta.STATION),
        vs30=row.number(csvmeta.VS30),
        rjb_km=row.number(csvmeta.RJB),
        rrup_km=row.number(csvmeta.RRUP),
        raw=raw,
    )


def _unzip(raw: bytes) -> dict[str, bytes]:
    """Member files by base name (a ZIP repacked with a folder still imports)."""
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            members = [info for info in archive.infolist() if not info.is_dir()]
            check_import_size(sum(info.file_size for info in members))
            return {posixpath.basename(info.filename): archive.read(info) for info in members}
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, EOFError) as exc:
        raise ImportInvalid(csvmeta.PROVIDER, f"not a readable ZIP archive: {exc}") from None


def import_zip(raw: bytes) -> PeerImport:
    """Every record of a PEER time series ZIP, with warnings for records listed in
    _SearchResults.csv without files and for AT2 files without a row."""
    archive = _unzip(raw)
    if csvmeta.CSV_NAME not in archive:
        raise ImportInvalid(
            csvmeta.PROVIDER, f"the ZIP has no {csvmeta.CSV_NAME}: not a PEER time series ZIP"
        )
    at2_names = {n for n in archive if n.upper().endswith(ACCELERATION_EXT)}
    if not at2_names:
        raise ImportInvalid(csvmeta.PROVIDER, "the ZIP holds no AT2 files")
    report = csvmeta.parse_search_results(
        archive[csvmeta.CSV_NAME].decode("utf-8", errors="replace")
    )
    result = PeerImport()
    listed: set[str] = set()
    for row in report.rows:
        listed.update(row.files.values())
        present = {c: n for c, n in row.files.items() if n in archive}
        absent = sorted(n for n in row.files.values() if n not in archive)
        if not present:
            result.warnings.append(f"RSN {row.rsn} is in {csvmeta.CSV_NAME} but has no files")
            continue
        if absent:
            result.warnings.append(f"RSN {row.rsn}: files missing from the ZIP: {absent}")
        components: list[TimeSeries] = []
        series: list[TimeSeries] = []
        headers: dict[str, dict[str, str]] = {}
        files: dict[str, list[str]] = {}
        first: At2Text | None = None
        for component, name in present.items():
            at2 = _read(archive, name)
            if at2.units.quantity is not Quantity.ACCELERATION:
                raise _changed(name, ProcessingError(f"not acceleration: {at2.units_line!r}"))
            first = first or at2
            channel = _channel(at2)
            components.append(at2.series(component, channel))
            headers[component.value] = {
                "title": at2.title,
                "description": at2.description,
                "units_line": at2.units_line,
                "npts_line": at2.npts_line,
            }
            files[component.value] = [name]
            stem = name[: -len(ACCELERATION_EXT)]
            for ext in SERIES_EXTS:
                if stem + ext in archive:
                    series.append(_read(archive, stem + ext).series(component, channel))
                    files[component.value].append(stem + ext)
        assert first is not None
        metadata = _metadata(row, report.title, first)
        metadata.raw["files"] = files
        metadata.raw["at2_headers"] = headers
        result.records.append(
            Record(
                metadata=metadata,
                components=components,
                processing=provider_steps(row.number(csvmeta.LUF)),
                provider_series=series,
            )
        )
    unlisted = sorted(at2_names - listed)
    if unlisted:
        result.warnings.append(f"AT2 files without a {csvmeta.CSV_NAME} row: {unlisted}")
    if not result.records:
        raise ImportInvalid(
            csvmeta.PROVIDER, f"no record of {csvmeta.CSV_NAME} has its AT2 files in the ZIP"
        )
    return result


class PeerProvider(ImportProvider):
    def import_archive(self, raw: bytes) -> list[Record]:
        return import_zip(raw).records

    def import_report(self, raw: bytes) -> tuple[list[Record], list[str]]:
        result = import_zip(raw)
        return result.records, result.warnings

    def parse(self, raw: bytes, hint: str) -> Record:
        """hint 'zip' (or 'peer_zip'): the first record of a time series ZIP; hint 'at2': one
        PEER AT2 component file, read as H1."""
        if hint in ("zip", "peer_zip"):
            return self.import_archive(raw)[0]
        if hint == "at2":
            try:
                at2 = read_at2(raw)
            except ProcessingError as exc:
                raise _changed("AT2 file", exc) from None
            metadata = RecordMetadata(
                provider=self.name,
                provider_record_id=at2.description or at2.title,
                raw={"at2_title": at2.title, "at2_description": at2.description},
            )
            return Record(
                metadata=metadata,
                components=[at2.series(Component.H1, _channel(at2))],
                processing=provider_steps(None),
            )
        raise ValueError(f"unknown parse hint {hint!r} for {self.name} (zip or at2)")


ADAPTER = PeerProvider
