# PEER provider

PEER NGA-West2, the ground motion database of the Pacific Earthquake Engineering Research Center,
is at https://ngawest2.berkeley.edu. In seisgate, `peer` is an **import provider** (manifest
`kind: import`, `operations: [import]`, `auth: none`): you sign in, search and download the time
series ZIP in your own browser, and seisgate turns that ZIP into canonical Records. From there,
processing, spectra, intensity measures and TBDY 2018 selection and scaling work on them exactly
as on TADAS and ESM records.

## seisgate does not sign in to PEER

PEER's sign-in form is protected by a Cloudflare Turnstile CAPTCHA and an invisible-captcha
honeypot (see How it was verified). Signing in from a script would mean defeating that bot
protection, and seisgate never works around a provider's access rules (CLAUDE.md, Non-goals).
So seisgate:

- makes no request to PEER at all: no sign-in, no search, no download, no healthcheck request;
- asks for, accepts and stores no PEER credentials or session cookies (nothing reads
  `SEISGATE_PEER_EMAIL` or `SEISGATE_PEER_PASSWORD`);
- leaves PEER's download limits, account rules and terms with your account: every record you
  import was downloaded by you, within your PEER quota.

A path for a session cookie you supply yourself may be added later; it does not exist today.

## User guide: from PEER to seisgate

1. Sign in at https://ngawest2.berkeley.edu with your PEER account (a university or corporate
   e-mail address; see the account rules below). If the sign-in page shows no Cloudflare check,
   PEER advises using a VPN to the USA.
2. Open the NGA-West2 search (`/spectras/new?sourceDb_flag=1`), search by your criteria or by
   record sequence numbers (RSN), and select the records.
3. Download the time series. PEER delivers one ZIP, `UnscaledAccRecord<n>.zip`, holding
   `_SearchResults.csv` and an AT2, VT2 and DT2 file per component (layout below). Keep the ZIP
   as it is: do not extract and repack it.
4. Hand the ZIP to seisgate:
   - API: `POST /import/peer` with the ZIP as the body (`content-type: application/zip`) or as the
     `file` part of a multipart form. The answer is `{records, count, warnings}`; `warnings` lists
     records of `_SearchResults.csv` without files and files without a row.
   - CLI: `seisgate import peer UnscaledAccRecord12345.zip --out records [--format json|at2|csv]`
     writes one file per record (`peer_<rsn>.json` or `.csv`; AT2 holds one component, so
     `--format at2` writes `peer_<rsn>_H1.AT2`, `_H2`, `_V`).
5. Use the records:
   - Process one record straight from the ZIP: `POST /process` multipart with `file` (the ZIP),
     `record_id` (the RSN) and the optional `request` part. Baseline and filter are refused unless
     forced: PEER already processed every record (the provider steps below).
   - Select and scale: `POST /select` multipart with `request` (a SelectionRequest, `providers`
     may be `[]`) and one or more `uploaded_records` ZIPs, or
     `seisgate select --records UnscaledAccRecord12345.zip --sds 1.2 --sd1 0.5 --tp 1.0`.
     Imported records join the candidate pool as provider `peer` with the prefilter applied
     locally; no fetch budget applies, since nothing is downloaded. A ZIP of up to a few dozen
     records is the intended size. PEER gives no epicentral distance and no origin time, so a
     distance or time prefilter removes PEER records: filter by Rjb or Rrup in PEER's own search
     before downloading instead.

Limits on the seisgate side: the upload is at most `max_upload_bytes` (50 MB) and the ZIP may
unpack to at most `max_import_uncompressed_bytes` (256 MB); docs/api.md, Guards and limits.

## PEER's limits and account rules

Paraphrased from PEER's home page (https://ngawest2.berkeley.edu) and troubleshooting page
(https://ngawest2.berkeley.edu/site/troubleshooting), read on 2026-10-21. They bind your PEER
account; seisgate makes no download that could count against them.

- Download limit, for copyright reasons: about 200 records every two weeks and 400 every month.
  PEER warns that "Abusive downloads will result in further restrictions."
- Accounts need a university or corporate e-mail address; personal webmail addresses are refused.
- Membership is for one year: PEER announced that all accounts would be disabled on 2026-07-02,
  after which users register for a one-year membership and register again when it ends.
- Five failed password attempts lock the account for one hour.
- If the sign-in or sign-up page shows no Cloudflare CAPTCHA, PEER advises a VPN to the USA.

The manifest's `known_limits` carries these rules; `GET /providers/peer` shows them. PEER also
asks users of the NGA-West2 databases to acknowledge PEER in their work and publications (the
note in every `_SearchResults.csv`).

## Download ZIP layout

The synthetic fixture `tests/fixtures/peer/import_small.zip` copies this layout.

Files, flat (no folder), deflated:

- `_SearchResults.csv`, the search report (below);
- per record and component three files sharing one stem: `<stem>.AT2` (acceleration),
  `<stem>.VT2` (velocity), `<stem>.DT2` (displacement). The ZIP lists them record by record,
  component by component, AT2, VT2, DT2, and `_SearchResults.csv` last.

The stem is `RSN<rsn>_<event code>_<station code><component>`, e.g.
`RSN20_NCALIF.FH_H-FRN044`, `RSN57_SFERN_ORR021`, `RSN63_SFERN_FTR-UP`. The component part is
PEER's label: an azimuth in degrees for horizontals (`044`, `314`, `021`, `291`, `090`, `180`)
and `-UP` or `DWN` for the vertical. Neither the label nor the order tells H1 from H2, so
seisgate takes the assignment from the CSV columns `Horizontal-1 Acc. Filename`,
`Horizontal-2 Acc. Filename` and `Vertical Acc. Filename`, never from the file name.

### _SearchResults.csv

UTF-8, LF line endings, a report of sections separated by blank lines:

1. a title line ` PEER Ground Motion Database, Time Series Search Report -- NGA-West2 -- <date>`;
2. ` -- Summary of PEER Ground Motion Database Search Criteria --`: one `Key:, value` line per
   search field (magnitude, Rrup, Rjb, Vs30, `D9-95` (sic) duration bounds, scaling method,
   component, fault type);
3. ` -- Summary of Metadata of Selected Records --`: a header row and one row per record (read
   by seisgate);
4. notes: where the records came from, that they are unscaled as recorded, the file extension
   legend (`AT2 = Acceleration`, `VT2 = Velocity`, `DT2 = Displacement`) and PEER's
   acknowledgement request;
5. ` -- Scaled Spectra used in Search & Scaling --`: `Period (sec)`, the arithmetic mean pSa and
   mean plus and minus sigma, then `RSN-<n> SRSS pSa (g)` per record;
6. ` -- Unscaled Horizontal & Vertical Spectra, as recorded --`: `Period (sec)`, then
   `RSN-<n> Horizontal-1 pSa (g)`, `Horizontal-2` and `Vertical` per record.

The spectra sections are PEER's search output and are not imported (seisgate computes spectra
itself). The metadata header row (one line in the file):

```
Result ID, Spectral Ordinate, Record Sequence Number, Mean Squared Error, Scale Factor,
Tp-Pulse Period (sec), 5-75% Duration (sec), 5-95% Duration (sec), Arias Intensity (m/sec),
Earthquake Name, Year, Station Name, Magnitude, Mechanism, Rjb (km), Rrup (km), Vs30 (m/sec),
Lowest Useable Frequency (Hz), Initial-search Scale Factor, Horizontal-1 Acc. Filename,
Horizontal-2 Acc. Filename, Vertical Acc. Filename
```

Cells are separated by `, `, text cells (event and station names) are in double quotes, `-`
means no value, and the file name cells carry stray spaces (`RSN.._H2.AT2 , RSN.._V.AT2  `), so
every cell is stripped. Columns seisgate requires: Record Sequence Number, Earthquake Name, Year,
Station Name, Magnitude, Mechanism, Rjb (km), Rrup (km), Vs30 (m/sec), Lowest Useable
Frequency (Hz) and the three file name columns; a missing one raises `provider_changed` naming
`import_small.zip`.

### Field mapping

| CSV column or AT2 field | Record |
|---|---|
| Record Sequence Number | `metadata.provider_record_id` (e.g. `"20"`), `raw.rsn` |
| Earthquake Name | `metadata.event_id` (NGA-West2 event names are unique), `raw.earthquake_name` |
| Year | `raw.year` |
| AT2 line 2, second field (`12/21/1954`, M/D/YYYY) | `raw.event_date` (no origin time is given, so `event_time` stays empty) |
| Station Name | `metadata.station_name` (no station code is given) |
| Magnitude | `metadata.magnitude` (type not stated in the ZIP) |
| Mechanism | `raw.mechanism`, verbatim (`strike slip`, `Reverse`, ...) |
| Rjb (km), Rrup (km) | `metadata.rjb_km`, `metadata.rrup_km` (no epicentral distance is given) |
| Vs30 (m/sec) | `metadata.vs30` |
| Lowest Useable Frequency (Hz) | `raw.lowest_usable_frequency_hz` and the provider filter step |
| Scale Factor | `raw.search_scale_factor` (PEER's search factor; the files are unscaled) |
| every column | `raw.peer_csv`, verbatim, `-` as null |
| AT2 line 2, last field (`44`, `UP`, `DWN`) | `TimeSeries.original_channel` |
| AT2 header lines | `raw.at2_headers.<component>`; file names in `raw.files.<component>` |
| VT2, DT2 | `Record.provider_series` (cm/s, cm), dropped by any processing operation |

Every imported record carries two provider steps: `baseline` and `filter` (processed by PEER,
filter corners per record in the NGA-West2 flatfile, lowest usable frequency from the CSV), so
the double processing guard refuses a second baseline or filter unless forced.

## AT2 format as PEER writes it

The AT2, VT2 and DT2 files of the download share one layout (CRLF line endings, ASCII):

```
PEER NGA STRONG MOTION DATABASE RECORD
<Earthquake Name>, <M/D/YYYY>, <Station Name>, <component label>
ACCELERATION TIME SERIES IN UNITS OF G
NPTS=<npts right aligned in 7>, DT=<dt right aligned in 8> SEC,<spaces to column 75>
<five values per line, each Fortran E15.7>
```

- Line 2 uses the component label without leading zeros (`44` for the file `...FRN044.AT2`).
- Line 3 is `VELOCITY TIME SERIES IN UNITS OF CM/S` in a VT2 and
  `DISPLACEMENT TIME SERIES IN UNITS OF CM` in a DT2.
- Line 4, e.g. `NPTS=   8000, DT=   .0050 SEC,`, ends with a comma and is padded with spaces to
  75 characters. DT has four decimals and no leading zero.
- Values: `   .4739435E-03`, `  -.2105652E-02`, zero as `   .0000000E+00`; a mantissa below 1
  with seven digits, no leading zero, a signed two digit exponent, right aligned in 15 columns.
- Every value line is 75 characters; the last line, when it holds fewer than five values, is
  padded with spaces to 75 as well. The file ends with CRLF after the last value line.
- Lines 1 to 3 carry no trailing spaces.

## Synthetic fixture policy

PEER data is not redistributed. The repository holds no PEER record file, sample value or
metadata row: `tests/fixtures/peer/import_small.zip` is synthetic, made by
`tools/make_peer_synthetic_fixture.py` from a real download that stays outside the repository.
It keeps the real file names (RSN 20 and 57, three components each, AT2, VT2 and DT2), the real
section titles, header rows and note lines of `_SearchResults.csv`, and the real header line
layout and value layout of the AT2 files (measured by the script); the metadata rows, event and
station lines, samples (a generated signal, integrated for VT2 and DT2) and spectral ordinates
are invented. Its `meta.json` says `"data": "synthetic"`, `"reason": "provider data is not
redistributed"`, and `"replay": false` (it is an upload, never an HTTP answer).

Regenerate it from a fresh download (deterministic: the same download gives the same bytes):

```
python -m tools.make_peer_synthetic_fixture <path to UnscaledAccRecord<n>.zip>
```

Local only tests read a real download named by `SEISGATE_PEER_SAMPLE_ZIP` (never committed):
`tests/providers/test_peer.py::test_real_peer_download` imports every record and checks counts,
finite values, PGA below 3 g and PEER's usual time steps;
`tests/processing/test_at2_peer_layout.py::test_real_peer_at2_round_trip_byte_for_byte` rewrites
every real AT2 file with `to_at2`. Both are skipped when the variable is unset.

## Change detection

PEER cannot be checked live: `seisgate doctor` and the nightly workflow report `peer` as
`kind: import`, state ok, with the healthcheck only (no request) and the note "import provider,
no live endpoint; not live checked"; it never turns degraded or broken.

The signal that PEER changed its download is a user's fresh ZIP failing to import: `POST
/import/peer` answers 502 `provider_changed` naming `import_small.zip` (a missing
`_SearchResults.csv` section or column, an AT2 file without its NPTS and DT line, a units line
it does not know). A ZIP that is not a PEER time series ZIP at all answers 400
`import_invalid`. What to do: docs/runbook-provider-change.md, "An import provider's archive no
longer imports".

## How it was verified

| Checked | Against | Result |
|---------|---------|--------|
| Sign-in protection | PEER's public pages, 2026-10-21, 5 GET requests, no credentials | Turnstile CAPTCHA and invisible-captcha honeypot on `/members/sign_in`; search redirects to sign-in |
| Download limits and account rules | home page and `/site/troubleshooting`, read 2026-10-21 | summarized above |
| ZIP file list and naming | one real time series download (4 records) made on 2026-10-21, checked 2026-10-22 | 37 files: `_SearchResults.csv` plus AT2, VT2, DT2 for 3 components of 4 records; flat, deflated |
| `_SearchResults.csv` sections and metadata columns | the same download | as documented above; every required column present; file name cells padded with spaces |
| AT2, VT2, DT2 header layout and value layout | the same download, all 36 files | as documented above (CRLF, NPTS line padded to 75, last line padded to 75) |
| Import of every record | the same download (`test_real_peer_download`) | 4 records, 3 components each, 6 provider series each, no warnings |
| AT2 writer round trip | the 12 real AT2 files (`test_real_peer_at2_round_trip_byte_for_byte`) | byte for byte equal with `newline="\r\n"` (docs/processing.md, PEER AT2) |

The real download stays outside the repository.

### Sign-in protection (2026-10-21)

Five public GET requests with plain httpx and no session cookie carried between them; the login
POST was never attempted:

| Request | Answer |
|---------|--------|
| `GET /users/sign_in` (the path older tools such as EzGM use) | 404 |
| `GET /` | 200, home page; links to `/members/sign_in` and `/members/sign_up` |
| `GET /members/sign_in` | 200, the login form with a Cloudflare Turnstile widget |
| `GET /site/troubleshooting` | 200, PEER's troubleshooting guide |
| `GET /spectras/new?sourceDb_flag=1` (NGA-West2 search, no session) | 302 to `/members/sign_in` with a sign-in required alert |

The site is a Rails app using Devise with the scope `member`; the older `/users/sign_in` path
of earlier references no longer exists. `GET /members/sign_in` sets a `_session_id` cookie and
returns a form posting to `/members/sign_in` with these fields: a Rails CSRF token, a honeypot
text field hidden by CSS, a hidden invisible-captcha spinner value, e-mail, password, a
remember-me flag, and a Cloudflare Turnstile widget.

The Turnstile widget runs JavaScript in a browser and adds a `cf-turnstile-response` token to
the form, which the server checks with Cloudflare. A plain HTTP login would have to obtain that
token some other way (a browser, a solving service), and the honeypot and spinner exist to
reject scripted submissions. Both are bot protections, and working around them, including by
browser automation, is out of bounds for seisgate.

Older third-party tools (EzGM, using Selenium) signed in at `/users/sign_in`, entered comma
separated RSNs in the NGA-West2 search, read the result notice (a missing record or an exceeded
download limit) and confirmed the download dialogs. Their field ids belong to the old `user`
scope; seisgate does not follow that path.
