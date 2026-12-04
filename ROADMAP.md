# seisgate roadmap

## Status

seisgate 0.1.0, the first public release, was tagged and released on 2026-12-04. Done: the TADAS
and ESM live adapters, the PEER NGA-West2 import provider, the processing core (units, baseline,
filter, resample, integration, intensity measures, response spectra, export), TBDY 2018
selection and amplitude scaling, the hardened HTTP API and CLI, and the nightly provider health
check. Next: CESMD, GeoNet and K-NET adapters, an event catalogue endpoint and a PyPI release
(see Later). ESM was verified live on 2026-12-04. The AFAD TADAS service has been unreachable
since 2026-11-13 (a provider outage, last checked 2026-12-04); seisgate reports it as broken
until AFAD is back.

This file records the history of the work phase by phase; [CHANGELOG.md](CHANGELOG.md) lists
the user facing changes per release.

## P0 Skeleton and contracts
- [x] P0.1 Plan files (ROADMAP.md, CLAUDE.md, docs/references.md)
- [x] P0.2 Package skeleton, pyproject, tooling, CI workflow
- [x] P0.3 Canonical Record model and error model
- [x] P0.4 Provider adapter contract (base class, manifest schema, registry)
- [x] P0.5 Test infrastructure (fixture recorder, offline and live modes)
- [x] P0.6 FastAPI app with /health and /providers
- [x] P0.7 CLI skeleton (seisgate providers, seisgate --version)
- [x] P0.8 Example provider "dummy" proving the full contract end to end

## P1 TADAS adapter
- [x] P1.0 Roadmap extended, docs/providers/tadas.md created
- [x] P1.1 Discovery: guest session flow, search endpoint, record download endpoint documented with recorded fixtures
- [x] P1.2 Manifest and parse() for the TADAS record file format, fixture based tests
- [x] P1.3 search(): SearchQuery to TADAS parameter mapping, result normalization
- [x] P1.4 fetch(): record download, unit handling, three components, metadata
- [x] P1.5 Error mapping: guest session failure, rate limit, not found, changed response shape
- [x] P1.6 Live smoke test, healthcheck(), /providers shows tadas, docs complete
## P2 ESM adapter
- [x] P2.0 P1 housekeeping (guest password single source and env override), roadmap extended, docs/providers/esm.md outline
- [x] P2.1 Discovery: open ESM web services (event, station, event-ids) and the eventdata token flow documented, fixtures recorded for the open services
- [x] P2.2 Manifest (auth user_credentials) and parse() for DYNA 1.2 ASCII, fixture based tests
- [x] P2.3 search(): SearchQuery to ESM event and station service mapping, result normalization
- [x] P2.4 Error mapping and shape tests for the open services
- [x] P2.5 fetch() skeleton: token generation and eventdata call implemented against the documented flow, marked unverified, live test skipped until credentials exist
## P2b ESM download verified
- [x] P2b.0 Roadmap extended, credential rule documented in docs/providers/esm.md
- [x] P2b.1 Token flow verified live: generate-signed-message request shape, response shape, wrong password response, all recorded with the token redacted
- [x] P2b.2 eventdata verified live: accepted request shape, ZIP contents and file names, record_one fixture recorded
- [x] P2b.3 Synthetic fixtures replaced (dyna_synthetic.asc, token_synthetic.txt, record_synthetic.zip), parser and tests re-pointed to real data
- [x] P2b.4 Doc contradictions resolved by live behaviour (processing type default, quality values, location and channel codes)
- [x] P2b.5 UNVERIFIED banners and the PENDING live entry removed, fetch live test passes, cross check against TADAS for one shared station
## P3 PEER NGA-West2 import provider
- [x] P3.0 Roadmap, docs/providers/peer.md outline, credential rule
- [x] P3.1 Discovery: live sign-in is behind Cloudflare Turnstile; scripted login ruled out (docs/providers/peer.md)
- [x] P3.2 Provider kind "import" in the manifest schema, registry and /providers; peer manifest (auth none, operations: import only)
- [x] P3.3 PEER ZIP parser: _SearchResults.csv metadata plus AT2 (and VT2, DT2 when present) into Records; layout learned from the real download, synthetic fixture in the repo
- [x] P3.4 AT2 writer verified byte for byte against a real PEER AT2; export fixed where it differs
- [x] P3.5 API: POST /import/peer (ZIP upload) returning Records; /process and /select accept imported records; CLI seisgate import peer
- [x] P3.6 Docs: user guide for the import flow, PEER limits and terms, doctor and nightly health treat import providers as not live checked
## P4 Processing
### P4a core
- [x] P4.0 Roadmap extended, docs/processing.md outline, ProcessingStep model and provider provenance from TADAS and ESM headers
- [x] P4.1 Units: conversion between g, m/s2, cm/s2 (gal) and the velocity and displacement units, with tests
- [x] P4.2 Baseline: mean removal, linear detrend, polynomial detrend, with the double processing guard
- [x] P4.3 Filter: zero phase Butterworth lowpass, highpass, bandpass, with taper and the double processing guard
- [x] P4.4 Resample: rational resampling with anti alias filter, provenance, and the TADAS vs ESM 4615 dt xfail turned into a passing test after resampling
- [x] P4.5 Integration and peak values: velocity, displacement, PGA, PGV, PGD per component
- [x] P4.6 Export: PEER AT2, CSV, JSON, round trip tests
- [x] P4.7 CLI: seisgate process (file in, operations, file out), docs/processing.md complete
### P4b spectra, intensity measures, API
- [x] P4.8 Response spectrum (Newmark beta, 5 percent default, configurable damping and period grid, PSA, PSV, SD)
- [x] P4.9 Arias intensity, significant duration (5-75, 5-95), CAV
- [x] P4.10 API routes: POST /process/{provider}/{record_id} and POST /process (uploaded record), operations list in the body, provenance in the response
- [x] P4.11 Cross check of response spectra against a reference implementation on the 4615 record
## P5 Selection and scaling
- [x] P5.0 tools/ mypy clean, roadmap extended, docs/selection.md outline
- [x] P5.1 Target spectra: TBDY 2018 horizontal and vertical elastic design spectra from SDS and SD1 (or Ss, S1 and site class via Tables 2.1 and 2.2), and a user defined spectrum from period and ordinate pairs
- [x] P5.2 Scaling: amplitude scale factor for a single record and for a two component set over a period range, no spectral matching
- [x] P5.3 Compliance check: TBDY 2018 Section 2.5 rules for 2D (single component) and 3D (SRSS of two components) sets
- [x] P5.4 Selection: metadata prefilter, bounded fetch, spectrum based ranking and set assembly under constraints
- [x] P5.5 API routes: POST /target-spectrum, POST /scale, POST /select; CLI: seisgate select
- [x] P5.6 Verification: hand computed TBDY ordinates, synthetic selection, one real selection on TADAS Kahramanmaraş records within the guest limit
## P6 API hardening
- [x] P6.0 Roadmap extended, docs/api.md outline
- [x] P6.1 Error dictionary: one table of every error code, HTTP status, JSON shape, cause and user action, generated from the exception hierarchy and tested against it
- [x] P6.2 Rate limit and refusal passthrough proven end to end with recorded refusal fixtures (TADAS Result 106, ESM 403, synthetic 429 with Retry-After)
- [x] P6.3 ESM token passthrough: X-Provider-Token accepted for ESM fetch, credentials and token mutually exclusive, no token generation when a token is given
- [x] P6.4 OpenAPI: every route has summary, description, examples, response models and error responses; tags per area; /docs renders; schema exported to docs/openapi.json and kept in sync by a test
- [x] P6.5 Guards: request body size, upload size, operation count, period grid size, selection fetch budget cap, per request timeout to providers; all documented
- [x] P6.6 Docker: Dockerfile, compose file, health check, non root user, image size recorded; `docker run` serves /health (files checked statically by tests/test_container_files.py; built and probed in CI since P7.5)
- [x] P6.7 Performance baseline: timings for fetch, process, spectrum, select on the 4615 record and the P5 selection fixture, recorded in docs/performance.md; spectrum sub stepping made period adaptive if it halves the time without changing the pyrotd agreement
- [x] P6.8 docs/api.md complete, README rewritten for users, CLAUDE.md updated
## P7 Provider health
- [x] P7.0 Roadmap extended, docs/runbook-provider-change.md outline
- [x] P7.1 ProviderStatus model and status file format; `seisgate doctor` runs healthcheck and live smoke per provider and writes status/providers.json
- [x] P7.2 /providers and /providers/{name} report status from the status file when present (ok, degraded, broken, unknown, last_checked, last_ok, failing_check, detecting_fixture)
- [x] P7.3 Nightly GitHub Actions workflow: live smoke per provider, status file published to the provider-status branch, workflow summary table
- [x] P7.4 Breakage handling: on failure the workflow opens or updates one GitHub issue per provider with the failing check, the error code and message, and the fixture to re-record; closes it when the provider is ok again
- [x] P7.5 CI Docker build on push to main: image built, /health probed in the container, image size written to the workflow summary and to docs/performance.md on a scheduled run (size in the workflow summary only: committing it to main from CI was declined, see docs/performance.md)
- [x] P7.6 Runbook complete: how to read a breakage issue, re-record fixtures, update the manifest, run contract tests, bump last_verified; one rehearsal of the runbook on TADAS documented (worked example)
## P8 Public release
- [x] P8.0 Roadmap extended
- [x] P8.1 Audit: live provider state, TADAS failure diagnosis (2026-12-01: TLS completes, then the connection is reset before any HTTP answer), history and secret scan, fixture data inventory and provider terms, release file gaps (report only, no fixes)
- [x] P8.2 TADAS: provider outage confirmed in a browser on 2026-12-01, no adapter change; waiting for AFAD
- [x] P8.3a Private real-fixture folder and loader, recorders write real responses outside the repo
- [x] P8.3b TADAS fixtures synthetic (records, search responses, guest login with map keys removed)
- [x] P8.3c ESM fixtures synthetic (record ZIP, flatfile and event responses, token sample)
- [x] P8.3d Derived fixtures regenerated from synthetic data (pyrotd golden, selection replay, cross check)
- [x] P8.3e Attribution notice, docs and policy text
- [x] P8.3f No real provider values in source examples, OpenAPI export or breakage messages
- [x] P8.3g Response spectrum accuracy: exact piecewise linear method as default, verified over a set of motions, no seed selection
- [x] P8.4 Fresh public history: the project moved to a new repository with a single initial commit; the previous repository is kept private as an archive
- [x] P8.5a Community files (CONTRIBUTING, SECURITY, CODE_OF_CONDUCT, issue and pull request templates, CITATION.cff)
- [x] P8.5c Package metadata and CHANGELOG
- [x] P8.5d Public-reader cleanup of README, docs, ROADMAP and CLAUDE.md; Turkish README
- [x] P8.5e Adapter comment lines with real identifiers; workflow action versions
- [x] P8.5b Brand assets: logo (SVG), wordmark lockups, favicon, social preview, README header, organized under assets/brand
- [x] P8.6 All providers re-verified live where reachable (2026-12-04): ESM ok (healthcheck, search and fetch), TADAS still unreachable (provider outage since 2026-11-13)
- [x] P8.7 Tag v0.1.0 and GitHub release; repository made public by the maintainer

## Later
- [ ] CESMD adapter
- [ ] GeoNet adapter
- [ ] K-NET adapter
- [ ] Event catalogue endpoint
- [ ] PyPI release
