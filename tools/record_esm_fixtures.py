"""Re-record the ESM responses in $SEISGATE_REAL_FIXTURES_DIR/esm/.

The private folder lies outside the repository; the tool refuses to run without it. Regenerate
the synthetic fixtures in tests/fixtures/esm/ afterwards:
python -m tools.make_esm_synthetic_fixtures.

Usage:
    python -m tools.record_esm_fixtures search    -> flatfile_small.csv, flatfile_empty.csv
    python -m tools.record_esm_fixtures health    -> event_small.txt (FDSN event, healthcheck)
    python -m tools.record_esm_fixtures verify    -> flatfile_station.csv, flatfile_vs30_empty.csv,
                                                     flatfile_bbox_empty.csv
    python -m tools.record_esm_fixtures token     -> token_ok.txt (token redacted)
    python -m tools.record_esm_fixtures token --bad-password
                                                  -> token_bad_password.* (one wrong password)
    python -m tools.record_esm_fixtures record    -> record_one.zip (token + one eventdata POST)
    python -m tools.record_esm_fixtures record --omit-processing --out DIR
                                                  -> eventdata without processing-type, saved
                                                     in DIR (default check)

One request per fixture, no retries, no credentials. Query parameters come from the adapter
(seisgate.providers.esm.adapter), so the fixtures always match what the adapter requests.
`verify` proves that the documented filters the manifest offers beyond the smoke query
(event id, station, Vs30, event bounding box) really act on the server.

`token` and `record` need an ESM account, read only from the environment variables
SEISGATE_ESM_EMAIL and SEISGATE_ESM_PASSWORD (docs/providers/esm.md, "Credential handling
when recording").
They are never printed or written: request bodies are not saved, and the saved token response
keeps its structure with every token or account derived value replaced by REDACTED.

If ESM refuses (HTTP 429/403 or 5xx), stop and wait at least ten minutes.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode

import httpx

import seisgate.providers.esm.adapter as esm
from seisgate.models.record import SearchQuery
from seisgate.providers import get_manifest
from seisgate.providers.base import Credentials
from tools.record_fixture import REDACTED, USER_AGENT, private_root, record_response

PROVIDER = "esm"

# Event id + station 4615 + Vs30 200-400: exactly TK.4615 (Vs30 224) must come back out of
# the 325 records of the event. Proves the event id and station filters act server side.
STATION_QUERY = SearchQuery(
    event_id="INT-20230206_0000008", station_code="4615", min_vs30=200.0, max_vs30=400.0
)
# Same with station NAR (Vs30 587, present in flatfile_small): must be empty. Proves Vs30.
VS30_EMPTY_QUERY = SearchQuery(
    event_id="INT-20230206_0000008", station_code="NAR", min_vs30=200.0, max_vs30=400.0
)
# The smoke query with an event box that excludes the epicenter (37.22 N): must be empty.
BBOX_EMPTY_QUERY = SearchQuery(
    **esm.SMOKE_QUERY.model_dump(exclude_none=True),
    min_lat=38.0,
    max_lat=39.0,
    min_lon=36.0,
    max_lon=38.0,
)


def base() -> str:
    return str(get_manifest(PROVIDER).base_url).rstrip("/")


def record(name: str, path: str, params: dict[str, str]) -> None:
    url = f"{base()}{path}?{urlencode(params)}"
    rec = record_response(PROVIDER, name, url)
    print(f"{name}: HTTP {rec.response.status_code}, {len(rec.response.content)} bytes")
    status = rec.response.status_code
    if status in (403, 429) or status >= 500:
        raise SystemExit(f"ESM answered HTTP {status}; stopping. Wait >= 10 minutes.")


def env_credentials(bad_password: bool = False) -> Credentials:
    """The recording account, from the environment only. Values are never printed."""
    email = os.environ.get("SEISGATE_ESM_EMAIL")
    password = os.environ.get("SEISGATE_ESM_PASSWORD")
    missing = [n for n, v in (("EMAIL", email), ("PASSWORD", password)) if not v]
    if missing:
        raise SystemExit(f"set SEISGATE_ESM_{' and SEISGATE_ESM_'.join(missing)}; stopping")
    if bad_password:
        password = f"{password}x"  # the one deliberately wrong password of P2b.1
    return Credentials(username=email, password=password)


ISO_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}([T ][\d:.]+)?(Z|[+-]\d{2}:?\d{2})?$")
LONG_OPAQUE = re.compile(rb"[A-Za-z0-9+/=_-]{32,}")


def blank_values(value: object) -> object:
    """Keep keys, numbers' and dates' shape; blank every string, the token or account parts."""
    if isinstance(value, dict):
        return {k: blank_values(v) for k, v in value.items()}
    if isinstance(value, list):
        return [blank_values(v) for v in value]
    if isinstance(value, str) and not ISO_TIME.match(value):
        return REDACTED
    if isinstance(value, int | float) and not isinstance(value, bool):
        return 0
    return value


def redact_clearsign(text: str) -> str:
    """Keep the clearsign envelope lines and the JSON keys; blank payload values and the
    signature."""
    lines = text.splitlines()
    out: list[str] = []
    section = "armor"  # armor -> hash headers -> payload -> signature
    payload: list[str] = []
    for line in lines:
        if line.startswith("-----BEGIN PGP SIGNED MESSAGE-----"):
            out.append(line)
            section = "headers"
        elif section == "headers":
            out.append(line)
            if not line.strip():
                section = "payload"
        elif section == "payload" and line.startswith("-----BEGIN PGP SIGNATURE-----"):
            try:
                out.append(json.dumps(blank_values(json.loads("\n".join(payload)))))
            except ValueError:
                out.extend(REDACTED for p in payload if p.strip())
            out.append(line)
            section = "signature"
        elif section == "payload":
            payload.append(line)
        elif section == "signature" and line.strip() and not line.startswith("-----"):
            out.append(line if ":" in line and " " in line else REDACTED)  # keep "Version: x"
        else:
            out.append(line)
    return "\n".join(out) + "\n"


def token_redactor(creds: Credentials) -> Callable[[bytes], bytes]:
    """Removes the account (literal and JSON escaped) and any token from a saved body."""
    secrets = [s for s in (creds.username_value(), creds.password_value()) if s]

    def redact(body: bytes) -> bytes:
        for secret in secrets:
            for form in {secret, json.dumps(secret)[1:-1]}:
                body = body.replace(form.encode("utf-8"), REDACTED.encode("ascii"))
        text = body.decode("utf-8", errors="replace")
        if esm.CLEARSIGN_START in text:
            return redact_clearsign(text).encode("utf-8")
        try:
            data = json.loads(text)
        except ValueError:
            return LONG_OPAQUE.sub(REDACTED.encode("ascii"), body)
        if isinstance(data, dict) and ("result" in data or "token" in data):
            return json.dumps(blank_values(data)).encode("utf-8")
        return LONG_OPAQUE.sub(REDACTED.encode("ascii"), body)

    return redact


def record_token(bad_password: bool) -> None:
    """One generate-signed-message POST, exactly as the adapter sends it."""
    creds = env_credentials(bad_password)
    name = "token_bad_password.txt" if bad_password else "token_ok.txt"
    rec = record_response(
        PROVIDER,
        name,
        f"{base()}{esm.TOKEN_PATH}",
        method="POST",
        files={"message": (None, esm.token_message(creds))},
        redact=token_redactor(creds),
        note=(
            "Recorded live with a deliberately wrong password (the account's password plus one "
            "character). Account values removed."
            if bad_password
            else "Recorded live. Token, signature and account values replaced by REDACTED; "
            "envelope lines and JSON keys kept."
        ),
        # Error answers share the token URL: replay them only in tests that load them.
        extra_meta={"replay": False} if bad_password else None,
    )
    response = rec.response
    print(
        f"{name}: HTTP {response.status_code}, {response.headers.get('content-type')}, "
        f"{len(response.content)} bytes; saved (redacted) body:"
    )
    print(rec.body_path.read_text(encoding="utf-8", errors="replace")[:2000])
    del rec, response, creds


# The P2a smoke record: TK.4615, Kahramanmaras Mw 7.7, manual processing (MP).
RECORD_ONE = "INT-20230206_0000008.TK.4615..HN.MP"


def fresh_token() -> str:
    """One token for the next request only: kept in memory, never printed or saved."""
    creds = env_credentials()
    response = httpx.post(
        f"{base()}{esm.TOKEN_PATH}",
        files={"message": (None, esm.token_message(creds))},
        headers={"User-Agent": USER_AGENT},
        timeout=60.0,
    )
    text = response.text.strip()
    if response.status_code != 200 or not text.startswith(esm.CLEARSIGN_START):
        raise SystemExit(f"token request answered HTTP {response.status_code}; stopping")
    return text


def record_eventdata(omit_processing: bool, out: Path | None) -> None:
    """Token (not saved) + one eventdata POST, exactly as the adapter sends it."""
    key = esm.RecordKey.parse(RECORD_ONE)
    assert key is not None
    params = esm.eventdata_params(key)
    if omit_processing:
        del params["processing-type"]
    name = "record_default_processing.zip" if omit_processing else "record_one.zip"
    token = fresh_token()
    rec = record_response(
        PROVIDER,
        name,
        f"{base()}{esm.EVENTDATA_PATH}?{urlencode(params)}",
        method="POST",
        files={"message": (None, token)},
        parse_hint="zip",
        note=(
            "Recorded live: eventdata format=ascii for one record (TK.4615, MP, ACC). The token "
            "travelled as the multipart field `message` and is not stored."
        ),
        fixtures_root=out,
        timeout=180.0,
    )
    del token
    response = rec.response
    print(
        f"{name}: HTTP {response.status_code}, {response.headers.get('content-type')}, "
        f"{len(response.content)} bytes -> {rec.body_path}"
    )
    if response.content[:2] != b"PK":
        print(response.text[:500])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("command", choices=["search", "health", "verify", "token", "record"])
    parser.add_argument(
        "--bad-password", action="store_true", help="token: send a wrong password (error shape)"
    )
    parser.add_argument(
        "--omit-processing",
        action="store_true",
        help="record: leave processing-type out (checks the service default)",
    )
    parser.add_argument(
        "--out",
        type=Path,
        help="record: folder outside the repository to write to instead of the private folder",
    )
    args = parser.parse_args(argv)
    private_root(args.out)  # refuse before any request
    if args.command == "token":
        record_token(args.bad_password)
    elif args.command == "record":
        record_eventdata(args.omit_processing, args.out)
    elif args.command == "search":
        record("flatfile_small.csv", esm.FLATFILE_PATH, esm.flatfile_params(esm.SMOKE_QUERY))
        record("flatfile_empty.csv", esm.FLATFILE_PATH, esm.flatfile_params(esm.EMPTY_QUERY))
    elif args.command == "health":
        record(esm.EVENT_FIXTURE, esm.FDSN_EVENT_PATH, esm.HEALTH_PARAMS)
    else:
        record("flatfile_station.csv", esm.FLATFILE_PATH, esm.flatfile_params(STATION_QUERY))
        record("flatfile_vs30_empty.csv", esm.FLATFILE_PATH, esm.flatfile_params(VS30_EMPTY_QUERY))
        record("flatfile_bbox_empty.csv", esm.FLATFILE_PATH, esm.flatfile_params(BBOX_EMPTY_QUERY))
    print(f"recorded at {datetime.now(UTC).isoformat(timespec='seconds')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
