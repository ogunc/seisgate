# AFAD TADAS provider

TADAS (Türkiye İvme Veritabanı ve Analiz Sistemi, Turkish Accelerometric Database and Analysis
System) is AFAD's strong motion archive at https://tadas.afad.gov.tr. The web client is an
Angular application talking to three hosts:

| Purpose | Host |
|---------|------|
| Web client and login proxy | `https://tadas.afad.gov.tr` |
| Query API (`base_url_service`) | `https://ivmeservis.afad.gov.tr` |
| Download service for guests (`base_url_process_service2`) | `https://ivmeprocessguest.afad.gov.tr` |

Sources: the TADAS web client bundle (`main-es2015.<hash>.js`), the SelectionEarthquake AFAD
client (`providers/afad/afad_api_client.py`, `afad_provider.py`, `processing/criteria.py`,
`processing/mappers.py`) and real responses kept outside the repository (see
[Fixture policy](#fixture-policy)). Dates are in [How it was verified](#how-it-was-verified).

## Current status

The TADAS service has been unreachable since 2026-11-13, last checked 2026-12-04; this was
confirmed from a browser on 2026-12-01. It is a provider outage, not an interface change: the adapter is unchanged.
`seisgate doctor` and `/providers` report TADAS as broken (failing healthcheck) until the service
answers again. See
[Healthcheck failure](../runbook-provider-change.md#healthcheck-failure-endpoint-moved) in the
runbook.

## Guest session

Pressing "Misafir Girişi" in the web client runs `guestLogin()`:

1. `POST https://tadas.afad.gov.tr/Proxy/Login` with JSON `{"username": "GuestUser", "password": <guest password>}`.
   The guest password is a constant shipped in the public web client bundle (`this.guestPassword`);
   it is the same for every visitor and is not a user credential.
2. Only if that returns `null`: `GET /Proxy/GuestUserLogin/GuestUser/<guest password>`, then step 1
   again. Not observed: step 1 has always returned a token directly.
3. Response (`guest_login.json`): JSON object
   `{"username": "GuestUser", "rolenames": ["Guest"], "layers": [...], "authObjects": [...], "token": "<session token>"}`.
   No cookie is involved in the session (the only `Set-Cookie` seen is the F5 load balancer cookie
   on the landing page, which the client does not need).
4. The web client then sends on every API call (HTTP interceptor):
   `Authorization: Bearer <token>`, `Username: GuestUser`, `IsGuest: true`, plus the browser's
   `Origin: https://tadas.afad.gov.tr`. For guests, download requests go to the
   `ivmeprocessguest` host instead of `ivmeprocess`.

SelectionEarthquake skips the login and sends only `Username`/`IsGuest` headers. seisgate performs
the official guest login instead, exactly as the web client does, so it behaves like a guest user
and does not depend on the API tolerating requests without a session.

If TADAS ships a new guest password before the adapter is updated, set the environment
variable `SEISGATE_TADAS_GUEST_PASSWORD`; when set it wins over the `GUEST_PASSWORD` constant in
`src/seisgate/providers/tadas/adapter.py` (the single definition, also used by
`tools/record_tadas_fixtures.py`). Then update the constant from the new web client bundle.

Session scope in seisgate: one guest login per `search()`/`fetch()` call, inside that call's
`HttpSession`; the token lives only in memory for that call and is never logged or stored.

The web client also calls an IP logging/blocking service at login (`saveIpAddress`,
`checkIsIpBlocked`); seisgate does not. A blocked IP shows up as a refused login.

## Search endpoint

`POST https://ivmeservis.afad.gov.tr/Waveforms/GetWaveforms`, JSON body, guest headers as above.

The web client's search form (`search()` in the waveform list component) sends these fields
(unset ones as `null`): `fromMagnitude`, `toMagnitude`, `fromEpicentralDistance`,
`toEpicentralDistance`, `fromHypocentralDepth`, `toHypocentralDepth`, `fromPga`, `toPga`,
`fromPgv`, `toPgv`, `fromPgd`, `toPgd`, `startDate`, `endDate`, `stationCode`, `stationName`,
`eaEventId`, `fromRjb`, `toRjb`, `fromRrup`, `toRrup`, `fromRepi`, `toRepi`, `fromRhyp`,
`toRhyp`, `faultType`, `fromLatitude`, `toLatitude`, `fromLongitude`, `toLongitude`,
`fromVs30`, `toVs30`, `fromHousnerIntensity`, `toHousnerIntensity`, `fromAriasIntensity`,
`toAriasIntensity`, `fromT90`, `toT90`, `country`, `province`, `district`, `neighborhood`,
`network`, `ec8code`, `waveformId` (0), `circleLatitude`, `circleLongitude`, `circleRadius`.
seisgate sends only the fields it sets (SelectionEarthquake shows that omitted fields are fine,
and `search_small` confirms it).

Dates are ISO 8601 strings in UTC, e.g. `"2023-02-06T01:00:00.000Z"`.

Response: a JSON array of waveform rows, no envelope, no total count and no server side paging
(the web client pages on the client). The web client keeps only rows with
`isAuto || isUnprocessed || isManual`; seisgate applies the same filter. An empty result is `[]`.

Verified filters (each confirmed by `search_small`, 6 rows, all inside the requested bounds):
`startDate`/`endDate`, `fromMagnitude`/`toMagnitude`,
`fromEpicentralDistance`/`toEpicentralDistance`.

Not verified, therefore not offered by seisgate yet: `fromVs30`/`toVs30` (rows carry no Vs30 to
check against), `stationCode`, `eaEventId`, the latitude/longitude bounds (unclear whether they
apply to the event or the station), `fromRrup`/`toRrup` (SelectionEarthquake reports they always
return an empty list).

Row order is not stable: two recordings of the same search returned the same rows in a different
order. seisgate keeps the provider's order and nothing depends on it; tests look rows up by id.

Row fields seen in `search_small.json`: `waveformId`, `eventId`, `stationId`, `samplingRate`,
`eaEventId`, `eventDate`, `ml`, `mw`, `ms`, `mb`, `md`, `mtype`, `mvalue`, `network`,
`stationCode`, `epicentralDistance`, `pga`, `pgv`, `pgd`, `pgaEastWest`, `pgaNorthSouth`,
`pgaUpDown`, `rjb`, `rrup`, `repi`, `rhyp`, `relatedStationLongitude`, `relatedStationLatitude`,
`relatedStrike1`, `relatedDip1`, `relatedRake1`, `relatedStrike2`, `relatedDip2`,
`relatedRake2`, `relatedDepth`, `relatedEarthquakeLongitude`, `relatedEarthquakeLatitude`,
`recordFilename`, `recordInformation`, `isUnprocessed`, `isManual`, `isAuto`, `sa1e`..`sa3u`,
`t90e`, `t90n`, `t90u`, `ariase`..`ariasu`, `housnere`..`housneru`, `earthquakeLocation`,
`earthquakeDepth`.

### Time zone

`eventDate` is UTC without an offset suffix. Evidence: the Mw 7.7 Pazarcık (Kahramanmaraş)
event of 6 February 2023 is reported as `2023-02-06T01:17:32`, which is AFAD's UTC origin time
(01:17:32 UTC = 04:17:32 Turkey time, UTC+3); the web client also converts `eventDate` with
`moment.utc(...).local()` when a viewer switches to local time. The record file header agrees
(`EVENT_TIME_HHMMSS: 011732`). seisgate parses `eventDate` as UTC.

## Download endpoint

`POST https://ivmeprocessguest.afad.gov.tr/ExportData`, guest headers as above, JSON body:

```json
{"filename": ["20230206011732_4632"], "file_type": ["ap"], "file_status": "Acc",
 "export_type": "asc2", "user_name": "GuestUser", "call": "afad"}
```

- `filename`: the search row's `recordFilename` (`<YYYYMMDDHHMMSS of the event>_<stationCode>`).
  This is seisgate's `provider_record_id`.
- `file_status`: `Acc` (AFAD processed acceleration; the web client default) or `RawAcc`.
  seisgate requests `Acc`.
- `export_type`: `asc2`, `mseed` or `asd` per the web client; seisgate uses `asc2`.
- Guests may request at most 10 records per download (web client warning
  `STATION_DETAIL.DOWNLOAD_WARNING`); seisgate always requests one.

Response (`record_one.zip`): `application/zip`,
`content-disposition: inline; filename=GuestUser_Acc_<recordFilename>.zip`, containing one ASCII
file per component: `<recordFilename>_ap_Acc_E.asc`, `..._N.asc`, `..._U.asc`. SelectionEarthquake
notes that AFAD may also answer with HTTP 200 and an HTML or JSON body such as `{"Result": 101}`
for a bad record; that is not a ZIP and is handled as an error.

**Listed but not downloadable.** ExportData can answer a record that the search has just listed
with HTTP 200 and the JSON body `{"Result": 106}` instead of a ZIP (seen live for three records of
the Mw 7.7 event). A search row is therefore no promise that a guest can download the file.
seisgate raises `RecordNotDownloadable` (404, code `record_not_downloadable`, a subclass of
`RecordNotFound`) for any `{"Result": <n>}` answer, and selection drops such a record and
continues; it is not a refusal and is not retried.

## File format

Each `.asc` member is ESM style ASCII ("HEADER_FORMAT: DYNA 1.2"), Latin-1 safe text:

- 64 header lines `KEY: value` (empty values allowed), for example `EVENT_NAME`,
  `EVENT_DATE_YYYYMMDD`, `EVENT_TIME_HHMMSS`, `EVENT_LATITUDE_DEGREE`, `EVENT_LONGITUDE_DEGREE`,
  `EVENT_DEPTH_KM`, `MAGNITUDE_W`, `MAGNITUDE_L`, `NETWORK`, `STATION_CODE`, `STATION_NAME`,
  `STATION_LATITUDE_DEGREE`, `STATION_LONGITUDE_DEGREE`, `STATION_ELEVATION_M`, `LOCATION`,
  `VS30_M/S`, `SITE_CLASSIFICATION_EC8`, `EPICENTRAL_DISTANCE_KM`,
  `DATE_TIME_FIRST_SAMPLE_YYYYMMDD_HHMMSS`, `SAMPLING_INTERVAL_S`, `NDATA`, `STREAM` (HNE, HNN,
  HNZ), `UNITS` (`cm/s^2`), `INSTRUMENT`, `PGA_CM/S^2`, `BASELINE_CORRECTION`, `FILTER_TYPE`,
  `FILTER_ORDER`, `LOW_CUT_FREQUENCY_HZ`, `HIGH_CUT_FREQUENCY_HZ`, `PROCESSING`, `DATA_LICENSE`,
  `DATA_CITATION`, `DATA_CREATOR`, `USER1` (`GuestUser`).
- then `NDATA` lines with one sample each.

`Acc` files are already processed by AFAD (sample: `BASELINE_CORRECTION: BASELINE REMOVED`,
`FILTER_TYPE: BUTTERWORTH`, 0.025-40 Hz, `PROCESSING: Automatic Paolucci et al., 2011`), even when
the search row says `isUnprocessed: true`.

## Field mapping

### SearchQuery to GetWaveforms body

| SearchQuery | TADAS body field | Notes |
|-------------|------------------|-------|
| `start_time` | `startDate` | converted to UTC, `YYYY-MM-DDTHH:MM:SS.mmmZ` |
| `end_time` | `endDate` | same |
| `min_magnitude` / `max_magnitude` | `fromMagnitude` / `toMagnitude` | applies to `mvalue` |
| `min_distance_km` / `max_distance_km` | `fromEpicentralDistance` / `toEpicentralDistance` | epicentral distance |

Every other SearchQuery field is refused with 400 `UnsupportedParameter` (see "Not verified"
above). `page` and `limit` are refused because TADAS has no server side paging.

### Search row to RecordMetadata

| RecordMetadata | Search row field |
|----------------|------------------|
| `provider_record_id` | `recordFilename` (what ExportData needs) |
| `event_id` | `eventId` (TADAS event id; AFAD's `eaEventId` stays in `raw`) |
| `event_time` | `eventDate`, read as UTC |
| `magnitude`, `magnitude_type` | `mvalue`, `mtype` (`MW` -> `Mw`, `ML`, `Ms`, `mb`, `Md`) |
| `hypocenter_lat/lon/depth_km` | `relatedEarthquakeLatitude/Longitude`, `relatedDepth` |
| `station_code`, `station_lat/lon` | `stationCode`, `relatedStationLatitude/Longitude` |
| `epicentral_distance_km`, `hypocentral_distance_km`, `rjb_km`, `rrup_km` | `repi`, `rhyp`, `rjb`, `rrup` |
| `source_url` | `https://tadas.afad.gov.tr/waveform-detail/<waveformId>` |
| `raw` | every other row field (PGA/PGV/PGD, SA, T90, Arias, Housner, fault planes, `eaEventId`, flags, ...) |

### Record file (asc2) to Record

`fetch(record_id)` = one guest login + one ExportData request for that `recordFilename`; the
ZIP's `.asc` members are parsed in memory and merged into one Record (no file is written).

| Record | asc header |
|--------|------------|
| `provider_record_id` | `EVENT_DATE_YYYYMMDD` + `EVENT_TIME_HHMMSS` + `_` + `STATION_CODE` (= `recordFilename`, checked against the requested id) |
| `event_time` | `EVENT_DATE_YYYYMMDD`, `EVENT_TIME_HHMMSS`, UTC |
| `magnitude`, `magnitude_type` | `MAGNITUDE_W` (`Mw`), else `MAGNITUDE_L` (`ML`) |
| `hypocenter_lat/lon/depth_km` | `EVENT_LATITUDE_DEGREE`, `EVENT_LONGITUDE_DEGREE`, `EVENT_DEPTH_KM` |
| `station_code`, `station_name`, `station_lat/lon` | `STATION_CODE`, `STATION_NAME` (often empty), `STATION_LATITUDE_DEGREE`, `STATION_LONGITUDE_DEGREE` |
| `vs30`, `site_class` | `VS30_M/S`, `SITE_CLASSIFICATION_EC8` |
| `instrument_type` | `INSTRUMENT` |
| `epicentral_distance_km` | `EPICENTRAL_DISTANCE_KM` |
| `source_url`, `retrieved_at` | the ExportData URL, time of the download |
| `raw` | every other header key (e.g. `NETWORK`, `LOCATION`, `PROCESSING`, `FILTER_*`, `DATA_LICENSE`, `DATA_CITATION`), `raw.per_component[<STREAM>]` for keys that differ per file (`NDATA`, `PGA_CM/S^2`, first sample time, ...), `content_disposition` |
| `components` | one TimeSeries per file: `STREAM` ending N -> `H1`, E -> `H2`, Z/U -> `V`; `original_channel` = `STREAM` (`HNN`, `HNE`, `HNZ`); `dt` = `SAMPLING_INTERVAL_S`; `units` from `UNITS` (`cm/s^2` -> `cm/s2`, no conversion); sample count must equal `NDATA` |

`event_id` is not in the file (`EVENT_ID` is `0`); use the search row's `event_id`.

`total` is the number of rows kept; `truncated` is always false (TADAS returns everything);
`provider_notes` says so and reports rows dropped by the `isAuto || isUnprocessed || isManual`
filter.

## Known limits

- Guest download limit: at most 10 records per download request (web client).
- TADAS publishes no request rate or quota figures; it rejects clients that send too many
  requests. Refusals are passed through unchanged as `ProviderRateLimited`.
- No server side paging; a search returns every matching row at once.

## Fixture policy

The repository holds no AFAD data. Every file in `tests/fixtures/tadas/` is synthetic (`"data":
"synthetic"` in its meta.json, with `layout_from` naming the recording whose layout it copies),
except `search_empty.json`, an empty array (`"data": "recorded"`). `download_result106.json` is
hand made from the shape of the `{"Result": 106}` answer (`"synthetic": true`, `"replay": false`).

- **Real responses** live outside the repository, in `$SEISGATE_REAL_FIXTURES_DIR/tadas/`. The
  recorders write only there and refuse to run when the variable is unset or points inside the
  repository.
- **Regenerate** the synthetic fixtures after re-recording:

  ```
  python -m tools.make_tadas_synthetic_fixtures
  ```

  The generator copies ZIP member names, header keys and line formats, and JSON keys and types,
  and invents every value; samples come from `tools/synthetic_motion.py`. A key or column it does
  not know stops it, so a new upstream field cannot leak its value. When the layout of the records
  changed, also run `python -m tools.make_selection_synthetic_fixtures` and re-pin the numbers in
  the tests.
- **Tests:** `python -m pytest` uses the synthetic files. With `SEISGATE_REAL_FIXTURES_DIR` set,
  `tests/real/test_real_tadas.py` and the `[real]` variants also run on the real ones, and the suite
  checks that the committed files are what the generator writes.

## Change detection

### Error mapping

| Upstream behaviour | seisgate error (HTTP) | Detected by |
|--------------------|-----------------------|-------------|
| Guest login HTTP 401/403/4xx, `null`, empty token, 5xx, network failure | `ProviderUnavailable` (502) | `test_tadas_errors.py` |
| HTTP 429 anywhere | `ProviderRateLimited` (429), upstream `Retry-After` passed through | same |
| Refusal page (F5 "Request Rejected", "Ip adresiniz kısıtlanmış"), any status | `ProviderRateLimited` (429), `retry_after` from header or `null` | same; marker list `REFUSAL_MARKERS`, not observed live |
| ExportData HTTP 200 with `{"Result": <n>}` (101 documented, 106 seen live for listed records) | `RecordNotDownloadable` (404, `record_not_downloadable`) | `test_record_not_downloadable` |
| ExportData HTTP 404 | `RecordNotFound` (404) | `test_record_not_found` |
| Record id that is not `<14 digits>_<station>` | `RecordNotFound` (404), no request made | same |
| HTML / non-JSON / missing keys where JSON was expected | `ProviderChanged` (502) naming `guest_login.json`, `search_small.json` or `record_one.zip` | `test_tadas_search_shape`, parser tests |
| ZIP without `.asc` files, header keys missing, NDATA mismatch, unknown units | `ProviderChanged` (502) naming `record_one.zip` | `test_tadas.py` |

Retries: at most one, and only after a network level failure (connection error, timeout).
HTTP answers, including 4xx, 429 and refusal pages, are never retried. There is no throttling,
rotation or other workaround: a refusal reaches you as is.

### What each fixture guards

| Fixture | Request it answers | Content | Tests that fail when the layout changes |
|---------|--------------------|---------|-----------------------------------------|
| `guest_login.json` | `POST /Proxy/Login` | synthetic: real keys, invented layers; token and URLs carrying a key are `REDACTED` | login errors in `test_tadas_errors.py`, healthcheck |
| `search_small.json` | `GetWaveforms` with `SMOKE_BODY` (6 Feb 2023 01:00-02:00 UTC, Mw 7.5-8.0, Repi 0-25 km) | synthetic: 6 invented rows, stations 9901-9906, values computed from the synthetic records | `test_tadas_search_shape`, `test_search_small`, contract suite |
| `search_empty.json` | `GetWaveforms` with `EMPTY_BODY` (1 Jan 1900) | recorded: `[]` | `test_search_empty` |
| `record_one.zip` | `ExportData` for `20230206013000_9902` | synthetic (layout of 4632), 3 components | parser tests, `test_fetch_record`, contract suite |
| `record_9901.zip` | `ExportData` for `20230206013000_9901` | synthetic (layout of 4615), 3 components at 100 Hz | `test_cross_tadas_esm.py` (the same motion as ESM `record_one.zip`), processing tests, contract suite parse |
| `download_result106.json` | `ExportData` for a listed record that cannot be downloaded; not replayed | hand made: `{"Result": 106}` | `test_tadas_result_106_is_record_not_downloadable` (`tests/api/test_passthrough.py`) |

The invented event keeps the date of the adapter's smoke query, so the replayed search answers
what it was asked. The real files behind these (private folder) are `record_one.zip` (station 4632)
and `record_4615.zip`, tested by `tests/real/test_real_tadas.py`.

Replays match POST requests on their recorded JSON body (`request_json` in the meta file), so
a change to the adapter's request bodies also fails offline, in
`test_smoke_and_empty_bodies_match_recorded_requests`.

Healthcheck: one guest login (`POST /Proxy/Login`); `ok` with latency and HTTP status when a
token comes back, `degraded` on a refusal or changed response, `down` otherwise. It never
raises.

Live smoke (`pytest -m live -k tadas`): healthcheck, then `search(SMOKE_QUERY)` and `fetch()` of
the shortest record in the result (`smoke_record_id`, by T90). Five requests in total.

## How it was verified

- 2026-10-21: the request flow, header names and search fields were read from the web client
  bundle. The guest login, the small and empty searches and the downloads of stations 4632 and
  4615 were recorded into the private folder; the guest login returned a token on the first
  call, without the `GuestUserLogin` fallback. The live smoke test (healthcheck, search, fetch)
  passed.
- 2026-10-21: two recordings of the same search, at 08:01 and 13:10 UTC, returned the same six
  rows in a different order (the worked example in
  [docs/runbook-provider-change.md](../runbook-provider-change.md#worked-example-tadas-search-rows-change-order)).
- 2026-10-21: during one bounded live selection, ExportData answered three records that the
  search had just returned with HTTP 200 and `{"Result": 106}`. The raw body was not kept;
  `download_result106.json` reproduces its shape.
- 2026-11-13 onwards: the service is unreachable; confirmed from a browser on 2026-12-01, last
  checked 2026-12-04 (see
  [Current status](#current-status)). Nothing has been re-recorded since 2026-10-21.

## How to re-record fixtures when TADAS changes

Make as few live requests as possible, never in a loop, and stop for at least ten minutes if
TADAS refuses (the script saves the refusal and stops on its own). Set
`SEISGATE_REAL_FIXTURES_DIR` to the private folder first; every recorder writes there.

1. See what broke, offline first: `python -m pytest tests/providers -k tadas`. Then once live:
   `python -m pytest -m live -k tadas`.
2. Re-record the login and both searches (3 requests: login, small search, empty search):

   ```
   python -m tools.record_tadas_fixtures search
   ```

   When only the search response shape is in question, `--only search_small.json` records the
   login and that one search (2 requests).

3. Re-record the download (2 requests: login, download). Use the record that
   `smoke_record_id()` picks from the new real `search_small.json` (it was
   `20230206011732_4632` in the current recording):

   ```
   python -m tools.record_tadas_fixtures download 20230206011732_4632
   ```

   The cross check fixture (2 requests; the login fixture is rewritten with the same body):

   ```
   python -m tools.record_tadas_fixtures download 20230206011732_4615 --name record_4615.zip
   ```

   For a single fixture without a session, the generic recorder works as well, e.g.
   `python tools/record_fixture.py tadas <name> <url> --method POST --json body.json --save-request-json`.
4. Run `python -m pytest tests/real -k tadas` with `SEISGATE_REAL_FIXTURES_DIR` set; the failing
   test names what changed. Then regenerate the synthetic fixtures
   (`python -m tools.make_tadas_synthetic_fixtures`) and run `python -m pytest tests/providers -k
   tadas` without the variable. `tests/test_fixture_data.py` scans every fixture for keys, tokens
   and cookies.
5. Fix only `src/seisgate/providers/tadas/`, update this document, and set `last_verified` in
   `src/seisgate/providers/tadas/manifest.yaml` to the recording date. Run both suites.
6. If the web client changed (new bundle), the guest password, header names or request fields
   may have changed: download the landing page and its `main-es2015.*.js` once and search it
   for `guestPassword`, `generateHeader`, `GetWaveforms` and `ExportData`.

Per session values: only `token` in the login response. The recorder replaces it by `REDACTED`
(`redacted_json_keys` in the meta file) and shape tests ignore it.
Search and download responses contain no session values. The download ZIP's `etag` and
`last-modified` headers change per download and are not used.
