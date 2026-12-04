# Processing

seisgate's processing core lives in `src/seisgate/processing/`. It uses numpy and scipy only:
obspy, gmprocess and eqsig were read for ideas, none is a dependency, and no code is copied.
It covers provenance, units, baseline, filter, resample, integration, peaks, response spectra,
intensity measures, export, the `seisgate process` CLI and the processing API routes.

Design rules:

1. Every operation is a pure function on a TimeSeries or a Record and returns a new object;
   inputs are never mutated.
2. On a Record, every operation appends one `ProcessingStep` (`source: seisgate`) to
   `Record.processing`. Provider parsers add the provider's own steps first
   (`source: provider`).
3. Double processing guard: baseline and filter refuse to repeat what the provider already
   did unless `force` is set (below).
4. numpy and scipy only.
5. Units are explicit: converting is the `units` operation, and nothing converts implicitly.

| Module | Contents |
|--------|----------|
| `processing/provenance.py` | building steps, applying an operation to a Record, the guard |
| `processing/units.py` | `convert` |
| `processing/baseline.py` | `remove_mean`, `detrend_linear`, `detrend_polynomial` |
| `processing/filter.py` | `butterworth` |
| `processing/resample.py` | `resample` |
| `processing/integrate.py` | `integrate` |
| `processing/peaks.py` | `peak_values` |
| `processing/export.py` | `to_at2`, `from_at2`, `to_csv`, `to_json`, `from_json` |
| `processing/spectra.py` | `response_spectrum`, `response_spectra`, `DEFAULT_PERIODS` |
| `processing/intensity.py` | `arias_intensity`, `significant_duration`, `cav`, `intensity_measures` |
| `processing/pipeline.py` | operation strings (`filter:bandpass,0.1,25`), `run`, and `ProcessRequest` / `process` shared by the CLI and the API |
| `api/routes/process.py` | `POST /process/{provider}/{record_id}`, `POST /process` |

## Provenance model

Every `Record` carries `processing: list[ProcessingStep]`, oldest first. A step records:

| Field | Meaning |
|-------|---------|
| `operation` | `baseline`, `filter`, `units`, `resample`, `integrate`, ... |
| `parameters` | the operation's parameters (method, corner frequencies, order, factor, ...) |
| `source` | `provider` (done by the provider before download, read from its header) or `seisgate` |
| `library`, `library_version` | the code that did it (`scipy 1.x` for seisgate steps; empty for provider steps) |
| `timestamp` | when seisgate applied it (UTC); empty for provider steps, whose time is unknown |
| `components` | the components the step applies to; empty means all |
| `note` | a short human readable note (for provider steps, the provider's own processing text) |

Provider parsers create the first steps from what the provider's header says was already
done:

| Provider | Header keys | Steps |
|----------|-------------|-------|
| TADAS (asc2) | `BASELINE_CORRECTION`, `FILTER_TYPE`, `FILTER_ORDER`, `LOW_CUT_FREQUENCY_HZ`, `HIGH_CUT_FREQUENCY_HZ`, `PROCESSING` | `baseline` (`BASELINE REMOVED`), `filter` (Butterworth, order 1, 0.025-40 Hz on record_one) |
| ESM (DYNA 1.2) | the same DYNA keys | `baseline` (`BASELINE REMOVED`), `filter` (Butterworth, order 2, 0.030-40 Hz on record_one) |
| PEER (import) | none in the files; `Lowest Useable Frequency (Hz)` of `_SearchResults.csv` | `baseline` and `filter` (processed by PEER, NGA-West2 processing; filter corners per record in the NGA-West2 flatfile, lowest usable frequency from the CSV) |

A step is created only when its header field is filled, so raw (unprocessed) downloads carry
no provider steps.

PEER ZIPs hold only processed records, so every imported PEER record carries both steps.
A record may also carry `provider_series`: velocity and displacement the provider delivered
with the acceleration (PEER VT2 and DT2, in cm/s and cm). They describe the record as
delivered, so every processing operation drops them from its result; integrate the processed
acceleration to get matching velocity and displacement.

## Units

`Units` (`seisgate.models.record`) names every sample unit and its `quantity`:

| Quantity | Units | SI factor |
|----------|-------|-----------|
| acceleration | `g`, `m/s2`, `cm/s2`, `gal` | 9.80665, 1, 0.01, 0.01 |
| velocity | `m/s`, `cm/s` | 1, 0.01 |
| displacement | `m`, `cm` | 1, 0.01 |

- g is standard gravity, 9.80665 m/s2 (`STANDARD_GRAVITY`). gal is an alias of cm/s2 and
  converts with factor 1.
- `seisgate.processing.units.convert(data, to)` takes a TimeSeries or a Record. On a Record it
  converts every component and appends a `units` step with `{"from": [...], "to": ...}`.
- Converting between quantities (`cm/s2` to `cm/s`) raises `ProcessingError` (400). Moving
  from acceleration to velocity is integration, not a unit conversion.
- Nothing converts implicitly: provider parsers keep the units of the file (`cm/s^2` for
  TADAS and ESM), and every other operation keeps the units it is given.
- `AccelerationUnits` is the P0 name of the same enum, kept as an alias.

## Baseline

`seisgate.processing.baseline`:

| Function | Removes | Step parameters |
|----------|---------|-----------------|
| `remove_mean(data, force=False)` | the mean (polynomial order 0) | `{"method": "mean", "order": 0}` |
| `detrend_linear(data, force=False)` | the least squares straight line (order 1) | `{"method": "linear", "order": 1}` |
| `detrend_polynomial(data, order, force=False)` | the least squares polynomial, order 0 to 10 | `{"method": "polynomial", "order": n}` |

The polynomial is fitted against the sample times with `numpy.polynomial.Polynomial.fit`,
which maps time onto [-1, 1] so high orders stay well conditioned, and is then subtracted. On a
Record the double processing guard applies (below).

## Filter

`seisgate.processing.filter.butterworth(data, kind, corners, order=4, zero_phase=True,
taper=0.05, force=False)`:

- `kind`: `lowpass` or `highpass` (one corner in Hz) or `bandpass` (`(low, high)` in Hz).
- Design: `scipy.signal.butter(order, ..., fs=1/dt, output="sos")`, second order sections
  rather than transfer function coefficients, which stay stable at low corners.
- `zero_phase=True` (default): `sosfiltfilt`, forward and backward. There is no phase shift,
  but the magnitude response is squared, so the effective order is twice `order`.
  `zero_phase=False`: `sosfilt`, causal and single pass.
- Taper: `scipy.signal.windows.tukey(npts, alpha=taper)` multiplies the record before
  filtering. `taper` is the fraction of the record inside the cosine tapers, half at each end
  (0.05 tapers 2.5 % at each end); 0 disables it.
- Validation: corners must be positive and strictly below the Nyquist frequency `0.5/dt`, and
  bandpass corners must be increasing. Otherwise `UnsupportedParameter` (400, parameter
  `corners`) explains which corner and which Nyquist frequency. Order is 1 to 10, taper 0 to 1.
- Step parameters: `type`, `kind`, `corners_hz`, `order`, `zero_phase`, `taper`,
  `taper_window`, `implementation`; library `scipy`.
- On a Record the double processing guard applies (below): TADAS and ESM records carry a
  provider `filter` step, so filtering them needs `force=True`.

## Resample

`seisgate.processing.resample.resample(data, dt_new)`:

- Factor: `dt_new / dt` must equal `down / up` for integers up to 1000, within 1e-9 relative
  (`fractions.Fraction.limit_denominator`). Otherwise `ProcessingError` (400). 0.005 s to
  0.01 s is up 1, down 2.
- `scipy.signal.resample_poly(x, up, down, window=h)`, with an anti alias FIR `h` of seisgate's
  own design: `firwin(2 * 32 * max(up, down) + 1, 1 / max(up, down), window=("kaiser", 12))`,
  cutoff at the lower of the two Nyquist frequencies. For a factor 2 that is 129 taps, with
  passband deviation at most 1e-6 up to 0.8 of the lower Nyquist frequency and -122 dB in the
  stopband.
- Why not scipy's default: resample_poly's default filter (41 taps, Kaiser beta 5 for a
  factor 2) has about 1e-3 passband ripple. Up-and-back resampling then misses the original by
  9e-4 relative, against 3e-7 with the filter above (measured on the test signal).
- Step parameters: `dt_from`, `dt_to`, `up`, `down`, `anti_alias_filter` (design, taps,
  window, cutoff), `implementation`; library `scipy`.
- Resampling is not guarded: providers do not resample, and a resample step does not change
  frequency content below the new Nyquist frequency.

## Integration and peaks

`seisgate.processing.integrate.integrate(data)` integrates by cumulative trapezoid
(`scipy.integrate.cumulative_trapezoid`, first sample 0):

| From | To |
|------|----|
| `m/s2` | `m/s` |
| `cm/s2`, `gal` | `cm/s` |
| `m/s` | `m` |
| `cm/s` | `cm` |

Acceleration in `g` has no velocity unit, so integrating it raises `ProcessingError` and asks
for an explicit `units` conversion to m/s2 or cm/s2 first. Displacement cannot be integrated.
The step is `integrate` with `from`, `to`, `method` and `initial_value`.

`seisgate.processing.peaks.peak_values(record, velocity_baseline="mean")` returns, per
component, PGA, PGV and PGD. Each has `value` (largest absolute sample), `signed_value`,
`time_s` (seconds after the first sample) and `units`:

- PGA comes from the acceleration as given.
- PGV is the peak of the integrated acceleration.
- PGD is the peak of the integrated velocity. With `velocity_baseline="mean"` (the default)
  the velocity's mean is removed first, so a small acceleration offset does not grow into a
  displacement drift; `"none"` skips that.
- Units follow the record: cm/s2, cm/s, cm or m/s2, m/s, m. A record in g reports PGA in g and
  PGV and PGD in m/s and m.
- It is a measurement, so it appends no step; the result carries a `method` description.

Values on the real records (velocity mean removed; `"none"` gives the same numbers to the
digits shown, because both providers deliver band-passed records):

Measured on real records (private folder, not in the repository). Data: AFAD, Turkish
Accelerometric Archive, network TK, doi:10.7914/SN/TK; ESM 3.0, doi:10.13127/esm.3
(full citations: [ATTRIBUTION.md](../ATTRIBUTION.md)).

| Record | Component | PGA (cm/s2, s) | PGV (cm/s, s) | PGD (cm, s) |
|--------|-----------|----------------|---------------|-------------|
| TADAS 4615 | H1 | 583.449 at 27.92 | 150.55 at 28.08 | 114.89 at 29.55 |
| TADAS 4615 | H2 | 550.864 at 27.53 | 130.00 at 27.67 | 62.19 at 51.47 |
| TADAS 4615 | V | 661.107 at 27.52 | 77.30 at 27.32 | 41.42 at 29.17 |
| ESM TK.4615 | H1 | 584.705 at 35.34 | 152.18 at 35.50 | 108.67 at 36.97 |
| ESM TK.4615 | H2 | 571.287 at 35.05 | 131.38 at 35.09 | 62.68 at 58.88 |
| ESM TK.4615 | V | 665.085 at 34.94 | 78.05 at 34.73 | 41.27 at 36.58 |

The peak times differ by about 7.4 s between the providers because their windows start at
different times (TADAS 01:17:14, ESM 01:17:07.365). AFAD's own PGV and PGD for this record, from
its search row, agree with seisgate's H1 values within 0.14 % and 0.004 %.

## Response spectra

`seisgate.processing.spectra.response_spectrum(ts, periods=None, damping=0.05, method="exact",
beta=0.25, gamma=0.5, input_interpolation="bandlimited")` returns a `ResponseSpectrum` for one
acceleration component; `response_spectra(record, ...)` returns one per component. In the API the
options are `spectrum.method` and `spectrum.input_interpolation` of a process request. Selection,
scaling and `POST /scale` always use the defaults.

- **Equation.** `u'' + 2 zeta w u' + w^2 u = -ag` for a unit mass oscillator, at rest at the
  first sample.
- **Method `exact` (default).** The recurrence of Nigam and Jennings (1969): the closed solution
  of the oscillator under acceleration that is linear between its points, stepped from point to
  point. It has no period or amplitude error of its own for such an input. The coefficients
  depend only on the period, the damping and the step; seisgate takes them from the exponential of
  the 4 x 4 system augmented with the load and its slope, because their textbook form cancels
  (as 1/(w h)^3) at long periods.
- **Implementation.** One pass through time with arrays over periods. Per input interval the state
  advances with the coefficients of the whole interval; the states at the subdivision points
  follow from the state at its start and the input points inside it, by matrix products, in chunks
  of 2048 intervals. A test checks the result against the textbook closed form evaluated on the
  whole subdivided input (relative 1e-6).
- **Subdivision.** The response peak falls between the samples, so every interval is divided into
  n equal steps and the response is evaluated at each. n is a power of two per period band: the
  smallest that gives at least 64 steps per period, at most 64 per sample:

  | Band, dt 0.01 s | Band, dt 0.005 s | n |
  |-----------------|------------------|---|
  | T >= 0.64 s | T >= 0.32 s | 1 |
  | 0.32 to 0.64 s | 0.16 to 0.32 s | 2 |
  | 0.16 to 0.32 s | 0.08 to 0.16 s | 4 |
  | 0.08 to 0.16 s | 0.04 to 0.08 s | 8 |
  | 0.04 to 0.08 s | 0.02 to 0.04 s | 16 |
  | 0.02 to 0.04 s | 0.01 to 0.02 s | 32 |
  | T < 0.02 s | T < 0.01 s | 64 |

  The 64 comes from the error bounds, not from the comparison with pyrotd: at 64 steps per period a
  peak is read at most 1 - cos(pi/64) = 0.12 % low, and straight lines between the steps damp the
  input at the oscillator's own frequency by at most (pi/64)^2/3 = 0.08 %. With 10 steps (a rule of
  dt > T/10 only) these bounds would be 4.9 % and 3.3 %. At 64 steps per sample the highest
  frequency of the record (Nyquist) has 128 steps per cycle, and an oscillator shorter than that
  only follows the input.
- **Input between the samples** (`input_interpolation`).
  - `bandlimited` (default): the record is upsampled by n with seisgate's band limited FIR
    (`resample_poly`, the anti alias filter of `resample.py`) and is linear between the finer
    points.
  - `linear`: straight lines between the original samples. Exact for that input, but a straight
    line is a low pass filter of the record (sinc^2: -3.3 % at 10 Hz, -19 % at 25 Hz for 100 Hz
    data), so short period ordinates come out low.

  The default is the one that agrees with pyrotd on the verification set: `bandlimited` differs by
  at most 0.24 % (dt 0.01 s) and 0.17 % (dt 0.005 s), `linear` by up to 3.53 % and 0.91 % (and by
  up to 2.62 % and 0.69 % within 0.1-4 s).
- **Method `newmark`.** Newmark beta with average acceleration (beta 1/4, gamma 1/2) by default,
  unconditionally stable; any beta, gamma can be passed. It is kept, unchanged, as an option for
  comparison with codes that use it. The update is a linear time invariant recurrence on (u, v),
  `M x[n+1] = N x[n] + P0 p[n] + P1 p[n+1]` with `p = -ag`, built once per period
  (`scipy.signal.ss2tf`) and run with `scipy.signal.lfilter`. The input is upsampled band limited
  by `n = ceil(40 dt / T)` when `dt > T/40`. `newmark_reference` is the textbook time loop; a test
  checks the two agree within 1e-9 (measured 3.3e-12). Only `bandlimited` is accepted.
- **Why Newmark's error is larger.** Average acceleration lengthens the period by
  (w dt)^2 / 12: 0.21 % at 40 steps per period. That is small, but it moves the whole spectrum
  along the period axis. Where the spectrum is steep, at 5 % damping a narrow peak changes by many
  times its period shift, so ordinates come out up to 1.9 % off. The exact recurrence has no
  such shift.
- **Timing:** [performance.md](performance.md). Both methods take about the same time per
  component.
- **Default grid** (`DEFAULT_PERIODS`, 110 periods): 100 log spaced periods from 0.01 s to
  10 s, merged with the anchor periods 0.02, 0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0, 1.5, 2.0,
  3.0 and 4.0 s, sorted and unique. Any grid can be passed, including T = 0.
- **Outputs**, per period:
  - `sd` = max |u|
  - `sv` = max |u'| (true relative velocity)
  - `sa` = max |2 zeta w u' + w^2 u| (true absolute acceleration)
  - `psv` = w SD and `psa` = w^2 SD
- **T = 0** is handled explicitly: the oscillator is rigid, so SA = PSA = PGA exactly and
  SD = SV = PSV = 0.
- **Units.** SA and PSA are in the input acceleration unit. SV and PSV use the matching
  velocity unit, SD the matching displacement unit (cm/s and cm for cm/s2 or gal, m/s and m for
  m/s2). For input in g, SA and PSA are in g and SV, PSV, SD in m/s and m (computed in SI).
  Velocity or displacement input raises `ProcessingError`.
- **Measurement.** The record is not changed and gains no step. Each `ResponseSpectrum`
  carries the `step` describing how it was computed: method, input interpolation, damping, grid,
  the subdivision of every subdivided period and the implementation (beta and gamma for newmark).
- **Long periods.** For T much longer than the record, the oscillator mass stays still, so
  SD tends to PGD and PSA to w^2 PGD. On TADAS 4615, SD/PGD is 1.0027 (H1), 1.0018 (H2) and
  1.0032 (V) at T = 1000 s, and 1.0002 or less at 10^4 s. At 10 s, the end of the default grid,
  it is 1.25 to 1.87, because the record has energy there. True SA does not tend to w^2 PGD:
  at long periods it is dominated by the damping term 2 zeta w SV, which falls only as w.

## Intensity measures

`seisgate.processing.intensity`. These are measurements: they append no step, and the input
is never changed.

| Function | Result | Units |
|----------|--------|-------|
| `arias_intensity(ts)` | Ia = pi / (2 g) * integral a^2 dt, plus the Husid curve (running integral normalized to end at exactly 1, one value per sample) | always m/s: a is converted to m/s2 inside the computation, g = 9.80665 m/s2 |
| `significant_duration(ts, lo=0.05, hi=0.75)` | start, end and duration between the Husid curve first reaching `lo` and `hi`, linearly interpolated between samples | seconds after the first sample |
| `significant_duration_5_95(ts)` | the same for 5-95 % | s |
| `cav(ts)` | integral \|a\| dt | velocity unit matching the input: cm/s for cm/s2 or gal, m/s for m/s2 and g |
| `intensity_measures(record)` | per component PGA, PGV, PGD (as `peak_values`), Arias, D5-75, D5-95, CAV, each with its unit, plus a `method` description | as above |

Integrals use the trapezoid rule. A component that is all zeros has no Husid curve and raises
`ProcessingError`, as does velocity or displacement input.

Values on the 4615 records (velocity mean removed for PGV and PGD):

Measured on real records (private folder, not in the repository). Data: AFAD, Turkish
Accelerometric Archive, network TK, doi:10.7914/SN/TK; ESM 3.0, doi:10.13127/esm.3
(full citations: [ATTRIBUTION.md](../ATTRIBUTION.md)).

| Record | Component | Arias (m/s) | D5-75 (s) | D5-95 (s) | CAV (cm/s) |
|--------|-----------|-------------|-----------|-----------|------------|
| TADAS 4615 | H1 (HNN) | 5.789 | 25.29 (27.01-52.29) | 47.41 (27.01-74.42) | 3331.7 |
| TADAS 4615 | H2 (HNE) | 6.019 | 27.09 (27.49-54.58) | 47.56 (27.49-75.04) | 3431.5 |
| TADAS 4615 | V (HNZ) | 2.917 | 19.52 (25.97-45.49) | 37.43 (25.97-63.41) | 2151.2 |
| ESM TK.4615 | H1 | 5.495 | 22.35 (34.40-56.75) | 30.15 (34.40-64.55) | 2682.6 |
| ESM TK.4615 | H2 | 5.304 | 25.15 (34.88-60.03) | 29.98 (34.88-64.86) | 2658.5 |
| ESM TK.4615 | V | 2.886 | 13.79 (33.32-47.11) | 29.45 (33.32-62.77) | 1788.3 |

ESM's window is 80 s against TADAS's 120 s, and starts 6.6 s earlier. The ESM record ends
about 15 s after its 95 % point, so its Husid curve, and with it D5-95 and CAV, are cut
shorter. Arias intensity, dominated by the strong phase, agrees within 9 %.

## Export formats

`seisgate.processing.export`. Exports do not change data and append no step.

### PEER AT2

`to_at2(ts, header_lines, newline="\n")` writes one acceleration component in g, in the
layout of PEER's own files (verified byte for byte, see below):

```
PEER NGA STRONG MOTION DATABASE RECORD                          <- title (header_lines[0])
tadas 20230206013000_9901, 02/06/2023, 9901, HNN                <- event, date, station, channel
ACCELERATION TIME SERIES IN UNITS OF G                          <- written by seisgate
NPTS=  12000, DT=   .0100 SEC,                                  <- written by seisgate, padded to 75
   .1234567E-02  -.2345678E-02   .3456789E-02 ...               <- 5 values per line
```

- Header content:
  - `header_lines` holds the title and the event/station line. A single string is taken as
    the event/station line under the default title `PEER NGA STRONG MOTION DATABASE RECORD`.
  - `at2_description(record, component)` builds the event/station line PEER style:
    `<event id, else provider and record id>, <MM/DD/YYYY>, <station>, <channel>`. (PEER
    itself writes the date as M/D/YYYY without leading zeros and the component label without
    leading zeros, e.g. `Northern Calif-03, 12/21/1954, Ferndale City Hall, 44`; an imported
    PEER record keeps its own line in `raw.at2_headers`, so pass that to reproduce the file.)
  - The units line is always `ACCELERATION TIME SERIES IN UNITS OF G`.
  - The fourth line is `NPTS=<npts in 7>, DT=<dt in 8> SEC,` padded with spaces to 75
    characters, DT written PEER style (`.0050`, four decimals, no leading zero, more only when
    four would round).
- Values: Fortran `E15.7` as PEER writes it, without the leading zero (`   .1234567E-02`,
  `  -.1234567E+03`, zero as `   .0000000E+00`), five per line; every value line is 75
  characters, a last line with fewer values padded with spaces. Seven mantissa digits mean the
  format keeps values to 5e-7 relative.
- Line endings: PEER's files use CRLF. `to_at2` writes LF by default (a text mode file
  converts it on Windows: the CLI writes AT2 files that way, the API puts the text in its ZIP as
  returned) and CRLF with
  `newline="\r\n"`; the line ending is the only difference to PEER's bytes, by choice.
- Units: AT2 is defined in g. Other units raise `ProcessingError` asking for an explicit
  `units:to=g` first.
- Sources: the reader convention was first checked against EzGM's `read_nga`
  (`EzGM/utility.py`): four header lines, NPTS and DT from the fourth line by the `NPTS=`,
  `DT=` tokens (or a bare `<npts> <dt>` line in older files), values split on whitespace.

Verification against PEER (P3.4, 2026-10-22): every AT2 file of a real NGA-West2 time series
download (12 files, 4 records; the download stays outside the repository) was read with
`read_at2` and written back with `to_at2`. Differences found in the P4a writer and fixed:

| Item | PEER | P4a writer | Now |
|------|------|-----------|-----|
| NPTS field | `NPTS=   8000` (width 7) | `NPTS=  8000` (width 6) | width 7 |
| end of the NPTS/DT line | `SEC,` then spaces to 75 characters | `SEC`, no padding | `SEC,` padded to 75 |
| last value line with 1 to 4 values | padded with spaces to 75 characters | not padded | padded |
| line ending | CRLF | LF | LF by default, CRLF with `newline="\r\n"` |

Everything else already matched: title and units lines, the DT text (`.0050`, `.0100`), the
value format and field width (all 12 files' values reproduced exactly), five values per line,
no trailing spaces on lines 1 to 3, and a line ending after the last line. With
`newline="\r\n"` the output equals PEER's files byte for byte.
`tests/processing/test_at2_peer_layout.py` checks the same against the synthetic PEER fixture
(which keeps PEER's layout) and, when `SEISGATE_PEER_SAMPLE_ZIP` names a real download, against
every real AT2 file.

`read_at2(text)` reads one PEER AT2, VT2 or DT2 file into its four header lines, units, dt and
values (velocity `UNITS OF CM/S`, displacement `UNITS OF CM`; m/s and m spellings too).
`from_at2(text, component=H1, record_id=None)` reads that layout (and the older `<npts> <dt>`
fourth line) into a one-component Record with provider `at2`. The units come from the third
line (`UNITS OF G`, or cm/s2 or m/s2 spellings); the header lines are kept in `metadata.raw`.
`NPTS` must equal the number of values. The result has no provider steps, so the guard does
not apply to uploads.

### CSV

`to_csv(record)` writes a header row `time_s,H1 (cm/s2),H2 (cm/s2),V (cm/s2)` (units per
column), then one row per sample with the time in seconds. Values are written with Python
`repr`, so they are lossless. All components must share dt (resample first); shorter
components leave empty cells.

### JSON

`to_json(record)` is the canonical `Record` JSON (the same as the API returns), provenance
included. `from_json` reads it back; the round trip is exact.

## CLI

```
seisgate process <input> [--op OPERATION]... [--out PATH] [--format json|csv|at2] [--force]
```

- Input: a JSON Record (what the API returns, or `to_json`) or a PEER `.AT2` file (by
  extension).
- Operations run in the given order (`processing/pipeline.py`). All are parsed before any
  runs, so a typo fails before work starts:

| Operation | Example |
|-----------|---------|
| units | `units:to=g`, `units:cm/s2` |
| baseline | `baseline:mean`, `baseline:linear`, `baseline:polynomial,order=3` |
| filter | `filter:lowpass,25`, `filter:highpass,0.1`, `filter:bandpass,0.1,25`, options `order=4`, `taper=0.05`, `zero_phase=true` |
| resample | `resample:dt=0.01`, `resample:0.01` |
| integrate | `integrate` |

- `--force` is passed to the guarded operations (baseline, filter).
- Output: JSON (default), CSV, or AT2. AT2 holds one component, so a record with several
  components becomes `<stem>_H1.AT2`, `<stem>_H2.AT2`, `<stem>_V.AT2`. AT2 needs g, so
  `--op units:to=g` must come first.
- At the end the provenance is printed, one numbered line per step. Errors (`AlreadyProcessed`,
  invalid corners, irrational resampling factor, ...) print `error: <detail>` and exit with
  code 2; nothing is written.

Example on a TADAS record (already band-passed by AFAD, hence `--force`):

```
seisgate process record.json --op units:to=g --op baseline:linear     --op filter:bandpass,0.1,25 --op resample:dt=0.02 --out out.json --force
```

## API

`src/seisgate/api/routes/process.py`. Both routes use the same parser and executor as the
CLI (`processing/pipeline.py`: `run` for operation strings, `process` for a whole request).

| Route | Record source |
|-------|---------------|
| `POST /process/{provider}/{record_id}` | fetched through the provider; credentials from the `X-Provider-*` headers, used for this request only |
| `POST /process` | uploaded: JSON body `{"record": <Record JSON>}` or `{"at2": "<AT2 text>"}`, or multipart with a `file` part (`.AT2`, Record JSON, or a PEER time series `.zip` with a `record_id` part naming the RSN) and an optional `request` part (ProcessRequest as JSON text). The result's `metadata.provider` is `upload`, and the original provider name is kept in `metadata.raw.original_provider` |

Request body (`ProcessRequest`; for uploads, plus `record` or `at2`):

```json
{
  "operations": ["units:to=g", "baseline:linear", "filter:bandpass,0.1,25"],
  "outputs": ["record", "peaks", "intensity", "spectrum"],
  "force": true,
  "spectrum": {"periods": [0.1, 0.2, 1.0], "damping": 0.05, "method": "exact"}
}
```

- `operations` use the CLI syntax (see CLI) and run in order. `force` is passed to the
  guarded operations.
- `outputs` (default `["record"]`):
  - JSON outputs: `record` (canonical Record JSON with provenance), `peaks`, `intensity`,
    `spectrum` (one ResponseSpectrum per component; `spectrum.periods` empty or missing means
    the default grid).
  - File outputs: `at2`, `csv`.
- Response:
  - JSON outputs only: one JSON body (`ProcessResult`) with each output under its key and
    `provenance` always present.
  - A single file output: that file as a download (`Content-Disposition: attachment`). For
    AT2 the record must be in g, so add `units:to=g`.
  - Several files, or files plus JSON outputs: a ZIP. AT2 of a three component record is
    `<stem>_H1.AT2`, `<stem>_H2.AT2`, `<stem>_V.AT2`; JSON outputs requested alongside files
    go in as `result.json`.
  - File downloads carry the provenance in the `X-Seisgate-Provenance` header, a JSON list of
    one line per step.
- Errors (the usual seisgate error JSON):

| Condition | Status, error |
|-----------|---------------|
| unknown operation (the message lists the known ones), bad operation arguments, invalid corners, irrational resampling factor, wrong units for an output | 400 `ProcessingError` / `UnsupportedParameter` |
| baseline or filter the provider already applied, without `force` | 400 `AlreadyProcessed` |
| body that is not JSON, multipart without a `file` part | 400 `ProcessingError` |
| body that does not match `ProcessRequest` / `UploadRequest` (unknown field, unknown output, neither or both of `record` and `at2`) | 422 |
| provider failures | as the adapter maps them (404 `RecordNotFound`, 401, 429, 502, ...) |
| upload above 50 MB (`MAX_UPLOAD_BYTES`), by `Content-Length` or while streaming | 413 `PayloadTooLarge` |

Multipart parsing needs `python-multipart`, a runtime dependency.

## Double processing guard

TADAS and ESM deliver records that are already baseline corrected and band-pass filtered
(their provider steps). Filtering them again with other corners, or removing a baseline twice,
silently changes the record. So `baseline` and `filter` operations on a Record check its
provenance first:

- If a `source: provider` step with the same operation exists, the operation raises
  `AlreadyProcessed` (HTTP 400). The message names the provider step, e.g.
  `baseline refused: the provider already applied it (provider baseline: method=BASELINE
  REMOVED); set force=true to apply it again`.
- With `force=True` the operation runs, and its step parameters carry `"force": true` and
  `"overrides": "<the provider step>"`, so the provenance shows the deliberate double
  processing.
- Without a provider step (raw data, AT2 uploads) no guard applies.
- Calls on a bare TimeSeries have no provenance and therefore no guard; the API and CLI always
  work on Records.

Earlier seisgate steps do not trigger the guard: a user may detrend, filter and detrend again
on purpose.

## Verification

Tests (`tests/processing/`), with the tolerance each asserts and the value reached. The repository
runs them on synthetic signals and on the synthetic TADAS record 9901. With
`SEISGATE_REAL_FIXTURES_DIR` set, the rows naming TADAS 4615 also run on the real record, and the
values reached there are the ones shown.

Measured on real records (private folder, not in the repository). Data: AFAD, Turkish
Accelerometric Archive, network TK, doi:10.7914/SN/TK (full
citations: [ATTRIBUTION.md](../ATTRIBUTION.md)).

| Test | Asserts | Reached |
|------|---------|---------|
| unit round trips (g -> cm/s2 -> m/s2 -> gal -> g, velocity, displacement) | relative 1e-13 | passes |
| TADAS 4615 cm/s2 -> g, PGA against the P2b numbers / 980.665 | relative 1e-6 | passes |
| mean removal, linear and cubic detrend: residual mean and slope | 1e-10 | passes |
| 5 Hz lowpass (order 4, zero phase) on 0.5 Hz + 20 Hz tones | 0.5 Hz amplitude within 1 %, 20 Hz down > 40 dB | 0.5 Hz amplitude 0.99999999 (1e-8 off), 20 Hz down 98.5 dB |
| downsample 200 Hz -> 100 Hz, band limited signal | PGA within 0.5 % | passes |
| upsample 100 Hz -> 200 Hz -> 100 Hz | relative error < 1e-6 | passes (3e-7 with the seisgate FIR) |
| integrate 150 cm/s2, 0.5 Hz sine (dt 0.0005 s) to velocity and displacement | relative error < 1e-6 against the analytic integrals | 2.1e-7 (velocity), 2.1e-7 (displacement) |
| PGA of TADAS 4615 | equals the P2b numbers within 5e-4 cm/s2 | passes |
| AT2 round trip of TADAS 4615 in g (12000 samples per component) | relative 5e-7 (seven mantissa digits) | max 4.92e-7 (H1), 4.90e-7 (H2), 4.91e-7 (V) |
| AT2 layout | 4 header lines, 75 character data lines with 5 values, remainder on the last line | passes |
| CSV, JSON | header with units and 1 + npts rows; JSON round trip equal including provenance | passes |
| harmonic input (0.5 s, 100 cm/s2, smooth onset), SD at T = 0.5, 0.25, 1.0 s, 5 % damping, against the closed form steady state, both methods | within 1 % | exact 1.3e-5, 1.9e-5, 2.0e-5; newmark 1.3e-5, 2.7e-6, 1.5e-6 relative |
| rectangular pulse (0.5 s), undamped shock spectrum at T = 5, 2, 1.25, 0.5, 0.25 s, both methods | within 2 % | at most 1.3e-5 (exact), 1.9e-5 (newmark) relative |
| T = 0, both methods | SA = PSA = PGA exactly | passes |
| PSA = w^2 SD, PSV = w SD, both methods | 1e-12 relative | passes |
| newmark: lfilter path against the time loop | 1e-9 relative | 3.3e-12 |
| exact: against the textbook closed form on the subdivided input | 1e-6 relative | passes |
| PSA of the verification set (24 motions) against pyrotd | 1 % everywhere, 0.5 % for 0.1-4 s | 0.24 % at worst, mean 0.022 % |
| PSA of TADAS 4615 H1 against the pyrotd golden (below) | 2 % everywhere, 1 % for 0.1-4 s | exact: 0.12 % at worst (0.351 s), mean 0.02 % (newmark: 0.80 % at 0.163 s, mean 0.13 %) |
| TADAS 4615, PSA at T = 1000 s against w^2 PGD | within 0.5 % | 0.18 % to 0.32 % |
| Arias of 50 cm/s2 constant for 10 s (cm/s2, g, m/s2 input) | 1e-12 relative to pi/(2g) * 0.25 * 10 m/s | passes |
| D5-75, D5-95 of constant acceleration over 10 s | 7.0 s and 9.0 s | passes |
| CAV of a 30 cm/s2 pulse of 200 samples at 0.005 s | 30 cm/s, 1e-12 relative | passes |
| Husid curve of TADAS 4615 | non decreasing, ends at exactly 1.0 | passes |
| D5-95 of TADAS 4615 | finite, shorter than the 120 s record | 47.41 s (H1), 47.56 s (H2), 37.43 s (V) |

### TADAS vs ESM, station 4615, before and after resampling

`tests/providers/test_cross_tadas_esm.py`, on the real pair (behind `needs_real_fixtures`) and on a
synthetic pair rendered from one motion. The numbers below are the real pair's.

Measured on real records (private folder, not in the repository). Data: AFAD, Turkish
Accelerometric Archive, network TK, doi:10.7914/SN/TK; ESM 3.0, doi:10.13127/esm.3
(full citations: [ATTRIBUTION.md](../ATTRIBUTION.md)).

TADAS serves the record at dt 0.01 s and ESM at
0.005 s. ESM is resampled to 0.01 s
(up 1, down 2) and compared:

| Component | TADAS PGA (cm/s2) | ESM at 0.005 s | difference | ESM resampled to 0.01 s | difference |
|-----------|-------------------|----------------|------------|-------------------------|------------|
| H1 (HNN) | 583.449 | 584.705 | 0.21 % | 583.184 | 0.05 % |
| H2 (HNE) | 550.864 | 571.287 | 3.57 % | 571.197 | 3.56 % |
| V (HNZ) | 661.107 | 665.085 | 0.60 % | 665.114 | 0.60 % |

After resampling dt agrees (0.01 s; ESM 8000 samples) and every PGA stays within the 5 %
tolerance. Resampling barely moves the ESM peaks, so the remaining 3.6 % on H2 comes from the
two providers' different processing (high-pass 0.025 Hz order 1 vs 0.030 Hz order 2), not
from sampling.

### Verification set

`tools/spectrum_verification.py` defines it by rule, never by outcome: H1 of the default motion of
`tools/synthetic_motion.py` (60 s, 300 cm/s2) with seeds 1 to 12, each sampled at dt 0.01 s and
0.005 s (24 motions), 5 % damping, the default grid of 110 periods. No motion, seed or period may be
dropped. An earlier version compared one synthetic record whose seed had been chosen because it
passed; that golden and that seed were removed. The synthetic TADAS record 9901 now uses the seed that
follows from its station code, as the other synthetic stations do, and `synthetic 9901` is no
longer a spectrum reference.

The reference is pyrotd 0.6.1 (`tools/record_pyrotd_golden.py`, golden
`tests/fixtures/processing/psa_verification_set_pyrotd.json`). pyrotd is a frequency domain method:
FFT of the input, times the SDOF transfer function, inverse FFT. It is not a seisgate dependency: it
was installed with `pip --target` into a throwaway folder for one run and removed afterwards. The
golden uses its input zero padded x4 and max_freq_ratio 50 (next section).

**pyrotd against an independent closed form.** For seeds 1, 2 and 3 at dt 0.01 s, the same zero
padded input is interpolated to at least 512 points per period by padding its Fourier spectrum, and
the textbook closed form for piecewise linear acceleration is evaluated on it
(`python -m tools.spectrum_verification --closed-form`; neither pyrotd nor seisgate.processing
takes part). pyrotd differs by at most 0.085 % (0.933 s), 0.089 % (7.06 s) and 0.060 % (0.5 s), mean
0.016 %, 0.018 % and 0.015 %.

**Result** (absolute relative difference of the PSA from pyrotd, input `bandlimited`;
`python -m tools.spectrum_verification --method ...`). Asserted for `exact` on every motion:
1 % at every period, 0.5 % for 0.1 s <= T <= 4 s.

| Motion | exact: worst (at T) | exact: mean | exact: worst 0.1-4 s | newmark: worst (at T) | newmark: mean | newmark: worst 0.1-4 s |
|--------|---------------------|-------------|----------------------|-----------------------|---------------|------------------------|
| seed 1, dt 0.01 s | 0.153% (0.6579 s) | 0.029% | 0.153% | 1.440% (0.4037 s) | 0.172% | 1.440% |
| seed 2, dt 0.01 s | 0.172% (0.7055 s) | 0.027% | 0.172% | 0.931% (0.4329 s) | 0.157% | 0.931% |
| seed 3, dt 0.01 s | 0.151% (0.3275 s) | 0.026% | 0.151% | 1.745% (0.2009 s) | 0.195% | 1.745% |
| seed 4, dt 0.01 s | 0.168% (0.163 s) | 0.032% | 0.168% | 1.437% (0.4037 s) | 0.159% | 1.437% |
| seed 5, dt 0.01 s | 0.150% (0.6579 s) | 0.028% | 0.150% | 1.165% (0.4037 s) | 0.153% | 1.165% |
| seed 6, dt 0.01 s | 0.101% (0.4037 s) | 0.022% | 0.101% | 1.869% (0.4037 s) | 0.162% | 1.869% |
| seed 7, dt 0.01 s | 0.168% (0.3511 s) | 0.030% | 0.168% | 1.470% (0.2154 s) | 0.153% | 1.470% |
| seed 8, dt 0.01 s | 0.124% (0.8111 s) | 0.028% | 0.124% | 1.231% (0.2154 s) | 0.154% | 1.231% |
| seed 9, dt 0.01 s | 0.114% (0.3765 s) | 0.027% | 0.114% | 1.332% (0.1417 s) | 0.147% | 1.332% |
| seed 10, dt 0.01 s | 0.156% (0.7055 s) | 0.027% | 0.156% | 1.078% (0.6136 s) | 0.151% | 1.078% |
| seed 11, dt 0.01 s | 0.238% (0.6579 s) | 0.031% | 0.238% | 0.888% (0.5337 s) | 0.141% | 0.888% |
| seed 12, dt 0.01 s | 0.139% (0.7565 s) | 0.024% | 0.139% | 1.622% (0.231 s) | 0.146% | 1.622% |
| seed 1, dt 0.005 s | 0.146% (0.1748 s) | 0.017% | 0.146% | 0.866% (0.2154 s) | 0.096% | 0.866% |
| seed 2, dt 0.005 s | 0.082% (0.163 s) | 0.014% | 0.082% | 0.840% (0.2477 s) | 0.094% | 0.840% |
| seed 3, dt 0.005 s | 0.155% (0.3275 s) | 0.016% | 0.155% | 1.749% (0.2009 s) | 0.123% | 1.749% |
| seed 4, dt 0.005 s | 0.172% (0.163 s) | 0.020% | 0.172% | 0.977% (0.2 s) | 0.085% | 0.977% |
| seed 5, dt 0.005 s | 0.088% (0.2154 s) | 0.016% | 0.088% | 1.063% (0.2154 s) | 0.100% | 1.063% |
| seed 6, dt 0.005 s | 0.105% (0.4037 s) | 0.015% | 0.105% | 1.115% (0.231 s) | 0.095% | 1.115% |
| seed 7, dt 0.005 s | 0.172% (0.3511 s) | 0.018% | 0.172% | 1.474% (0.2154 s) | 0.080% | 1.474% |
| seed 8, dt 0.005 s | 0.081% (0.4037 s) | 0.016% | 0.081% | 1.235% (0.2154 s) | 0.095% | 1.235% |
| seed 9, dt 0.005 s | 0.118% (0.3765 s) | 0.017% | 0.118% | 0.780% (0.1417 s) | 0.085% | 0.780% |
| seed 10, dt 0.005 s | 0.110% (0.163 s) | 0.017% | 0.110% | 0.828% (0.2154 s) | 0.086% | 0.828% |
| seed 11, dt 0.005 s | 0.163% (0.3511 s) | 0.019% | 0.163% | 0.680% (0.2 s) | 0.084% | 0.680% |
| seed 12, dt 0.005 s | 0.103% (0.2 s) | 0.016% | 0.103% | 1.626% (0.231 s) | 0.090% | 1.626% |

Over the set, exact: worst 0.24 %, per motion 0.08 to 0.24 %, mean of the means 0.022 %; newmark: worst 1.87 %, per motion 0.68 to 1.87 %, mean of the means 0.125 %. Newmark is above 1 % on 16 of the 24 motions.

### pyrotd settings, and the real record (P4.11)

The private golden of the real TADAS 4615 (`--real`) keeps its tolerances: 2 % at every period, 1 %
for 0.1 s <= T <= 4 s. The exact method reaches 0.12 % at worst on it, newmark 0.80 %.

The P4.11 investigation, with the Newmark method, on TADAS 4615 (worst relative difference;
`band` is 0.1 to 4 s):

Measured on real records (private folder, not in the repository). Data: AFAD, Turkish
Accelerometric Archive, network TK, doi:10.7914/SN/TK (full
citations: [ATTRIBUTION.md](../ATTRIBUTION.md)).

| seisgate | pyrotd | all periods | band | worst periods |
|----------|--------|-------------|------|---------------|
| P4.8: T/10, linear interpolation | default (no padding, max_freq_ratio 5) | 16.1 % | 16.1 % | 0.1 s, 0.0376 s, 0.0404 s |
| T/10, band limited | default | 16.1 % | 16.1 % | 0.1 s (n = 1: no sub step) |
| T/20, linear | default | 14.6 % | 2.9 % | 0.0376 s |
| T/20, band limited | default | 3.8 % | 3.6 % | 10 s, 0.1 s |
| T/40, band limited | default | 3.8 % | 1.5 % | 10 s (3.78 %), 9.33 s |
| T/40, band limited | input zero padded x4 | 1.7 % | 1.5 % | 0.0376 s (+1.7 %), 0.1233 s |
| T/40, band limited | padded x4, max_freq_ratio 20 | 0.81 % | 0.81 % | 0.163 s |
| **T/40, band limited (used)** | **padded x4, max_freq_ratio 50 (golden)** | **0.80 %** | **0.80 %** | **0.163 s (-0.80 %), 0.142 s (-0.78 %), 0.1 s (+0.76 %)** |

What each step showed:

- **seisgate, fixed.** Linear interpolation of the sub steps and the T/10 rule caused the
  short period errors (see Response spectra, "Input between the samples").
- **pyrotd, input zero padded.** Without padding pyrotd's product of spectra is a circular
  convolution: the oscillator ringing at the record end wraps onto its start. pyrotd's
  default and padded results differ by 3.9 % at 10 s. Padding makes it a linear convolution,
  which is what an oscillator at rest before the record means.
- **pyrotd, max_freq_ratio 50.** pyrotd's output time step is about T / (2
  max_freq_ratio). The default 5 samples a short period response about 10 times per cycle,
  so it reads its peak low: seisgate was 1.7 % higher at 0.0376 s. From 20 to 50 the result
  changes by 0.01 points, so pyrotd has converged.
- **The rest.** 0.8 % at worst was Newmark's period lengthening at 40 steps per period; the exact
  method leaves 0.12 %.

### Against AFAD's own values for TADAS 4615 (P4.11)

The TADAS search row of a record carries AFAD's own measures.
`test_measures_agree_with_search_row` pins the comparison for the real 4615 (behind
`needs_real_fixtures`); on the synthetic 9901 the row was computed by seisgate itself, so there it
only guards against drift.

Measured on real records (private folder, not in the repository). Data: AFAD, Turkish
Accelerometric Archive, network TK, doi:10.7914/SN/TK (full
citations: [ATTRIBUTION.md](../ATTRIBUTION.md)).

| AFAD field | seisgate | difference |
|------------|----------|------------|
| `pga` | 661.107 cm/s2 (largest component, V) | 0.38 % |
| `pgv` | 150.548 cm/s (H1) | 0.14 % |
| `pgd` | 114.888 cm (H1) | 0.005 % |
| `t90n`, `t90e`, `t90u` | D5-95 47.413, 47.558, 37.434 s | within AFAD's 0.01 s rounding |
| `ariasn`, `ariase`, `ariasu` | 578.863, 601.911, 291.711 cm/s | 1e-6 relative |
| `sa1n`, `sa1e`, `sa1u` | SA(0.3 s) 1413.0, 1268.8, 849.0 cm/s2 | 1.0 %, 1.0 %, 0.8 % |
| `sa2n`, `sa2e`, `sa2u` | SA(1.0 s) 1032.6, 700.8, 529.1 cm/s2 | 0.3 %, 0.2 %, 0.2 % |
| `sa3n`, `sa3e`, `sa3u` | SA(3.0 s) 351.4, 356.5, 151.3 cm/s2 | 0.03 %, 0.06 %, 0.09 % |

Notes on the comparison:

- AFAD's `pga`, `pgv` and `pgd` are single values for the record. PGV and PGD match the H1
  (north) component; `pga` is 0.38 % above the largest component peak, so AFAD presumably
  computes it slightly differently. That is not determined here.
- `t90` is the 5-95 % significant duration (it matches to AFAD's rounding).
- `arias` is in cm/s.
- `sa1`, `sa2` and `sa3` have no documented period. Their values match seisgate's true
  absolute SA at 0.3, 1.0 and 3.0 s (5 % damping), so those periods are **inferred**, not
  documented.
