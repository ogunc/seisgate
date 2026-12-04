# ESM provider

ESM, the Engineering Strong Motion database (ORFEUS Strong-Motion SMC, operated by INGV), is at
https://esm-db.eu. Its version 3.0 is cited as https://doi.org/10.13127/esm.3.

Sources:

- the web services index at https://esm-db.eu/webservices/
- the service pages `https://esm-db.eu/esmws/<service>/1/` and their
  `query-options.html` pages
- the eventdata WADL
- the ESM web client bundle (`main.<hash>.bundle.js`)
- real responses kept outside the repository (see [Fixture policy](#fixture-policy))

Dates are in [How it was verified](#how-it-was-verified).

## Current status

- Search (flatfile, open): verified live on 2026-12-04.
- Download (token flow and eventdata): verified live on 2026-12-04.

## Services

All services live under `https://esm-db.eu/esmws/<service>/1/`. Note the paths: `query` serves
data, and `query-options.html` lists the parameters. The bare `query-options` path (without
`.html`) returns 404, on esm-db.eu and on the esmdev.mi.ingv.it mirror alike.

**Access.** The index page says "Users must register an account in the ESM-next Database in
order to use the following ESM Web-Services". Every metadata service's `query-options.html`
page, however, lists "Publicly Available Data" through plain HTTP GET, with POST and a token
reserved for "restricted data (embargoed / internal)". The open GET calls below were verified
live without any token.

| Service | URL | Method | Used by seisgate |
|---------|-----|--------|------------------|
| flatfile | `/esmws/flatfile/1/query` | GET (open) | `search()` |
| FDSN event | `https://esm-db.eu/fdsnws/event/1/query` | GET (open) | `healthcheck()` |
| event | `/esmws/event/1/query` | GET (open) | not used (one event per call, see below) |
| station | `/esmws/station/1/query` | GET (open) | not used (one station per call) |
| event-ids | `/esmws/event-ids/1/query` | GET (open) | not used (see below) |
| generate-signed-message | `/esmws/generate-signed-message/1/query` | POST | `fetch()` |
| eventdata | `/esmws/eventdata/1/query` | POST with token | `fetch()` |

### flatfile (the record search)

The flatfile service is the only open service that searches records (one row per waveform
record) with filters. Every parameter documented on `query-options.html`:

- Output:
  - `spectra`: one of `SA`, `SD`, `FAS`; default `SA`.
  - `include-fields`: comma list of output columns; default all.
  - `output-format`: `csv` or `shapefile`; default `csv`.
  - `output-file`: name of the output file.
  - `contains-string`: `True`/`False`; default `True`. Switches the text options below between
    "contains" and "exact" matching.
- Event:
  - `eventid`: ESM ids, comma list; contains match.
  - `event-name`, `event-country` (ISO alpha-2), `event-region`, `event-province`,
    `event-municipality`.
  - `starttime`, `endtime`: format `YYYY-MM-DDTHH:MM:SS` or `YYYY-MM-DD`.
  - `min-event-latitude`, `max-event-latitude`, `min-event-longitude`, `max-event-longitude`.
  - `min-event-depth`, `max-event-depth`.
  - `min-magnitude`, `max-magnitude`. These apply to "Mw or Ml or Ms or Mb or Md or generic M";
    which magnitude is chosen is not documented.
  - `style-of-faulting`: `NF`, `TF`, `SS`, `U`.
- Station:
  - `network`, `station`: comma lists.
  - `max-sensor-depth`.
  - `station-name`, `station-country`, `station-region`, `station-province`,
    `station-municipality`.
  - `min-station-latitude`, `max-station-latitude`, `min-station-longitude`,
    `max-station-longitude`.
  - `min-vs30`, `max-vs30`. These cannot be combined with `soil-class`.
  - `soil-class`: `A` to `E`.
  - `estimation-method`: `geophysical`, `geology` or `topography`.
  - `reference-site`: `Y`, `N` or `ALL`.
- Waveform:
  - `channel`: `HN`, `HG`, `HL`, `EH`, `HH`.
  - `instrument-type`: `A`, `D`, `U` or `ALL`.
  - `min-epicentral-distance`, `max-epicentral-distance`.
  - `min-joynerboore-distance`, `max-joynerboore-distance`.
  - min/max of unprocessed PGA, PGA, PGV, PGD, Arias intensity, Housner intensity and T90.
  - `late-triggered`.
  - `include-pulse-like`.
  - `unprocessed`: `Y`/`N`; default `N`.
  - `discarded`: `Y`/`N`; default `N`.
  - `processing-type`: `MP`, `AP`, `MB`; default `MP,AP`.
  - `quality-class`: `BEST`, `GOOD`, `BAD`, `UNDEF`. The documented default is `BEST`, but
    `flatfile_small.csv` contains `GOOD` and `BAD` rows, so the real default is wider than
    documented (see "Verified behaviour").

Output is semicolon separated CSV (`text/csv; charset=UTF-8`) with 361 columns. One row is one
record (event + network + station + location + channel) and carries event, station, site
(Vs30, EC8), distance, channel orientation, processing and intensity measure columns. When
nothing matches, the answer is **HTTP 204 with an empty body** (`flatfile_empty.csv`). The
service has no paging options and documents no row limit.

### FDSN event

This is ESM's FDSN event service, `https://esm-db.eu/fdsnws/event/1/query`, called with
`starttime`, `endtime`, `minmagnitude` and `format=text`. Its text output is not the standard
FDSN layout: it is pipe separated with the header
`ev_id|origin_time|latitude|longitude|depth_km|origin_ref_abbr|mag_value|mag_type_code|mag_ref_abbr|event_name`
(`event_small.txt`). When nothing matches it answers HTTP 204 (`event_empty.txt`). seisgate
uses it only for the healthcheck: one cheap, open request.

### event, station, event-ids

These services are open through GET and answer only in JSON. Each describes one known object,
so none of them can search:

- event: `eventid` (one), `group` (`origin`, `magnitude`, `focal_mechanism`, `waveforms`,
  `all`), `format=json`, `indent`. For the 2023 event, `group=waveforms` returns only a count:
  `{"waveforms": 325}`.
- station: `eventid`, `network`, `station` (one each), `group` (`echo`, `info`, `position`,
  `processing_gui`, `all`).
- event-ids: `eventid` and `catalog` (`esm`, `emsc`, `ingv`, `isc`, `usgs`, `cpti`, `cpti15`).
  It maps one event id across catalogs. `fetch()` does not need this, because eventdata takes
  the ESM event id directly, and the flatfile row already carries `usgs_event_id`,
  `emsc_event_id`, `isc_event_id` and `ingv_event_id`. There is no `eventids_small` fixture.

The other waveform services (`waveform-distances`, `waveform-component`) also need the event,
network, station, location and instrument to be known in advance.

### eventdata (download, needs a token)

`POST https://esm-db.eu/esmws/eventdata/1/query?<options>`. Options, from `query-options.html`
and the WADL:

| Option | Meaning | Default |
|--------|---------|---------|
| `eventid` | Event ids of the chosen catalog, comma list; wildcards `*` and `?` | `*` |
| `catalog` | `ESM`, `EMSC`, `USGS`, `ISC` or `INGV` | `ESM` |
| `network`, `station`, `location`, `channel` | Comma lists, wildcards allowed. Documented: `--` means a blank location id; live: `location=--` is refused (HTTP 400) | `*` |
| `format` | `hdf5` (ASDF), or `ascii`, `mseed`, `sac`, each inside a ZIP | `hdf5` |
| `processing-type` | `CV` (converted to cm/s^2), `MP` (manual, Paolucci et al. 2011), `AP` (automatic, same method), `MB` (manual eBASCO, Schiappapietra et al. 2021) | `MP` on the options page, `CV` in the WADL; live: `MP` (see "Verified behaviour") |
| `data-type` | `ACC` (cm/s^2), `VEL` (cm/s), `DIS` (cm), `SA` (cm/s^2), `SD` (cm), `FAS` | `ACC` |
| `add-xml`, `add-auxiliary-data` | Add QuakeML/StationXML or processing metadata; ignored with `format=ascii` | `False` |
| `quality-class` | `BEST`, `GOOD`, `BAD`, `UNDEF` | all |

Further notes:

- Limit: "Results are limited to 1000 data (either waveforms or response spectra) per single
  request". This appears on the service page and in the WADL.
- Responses: 200 is documented as `application/x-hdf`, or `application/zip` for ascii, mseed
  and sac. The error statuses `204 400 401 403 404 413 414 500 503` are documented as
  `text/plain`.
- The WADL's `resources base` reads `https://esm-db.eu/fdsnws/eventdata/1`, but every sample
  request uses `/esmws/eventdata/1/query`. seisgate follows the samples.

## Token flow

Both calls were verified live (see "Token request" and "eventdata download" below). The
documented description follows, with the live corrections noted.

1. Token. The documented call is
   `POST https://esm-db.eu/esmws/generate-signed-message/1/query`, multipart form
   (`curl -F`), with a single field
   `message={"user_email": "<email>", "user_password": "<password>"}`. The service page says:
   "Output token is a json dictionary GPG-signed in a clearsign text message." The response is
   that clearsign text (`-----BEGIN PGP SIGNED MESSAGE----- ...`).
2. Download. The documented call is `POST https://esm-db.eu/esmws/eventdata/1/query?<options>`,
   multipart form, with the token text as the field `message`
   (`curl -X POST -F "message=@path/to/token.txt" ...`). The same token unlocks restricted data
   on the metadata services, and the eventdata page says EIDA authentication tokens are
   accepted too.
3. Validity and lifetime: not documented. Live: the signed JSON carries `valid_until`, 30 days
   after issue.
4. How the ESM web client does it. This flow is not used by seisgate:
   - It posts `message=<JSON-RPC>` form encoded, with
     `{"jsonrpc": "2.0", "method": "generate-signed-message", "params": {"user_email", "user_password", "coming_from"}, "id"}`.
   - It reads the token from the JSON-RPC `result`, sends `Authorization: Message <token>` to
     the metadata services, and puts the base64 decoded token into the `message` query
     parameter of the eventdata form.
   - The bundle also holds a constant `INGV_UNIVERSAL_PASSWORD` ("externaluser"). The client
     uses it only after a Google/ORCID ticket login, so it is not a guest login, and seisgate
     never uses it.

seisgate follows the documented multipart flow. One token is made per `fetch()` call and lives
only in that call's memory. It is never logged or stored, and it never goes into a URL.

### Token request

Recorded with `python -m tools.record_esm_fixtures token` and `... token --bad-password`, both
sending exactly the adapter's request:

- **Accepted shape:** `POST /esmws/generate-signed-message/1/query`, `multipart/form-data` with
  the single field `message` = `{"user_email": ..., "user_password": ...}`, as documented.
- **Success** (`token_ok.txt`, values redacted): HTTP 200, `text/plain; charset=UTF-8`, about
  670 bytes. A PGP clearsign text: `-----BEGIN PGP SIGNED MESSAGE-----`, `Hash: SHA512`, a blank
  line, one line of JSON with the keys `cn`, `mail`, `memberof` and `valid_until` (ISO time, 30
  days after issue), then the `-----BEGIN PGP SIGNATURE-----` block. `cn`, `mail`, `memberof`
  and the signature are account derived and are replaced by `REDACTED`; the fixture also replaces
  `valid_until`.
- **Wrong password** (`token_bad_password.json`, the one intentional error request): HTTP 403,
  labelled `text/html; charset=UTF-8`, body
  `{"http_code": 403, "http_label": "Forbidden", "exit_message": "ERROR: unauthorized"}`. The
  adapter's `inspect_response` maps it to `ProviderAuthFailed` with ESM's message. The fixture
  is marked `"replay": false` because it shares its URL with `token_ok.txt`.
- The credentials travel only in the multipart body. The token never goes into a URL.

### eventdata download

Recorded with `python -m tools.record_esm_fixtures record` (one token request, not saved, plus
one eventdata request). The token travels as the multipart field `message`.

| Request | Answer |
|---------|--------|
| `eventid=INT-20230206_0000008&network=TK&station=4615&location=--&channel=HN?&format=ascii&processing-type=MP&data-type=ACC` | HTTP 400, `{"http_code": 400, "http_label": "Bad Request", "exit_message": "argument --location/--location-code: expected one argument"}` |
| the same without `location` | HTTP 200, `application/zip; charset=UTF-8`, about 210 KB |

The documented `location=--` (blank location id) does not work: ESM evidently hands the query
options to a command line parser, which reads `--` as the end of the options. seisgate
therefore leaves `location` out for a blank location (service default `*`) and keeps only the
files whose `LOCATION` header is blank and whose `STREAM` starts with the requested band and
instrument code. A non-blank location (e.g. `00`) is still sent. Other spellings (format,
processing type CV) were not tested.

The multipart `message` field carrying the clearsign token is accepted; the web client's
variant (base64 decoded token in the query string) is not needed, and seisgate never puts the
token in a URL.

**ZIP contents** (`record_one.zip`), one DYNA 1.2 file per component, no folders:

`TK.4615..HNE.D.INT-20230206_0000008.ACC.MP.ASC` and the same for `HNN` and `HNZ`, about 160 KB
each.

- Member names: `<net>.<sta>.<loc>.<cha>.D.<ESM event id>.<data type>.<processing type>.ASC`
  (upper case `.ASC`).
- Three components: `HNE`, `HNN`, `HNZ`. Location code: empty (`LOCATION: ` with no value,
  and `..` in the file name). Channel: `HN?`, matching the flatfile `channel_code` `HN`.
- Each file: 63 header lines, then `NDATA` = 16000 samples, one per line
  (`SAMPLING_INTERVAL_S: 0.005000`, `DURATION_S: 80.000`).

**DYNA header as served** (formats; the values that differ between the three files are `STREAM`,
`PGA_CM/S^2` and `TIME_PGA_S`):

| Key | Format |
|-----|--------|
| `EVENT_NAME`, `STATION_NAME` | `None` (the literal text) when unknown |
| `EVENT_ID` | ESM event id, `INT-<YYYYMMDD>_<7 digits>` |
| `EVENT_DATE_YYYYMMDD`, `EVENT_TIME_HHMMSS` | UTC |
| `EVENT_LATITUDE_DEGREE`, `EVENT_LONGITUDE_DEGREE`, `EVENT_DEPTH_KM`, `MAGNITUDE_W` | numbers |
| `HYPOCENTER_REFERENCE`, `MAGNITUDE_W_REFERENCE` | names |
| `MAGNITUDE_L`, `MAGNITUDE_L_REFERENCE`, `FOCAL_MECHANISM`, `MORPHOLOGIC_CLASSIFICATION` | empty |
| `NETWORK`, `STATION_CODE` | codes |
| `STATION_LATITUDE_DEGREE`, `STATION_LONGITUDE_DEGREE`, `STATION_ELEVATION_M` | 6 decimals, 6 decimals, integer |
| `LOCATION`, `SENSOR_DEPTH_M` | empty, `0.0` |
| `VS30_M/S`, `SITE_CLASSIFICATION_EC8` | integer; class letter, with ` (inferred from topography)` when inferred |
| `EPICENTRAL_DISTANCE_KM`, `EARTHQUAKE_BACKAZIMUTH_DEGREE` | one decimal |
| `DATE_TIME_FIRST_SAMPLE_YYYYMMDD_HHMMSS`, `DATE_TIME_FIRST_SAMPLE_PRECISION` | `YYYYMMDD_HHMMSS.mmm`, `milliseconds` |
| `SAMPLING_INTERVAL_S`, `NDATA`, `DURATION_S` | 6 decimals, integer, 3 decimals |
| `STREAM`, `UNITS` | `HNE`/`HNN`/`HNZ`, `cm/s^2` |
| `INSTRUMENT`, `INSTRUMENT_ANALOG/DIGITAL` | empty, `D` |
| `INSTRUMENTAL_FREQUENCY_HZ`, `INSTRUMENTAL_DAMPING`, `FULL_SCALE_G`, `N_BIT_DIGITAL_CONVERTER` | empty |
| `PGA_CM/S^2`, `TIME_PGA_S` | signed, 6 decimals |
| `BASELINE_CORRECTION` | `BASELINE REMOVED` |
| `FILTER_TYPE`, `FILTER_ORDER` | `BUTTERWORTH`, integer |
| `LOW_CUT_FREQUENCY_HZ`, `HIGH_CUT_FREQUENCY_HZ` | 3 decimals |
| `LATE/NORMAL_TRIGGERED` | `NT` |
| `DATABASE_VERSION` | **on one line with the next key**: `DATABASE_VERSION: HEADER_FORMAT: DYNA 1.2` |
| `DATA_TYPE` | `ACCELERATION` |
| `PROCESSING` | `manual (Paolucci et al., 2011)` |
| `DATA_TIMESTAMP_YYYYMMDD_HHMMSS` | time of the download (changes on every request) |
| `DATA_LICENSE`, `DATA_CITATION`, `DATA_CREATOR` | `D (network default license)`, the ESM 3.0 citation, `ESM working group` |
| `ORIGINAL_DATA_MEDIATOR(_CITATION)`, `ORIGINAL_DATA_CREATOR(_CITATION)` | the network operator with its DOI |
| `USER1` .. `USER5` | empty |

### Verified behaviour

Documentation contradictions, resolved against live responses only. For the processing type
default, one eventdata request was made with `processing-type` left out
(`record --omit-processing`, saved outside the fixtures): it returned the same three
`...ACC.MP.ASC` files as the recorded download, byte for byte the same size, with
`PROCESSING: manual (Paolucci et al., 2011)`.

| Item | Documentation says | Live behaviour | seisgate uses |
|------|--------------------|----------------|---------------|
| eventdata `processing-type` default | `MP` on `query-options.html`, `CV` in the WADL | `MP` (TK.4615: the omitted parameter returns the MP files). Whether ESM falls back to another type when a record has no MP version is not verified. | always sends the type from the record id (`MP` for a five-part id); never relies on the default |
| `quality-class` values | `BEST`, `GOOD`, `BAD`, `UNDEF`; flatfile default `BEST` | the recorded flatfiles contain `GOOD` and `BAD` (`quality_reason`: `more than 4 warnings`, `multiple events`) with no `quality-class` sent, so the flatfile default is wider than `BEST`. The smoke record TK.4615 is `BAD`. | no `quality-class` filter (not a SearchQuery field); the value is passed through in `raw["quality_class"]` and `raw["quality_reason"]`. Accepted values: `BEST`, `GOOD`, `BAD`, `UNDEF` |
| blank location id | `location=--` selects a blank location | HTTP 400 `argument --location/--location-code: expected one argument`; the ZIP and the flatfile show a blank location as an empty value (`LOCATION: `, `location_code` empty, `..` in file names) | leaves `location` out for a blank location and keeps only the blank location files of the ZIP |
| channel code | `channel` comma list with wildcards | flatfile `channel_code` `HN`; ZIP files `HNE`, `HNN`, `HNZ` (`STREAM`) | `channel=<band+instrument>?` (`HN?`); components from the last letter of `STREAM` |
| DYNA header | 64 `KEY: value` lines (DYNA 1.2) | 63 lines: `DATABASE_VERSION:` and `HEADER_FORMAT: DYNA 1.2` share one line; unknown names are `None` | parser splits joined keys and maps `None` to no value |
| token lifetime | not documented | `valid_until` 30 days after issue | one token per `fetch()`, never kept |

### Token passthrough

ESM downloads accept either your account or a token you already hold. The manifest says
`auth: user_credentials_or_token`.

| Request headers | What seisgate does | Upstream requests |
|-----------------|--------------------|-------------------|
| `X-Provider-Username` + `X-Provider-Password` | generates a token (generate-signed-message), then eventdata | 2 |
| `X-Provider-Token` | uses the token directly, no token request | 1 |
| both | refused before any request: 400 `unsupported_parameter` | 0 |
| neither | refused: 401 `provider_auth_required` | 0 |

- **Token format.** The token is the clearsign text `generate-signed-message` returns:
  `-----BEGIN PGP SIGNED MESSAGE-----` ... `-----END PGP SIGNATURE-----`. It spans several
  lines, which an HTTP header cannot carry, so `X-Provider-Token` holds it **base64 encoded**.
  seisgate decodes it and checks that it starts with the clearsign header (otherwise 400
  `unsupported_parameter`, no request). It then sends it as the multipart field `message`,
  as with a generated token.
- **Getting a token, with your own account:**

  ```
  curl -s -X POST -F 'message={"user_email": "<you>", "user_password": "<password>"}' \
    https://esm-db.eu/esmws/generate-signed-message/1/query | base64 -w0
  ```

- **Validity.** ESM's tokens carry `valid_until` 30 days after issue (`token_ok.txt`). seisgate
  does not check expiry; ESM does. An expired or refused token is answered by eventdata with 401
  or 403, which seisgate passes through as `provider_auth_failed` (401).
- **Handling.** The token lives only in the request's memory. It never goes into a URL, a log
  line or a file (`test_token_never_logged`).

### What fetch() sends (verified live)

The adapter is `providers/esm/adapter.py`, methods `_fetch`, `_token` and `_parse_download`.

1. Credentials are required. The base class refuses a fetch without username and password
   (`auth_required_for: [fetch]`) with `ProviderAuthRequired`, before any request is made.
2. Token request:
   `POST /esmws/generate-signed-message/1/query`, multipart field
   `message={"user_email": <X-Provider-Username>, "user_password": <X-Provider-Password>}`.
   A body that starts with `-----BEGIN PGP SIGNED MESSAGE-----` is taken as the token.
3. Download request:
   `POST /esmws/eventdata/1/query?eventid=<event>&network=<net>&station=<sta>[&location=<loc>]&channel=<band+instrument>?&format=ascii&processing-type=<MP|AP|MB|CV>&data-type=ACC`,
   with the token as multipart field `message`. `location` is sent only when it is not blank.
4. The ZIP is read in memory and narrowed to the requested location and band+instrument. Then
   the adapter checks that the record matches the requested id (event, network, station,
   location, channel) and sets `source_url` and `retrieved_at`.

The record id carries the processing type as a sixth part, e.g.
`INT-20230206_0000008.TK.4615..HN.MP`. eventdata needs `processing-type`, and asking for several
types at once could return several file sets. The search derives the type from the flatfile
`processing_type` text (`manual ...` gives MP, `automatic ...` AP, `eBASCO` MB, converted or
unprocessed CV). A five-part id is accepted too and defaults to MP. Ids with wildcards (`*`, `?`)
are refused locally, so one fetch can never become a bulk download.

Errors:

| Upstream answer | seisgate error |
|-----------------|----------------|
| token: 400/401/403 (live: 403 `ERROR: unauthorized`), or an error message about the password or user | `ProviderAuthFailed` with ESM's message |
| token: any other body that is not a clearsign text | `ProviderChanged` naming `token_ok.txt` |
| eventdata: 401/403 | `ProviderAuthFailed` |
| eventdata: 204, 404, 400 (live: 400 for `location=--`) | `RecordNotFound` with ESM's message |
| eventdata: 429 | `ProviderRateLimited` |
| eventdata: 5xx | `ProviderUnavailable` |
| eventdata: HTML, not a ZIP, 413 | `ProviderChanged` naming `record_one.zip` |
| eventdata: a ZIP without a component of the requested record | `ProviderChanged` naming the DYNA fixture |

### Live smoke test

`python -m pytest -m live -k esm` runs healthcheck, search and fetch. fetch reads the account
from `SEISGATE_ESM_EMAIL` (or `SEISGATE_ESM_USERNAME`) and `SEISGATE_ESM_PASSWORD`; without
them, healthcheck and search still run.

## Credential handling when recording

The token and eventdata fixtures need a real ESM account. The rules for recording them:

- The account is read only from the environment variables `SEISGATE_ESM_EMAIL` and
  `SEISGATE_ESM_PASSWORD`, and only through `os.environ` inside
  `tools/record_esm_fixtures.py` and the live smoke test (which also accepts the generic
  `SEISGATE_ESM_USERNAME`). Nothing else reads them.
- They are never printed, echoed, logged or written to any file: not to a fixture body, not to
  a `meta.json`, not to a commit message. The recorder never stores the request body of a
  token request.
- The signed token is never saved. `token_ok` keeps the structure of the response (clearsign
  envelope lines, JSON keys) with every account derived value blanked; the eventdata fixture's
  meta stores only the URL, whose query string carries record selectors and nothing secret.
- Credentials and the token always travel in the request body (or a header), never in a URL
  query string, even where the ESM web client puts the token in the URL.
- If a variable is missing, recording stops. Never type the values on a command line or paste
  them anywhere they could be logged.

## Search mapping

**Every search is one call:** `GET /esmws/flatfile/1/query`, open, with no token. The `esmws`
event and station services each describe one already known event or station and cannot search.
The flatfile service applies event filters and record filters together, on the server, and
returns one row per record.

| SearchQuery | flatfile option | Verified live by |
|-------------|-----------------|------------------|
| `start_time`, `end_time` | `starttime`, `endtime` (UTC, `YYYY-MM-DDTHH:MM:SS`) | `flatfile_small` |
| `min_magnitude`, `max_magnitude` | `min-magnitude`, `max-magnitude` | `flatfile_small` |
| `min_distance_km`, `max_distance_km` | `min-epicentral-distance`, `max-epicentral-distance` (epicentral) | `flatfile_small`: every row has Repi of 25 km or less |
| `event_id` | `eventid` (ESM id) | `flatfile_station`: 1 of the event's 325 records |
| `station_code` | `station` | `flatfile_station` |
| `min_vs30`, `max_vs30` | `min-vs30`, `max-vs30` | `flatfile_vs30_empty`: NAR (Vs30 587) is excluded by Vs30 200-400 |
| `min_lat` .. `max_lon` | `min/max-event-latitude/longitude` (box around the **event** epicenter) | `flatfile_bbox_empty`: the smoke query with a box that excludes the epicenter returns 204 |
| `page`, `limit` | none: the flatfile service has no paging | refused with 400 `UnsupportedParameter` |

Notes:

- `event_id` and `station_code` match as **substrings**. That is ESM's default
  (`contains-string=True`). A request with `contains-string=False` came back as HTTP 400
  (`error_400.json`), so seisgate does not send it. A short station code may therefore match
  longer codes; check `station_code` in the results.
- `provider_record_id` = `<esm_event_id>.<network_code>.<station_code>.<location_code>.<channel_code>`,
  for example `INT-20230206_0000008.TK.4615..HN`. These five values are what eventdata needs
  (`eventid`, `network`, `station`, `location`, `channel`).
- `total` is the row count; `truncated` is always false, since no row limit is documented.
- `provider_notes` lists every option sent ("applied server side ... No filter was applied
  locally") and the service defaults that also apply: `processing-type` MP,AP, unprocessed and
  discarded waveforms excluded.
- HTTP 204 with an empty body gives an empty result.

### Flatfile row to RecordMetadata

| RecordMetadata | flatfile column |
|----------------|-----------------|
| `event_id`, `event_time` | `esm_event_id`, `event_time` (UTC: `2023-02-06T01:17:35` for the 01:17:35 UTC event) |
| `magnitude`, `magnitude_type` | the first non-empty of `mw` (Mw), `ml`, `ms`, `mb`, `md`, `m` |
| hypocenter | `ev_latitude`, `ev_longitude`, `ev_depth_km` |
| station | `station_code`, `st_latitude`, `st_longitude` |
| `vs30`, `site_class` | `preferred_vs30_m_s`, `preferred_ec8_code` |
| `instrument_type` | `instrument_type_code` (`A` analog, `D` digital, `U` unknown) |
| distances | `epi_dist`, `hyp_dist`, `jb_dist`, `rup_dist` |
| `raw` | every other non-empty column: catalog ids (`usgs_event_id`, `emsc_event_id`, `isc_event_id`, `ingv_event_id`), quality class, filter corners (`u_hp`, `u_lp`, ...), PGA/PGV/PGD, RotD values, T90, ... |

## DYNA format

eventdata with `format=ascii` returns a ZIP that holds one DYNA 1.2 ASCII file per component.

**Sources.** The format description ESM points to (the "ASCII HEADER" section of the ESM 0.1
user manual, `https://esm-db.eu/static_stage/doc/manual_ESM.pdf`) is **not reachable**: it
returns 404 on esm-db.eu and on the esmdev.mi.ingv.it mirror. The parser therefore follows the
DYNA 1.2 key set as it appears in real DYNA 1.2 files. TADAS serves the same format
(`HEADER_FORMAT: DYNA 1.2`), so its 64 keys and their order are the reference, and the header
list in AFAD-TADAS-EQ-Record-Processing agrees with it.

**Fixture.** `record_one.zip`: the layout of a live eventdata download with invented values.
The formats served are listed under "eventdata download" above.

**Layout.**

- Header: the 64 DYNA 1.2 keys as `KEY: value` (values may be empty), on **63 lines**: live
  files join `DATABASE_VERSION:` (empty) and `HEADER_FORMAT: DYNA 1.2` on one line. The parser
  splits a value that starts with another `UPPER_CASE_KEY:` off as its own key.
- Unknown names are the literal text `None` (`EVENT_NAME`, `STATION_NAME`); the parser maps
  them to no value.
- Data: then `NDATA` lines, one sample each.
- Header keys used:
  - event: `EVENT_NAME`, `EVENT_ID` (the ESM event id), `EVENT_DATE_YYYYMMDD`,
    `EVENT_TIME_HHMMSS`, `EVENT_LATITUDE_DEGREE`, `EVENT_LONGITUDE_DEGREE`, `EVENT_DEPTH_KM`,
    `MAGNITUDE_W`, `MAGNITUDE_L` (each with a `_REFERENCE`)
  - station: `NETWORK`, `STATION_CODE`, `STATION_NAME`, `STATION_LATITUDE_DEGREE`,
    `STATION_LONGITUDE_DEGREE`, `LOCATION`, `VS30_M/S`, `SITE_CLASSIFICATION_EC8`,
    `EPICENTRAL_DISTANCE_KM`
  - sampling and channel: `SAMPLING_INTERVAL_S`, `NDATA`, `STREAM` (SEED channel, e.g. `HNE`),
    `UNITS` (`cm/s^2` for acceleration)
  - instrument: `INSTRUMENT` (empty in live files), `INSTRUMENT_ANALOG/DIGITAL` (`D`)
  - processing: `BASELINE_CORRECTION`, `FILTER_TYPE`, `FILTER_ORDER`, `LOW_CUT_FREQUENCY_HZ`,
    `HIGH_CUT_FREQUENCY_HZ`, `PROCESSING`
  - provenance: `DATABASE_VERSION`, `HEADER_FORMAT`, `DATA_LICENSE`, `DATA_CITATION`

**Parse hints.**

- `dyna`: one component file in, a Record with one component out.
- `zip`: an eventdata ZIP in. Every `.asc` member is read in memory and the members are merged
  into one Record (up to three components). The merge checks that all members belong to the
  same record and share `dt`.

The parser is ESM's own (`providers/esm/dyna.py`). It deliberately shares no code with the
TADAS parser, so either provider's variant can change without touching the other.

## Field mapping

### DYNA header to Record

| Record | DYNA header |
|--------|-------------|
| `provider_record_id` | `EVENT_ID.NETWORK.STATION_CODE.LOCATION.<STREAM[:2]>`, e.g. `INT-20230206_0000008.TK.4615..HN`: the five values eventdata needs |
| `event_id`, `event_time` | `EVENT_ID`; `EVENT_DATE_YYYYMMDD` + `EVENT_TIME_HHMMSS`, UTC |
| `magnitude`, `magnitude_type` | `MAGNITUDE_W` (`Mw`), else `MAGNITUDE_L` (`ML`) |
| hypocenter, station, `vs30`, `epicentral_distance_km` | `EVENT_*`, `STATION_*` (`None` -> no value), `VS30_M/S`, `EPICENTRAL_DISTANCE_KM` |
| `site_class` | first word of `SITE_CLASSIFICATION_EC8` (`C (inferred from topography)` -> `C`, as the flatfile's `preferred_ec8_code`); the full text stays in `raw` |
| `instrument_type` | `INSTRUMENT`, else `INSTRUMENT_ANALOG/DIGITAL` (`A`/`D`/`U`, as the flatfile's `instrument_type_code`) |
| `raw["processing"]` | `baseline_correction`, `filter_type`, `filter_order`, `low_cut_frequency_hz`, `high_cut_frequency_hz`, `processing`, `data_type`, `late_normal_triggered`: the double processing guard ([../processing.md](../processing.md)) reads these to avoid filtering data twice |
| `raw["per_component"][STREAM]` | values that differ per component file (`NDATA`, `PGA_CM/S^2`, first sample time, processing values) |
| `raw` | every other header key |
| components | the last character of `STREAM`: `N`/`1` -> `H1`, `E`/`2` -> `H2`, `Z`/`3`/`U` -> `V`; `original_channel` = `STREAM`; `units` from `UNITS`, with no conversion |

## Cross check with TADAS

`tests/providers/test_cross_tadas_esm.py` runs on a synthetic pair (one motion of
`tools/synthetic_motion.py`, rendered at 0.01 s for TADAS `record_9901.zip` and at 0.005 s for ESM
`record_one.zip`, each with its own band-pass) and, with the private folder, on two live recordings
of station TK.4615 for the Mw 7.7 Kahramanmaras event of 2023-02-06. The numbers below are the live
pair's.

Measured on real records (private folder, not in the repository). Data: AFAD, Turkish
Accelerometric Archive, network TK, doi:10.7914/SN/TK; ESM 3.0, doi:10.13127/esm.3
(full citations: [ATTRIBUTION.md](../../ATTRIBUTION.md)).

- TADAS: `tadas/record_4615.zip`, the asc2 download of `20230206011732_4615`, recorded with
  `python -m tools.record_tadas_fixtures download 20230206011732_4615 --name record_4615.zip`
  (the TADAS `record_one.zip` is station 4632, so it cannot be used)
- ESM: `esm/record_one.zip` (`INT-20230206_0000008.TK.4615..HN.MP`)

| Item | TADAS | ESM | Difference | Test |
|------|-------|-----|------------|------|
| station | `4615` | `4615` (network `TK`) | none | passes |
| origin time (UTC) | 01:17:32 (AFAD) | 01:17:35 (ISC, via ESM) | 3 s; tolerance 5 s | passes |
| epicentral distance | - | - | different epicenters in the two catalogs; not asserted | - |
| components | 3: `HNN` H1, `HNE` H2, `HNZ` V | 3: `HNN` H1, `HNE` H2, `HNZ` V | none | passes |
| units | `cm/s^2` | `cm/s^2` | none (aligned inline to cm/s^2 anyway) | - |
| PGA H1 (`HNN`) | 583.449 cm/s^2 | 584.705 cm/s^2 | 0.2 % | passes |
| PGA H2 (`HNE`) | 550.864 cm/s^2 | 571.287 cm/s^2 | 3.6 % | passes |
| PGA V (`HNZ`) | 661.107 cm/s^2 | 665.085 cm/s^2 | 0.6 % | passes |
| dt | 0.01 s (100 Hz) | 0.005 s (200 Hz) | factor 2 | passes after resampling ESM to 0.01 s |
| samples, window | 12000, 120 s from 01:17:14 | 16000, 80 s from 01:17:07.365 | different windows; not asserted | - |
| processing | `Automatic Paolucci et al., 2011`, Butterworth, 0.025-40 Hz | `manual (Paolucci et al., 2011)`, Butterworth order 2, 0.030-40 Hz | not asserted | - |

The PGA tolerance is 5 % relative per component: the two providers process the same recording
independently (different high-pass corners, different sampling), so a small difference in
peak values is expected. It was set with the measured numbers in view; the largest measured
difference (H2, 3.6 %) is within it. The sampling interval does not agree as served: TADAS
serves the record at 100 Hz, ESM at 200 Hz. `test_same_sampling_interval_after_resampling`
resamples ESM to 0.01 s, after which dt and PGA (all within 5 %) agree; the numbers before and
after are in [../processing.md](../processing.md#verification). ESM's flatfile rates this record
`quality_class` `BAD` (`more than 4 warnings`), which the agreement above does not contradict but
is worth knowing for selection.

## Known limits

- eventdata: at most 1000 data (waveforms or spectra) per request.
- Rate limits or quotas: not documented.
- flatfile: no paging and no documented row limit.

## Fixture policy

The repository holds no ESM data. Every file in `tests/fixtures/esm/` is synthetic (`"data":
"synthetic"` in its meta.json, with `layout_from` naming the recording whose layout it copies),
except the empty answers and error bodies (`event_empty.txt`, `flatfile_empty.csv`,
`flatfile_bbox_empty.csv`, `flatfile_vs30_empty.csv`, `error_400.json`,
`token_bad_password.json`), which are `"data": "recorded"`.

- **Real responses** live outside the repository, in `$SEISGATE_REAL_FIXTURES_DIR/esm/`. The
  recorders write only there and refuse to run when the variable is unset or points inside the
  repository.
- **Regenerate** the synthetic fixtures after re-recording:

  ```
  python -m tools.make_esm_synthetic_fixtures
  ```

  The generator copies ZIP member names, the 63 header lines, flatfile columns and empty cells,
  and the clearsign structure, and invents every value; samples come from
  `tools/synthetic_motion.py`. A key or column it does not know stops it, so a new upstream field
  cannot leak its value. When the layout of the records changed, also run
  `python -m tools.make_selection_synthetic_fixtures` and re-pin the numbers in the tests.
- **Tests:** `python -m pytest` uses the synthetic files. With `SEISGATE_REAL_FIXTURES_DIR` set,
  `tests/real/test_real_esm.py` and the `[real]` variants also run on the real ones, and the suite
  checks that the committed files are what the generator writes.

## Change detection

### Fixtures

| Fixture | Request | Content | Guards |
|---------|---------|---------|--------|
| `flatfile_small.csv` | flatfile with `SMOKE_QUERY` (6 Feb 2023 01:00-02:00 UTC, M 7.5-8, Repi 0-25 km; 3 rows) | synthetic | `test_esm_flatfile_shape`, `test_search_small`, contract suite |
| `flatfile_empty.csv` | flatfile, 1 Jan 1900 (204) | recorded, empty | `test_search_empty_is_204` |
| `flatfile_station.csv` | flatfile for one station of the synthetic event | synthetic | `test_verified_filters` |
| `flatfile_vs30_empty.csv`, `flatfile_bbox_empty.csv` | filter verification queries | recorded, empty | `test_verified_filters` |
| `error_400.json` | flatfile with `contains-string=False` (400, received naturally) | recorded, error body | `test_400_is_unsupported_parameter_with_esm_message` |
| `event_small.txt` | FDSN event (healthcheck) | synthetic | `test_esm_event_shape`, healthcheck tests |
| `event_empty.txt` | FDSN event, 1900 (204) | recorded, empty | healthcheck tests |
| `token_ok.txt` | generate-signed-message with the account | synthetic: the clearsign structure, every value replaced | `test_esm_token_shape`, `test_esm_fetch.py`, contract suite |
| `token_bad_password.json` | generate-signed-message with a wrong password (403); `"replay": false` | recorded, error body | `test_wrong_password_is_auth_failed_recorded` |
| `record_one.zip` | eventdata, `SYN-20230206_0000001.XX.9901..HN.MP`, `format=ascii`, `data-type=ACC` (blank location left out) | synthetic | DYNA parser tests (`test_esm.py`), `test_esm_fetch.py`, contract suite, `test_cross_tadas_esm.py` |

`test_smoke_query_matches_recorded_fixture` fails when the adapter's request parameters drift
away from the fixture URLs. The real responses (private folder) are tested by
`tests/real/test_real_esm.py`.

### Error mapping (open services)

| Upstream answer | seisgate | Tests |
|-----------------|----------|-------|
| HTTP 204, or 200 with an empty body | empty `SearchResult` (not an error) | `test_esm_errors.py`, `flatfile_empty`, `flatfile_vs30_empty`, `flatfile_bbox_empty` |
| HTTP 400, JSON `{"http_code", "http_label", "exit_message"}` (labelled `text/html`), or plain text | `UnsupportedParameter` (400) carrying ESM's `exit_message` | `error_400.json`, recorded naturally |
| HTTP 429 | `ProviderRateLimited` (429), upstream `Retry-After` passed through, never retried | `test_esm_errors.py` |
| HTTP 5xx, connection error, timeout | `ProviderUnavailable` (502) | same |
| HTML, an unexpected status (404 = moved), CSV with another separator or missing columns | `ProviderChanged` (502) naming `flatfile_small.csv` | `test_esm_flatfile_shape` |
| FDSN event text without the expected columns, or HTML | `ProviderChanged` naming `event_small.txt` (healthcheck) | `test_esm_event_shape` |

The open services are never retried. That is within the convention of at most one retry, and
only after a network failure.

## How it was verified

- 2026-10-21: the services were mapped from the web services index, the service and
  `query-options.html` pages, the eventdata WADL and the web client bundle (30 live requests in
  total). The search, healthcheck and filter verification responses were recorded.
- 2026-10-21: the token request (accepted and wrong password) and the eventdata download of
  TK.4615 were recorded. The documented multipart token shape worked as is; the documented
  `location=--` was refused with HTTP 400, and the same request without `location` returned
  the ZIP. One further eventdata request without `processing-type` established the `MP`
  default. The TADAS download of the same station was recorded for the cross check. The live
  smoke test (healthcheck, search, fetch) passed.
- 2026-11-10: download (token flow and eventdata) last verified live.
- 2026-12-01: search verified live.
- 2026-12-04: healthcheck, search and download (token flow and eventdata) verified live with
  `seisgate doctor --live`.

## Re-recording fixtures

Make as few live requests as possible, never in a loop. If ESM refuses (429, 403, 5xx), stop
for at least ten minutes; the script stops on its own. Set `SEISGATE_REAL_FIXTURES_DIR` to the
private folder first; every recorder writes there.

1. See what broke, offline first: `python -m pytest tests/providers -k esm`, then once live:
   `python -m pytest -m live -k esm` (healthcheck and search; fetch needs credentials).
2. Re-record the search fixtures (2 requests) and the healthcheck fixture (1 request):

   ```
   python -m tools.record_esm_fixtures search
   python -m tools.record_esm_fixtures health
   ```

3. Only if the filter behaviour itself is in doubt, re-run the verification queries
   (3 requests): `python -m tools.record_esm_fixtures verify`.
4. Run `python -m pytest tests/real -k esm` with `SEISGATE_REAL_FIXTURES_DIR` set; the failing test
   names what changed. Regenerate the synthetic fixtures
   (`python -m tools.make_esm_synthetic_fixtures`) and run `python -m pytest tests/providers -k esm`
   without the variable. Fix only `src/seisgate/providers/esm/`, update this document, and set
   `last_verified` in `src/seisgate/providers/esm/manifest.yaml`.
5. Token and eventdata fixtures need an ESM account, read from `SEISGATE_ESM_EMAIL` and
   `SEISGATE_ESM_PASSWORD` (see "Credential handling when recording"):

   ```
   python -m tools.record_esm_fixtures token                  # token_ok.txt, 1 request
   python -m tools.record_esm_fixtures token --bad-password   # token_bad_password.json, 1 request
   python -m tools.record_esm_fixtures record                 # record_one.zip, 2 requests
   ```

   The recorder redacts the saved token; check it, and never commit a real token or the account
   e-mail.
6. If the service paths change, start again from https://esm-db.eu/webservices/, which links
   every `/esmws/<service>/1/` page and its `query-options.html`.
