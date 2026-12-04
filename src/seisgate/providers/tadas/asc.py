"""Parser for TADAS "asc2" downloads: ESM style ASCII files (HEADER_FORMAT DYNA 1.2).

One file holds one component: a block of "KEY: value" header lines, then one sample per line.
A download is a ZIP with one such file per component (<recordFilename>_ap_Acc_<E|N|U>.asc).
Header keys and meanings: docs/providers/tadas.md#file-format.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from seisgate.models.record import (
    AccelerationUnits,
    Component,
    ProcessingStep,
    Record,
    RecordMetadata,
    StepSource,
    TimeSeries,
)

REQUIRED_KEYS = (
    "EVENT_DATE_YYYYMMDD",
    "EVENT_TIME_HHMMSS",
    "STATION_CODE",
    "STREAM",
    "SAMPLING_INTERVAL_S",
    "NDATA",
    "UNITS",
)

UNITS = {
    "cm/s^2": AccelerationUnits.CM_S2,
    "cm/s2": AccelerationUnits.CM_S2,
    "cm/s/s": AccelerationUnits.CM_S2,
    "gal": AccelerationUnits.GAL,
    "m/s^2": AccelerationUnits.M_S2,
    "m/s2": AccelerationUnits.M_S2,
    "g": AccelerationUnits.G,
}

# Last letter of STREAM (HNE, HNN, HNZ) or of the file name (_E, _N, _U).
ORIENTATION = {"N": Component.H1, "E": Component.H2, "Z": Component.V, "U": Component.V}

# Header keys turned into RecordMetadata fields; everything else goes to RecordMetadata.raw.
MODELED_KEYS = {
    "EVENT_DATE_YYYYMMDD",
    "EVENT_TIME_HHMMSS",
    "EVENT_LATITUDE_DEGREE",
    "EVENT_LONGITUDE_DEGREE",
    "EVENT_DEPTH_KM",
    "MAGNITUDE_W",
    "MAGNITUDE_L",
    "STATION_CODE",
    "STATION_NAME",
    "STATION_LATITUDE_DEGREE",
    "STATION_LONGITUDE_DEGREE",
    "VS30_M/S",
    "SITE_CLASSIFICATION_EC8",
    "INSTRUMENT",
    "EPICENTRAL_DISTANCE_KM",
    "SAMPLING_INTERVAL_S",
    "NDATA",
    "UNITS",
    "STREAM",
}

# Keys that differ between the component files of one record; kept per component in raw.
PER_COMPONENT_KEYS = {
    "STREAM",
    "NDATA",
    "PGA_CM/S^2",
    "TIME_PGA_S",
    "DATE_TIME_FIRST_SAMPLE_YYYYMMDD_HHMMSS",
    "DURATION_S",
}

MAX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024  # a 3 component record is a few MB at most


class FormatError(ValueError):
    """The bytes do not look like a TADAS asc2 download any more."""


@dataclass
class ComponentFile:
    name: str
    header: dict[str, str]
    series: TimeSeries


def _decode(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def _float(header: dict[str, str], key: str) -> float | None:
    value = header.get(key, "").strip()
    if not value:
        return None
    try:
        return float(value)
    except ValueError as exc:
        raise FormatError(f"{key} is not a number: {value!r}") from exc


def parse_component(raw: bytes, name: str = "<component>") -> ComponentFile:
    header: dict[str, str] = {}
    values: list[float] = []
    for number, line in enumerate(_decode(raw).splitlines(), start=1):
        text = line.strip()
        if not text:
            continue
        if values or not _is_header_line(text):
            try:
                values.append(float(text))
            except ValueError as exc:
                raise FormatError(f"{name} line {number}: expected a sample, got {text!r}") from exc
            continue
        key, _, value = text.partition(":")
        header[key.strip()] = value.strip()

    missing = [key for key in REQUIRED_KEYS if not header.get(key)]
    if missing:
        raise FormatError(f"{name}: header lacks {', '.join(missing)}")
    npts = int(_float(header, "NDATA") or 0)
    if npts != len(values):
        raise FormatError(f"{name}: NDATA is {npts} but {len(values)} samples follow")
    units = UNITS.get(header["UNITS"].lower())
    if units is None:
        raise FormatError(f"{name}: unknown UNITS {header['UNITS']!r}")
    stream = header["STREAM"]
    component = ORIENTATION.get(stream[-1:].upper())
    if component is None:
        raise FormatError(f"{name}: cannot tell the orientation of STREAM {stream!r}")
    dt = _float(header, "SAMPLING_INTERVAL_S")
    if not dt or dt <= 0:
        raise FormatError(f"{name}: invalid SAMPLING_INTERVAL_S")
    series = TimeSeries(
        dt=dt, values=values, units=units, component=component, original_channel=stream
    )
    return ComponentFile(name=name, header=header, series=series)


def _is_header_line(text: str) -> bool:
    key, sep, _ = text.partition(":")
    return bool(sep) and bool(key) and " " not in key.strip()


def record_id(header: dict[str, str]) -> str:
    """TADAS recordFilename: <event YYYYMMDDHHMMSS>_<station code>."""
    return f"{header['EVENT_DATE_YYYYMMDD']}{header['EVENT_TIME_HHMMSS']}_{header['STATION_CODE']}"


def _event_time(header: dict[str, str]) -> datetime:
    stamp = header["EVENT_DATE_YYYYMMDD"] + header["EVENT_TIME_HHMMSS"]
    try:
        # TADAS reports UTC (docs/providers/tadas.md#time-zone).
        return datetime.strptime(stamp, "%Y%m%d%H%M%S").replace(tzinfo=UTC)
    except ValueError as exc:
        raise FormatError(f"invalid event date/time {stamp!r}") from exc


# A BASELINE_CORRECTION value saying nothing was done.
NOT_DONE = re.compile(r"\b(NOT|NONE|NO)\b", re.IGNORECASE)


def _baseline_params(header: dict[str, str]) -> dict[str, Any] | None:
    method = header.get("BASELINE_CORRECTION", "").strip()
    if not method or NOT_DONE.search(method):
        return None
    return {"method": method}


def _filter_params(header: dict[str, str]) -> dict[str, Any] | None:
    kind = header.get("FILTER_TYPE", "").strip()
    low, high = _float(header, "LOW_CUT_FREQUENCY_HZ"), _float(header, "HIGH_CUT_FREQUENCY_HZ")
    if not kind and low is None and high is None:
        return None
    order = _float(header, "FILTER_ORDER")
    return {
        "type": kind.lower() or None,
        "order": int(order) if order is not None else None,
        "low_cut_hz": low,
        "high_cut_hz": high,
    }


def provider_steps(files: list[ComponentFile]) -> list[ProcessingStep]:
    """What AFAD already did, from the header (docs/processing.md#provenance-model): one step
    per operation and parameter set; `components` stays empty when all files agree."""
    steps: list[ProcessingStep] = []
    for operation, params_of in (("baseline", _baseline_params), ("filter", _filter_params)):
        groups: dict[str, tuple[dict[str, Any], list[Component], str]] = {}
        for f in files:
            params = params_of(f.header)
            if params is not None:
                key = json.dumps(params, sort_keys=True)
                note = f.header.get("PROCESSING", "").strip()
                groups.setdefault(key, (params, [], note))[1].append(f.series.component)
        for params, components, note in groups.values():
            steps.append(
                ProcessingStep(
                    operation=operation,
                    parameters=params,
                    source=StepSource.PROVIDER,
                    components=[] if len(components) == len(files) else components,
                    note=note or None,
                )
            )
    return steps


def build_record(files: list[ComponentFile], provider: str) -> Record:
    if not files:
        raise FormatError("no component files")
    files = sorted(files, key=lambda f: list(Component).index(f.series.component))
    first = files[0].header
    ids = {record_id(f.header) for f in files}
    if len(ids) != 1:
        raise FormatError(f"component files belong to different records: {sorted(ids)}")
    dts = {f.series.dt for f in files}
    if len(dts) != 1:
        raise FormatError(f"components have different sampling intervals: {sorted(dts)}")

    magnitude = _float(first, "MAGNITUDE_W")
    magnitude_type = "Mw" if magnitude is not None else None
    if magnitude is None:
        magnitude = _float(first, "MAGNITUDE_L")
        magnitude_type = "ML" if magnitude is not None else None

    common_keys = [k for k in first if k not in MODELED_KEYS and k not in PER_COMPONENT_KEYS]
    raw: dict[str, Any] = {k: first[k] for k in common_keys}
    raw["per_component"] = {
        f.series.original_channel: {
            k: f.header[k] for k in sorted(PER_COMPONENT_KEYS) if k in f.header
        }
        for f in files
    }
    vs30 = _float(first, "VS30_M/S")
    metadata = RecordMetadata(
        provider=provider,
        provider_record_id=ids.pop(),
        event_time=_event_time(first),
        magnitude=magnitude,
        magnitude_type=magnitude_type,
        hypocenter_lat=_float(first, "EVENT_LATITUDE_DEGREE"),
        hypocenter_lon=_float(first, "EVENT_LONGITUDE_DEGREE"),
        hypocenter_depth_km=_float(first, "EVENT_DEPTH_KM"),
        station_code=first["STATION_CODE"],
        station_name=first.get("STATION_NAME") or None,
        station_lat=_float(first, "STATION_LATITUDE_DEGREE"),
        station_lon=_float(first, "STATION_LONGITUDE_DEGREE"),
        vs30=vs30 if vs30 and vs30 > 0 else None,
        site_class=first.get("SITE_CLASSIFICATION_EC8") or None,
        instrument_type=first.get("INSTRUMENT") or None,
        epicentral_distance_km=_float(first, "EPICENTRAL_DISTANCE_KM"),
        raw=raw,
    )
    return Record(
        metadata=metadata,
        components=[f.series for f in files],
        processing=provider_steps(files),
    )


def read_zip(raw: bytes, _depth: int = 0) -> list[ComponentFile]:
    """Read every .asc member (also inside one level of nested ZIPs) in memory; nothing
    touches the disk."""
    if _depth > 1:
        raise FormatError("ZIP nested more than one level deep")
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as exc:
        raise FormatError("download is not a ZIP archive") from exc
    files: list[ComponentFile] = []
    total = 0
    with archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            total += info.file_size
            if total > MAX_UNCOMPRESSED_BYTES:
                raise FormatError("ZIP content is implausibly large")
            data = archive.read(info)
            lower = info.filename.lower()
            if lower.endswith(".zip"):
                files.extend(read_zip(data, _depth + 1))
            elif lower.endswith(".asc"):
                files.append(parse_component(data, info.filename))
    if not files:
        raise FormatError("ZIP contains no .asc component files")
    return files
