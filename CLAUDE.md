# CLAUDE.md

Guidance for AI coding agents (such as Claude Code) and human contributors working in this repository. It is the detailed companion to CONTRIBUTING.md: the rules, the folder map and the commands every change follows.

## What seisgate is

seisgate is an open source Python API and CLI that retrieves strong motion earthquake records from official providers (AFAD TADAS, ESM, PEER NGA-West2, later CESMD, GeoNet, K-NET) on the user's parameters, normalizes them into one canonical record model, and offers processing (unit conversion, baseline correction, filtering, intensity measures, response spectra, selection and scaling). seisgate offers a free API, not free data: provider credentials are supplied per request by the user and are never stored, provider rate limits and refusals are passed through unchanged, and we never work around a provider's restrictions. The single most important design goal is that when an official provider changes its website or database, only that provider's adapter folder needs to change, and the broken adapter is identified by a failing test within minutes.

## Non-goals (hard rules)

- No credential storage. Credentials arrive per request (headers `X-Provider-Username`, `X-Provider-Password`, `X-Provider-Token` or CLI options), live only for that request, and are never persisted or logged. `Credentials.__repr__` masks values; keep it that way.
- No bypassing provider limits. Rate limits (429 + `Retry-After`), auth refusals and quotas are passed through unchanged as `ProviderRateLimited`, `ProviderAuthFailed`, etc. No retries that hide a refusal, no rotating identities, no scraping around a login wall.
- No record file caching. We do not store or redistribute provider record files. No provider data in the repository, ever: no record file, search or flatfile row, or anything derived from them. Test fixtures are synthetic (real layout, invented values) and exist solely to detect adapter breakage; real responses stay outside the repository in `SEISGATE_REAL_FIXTURES_DIR`.

## Session start: read ROADMAP.md first

1. Read `ROADMAP.md`. It is the single source of truth for progress.
2. Pick the first unticked milestone (or the one the user names).
3. When you finish a milestone, tick its checkbox in `ROADMAP.md` in the same commit as the work.
4. If the layout or commands below change, update this file in the same commit.

## Working loop

- Orient before editing: `ROADMAP.md`, then this file, then the folder you will touch. The layout below is the map: locate first, then read only the files it points to. Pass the same rule into subagent prompts.
- Keep the map current: when a module is added or moved, update the layout section in the same commit.
- Small verified steps: change, run `make lint` and `make test`, then commit. One milestone per commit unless told otherwise.
- Scoped attempts: one task is one milestone or one adapter. After three failed fix attempts on the same problem, stop and report instead of trying a fourth variant.
- Do not self-certify: work is done when the full offline suite and lint pass, not when the changed test passes.
- Stop conditions: tests green, roadmap ticked, `git status` clean. Do not leave servers or background tasks running at the end of a session.
- When stuck on a provider, record a fresh response into the private folder first (see below), regenerate the synthetic fixtures and let the failing test drive the fix.
- Changelog: a user facing change adds a line under Unreleased in `CHANGELOG.md` (today the `0.1.0 - Unreleased` entry; after a release, a new `## [Unreleased]` heading above it). Keep the community files (CONTRIBUTING, SECURITY, templates, CITATION.cff) consistent with the rules here when a rule changes.
- Push policy: push `main` after each committed step (`git push origin main`). Never force push and never rewrite published history without an explicit instruction.

## Binding constraints

- Never commit user credentials, tokens, cookies or provider responses containing personal data (strip them from fixtures). A provider's own public guest value that its official web client sends for every visitor (the TADAS guest password) is not a user credential and may live in the adapter.
- Never add record caching or code that works around provider rate limits or access rules.
- Never commit provider data: the recorders write only to `SEISGATE_REAL_FIXTURES_DIR`, and only generated synthetic fixtures are committed (docs/providers/<name>.md, Fixture policy; ATTRIBUTION.md).
- Never delete, skip or loosen a fixture or contract test to get CI green; fix the adapter or re-record and regenerate the fixture.
- Never edit more than one provider adapter folder in one change.

## Folder layout

```
src/seisgate/
  __init__.py              version string
  models/record.py         Component, Units (alias AccelerationUnits; quantity, si_factor),
                           Quantity, TimeSeries, RecordMetadata, ProcessingStep, StepSource,
                           Record (with processing provenance), SearchQuery, SearchResult
  models/errors.py         SeisgateError hierarchy: each class has HTTP status, stable code,
                           message, user_action; error_classes() feeds the error dictionary
  models/status.py         ProviderState, Check, ProviderStatus, StatusFile; classify() is the
                           one place the ok / degraded / broken / unknown rules live
  doctor.py                smoke checks shared by tests/live and `seisgate doctor` (healthcheck,
                           one search, one fetch), status file read and write
  settings.py              runtime settings (guards, provider timeout, CORS), SEISGATE_* env
  guards.py                request guards against the settings (LimitExceeded)
  providers/__init__.py    registry: discovers providers/*/manifest.yaml, get_provider(), list_providers()
  providers/base.py        Provider ABC, ImportProvider (kind import: import_archive, no search
                           or fetch), Credentials, ProviderHealth, HttpSession (httpx wrapper)
  providers/manifest.py    ProviderManifest pydantic model (loaded from manifest.yaml); kind
                           live | import, operations
  providers/<name>/        one folder per provider: __init__.py, manifest.yaml, adapter.py
                           (module level ADAPTER = <Provider subclass>), optional parser modules
  providers/dummy/         synthetic example provider (manifest synthetic: true), the template
                           to copy for a new adapter
  providers/tadas/         AFAD TADAS (guest login per call): adapter.py, asc.py (record parser)
  providers/esm/           ESM: open flatfile search, token protected eventdata download (both
                           verified live): adapter.py, dyna.py (DYNA 1.2 parser)
  providers/peer/          PEER NGA-West2, import provider (the user downloads the ZIP; seisgate
                           never signs in): adapter.py (import_zip: ZIP to Records, warnings),
                           csvmeta.py (_SearchResults.csv metadata section)
  api/app.py               FastAPI app factory: metadata, exception handlers (error dictionary
                           JSON, Retry-After), body limit middleware, CORS from settings
  api/openapi_docs.py      OpenAPI helpers: ErrorBody, error_responses() by status, tags
  api/deps.py              credential header dependency (X-Provider-Username/Password/Token)
  api/routes/health.py     GET /health
  api/routes/providers.py  GET /providers, GET /providers/{name} (status from the status file,
                           SEISGATE_PROVIDER_STATUS_FILE, cached SEISGATE_PROVIDER_STATUS_CACHE_S)
  api/routes/records.py    GET /search/{provider}, GET /records/{provider}/{record_id}
  api/routes/process.py    POST /process/{provider}/{record_id}, POST /process (uploads, 50 MB;
                           a PEER ZIP with record_id)
  api/routes/imports.py    POST /import/{provider} (import provider archives, e.g. a PEER ZIP)
  api/routes/selection.py  POST /target-spectrum, POST /scale, POST /select (JSON, or multipart
                           with uploaded_records: PEER ZIPs joining the pool without fetch)
  selection/               TBDY 2018 selection and amplitude scaling (docs/selection.md):
                           target.py (design spectra, Tables 2.1/2.2, user spectrum), scaling.py
                           (scale factors, apply_scale), compliance.py (Section 2.5 rules),
                           select.py (prefilter, ranking, bounded fetch, set assembly)
  processing/              numpy/scipy processing core (docs/processing.md): provenance.py
                           (steps, apply, double processing guard), units.py, baseline.py,
                           filter.py, resample.py, integrate.py, peaks.py, spectra.py (exact and Newmark
                           response spectra), intensity.py (Arias, durations, CAV), export.py
                           (AT2, CSV, JSON), pipeline.py (operation strings, run, ProcessRequest
                           and process shared by CLI and API)
  cli.py                   typer CLI (seisgate --version, providers, api, process,
                           target-spectrum, select [--records ZIP], import, doctor)
tests/
  conftest.py              client, fixture_loader, offline_upstream (respx routing), fake_credentials
  support.py               fixture metadata loading, respx route mounting, real_fixture_dir() and
                           needs_real_fixtures (private folder SEISGATE_REAL_FIXTURES_DIR)
  fixtures/<provider>/     synthetic responses in the recorded layout: <name> body + <name>.meta.json
  test_fixture_data.py     what tests/fixtures may hold ("data": synthetic or recorded, exceptions),
                           key and token scan, byte comparison with the private folder
  test_no_real_identifiers.py  real record ids and numbers must not appear in src or openapi.json
  test_synthetic_motion.py the generator behind every synthetic record
  test_markdown_links.py   every relative link and #anchor in the Markdown files resolves
  test_workflows.py        static checks of .github/workflows (triggers, permissions, action pins)
  fixtures/processing/     goldens from reference implementations (pyrotd PSA of the
                           spectrum verification set)
  fixtures/selection/      a synthetic TADAS selection: SearchResult and SelectionResult
  selection/               target spectra, scaling, compliance, selection (fake provider)
  providers/test_contract.py  contract suite, parametrized over every registered provider
  providers/test_<name>.py per-provider tests
  providers/test_peer.py   PEER ZIP import (synthetic fixture; the real ZIP test runs only when
                           SEISGATE_PEER_SAMPLE_ZIP names a local download)
  providers/test_cross_tadas_esm.py  same motion from TADAS and ESM fixtures compared
  processing/              processing tests (synthetic signals and the 9901 fixtures), CLI process
  api/                     API tests
  real/                    tests against the private real responses (needs_real_fixtures)
  live/                    live smoke tests (marker "live", never run in CI)
docs/                      references.md, processing.md, selection.md, api.md (error dictionary
                           generated), openapi.json (generated), performance.md (bench table, Docker
                           size decision), runbook-provider-change.md (signals, repair, worked example)
docs/providers/<name>.md   per provider: request flow, field mapping, limits, change detection,
                           exact re-recording commands
tools/synthetic_motion.py  deterministic three component motion (numpy), the one source of every
                           synthetic record fixture
tools/record_fixture.py    records one real upstream response into
                           $SEISGATE_REAL_FIXTURES_DIR/<provider>/ (refuses when unset or in the repo)
tools/make_tadas_synthetic_fixtures.py  writes tests/fixtures/tadas from the layouts in the private
                           folder (invented values; the synthetic events and stations live here)
tools/make_esm_synthetic_fixtures.py  the same for tests/fixtures/esm
tools/make_selection_synthetic_fixtures.py  the synthetic selection replay (no private folder)
tools/synthetic_layout.py  shared parts of the generators (headers, writing, real layouts)
tools/make_peer_synthetic_fixture.py  writes tests/fixtures/peer/import_small.zip from a real
                           PEER ZIP (layout copied, values invented; PEER data is not redistributed)
tools/spectrum_verification.py  the spectrum verification set (fixed by rule: seeds 1 to 12, two
                           time steps), error table, closed form reference
tools/record_pyrotd_golden.py  records the pyrotd golden of that set (pyrotd on
                           PYTHONPATH from a throwaway --target folder, never installed)
tools/record_<name>_fixtures.py  provider recording scripts (tadas, esm): request parameters come
                           from the adapter so fixtures match it; reuse record_fixture.record_response
tools/gen_error_table.py   writes the error dictionary into docs/api.md (--check in tests)
tools/export_openapi.py    writes docs/openapi.json (--check in tests)
tools/bench.py             performance baseline into docs/performance.md
tools/status_summary.py    Markdown table of a status file for the Actions step summary
tools/report_breakage.py   opens, comments on and closes one `provider-health` + `provider:<name>`
                           issue per provider from a status file (gh CLI; Gh.run is the test seam)
tools/publish_status.sh    commits a status file to the provider-status branch (worktree, orphan
                           on first run) and pushes that branch only
ATTRIBUTION.md             no redistributed data; how to cite each provider
README.md, README.tr.md    user introduction (English) and its Turkish short version; linked to each other
CHANGELOG.md               Keep a Changelog; tests/test_version.py checks a heading for __version__
CONTRIBUTING.md, SECURITY.md, CODE_OF_CONDUCT.md (Contributor Covenant 2.1), CITATION.cff
.github/ISSUE_TEMPLATE/    bug_report, provider_change, feature_request forms, config.yml;
                           .github/pull_request_template.md (checklist)
.github/dependabot.yml     weekly pip and github-actions updates, minor and patch grouped
assets/brand/              logo, lockups, favicons, README header, social preview (README.md there:
                           colors, fonts, use); never shipped in the wheel, sdist or image
Dockerfile, compose.yaml, .dockerignore  container image (multi stage, non root, HEALTHCHECK);
                           .gitattributes keeps them LF
.github/workflows/ci.yml   ruff, mypy, offline pytest on push
.github/workflows/docker.yml  push to main: build, run, probe /health inside and /providers, image
                           size to the step summary only (no registry push, no commit)
.github/workflows/provider-health.yml  nightly 03:17 UTC: doctor --live, status artifact, summary,
                           status published on the provider-status branch (never main),
                           breakage issues
```

## Command cheat sheet

| Task | make | Plain command (Windows without make) |
|------|------|--------------------------------------|
| Install (into a venv) | `make install` | `python -m pip install -e ".[dev]"` |
| Test offline | `make test` | `python -m pytest` |
| Test offline with real data | | `SEISGATE_REAL_FIXTURES_DIR=<private folder> python -m pytest` (PowerShell: `$env:SEISGATE_REAL_FIXTURES_DIR = '<private folder>'`) |
| Test live | `make test-live` | `python -m pytest -m live` |
| Lint | `make lint` | `ruff check . && ruff format --check . && mypy src tools` |
| Process a record | | `seisgate process <record.json or .AT2> --op units:to=g --op filter:bandpass,0.1,25 --out out.json [--format json\|csv\|at2] [--force]` |
| Import a PEER ZIP | | `seisgate import peer <zip> --out <dir> [--format json\|at2\|csv]` (the user downloads the ZIP; seisgate never contacts PEER) |
| Regenerate error dictionary | | `python -m tools.gen_error_table` |
| Regenerate OpenAPI export | | `python -m tools.export_openapi` |
| Benchmark | | `python -m tools.bench` (writes docs/performance.md) |
| Docker | | `docker build -t seisgate . && docker run --rm -p 8000:8000 seisgate` |
| Provider status | | `seisgate doctor [--provider NAME] [--live] [--out status/providers.json] [--json]` (live requests; exit 0 ok, 1 degraded, 2 broken) |
| Run API | `make api` | `seisgate api` (or `uvicorn seisgate.api.app:create_app --factory`) |
| Record a real response | | `python -m tools.record_fixture <provider> <name> <url>` (needs `SEISGATE_REAL_FIXTURES_DIR`, as the two below) |
| Re-record TADAS | | `python -m tools.record_tadas_fixtures search` / `... download <recordFilename> [--name <fixture>]` (see docs/providers/tadas.md) |
| Re-record ESM | | `python -m tools.record_esm_fixtures search\|health\|verify\|token\|record` (see docs/providers/esm.md; `token`/`record` need `SEISGATE_ESM_EMAIL`/`_PASSWORD`) |

The commands that regenerate the synthetic fixtures (`SEISGATE_REAL_FIXTURES_DIR` set for the first two):
`python -m tools.make_tadas_synthetic_fixtures`, `python -m tools.make_esm_synthetic_fixtures`, then
`python -m tools.make_selection_synthetic_fixtures` (it derives from the first). The spectrum golden (`python -m tools.record_pyrotd_golden`) depends only on `tools/synthetic_motion.py`.

Live tests hit real providers; they need network access and, for some providers, credentials in environment variables (`SEISGATE_<PROVIDER>_USERNAME` or `_EMAIL`, `_PASSWORD`, `_TOKEN`). Never print them or write them to any file. They are deselected by default.

## Provider health (docs/runbook-provider-change.md)

- `seisgate doctor [--provider NAME] [--live] [--out PATH] [--json]` runs the healthcheck and,
  with `--live`, one smoke search and one smoke fetch per provider (the same functions as
  `tests/live/test_live_smoke.py`, in `seisgate/doctor.py`; never duplicate smoke logic). It
  writes `status/providers.json` (git ignored on main) and exits 0 ok, 1 degraded, 2 broken.
- State rules live only in `models/status.classify`: degraded means the healthcheck passed and
  every failure is a passed through refusal (`provider_rate_limited`, `provider_auth_required`,
  `provider_unavailable`); anything else failing is broken.
- Import providers (kind import) get the healthcheck only, with or without `--live`, and stay ok
  with a note; `live_provider_names()` (live tests) excludes them, `doctor_provider_names()`
  includes them.
- `/providers` serves the status file named by `SEISGATE_PROVIDER_STATUS_FILE` (cached
  `SEISGATE_PROVIDER_STATUS_CACHE_S`); seisgate never downloads it itself.
- `.github/workflows/provider-health.yml` (nightly 03:17 UTC) runs the doctor live with the ESM
  secrets, publishes the file on the `provider-status` branch (`tools/publish_status.sh`) and
  opens, comments on or closes one issue per provider (`tools/report_breakage.py`, labels
  `provider-health` and `provider:<name>`). `.github/workflows/docker.yml` builds and probes the
  image on push to main. No workflow pushes main.
- A breakage issue links to its section of `docs/runbook-provider-change.md`; follow it. The
  runbook's signal headings are anchors used by `tools/report_breakage.SIGNALS` (tested).

## Adapter change procedure

When a provider breaks, change only `src/seisgate/providers/<name>/`, re-record into the private folder, regenerate its synthetic fixtures, update its manifest `last_verified` date.

In detail:
1. Reproduce: `python -m pytest -m live -k <name>` shows the live failure; the offline contract tests stay green until fixtures are regenerated.
2. Re-record the affected responses with the commands in `docs/providers/<name>.md` (generic: `tools/record_fixture.py`) into `$SEISGATE_REAL_FIXTURES_DIR/<name>/`, then regenerate the synthetic fixtures (`tools/make_<name>_synthetic_fixtures.py`). Make as few live requests as possible, never in a loop; if the provider refuses, save the refusal and stop for at least ten minutes.
3. Run `python -m pytest tests/real -k <name>` with the variable set and `python -m pytest tests/providers -k <name>` without it; the failing test names what changed.
4. Fix the adapter inside `src/seisgate/providers/<name>/` only. If a change outside that folder seems necessary, the contract is wrong: stop and discuss it.
5. Update `last_verified` in `src/seisgate/providers/<name>/manifest.yaml` and commit the synthetic fixtures, adapter and manifest together.

## Provider kinds

- `kind: live` (default): seisgate searches and fetches over HTTP (TADAS, ESM, dummy).
- `kind: import` (`operations: [import]`, `auth: none`, no base_url, no query fields, no
  fetch_limit): seisgate never contacts the provider. The user downloads an archive in their own
  browser and seisgate imports it (`ImportProvider.import_archive`, `import_report` for
  warnings; `POST /import/{provider}`, `seisgate import <provider> <archive>`). PEER is one
  because its sign-in is behind a CAPTCHA. Search and fetch raise `UnsupportedParameter`; the
  healthcheck makes no request; doctor and the nightly run report it ok, "not live checked".
- PEER data is never committed: `tests/fixtures/peer/import_small.zip` is synthetic, generated by
  `python -m tools.make_peer_synthetic_fixture <real zip>` (layout copied, values invented). Local
  only tests read a real download from `SEISGATE_PEER_SAMPLE_ZIP`; they skip without it. The
  runbook's import signal: a user's fresh ZIP fails to import.

## Adding a provider

Copy `providers/dummy/` to `providers/<name>/`, edit `manifest.yaml` (name must equal the folder), implement `_search`, `_fetch`, `parse` and `healthcheck` in `adapter.py`, record responses with `tools/record_fixture.py` into the private folder (use `--parse-hint` for native record files), write a `tools/make_<name>_synthetic_fixtures.py` that turns their layout into synthetic fixtures, and add `tests/providers/test_<name>.py`. The contract suite picks the provider up automatically and requires: at least one fixture with a `parse_hint`, and recorded fixtures covering the requests made by `smoke_query()` search plus fetch of `smoke_record_id(result)` (unrecorded requests fail offline). Write `docs/providers/<name>.md` as you discover the upstream. If the provider documents a limit on how many records may be downloaded in one session or request, put it in `known_limits` and as `fetch_limit` in the manifest; selection never fetches more.

While a provider is being built across several roadmap steps, a contract test it cannot pass yet may be listed in `IN_PROGRESS` in `tests/providers/test_contract.py` with the step that completes it. It runs as `xfail(strict=True)`, so the entry must be deleted as soon as the test passes; the dict is empty outside an unfinished phase. Never use it to hide a regression.

Two different statements in meta.json: `"data"` says whether the body is a real response (`"recorded"`) or invented values in the layout of a real response (`"synthetic"`, with `"layout_from"`: the `recorded_at` of the response whose layout was copied, and `"reason"`). `"synthetic": true` says that the flow or provider itself was never verified live (or is a made up provider), so a layout may be wrong. A fixture with `"data": "synthetic"` and no `"synthetic": true` has a verified layout. `tests/test_fixture_data.py` fails when a fixture of tadas, esm, peer, processing or selection is `recorded`, except the empty answers and error bodies it lists.

Real responses live outside the repository in the folder named by `SEISGATE_REAL_FIXTURES_DIR` (same layout as `tests/fixtures`). The recorders write there and refuse to run when it is unset or inside the repository. Tests that need real data are marked `needs_real_fixtures` (tests/support.py), read it with `load_real_fixture`, and skip when the variable is unset.

Fixture meta options from the recorder: `--save-request-json` stores the JSON request body, and replays then match on it (needed when several POSTs share one URL); `--redact-json-key token` replaces per-session values in saved JSON bodies, `--redact-regex` (or `record_response(redact=...)`) in other bodies. Request bodies are never saved. An error answer that shares its URL with a success fixture gets `"replay": false` in its meta.json: `offline_upstream` skips it, and only tests that load it explicitly use it.

## Processing rules (docs/processing.md)

- Every processing operation is a pure function on a TimeSeries or a Record that returns a new object; inputs are never mutated.
- On a Record every operation appends exactly one `ProcessingStep` (`source: seisgate`, library and version, timestamp, parameters). Provider parsers add `source: provider` steps for what the provider's header says was already done (baseline, filter type, corners).
- Double processing guard: baseline and filter on a Record with a provider step of the same operation raise `AlreadyProcessed` (400) unless `force=True`; a forced step records `force` and what it overrides.
- numpy and scipy only: no obspy, gmprocess or eqsig dependency, no vendored code.
- Units are explicit (g, m/s2, cm/s2, gal; m/s, cm/s; m, cm). Converting is the `units` operation; nothing converts implicitly (integrating g or exporting non-g to AT2 raises and asks for a conversion).
- Measurements (peak values, response spectra, intensity measures) append no step to the record; a response spectrum carries its own step describing how it was computed (method, input interpolation, subdivision). Never choose motions, seeds, periods or tolerances of the spectrum verification by whether they pass. Exports append no step, and the JSON export carries the provenance.
- Reference implementations (pyrotd, obspy, gmprocess, eqsig, ...) are used only to record goldens in `tests/fixtures/processing/` and never become dependencies: install them with `pip --target` into a throwaway folder, run the recorder with that folder on `PYTHONPATH`, delete it afterwards, and write the reference version and settings into the golden.
- CLI and API share one operation parser and executor (`processing/pipeline.py`); add a new operation there, never in a route or the CLI.

## Selection rules (docs/selection.md)

- Amplitude scaling only: no spectral matching, no wavelet adjustment, no artificial records.
- Target spectrum parameters (SDS, SD1, or SS, S1 and site class) are supplied by the user; seisgate does not call the AFAD hazard map service.
- TBDY 2018 clauses are encoded from the Resmî Gazete text (18 March 2018) with their clause numbers in code comments and docs; where a reference implementation disagrees, the code text wins and the difference is recorded in docs/selection.md.
- Selection fetches are bounded: the fetch budget never exceeds a provider's `fetch_limit` (manifest, from known_limits; TADAS 10) or seisgate's DEFAULT_FETCH_LIMIT. Refusals end fetching from that provider and are reported, never retried. A partial result is returned as "insufficient set", never made complete by trying harder.
- Scaled records carry a `scale` ProcessingStep; every spectrum computed during selection carries its P4 step.

## API rules (docs/api.md)

- Every error class has a stable `code`, a `message`, a `user_action` and a docstring (the Cause column). After adding or changing one, run `python -m tools.gen_error_table`; `tests/test_error_dictionary.py` fails while docs/api.md is stale.
- Every route has a summary, a description (credentials, provider limits), request and response examples, and `responses=` built with `api/openapi_docs.error_responses(...)` listing its error codes. After a route or model change, run `python -m tools.export_openapi`; `tests/api/test_openapi.py` fails while docs/openapi.json is stale.
- Limits live in `settings.py` (env `SEISGATE_<NAME>`) and are enforced through `guards.py` or the body limit middleware; add a boundary test (limit passes, limit + 1 fails) to `tests/api/test_guards.py` for each new one and document it in docs/api.md, Guards and limits.
- The provider timeout is the `provider_timeout_s` setting for every provider; adapters do not set their own.
- Docker files carry no credentials; `tests/test_container_files.py` checks them statically.

## Conventions

- Adapters implement `_search` and `_fetch`; the public `Provider.search` and `fetch` enforce supported query fields and required credentials first. Raise `self.changed("<fixture name>", detail)` when an upstream response no longer has the expected shape.
- Optional Provider hooks: `inspect_response(response)` sees every upstream response before `HttpSession`'s default status mapping (map provider specific refusal pages, e.g. a WAF block, to `ProviderRateLimited`); `smoke_query()` and `smoke_record_id(result)` choose what smoke and contract tests search and fetch (keep it small).
- Session handshakes (guest logins, tokens) happen inside one `search()`/`fetch()` call: keep the token in local variables and per-request headers, never on the provider object, on disk or in logs.
- Retries: at most one, and only after a network level failure (connection error, timeout). Never retry an HTTP answer (4xx, 429, refusal page).
- `auth_required_for` in the manifest (default `[search, fetch]`) says which operations need the user's credentials; ESM uses `[fetch]` because its search is open. `/providers` shows it.
- A flow that cannot be verified live yet (no account) may be implemented from the provider's documentation with hand written fixtures. Mark them `"synthetic": true` in meta.json with a note naming the roadmap step that replaces them, put an UNVERIFIED note in the test docstring and the provider doc, and list the live test in `PENDING` in `tests/live/test_live_smoke.py` with the same step.
- Live smoke tests are split into healthcheck, search and fetch, so an open search runs live even when fetch needs credentials.
- Python 3.11+, pydantic v2, async httpx through `HttpSession` only (never call httpx directly from an adapter). `HttpSession` strips query strings from httpx log lines; keep credentials out of URL paths.
- Every upstream failure maps to an exception in `models/errors.py`; no bare exceptions reach the API layer.
- `SearchQuery` fields a provider does not list in `supported_query_fields` raise `UnsupportedParameter`; never silently ignore them.
- `parse()` is pure (no network) and is what fixture tests exercise.
- English for code, comments, docs and commit messages.
