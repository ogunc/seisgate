# Selection and scaling

Record selection and amplitude scaling for time history analysis under TBDY 2018 (Türkiye
Bina Deprem Yönetmeliği), Section 2.5. The code lives in `src/seisgate/selection/`. This
document covers P5 (see ROADMAP.md).

## Target spectra

`seisgate.selection.target`. Every target exposes `evaluate(periods) -> ndarray` in g, a `units`
attribute (`"g"`) and `describe()`.

**Source.** TBDY 2018 as published in the Resmî Gazete of 18 March 2018 (the full 416 page
text was read for this phase, Sections 2.3 and 2.5 verbatim). Clause references below are the
code's own numbering.

| Clause | Rule | seisgate |
|--------|------|----------|
| 2.3.2.2, Eq. (2.1) | SDS = SS FS, SD1 = S1 F1 | `TBDYSpectrum.from_ss_s1(Ss, S1, site_class)` |
| 2.3.3.1, Table 2.1 | FS by site class, columns SS <= 0.25, 0.50, 0.75, 1.00, 1.25, >= 1.50 | `site_coefficient_fs`, `FS_TABLE` |
| 2.3.3.1, Table 2.2 | F1 by site class, columns S1 <= 0.10, 0.20, 0.30, 0.40, 0.50, >= 0.60 | `site_coefficient_f1`, `F1_TABLE` |
| 2.3.3.1 | "linear interpolation may be used for intermediate values" of SS and S1 | linear interpolation; outside the tabulated range the end columns apply, as their <= and >= headings say |
| 2.3.3.2 | ZF: site specific response analysis per 16.5 | `ProcessingError` (400) |
| 2.3.4.1, Eq. (2.2), (2.3) | Sae(T) in g: (0.4 + 0.6 T/TA) SDS for T <= TA; SDS up to TB; SD1/T up to TL; SD1 TL/T^2 beyond. TA = 0.2 SD1/SDS, TB = SD1/SDS, TL = 6 s | `TBDYSpectrum.evaluate` |
| 2.3.5, Eq. (2.5), (2.6) | SaeD(T) in g: (0.32 + 0.48 T/TAD) SDS for T <= TAD; 0.8 SDS up to TBD; 0.8 SDS TBD/T up to TLD. TAD = TA/3, TBD = TB/3, TLD = TL/2 | `TBDYSpectrum.vertical().evaluate`; NaN beyond TLD (not defined by the code) |

Notes:

- `TL`: the code fixes TL = 6 s ("shall be taken"). The parameter exists, with default 6.0,
  only for studies; a TBDY design uses the default.
- The table values were checked line by line against the Resmî Gazete text.

`UserSpectrum.from_pairs(periods, ordinates, units="g")` builds a spectrum from (period,
ordinate) pairs:

- Interpolation is log-log. A leading T = 0 point is joined linearly to the next period,
  since log 0 does not exist.
- There is no extrapolation: periods outside the given range raise.
- Ordinates may be in any acceleration unit and are returned in g.

## Scaling

`seisgate.selection.scaling`. Amplitude scaling only: one constant factor per record, or per
two component set.

- **Grid.** `period_grid(t_min, t_max, n=50)` gives 50 log spaced periods from t_min to t_max
  inclusive. Selection computes record spectra (5 % PSA, `processing.spectra`) on this grid. A
  factor uses the spectrum's own periods inside the range (at least 5), so nothing is
  interpolated.
- **Units.** Record PSA is converted to g explicitly before it is compared with a target in
  g.
- **Single component.** `scale_factor(record_spectrum, target, period_range, method="lsq",
  target_ratio=1.0)` fits `f * PSA` to `target_ratio * target`:
  - `lsq` (default) minimizes `sum (ln f S - ln T)^2`, so `ln f = mean(ln T - ln S)`. Its
    misfit is the RMS of the log residuals after scaling (dimensionless; 0.1 means about
    10 % scatter).
  - `linear` minimizes `sum (f S - T)^2`, so `f = sum(S T) / sum(S^2)`. Its misfit is the RMS
    of the relative residuals `(f S - T) / T`.
- **Two component set.** `scale_factor_srss(h1, h2, target, period_range, ...)` uses the SRSS
  `sqrt(PSA_h1^2 + PSA_h2^2)` and one factor for both components (TBDY 2018 2.5.2.1(b): "both
  horizontal components are scaled with the same scale factor"). For TBDY 3D sets pass
  `target_ratio=1.3`.
- **Factor bounds** are checked by the caller (selection), not here.
- **`apply_scale(record, factor)`** returns a new Record with every component multiplied by the
  factor, units unchanged, and a `scale` step `{"factor": f}` appended to the provenance.

## TBDY 2018 compliance rules

`seisgate.selection.compliance.check_compliance(sets, target, analysis, tp=... |
period_range=...)`. Clause numbers are TBDY 2018's own (Resmî Gazete, 18 March 2018), and the
same numbers appear in the code comments and in each `RuleResult.rule`, so a later revision of
the code is easy to track.

| Clause | Text (Turkish original, English summary) | seisgate |
|--------|-------------------------------------------|----------|
| 2.5.1.3 | "Bir veya iki boyutlu hesap için seçilecek deprem kayıtlarının ve üç boyutlu hesap için seçilecek deprem kaydı takımlarının sayısı en az onbir olacaktır." At least eleven records (1D/2D) or record sets (3D). | rule `2.5.1.3 number of records` / `... number of sets`; `MIN_SETS = 11` |
| 2.5.1.3 | "Aynı depremden seçilecek kayıt veya kayıt takımı sayısı üçü geçmeyecektir." At most three records or record sets from the same earthquake. | rule `2.5.1.3 records per earthquake`; `MAX_PER_EVENT = 3`; members without an event id are listed as not counted |
| 2.5.2.1(a) | 1D/2D: the mean of the spectra of all selected records between 0.2 Tp and 1.5 Tp shall not be smaller than the design spectrum (2.3.4 or 2.4.1) in that range. | mean of scaled single component PSA >= target at every grid period in range |
| 2.5.2.1(b) | 3D: the SRSS of the two horizontal component spectra of each record set is the resultant spectrum; the ratio of the mean resultant spectrum to the design spectrum between 0.2 Tp and 1.5 Tp shall not be smaller than 1.3. Both horizontal components are scaled with the same factor. The range may differ for isolated buildings (14.14.4.2). | mean of scaled SRSS >= 1.3 x target; one factor per set; explicit `period_range` for isolated buildings |
| 2.5.1.2, 2.5.3 | simulated records; spectral matching | not in scope (see Not in scope) |
| - | the code sets no limit on scale factors | bounds are a selection parameter (default 0.25 to 4.0), reported, not a compliance rule |

Report (`ComplianceReport`):

- `passed`, and `status`: `pass`, `fail`, or `insufficient set` (fewer than 11 members).
- `rules`: each with its clause, pass/fail and a detail line.
- `controlling_period` and `controlling_ratio`: the grid period where the ratio of the mean
  (SRSS) spectrum to the design spectrum is lowest, and that ratio.
- `required_ratio`: 1.0 for 2D, 1.3 for 3D.
- `common_factor_to_pass`: the factor by which every scale factor must be multiplied for the
  spectrum rule to pass (1 when it already passes). The mean is linear in the factors, so this
  is exactly `required_ratio / controlling_ratio`.
- `factors` per member.
- `periods`, `mean_spectrum` and `target_spectrum` in g on the grid.

Choices where the code text leaves room:

- "Not smaller than" is checked with a relative tolerance of 1e-9, so exact equality passes in
  floating point.
- The design spectrum is 5 % damped (2.3.4), so the record spectra are 5 % damped PSA.
- The code does not say which spectral quantity; PSA is the usual reading.

### Where a reference implementation differs from the code text

The code text wins; seisgate follows it.

| Item | TBDY 2018 text | SelectionEarthquake (muhammedsural/SelectionEarthquake) |
|------|----------------|----------------------------------------------------------|
| number of records | at least eleven records or record sets (2.5.1.3) | `SelectionConfig(num_records=22, ...)` by default |
| per station limit | none | `max_per_station` |
| spectrum compliance | mean (SRSS) spectrum against the design spectrum (2.5.2.1) | not checked; its README leaves spectra and scaling out of scope |
| per earthquake limit | at most three (2.5.1.3) | `max_per_event=3`, the same |

## Selection algorithm

`seisgate.selection.select.select(request, creds, providers=None, uploaded=())`, async. It returns a
`SelectionOutcome`: the `SelectionResult` plus the scaled records in memory, for downloads.

**Request (`SelectionRequest`):**

- `target`: one of `{sds, sd1}`, `{ss, s1, site_class}` (TBDY 2018) or `{periods, ordinates,
  units}` (user spectrum); `tl` defaults to 6 s.
- `analysis`: `2D` or `3D` (default `3D`).
- `tp` or `period_range`.
- `set_size` (default 11) and `max_per_event` (default 3).
- `factor_bounds` (default 0.25 to 4.0).
- `prefilter`: time window, magnitude, epicentral distance and Vs30 ranges.
- `scenario`: magnitude, distance and Vs30 to rank against; each defaults to the midpoint of
  its prefilter range.
- `providers`, `fetch_budget` (an int, or one per provider) and `method` (`lsq` or `linear`).
  `providers` may be empty when uploaded records are given.

**Uploaded records** (`uploaded`; the API's multipart `uploaded_records`, the CLI's `--records`):
records imported from an import provider's archive (PEER time series ZIPs). They join the
candidate pool as candidates of their provider (`peer`) with every prefilter field applied
locally, are ranked with the others, and need no fetch, so no fetch budget or provider call
applies to them (a note says how many there were). PEER records carry no origin time and no
epicentral distance, so a time or distance prefilter removes them, and the distance term of the
closeness costs the missing value penalty; filter by Rjb or Rrup on PEER's site before
downloading. An import provider named in `providers` is refused.

**Steps, in order:**

1. **Search.** Each provider is searched with the prefilter fields it supports (manifest
   `supported_query_fields`). Fields it does not support are not sent; they are applied
   locally to the returned metadata, the candidates they remove are listed as `filtered` with
   the reason, and a note says which fields were applied locally. A search error is reported
   in `provider_errors`, and the other providers continue.
2. **Rank** by `closeness` (lower is closer):
   `|M - M0| / 0.5 + |ln((R + 1) / (R0 + 1))| + |ln(Vs30 / Vs30_0)|`.
   - A term counts only when the scenario sets it; a missing record value costs 1.0.
   - One unit of mismatch is 0.5 magnitude units, or a factor e in distance (R in km,
     epicentral) or in Vs30.
   - Ties are broken by provider and then record id, so the ranking is deterministic.
3. **Fetch**, per provider in rank order, at most the fetch budget (below). A rate limit or
   authentication refusal ends fetching from that provider and is reported. Nothing is retried.
   Other provider errors (not found, changed format) drop that candidate only.
4. **Spectra.** 5 % damped PSA (`processing.spectra.response_spectrum`) on `period_grid` of the
   period range. 2D uses each horizontal component, 3D both horizontals. Every spectrum's P4
   step is listed in `spectra_steps`.
5. **Individual factors**:
   - 2D: `scale_factor` of each horizontal component against the target; the component with
     the lower misfit represents the record.
   - 3D: `scale_factor_srss` against 1.3 x target.

   Records whose factor falls outside `factor_bounds` are dropped with the factor in the
   reason.
6. **Greedy assembly.** Records are taken in order of individual misfit (rounded to 1e-9, then
   rank), skipping a record when its earthquake already has `max_per_event` members, until
   `set_size` is reached. Then the TBDY 2018 compliance check runs.
   - **Common factor rule:** if the spectrum rule (2.5.2.1) fails, every factor is multiplied
     by the same factor `k = required ratio / controlling ratio` (times 1 + 1e-12). Because
     the mean spectrum is linear in the factors, this is the smallest uniform raise that
     passes. The compliance check runs again and the note gives k.
   - Final factors outside the bounds after the raise are flagged (`within_bounds: false`),
     not hidden.
7. **Result** (`SelectionResult`):
   - `selected`: provider, record id, event, station, magnitude, distance, components,
     individual and final factor, misfit.
   - `common_factor` and the `compliance` report.
   - `status`: `pass`, `fail`, or `insufficient set` when fewer than `max(set_size, 11)`
     records could be assembled.
   - `candidates`: every candidate with its rank, closeness and status (`selected`,
     `dropped`, `not fetched`, `filtered`), and why it was dropped.
   - `provider_calls` (search and fetch calls, fetch budget and limit per provider),
     `provider_errors`, and `notes`.

The scaled records (`apply_scale`, step `scale` with the final factor) are in
`SelectionOutcome.scaled_records` for the AT2 download.

## Provider limits and fetch budget

- Selection downloads records, so it is bounded by what providers allow. The most records
  seisgate fetches from a provider for one selection is its **fetch limit**: the manifest field
  `fetch_limit`, taken from the provider's `known_limits`.
  - **TADAS:** `fetch_limit: 10`, from "Guest access: at most 10 records per download
    request". seisgate downloads one record per request, and applies the limit per selection,
    the stricter reading.
  - A provider without a documented limit gets seisgate's conservative `DEFAULT_FETCH_LIMIT =
    10` (ESM documents only "1000 data per request").
- The request's `fetch_budget` defaults to the limit. A larger budget is refused before any
  provider request with 400 `limit_exceeded`. The sum
  over all providers may not exceed `max_fetch_total` (50, `SEISGATE_MAX_FETCH_TOTAL`). A budget smaller than the set size is reported up front: "this provider alone
  cannot complete the set".
- One TADAS fetch is one guest login plus one download (docs/providers/tadas.md);
  `provider_calls` counts fetch calls.
- Refusals are passed through, never retried, and end fetching from that provider for the
  request. A partial result is still a result, with status `insufficient set`.
- Credentials come from the request headers and are passed to every listed provider. Providers
  that need different accounts need separate selections.

## API

`src/seisgate/api/routes/selection.py`. The errors are the usual seisgate error JSON
(`ProcessingError` 400, provider errors as mapped, 422 for bodies that do not match, 413 above
the 50 MB upload limit shared with the processing routes).

| Route | Body | Response |
|-------|------|----------|
| `POST /target-spectrum` | `{"target": {sds, sd1} or {ss, s1, site_class} or {periods, ordinates, units}, "periods": [...]}` (default T = 0 plus the 110 period grid) | `{units: "g", target, periods, horizontal, vertical, vertical_target}`; `vertical` is null beyond TLD (2.3.5) and absent for user spectra |
| `POST /scale` | one record source (`record` as Record JSON, `at2` as AT2 text, or `provider` and `record_id`, credentials from the `X-Provider-*` headers), `target`, `tp` or `period_range`, `analysis` (`2D`: one component, default the first horizontal or `component`; `3D`: SRSS of both horizontals against 1.3 x target), `method`, `output` | `output: factor` (default): `{scale: {factor, misfit, ...}, target, components}`; `record`: the same plus the scaled Record (step `scale`); `at2`: the scaled record in g as AT2 (one file, or a ZIP for several components), factor in the `X-Seisgate-Scale-Factor` header |
| `POST /select` | a `SelectionRequest` (Selection algorithm) plus `download: "at2"` optionally; credentials from the headers | `SelectionResult` JSON, or with `download: at2` a ZIP of every selected record scaled by its final factor, in g, one AT2 file per component, and `manifest.json` (status, period range, common factor, target, per record factors and file names, compliance report, notes, provider errors); status in `X-Seisgate-Selection-Status` |

AT2 holds acceleration in g, so scaled records are converted to g for AT2 with an explicit
`units` step that appears in their provenance. Uploaded records report provider `upload`.

### CLI

```
seisgate target-spectrum --sds 1.2 --sd1 0.5 [--period 0.2 --period 1.0 ...]
seisgate target-spectrum --ss 1.0 --s1 0.3 --site-class ZC
seisgate select --provider tadas --sds 1.2 --sd1 0.5 --analysis 3D --tp 1.0 \
    --start 2023-02-06T01:00:00 --end 2023-02-06T02:00:00 --min-magnitude 7 --max-magnitude 8 \
    --max-distance 60 --set-size 11 --budget 10 [--json result.json]
seisgate select --records UnscaledAccRecord12345.zip --sds 1.2 --sd1 0.5 --tp 1.0
```

- `target-spectrum` prints the corner periods and a table of T, Sae and SaeD (g); "-" means
  SaeD is not defined there (beyond TLD).
- `select` prints the selected records (provider, record, event, M, R, final factor, misfit),
  the status, the controlling period and ratio, the common factor, the provider calls against
  budget and limit, and every note and provider error. `--json` writes the full
  SelectionResult.
- Credentials can be given with `--username`, `--password`, `--token`; they are never stored.
- `--records` (repeatable) adds the records of a PEER time series ZIP you downloaded to the
  pool; `--provider` may then be left out.

## Verification

### TBDY 2018 ordinates: hand computed against seisgate

The hand values are worked from Eq. (2.2), (2.3), (2.5), (2.6) and Tables 2.1 and 2.2, and are
the expected values of `tests/selection/test_target.py`. TA and TB for SDS 1.2, SD1 0.5 are
1/12 s and 5/12 s; for SDS 0.6, SD1 0.2 they are 1/15 s and 1/3 s. Ordinates are in g.

| Parameters | Spectrum | T | Hand | seisgate | Difference |
|------------|----------|---|------|----------|------------|
| SDS 1.2, SD1 0.5 | Sae | 0 | 0.4 x 1.2 = 0.48 | 0.48 | 0 |
| SDS 1.2, SD1 0.5 | Sae | TA = 0.083333 s | SDS = 1.2 | 1.2 | 0 |
| SDS 1.2, SD1 0.5 | Sae | TB = 0.416667 s | SDS = 1.2 | 1.2 | 0 |
| SDS 1.2, SD1 0.5 | Sae | 1.0 s | SD1 / 1 = 0.5 | 0.5 | 0 |
| SDS 1.2, SD1 0.5 | Sae | TL = 6 s | 0.5 / 6 = 0.083333 | 0.0833333 | 0 |
| SDS 1.2, SD1 0.5 | Sae | 8 s | 0.5 x 6 / 64 = 0.046875 | 0.046875 | 0 |
| SDS 0.6, SD1 0.2 | Sae | 0 | 0.24 | 0.24 | 0 |
| SDS 0.6, SD1 0.2 | Sae | TA = 0.066667 s | 0.6 | 0.6 | 0 |
| SDS 0.6, SD1 0.2 | Sae | TB = 0.333333 s | 0.6 | 0.6 | 0 |
| SDS 0.6, SD1 0.2 | Sae | 1.0 s | 0.2 | 0.2 | 0 |
| SDS 0.6, SD1 0.2 | Sae | TL = 6 s | 0.2 / 6 = 0.033333 | 0.0333333 | 0 |
| SDS 0.6, SD1 0.2 | Sae | 8 s | 0.2 x 6 / 64 = 0.01875 | 0.01875 | 0 |
| SDS 1.2, SD1 0.5 | SaeD | 0 | 0.32 x 1.2 = 0.384 | 0.384 | 0 |
| SDS 1.2, SD1 0.5 | SaeD | TAD = 1/36 s | 0.8 x 1.2 = 0.96 | 0.96 | 0 |
| SDS 1.2, SD1 0.5 | SaeD | TBD = 5/36 s | 0.96 | 0.96 | 0 |
| SDS 1.2, SD1 0.5 | SaeD | 1.0 s | 0.96 x (5/36) = 0.133333 | 0.133333 | 0 |
| SDS 1.2, SD1 0.5 | SaeD | TLD = 3 s | 0.96 x (5/36) / 3 = 0.044444 | 0.0444444 | 0 |
| Table 2.1 | FS | ZD, SS = 0.50 | 1.4 | 1.4 | 0 |
| Table 2.1 | FS | ZD, SS = 0.60 (interpolated) | 1.4 - 0.2 x 0.1/0.25 = 1.32 | 1.32 | 0 |
| Table 2.1 | FS | ZE, SS = 0.25 | 2.4 | 2.4 | 0 |
| Table 2.2 | F1 | ZE, S1 = 0.30 | 2.8 | 2.8 | 0 |
| Table 2.2 | F1 | ZE, S1 = 0.45 (interpolated) | 2.3 | 2.3 | 0 |
| Table 2.2 | F1 | ZC, S1 = 0.60 | 1.4 | 1.4 | 0 |

### Synthetic selection

`tests/selection/test_select.py` uses a fake provider. Every record is an exact multiple a of
one synthetic base signal, and the target is that base's PSA on the scaling grid, so each
record's spectrum is exactly a times the target. The tests check:

- **Expected set and factors:** the expected 11 records, with factors 1/a (3D: 1.3 /
  (sqrt(2) a)) to 1e-9.
- **Compliance:** passes at ratio 1.0 (2D) or 1.3 (3D).
- **Per earthquake limit:** respected.
- **Fetch budget:** respected exactly, counting the fake provider's fetch calls; never above
  the provider limit.
- **Refusals:** a rate limit is reported and not retried (4 calls, then stop).
- **Factor bounds:** an out of bounds factor is dropped with its value.
- **Common factor:** the minimal raise makes a deficient set pass at exactly the required
  ratio.
- **Local prefilter:** unsupported prefilter fields are applied locally.

### One bounded live selection on TADAS (2026-10-21)

`tests/live/test_live_selection.py`, run once with `SEISGATE_RECORD_SELECTION=1`. The recorded
SearchResult (`selection/tadas_kahramanmaras_search.json`) and SelectionResult
(`tadas_kahramanmaras_result.json`) are in the private folder and are replayed offline by
`tests/real/test_real_selection.py`, which re-ranks from the recorded search without fetching and
reproduces the live ranks for all 26 candidates.

The repository's own replay (`tests/selection/test_select_replay.py`) is synthetic: 26 invented
rows over two invented events, with the records behind them, written by
`tools/make_selection_synthetic_fixtures.py`. It uses the same request and exercises the ranking,
three refused downloads, the limit of 3 per earthquake, the factor bounds and the common factor; its
set, factors and controlling period are pinned in the test.

Measured on real records (private folder, not in the repository). Data: AFAD, Turkish
Accelerometric Archive, network TK, doi:10.7914/SN/TK (full
citations: [ATTRIBUTION.md](../ATTRIBUTION.md)).

**Scenario and target:**

- Event window: Kahramanmaraş, 6 February 2023, 00:00-23:59:59 UTC, which covers the
  Mw 7.7 (01:17) and Mw 7.6 (10:24) events.
- Prefilter: Mw 7.0-8.0, Repi 0-60 km. Ranking scenario: Mw 7.5, R = 30 km (the prefilter
  midpoints).
- Analysis 3D, Tp = 1.0 s (range 0.2-1.5 s), set size 11, fetch budget 10 (the TADAS limit).
- Target: SDS = 1.2, SD1 = 0.5. These are illustrative user values, not a site hazard result.

**Requests to TADAS:** 1 search (one guest login plus one search request) and 10 fetches (one
guest login plus one download each). That is 22 HTTP requests, with no retries.

**Outcome:**

- The search returned 26 records. The 10 best ranked were fetched:
  - 7 downloaded.
  - 3 were refused by TADAS as "no downloadable record" (Result 106: 20230206011732_4626,
    _4620, _4619), reported and not retried.
- Of the 7, two were dropped by the per earthquake limit (event 17966 already had 3), and 5
  record sets were selected.
- Status: **insufficient set** (5 of 11; 2.5.1.3 not met). As the request already warned, a
  budget of 10 cannot reach 11 from TADAS alone.
- With the individual factors, the mean SRSS spectrum was 0.9941 x the target at 0.341 s,
  against the required 1.3. Every factor was multiplied by the common factor 1.3077, after
  which the controlling ratio is 1.3000 at **T = 0.341 s**. All final factors are within
  0.25-4.

| Record (TADAS) | Event | Station | Individual factor | Final factor | Misfit (log RMS) |
|----------------|-------|---------|-------------------|--------------|------------------|
| 20230206011732_4621 | 17966 | 4621 | 1.402 | 1.833 | 0.151 |
| 20230206011732_4625 | 17966 | 4625 | 0.941 | 1.231 | 0.174 |
| 20230206011732_2712 | 17966 | 2712 | 0.629 | 0.823 | 0.216 |
| 20230206102447_4611 | 17969 | 4611 | 2.603 | 3.403 | 0.272 |
| 20230206102447_4631 | 17969 | 4631 | 0.962 | 1.259 | 0.293 |

## Not in scope

- Spectral matching, wavelet adjustment and artificial or simulated records: seisgate scales
  recorded motions by amplitude only. TBDY 2018 allows simulated records (2.5.1.2), spectral
  matching (2.5.3) and conditional mean spectra (2.5.2.2); none of these is implemented.
- Site specific spectra (2.4) and site response analysis (ZF, 16.5): a site specific spectrum
  can be given as a user spectrum, but the 90 % floor of 2.4.1.2 is not checked.
- Isolated buildings (14.14.4.2): the period range may differ; pass it as `period_range`.
- The AFAD hazard map service (TDTH, https://tdth.afad.gov.tr): the target spectrum parameters
  (SDS, SD1, or Ss, S1 and site class) are yours to supply. The hazard map could become a
  provider later.
