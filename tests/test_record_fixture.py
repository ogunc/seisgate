import json
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
import respx
from respx.models import AllMockedAssertionError

from tests.support import REAL_FIXTURES_ENV, mount_fixtures, real_fixture_dir
from tools import record_esm_fixtures, record_fixture, record_tadas_fixtures


@respx.mock
def test_record_writes_body_and_meta(tmp_path: Path) -> None:
    respx.get("https://up.example.org/data?id=7").respond(
        200,
        content=b"a,b\n1,2\n",
        headers={"Content-Type": "text/csv", "Set-Cookie": "session=s3cr3t"},
    )
    body, meta = record_fixture.record(
        "fake",
        "data.csv",
        "https://up.example.org/data?id=7",
        parse_hint="csv",
        fixtures_root=tmp_path,
    )
    assert body.read_bytes() == b"a,b\n1,2\n"
    data = json.loads(meta.read_text(encoding="utf-8"))
    assert data["status"] == 200
    assert data["url"] == "https://up.example.org/data?id=7"
    assert data["parse_hint"] == "csv"
    assert data["recorded_at"] and data["data"] == "recorded"
    assert "set-cookie" not in {k.lower() for k in data["headers"]}
    assert "s3cr3t" not in meta.read_text(encoding="utf-8")
    sent = respx.calls.last.request
    assert sent.headers["User-Agent"].startswith("seisgate")


def test_record_refuses_credentials_in_query(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        record_fixture.record(
            "fake", "x", "https://up.example.org/q?token=abc", fixtures_root=tmp_path
        )


@respx.mock
async def test_recorded_fixture_replays_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    respx.get("https://up.example.org/search?q=1").respond(200, json={"n": 1})
    record_fixture.record(
        "fake", "search.json", "https://up.example.org/search?q=1", fixtures_root=tmp_path
    )
    respx.clear()

    monkeypatch.setattr("tests.support.FIXTURES_ROOT", tmp_path)
    with respx.mock(assert_all_mocked=True) as router:
        mount_fixtures(router, "fake")
        async with httpx.AsyncClient() as client:
            response = await client.get("https://up.example.org/search?q=1")
            assert response.json() == {"n": 1}
            with pytest.raises(AllMockedAssertionError):
                await client.get("https://up.example.org/not-recorded")


@respx.mock
def test_record_redacts_json_keys_and_saves_request_body(tmp_path: Path) -> None:
    respx.post("https://up.example.org/login").respond(
        200, json={"user": "guest", "token": "live-session-token", "nested": [{"Token": "x"}]}
    )
    rec = record_fixture.record_response(
        "fake",
        "login.json",
        "https://up.example.org/login",
        method="POST",
        json_body={"q": 1},
        save_request_json=True,
        redact_json_keys=["token"],
        fixtures_root=tmp_path,
    )
    saved = json.loads(rec.body_path.read_text(encoding="utf-8"))
    assert saved == {"user": "guest", "token": "REDACTED", "nested": [{"Token": "REDACTED"}]}
    assert rec.response.json()["token"] == "live-session-token"  # in memory only
    meta = json.loads(rec.meta_path.read_text(encoding="utf-8"))
    assert meta["request_json"] == {"q": 1}
    assert meta["redacted_json_keys"] == ["token"]


async def test_replay_matches_posts_by_json_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = "https://up.example.org/search"
    for name, body, answer in (("a.json", {"n": 1}, [1]), ("b.json", {"n": 2}, [])):
        with respx.mock:
            respx.post(url).respond(200, json=answer)
            record_fixture.record_response(
                "fake",
                name,
                url,
                method="POST",
                json_body=body,
                save_request_json=True,
                fixtures_root=tmp_path,
            )
    monkeypatch.setattr("tests.support.FIXTURES_ROOT", tmp_path)
    with respx.mock(assert_all_mocked=True) as router:
        mount_fixtures(router, "fake")
        async with httpx.AsyncClient() as client:
            assert (await client.post(url, json={"n": 2})).json() == []
            assert (await client.post(url, json={"n": 1})).json() == [1]
            with pytest.raises(AllMockedAssertionError):
                await client.post(url, json={"n": 3})


# -- provider responses never go into the repository ---------------------------------------------

URL = "https://up.example.org/data"


def test_recorder_refuses_without_private_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(record_fixture.REAL_FIXTURES_ENV, raising=False)
    with (
        respx.mock(assert_all_mocked=True) as router,
        pytest.raises(SystemExit, match=record_fixture.REAL_FIXTURES_ENV),
    ):
        record_fixture.record("fake", "x", URL)
    assert not router.calls  # refused before any request


@pytest.mark.parametrize("folder", ["", "tests/fixtures", "somewhere/new"])
def test_recorder_refuses_a_folder_inside_the_repository(
    monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    inside = record_fixture.REPO_ROOT / folder
    with respx.mock(assert_all_mocked=True) as router:
        with pytest.raises(SystemExit, match="inside the repository"):
            record_fixture.record("fake", "x", URL, fixtures_root=inside)
        monkeypatch.setenv(record_fixture.REAL_FIXTURES_ENV, str(inside))
        with pytest.raises(SystemExit, match="inside the repository"):
            record_fixture.record("fake", "x", URL)
        assert not router.calls


@respx.mock
def test_recorder_writes_to_the_private_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(record_fixture.REAL_FIXTURES_ENV, str(tmp_path))
    respx.get(URL).respond(200, content=b"a,b\n")
    assert record_fixture.main(["fake", "data.csv", URL]) == 0
    assert (tmp_path / "fake" / "data.csv").read_bytes() == b"a,b\n"
    assert str(tmp_path) in capsys.readouterr().out


@pytest.mark.parametrize(
    ("main", "args"),
    [
        (record_tadas_fixtures.main, ["search"]),
        (record_tadas_fixtures.main, ["download", "20000101000000_9999"]),
        (record_esm_fixtures.main, ["search"]),
        (record_esm_fixtures.main, ["record"]),
        (record_esm_fixtures.main, ["token"]),
    ],
)
@pytest.mark.parametrize("value", [None, str(record_fixture.FIXTURES_ROOT)], ids=["unset", "repo"])
def test_provider_recorders_refuse_before_any_request(
    monkeypatch: pytest.MonkeyPatch,
    main: Callable[[list[str]], int],
    args: list[str],
    value: str | None,
) -> None:
    monkeypatch.delenv(record_fixture.REAL_FIXTURES_ENV, raising=False)
    if value is not None:
        monkeypatch.setenv(record_fixture.REAL_FIXTURES_ENV, value)
    with respx.mock(assert_all_mocked=True) as router:
        with pytest.raises(SystemExit, match="refusing to record"):
            main(args)
        assert not router.calls


# -- the loader ----------------------------------------------------------------------------------


def test_real_fixture_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(REAL_FIXTURES_ENV, raising=False)
    assert real_fixture_dir() is None
    monkeypatch.setenv(REAL_FIXTURES_ENV, str(tmp_path))
    assert real_fixture_dir() == tmp_path
    monkeypatch.setenv(REAL_FIXTURES_ENV, str(tmp_path / "missing"))
    with pytest.raises(RuntimeError, match="not a folder"):
        real_fixture_dir()
