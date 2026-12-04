"""AFAD TADAS adapter (guest access).

Request flow, evidence and field meanings: docs/providers/tadas.md. In short:
  guest login   POST https://tadas.afad.gov.tr/Proxy/Login            -> {"token": ...}
  search        POST https://ivmeservis.afad.gov.tr/Waveforms/GetWaveforms   (JSON body)
  download      POST https://ivmeprocessguest.afad.gov.tr/ExportData         (ZIP of .asc files)

Every search() and fetch() performs its own guest login; the token lives only in that call's
local variables and request headers and is discarded when the call returns.
"""

from __future__ import annotations

import os
import re
import time
from datetime import UTC, datetime
from typing import Any

import httpx

from seisgate.models.errors import (
    ProviderChanged,
    ProviderRateLimited,
    ProviderUnavailable,
    RecordNotDownloadable,
    RecordNotFound,
    SeisgateError,
)
from seisgate.models.record import Record, RecordMetadata, SearchQuery, SearchResult
from seisgate.providers.base import (
    Credentials,
    HealthStatus,
    HttpSession,
    Provider,
    ProviderHealth,
    parse_retry_after,
)
from seisgate.providers.tadas import asc

WEB_URL = "https://tadas.afad.gov.tr"
LOGIN_URL = f"{WEB_URL}/Proxy/Login"
SEARCH_PATH = "/Waveforms/GetWaveforms"
DOWNLOAD_URL = "https://ivmeprocessguest.afad.gov.tr/ExportData"
GUEST_USER = "GuestUser"
# Public guest password shipped in the TADAS web client bundle (main-es2015.*.js,
# `guestPassword`); the same for every visitor, used by its "Misafir Girişi" button.
GUEST_PASSWORD = "LyxC5kJSiz4Eu95SYWyQ"
# Set this if TADAS ships a new guest password before the adapter is updated.
GUEST_PASSWORD_ENV = "SEISGATE_TADAS_GUEST_PASSWORD"

# Fixtures whose tests detect a change in each upstream response shape.
LOGIN_FIXTURE = "guest_login.json"
SEARCH_FIXTURE = "search_small.json"
RECORD_FIXTURE = "record_one.zip"

PARSE_HINTS = ("asc2-zip", "asc2")

# recordFilename: <event YYYYMMDDHHMMSS>_<station code>, e.g. 20230206013000_9901.
RECORD_ID = re.compile(r"^\d{14}_[A-Za-z0-9]+$")

# SearchQuery field -> GetWaveforms body field. Only filters verified live (P1.1).
QUERY_FIELDS = {
    "start_time": "startDate",
    "end_time": "endDate",
    "min_magnitude": "fromMagnitude",
    "max_magnitude": "toMagnitude",
    "min_distance_km": "fromEpicentralDistance",
    "max_distance_km": "toEpicentralDistance",
}

# Row keys the normalizer depends on; missing ones mean the response shape changed.
REQUIRED_ROW_KEYS = (
    "waveformId",
    "eventId",
    "eventDate",
    "mvalue",
    "mtype",
    "stationCode",
    "recordFilename",
    "relatedEarthquakeLatitude",
    "relatedEarthquakeLongitude",
    "relatedDepth",
    "relatedStationLatitude",
    "relatedStationLongitude",
    "repi",
    "rhyp",
    "rjb",
    "rrup",
    "isAuto",
    "isUnprocessed",
    "isManual",
)
MODELED_ROW_KEYS = set(REQUIRED_ROW_KEYS) - {"isAuto", "isUnprocessed", "isManual"}

# Bodies TADAS (or the F5 load balancer / WAF in front of it) sends when it refuses a client.
# None observed yet; these are the F5 ASM default block page and the web client's own
# "your IP address is restricted" message. Treated as a rate limit refusal and passed through.
REFUSAL_MARKERS = (
    b"The requested URL was rejected",
    b"<title>Request Rejected</title>",
    "Ip adresiniz kısıtlanmış".encode(),  # noqa: RUF001 - Turkish text, verbatim
)

MAGNITUDE_TYPES = {"MW": "Mw", "ML": "ML", "MS": "Ms", "MB": "mb", "MD": "Md"}

SMOKE_QUERY = SearchQuery(
    start_time=datetime(2023, 2, 6, 1, 0, tzinfo=UTC),
    end_time=datetime(2023, 2, 6, 1, 59, 59, 999000, tzinfo=UTC),
    min_magnitude=7.5,
    max_magnitude=8.0,
    min_distance_km=0.0,
    max_distance_km=25.0,
)
EMPTY_QUERY = SearchQuery(
    start_time=datetime(1900, 1, 1, tzinfo=UTC),
    end_time=datetime(1900, 1, 1, 23, 59, 59, 999000, tzinfo=UTC),
)


def tadas_time(value: datetime) -> str:
    """UTC ISO 8601 with milliseconds, as the web client sends it: 2023-02-06T01:00:00.000Z."""
    return (
        value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.") + f"{value.microsecond // 1000:03d}Z"
    )


def search_body(query: SearchQuery) -> dict[str, Any]:
    body: dict[str, Any] = {}
    for field, upstream in QUERY_FIELDS.items():
        value = getattr(query, field)
        if value is None:
            continue
        body[upstream] = tadas_time(value) if isinstance(value, datetime) else value
    return body


SMOKE_BODY = search_body(SMOKE_QUERY)
EMPTY_BODY = search_body(EMPTY_QUERY)


def guest_password() -> str:
    """The guest password: SEISGATE_TADAS_GUEST_PASSWORD when set, else GUEST_PASSWORD."""
    return os.environ.get(GUEST_PASSWORD_ENV) or GUEST_PASSWORD


def guest_login_body() -> dict[str, str]:
    return {"username": GUEST_USER, "password": guest_password()}


def download_body(record_id: str) -> dict[str, Any]:
    """ExportData body as the web client sends it for one record, processed acceleration, asc2."""
    return {
        "filename": [record_id],
        "file_type": ["ap"],
        "file_status": "Acc",
        "export_type": "asc2",
        "user_name": GUEST_USER,
        "call": "afad",
    }


def web_headers() -> dict[str, str]:
    return {
        "Origin": WEB_URL,
        "Referer": f"{WEB_URL}/",
        "Accept": "application/json, text/plain, */*",
    }


def guest_headers(token: str) -> dict[str, str]:
    """Headers the web client's HTTP interceptor adds for a logged in guest."""
    return {
        **web_headers(),
        "Authorization": f"Bearer {token}",
        "Username": GUEST_USER,
        "IsGuest": "true",
    }


def looks_like_html(response: httpx.Response) -> bool:
    content_type = response.headers.get("content-type", "")
    return "html" in content_type or response.content.lstrip()[:1] == b"<"


class TadasProvider(Provider):
    # -- errors ----------------------------------------------------------------------------

    def inspect_response(self, response: httpx.Response) -> None:
        """Map TADAS refusals before HttpSession's defaults (which would call a 403 an auth
        problem: TADAS guests have no credentials to fix)."""
        status = response.status_code
        head = response.content[:8192]
        if status == 429 or any(marker in head for marker in REFUSAL_MARKERS):
            raise ProviderRateLimited(
                self.name,
                retry_after=parse_retry_after(response.headers.get("Retry-After")),
                detail=f"TADAS refused the request (HTTP {status}); passed through unchanged, "
                "try again later",
            )
        if status in (401, 403):
            what = "guest login" if str(response.request.url) == LOGIN_URL else "guest session"
            raise ProviderUnavailable(self.name, f"TADAS rejected the {what} (HTTP {status})")

    async def _post(self, http: HttpSession, url: str, **kwargs: Any) -> httpx.Response:
        """POST with at most one polite retry, and only after a network level failure
        (connection error, timeout). HTTP answers, including 4xx and refusals, are final."""
        try:
            return await http.post(url, **kwargs)
        except ProviderUnavailable as exc:
            if not isinstance(exc.__cause__, httpx.TransportError):
                raise
        return await http.post(url, **kwargs)

    # -- guest session ---------------------------------------------------------------------

    async def _guest_login(self, http: HttpSession) -> str:
        return self._read_guest_token(await self._send_guest_login(http))

    async def _send_guest_login(self, http: HttpSession) -> httpx.Response:
        return await self._post(
            http,
            LOGIN_URL,
            json=guest_login_body(),
            headers=web_headers(),
        )

    def _read_guest_token(self, response: httpx.Response) -> str:
        if looks_like_html(response):
            raise self.changed(LOGIN_FIXTURE, "guest login answered HTML instead of JSON")
        if response.status_code != 200:
            raise ProviderUnavailable(
                self.name, f"TADAS guest login failed (HTTP {response.status_code})"
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise self.changed(LOGIN_FIXTURE, "guest login response is not JSON") from exc
        if not data:
            # null/empty: the web client would retry via /Proxy/GuestUserLogin; we report it.
            raise ProviderUnavailable(self.name, "TADAS did not open a guest session")
        if not isinstance(data, dict) or "token" not in data:
            raise self.changed(LOGIN_FIXTURE, "guest login response has no token field")
        token = data["token"]
        if not isinstance(token, str) or not token:
            raise ProviderUnavailable(self.name, "TADAS returned an empty guest session token")
        return token

    # -- search ----------------------------------------------------------------------------

    def smoke_query(self) -> SearchQuery:
        return SMOKE_QUERY

    def smoke_record_id(self, result: SearchResult) -> str:
        """The shortest record (sum of the three T90 durations) keeps live downloads small."""

        def duration(meta: RecordMetadata) -> float:
            values = [meta.raw.get(k) for k in ("t90e", "t90n", "t90u")]
            return sum(v for v in values if isinstance(v, int | float)) or float("inf")

        if not result.records:
            raise ValueError("tadas smoke search returned no records")
        return min(result.records, key=duration).provider_record_id

    async def _search(self, query: SearchQuery, creds: Credentials | None) -> SearchResult:
        # Guest access: user credentials are not used by TADAS.
        async with self.session() as http:
            token = await self._guest_login(http)
            response = await self._post(
                http, SEARCH_PATH, json=search_body(query), headers=guest_headers(token)
            )
        if looks_like_html(response):
            raise self.changed(SEARCH_FIXTURE, "search answered HTML instead of JSON")
        if response.status_code != 200:
            raise self.changed(SEARCH_FIXTURE, f"search answered HTTP {response.status_code}")
        try:
            rows = response.json()
        except ValueError as exc:
            raise self.changed(SEARCH_FIXTURE, "search response is not JSON") from exc
        return self.normalize_search(rows)

    def normalize_search(self, rows: Any) -> SearchResult:
        check_search_shape(rows, self)
        # The web client lists only rows flagged as having an (auto/manual/unprocessed) record.
        kept = [r for r in rows if r["isAuto"] or r["isUnprocessed"] or r["isManual"]]
        notes = ["TADAS returns every matching row at once; there is no server side paging."]
        if len(kept) != len(rows):
            notes.append(
                f"{len(rows) - len(kept)} row(s) without an available record were left out, "
                "as in the TADAS web client."
            )
        retrieved_at = datetime.now(UTC)
        return SearchResult(
            records=[self._row_metadata(row, retrieved_at) for row in kept],
            total=len(kept),
            truncated=False,
            provider_notes=notes,
        )

    def _row_metadata(self, row: dict[str, Any], retrieved_at: datetime) -> RecordMetadata:
        mtype = row["mtype"]
        try:
            # eventDate is UTC without an offset (docs/providers/tadas.md#time-zone).
            event_time = datetime.fromisoformat(row["eventDate"]).replace(tzinfo=UTC)
            return RecordMetadata(
                provider=self.name,
                provider_record_id=row["recordFilename"],
                event_id=str(row["eventId"]),
                event_time=event_time,
                magnitude=row["mvalue"],
                magnitude_type=MAGNITUDE_TYPES.get(str(mtype).upper(), mtype),
                hypocenter_lat=row["relatedEarthquakeLatitude"],
                hypocenter_lon=row["relatedEarthquakeLongitude"],
                hypocenter_depth_km=row["relatedDepth"],
                station_code=row["stationCode"],
                station_lat=row["relatedStationLatitude"],
                station_lon=row["relatedStationLongitude"],
                epicentral_distance_km=row["repi"],
                hypocentral_distance_km=row["rhyp"],
                rjb_km=row["rjb"],
                rrup_km=row["rrup"],
                source_url=f"{WEB_URL}/waveform-detail/{row['waveformId']}",
                retrieved_at=retrieved_at,
                raw={k: v for k, v in row.items() if k not in MODELED_ROW_KEYS},
            )
        except (TypeError, ValueError) as exc:
            raise self.changed(SEARCH_FIXTURE, f"unexpected value in search row: {exc}") from exc

    # -- record ----------------------------------------------------------------------------

    def parse(self, raw: bytes, hint: str) -> Record:
        """asc2-zip: a whole ExportData download (all components); asc2: one .asc file."""
        try:
            if hint == "asc2-zip":
                files = asc.read_zip(raw)
            elif hint == "asc2":
                files = [asc.parse_component(raw)]
            else:
                raise asc.FormatError(f"unknown parse hint {hint!r}, expected one of {PARSE_HINTS}")
            return asc.build_record(files, self.name)
        except asc.FormatError as exc:
            raise self.changed(RECORD_FIXTURE, str(exc)) from exc

    async def _fetch(self, record_id: str, creds: Credentials | None) -> Record:
        if not RECORD_ID.match(record_id):
            # Not a TADAS recordFilename: refuse locally instead of asking TADAS.
            raise RecordNotFound(self.name, record_id)
        async with self.session() as http:
            token = await self._guest_login(http)
            response = await self._post(
                http, DOWNLOAD_URL, json=download_body(record_id), headers=guest_headers(token)
            )
        self._check_download(response, record_id)
        record = self.parse(response.content, "asc2-zip")
        if record.metadata.provider_record_id != record_id:
            raise self.changed(
                RECORD_FIXTURE,
                f"asked for {record_id}, got {record.metadata.provider_record_id}",
            )
        record.metadata.source_url = DOWNLOAD_URL
        record.metadata.retrieved_at = datetime.now(UTC)
        disposition = response.headers.get("content-disposition")
        if disposition:
            record.metadata.raw["content_disposition"] = disposition
        return record

    def _check_download(self, response: httpx.Response, record_id: str) -> None:
        if response.status_code == 404:
            raise RecordNotFound(self.name, record_id)
        if response.status_code != 200:
            raise self.changed(RECORD_FIXTURE, f"download answered HTTP {response.status_code}")
        if response.content.lstrip()[:1] in (b"{", b"["):
            # AFAD answers HTTP 200 with e.g. {"Result": 101} when it has no file for the name.
            try:
                data = response.json()
            except ValueError:
                data = None
            if isinstance(data, dict) and "Result" in data:
                # The record can be listed by the search and still have no file: P5 saw
                # {"Result": 106} for three records the search returned (docs/providers/tadas.md).
                raise RecordNotDownloadable(
                    self.name,
                    record_id,
                    f"TADAS has no downloadable record {record_id!r} (Result {data['Result']})",
                )
            raise self.changed(RECORD_FIXTURE, "download answered JSON instead of a ZIP")
        if looks_like_html(response):
            raise self.changed(RECORD_FIXTURE, "download answered HTML instead of a ZIP")

    async def healthcheck(self) -> ProviderHealth:
        """One guest login: cheap, and it exercises the step every search and fetch needs."""
        http_status: int | None = None
        started = time.perf_counter()
        try:
            async with self.session() as http:
                response = await self._send_guest_login(http)
                http_status = response.status_code
                self._read_guest_token(response)
        except (ProviderRateLimited, ProviderChanged) as exc:
            status, detail = HealthStatus.DEGRADED, exc.detail
        except SeisgateError as exc:
            status, detail = HealthStatus.DOWN, exc.detail
        else:
            status, detail = HealthStatus.OK, "guest login answered with a session token"
        return ProviderHealth(
            provider=self.name,
            status=status,
            latency_ms=round((time.perf_counter() - started) * 1000, 1),
            http_status=http_status,
            detail=detail,
        )


def check_search_shape(rows: Any, provider: Provider) -> None:
    """Change detection for GetWaveforms: a JSON array of objects carrying every key the
    normalizer reads. Raises ProviderChanged naming search_small.json otherwise."""
    if not isinstance(rows, list):
        raise provider.changed(SEARCH_FIXTURE, f"expected a JSON array, got {type(rows).__name__}")
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise provider.changed(SEARCH_FIXTURE, f"row {index} is not an object")
        missing = [key for key in REQUIRED_ROW_KEYS if key not in row]
        if missing:
            raise provider.changed(SEARCH_FIXTURE, f"row {index} lacks {', '.join(missing)}")


ADAPTER = TadasProvider
