"""Parser for ESM DYNA 1.2 ASCII files (eventdata format=ascii).

One file holds one component: "KEY: value" header lines (64 keys in DYNA 1.2, on 63 lines in
live ESM files, see JOINED_KEY), then one sample per line. eventdata returns them in a ZIP,
one file per component. Keys, meanings and the source of the format description:
docs/providers/esm.md#dyna-format.

Deliberately independent of the TADAS parser even though TADAS also serves DYNA 1.2: each
provider's variant can change on its own without touching the other adapter.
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
    "EVENT_ID",
    "EVENT_DATE_YYYYMMDD",
    "EVENT_TIME_HHMMSS",
    "NETWORK",
    "STATION_CODE",
    "STREAM",
    "SAMPLING_INTERVAL_S",
    "NDATA",
    "UNITS",
)

# Acceleration units as written in DYNA headers. Other data types (VEL, DIS, spectra) are not
# acceleration time series and are rejected.
UNITS = {
    "cm/s^2": AccelerationUnits.CM_S2,
    "cm/s2": AccelerationUnits.CM_S2,
    "cm/s/s": AccelerationUnits.CM_S2,
    "gal": AccelerationUnits.GAL,
    "m/s^2": AccelerationUnits.M_S2,
    "m/s2": AccelerationUnits.M_S2,
    "g": AccelerationUnits.G,
}

# Orientation = last character of STREAM (SEED channel). N/1 -> H1, E/2 -> H2, Z/3/U -> V.
ORIENTATION = {
    "N": Component.H1,
    "1": Component.H1,
    "E": Component.H2,
    "2": Component.H2,
    "Z": Component.V,
    "3": Component.V,
    "U": Component.V,
}

MODELED_KEYS = {
    "EVENT_ID",
    "EVENT_DATE_YYYYMMDD",
    "EVENT_TIME_HHMMSS",
    "EVENT_LATITUDE_DEGREE",
    "EVENT_LONGITUDE_DEGREE",
    "EVENT_DEPTH_KM",
    "MAGNITUDE_W",
    "MAGNITUDE_L",
    "NETWORK",
    "STATION_CODE",
    "STATION_NAME",
    "STATION_LATITUDE_DEGREE",
    "STATION_LONGITUDE_DEGREE",
    "LOCATION",
    "VS30_M/S",
    "INSTRUMENT",
    "EPICENTRAL_DISTANCE_KM",
    "SAMPLING_INTERVAL_S",
    "NDATA",
    "UNITS",
    "STREAM",
}

# DYNA processing fields, kept together in raw["processing"] under these keys. P4 reads them to
# avoid filtering data that ESM already filtered.
PROCESSING_KEYS = {
    "BASELINE_CORRECTION": "baseline_correction",
    "FILTER_TYPE": "filter_type",
    "FILTER_ORDER": "filter_order",
    "LOW_CUT_FREQUENCY_HZ": "low_cut_frequency_hz",
    "HIGH_CUT_FREQUENCY_HZ": "high_cut_frequency_hz",
    "PROCESSING": "processing",
    "DATA_TYPE": "data_type",
    "LATE/NORMAL_TRIGGERED": "late_normal_triggered",
}

# Keys that differ between the component files of one record; kept per component.
PER_COMPONENT_KEYS = {
    "STREAM",
    "NDATA",
    "PGA_CM/S^2",
    "TIME_PGA_S",
    "DATE_TIME_FIRST_SAMPLE_YYYYMMDD_HHMMSS",
    "DURATION_S",
    *PROCESSING_KEYS,
}

MAX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024

# A DYNA key (upper case words joined by "_") at the start of a value, e.g. "HEADER_FORMAT: ...".
JOINED_KEY = re.compile(r"^([A-Z0-9]+(?:_[A-Z0-9/^]+)+):(.*)$")
# ESM writes unknown names as the literal text "None" (EVENT_NAME, STATION_NAME).
EMPTY_VALUES = {"", "None"}


class FormatError(ValueError):
    """The bytes do not look like ESM DYNA 1.2 any more."""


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


def _text(header: dict[str, str], key: str) -> str | None:
    value = header.get(key, "").strip()
    return None if value in EMPTY_VALUES else value


def _site_class(header: dict[str, str]) -> str | None:
    """EC8 class letter: live files say "C (inferred from topography)"; the full text stays in
    raw["SITE_CLASSIFICATION_EC8"]."""
    value = _text(header, "SITE_CLASSIFICATION_EC8")
    return value.split()[0] if value else None


def _is_header_line(text: str) -> bool:
    key, sep, _ = text.partition(":")
    return bool(sep) and bool(key) and " " not in key.strip()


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
        key, value = key.strip(), value.strip()
        # Live ESM files join two keys on one line: "DATABASE_VERSION: HEADER_FORMAT: DYNA 1.2"
        # (record_one.zip). A value that itself starts with a header key is split off.
        joined = JOINED_KEY.match(value)
        if joined:
            header[key] = ""
            key, value = joined.group(1), joined.group(2).strip()
        header[key] = value

    if header.get("HEADER_FORMAT", "DYNA 1.2") != "DYNA 1.2":
        raise FormatError(f"{name}: HEADER_FORMAT is {header['HEADER_FORMAT']!r}, not DYNA 1.2")
    missing = [key for key in REQUIRED_KEYS if not header.get(key)]
    if missing:
        raise FormatError(f"{name}: header lacks {', '.join(missing)}")
    npts = int(_float(header, "NDATA") or 0)
    if npts != len(values):
        raise FormatError(f"{name}: NDATA is {npts} but {len(values)} samples follow")
    units = UNITS.get(header["UNITS"].lower())
    if units is None:
        raise FormatError(f"{name}: UNITS {header['UNITS']!r} is not an acceleration unit")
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


def processing_code(text: str | None) -> str | None:
    """ESM processing description (DYNA PROCESSING, flatfile processing_type) -> eventdata
    processing-type code: MP, AP, MB or CV. None when the text is not recognised."""
    lower = (text or "").lower()
    if "ebasco" in lower:
        return "MB"
    if "manual" in lower:
        return "MP"
    if "automatic" in lower:
        return "AP"
    if "convert" in lower or "unprocessed" in lower:
        return "CV"
    return None


def record_id(header: dict[str, str]) -> str:
    """<ESM event id>.<network>.<station>.<location>.<band+instrument>[.<processing>], e.g.
    SYN-20230206_0000001.XX.9901..HN.MP: the values eventdata needs to select one record."""
    parts = [
        header["EVENT_ID"],
        header["NETWORK"],
        header["STATION_CODE"],
        header.get("LOCATION", ""),
        header["STREAM"][:2],
    ]
    code = processing_code(header.get("PROCESSING"))
    if code:
        parts.append(code)
    return ".".join(parts)


def _event_time(header: dict[str, str]) -> datetime:
    stamp = header["EVENT_DATE_YYYYMMDD"] + header["EVENT_TIME_HHMMSS"]
    try:
        # ESM origin times are UTC (docs/providers/esm.md#field-mapping).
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
    """What ESM already did, from the DYNA header (docs/processing.md#provenance-model): one
    step per operation and parameter set; `components` stays empty when all files agree."""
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
    if len({f.series.dt for f in files}) != 1:
        raise FormatError("components have different sampling intervals")

    magnitude = _float(first, "MAGNITUDE_W")
    magnitude_type = "Mw" if magnitude is not None else None
    if magnitude is None:
        magnitude = _float(first, "MAGNITUDE_L")
        magnitude_type = "ML" if magnitude is not None else None

    raw: dict[str, Any] = {
        k: v for k, v in first.items() if k not in MODELED_KEYS and k not in PER_COMPONENT_KEYS
    }
    raw["processing"] = {name: first[key] for key, name in PROCESSING_KEYS.items() if key in first}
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
        event_id=first["EVENT_ID"],
        event_time=_event_time(first),
        magnitude=magnitude,
        magnitude_type=magnitude_type,
        hypocenter_lat=_float(first, "EVENT_LATITUDE_DEGREE"),
        hypocenter_lon=_float(first, "EVENT_LONGITUDE_DEGREE"),
        hypocenter_depth_km=_float(first, "EVENT_DEPTH_KM"),
        station_code=first["STATION_CODE"],
        station_name=_text(first, "STATION_NAME"),
        station_lat=_float(first, "STATION_LATITUDE_DEGREE"),
        station_lon=_float(first, "STATION_LONGITUDE_DEGREE"),
        vs30=vs30 if vs30 and vs30 > 0 else None,
        site_class=_site_class(first),
        # INSTRUMENT is empty in live files; INSTRUMENT_ANALOG/DIGITAL carries the A/D/U code
        # the flatfile calls instrument_type_code.
        instrument_type=_text(first, "INSTRUMENT") or _text(first, "INSTRUMENT_ANALOG/DIGITAL"),
        epicentral_distance_km=_float(first, "EPICENTRAL_DISTANCE_KM"),
        raw=raw,
    )
    return Record(
        metadata=metadata,
        components=[f.series for f in files],
        processing=provider_steps(files),
    )


def read_zip(raw: bytes, _depth: int = 0) -> list[ComponentFile]:
    """Every .asc member (also in one level of nested ZIPs), read in memory only."""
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
            lower = info.filename.lower()
            if lower.endswith(".zip"):
                files.extend(read_zip(archive.read(info), _depth + 1))
            elif lower.endswith(".asc"):
                files.append(parse_component(archive.read(info), info.filename))
    if not files:
        raise FormatError("ZIP contains no DYNA .asc files")
    return files
