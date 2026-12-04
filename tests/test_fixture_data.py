"""No provider data in the repository: what every file under tests/fixtures may hold.

Each fixture declares "data" in its meta.json: "synthetic" (invented values in the layout of a
real response) or "recorded" (a real response). Recorded fixtures of providers, and goldens
derived from provider records, live outside the repository in SEISGATE_REAL_FIXTURES_DIR. The only
recorded responses allowed here are those that hold no provider data, listed below."""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from collections.abc import Iterable
from pathlib import Path

import pytest

from tests.support import FIXTURES_ROOT, needs_real_fixtures, real_root

# Folders whose content comes, or could come, from provider data.
GUARDED = ("tadas", "esm", "peer", "processing", "selection")

# Recorded answers without provider data, and why.
RECORDED_WITHOUT_PROVIDER_DATA = {
    "esm/error_400.json": "error body: HTTP status, label and an exception message",
    "esm/event_empty.txt": "empty body (HTTP 204)",
    "esm/flatfile_bbox_empty.csv": "empty body (HTTP 204)",
    "esm/flatfile_empty.csv": "empty body (HTTP 204)",
    "esm/flatfile_vs30_empty.csv": "empty body (HTTP 204)",
    "esm/token_bad_password.json": "error body: HTTP status, label and 'unauthorized'",
    "tadas/search_empty.json": "empty JSON array",
}

# Fixtures still recorded while P8.3 is under way, with the step that replaces them. An entry must
# be deleted in the commit that makes its fixture synthetic; empty outside an unfinished phase.
IN_PROGRESS: dict[str, str] = {}

# Files that were synthetic before real fixtures left the repository, so the private copy holds the
# same bytes: the made up provider, PEER (synthetic since P3.4) and a hand made error answer.
SYNTHETIC_BEFORE_P8_3 = {
    "dummy/record_DUMMY-0001.csv",
    "dummy/search_limit1.json",
    "dummy/status.json",
    "peer/import_small.zip",
    "tadas/download_result106.json",
}

DOCUMENTATION = {"README.md"}

# Keys, tokens and cookies that must not appear in any fixture file, ZIP members included.
SECRETS = {
    "API key parameter": re.compile(rb"api_?key=", re.IGNORECASE),
    "key parameter with a long value": re.compile(rb"\bkey=[A-Za-z0-9+/=_%.-]{12,}", re.IGNORECASE),
    "token parameter": re.compile(rb"\btoken=[A-Za-z0-9+/=_%.-]{12,}", re.IGNORECASE),
    "bearer token": re.compile(rb"bearer\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE),
    "JSON web token": re.compile(rb"\beyJ[A-Za-z0-9_-]{10,}"),
    "cookie": re.compile(rb"\b(set-)?cookie[\"']?\s*[:=]", re.IGNORECASE),
    "JSON token value": re.compile(rb'"token"\s*:\s*"(?!REDACTED")[^"]{8,}"', re.IGNORECASE),
}


def fixture_bodies() -> list[Path]:
    return sorted(
        p
        for p in FIXTURES_ROOT.rglob("*")
        if p.is_file() and not p.name.endswith(".meta.json") and p.name not in DOCUMENTATION
    )


def contents(path: Path) -> dict[str, bytes]:
    """The file, and every member when it is a ZIP."""
    raw = path.read_bytes()
    out = {path.name: raw}
    if zipfile.is_zipfile(io.BytesIO(raw)):
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            out |= {info.filename: archive.read(info) for info in archive.infolist()}
    return out


def found_secrets(raw: bytes) -> list[str]:
    return [name for name, pattern in SECRETS.items() if pattern.search(raw)]


def key(path: Path) -> str:
    return path.relative_to(FIXTURES_ROOT).as_posix()


def meta_of(body: Path) -> dict[str, object]:
    path = body.with_name(f"{body.name}.meta.json")
    assert path.is_file(), f"{key(body)} has no meta.json"
    data: dict[str, object] = json.loads(path.read_text(encoding="utf-8"))
    return data


@pytest.mark.parametrize("body", fixture_bodies(), ids=key)
def test_every_fixture_declares_its_data(body: Path) -> None:
    meta = meta_of(body)
    assert meta.get("data") in ("recorded", "synthetic"), key(body)
    if meta["data"] == "synthetic" and body.parent.name in GUARDED:
        assert meta.get("layout_from"), f"{key(body)}: layout_from missing"
        assert meta.get("reason"), f"{key(body)}: reason missing"


def test_recorded_fixtures_hold_no_provider_data() -> None:
    recorded = {
        key(body)
        for body in fixture_bodies()
        if body.parent.name in GUARDED and meta_of(body).get("data") != "synthetic"
    }
    assert recorded == set(RECORDED_WITHOUT_PROVIDER_DATA) | set(IN_PROGRESS)


def test_recorded_exceptions_are_empty_or_error_bodies() -> None:
    for name in RECORDED_WITHOUT_PROVIDER_DATA:
        raw = (FIXTURES_ROOT / name).read_bytes()
        if raw in (b"", b"[]"):
            continue
        text = raw.decode("utf-8")  # error_400.json is not valid JSON (unescaped quotes)
        assert text.startswith('{"http_code": ') and len(text) < 200, name
        assert '"exit_message": "ERROR: ' in text, name


# -- keys, tokens, cookies -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "path", sorted(p for p in FIXTURES_ROOT.rglob("*") if p.is_file()), ids=key
)
def test_no_key_token_or_cookie_in_any_fixture_file(path: Path) -> None:
    for name, raw in contents(path).items():
        assert not found_secrets(raw), f"{key(path)} ({name}): {found_secrets(raw)}"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (b"https://x/{z}.png?apikey=abc", "API key parameter"),
        (b"https://x/{z}.jpg?key=" + b"QUJD" * 6 + b"==", "key parameter with a long value"),
        (b"https://x?a=1&token=" + b"0123456789ab", "token parameter"),
        (b"Authorization: Bearer 0123456789abcdef", "bearer token"),
        (b'"t": "eyJ' + b"hbGciOiJIUzI1NiJ9" + b'"', "JSON web token"),
        (b'"Set-Cookie": "session=1"', "cookie"),
        (b"cookie=1", "cookie"),
        (b'{"token": "0123456789"}', "JSON token value"),
    ],
)
def test_the_scan_finds_what_it_looks_for(text: bytes, expected: str) -> None:
    assert expected in found_secrets(text)


def test_the_scan_accepts_redacted_values() -> None:
    assert not found_secrets(b'{"token": "REDACTED", "layerUrl": "REDACTED"} https://x?key=1')


# -- against the private folder ------------------------------------------------------------------


@needs_real_fixtures
def test_no_fixture_is_byte_identical_to_a_real_response() -> None:
    """Every file under tests/fixtures (ZIP members too) against every file of the private folder,
    whatever its name: only the listed exceptions may have the same bytes."""

    def digests(paths: Iterable[Path]) -> dict[str, list[Path]]:
        out: dict[str, list[Path]] = {}
        for path in paths:
            for raw in contents(path).values():
                out.setdefault(hashlib.sha256(raw).hexdigest(), []).append(path)
        return out

    real = digests(p for p in real_root().rglob("*") if p.is_file())
    here = digests(p for p in FIXTURES_ROOT.rglob("*") if p.is_file())
    identical = {key(p) for digest in set(real) & set(here) for p in here[digest]}
    assert identical == set(RECORDED_WITHOUT_PROVIDER_DATA) | SYNTHETIC_BEFORE_P8_3
