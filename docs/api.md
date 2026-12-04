# seisgate API

How to run, call and read the seisgate HTTP API. The OpenAPI schema ([openapi.json](openapi.json),
`/docs`, `/redoc`) is the reference for every field; this guide explains the model around it.

## Base URL and versioning

- **Base URL.** There is no hosted instance: you run seisgate yourself (`seisgate api`, or
  Docker) and call `http://<host>:8000`. Routes have no prefix (`/health`, `/search/tadas`,
  ...).
- **Version.** `GET /health` and the OpenAPI `info.version` report the seisgate version
  (currently 0.1.0).
- **Stability before 1.0.** Routes and fields may still change between minor versions. Changes
  are listed in [CHANGELOG.md](../CHANGELOG.md) and visible in the exported [openapi.json](openapi.json), which a
  test keeps in sync with the code.
- **Error codes** (the `code` field) are the stable contract for programs. Class names and
  messages may be reworded.
- **Formats.** JSON with UTF-8; times in ISO 8601, UTC. Sample units are always explicit
  (`units` per component); seisgate never converts implicitly.

## Authentication model (per request credentials, nothing stored)

seisgate offers a free API, not free data. Where a provider needs an account, you send **your
own** with each request, and seisgate passes it to the provider for that request only.

| Header | Used for |
|--------|----------|
| `X-Provider-Username`, `X-Provider-Password` | the provider account (ESM: e-mail and password) |
| `X-Provider-Token` | a token the provider issued to you (ESM: the clearsign token, base64 encoded) |

- **Nothing is stored.** Credentials live only in the memory of the request that carries them.
  They are never written to disk, logs or URLs, and `Credentials` masks them in every
  representation.
- **One form at a time.** A provider whose manifest says `user_credentials_or_token` (ESM)
  takes either the account or the token, never both: both gives 400 `unsupported_parameter`.
- **Which operations need it.** `GET /providers` shows each provider's `auth` and
  `auth_required_for`. TADAS uses AFAD's public guest access (no user credentials). ESM search
  is open; ESM downloads need the account or token. PEER is an import provider: seisgate takes
  no PEER credentials and never contacts PEER (Import).
- **Refusals pass through.** Wrong credentials, expired tokens and rate limits come back
  unchanged (Error dictionary, Passthrough guarantee).

## Providers and their limits

`GET /providers` is the live source; it also gives each provider's `last_verified` date. In
version 0.1.0:

| Provider | Search | Fetch | Auth | Documented limits | Selection fetch limit |
|----------|--------|-------|------|-------------------|-----------------------|
| `peer` (PEER NGA-West2, kind import) | none: you search on PEER's site | none: you download the time series ZIP and import it (`POST /import/peer`) | none in seisgate | PEER's own: about 200 records per two weeks, 400 per month; university or corporate e-mail; yearly account | none (imported records are never fetched) |
| `tadas` (AFAD TADAS) | time window, magnitude, epicentral distance | asc2 ZIP, one record per request | none: AFAD's public guest login, one per call | guest: at most 10 records per download request; no published rate figures; no server side paging | 10 |
| `esm` (Engineering Strong Motion database) | flatfile service: time, magnitude, distance, Vs30, station, event, event box | eventdata ZIP of DYNA 1.2 files | open search; fetch needs your ESM account or your token | eventdata: at most 1000 data per request; no published rate limits | 10 (seisgate default; ESM documents none) |
| `dummy` | synthetic example provider used by tests | | none | | 10 (default) |

What these rules mean for you:

- seisgate never works around a provider's limits. There is no record cache, no retries after
  refusals and no rotating identities.
- Refusals reach you unchanged (Passthrough guarantee).
- Selection never fetches more than a provider's limit in one request.

Details per provider: [providers/tadas.md](providers/tadas.md),
[providers/esm.md](providers/esm.md), [providers/peer.md](providers/peer.md).

`GET /providers` also gives each provider's `kind` (`live` or `import`) and `operations`
(`search` and `fetch`, or `import`).

### Provider status

`GET /providers` and `GET /providers/{name}` report each provider's `status` (`ok`, `degraded`,
`broken`, `unknown`) and, under `health`, the last `seisgate doctor` result: `last_checked`,
`last_ok`, the `checks` (healthcheck, search, fetch with duration, error code and message),
`failing_check` and `detecting_fixture` (the fixture to re-record when the provider changed).
The route itself never calls a provider. An import provider has only the healthcheck, which
makes no request; its entry says `kind: import` and carries the note "import provider, no live
endpoint; not live checked".

- **Source.** The status file named by `SEISGATE_PROVIDER_STATUS_FILE` (default
  `status/providers.json`, relative to the working directory). It is read at request time and
  reused for `SEISGATE_PROVIDER_STATUS_CACHE_S` seconds (default 60), so an updated file shows
  without a restart.
- **Missing file or no entry:** `status: unknown`, `health: null`. **Malformed file:** logged
  as a warning and treated as missing. **Stale file:** served as it is; `last_checked` tells
  how old it is.
- **Producing the file.** Either run `seisgate doctor --live` yourself (a cron job or a
  sidecar container sharing the file; it makes one healthcheck, one search and one fetch per
  provider), or download `providers.json` from the `provider-status` branch of the seisgate
  GitHub repository, where the nightly check publishes it, on a schedule of your choice.
  seisgate does neither on its own.

State rules (`seisgate.models.status.classify`):

| State | When |
|-------|------|
| `ok` | every check passed |
| `degraded` | the healthcheck passed and every failing check is a refusal seisgate passes through: `provider_rate_limited`, `provider_auth_required` (no credentials in the checking environment), `provider_unavailable` |
| `broken` | the healthcheck failed, or a check failed with anything else (`provider_changed`, a record error, an unexpected exception) |
| `unknown` | never checked |

What to do about a broken provider: [runbook-provider-change.md](runbook-provider-change.md).

## Routes by area

The full, machine readable description is the OpenAPI schema: served at `/openapi.json`,
rendered at `/docs` (Swagger UI) and `/redoc`, and exported to
[docs/openapi.json](openapi.json) by `python -m tools.export_openapi`. A test fails when the
export is out of date. Every operation has a summary, a description, request and response
examples, and its error responses listing the dictionary codes it can return.

| Tag | Route | What it does | Credentials | Provider requests |
|-----|-------|--------------|-------------|-------------------|
| system | `GET /health` | service health and version | - | none |
| providers | `GET /providers`, `GET /providers/{name}` | auth model, supported search fields, documented limits, fetch limit, last verified | - | none |
| search | `GET /search/{provider}` | SearchQuery fields as query parameters; unsupported fields refused with 400 | where `auth_required_for` has search | 1 search (TADAS: plus its guest login) |
| records | `GET /records/{provider}/{record_id}` | one record as a canonical Record with provenance | where `auth_required_for` has fetch (ESM) | 1 download (TADAS: plus guest login; ESM: plus token generation unless a token is sent) |
| process | `POST /process/{provider}/{record_id}` | fetch, run operations, return JSON outputs or AT2/CSV files | as for records | as for records |
| process | `POST /process` | the same for an uploaded Record JSON or AT2 file (JSON or multipart), or one record of a PEER ZIP (multipart, `record_id`) | - | none |
| import | `POST /import/{provider}` | an archive you downloaded from an import provider (PEER time series ZIP) as canonical Records, with warnings | - | none |
| selection | `POST /target-spectrum` | TBDY 2018 horizontal and vertical design spectra, or a user spectrum, in g | - | none |
| selection | `POST /scale` | amplitude scale factor (2D or 3D SRSS) and optionally the scaled record | for a provider record | 0 or 1 download |
| selection | `POST /select` | bounded TBDY 2018 selection; optional AT2 ZIP with manifest.json; as multipart also `uploaded_records` (PEER ZIPs) | per provider | 1 search per provider plus at most the fetch budget (never above the provider's fetch_limit); none for uploaded records |

## Import

`POST /import/{provider}` turns an archive you downloaded from an import provider into
canonical Records. Today the only import provider is `peer` (PEER NGA-West2): sign in at
ngawest2.berkeley.edu in your browser, search, download the time series ZIP, and send it
unchanged. seisgate never signs in to PEER, never downloads from it and takes no PEER
credentials; PEER's download limits apply to your own account
([providers/peer.md](providers/peer.md)).

- **Request.** The ZIP as the body (`content-type: application/zip` or
  `application/octet-stream`), or multipart with a `file` part. At most `max_upload_bytes`
  (413) and at most `max_import_uncompressed_bytes` unpacked (400 `limit_exceeded`).
- **Response.** `{records, count, warnings}`. Each Record has the three acceleration components
  in g (`original_channel` is PEER's component label), PEER's velocity and displacement as
  `provider_series` (cm/s, cm; dropped by any processing operation), the metadata of
  `_SearchResults.csv` (RSN as `provider_record_id`, earthquake name as `event_id`, magnitude,
  station name, Vs30, Rjb, Rrup; mechanism, year, event date and lowest usable frequency in
  `raw`) and two provider steps, `baseline` and `filter` (processed by PEER). `warnings` lists
  records of `_SearchResults.csv` without files and AT2 files without a row.
- **Errors.** 400 `import_invalid` (not a ZIP, no `_SearchResults.csv`, no AT2 files), 502
  `provider_changed` naming `import_small.zip` (PEER changed the layout; runbook), 400
  `unsupported_parameter` for a live provider (`/import/tadas`), 404 `provider_not_found`.

Imported records can be used directly:

- **Process** one record of a ZIP: `POST /process` multipart with `file` (the ZIP), `record_id`
  (the RSN; optional when the ZIP holds one record) and the optional `request` part. The result
  reports provider `upload` with `raw.original_provider: peer`. An unknown RSN is 404
  `record_not_found`.
- **Select** from them: `POST /select` as multipart with a `request` part (the SelectionRequest
  as JSON text; `providers` may be `[]`) and one or more `uploaded_records` parts (PEER ZIPs;
  `uploaded_provider` defaults to `peer`). The records join the candidate pool as provider
  `peer`, with the whole prefilter applied locally and no fetch budget. Compliance, reporting
  and the AT2 download are unchanged. A ZIP of up to a few dozen records is the intended size.
  Naming an import provider in `providers` is refused (400): send its ZIP instead.

Processing operations and outputs are described in [processing.md](processing.md), selection
in [selection.md](selection.md).

## Error dictionary

Every failure, upstream or local, maps to one exception class in
`src/seisgate/models/errors.py`. Each class has a stable `code`, an HTTP status and a
`user_action`. The table below is generated from that module by `tools/gen_error_table.py`;
`tests/test_error_dictionary.py` fails when it is out of date.

<!-- error-dictionary:start (generated by tools/gen_error_table.py) -->
Every error response has this JSON body (and the HTTP status of its row):

```json
{
  "code": "provider_rate_limited",
  "message": "Provider rate limit reached",
  "error": "ProviderRateLimited",
  "provider": "tadas",
  "detail": "tadas rate limit reached",
  "retry_after": 30.0,
  "user_action": "Wait at least retry_after seconds ..."
}
```

`code` is stable and meant for programs; `error` is the exception class name (kept from the first API version); `provider` and `retry_after` are null when they do not apply. `request_invalid` adds `errors`, FastAPI's list of field errors. Provider refusals with a Retry-After also set the `Retry-After` response header.

| Code | HTTP | Exception | Cause | User action |
|------|------|-----------|-------|-------------|
| `internal_error` | 500 | `SeisgateError` | An unexpected failure inside seisgate. | Retry later; if it persists, report the request (without credentials) as a seisgate issue. |
| `request_invalid` | 422 | `RequestInvalid` | The request body or query does not match the route's schema. | Fix the fields listed in `errors` (location, message); see the route in /docs. |
| `route_not_found` | 404 | `RouteNotFound` | No route matches the path. | Check the path against /docs or docs/api.md. |
| `method_not_allowed` | 405 | `MethodNotAllowed` | The route exists but not for this HTTP method. | Use the HTTP method the route lists in /docs. |
| `provider_error` | 502 | `ProviderError` | A failure attributable to a specific provider (base class). | See the detail; try again later or report it if it persists. |
| `provider_auth_required` | 401 | `ProviderAuthRequired` | The provider needs the user's credentials for this operation and none were sent. | Send your own provider account with this request: X-Provider-Username and X-Provider-Password, or X-Provider-Token where the provider accepts one. |
| `provider_auth_failed` | 401 | `ProviderAuthFailed` | The provider refused the supplied credentials or token. | Check your account or token with the provider (a token may have expired); seisgate passes the refusal through unchanged. |
| `provider_rate_limited` | 429 | `ProviderRateLimited` | The provider refused the request because of its rate limit or quota (HTTP 429). | Wait at least retry_after seconds (the Retry-After header) before asking this provider again; seisgate never retries a refusal. |
| `provider_unavailable` | 502 | `ProviderUnavailable` | The provider is unreachable, timed out or answered a server error (5xx). | The provider is down or slow; try again later. |
| `provider_changed` | 502 | `ProviderChanged` | The provider's response no longer matches what the adapter expects. | seisgate's adapter for this provider needs an update; report it with the detail (it names the fixture that detects the change). |
| `record_not_found` | 404 | `RecordNotFound` | The provider has no record with this id. | Check the record id; ids come from the provider's search (GET /search/{provider}). |
| `record_not_downloadable` | 404 | `RecordNotDownloadable` | The provider lists the record (its search returns it) but serves no file for it, e.g. TADAS ExportData answering {"Result": 106}. | The provider does not serve a file for this listed record; choose another record. |
| `unsupported_parameter` | 400 | `UnsupportedParameter` | A query field or option the provider (or seisgate) does not support. | Remove the parameter, or use one listed in GET /providers/{name} (supported_query_fields). |
| `import_invalid` | 400 | `ImportInvalid` | An uploaded archive is not one the import provider can read: not a ZIP, or a ZIP without the provider's index file or record files (e.g. a PEER ZIP without _SearchResults.csv or AT2 files). | Upload the archive exactly as the provider's site delivered it (for PEER: the time series ZIP with _SearchResults.csv and the AT2 files), not repacked or extracted. |
| `provider_not_found` | 404 | `ProviderNotFound` | Unknown provider name (a seisgate level error, not an upstream one). | Use a provider name from GET /providers. |
| `processing_error` | 400 | `ProcessingError` | A processing request that cannot be carried out as asked (wrong units, bad parameters). | Correct the request as the detail explains. |
| `already_processed` | 400 | `AlreadyProcessed` | The provider already applied this operation; repeat it only with force=true. | Drop the operation, or set force=true to apply it a second time on purpose. |
| `payload_too_large` | 413 | `PayloadTooLarge` | A request body or upload above the documented size limit. | Send a smaller body or file (see docs/api.md, Guards and limits). |
| `limit_exceeded` | 400 | `LimitExceeded` | A request beyond a documented guard (operations, periods, damping, fetch budget). | Stay within the limit the detail names (docs/api.md, Guards and limits); split the work into several requests if needed. |
<!-- error-dictionary:end -->

### Passthrough guarantee

A provider's refusal reaches you unchanged, and seisgate never retries one.
`tests/api/test_passthrough.py` proves each case below through the app:

- **Rate limit.** A provider's HTTP 429 on search or fetch becomes `provider_rate_limited`
  (429) naming the provider. Its `Retry-After` comes back both as `retry_after` in the body and
  as the `Retry-After` header (30 in the tests). The refused upstream request is made exactly
  once, for TADAS and ESM, on search and on fetch.
- **Wrong credentials.** ESM's answer to a wrong password (HTTP 403, "ERROR: unauthorized",
  recorded in P2b) becomes `provider_auth_failed` (401) with ESM's message. There is one
  upstream request, no download is attempted, and the password appears in no response.
- **Listed but not downloadable.** TADAS's `{"Result": 106}` for a record its search lists
  becomes `record_not_downloadable` (404). That is one download request, on `/records` and
  `/process` alike.
- **Server error.** A provider 5xx becomes `provider_unavailable` (502) after exactly one
  request: an HTTP answer is never retried.
- **Network failure.** A connection error or timeout also becomes `provider_unavailable`. The
  project convention allows one retry after a network level failure; seisgate currently makes
  none.

## Guards and limits

The limits live in one settings module, `src/seisgate/settings.py`. Each can be overridden by
an environment variable `SEISGATE_<NAME>`, read on every request. A request beyond a limit is
refused before any work or provider request: with 413 `payload_too_large` for sizes and 400
`limit_exceeded` otherwise. The detail names the setting and its variable. Every guard is
tested at its boundary (the limit passes, the limit plus one fails) in
`tests/api/test_guards.py`.

| Guard | Setting / variable | Default | Applies to | Refusal |
|-------|--------------------|---------|------------|---------|
| JSON body size | `max_body_bytes` / `SEISGATE_MAX_BODY_BYTES` | 1 MB (1048576) | every POST except the upload routes | 413 `payload_too_large` |
| upload size | `max_upload_bytes` / `SEISGATE_MAX_UPLOAD_BYTES` | 50 MB (52428800) | `POST /process`, `POST /scale` (uploaded Record JSON, AT2 or PEER ZIP), `POST /import/{provider}`, multipart `POST /select` (uploaded_records) | 413 `payload_too_large` |
| unpacked archive size | `max_import_uncompressed_bytes` / `SEISGATE_MAX_IMPORT_UNCOMPRESSED_BYTES` | 256 MB (268435456) | the members of an imported archive together (PEER ZIP in `/import`, `/process`, `/select`, `seisgate import`), by their declared sizes, which the ZIP reader never exceeds | 400 `limit_exceeded` |
| operations per request | `max_operations` / `SEISGATE_MAX_OPERATIONS` | 20 | `operations` of the process routes | 400 `limit_exceeded` |
| periods per spectrum | `max_periods` / `SEISGATE_MAX_PERIODS` | 1000 | `spectrum.periods`, `POST /target-spectrum` periods | 400 `limit_exceeded` |
| shortest period | `min_period_s` / `SEISGATE_MIN_PERIOD_S` | 0.005 s (T = 0 allowed: PGA) | spectrum periods, the start of scaling and selection period ranges | 400 `limit_exceeded` |
| damping | `max_damping` / `SEISGATE_MAX_DAMPING` | 0.5 | `spectrum.damping` | 400 `limit_exceeded` |
| fetch budget per provider | the provider manifest's `fetch_limit` (TADAS 10; providers without one: 10) | - | `POST /select`, `seisgate select` | 400 `limit_exceeded` (a larger budget is refused, not lowered) |
| fetch budget total | `max_fetch_total` / `SEISGATE_MAX_FETCH_TOTAL` | 50 | the sum of the selection's fetch budgets | 400 `limit_exceeded` |
| provider timeout | `provider_timeout_s` / `SEISGATE_PROVIDER_TIMEOUT_S` | 30 s | connect and read of every provider request | 502 `provider_unavailable` |
| provider status file | `provider_status_file` / `SEISGATE_PROVIDER_STATUS_FILE` | `status/providers.json` | `GET /providers` (see Provider status) | missing or malformed: `unknown` |
| provider status cache | `provider_status_cache_s` / `SEISGATE_PROVIDER_STATUS_CACHE_S` | 60 s | how long the status file is reused | - |
| CORS | `cors_origins` / `SEISGATE_CORS_ORIGINS` | empty: CORS off | comma separated allow list, read when the app starts | browsers refuse other origins |

Notes:

- **Body sizes.** The size limits are enforced by an ASGI middleware. It checks the declared
  `Content-Length`, and also counts the bytes of a body without one (chunked), so neither form
  gets past the limit.
- **CPU time.** Processing time per request is not limited directly. The spectrum guards above
  bound the expensive part (spectra: periods, and the subdivision set by the shortest period).
- **Timeout.** The provider timeout is one value for every provider; adapters no longer set
  their own.

## Running with Docker

Files: `Dockerfile`, `compose.yaml` and `.dockerignore` at the repository root.

- **Build stage** (`python:3.12-slim`): `pip wheel` builds wheels for seisgate and its runtime
  dependencies only. The `dev` extra is not included.
- **Runtime stage** (`python:3.12-slim`): installs only those wheels and runs as the non root
  user `seisgate` (uid 10001).
  - Command: `uvicorn seisgate.api.app:create_app --factory --host 0.0.0.0 --port 8000`.
  - `HEALTHCHECK` asks `/health` every 30 s.
- **No credentials** anywhere in the image or the compose file: callers send their own with
  each request.
- **Settings** are passed as `SEISGATE_*` environment variables. `compose.yaml` lists them as
  commented examples with their defaults.
- **Provider status:** `compose.yaml` mounts `./status` read only at `/status` and points
  `SEISGATE_PROVIDER_STATUS_FILE` at `/status/providers.json`. Keep that file current with a
  scheduled download from the `provider-status` branch or a `seisgate doctor --live` sidecar
  (see Provider status); the image does not fetch it.

```
docker build -t seisgate .
docker run --rm -p 8000:8000 seisgate
curl http://localhost:8000/health        # {"status":"ok","version":"0.1.0"}
curl http://localhost:8000/providers

docker compose up --build                # the same, with compose.yaml
```

**Checks.** `tests/test_container_files.py` pins the requirements statically: two slim
stages, non root user, health check against `/health`, no dev dependencies, no credentials, a
small build context. `.github/workflows/docker.yml` builds the image on every push to main (and
on manual dispatch), runs it, probes `/health` inside the container and `/health` and
`/providers` from the job, writes the image size to the run's step summary and removes the
container. Nothing is pushed: neither the image to a registry nor a commit to main (see
[performance.md, Docker image size](performance.md#docker-image-size)).

## Examples

Every example uses `curl` against a local server (`seisgate api`, or Docker on port 8000).
Replace the credentials with **your own**: seisgate never has an account of its own.

**List providers** (auth model, search fields, limits, last verified):

```
curl -s http://localhost:8000/providers
```

**Search TADAS** (Kahramanmaraş, 6 February 2023, Mw 7.5-8.0, Repi up to 25 km). TADAS is
accessed with AFAD's public guest login, so no credentials are needed:

```
curl -s "http://localhost:8000/search/tadas?start_time=2023-02-06T01:00:00Z&end_time=2023-02-06T02:00:00Z&min_magnitude=7.5&max_magnitude=8.0&max_distance_km=25"
```

**Fetch and process a TADAS record to AT2.** Convert to g, band-pass on purpose a second time
(`force`: AFAD already filtered it), and download a ZIP with one AT2 file per component. The ids
here and below are synthetic (they exist only in the test fixtures); use one from your search. The
provenance is in the `X-Seisgate-Provenance` header:

```
curl -s -D headers.txt -o tadas_9901.zip -X POST \
     -H "Content-Type: application/json" \
     -d '{"operations": ["units:to=g", "filter:bandpass,0.1,25"], "force": true, "outputs": ["at2"]}' \
     http://localhost:8000/process/tadas/20230206013000_9901
```

**ESM fetch with your token** (one upstream request, no token generation). The header holds the
clearsign token, base64 encoded:

```
TOKEN=$(curl -s -X POST -F 'message={"user_email": "<you@example.org>", "user_password": "<password>"}' \
        https://esm-db.eu/esmws/generate-signed-message/1/query | base64 -w0)
curl -s -H "X-Provider-Token: $TOKEN" \
     http://localhost:8000/records/esm/SYN-20230206_0000001.XX.9901..HN.MP
```

Or with the account itself, which seisgate turns into a token for that one request:

```
curl -s -H "X-Provider-Username: <you@example.org>" -H "X-Provider-Password: <password>" \
     http://localhost:8000/records/esm/SYN-20230206_0000001.XX.9901..HN.MP
```

**TBDY 2018 target spectrum** (from SS, S1 and site class; ordinates in g, vertical null beyond
TLD):

```
curl -s -X POST -H "Content-Type: application/json" \
     -d '{"target": {"ss": 1.0, "s1": 0.3, "site_class": "ZC"}, "periods": [0, 0.2, 0.5, 1, 2, 4]}' \
     http://localhost:8000/target-spectrum
```

**Select a TBDY 2018 set from TADAS** (3D, Tp = 1 s, within the guest limit of 10 downloads).
TADAS alone cannot reach 11 records within its limit, so expect `"status": "insufficient set"`
and the factors for what was fetched (docs/selection.md). Add `"download": "at2"` for a ZIP of
the scaled records with `manifest.json`:

```
curl -s -X POST -H "Content-Type: application/json" -d '{
  "target": {"sds": 1.2, "sd1": 0.5}, "analysis": "3D", "tp": 1.0,
  "providers": ["tadas"], "fetch_budget": 10,
  "prefilter": {"start_time": "2023-02-06T00:00:00Z", "end_time": "2023-02-06T23:59:59Z",
                "min_magnitude": 7.0, "max_magnitude": 8.0, "max_distance_km": 60}
}' http://localhost:8000/select
```

**An error, for reference** (a budget above TADAS's documented limit):

```
curl -s -X POST -H "Content-Type: application/json" \
     -d '{"target": {"sds": 1.2, "sd1": 0.5}, "tp": 1.0, "providers": ["tadas"], "fetch_budget": 11}' \
     http://localhost:8000/select
# 400 {"code": "limit_exceeded", "detail": "fetch budget 11 for tadas is above its documented limit 10 ...", ...}
```
