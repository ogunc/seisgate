"""ESM adapter: open flatfile search, token protected eventdata download.

Services, token flow and evidence: docs/providers/esm.md. In short:
  search      GET  https://esm-db.eu/esmws/flatfile/1/query         (open, one row per record)
  health      GET  https://esm-db.eu/fdsnws/event/1/query           (open, cheap)
  token       POST https://esm-db.eu/esmws/generate-signed-message/1/query   (user account)
  download    POST https://esm-db.eu/esmws/eventdata/1/query          (token)
"""

from __future__ import annotations

import base64
import binascii
import csv
import io
import json
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx

from seisgate.models.errors import (
    ProviderAuthFailed,
    ProviderAuthRequired,
    ProviderChanged,
    ProviderRateLimited,
    RecordNotFound,
    SeisgateError,
    UnsupportedParameter,
)
from seisgate.models.record import Record, RecordMetadata, SearchQuery, SearchResult
from seisgate.providers.base import (
    Credentials,
    HealthStatus,
    HttpSession,
    Provider,
    ProviderHealth,
)
from seisgate.providers.esm import dyna

FLATFILE_PATH = "/esmws/flatfile/1/query"
FDSN_EVENT_PATH = "/fdsnws/event/1/query"
TOKEN_PATH = "/esmws/generate-signed-message/1/query"
EVENTDATA_PATH = "/esmws/eventdata/1/query"

# Fixtures whose tests detect a change in each upstream response shape, all recorded live.
FLATFILE_FIXTURE = "flatfile_small.csv"
EVENT_FIXTURE = "event_small.txt"
# Token, redacted (token_bad_password.json holds the refusal).
TOKEN_FIXTURE = "token_ok.txt"
# eventdata for XX.9901 MP: three DYNA 1.2 files
# <net>.<sta>.<loc>.<cha>.D.<event>.ACC.<processing>.ASC in one ZIP. Also the DYNA reference.
EVENTDATA_FIXTURE = "record_one.zip"
DYNA_FIXTURE = EVENTDATA_FIXTURE
CLEARSIGN_START = "-----BEGIN PGP SIGNED MESSAGE-----"

# <event>.<network>.<station>.<location>.<band+instrument>[.<processing>]; no wildcards, so
# one fetch can never become a bulk download.
RECORD_ID = re.compile(
    r"^(?P<event>[A-Za-z0-9_-]+)\.(?P<network>[A-Za-z0-9]{1,2})\.(?P<station>[A-Za-z0-9]{1,5})"
    r"\.(?P<location>[A-Za-z0-9]{0,2})\.(?P<channel>[A-Za-z0-9]{2})(?:\.(?P<processing>MP|AP|MB|CV))?$"
)
DEFAULT_PROCESSING = "MP"

PARSE_HINTS = ("dyna", "zip")

# SearchQuery field -> flatfile query option (docs/providers/esm.md#search-mapping).
QUERY_FIELDS = {
    "start_time": "starttime",
    "end_time": "endtime",
    "min_magnitude": "min-magnitude",
    "max_magnitude": "max-magnitude",
    "min_distance_km": "min-epicentral-distance",
    "max_distance_km": "max-epicentral-distance",
    "min_vs30": "min-vs30",
    "max_vs30": "max-vs30",
    "station_code": "station",
    "event_id": "eventid",
    "min_lat": "min-event-latitude",
    "max_lat": "max-event-latitude",
    "min_lon": "min-event-longitude",
    "max_lon": "max-event-longitude",
}
# ESM matches eventid and station as substrings by default (contains-string=True). seisgate
# does not send contains-string=False: a request with it was answered HTTP 400 (error_400.json).

# Flatfile columns the normalizer reads; missing ones mean the response shape changed.
REQUIRED_COLUMNS = (
    "esm_event_id",
    "event_time",
    "ev_latitude",
    "ev_longitude",
    "ev_depth_km",
    "mw",
    "ml",
    "ms",
    "mb",
    "md",
    "m",
    "network_code",
    "station_code",
    "location_code",
    "channel_code",
    "st_latitude",
    "st_longitude",
    "preferred_vs30_m_s",
    "preferred_ec8_code",
    "epi_dist",
    "hyp_dist",
    "jb_dist",
    "rup_dist",
    "instrument_type_code",
)
MODELED_COLUMNS = set(REQUIRED_COLUMNS) - {"ml", "ms", "mb", "md", "m"}
MAGNITUDE_COLUMNS = (
    ("mw", "Mw"),
    ("ml", "ML"),
    ("ms", "Ms"),
    ("mb", "mb"),
    ("md", "Md"),
    ("m", "M"),
)

# Columns of ESM's FDSN event text output (pipe separated), used by the healthcheck.
EVENT_COLUMNS = (
    "ev_id",
    "origin_time",
    "latitude",
    "longitude",
    "depth_km",
    "origin_ref_abbr",
    "mag_value",
    "mag_type_code",
    "mag_ref_abbr",
    "event_name",
)

SMOKE_QUERY = SearchQuery(
    start_time=datetime(2023, 2, 6, 1, 0, tzinfo=UTC),
    end_time=datetime(2023, 2, 6, 2, 0, tzinfo=UTC),
    min_magnitude=7.5,
    max_magnitude=8.0,
    min_distance_km=0.0,
    max_distance_km=25.0,
)
EMPTY_QUERY = SearchQuery(
    start_time=datetime(1900, 1, 1, tzinfo=UTC),
    end_time=datetime(1900, 1, 1, 23, 59, 59, tzinfo=UTC),
)
# Healthcheck: the FDSN event request recorded as event_small.txt.
HEALTH_PARAMS = {
    "starttime": "2023-02-06T01:00:00",
    "endtime": "2023-02-06T02:00:00",
    "minmagnitude": "7.5",
    "format": "text",
}


def esm_time(value: datetime) -> str:
    """flatfile time format: YYYY-MM-DDTHH:MM:SS, in UTC."""
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S")


def esm_value(value: Any) -> str:
    if isinstance(value, datetime):
        return esm_time(value)
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def flatfile_params(query: SearchQuery) -> dict[str, str]:
    params: dict[str, str] = {}
    for field, option in QUERY_FIELDS.items():
        value = getattr(query, field)
        if value is not None:
            params[option] = esm_value(value)
    return params


def esm_error_message(response: httpx.Response) -> str:
    """ESM errors are JSON ({"http_code", "http_label", "exit_message"}), even when labelled
    text/html (error_400.json); fall back to the plain text body."""
    try:
        data = json.loads(response.content)
    except ValueError:
        data = None
    if isinstance(data, dict) and data.get("exit_message"):
        return str(data["exit_message"])
    text = response.text.strip()
    if text.startswith("<"):
        return f"HTTP {response.status_code} (HTML error page)"
    return text[:300] or f"HTTP {response.status_code}"


def record_id(
    event_id: str, network: str, station: str, location: str, channel: str, processing: str | None
) -> str:
    """<ESM event id>.<network>.<station>.<location>.<band+instrument>[.<processing>], e.g.
    SYN-20230206_0000001.XX.9901..HN.MP. The same id the DYNA parser derives from a header."""
    parts = [event_id, network, station, location, channel]
    if processing:
        parts.append(processing)
    return ".".join(parts)


@dataclass(frozen=True)
class RecordKey:
    event: str
    network: str
    station: str
    location: str
    channel: str
    processing: str

    @classmethod
    def parse(cls, value: str) -> RecordKey | None:
        match = RECORD_ID.match(value)
        if not match:
            return None
        parts = match.groupdict()
        return cls(
            event=parts["event"],
            network=parts["network"],
            station=parts["station"],
            location=parts["location"],
            channel=parts["channel"],
            processing=parts["processing"] or DEFAULT_PROCESSING,
        )

    @property
    def identity(self) -> str:
        """The record without its processing type: event.network.station.location.channel."""
        return ".".join((self.event, self.network, self.station, self.location, self.channel))


def eventdata_params(key: RecordKey) -> dict[str, str]:
    """eventdata options for exactly one record, DYNA 1.2 ASCII in a ZIP, acceleration.

    A blank location is left out (service default `*`): the documented `location=--` is
    answered HTTP 400 "argument --location/--location-code: expected one argument" (verified
    live, P2b.2). The download is then narrowed to the blank location after parsing."""
    params = {
        "eventid": key.event,
        "network": key.network,
        "station": key.station,
        "location": key.location,
        "channel": f"{key.channel}?",
        "format": "ascii",
        "processing-type": key.processing,
        "data-type": "ACC",
    }
    if not key.location:
        del params["location"]
    return params


def user_token(provider: Provider, creds: Credentials) -> str:
    """The clearsign token from X-Provider-Token. The token is multi-line text, which an HTTP
    header cannot carry, so the header holds it base64 encoded (docs/providers/esm.md#token-flow).
    Its expiry is ESM's business: an expired token is refused by eventdata and passed through."""
    try:
        text = base64.b64decode(creds.token_value() or "", validate=True).decode("utf-8").strip()
    except (binascii.Error, UnicodeDecodeError):
        text = ""
    if not text.startswith(CLEARSIGN_START):
        raise UnsupportedParameter(
            provider.name,
            ["X-Provider-Token"],
            "X-Provider-Token for esm must be the base64 encoded clearsign token that "
            "generate-signed-message returns",
        )
    return text


def token_message(creds: Credentials) -> str:
    """The generate-signed-message form field, as documented: {"user_email", "user_password"}."""
    return json.dumps(
        {"user_email": creds.username_value(), "user_password": creds.password_value()}
    )


def _number(value: str | None) -> float | None:
    if value is None or not value.strip():
        return None
    return float(value)


def read_flatfile(text: str) -> list[dict[str, str]]:
    rows = list(csv.DictReader(io.StringIO(text), delimiter=";"))
    # Each line ends with ';', which creates an empty trailing column.
    return [{k: v for k, v in row.items() if k} for row in rows]


class EsmProvider(Provider):
    # -- search ----------------------------------------------------------------------------

    def smoke_query(self) -> SearchQuery:
        return SMOKE_QUERY

    def smoke_record_id(self, result: SearchResult) -> str:
        """The record closest to the epicenter."""
        if not result.records:
            raise ValueError("esm smoke search returned no records")
        closest = min(
            result.records,
            key=lambda r: (
                r.epicentral_distance_km if r.epicentral_distance_km is not None else float("inf")
            ),
        )
        return closest.provider_record_id

    async def _search(self, query: SearchQuery, creds: Credentials | None) -> SearchResult:
        # Search is open: the flatfile service needs no token, so credentials are not used.
        params = flatfile_params(query)
        async with self.session() as http:
            response = await http.get(FLATFILE_PATH, params=params)
        status = response.status_code
        if status == 400:
            raise UnsupportedParameter(
                self.name,
                sorted(query.set_fields()),
                f"ESM rejected the query: {esm_error_message(response)}",
            )
        if status == 204 or (status == 200 and not response.content.strip()):
            return self._result([], params)
        if status != 200:
            raise self.changed(FLATFILE_FIXTURE, f"flatfile answered HTTP {status}")
        return self.normalize_flatfile(response.text, params)

    def normalize_flatfile(self, text: str, params: dict[str, str]) -> SearchResult:
        rows = read_flatfile(text)
        check_flatfile_shape(rows, text, self)
        retrieved_at = datetime.now(UTC)
        return self._result([self._row_metadata(r, retrieved_at) for r in rows], params)

    def _result(self, records: list[RecordMetadata], params: dict[str, str]) -> SearchResult:
        applied = ", ".join(f"{k}={v}" for k, v in params.items()) or "none"
        return SearchResult(
            records=records,
            total=len(records),
            truncated=False,
            provider_notes=[
                f"Filters applied server side by the ESM flatfile service: {applied}. "
                "No filter was applied locally.",
                "ESM flatfile defaults also apply: processing-type MP,AP; unprocessed and "
                "discarded waveforms excluded.",
                "The flatfile service has no paging; every matching record is returned.",
            ],
        )

    def _row_metadata(self, row: dict[str, str], retrieved_at: datetime) -> RecordMetadata:
        magnitude, magnitude_type = None, None
        for column, label in MAGNITUDE_COLUMNS:
            if row.get(column, "").strip():
                magnitude, magnitude_type = row[column], label
                break
        try:
            vs30 = _number(row["preferred_vs30_m_s"])
            return RecordMetadata(
                provider=self.name,
                provider_record_id=record_id(
                    row["esm_event_id"],
                    row["network_code"],
                    row["station_code"],
                    row["location_code"],
                    row["channel_code"],
                    dyna.processing_code(row.get("processing_type")),
                ),
                event_id=row["esm_event_id"],
                # ESM origin times are UTC (docs/providers/esm.md#field-mapping).
                event_time=datetime.fromisoformat(row["event_time"]).replace(tzinfo=UTC),
                magnitude=_number(magnitude),
                magnitude_type=magnitude_type,
                hypocenter_lat=_number(row["ev_latitude"]),
                hypocenter_lon=_number(row["ev_longitude"]),
                hypocenter_depth_km=_number(row["ev_depth_km"]),
                station_code=row["station_code"],
                station_lat=_number(row["st_latitude"]),
                station_lon=_number(row["st_longitude"]),
                vs30=vs30 if vs30 and vs30 > 0 else None,
                site_class=row["preferred_ec8_code"] or None,
                instrument_type=row["instrument_type_code"] or None,
                epicentral_distance_km=_number(row["epi_dist"]),
                hypocentral_distance_km=_number(row["hyp_dist"]),
                rjb_km=_number(row["jb_dist"]),
                rrup_km=_number(row["rup_dist"]),
                retrieved_at=retrieved_at,
                raw={k: v for k, v in row.items() if k not in MODELED_COLUMNS and v != ""},
            )
        except (TypeError, ValueError) as exc:
            raise self.changed(
                FLATFILE_FIXTURE, f"unexpected value in flatfile row: {exc}"
            ) from exc

    # -- record ----------------------------------------------------------------------------

    def parse(self, raw: bytes, hint: str) -> Record:
        """dyna: one DYNA 1.2 ASCII component file; zip: an eventdata format=ascii download."""
        try:
            if hint == "zip":
                files = dyna.read_zip(raw)
            elif hint == "dyna":
                files = [dyna.parse_component(raw)]
            else:
                raise dyna.FormatError(
                    f"unknown parse hint {hint!r}, expected one of {PARSE_HINTS}"
                )
            return dyna.build_record(files, self.name)
        except dyna.FormatError as exc:
            raise self.changed(DYNA_FIXTURE, str(exc)) from exc

    async def _fetch(self, record_id: str, creds: Credentials | None) -> Record:
        """Token, then one eventdata POST (verified live, docs/providers/esm.md#token-flow)."""
        key = RecordKey.parse(record_id)
        if key is None:
            raise RecordNotFound(self.name, record_id)
        if creds is None:  # the base class already refuses this (auth_required_for: fetch)
            raise ProviderAuthRequired(self.name)
        async with self.session(creds) as http:
            # a user supplied token skips generate-signed-message (one request instead of two)
            token = (
                user_token(self, creds)
                if creds.token is not None
                else await self._token(http, creds)
            )
            response = await http.post(
                EVENTDATA_PATH,
                params=eventdata_params(key),
                files={"message": (None, token)},
            )
            del token
        self._check_eventdata(response, record_id)
        record = self._parse_download(response.content, key)
        got = RecordKey.parse(record.metadata.provider_record_id)
        if got is None or got.identity != key.identity:
            raise self.changed(
                EVENTDATA_FIXTURE,
                f"asked for {record_id}, got {record.metadata.provider_record_id}",
            )
        record.metadata.provider_record_id = record_id
        record.metadata.source_url = str(response.request.url)
        record.metadata.retrieved_at = datetime.now(UTC)
        return record

    def inspect_response(self, response: httpx.Response) -> None:
        """A refused token request (wrong e-mail or password: HTTP 403 with ESM's JSON error,
        token_bad_password.json) becomes ProviderAuthFailed carrying ESM's message."""
        if response.request.url.path == TOKEN_PATH and response.status_code in (400, 401, 403):
            raise ProviderAuthFailed(
                self.name, f"ESM did not issue a token: {esm_error_message(response)}"
            )

    def _parse_download(self, raw: bytes, key: RecordKey) -> Record:
        """The eventdata ZIP narrowed to the requested location and band+instrument: a blank
        location is not sent (see eventdata_params), so other locations may come back."""
        try:
            files = [
                f
                for f in dyna.read_zip(raw)
                if f.header.get("LOCATION", "") == key.location
                and f.header["STREAM"][:2] == key.channel
            ]
            if not files:
                raise dyna.FormatError(f"the download holds no component of {key.identity}")
            return dyna.build_record(files, self.name)
        except dyna.FormatError as exc:
            raise self.changed(DYNA_FIXTURE, str(exc)) from exc

    async def _token(self, http: HttpSession, creds: Credentials) -> str:
        """One clearsign token for this call only (verified live: multipart field `message`,
        answer text/plain clearsign, token_ok.txt). Refusals: inspect_response."""
        response = await http.post(TOKEN_PATH, files={"message": (None, token_message(creds))})
        text = response.text.strip()
        if response.status_code == 200 and text.startswith(CLEARSIGN_START):
            return text
        message = esm_error_message(response)
        lowered = message.lower()
        if response.status_code in (400, 401, 403) or any(
            word in lowered for word in ("password", "credential", "unauthori", "not found user")
        ):
            raise ProviderAuthFailed(self.name, f"ESM did not issue a token: {message}")
        raise self.changed(TOKEN_FIXTURE, f"token response is not a clearsign message: {message}")

    def _check_eventdata(self, response: httpx.Response, record_id: str) -> None:
        status = response.status_code
        if status in (204, 404) or (status == 200 and not response.content.strip()):
            raise RecordNotFound(self.name, record_id)
        if status == 400:
            raise RecordNotFound(
                self.name, record_id, f"ESM rejected {record_id!r}: {esm_error_message(response)}"
            )
        if status != 200:
            raise self.changed(EVENTDATA_FIXTURE, f"eventdata answered HTTP {status}")
        if response.content[:2] != b"PK":
            raise self.changed(
                EVENTDATA_FIXTURE, f"eventdata did not return a ZIP: {esm_error_message(response)}"
            )

    async def healthcheck(self) -> ProviderHealth:
        """One cheap open request: the FDSN event query recorded as event_small.txt."""
        http_status: int | None = None
        started = time.perf_counter()
        try:
            async with self.session() as http:
                response = await http.get(FDSN_EVENT_PATH, params=HEALTH_PARAMS)
            http_status = response.status_code
            if http_status != 200:
                raise self.changed(EVENT_FIXTURE, f"FDSN event answered HTTP {http_status}")
            events = check_event_shape(response.text, self)
        except (ProviderRateLimited, ProviderChanged) as exc:
            status, detail = HealthStatus.DEGRADED, exc.detail
        except SeisgateError as exc:
            status, detail = HealthStatus.DOWN, exc.detail
        else:
            status, detail = HealthStatus.OK, f"FDSN event service answered {len(events)} event(s)"
        return ProviderHealth(
            provider=self.name,
            status=status,
            latency_ms=round((time.perf_counter() - started) * 1000, 1),
            http_status=http_status,
            detail=detail,
        )


def check_flatfile_shape(rows: list[dict[str, str]], text: str, provider: Provider) -> None:
    """Change detection for the flatfile CSV: semicolon separated, with every column the
    normalizer reads. Raises ProviderChanged naming flatfile_small.csv otherwise."""
    if text.lstrip()[:1] == "<":
        raise provider.changed(FLATFILE_FIXTURE, "flatfile answered HTML instead of CSV")
    header = text.splitlines()[0] if text.strip() else ""
    columns = [c for c in header.split(";") if c]
    missing = [c for c in REQUIRED_COLUMNS if c not in columns]
    if missing:
        raise provider.changed(FLATFILE_FIXTURE, f"flatfile lacks column(s) {', '.join(missing)}")
    if not rows:
        raise provider.changed(FLATFILE_FIXTURE, "flatfile has a header but no rows")


def check_event_shape(text: str, provider: Provider) -> list[dict[str, str]]:
    """Change detection for ESM's FDSN event text output (pipe separated)."""
    if text.lstrip()[:1] == "<":
        raise provider.changed(EVENT_FIXTURE, "FDSN event answered HTML instead of text")
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        raise provider.changed(EVENT_FIXTURE, "FDSN event answered an empty body with HTTP 200")
    columns = tuple(lines[0].lstrip("#").split("|"))
    missing = [c for c in EVENT_COLUMNS if c not in columns]
    if missing:
        raise provider.changed(
            EVENT_FIXTURE, f"FDSN event text lacks column(s) {', '.join(missing)}"
        )
    return [dict(zip(columns, line.split("|"), strict=False)) for line in lines[1:]]


ADAPTER = EsmProvider
