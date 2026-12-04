# Changelog

All notable changes to seisgate are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this
project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html). Before 1.0 the
API, the CLI and the record model may change between minor versions; error `code` values are
the stable contract.

## [Unreleased]

## [0.1.0] - 2026-12-04

First public release.

### Providers

- Search and download AFAD TADAS strong motion records (Türkiye) through AFAD's public guest
  access, with no account: search by time window, magnitude and epicentral distance, download
  three component records in physical units with their metadata.
- Search the ESM (Engineering Strong Motion database) flatfile without an account, by time,
  magnitude, distance, Vs30, station, event or event box, and download DYNA 1.2 records with
  your own ESM account or ESM token.
- Import PEER NGA-West2 time series ZIPs that you downloaded with your own PEER account
  (`seisgate import peer`, `POST /import/peer`). seisgate never contacts PEER; imported records
  work like any other in processing, spectra and selection.
- One canonical record model for every provider, with the provider's own processing (baseline,
  filter, corners) recorded as provenance steps.
- Your credentials are sent with each request and used for that request only; nothing is
  stored, and provider rate limits and refusals reach you unchanged.

### Processing

- Unit conversion between g, m/s², cm/s² (gal) and the velocity and displacement units; nothing
  converts implicitly.
- Baseline correction (mean, linear, polynomial), zero phase Butterworth filtering (lowpass,
  highpass, bandpass, with taper), rational resampling and integration to velocity and
  displacement.
- Peak values (PGA, PGV, PGD), Arias intensity, significant durations (5-75 and 5-95 percent)
  and CAV.
- Elastic response spectra (PSA, PSV, SD) with configurable damping and period grid, computed
  by the exact piecewise linear method by default (Newmark beta available), verified against
  pyrotd over a fixed set of motions.
- Export to PEER AT2, CSV and JSON; the JSON export carries the full provenance.
- Every operation appends a provenance step; a guard refuses to baseline correct or filter a
  record the provider already processed that way unless you force it.

### Selection and scaling

- TBDY 2018 horizontal and vertical elastic design spectra from SDS and SD1, or from SS, S1 and
  the site class (Tables 2.1 and 2.2), or a spectrum you supply.
- Amplitude scale factors for single records and two component sets over a period range.
- Compliance check against the TBDY 2018 Section 2.5 rules for 2D and 3D sets.
- Record selection: metadata prefilter, bounded fetching within each provider's documented
  limit, spectrum based ranking and set assembly; a partial result is reported as an
  insufficient set. Imported PEER records can join the pool.

### API and CLI

- FastAPI HTTP API: `/health`, `/providers`, `/search/{provider}`,
  `/records/{provider}/{record_id}`, `/process`, `/import/{provider}`, `/target-spectrum`,
  `/scale` and `/select`, with an OpenAPI schema and interactive docs at `/docs`.
- An error dictionary: every error has a stable `code`, an HTTP status, a message and the action
  to take; `Retry-After` from a provider is passed through.
- Request guards for body and upload sizes, unpacked archive size, operations, periods,
  damping, fetch budgets and the provider timeout, each configurable through `SEISGATE_*`
  environment variables.
- `seisgate` CLI: `providers`, `api`, `process`, `import`, `target-spectrum`, `select` and
  `doctor`.
- Docker image (multi stage, non root, health check) and a compose file.

### Provider health

- `seisgate doctor` runs a healthcheck and, with `--live`, one smoke search and one smoke fetch
  per provider, writes a status file and reports each provider as ok, degraded, broken or
  unknown.
- `/providers` shows that status when you point `SEISGATE_PROVIDER_STATUS_FILE` at a status
  file.
- A nightly GitHub Actions check publishes the status on the `provider-status` branch and opens,
  updates and closes one issue per broken provider, linked to the repair runbook.

### Known limitations

- The AFAD TADAS service has been unreachable since 13 November 2026 (a provider outage,
  confirmed from a browser on 1 December 2026; last checked 4 December 2026). seisgate reports TADAS as broken through
  `seisgate doctor` and `/providers` until AFAD's service is back.
- PEER NGA-West2 is import only: its sign-in is behind a CAPTCHA, so you download the ZIP
  yourself.
- Selection uses amplitude scaling only: no spectral matching, no wavelet adjustment, no
  artificial records.
- Request sizes, operation counts, period grids and fetch budgets are bounded by the guards and
  limits documented in [docs/api.md](docs/api.md#guards-and-limits).

[Unreleased]: https://github.com/ogunc/seisgate/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/ogunc/seisgate/releases/tag/v0.1.0
