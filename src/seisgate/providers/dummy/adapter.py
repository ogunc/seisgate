"""Dummy provider: a synthetic upstream used to prove the adapter contract.

Upstream API (fictional, replayed from tests/fixtures/dummy):
  GET /search?minmag=&maxmag=&station=&event=&limit=   -> JSON {"count", "truncated", "records"}
  GET /records/<id>.csv                                -> native record file (see parse())
  GET /status                                          -> JSON {"status": "ok"}

Native CSV format: "# key: value" header lines, then a "time,<ch1>,<ch2>,<ch3>" column header
and one row per sample. Channels N, E, Z map to H1, H2, V.
"""

from __future__ import annotations

import csv
import io
import json
import re
import time
from datetime import UTC, datetime
from typing import Any

from seisgate.models.errors import RecordNotFound, SeisgateError
from seisgate.models.record import (
    AccelerationUnits,
    Component,
    Record,
    RecordMetadata,
    SearchQuery,
    SearchResult,
    TimeSeries,
)
from seisgate.providers.base import Credentials, HealthStatus, Provider, ProviderHealth

CHANNELS = {"N": Component.H1, "E": Component.H2, "Z": Component.V}
QUERY_PARAMS = {
    "min_magnitude": "minmag",
    "max_magnitude": "maxmag",
    "station_code": "station",
    "event_id": "event",
    "limit": "limit",
}
RECORD_ID = re.compile(r"^[A-Za-z0-9_-]+$")

# Fixture names that detect a change in each upstream response shape.
SEARCH_FIXTURE = "search_limit1.json"
RECORD_FIXTURE = "record_DUMMY-0001.csv"


def _float(value: str | None) -> float | None:
    return float(value) if value not in (None, "") else None


class DummyProvider(Provider):
    async def _search(self, query: SearchQuery, creds: Credentials | None) -> SearchResult:
        params = {
            upstream: str(getattr(query, field))
            for field, upstream in QUERY_PARAMS.items()
            if getattr(query, field) is not None
        }
        async with self.session(creds) as http:
            response = await http.get("/search", params=params)
        if response.status_code != 200:
            raise self.changed(SEARCH_FIXTURE, f"unexpected HTTP {response.status_code}")
        try:
            payload = response.json()
            records = [self._search_item(item) for item in payload["records"]]
            return SearchResult(
                records=records,
                total=payload.get("count"),
                truncated=bool(payload.get("truncated", False)),
            )
        except (ValueError, KeyError, TypeError) as exc:
            raise self.changed(SEARCH_FIXTURE, str(exc)) from exc

    def _search_item(self, item: dict[str, Any]) -> RecordMetadata:
        known = {"id", "event_id", "event_time", "magnitude", "magnitude_type", "station"}
        return RecordMetadata(
            provider=self.name,
            provider_record_id=item["id"],
            event_id=item.get("event_id"),
            event_time=item.get("event_time"),
            magnitude=item.get("magnitude"),
            magnitude_type=item.get("magnitude_type"),
            station_code=item.get("station"),
            raw={k: v for k, v in item.items() if k not in known},
        )

    async def _fetch(self, record_id: str, creds: Credentials | None) -> Record:
        if not RECORD_ID.match(record_id):
            raise RecordNotFound(self.name, record_id)
        path = f"/records/{record_id}.csv"
        async with self.session(creds) as http:
            response = await http.get(path)
        if response.status_code == 404:
            raise RecordNotFound(self.name, record_id)
        if response.status_code != 200:
            raise self.changed(RECORD_FIXTURE, f"unexpected HTTP {response.status_code}")
        record = self.parse(response.content, "csv")
        record.metadata.source_url = str(response.request.url)
        record.metadata.retrieved_at = datetime.now(UTC)
        return record

    def parse(self, raw: bytes, hint: str) -> Record:
        if hint != "csv":
            raise self.changed(RECORD_FIXTURE, f"unknown format hint {hint!r}")
        try:
            return self._parse_csv(raw.decode("utf-8"))
        except (ValueError, KeyError, IndexError) as exc:
            raise self.changed(RECORD_FIXTURE, str(exc)) from exc

    def _parse_csv(self, text: str) -> Record:
        header: dict[str, str] = {}
        lines = text.splitlines()
        body_start = 0
        for index, line in enumerate(lines):
            if not line.startswith("#"):
                body_start = index
                break
            key, sep, value = line[1:].partition(":")
            if sep:
                header[key.strip()] = value.strip()

        rows = list(csv.reader(io.StringIO("\n".join(lines[body_start:]))))
        columns, data = rows[0], [r for r in rows[1:] if r]
        if columns[0] != "time" or not data:
            raise ValueError("expected a 'time' column followed by sample rows")

        hyp = [_float(v) for v in header.get("hypocenter", ",,").split(",")]
        sta = [_float(v) for v in header.get("station", ",").split(",")]
        known = {
            "record_id", "event_id", "event_time", "magnitude", "magnitude_type", "hypocenter",
            "station_code", "station_name", "station", "vs30", "site_class", "instrument",
            "epicentral_distance_km", "units", "dt", "format",
        }  # fmt: skip
        metadata = RecordMetadata(
            provider=self.name,
            provider_record_id=header["record_id"],
            event_id=header.get("event_id"),
            event_time=header.get("event_time"),
            magnitude=_float(header.get("magnitude")),
            magnitude_type=header.get("magnitude_type"),
            hypocenter_lat=hyp[0],
            hypocenter_lon=hyp[1],
            hypocenter_depth_km=hyp[2],
            station_code=header.get("station_code"),
            station_name=header.get("station_name"),
            station_lat=sta[0],
            station_lon=sta[1],
            vs30=_float(header.get("vs30")),
            site_class=header.get("site_class"),
            instrument_type=header.get("instrument"),
            epicentral_distance_km=_float(header.get("epicentral_distance_km")),
            raw={k: v for k, v in header.items() if k not in known},
        )
        dt = float(header["dt"])
        units = AccelerationUnits(header["units"])
        components = [
            TimeSeries(
                dt=dt,
                values=[float(row[col]) for row in data],
                units=units,
                component=CHANNELS[channel],
                original_channel=channel,
            )
            for col, channel in enumerate(columns[1:], start=1)
        ]
        return Record(metadata=metadata, components=components)

    async def healthcheck(self) -> ProviderHealth:
        started = time.perf_counter()
        try:
            async with self.session() as http:
                response = await http.get("/status")
            ok = response.status_code == 200 and json.loads(response.content).get("status") == "ok"
        except (SeisgateError, ValueError) as exc:
            return ProviderHealth(provider=self.name, status=HealthStatus.DOWN, detail=str(exc))
        return ProviderHealth(
            provider=self.name,
            status=HealthStatus.OK if ok else HealthStatus.DEGRADED,
            latency_ms=(time.perf_counter() - started) * 1000,
        )


ADAPTER = DummyProvider
