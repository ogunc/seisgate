"""Shared test helpers: fixture files, their metadata and offline upstream routing.

A fixture is two files in tests/fixtures/<provider>/:
  <name>            the upstream response body
  <name>.meta.json  {"provider", "name", "method", "url", "status", "headers", "recorded_at",
                     optional "parse_hint" (fixture is a native record file for parse()),
                     optional "request_json" (JSON request body; replays match on it),
                     optional "redacted_json_keys" (session values replaced by REDACTED),
                     "data": "synthetic" (invented values in the layout of a real response, with
                     "layout_from" and "reason") or "recorded" (a real response; in the repository
                     only for answers that hold no provider data, tests/test_fixture_data.py),
                     optional "synthetic": true (a flow or provider never seen live; a different
                     statement from "data", see CLAUDE.md),
                     optional "replay": false (an error answer that shares its URL with a
                     success fixture; only tests that load it explicitly use it)}

Real provider responses are kept outside the repository: SEISGATE_REAL_FIXTURES_DIR names a folder
with the layout of tests/fixtures. tools/record_fixture.py writes there and only there, and tests
that need real data carry `needs_real_fixtures` and are skipped when the variable is unset.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_ROOT = REPO_ROOT / "tests" / "fixtures"

REAL_FIXTURES_ENV = "SEISGATE_REAL_FIXTURES_DIR"


def real_fixture_dir() -> Path | None:
    """The private folder of real provider responses (tests/fixtures layout), None when
    SEISGATE_REAL_FIXTURES_DIR is unset. A set but missing folder is an error, not a skip."""
    value = os.environ.get(REAL_FIXTURES_ENV, "").strip()
    if not value:
        return None
    path = Path(value)
    if not path.is_dir():
        raise RuntimeError(f"{REAL_FIXTURES_ENV} is set but is not a folder: {path}")
    return path


needs_real_fixtures = pytest.mark.skipif(
    real_fixture_dir() is None,
    reason="needs real provider responses, which are not in the repository: set "
    f"{REAL_FIXTURES_ENV} to the private folder",
)


def real_root() -> Path:
    """The private folder, for tests marked needs_real_fixtures."""
    root = real_fixture_dir()
    assert root is not None, "mark the test with needs_real_fixtures"
    return root


# PGA in cm/s2 of the record behind the tadas_long fixture (tests/conftest.py), per station:
# the synthetic 9901 and the real 4615 (P2b,
# docs/providers/esm.md#cross-check-with-tadas).
TADAS_LONG_PGA = {
    "9901": {"H1": 468.948529, "H2": 403.900762, "V": 254.265365},
    "4615": {"H1": 583.449, "H2": 550.864, "V": 661.107},
}

# Fake credentials used by offline tests; they must never show up in logs.
FAKE_USERNAME = "fixture-user-5f1c"
FAKE_PASSWORD = "fixture-pass-91ab77"
FAKE_TOKEN = "fixture-token-c0ffee42"


@dataclass(frozen=True)
class FixtureMeta:
    provider: str
    name: str
    method: str
    url: str
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    recorded_at: str | None = None
    parse_hint: str | None = None
    synthetic: bool = False
    request_json: Any = None
    replay: bool = True
    data: str | None = None
    root: Path | None = None  # None: tests/fixtures
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def body_path(self) -> Path:
        return (self.root or FIXTURES_ROOT) / self.provider / self.name

    def body(self) -> bytes:
        return self.body_path.read_bytes()


_KNOWN = {
    "provider",
    "name",
    "method",
    "url",
    "status",
    "headers",
    "recorded_at",
    "parse_hint",
    "synthetic",
    "request_json",
    "replay",
    "data",
}


def load_fixture(provider: str, name: str) -> bytes:
    path = FIXTURES_ROOT / provider / name
    if not path.is_file():
        raise FileNotFoundError(f"fixture not found: {path.relative_to(REPO_ROOT)}")
    return path.read_bytes()


def load_real_fixture(provider: str, name: str) -> bytes:
    return (real_root() / provider / name).read_bytes()


def fixture_metas(provider: str, root: Path | None = None) -> list[FixtureMeta]:
    metas = []
    for path in sorted(((root or FIXTURES_ROOT) / provider).glob("*.meta.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        metas.append(
            FixtureMeta(
                provider=data["provider"],
                name=data["name"],
                method=data.get("method", "GET").upper(),
                url=data["url"],
                status=int(data["status"]),
                headers=data.get("headers", {}),
                recorded_at=data.get("recorded_at"),
                parse_hint=data.get("parse_hint"),
                synthetic=bool(data.get("synthetic", False)),
                request_json=data.get("request_json"),
                replay=bool(data.get("replay", True)),
                data=data.get("data"),
                root=root,
                extra={k: v for k, v in data.items() if k not in _KNOWN},
            )
        )
    return metas


# Response headers that would describe the recorded body incorrectly once replayed.
_DROP_ON_REPLAY = {"content-encoding", "content-length", "transfer-encoding", "connection"}


def mount_fixtures(
    router: respx.MockRouter, provider: str, root: Path | None = None
) -> respx.MockRouter:
    """Add one route per fixture of `provider` (in tests/fixtures, or in `root`) to `router`.

    Requests that match no fixture are refused by respx (assert_all_mocked), so an adapter that
    calls an unrecorded URL fails offline instead of silently going to the network."""
    for meta in fixture_metas(provider, root):
        if not meta.replay:
            continue
        headers = {k: v for k, v in meta.headers.items() if k.lower() not in _DROP_ON_REPLAY}
        pattern: dict[str, Any] = {"method": meta.method, "url": meta.url}
        if meta.request_json is not None:
            # POSTs to one URL are told apart by their recorded JSON body
            pattern["json"] = meta.request_json
        router.route(**pattern).mock(
            return_value=httpx.Response(meta.status, headers=headers, content=meta.body())
        )
    return router
