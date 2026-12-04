"""Record one real upstream response into the private real-fixture folder.

Usage:
    python tools/record_fixture.py <provider> <name> <url> [--method POST] [--data FILE]
        [--json FILE] [--header "Name: value"] [--parse-hint HINT] [--note TEXT]
        [--redact-json-key KEY] [--redact-regex PATTERN]

Writes $SEISGATE_REAL_FIXTURES_DIR/<provider>/<name> (response body, byte for byte) and
<name>.meta.json next to it (url, method, status, response headers, recorded_at, "data":
"recorded"). Provider responses never go into the repository: the tool refuses to run, before any
request, when SEISGATE_REAL_FIXTURES_DIR is unset or points inside the repository. The fixtures in
tests/fixtures are synthetic; tools/make_<provider>_synthetic_fixtures.py regenerates them from
the private folder.

Use it when a provider changes: re-record, regenerate the synthetic fixtures, run the provider's
tests with and without SEISGATE_REAL_FIXTURES_DIR, fix the adapter, then update last_verified in
the provider manifest (docs/runbook-provider-change.md).

Exactly one request is made per run, with the seisgate user agent. Request headers (where any
credentials would travel) are never written, and cookie/auth related response headers are
stripped. Do not record URLs that carry credentials in the query string.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_ROOT = REPO_ROOT / "tests" / "fixtures"  # synthetic; the recorders never write here
REAL_FIXTURES_ENV = "SEISGATE_REAL_FIXTURES_DIR"

SENSITIVE_RESPONSE_HEADERS = {
    "set-cookie",
    "cookie",
    "authorization",
    "proxy-authorization",
    "www-authenticate",
    "x-api-key",
}
REDACTED = "REDACTED"
SENSITIVE_QUERY_KEYS = {"password", "pass", "pwd", "token", "apikey", "api_key", "key", "secret"}

try:
    from seisgate.providers.base import USER_AGENT
except ImportError:  # pragma: no cover - tool used without the package installed
    USER_AGENT = "seisgate-fixture-recorder"


def private_root(root: Path | None = None) -> Path:
    """Where real provider responses may be written: `root`, or SEISGATE_REAL_FIXTURES_DIR.
    Refuses when neither is set or when the folder lies inside the repository."""
    if root is None:
        value = os.environ.get(REAL_FIXTURES_ENV, "").strip()
        if not value:
            raise SystemExit(
                f"refusing to record: set {REAL_FIXTURES_ENV} to a folder outside the repository "
                "(provider responses are never written into the repository)"
            )
        root = Path(value)
    resolved = root.resolve()
    if resolved == REPO_ROOT or REPO_ROOT in resolved.parents:
        raise SystemExit(
            f"refusing to record: {resolved} is inside the repository; provider responses belong "
            f"in a folder outside it ({REAL_FIXTURES_ENV})"
        )
    return resolved


def check_url(url: str) -> None:
    keys = {key.lower() for key, _ in parse_qsl(urlsplit(url).query)}
    leaked = keys & SENSITIVE_QUERY_KEYS
    if leaked:
        raise SystemExit(
            f"refusing to record: query string contains credential-like keys {sorted(leaked)}"
        )


@dataclass(frozen=True)
class Recorded:
    body_path: Path
    meta_path: Path
    response: httpx.Response


def redact_json(value: Any, keys: set[str]) -> Any:
    """Replace the value of every key in `keys` (any depth, case-insensitive) with REDACTED."""
    if isinstance(value, dict):
        return {
            k: REDACTED if k.lower() in keys else redact_json(v, keys) for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact_json(v, keys) for v in value]
    return value


def redact_regex(patterns: Iterable[str]) -> Callable[[bytes], bytes]:
    """A body redactor for text responses: every match of every pattern becomes REDACTED."""
    compiled = [re.compile(p.encode("utf-8")) for p in patterns]

    def redact(body: bytes) -> bytes:
        for pattern in compiled:
            body = pattern.sub(REDACTED.encode("ascii"), body)
        return body

    return redact


def record_response(
    provider: str,
    name: str,
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    content: bytes | None = None,
    json_body: object | None = None,
    files: dict[str, Any] | None = None,
    save_request_json: bool = False,
    redact_json_keys: Iterable[str] = (),
    redact: Callable[[bytes], bytes] | None = None,
    parse_hint: str | None = None,
    note: str | None = None,
    extra_meta: dict[str, object] | None = None,
    fixtures_root: Path | None = None,
    client: httpx.Client | None = None,
    timeout: float = 60.0,
) -> Recorded:
    """Make exactly one request and save it in the private folder (private_root(fixtures_root),
    checked before the request). The live response (unredacted) is returned in memory only, so
    a caller can use e.g. a session token for its next request.

    `files` sends a multipart form; like every request body it is never written to disk.
    `redact` rewrites the saved body (e.g. a non-JSON token) after the JSON key redaction."""
    root = private_root(fixtures_root)
    check_url(url)
    own_client = client is None
    http = client or httpx.Client(timeout=timeout, follow_redirects=True)
    try:
        response = http.request(
            method.upper(),
            url,
            headers={"User-Agent": USER_AGENT, **(headers or {})},
            content=content,
            json=json_body,
            files=files,
        )
    finally:
        if own_client:
            http.close()

    folder = root / provider
    folder.mkdir(parents=True, exist_ok=True)
    body_path = folder / name
    meta_path = folder / f"{name}.meta.json"
    body = response.content
    keys = {k.lower() for k in redact_json_keys}
    if keys and body.strip():
        try:
            data = json.loads(body)
        except ValueError:
            pass  # not JSON: nothing to redact
        else:
            body = json.dumps(redact_json(data, keys), ensure_ascii=False).encode("utf-8")
    if redact is not None:
        body = redact(body)
    body_path.write_bytes(body)
    meta: dict[str, object] = {
        "provider": provider,
        "name": name,
        "method": method.upper(),
        "url": str(response.request.url),
        "status": response.status_code,
        "headers": {
            k: v
            for k, v in response.headers.items()
            if k.lower() not in SENSITIVE_RESPONSE_HEADERS
            # the saved body may be decoded or redacted: original length/encoding do not apply
            and k.lower() not in ("content-length", "content-encoding")
        },
        "recorded_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "data": "recorded",
    }
    if save_request_json and json_body is not None:
        meta["request_json"] = json_body
    if keys:
        meta["redacted_json_keys"] = sorted(keys)
    if redact is not None:
        meta["redacted_body"] = True
    if parse_hint:
        meta["parse_hint"] = parse_hint
    if note:
        meta["note"] = note
    meta.update(extra_meta or {})
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return Recorded(body_path, meta_path, response)


def record(provider: str, name: str, url: str, **kwargs: Any) -> tuple[Path, Path]:
    recorded = record_response(provider, name, url, **kwargs)
    return recorded.body_path, recorded.meta_path


def parse_header(text: str) -> tuple[str, str]:
    key, sep, value = text.partition(":")
    if not sep:
        raise argparse.ArgumentTypeError(f"header must look like 'Name: value', got {text!r}")
    return key.strip(), value.strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("provider")
    parser.add_argument("name", help="fixture file name, e.g. search_page1.json")
    parser.add_argument("url")
    parser.add_argument("--method", default="GET")
    parser.add_argument("--data", type=Path, help="file whose bytes are sent as the request body")
    parser.add_argument("--json", type=Path, help="JSON file sent as the request body")
    parser.add_argument("--header", type=parse_header, action="append", default=[])
    parser.add_argument("--parse-hint", help="mark the fixture as a native record file for parse()")
    parser.add_argument(
        "--save-request-json",
        action="store_true",
        help="store the --json body in meta.json so replays can tell POSTs to one URL apart",
    )
    parser.add_argument(
        "--redact-json-key",
        action="append",
        default=[],
        help="replace this key's value in a JSON response body with REDACTED (repeatable)",
    )
    parser.add_argument(
        "--redact-regex",
        action="append",
        default=[],
        help="replace every match of this regex in the saved body with REDACTED (repeatable)",
    )
    parser.add_argument("--note")
    args = parser.parse_args(argv)

    body_path, meta_path = record(
        args.provider,
        args.name,
        args.url,
        method=args.method,
        headers=dict(args.header),
        content=args.data.read_bytes() if args.data else None,
        json_body=json.loads(args.json.read_text(encoding="utf-8")) if args.json else None,
        save_request_json=args.save_request_json,
        redact_json_keys=args.redact_json_key,
        redact=redact_regex(args.redact_regex) if args.redact_regex else None,
        parse_hint=args.parse_hint,
        note=args.note,
    )
    status = json.loads(meta_path.read_text(encoding="utf-8"))["status"]
    print(f"recorded HTTP {status}: {body_path} (+ .meta.json)")
    return 0 if status < 400 else 1


if __name__ == "__main__":
    sys.exit(main())
