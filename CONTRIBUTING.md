# Contributing to seisgate

Thank you for helping. seisgate retrieves strong motion records from official providers,
normalizes them and processes them. Contributions of every size are welcome: a bug report, a
note that a provider changed, a fix, a new processing operation or a new provider adapter.

Please read the [Code of Conduct](CODE_OF_CONDUCT.md) first. Security problems go through the
[security policy](SECURITY.md), never through a public issue.

## Set up

Python 3.11 or newer.

```bash
git clone https://github.com/ogunc/seisgate.git
cd seisgate
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
python -m pip install -e ".[dev]"
```

## Run the tests and the linters

| Task | With make | Without make |
|------|-----------|--------------|
| Offline tests | `make test` | `python -m pytest` |
| Lint and types | `make lint` | `ruff check . && ruff format --check . && mypy src tools` |

A change is ready when the full offline suite and the linters pass, not only the test you
touched.

### The two test modes

1. **Offline (the default, and what CI runs).** Every provider answer is replayed from the
   synthetic fixtures in `tests/fixtures/<provider>/`: the layout of real responses with
   invented values. No network access, no account.
2. **Offline with your own real responses.** Set `SEISGATE_REAL_FIXTURES_DIR` to a folder
   *outside* the repository that holds responses you recorded yourself (same layout as
   `tests/fixtures`). The tests marked `needs_real_fixtures` then also run against them; without
   the variable they are skipped.

   ```bash
   SEISGATE_REAL_FIXTURES_DIR=/path/to/private/folder python -m pytest
   ```

Live tests (`python -m pytest -m live`) send real requests to the providers. They are never part
of CI; run them rarely, and only when you are working on an adapter.

## Rules every contribution respects

- **No credential storage.** Provider credentials arrive with each request (headers or CLI
  options), live for that request only and are never written to disk, logs or error messages.
- **No bypassing provider limits.** Rate limits, quotas and refusals are passed through
  unchanged. No retries that hide a refusal, no rotating identities, no scraping around a login
  wall or a CAPTCHA.
- **No provider data in the repository.** No record files, search rows, flatfile rows or
  anything derived from them. Fixtures are synthetic; real responses stay in your private
  `SEISGATE_REAL_FIXTURES_DIR` folder. See [ATTRIBUTION.md](ATTRIBUTION.md).
- **One provider folder per change.** A change touches at most one folder under
  `src/seisgate/providers/`. If a provider fix seems to need changes elsewhere, open an issue to
  discuss the contract first.
- **Every operation records provenance.** A processing operation returns a new object and
  appends exactly one `ProcessingStep` to the record. Nothing converts units implicitly.
- **No new heavy dependencies.** Processing uses numpy and scipy only; reference
  implementations are used to record test goldens, never imported at run time.

The full set of rules, the folder map and the processing, selection and API conventions are in
[CLAUDE.md](CLAUDE.md), which serves human contributors and AI coding agents alike.

## Reporting that a provider changed

Providers change their websites and services without notice. If seisgate suddenly fails
against one, open a **Provider change** issue (the template asks for the provider, what you
ran, the error code and message seisgate returned, and the date). Do not paste credentials,
tokens or provider record data into the issue.

The nightly provider health check also opens such issues on its own; the repair steps are in
[docs/runbook-provider-change.md](docs/runbook-provider-change.md).

## Adding a provider

In short: copy `src/seisgate/providers/dummy/` to `src/seisgate/providers/<name>/`, fill in the
manifest, implement the adapter, record real responses into your private folder, write a
generator that turns their layout into synthetic fixtures, and add
`tests/providers/test_<name>.py`. The contract suite picks the provider up automatically. The
details are in [CLAUDE.md, Adding a provider](CLAUDE.md#adding-a-provider) and in
[docs/runbook-provider-change.md](docs/runbook-provider-change.md). Please open an issue before
you start, so we can check the provider's terms together.

## Documentation, OpenAPI and the changelog

- A user facing change adds a line under `Unreleased` in [CHANGELOG.md](CHANGELOG.md).
- After changing an error class: `python -m tools.gen_error_table` (updates docs/api.md).
- After changing a route or a model: `python -m tools.export_openapi` (updates
  docs/openapi.json). Tests fail while either is stale.
- When a change completes a roadmap item, tick it in [ROADMAP.md](ROADMAP.md) in the same
  commit.

## Commit messages

Conventional commit style with a short imperative or descriptive summary, an optional scope,
and English text:

```
feat(processing): exact piecewise linear response spectrum as default
fix: no real provider values in source examples or breakage messages
test(esm): synthetic fixtures, no ESM data in the repository
docs(peer): import flow guide, limits, runbook signal
ci: plain CLI output in Actions
```

Types in use: `feat`, `fix`, `test`, `docs`, `ci`, `build`, `tools`. The scope is a provider
name or an area (`processing`, `api`, `brand`). One logical change per commit.

## Pull requests

Keep a pull request to one topic. The template has a short checklist; CI runs ruff, mypy and the
offline tests on every pull request.
