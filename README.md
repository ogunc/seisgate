<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/brand/readme-header-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/brand/readme-header-light.svg">
    <img alt="seisgate" src="assets/brand/readme-header-light.svg" width="800">
  </picture>
</h1>

<p align="center">
  <a href="https://github.com/ogunc/seisgate/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/ogunc/seisgate/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-blue.svg"></a>
  <img alt="Python 3.11 | 3.12" src="https://img.shields.io/badge/python-3.11%20%7C%203.12-blue.svg">
</p>

<p align="center"><b>English</b> · <a href="README.tr.md">Türkçe</a></p>

**Project status:** 0.1.0, the first public release. The API, the CLI and the record model may
still change before 1.0; error `code` values are the stable contract. See
[CHANGELOG.md](CHANGELOG.md).

seisgate is an open source Python API and CLI for strong motion earthquake records. It
retrieves records from official providers on your parameters, normalizes them into one
canonical record model with provenance, and processes them:

- units, baseline correction, Butterworth filtering, resampling and integration;
- peak values, Arias intensity, significant durations and CAV;
- elastic response spectra;
- TBDY 2018 record selection and amplitude scaling;
- export to PEER AT2, CSV and JSON.

**A free API, not free data.** Where a provider needs an account, you send **your own**
credentials with each request. They are used for that request only and never stored. Provider
rate limits and refusals are passed through unchanged, never retried or worked around. seisgate
keeps no copies of record files.

What seisgate is not:

- not a data mirror or a cache;
- not a hazard service: you supply the design spectrum parameters;
- not a spectral matching tool: amplitude scaling only, no wavelet adjustment, no artificial
  records;
- not a way around a provider's access rules.

## Providers

| Provider | Kind | What | Auth | Limits | Manifest last verified |
|----------|------|------|------|--------|------------------------|
| AFAD TADAS (`tadas`) | live | Turkish strong motion network; search and download (asc2) | none (AFAD's public guest login) | guest: at most 10 records per download request; no published rate figures | 2026-10-21 |
| ESM (`esm`) | live | Engineering Strong Motion database (ORFEUS / INGV); search (flatfile) and download (eventdata, DYNA 1.2) | search open; download needs your ESM account or your ESM token | eventdata: at most 1000 data per request; no published rate limits | 2026-12-04 |
| PEER NGA-West2 (`peer`) | import | you download the time series ZIP from PEER in your browser; seisgate imports it (`POST /import/peer`, `seisgate import peer`) | none in seisgate (your PEER account stays with you) | PEER's: about 200 records per two weeks, 400 per month | 2026-10-22 |

**Status (December 2026):** the AFAD TADAS service has been unreachable since 13 November 2026,
a provider outage (confirmed from a browser on 1 December 2026; last checked 4 December 2026).
seisgate reports TADAS as broken through `seisgate doctor` and `GET /providers` until AFAD's
service is back. ESM search and download were verified live on 4 December 2026.

A live provider is searched and fetched by seisgate. An import provider is not contacted at
all: PEER's sign-in requires a Cloudflare CAPTCHA, which seisgate does not work around, so you
download the ZIP yourself and import it; the records then work like any other (processing,
spectra, selection). See [docs/providers/peer.md](docs/providers/peer.md). CESMD, GeoNet and
K-NET come later (see [ROADMAP.md](ROADMAP.md)). `GET /providers` and `seisgate providers` show
the live list.

## Install

From a clone (Python 3.11 or newer; seisgate is not on PyPI yet):

```bash
git clone https://github.com/ogunc/seisgate.git
cd seisgate
python -m pip install .                # or: python -m pip install -e ".[dev]" for development
```

With Docker:

```bash
docker build -t seisgate .
docker run --rm -p 8000:8000 seisgate
curl http://localhost:8000/health
```

## Quick start

```bash
seisgate providers                     # registered providers, auth, limits
seisgate api                           # HTTP API on http://127.0.0.1:8000 (docs at /docs)
```

**First request: an ESM search**, which needs no account. Records of the Mw 7.7 Pazarcık
earthquake of 6 February 2023 within 25 km:

```bash
curl "http://localhost:8000/search/esm?start_time=2023-02-06T01:00:00Z&end_time=2023-02-06T02:00:00Z&min_magnitude=7.5&max_distance_km=25"
```

Each entry of `records` has a `provider_record_id`. Downloading an ESM record needs **your own** ESM account (or
your ESM token, `X-Provider-Token`), sent with that request only:

```bash
curl -H "X-Provider-Username: <your ESM e-mail>" -H "X-Provider-Password: <your password>" \
     "http://localhost:8000/records/esm/<provider_record_id from the search>"
```

Processing, spectra and selection from the CLI:

```bash
seisgate target-spectrum --ss 1.0 --s1 0.3 --site-class ZC
seisgate process record.json --op units:to=g --op filter:bandpass,0.1,25 --force \
    --out record.AT2 --format at2
seisgate import peer my_peer_download.zip --out records/
```

**TADAS, when the AFAD service is up** (no account; AFAD's public guest access):

```bash
curl "http://localhost:8000/search/tadas?start_time=2023-02-06T01:00:00Z&end_time=2023-02-06T02:00:00Z&min_magnitude=7.5"
curl "http://localhost:8000/records/tadas/<provider_record_id from the search>"
```

More examples, every route and the error dictionary: [docs/api.md](docs/api.md).

## Data and attribution

seisgate redistributes no provider data, and the test fixtures in this repository are synthetic.
Records you retrieve through seisgate belong to their providers: cite AFAD, ESM or PEER when you
use them, and follow each provider's terms. The citations are in [ATTRIBUTION.md](ATTRIBUTION.md).
To cite seisgate itself, see [CITATION.cff](CITATION.cff).

## Provider status

Providers change their services without notice, so seisgate checks them every night. A GitHub
Actions workflow (`.github/workflows/provider-health.yml`, 03:17 UTC) runs
`seisgate doctor --live`: one healthcheck, one small search and one fetch per live provider. It
publishes the result as `providers.json` on the repository's `provider-status` branch, and opens
one issue per broken provider (labels `provider-health` and `provider:<name>`), comments on it
while the provider stays broken and closes it when the provider is ok again. Point
`SEISGATE_PROVIDER_STATUS_FILE` at a copy of that file and `GET /providers` shows each
provider's state (ok, degraded, broken, unknown). You can also run `seisgate doctor` yourself.
Repair steps: [docs/runbook-provider-change.md](docs/runbook-provider-change.md).

## Documentation

- [docs/api.md](docs/api.md): routes, authentication model, error dictionary, guards and
  limits, Docker, curl examples. The OpenAPI schema is at [docs/openapi.json](docs/openapi.json)
  and at `/docs` on a running server.
- [docs/processing.md](docs/processing.md): processing operations, provenance and verification.
- [docs/selection.md](docs/selection.md): TBDY 2018 target spectra, scaling, compliance rules
  and selection.
- [docs/providers/](docs/providers): one document per provider, covering request flow, field
  mapping, limits and how to re-record its fixtures.
- [docs/performance.md](docs/performance.md): timing baseline.

## Contributing

Contributions are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md) for setup, tests and the rules
(no credential storage, no bypassing provider limits, no provider data in the repository, one
provider folder per change). [CLAUDE.md](CLAUDE.md) is the detailed guide for human contributors
and AI coding agents. Please follow the [Code of Conduct](CODE_OF_CONDUCT.md), and report
security problems privately as described in [SECURITY.md](SECURITY.md).

- **One folder per provider.** Each provider lives in `src/seisgate/providers/<name>/`
  (manifest, adapter, parser). When a provider changes its website or service, only that folder
  should need to change.
- **Fixtures detect breakage.** The provider's fixtures in `tests/fixtures/<name>/` (the layout of
  real responses, invented values) make a failing test name the change.
- **Checks before a commit:** `make lint` (ruff, mypy) and `make test` (offline). Live tests
  (`-m live`) call real providers and are never part of CI.

Maintainers setting up the nightly check: the workflow creates its labels when it first needs
them, and the ESM checks need the repository secrets `SEISGATE_ESM_EMAIL` and
`SEISGATE_ESM_PASSWORD` (an ESM account); without them the ESM fetch is reported as degraded and
opens no issue.

## License

MIT, see [LICENSE](LICENSE).
