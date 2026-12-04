"""Generate the synthetic TADAS fixtures in tests/fixtures/tadas from the layout of real responses.

AFAD data is not redistributed: the repository holds no TADAS record and no TADAS search row. This
script reads the real responses in $SEISGATE_REAL_FIXTURES_DIR/tadas (tools/record_tadas_fixtures)
and writes fixtures with the same layout and invented content:

- record_one.zip, record_9901.zip (layouts of record_one.zip and record_4615.zip): ZIP member name
  pattern, asc2 header keys, their order and line format, sample line format; every value invented
  or, for a fixed vocabulary (units, stream, filter type, ...), kept. A header key with a value the
  script does not know stops it, so a new upstream key can never leak its value;
- search_small.json: the real rows' keys, key order and value types; six invented rows whose PGA,
  PGV, PGD, Arias, T90, SA and Housner values are computed from the synthetic records with
  seisgate's own processing;
- guest_login.json: the real keys; layers and addresses invented, every token, key or URL carrying
  a key replaced by REDACTED.

search_empty.json and download_result106.json hold no provider data and are left alone.

Usage (after re-recording, with SEISGATE_REAL_FIXTURES_DIR set):
    python -m tools.make_tadas_synthetic_fixtures
Deterministic: the same real layouts give the same bytes.
"""

from __future__ import annotations

import io
import json
import math
import sys
import zipfile
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import numpy as np

import seisgate.providers.tadas.adapter as tadas
from seisgate.models.record import Record
from seisgate.processing.intensity import intensity_measures
from seisgate.processing.spectra import response_spectrum
from seisgate.providers import get_provider
from tools.record_fixture import FIXTURES_ROOT, REDACTED
from tools.synthetic_layout import (
    ZIP_TIME,
    housner,
    real_bytes,
    real_meta,
    rebuild_header,
    significant,
    split_header,
    write_fixture,
)
from tools.synthetic_motion import Band, Motion, render

PROVIDER = "tadas"
OUT = FIXTURES_ROOT / PROVIDER
DT = 0.01
BAND = Band(0.04, 35.0, 1)  # what the synthetic header says was applied
NETWORK = "XX"
LONG_STATION, SHORT_STATION = "9901", "9902"  # record_9901.zip, record_one.zip
CHANNELS = (("E", "HNE", "H2"), ("N", "HNN", "H1"), ("U", "HNZ", "V"))  # file letter, stream


@dataclass(frozen=True)
class Event:
    """An invented earthquake. Its time, magnitude and distances satisfy the adapter's smoke
    query, so the replayed search answers what it was asked."""

    name: str
    number: int
    time: str  # YYYYMMDDHHMMSS, UTC
    magnitude: float
    lat: float
    lon: float
    depth: float

    @property
    def iso(self) -> str:
        t = self.time
        return f"{t[:4]}-{t[4:6]}-{t[6:8]}T{t[8:10]}:{t[10:12]}:{t[12:]}"

    def first_sample(self) -> str:
        """A few seconds before the origin time, as real records start."""
        start = datetime.strptime(self.time, "%Y%m%d%H%M%S") - timedelta(seconds=5)
        return start.strftime("%Y%m%d_%H%M%S")


@dataclass(frozen=True)
class Station:
    """An invented station and the motion it recorded."""

    code: str
    repi: float  # km
    azimuth: float  # degrees from north, event to station
    vs30: int
    ec8: str
    npts: int
    motion: Motion

    def position(self, event: Event) -> tuple[float, float]:
        north = self.repi * math.cos(math.radians(self.azimuth)) / 111.2
        east = self.repi * math.sin(math.radians(self.azimuth)) / 111.2
        return (
            round(event.lat + north, 5),
            round(event.lon + east / math.cos(math.radians(event.lat)), 5),
        )

    def record_id(self, event: Event) -> str:
        return f"{event.time}_{self.code}"


EVENT_A = Event("Synthetic Event A", 90001, "20230206013000", 7.6, 40.0, 30.0, 10.0)

# Seeds follow the station code (9901: 901, ...), never an outcome.
STATIONS = (
    Station("9901", 12.5, 20.0, 360, "B", 12000,
            Motion(901, 120.0, (480.0, 410.0, 260.0), 12.0, 6.0, 14.0, 9.0, 0.4)),
    Station("9902", 23.75, 250.0, 450, "B", 4200,
            Motion(902, 42.0, (290.0, 335.0, 170.0), 8.0, 3.0, 5.0, 3.0, 0.9)),
    Station("9903", 9.25, 110.0, 280, "C", 12000,
            Motion(903, 120.0, (620.0, 560.0, 390.0), 10.0, 7.0, 18.0, 10.0, 0.3)),
    Station("9904", 17.0, 300.0, 520, "B", 9000,
            Motion(904, 90.0, (350.0, 300.0, 210.0), 9.0, 4.0, 10.0, 7.0, 0.6)),
    Station("9905", 20.25, 175.0, 800, "A", 9000,
            Motion(905, 90.0, (240.0, 265.0, 150.0), 11.0, 4.0, 9.0, 6.0, 1.2)),
    Station("9906", 14.5, 60.0, 320, "C", 11000,
            Motion(906, 110.0, (410.0, 455.0, 230.0), 10.0, 5.0, 13.0, 8.0, 0.5)),
)  # fmt: skip


def station(code: str) -> Station:
    return next(s for s in STATIONS if s.code == code)


# -- records -------------------------------------------------------------------------------------

# Header values that are format vocabulary, not data: kept as they are.
KEPT = {
    "SAMPLING_INTERVAL_S", "STREAM", "UNITS", "BASELINE_CORRECTION", "FILTER_TYPE",
    "LATE/NORMAL_TRIGGERED", "HEADER_FORMAT", "DATA_TYPE", "PROCESSING", "USER1",
    "DATE_TIME_FIRST_SAMPLE_PRECISION",
}  # fmt: skip


def header_values(event: Event, site: Station, pga: float) -> dict[str, str]:
    lat, lon = site.position(event)
    return {
        "EVENT_NAME": event.name,
        "EVENT_ID": "0",
        "EVENT_DATE_YYYYMMDD": event.time[:8],
        "EVENT_TIME_HHMMSS": event.time[8:],
        "EVENT_LATITUDE_DEGREE": str(event.lat),
        "EVENT_LONGITUDE_DEGREE": str(event.lon),
        "EVENT_DEPTH_KM": str(event.depth),
        "HYPOCENTER_REFERENCE": "SYNTHETIC",
        "MAGNITUDE_W": str(event.magnitude),
        "MAGNITUDE_W_REFERENCE": "SYNTHETIC",
        "NETWORK": NETWORK,
        "STATION_CODE": site.code,
        "STATION_LATITUDE_DEGREE": f"{lat:.6f}",
        "STATION_LONGITUDE_DEGREE": f"{lon:.6f}",
        "STATION_ELEVATION_M": "100.0",
        "LOCATION": "Synthetic_Site",
        "VS30_M/S": str(site.vs30),
        "SITE_CLASSIFICATION_EC8": site.ec8,
        "EPICENTRAL_DISTANCE_KM": f"{site.repi:.2f}",
        "DATE_TIME_FIRST_SAMPLE_YYYYMMDD_HHMMSS": event.first_sample(),
        "NDATA": str(site.npts),
        "INSTRUMENT": "sensor = SYNTHETIC | digitizer = ",
        "PGA_CM/S^2": f"{pga:.3f}",
        "FILTER_ORDER": str(BAND.order),
        "LOW_CUT_FREQUENCY_HZ": str(BAND.low),
        "HIGH_CUT_FREQUENCY_HZ": str(BAND.high),
        "DATA_LICENSE": "S (synthetic, no provider data)",
        "DATA_CITATION": "Synthetic record for seisgate tests, not an AFAD record",
        "DATA_CREATOR": "seisgate",
        "ORIGINAL_DATA_MEDIATOR_CITATION": ": seisgate synthetic fixture",
        "ORIGINAL_DATA_MEDIATOR": "SEISGATE",
        "ORIGINAL_DATA_CREATOR_CITATION": "SEISGATE",
        "ORIGINAL_DATA_CREATOR": f"network: {NETWORK}",
    }


def record_zip(layout: bytes, event: Event, site: Station) -> bytes:
    """A download of `site`, in the layout of a real download."""
    motion = render(site.motion, DT, site.npts, BAND)
    buffer = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(layout)) as real,
        zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive,
    ):
        infos = real.infolist()
        suffixes = [info.filename.rpartition("_ap_Acc_")[2] for info in infos]
        if sorted(suffixes) != [f"{letter}.asc" for letter, _, _ in CHANNELS]:
            raise SystemExit(f"unexpected ZIP members: {[i.filename for i in infos]}")
        for info, suffix in zip(infos, suffixes, strict=True):
            _, stream, component = next(c for c in CHANNELS if suffix.startswith(c[0]))
            samples = motion[component]
            lines, decimals = split_header(real.read(info))
            if f"STREAM: {stream}" not in lines:
                raise SystemExit(f"{info.filename} does not hold {stream}")
            pga = float(np.max(np.abs(samples)))
            header = rebuild_header(lines, header_values(event, site, pga), KEPT)
            body = [f"{v:.{decimals}f}" for v in samples]
            member = zipfile.ZipInfo(f"{site.record_id(event)}_ap_Acc_{suffix}", ZIP_TIME)
            member.create_system, member.external_attr = info.create_system, info.external_attr
            text = "\n".join([*header, *body]) + "\n"
            archive.writestr(member, text.encode("utf-8"), zipfile.ZIP_DEFLATED)
    return buffer.getvalue()


# -- search rows ---------------------------------------------------------------------------------


def measured(record: Record) -> dict[str, float]:
    """The per record values a search row carries, from seisgate's own processing."""
    out: dict[str, float] = {}
    suffix = {"HNE": "e", "HNN": "n", "HNZ": "u"}
    measures = intensity_measures(record).components
    for name in ("pga", "pgv", "pgd"):
        out[name] = max(getattr(m, name).value for m in measures)
    for ts, m in zip(record.components, measures, strict=True):
        s = suffix[str(ts.original_channel)]
        sa = response_spectrum(ts, [0.3, 1.0, 3.0]).sa
        out |= {f"sa{i}{s}": v for i, v in enumerate(sa, start=1)}
        out[f"t90{s}"] = round(m.d5_95.duration_s, 2)
        out[f"arias{s}"] = m.arias.value * 100  # cm/s
        out[f"housner{s}"] = housner(ts)
    return {k: significant(v) for k, v in out.items()}


def search_row(
    layout: dict[str, Any], event: Event, site: Station, waveform_id: int, values: dict[str, float]
) -> dict[str, Any]:
    """One invented row with the keys, key order and value types of the real row `layout`."""
    lat, lon = site.position(event)
    invented: dict[str, Any] = {
        "waveformId": waveform_id,
        "eventId": event.number,
        "stationId": int(site.code),
        "samplingRate": 1 / DT,
        "eaEventId": event.number + 900000,
        "eventDate": event.iso,
        "mw": event.magnitude,
        "mtype": "MW",
        "mvalue": event.magnitude,
        "network": NETWORK,
        "stationCode": site.code,
        "epicentralDistance": site.repi,
        "rjb": round(site.repi * 0.5, 3),
        "rrup": round(math.hypot(site.repi * 0.5, event.depth), 3),
        "repi": site.repi,
        "rhyp": round(math.hypot(site.repi, event.depth), 3),
        "relatedStationLongitude": lon,
        "relatedStationLatitude": lat,
        "relatedStrike1": 45.0,
        "relatedDip1": 80.0,
        "relatedRake1": 10.0,
        "relatedStrike2": 135.0,
        "relatedDip2": 80.0,
        "relatedRake2": 170.0,
        "relatedDepth": event.depth,
        "relatedEarthquakeLongitude": event.lon,
        "relatedEarthquakeLatitude": event.lat,
        "recordFilename": site.record_id(event),
        "isUnprocessed": True,
        "isManual": False,
        "isAuto": False,
        **values,
    }
    row: dict[str, Any] = {}
    for key, real in layout.items():
        if real is None:
            row[key] = None
        elif key not in invented or type(invented[key]) is not type(real):
            raise SystemExit(f"real row key {key!r}: no invented value of type {type(real)}")
        else:
            row[key] = invented[key]
    return row


# -- guest login ---------------------------------------------------------------------------------


def synthetic_login(real: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in real.items():
        if key == "layers":
            out[key] = [synthetic_layer(layer, n) for n, layer in enumerate(value, start=1)]
        elif key == "token":
            out[key] = REDACTED
        elif key in ("username", "rolenames", "authObjects"):
            out[key] = value  # the public guest name and the web client's page names
        else:
            raise SystemExit(f"real login key {key!r} is not known to this script")
    return out


def synthetic_layer(layer: dict[str, Any], n: int) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in layer.items():
        if key == "layerUrl":
            carries_key = "key=" in value.lower() or "token=" in value.lower()
            out[key] = REDACTED if carries_key else f"https://maps.example.invalid/{n}/{{z}}/{{x}}"
        elif isinstance(value, bool) or value in ("", None):
            out[key] = value
        elif isinstance(value, int):
            out[key] = n
        else:
            out[key] = f"Synthetic {key} {n}"
    return out


# -- writing -------------------------------------------------------------------------------------


def real_rows() -> list[dict[str, Any]]:
    data: list[dict[str, Any]] = json.loads(real_bytes(PROVIDER, "search_small.json"))
    return data


def parsed(raw: bytes) -> Record:
    return get_provider(PROVIDER).parse(raw, "asc2-zip")


def record_layout() -> bytes:
    return real_bytes(PROVIDER, "record_one.zip")


def synthetic_record(event: Event, site: Station) -> Record:
    """The canonical record of `site`, as the adapter parses its synthetic download."""
    return parsed(record_zip(record_layout(), event, site))


def main() -> int:
    for name, real_name, code in (
        ("record_one.zip", "record_one.zip", SHORT_STATION),
        ("record_9901.zip", "record_4615.zip", LONG_STATION),
    ):
        site = station(code)
        record_id = site.record_id(EVENT_A)
        disposition = f"inline; filename=GuestUser_Acc_{record_id}.zip"
        write_fixture(
            OUT,
            name,
            record_zip(real_bytes(PROVIDER, real_name), EVENT_A, site),
            real_meta(PROVIDER, real_name),
            "Generated by tools/make_tadas_synthetic_fixtures.py: real layout, invented event and "
            f"station {code}, samples from tools/synthetic_motion.py.",
            headers={"content-disposition": disposition, "content-type": "application/zip"},
            request_json=tadas.download_body(record_id),
        )
    layout_row = real_rows()[0]
    rows = [
        search_row(layout_row, EVENT_A, site, 900000 + int(site.code),
                   measured(synthetic_record(EVENT_A, site)))
        for site in STATIONS
    ]  # fmt: skip
    write_fixture(
        OUT,
        "search_small.json",
        json.dumps(rows, separators=(",", ":"), ensure_ascii=False).encode("utf-8"),
        real_meta(PROVIDER, "search_small.json"),
        "Generated by tools/make_tadas_synthetic_fixtures.py: real keys and types, invented rows; "
        "per record values computed from the synthetic records by seisgate.",
    )
    login = json.loads(real_bytes(PROVIDER, "guest_login.json"))
    write_fixture(
        OUT,
        "guest_login.json",
        json.dumps(synthetic_login(login), ensure_ascii=False).encode("utf-8"),
        real_meta(PROVIDER, "guest_login.json"),
        "Generated by tools/make_tadas_synthetic_fixtures.py: real keys, invented map layers; "
        "token and every URL carrying a key replaced by REDACTED.",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
