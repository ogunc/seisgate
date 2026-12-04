# Runbook: a provider changed

What to do when an official provider (AFAD TADAS, ESM, ...) changes its website, service or file
format and a seisgate adapter stops working. The goal is to know within a day, know which
adapter and fixture are affected, and fix it by changing one adapter folder only.

Rules that hold throughout:

- **Few live requests.** Never loop. If the provider refuses (403, 429, 5xx), stop for at
  least ten minutes.
- **One adapter folder per change:** `src/seisgate/providers/<name>/`. If a fix seems to need
  more, the adapter contract is wrong: stop and discuss it.
- **No credentials** in fixtures, commits, issues or logs.
- **No provider data in the repository.** Real responses are recorded into the private folder
  named by `SEISGATE_REAL_FIXTURES_DIR`; the fixtures in `tests/fixtures` are synthetic and are
  regenerated from its layouts. The repair is always: re-record into the private folder, regenerate
  the synthetic fixtures, run both suites (with and without the variable).
- **The workflows never push main.** The provider health workflow pushes only the
  `provider-status` branch; the Docker workflow pushes nothing (docs/performance.md, Docker
  image size).

## Signals (what you see when a provider changes)

Where a change shows up, roughly in the order you will notice it:

1. **A breakage issue** labeled `provider-health` and `provider:<name>`, titled
   "<Provider> adapter: broken since <date>" (or degraded). The nightly workflow
   (`.github/workflows/provider-health.yml`, 03:17 UTC) opens one issue per provider and
   comments on it while the provider stays broken. It closes the issue on the first night the
   provider is ok again.
2. **The workflow summary** of the nightly run (Actions, "Provider health"): one row per
   provider with each check, the error code, the message and the fixture to re-record.
3. **`GET /providers`** on a deployment that serves the status file: `status` and `health`.
4. **`seisgate doctor`** run by hand, or a user reporting an error with code
   `provider_changed`.

**States** (one function, `seisgate.models.status.classify`):

| State | Meaning | Action |
|-------|---------|--------|
| ok | healthcheck, search and fetch passed | none |
| degraded | the healthcheck passed; a smoke check got a refusal seisgate passes through (`provider_rate_limited`, `provider_auth_required`, `provider_unavailable`) | usually none: see [Refusals](#refusals-rate-limited-or-unavailable) |
| broken | the healthcheck failed, or a check failed with anything else | find the signal below and fix |
| unknown | never checked | run `seisgate doctor --provider <name> --live` |

An import provider (manifest `kind: import`, e.g. `peer`) has no live endpoint: the doctor runs
only its healthcheck, which makes no request, and reports it ok with the note "import provider,
no live endpoint; not live checked". The nightly run never makes it degraded or broken and never
opens an issue for it. Its signal comes from users: see
[An import provider's archive no longer imports](#an-import-providers-archive-no-longer-imports).

**Reading a breakage issue.** The body is a table:

| Row | What it tells you |
|-----|-------------------|
| State, Checked, Last ok | how long it has been broken (the last ok night bounds when the change happened) |
| Failing check | `healthcheck`, `search` or `fetch`: which request flow changed |
| Error code | the error dictionary code (docs/api.md#error-dictionary); picks the section below |
| Message | the exception detail; for `provider_changed` it names the fixture and what is missing |
| Fixture to re-record | the fixture name from `ProviderChanged`: re-record into `SEISGATE_REAL_FIXTURES_DIR`, then regenerate synthetic fixtures |
| seisgate version, Manifest last_verified | what was running and when the adapter was last confirmed |
| Workflow run | the run with the summary and the status file artifact |

The issue ends with a link to the matching section below and its first steps. Comments added
on later nights show whether the failure changed (for example a new fixture name after a
partial fix).

**Signal map:**

| Signal | Likely cause | Section |
|--------|--------------|---------|
| `provider_changed` naming a fixture | response shape changed (fields, JSON vs HTML, columns) | [ProviderChanged](#providerchanged-with-a-fixture-name-shape-test-failed) |
| `provider_auth_failed` / `provider_auth_required` where the provider needs no auth (TADAS), or with valid CI credentials (ESM) | auth flow changed | [401 where none expected](#401-where-none-expected-auth-flow-changed) |
| `record_not_found` / `record_not_downloadable` on the smoke record | record id format changed | [404 on a known record](#404-on-a-known-record-id-format-changed) |
| no error code, a `ValueError`/`KeyError`/`SmokeCheckFailed` message on fetch | file format changed | [Parse error](#parse-error-file-format-changed) |
| healthcheck failed | endpoint moved or the service is down | [Healthcheck failure](#healthcheck-failure-endpoint-moved) |
| degraded by a refusal | the provider refused or was down | [Refusals](#refusals-rate-limited-or-unavailable) |
| a user's fresh archive fails to import: `provider_changed` naming `import_small.zip` (PEER) | the provider changed its download layout | [An import provider's archive no longer imports](#an-import-providers-archive-no-longer-imports) |

### ProviderChanged with a fixture name (shape test failed)

- **You see:** error code `provider_changed`; the message "adapter needs update: upstream response
  format changed (detected by fixture <fixture>; re-record into SEISGATE_REAL_FIXTURES_DIR, then
  regenerate synthetic fixtures): <detail>". The status carries `detecting_fixture`.
- **Diagnosis:** the response named by the fixture no longer has the fields, columns or format
  the adapter's shape check requires. Re-record exactly that response into the private folder and
  compare it with the previous one.
- **Re-record:** TADAS `search_small.json`:
  `python -m tools.record_tadas_fixtures search --only search_small.json` (2 requests);
  `guest_login.json`: any `record_tadas_fixtures` run records it; `record_one.zip`:
  `python -m tools.record_tadas_fixtures download <recordFilename>` (2 requests). ESM
  `flatfile_small.csv`: `python -m tools.record_esm_fixtures search` (2 requests);
  `event_small.txt`: `python -m tools.record_esm_fixtures health` (1 request).
- **Test:** `python -m pytest tests/real -k <name>` with the variable set, then
  `python -m pytest tests/providers -k <name>` on the regenerated fixtures. The shape test
  (`test_real_responses_still_have_the_recorded_shape`, `test_tadas_search_shape`,
  `test_search_small`, `test_esm_flatfile_shape`, `test_esm_event_shape`) names the field that changed.
- **Manifest:** `last_verified`; `supported_query_fields` if a filter went away; `formats` if the
  format changed.
- **Commit:** `fix(<name>): adapt to <response> shape change (<YYYY-MM-DD>)`.

### 401 where none expected (auth flow changed)

- **You see:** `provider_auth_failed` or `provider_auth_required` on a provider or operation
  that needs no user credentials (TADAS everywhere, ESM search), or on ESM fetch although the
  CI credentials are valid.
- **Diagnosis:**
  - **TADAS:** the guest login changed: a new guest password in the web client, new headers,
    or a new login URL. Download the landing page and its `main-es2015.*.js` once and search
    them for `guestPassword`, `generateHeader` and `Login` (docs/providers/tadas.md).
  - **ESM:** first check whether the account works on esm-db.eu. If it does, the token service
    changed.
  - **Expired or changed credentials** are no code change: renew the repository secrets
    `SEISGATE_ESM_EMAIL` and `SEISGATE_ESM_PASSWORD`.
- **Re-record:**
  - TADAS: `python -m tools.record_tadas_fixtures search --only search_small.json` (records
    `guest_login.json`; the token is redacted).
  - ESM (account in the environment): `python -m tools.record_esm_fixtures token` (1 request)
    and, if the refusal fixture is affected, `token --bad-password` (1 request).
- **Test:** `python -m pytest tests/providers -k <name>` and `tests/api/test_passthrough.py`
  (the refusal mapping).
- **Manifest:** `auth`, `auth_required_for`, `known_limits` if the access rules changed;
  `last_verified`.
- **Commit:** `fix(<name>): adapt to auth flow change (<YYYY-MM-DD>)`.

### 404 on a known record (id format changed)

- **You see:** fetch fails with `record_not_found` or `record_not_downloadable` for the record
  the smoke search just returned.
- **Diagnosis:** the id the search returns is no longer what the download expects (renamed
  field, new prefix, a separate download id), or the provider stopped serving that record.
  Compare the ids in the re-recorded search response with the previous one, then try the
  download once.
- **Re-record:** the search fixture (see above), then the record fixture:
  - TADAS: `python -m tools.record_tadas_fixtures download <recordFilename picked by smoke_record_id>`.
  - ESM: `python -m tools.record_esm_fixtures record`.
- **Test:** `python -m pytest tests/providers -k <name>`, then the contract suite
  `python -m pytest tests/providers/test_contract.py` (search plus fetch of the smoke record
  from fixtures).
- **Manifest:** `last_verified`; update `smoke_record_id()` in the adapter if the smoke record
  itself is gone.
- **Commit:** `fix(<name>): adapt to record id change (<YYYY-MM-DD>)`.

### Parse error (file format changed)

- **You see:** fetch fails without an error code (an unexpected exception: `ValueError`,
  `KeyError`, `IndexError`, `BadZipFile`, ...) or with `SmokeCheckFailed` (a record without
  components). An adapter that recognises a broken file raises `provider_changed` naming the
  record fixture instead.
- **Diagnosis:** the native file changed: header lines, column layout, units, ZIP structure,
  or a new default format. Re-record the record fixture and diff the files inside the ZIP.
- **Re-record:**
  - TADAS: `python -m tools.record_tadas_fixtures download <recordFilename>`, and
    `... --name record_4615.zip` for the cross check.
  - ESM: `python -m tools.record_esm_fixtures record`.
- **Test:** `tests/real` with the variable set, then the parser tests
  (`tests/providers/test_tadas.py`, `tests/providers/test_esm_*.py`),
  `tests/providers/test_cross_tadas_esm.py`, and `tests/processing` for anything units related.
- **Manifest:** `formats`; `last_verified`.
- **Commit:** `fix(<name>): adapt to record file format change (<YYYY-MM-DD>)`.

### Healthcheck failure (endpoint moved)

- **You see:** failing check `healthcheck`; the message is the healthcheck detail
  ("healthcheck down: ..." or "healthcheck degraded: ..."). Search and fetch were not run (a
  failed healthcheck stops the doctor, to avoid load on a failing service).
- **Diagnosis:** open the provider's site and its documentation.
  - **Down for everyone:** wait one night. The issue closes itself when the healthcheck passes
    again.
  - **Moved:** the URL or service path changed. The healthcheck requests are TADAS: the guest
    login; ESM: the FDSN event query.
- **Re-record:**
  - TADAS: `python -m tools.record_tadas_fixtures search --only search_small.json`
    (`guest_login.json`).
  - ESM: `python -m tools.record_esm_fixtures health` (`event_small.txt`).
- **Test:** `python -m pytest tests/providers -k <name>`, then once live:
  `seisgate doctor --provider <name> --live`.
- **Manifest:** `base_url` or `homepage` if they moved; `last_verified`.
- **Commit:** `fix(<name>): adapt to moved endpoint (<YYYY-MM-DD>)`.

### Refusals (rate limited or unavailable)

- **You see:** degraded with `provider_rate_limited` (with `retry_after` when the provider sent
  one), `provider_unavailable` (5xx, timeout, connection error), or `provider_auth_required`.
- **Diagnosis:**
  - These are the provider's answers, passed through unchanged. seisgate never retries them or
    works around them.
  - `provider_auth_required` on ESM fetch only means the repository secrets are not set. It
    opens no issue.
  - A rate limit at one request per check is unusual: check the provider's announcements.
- **Action:** none in code. If a refusal persists for several nights and the provider documents
  a new limit, add it to `known_limits` (and `fetch_limit`) in the manifest, and to
  docs/providers/<name>.md.

### An import provider's archive no longer imports

- **You see:** a user reports that a fresh download fails: `POST /import/peer` (or
  `seisgate import peer`, `/process` or `/select` with the ZIP) answers 502 `provider_changed`
  naming `import_small.zip`, with a detail such as "_SearchResults.csv:
  metadata header lacks column(s) [...]" or "<file>.AT2: cannot read NPTS and DT". The offline
  suite stays green: the synthetic fixture still has the old layout. (400 `import_invalid`
  instead means the upload is not a PEER time series ZIP at all, e.g. extracted and repacked;
  no code change.)
- **Diagnosis:** PEER changed the ZIP layout. seisgate never downloads from PEER, so nothing
  here can be re-recorded: the fresh ZIP has to come from a user.
  1. Ask the reporter for the failing ZIP, or download one yourself in a browser with your own
     PEER account (it counts against your PEER quota; one small search is enough). Keep it
     outside the repository: PEER data is not redistributed.
  2. Run the local only tests on it:
     `SEISGATE_PEER_SAMPLE_ZIP=<zip> python -m pytest tests/providers/test_peer.py tests/processing/test_at2_peer_layout.py`.
     The failure names the column, section or header line that changed.
  3. Compare the new layout with docs/providers/peer.md (Download ZIP layout, AT2 format as PEER
     writes it).
- **Fix:**
  1. Regenerate the synthetic fixture from the fresh ZIP:
     `python -m tools.make_peer_synthetic_fixture <zip>`. If the script itself fails on the new
     layout, adapt it first (it measures the layout; it must still write no real value).
  2. `python -m pytest tests/providers -k peer`: the fixture tests now fail the way the reported
     import did.
  3. Fix `src/seisgate/providers/peer/` only (csvmeta.py for the CSV, adapter.py for the files;
     `processing/export.read_at2` if the AT2 header itself changed, which is a separate change).
  4. Update docs/providers/peer.md (layout sections, How it was verified) and `last_verified` in
     the manifest.
- **Test:** the offline suite, then the local only tests with `SEISGATE_PEER_SAMPLE_ZIP` set.
- **Commit:** `fix(peer): adapt to PEER's changed download layout (<YYYY-MM-DD>)`, with the
  regenerated fixture, adapter and manifest together.

## Diagnose

1. **Read the issue** or the nightly summary: provider, failing check, error code, fixture.
2. **Offline first** (no requests): `python -m pytest tests/providers -k <name>`. It stays green
   until the fixtures are regenerated from a fresh recording, because they have the layout the
   provider served when it was recorded.
3. **Confirm live once**, with the same checks as the nightly run:

   ```
   seisgate doctor --provider <name> --live --out status/providers.json
   ```

   This is one healthcheck, one search and one fetch, about five requests for TADAS (each
   operation logs in as guest) and four for ESM (the fetch includes the token request).
   Credentials come from `SEISGATE_<NAME>_*`. `python -m pytest -m live -k <name>` runs the
   same code (`seisgate/doctor.py`).
4. **Pick the section** from the signal map above.

## Re-record fixtures

Set `SEISGATE_REAL_FIXTURES_DIR` to the private folder (outside the repository; the recorders refuse
to run otherwise), and keep a copy of the previous response to compare with. Use the provider's
recorder. It takes request URLs, headers and bodies from the adapter, so the responses match what
the adapter sends. Every command below is a live request; the counts are
per run.

| Provider | Fixture | Command | Requests |
|----------|---------|---------|----------|
| tadas | `guest_login.json`, `search_small.json` | `python -m tools.record_tadas_fixtures search --only search_small.json` | 2 |
| tadas | `guest_login.json`, `search_small.json`, `search_empty.json` | `python -m tools.record_tadas_fixtures search` | 3 |
| tadas | `record_one.zip` | `python -m tools.record_tadas_fixtures download <recordFilename>` | 2 |
| tadas | `record_4615.zip` | `python -m tools.record_tadas_fixtures download 20230206011732_4615 --name record_4615.zip` | 2 |
| esm | `flatfile_small.csv`, `flatfile_empty.csv` | `python -m tools.record_esm_fixtures search` | 2 |
| esm | `event_small.txt` | `python -m tools.record_esm_fixtures health` | 1 |
| esm | verification queries | `python -m tools.record_esm_fixtures verify` | 3 |
| esm | `token_ok.txt` (account needed) | `python -m tools.record_esm_fixtures token` | 1 |
| esm | `token_bad_password.json` (account needed) | `python -m tools.record_esm_fixtures token --bad-password` | 1 |
| esm | `record_one.zip` (account needed) | `python -m tools.record_esm_fixtures record` | 2 |
| any | one response | `python tools/record_fixture.py <name> <fixture> <url> [--method POST --json body.json --save-request-json]` | 1 |

Then:

1. **Compare** the new private response with the previous one. JSON bodies are single lines, so
   compare their content, not the text: same rows, same keys, values. Header dates and
   `recorded_at` in the `.meta.json` files always change.
2. **If the provider refused while recording,** the refusal is saved in place of the response.
   Restore the previous one from your copy, then wait.
3. **Run the real tests:** `python -m pytest tests/real -k <name>` (variable set). They name what
   changed.
4. **Regenerate the synthetic fixtures:**
   `python -m tools.make_<name>_synthetic_fixtures` (tadas, esm). A key or column the generator does
   not know stops it: add an invented value for it, never the real one. When the record layout
   changed, also run `python -m tools.make_selection_synthetic_fixtures`.
5. **Run the offline suite without the variable:** `python -m pytest`. The fixture tests now fail
   the way the live provider did. `tests/test_fixture_data.py` checks that no fixture holds a key,
   token, cookie or recorded provider data.

## Update adapter and manifest

- **Change only** `src/seisgate/providers/<name>/`: adapter, parser, manifest. Keep the
  `self.changed("<fixture>", ...)` calls pointing at the fixture whose test detects the change.
- **Manifest fields to review** (`src/seisgate/providers/<name>/manifest.yaml`):
  - `last_verified`: set to the recording date. Always.
  - `base_url`, `homepage`: moved endpoints.
  - `auth`, `auth_required_for`: auth flow changes.
  - `supported_query_fields`: filters added or removed. Never keep a field the provider ignores.
  - `known_limits`, `fetch_limit`: limits the provider documents.
  - `formats`: native formats.
- **Document** what you saw in `docs/providers/<name>.md`: request flow, field mapping, change
  detection table, re-recording commands.
- **Tests:**
  - A test that over-specifies something the provider never promised (row order, a timestamp)
    may be corrected to assert what the provider does promise, as strictly as before. Say so in
    the commit message.
  - Never delete, skip or loosen a fixture or contract test to get green.

## Verify

1. `make lint` (`ruff check . && ruff format --check . && mypy src tools`).
2. `make test` (`python -m pytest`) **twice**: without `SEISGATE_REAL_FIXTURES_DIR` (the real-data
   tests skip) and with it (they run). Both include the contract suite
   `tests/providers/test_contract.py`, which replays smoke search plus fetch from the fixtures.
3. **Once live:** `seisgate doctor --provider <name> --live`, which must print `ok` (exit 0).
4. `git status` clean apart from the change; no files under `status/` are committed (ignored).

## Release

- **Commit** the regenerated synthetic fixtures, adapter, manifest and provider doc together (never
  the private responses):
  `fix(<provider>): adapt to <what changed> (<YYYY-MM-DD>)`.
  For example `fix(tadas): adapt to search response shape change (<date of the re-recording>)`.
- **Push main** after the commit (never force push). CI runs lint and the offline suite; the Docker workflow
  rebuilds and probes the image.
- **Confirm early (optional):** run the "Provider health" workflow by hand (Actions,
  workflow_dispatch) instead of waiting for 03:17 UTC. The first ok run comments on the issue
  and closes it, and the status branch shows `ok` again.
- **Release:** a provider fix is a patch release (0.1.x): add a line under `Unreleased` in
  CHANGELOG.md, then tag the release.

## Worked example: TADAS search rows change order

A rehearsal of this runbook on TADAS (2026-10-21), as if the search response shape had
changed. It shows what a real signal can look like when the shape check stays green.

1. **Signal:** failing check `search`, error code `provider_changed`, fixture
   `search_small.json` (see [ProviderChanged](#providerchanged-with-a-fixture-name-shape-test-failed)).
2. **Diagnose:** the offline TADAS tests pass; `seisgate doctor --provider tadas --live` is ok.
3. **Re-record** with two live requests (one guest login, one search):
   `python -m tools.record_tadas_fixtures search --only search_small.json`, into the private
   folder, then regenerate the synthetic fixtures.
4. **Compare by content:** the re-recorded search had the same rows with identical keys and
   values, in a different order. A text diff of a single line JSON body hides that; compare
   sorted rows and key sets.
5. **Test:** one test failed: it asserted which record is the first row. The shape test and the
   contract suite stayed green. The real finding: TADAS returns search rows in no stable order.
6. **Fix:** no adapter change. The adapter keeps the provider's order and nothing downstream
   depends on it. The test now asserts the exact set of record ids (stricter than before), and
   docs/providers/tadas.md states that row order is not stable.

Lessons: assert only what the provider promises (no row order unless documented), and keep
re-records small (the recorder's `--only` option makes one search cost one login and one search).
