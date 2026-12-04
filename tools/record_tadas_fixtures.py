"""Re-record the AFAD TADAS responses in $SEISGATE_REAL_FIXTURES_DIR/tadas/.

The private folder lies outside the repository; the tool refuses to run without it. Regenerate
the synthetic fixtures in tests/fixtures/tadas/ afterwards:
python -m tools.make_tadas_synthetic_fixtures.

Usage:
    python -m tools.record_tadas_fixtures search [--only search_small.json]
        -> guest_login, search_small, search_empty (with --only: guest_login and that one)
    python -m tools.record_tadas_fixtures download <recordFilename> [--name record_one.zip]
        -> guest_login, record_one (or the named fixture, e.g. record_4615.zip for the
           TADAS/ESM cross check)

Every run starts with one guest login (the same request the TADAS web client sends when you press
"Misafir Girişi"), keeps the session token in memory for this run only, and then makes exactly
one request per fixture. The token is replaced by REDACTED in the saved login fixture. Nothing
is retried. If TADAS refuses (HTTP 403/429 or 5xx), the run stops: wait at least ten minutes
before trying again.

URLs, headers, the guest password (SEISGATE_TADAS_GUEST_PASSWORD overrides it) and the request
bodies all come from the adapter (seisgate.providers.tadas.adapter), so the recorded fixtures
always match what the adapter sends.
"""

from __future__ import annotations

import argparse
import sys

import httpx

import seisgate.providers.tadas.adapter as tadas
from seisgate.providers import get_manifest
from tools.record_fixture import Recorded, private_root, record_response

PROVIDER = "tadas"


def refused(rec: Recorded) -> bool:
    if rec.response.status_code in (403, 429) or rec.response.status_code >= 500:
        print(f"TADAS answered HTTP {rec.response.status_code}; stopping. Wait >= 10 minutes.")
        return True
    return False


def guest_login(client: httpx.Client) -> str:
    rec = record_response(
        PROVIDER,
        tadas.LOGIN_FIXTURE,
        tadas.LOGIN_URL,
        method="POST",
        headers=tadas.web_headers(),
        json_body=tadas.guest_login_body(),
        redact_json_keys=["token"],
        client=client,
    )
    print(f"guest_login: HTTP {rec.response.status_code}")
    if refused(rec):
        raise SystemExit(1)
    try:
        token = rec.response.json()["token"]
    except (ValueError, KeyError, TypeError):
        raise SystemExit(
            "guest login returned no token; see guest_login.json in the private folder"
        ) from None
    if not token:
        raise SystemExit("guest login returned an empty token")
    return str(token)


SEARCHES = {"search_small.json": tadas.SMOKE_BODY, "search_empty.json": tadas.EMPTY_BODY}


def run_search(client: httpx.Client, token: str, only: str | None = None) -> None:
    url = str(get_manifest(PROVIDER).base_url).rstrip("/") + tadas.SEARCH_PATH
    for name, body in SEARCHES.items():
        if only is not None and name != only:
            continue
        rec = record_response(
            PROVIDER,
            name,
            url,
            method="POST",
            headers=tadas.guest_headers(token),
            json_body=body,
            save_request_json=True,
            client=client,
        )
        print(f"{name}: HTTP {rec.response.status_code}, {len(rec.response.content)} bytes")
        if refused(rec):
            raise SystemExit(1)


def run_download(client: httpx.Client, token: str, filename: str, name: str) -> None:
    rec = record_response(
        PROVIDER,
        name,
        tadas.DOWNLOAD_URL,
        method="POST",
        headers=tadas.guest_headers(token),
        json_body=tadas.download_body(filename),
        save_request_json=True,
        parse_hint="asc2-zip",
        client=client,
    )
    print(
        f"{name}: HTTP {rec.response.status_code}, {len(rec.response.content)} bytes, "
        f"{rec.response.headers.get('content-type')}"
    )
    refused(rec)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    search = sub.add_parser("search", help="record guest_login, search_small and search_empty")
    search.add_argument(
        "--only", choices=sorted(SEARCHES), help="record guest_login and this search only"
    )
    dl = sub.add_parser("download", help="record guest_login and record_one")
    dl.add_argument("filename", help="recordFilename of one row of search_small.json")
    dl.add_argument("--name", default=tadas.RECORD_FIXTURE, help="fixture file name to write")
    args = parser.parse_args(argv)

    root = private_root()  # refuse before any request
    with httpx.Client(timeout=60.0, follow_redirects=True) as client:
        token = guest_login(client)
        if args.command == "search":
            run_search(client, token, args.only)
        else:
            run_download(client, token, args.filename, args.name)
    print(f"responses written to {root / PROVIDER}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
