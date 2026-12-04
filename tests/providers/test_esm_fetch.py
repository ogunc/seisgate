"""ESM fetch(): token generation + eventdata download, and the healthcheck.

Verified live: the token flow (P2b.1: token_bad_password.json is recorded, token_ok.txt keeps the
recorded structure with every value replaced) and the eventdata download (P2b.2: record_one.zip is
synthetic in the recorded layout). Other upstream answers below are hand made variants of
these (docs/providers/esm.md#token-flow).
"""

from __future__ import annotations

import base64
import io
import json
import logging
import re
import zipfile
from collections.abc import Callable
from itertools import count

import httpx
import pytest
import respx

from seisgate.models.errors import (
    ProviderAuthFailed,
    ProviderAuthRequired,
    ProviderChanged,
    ProviderRateLimited,
    RecordNotFound,
    UnsupportedParameter,
)
from seisgate.models.record import Component
from seisgate.providers import get_provider
from seisgate.providers.base import Credentials, HealthStatus, Provider
from seisgate.providers.esm import adapter as esm_adapter

pytestmark = pytest.mark.provider

TOKEN_URL = "https://esm-db.eu/esmws/generate-signed-message/1/query"
EVENTDATA_URL = "https://esm-db.eu/esmws/eventdata/1/query"
FDSN_URL = "https://esm-db.eu/fdsnws/event/1/query"
RECORD_ID = "SYN-20230206_0000001.XX.9901..HN.MP"
EMAIL = "seismologist@example.org"
PASSWORD = "esm-pass-5c7e1d"
Loader = Callable[[str, str], bytes]


@pytest.fixture
def esm() -> Provider:
    return get_provider("esm")


@pytest.fixture
def creds() -> Credentials:
    return Credentials(username=EMAIL, password=PASSWORD)  # type: ignore[arg-type]


@pytest.fixture
def upstream() -> respx.MockRouter:
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as router:
        yield router


def clearsign(n: int) -> str:
    return (
        "-----BEGIN PGP SIGNED MESSAGE-----\nHash: SHA256\n\n"
        f'{{"session": {n}}}\n-----BEGIN PGP SIGNATURE-----\n\nc2lnbmF0dXJl{n}\n'
        "-----END PGP SIGNATURE-----\n"
    )


def multipart_field(request: httpx.Request, field: str) -> str:
    """Value of one form-data field of a multipart request body."""
    body = request.content.decode("utf-8")
    marker = f'name="{field}"\r\n\r\n'
    start = body.index(marker) + len(marker)
    return body[start : body.index("\r\n--", start)]


# -- credentials -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "creds_value",
    [None, Credentials(), Credentials(username=EMAIL)],
    ids=["none", "empty", "no-password"],
)
async def test_fetch_without_credentials_is_auth_required(
    esm: Provider, upstream: respx.MockRouter, creds_value: Credentials | None
) -> None:
    with pytest.raises(ProviderAuthRequired):
        await esm.fetch(RECORD_ID, creds_value)
    assert not upstream.calls


# -- documented flow ---------------------------------------------------------------------------


async def test_fetch_follows_documented_token_flow(
    esm: Provider, creds: Credentials, offline_upstream: Callable[[str], respx.MockRouter]
) -> None:
    router = offline_upstream("esm")
    record = await esm.fetch(RECORD_ID, creds)

    token_call, data_call = router.calls
    # 1. generate-signed-message: multipart field `message` = {"user_email", "user_password"}
    assert token_call.request.method == "POST"
    assert str(token_call.request.url) == TOKEN_URL
    assert json.loads(multipart_field(token_call.request, "message")) == {
        "user_email": EMAIL,
        "user_password": PASSWORD,
    }
    # 2. eventdata: one record selected in the query, token as multipart field `message`. A blank
    # location is left out: ESM answers `location=--` with HTTP 400 (verified live, P2b.2).
    assert data_call.request.method == "POST"
    assert dict(data_call.request.url.params) == {
        "eventid": "SYN-20230206_0000001",
        "network": "XX",
        "station": "9901",
        "channel": "HN?",
        "format": "ascii",
        "processing-type": "MP",
        "data-type": "ACC",
    }
    token = multipart_field(data_call.request, "message")
    assert token.startswith("-----BEGIN PGP SIGNED MESSAGE-----")
    assert "PGP" not in str(data_call.request.url)  # the token never goes into a URL
    assert PASSWORD not in str(data_call.request.url)

    assert record.metadata.provider_record_id == RECORD_ID
    assert [c.component for c in record.components] == [Component.H1, Component.H2, Component.V]
    assert record.metadata.source_url and "message" not in record.metadata.source_url
    assert record.metadata.retrieved_at is not None


async def test_each_fetch_generates_its_own_token(
    esm: Provider, creds: Credentials, upstream: respx.MockRouter, fixture_loader: Loader
) -> None:
    """No token is kept between calls: two fetches, two token requests, two tokens."""
    numbers = count(1)
    token_route = upstream.post(TOKEN_URL).mock(
        side_effect=lambda request: httpx.Response(200, text=clearsign(next(numbers)))
    )
    data_route = upstream.post(url__startswith=EVENTDATA_URL).respond(
        200, content=fixture_loader("esm", "record_one.zip")
    )
    await esm.fetch(RECORD_ID, creds)
    await esm.fetch(RECORD_ID, creds)
    assert token_route.call_count == 2
    tokens = [multipart_field(c.request, "message") for c in data_route.calls]
    assert tokens == [clearsign(1).strip(), clearsign(2).strip()]
    assert not hasattr(esm, "token") and not hasattr(esm, "_token_cache")


async def test_five_part_id_defaults_to_manual_processing(
    esm: Provider, creds: Credentials, upstream: respx.MockRouter, fixture_loader: Loader
) -> None:
    upstream.post(TOKEN_URL).respond(200, text=clearsign(1))
    data = upstream.post(url__startswith=EVENTDATA_URL).respond(
        200, content=fixture_loader("esm", "record_one.zip")
    )
    record = await esm.fetch("SYN-20230206_0000001.XX.9901..HN", creds)
    assert data.calls.last.request.url.params["processing-type"] == "MP"
    assert record.metadata.provider_record_id == "SYN-20230206_0000001.XX.9901..HN"


def with_extra_location(zip_bytes: bytes, location: str) -> bytes:
    """The fixture ZIP plus a copy of its HNE file at another location code."""
    source = zipfile.ZipFile(io.BytesIO(zip_bytes))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for info in source.infolist():
            data = source.read(info)
            archive.writestr(info.filename, data)
            if ".HNE." in info.filename:
                moved = re.sub(rb"LOCATION: *(\r?\n)", rf"LOCATION: {location}\1".encode(), data)
                archive.writestr(info.filename.replace("..HNE", f".{location}.HNE"), moved)
    return buffer.getvalue()


async def test_blank_location_download_is_narrowed(
    esm: Provider, creds: Credentials, upstream: respx.MockRouter, fixture_loader: Loader
) -> None:
    """location is not sent for a blank location, so files of other locations are dropped."""
    upstream.post(TOKEN_URL).respond(200, text=clearsign(1))
    upstream.post(url__startswith=EVENTDATA_URL).respond(
        200, content=with_extra_location(fixture_loader("esm", "record_one.zip"), "00")
    )
    record = await esm.fetch(RECORD_ID, creds)
    assert sorted(c.original_channel for c in record.components) == ["HNE", "HNN", "HNZ"]


async def test_location_code_is_sent_when_not_blank(
    esm: Provider, creds: Credentials, upstream: respx.MockRouter, fixture_loader: Loader
) -> None:
    upstream.post(TOKEN_URL).respond(200, text=clearsign(1))
    data = upstream.post(url__startswith=EVENTDATA_URL).respond(
        200, content=with_extra_location(fixture_loader("esm", "record_one.zip"), "00")
    )
    record = await esm.fetch("SYN-20230206_0000001.XX.9901.00.HN.MP", creds)
    assert data.calls.last.request.url.params["location"] == "00"
    assert [c.original_channel for c in record.components] == ["HNE"]


@pytest.mark.parametrize(
    "record_id",
    ["IT-2012-*.IV.NVL..HN", "SYN-1.XX.9901..HN?", "SYN-1.XX.9901", "../eventdata", ""],
)
async def test_ids_with_wildcards_or_wrong_shape_are_refused_locally(
    esm: Provider, creds: Credentials, upstream: respx.MockRouter, record_id: str
) -> None:
    with pytest.raises(RecordNotFound):
        await esm.fetch(record_id, creds)
    assert not upstream.calls


# -- error mapping -----------------------------------------------------------------------------


@pytest.mark.parametrize("status", [401, 403])
async def test_token_refusal_is_auth_failed(
    esm: Provider, creds: Credentials, upstream: respx.MockRouter, status: int
) -> None:
    upstream.post(TOKEN_URL).respond(status, text="Unauthorized")
    data = upstream.post(url__startswith=EVENTDATA_URL)
    with pytest.raises(ProviderAuthFailed):
        await esm.fetch(RECORD_ID, creds)
    assert not data.called


async def test_token_error_message_is_auth_failed(
    esm: Provider, creds: Credentials, upstream: respx.MockRouter
) -> None:
    upstream.post(TOKEN_URL).respond(
        200, json={"http_code": 401, "exit_message": "Wrong user_password for user"}
    )
    with pytest.raises(ProviderAuthFailed, match="Wrong user_password"):
        await esm.fetch(RECORD_ID, creds)


async def test_unexpected_token_response_is_changed(
    esm: Provider, creds: Credentials, upstream: respx.MockRouter
) -> None:
    upstream.post(TOKEN_URL).respond(200, html="<html>new login page</html>")
    with pytest.raises(ProviderChanged, match=r"fixture token_ok\.txt"):
        await esm.fetch(RECORD_ID, creds)


def test_esm_token_shape(fixture_loader: Loader) -> None:
    """token_ok.txt, the structure recorded live (P2b.1): a clearsign text whose signed
    JSON carries cn, mail, memberof and valid_until (30 days after issue)."""
    text = fixture_loader("esm", "token_ok.txt").decode("utf-8")
    lines = text.splitlines()
    assert lines[0] == esm_adapter.CLEARSIGN_START and lines[1].startswith("Hash: ")
    payload = json.loads(lines[3])
    assert set(payload) == {"cn", "mail", "memberof", "valid_until"}
    assert "-----BEGIN PGP SIGNATURE-----" in lines and lines[-1] == "-----END PGP SIGNATURE-----"


async def test_wrong_password_is_auth_failed_recorded(
    esm: Provider, creds: Credentials, upstream: respx.MockRouter, fixture_loader: Loader
) -> None:
    """token_bad_password.json, recorded live: HTTP 403, JSON error labelled text/html."""
    upstream.post(TOKEN_URL).respond(
        403,
        headers={"content-type": "text/html; charset=UTF-8"},
        content=fixture_loader("esm", "token_bad_password.json"),
    )
    data = upstream.post(url__startswith=EVENTDATA_URL)
    with pytest.raises(ProviderAuthFailed, match="ERROR: unauthorized"):
        await esm.fetch(RECORD_ID, creds)
    assert not data.called


@pytest.mark.parametrize("status", [401, 403])
async def test_eventdata_refusal_is_auth_failed(
    esm: Provider, creds: Credentials, upstream: respx.MockRouter, status: int
) -> None:
    upstream.post(TOKEN_URL).respond(200, text=clearsign(1))
    upstream.post(url__startswith=EVENTDATA_URL).respond(status, text="Forbidden")
    with pytest.raises(ProviderAuthFailed):
        await esm.fetch(RECORD_ID, creds)


@pytest.mark.parametrize(
    "response",
    [httpx.Response(204), httpx.Response(404), httpx.Response(400, text="no such event")],
    ids=["204", "404", "400"],
)
async def test_missing_record_is_not_found(
    esm: Provider, creds: Credentials, upstream: respx.MockRouter, response: httpx.Response
) -> None:
    upstream.post(TOKEN_URL).respond(200, text=clearsign(1))
    upstream.post(url__startswith=EVENTDATA_URL).mock(return_value=response)
    with pytest.raises(RecordNotFound):
        await esm.fetch(RECORD_ID, creds)


async def test_eventdata_rate_limit_passes_through(
    esm: Provider, creds: Credentials, upstream: respx.MockRouter
) -> None:
    upstream.post(TOKEN_URL).respond(200, text=clearsign(1))
    route = upstream.post(url__startswith=EVENTDATA_URL).respond(429, headers={"Retry-After": "90"})
    with pytest.raises(ProviderRateLimited) as info:
        await esm.fetch(RECORD_ID, creds)
    assert info.value.retry_after == 90.0 and route.call_count == 1


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, html="<html>maintenance</html>"),
        httpx.Response(200, content=b"\x89HDF\r\n"),  # ASDF instead of the requested ZIP
        httpx.Response(413, text="Payload Too Large"),
    ],
    ids=["html", "hdf5", "413"],
)
async def test_unexpected_download_is_changed(
    esm: Provider, creds: Credentials, upstream: respx.MockRouter, response: httpx.Response
) -> None:
    upstream.post(TOKEN_URL).respond(200, text=clearsign(1))
    upstream.post(url__startswith=EVENTDATA_URL).mock(return_value=response)
    with pytest.raises(ProviderChanged, match=r"fixture record_one\.zip"):
        await esm.fetch(RECORD_ID, creds)


async def test_credentials_and_token_never_logged(
    esm: Provider,
    creds: Credentials,
    offline_upstream: Callable[[str], respx.MockRouter],
    caplog: pytest.LogCaptureFixture,
) -> None:
    offline_upstream("esm")
    with caplog.at_level("DEBUG"):
        await esm.fetch(RECORD_ID, creds)
    for secret in (EMAIL, PASSWORD, "BEGIN PGP"):
        assert secret not in caplog.text


# -- healthcheck -------------------------------------------------------------------------------


async def test_healthcheck_ok(
    esm: Provider, offline_upstream: Callable[[str], respx.MockRouter]
) -> None:
    router = offline_upstream("esm")
    health = await esm.healthcheck()
    assert health.status is HealthStatus.OK and health.http_status == 200
    assert len(router.calls) == 1 and "authorization" not in router.calls.last.request.headers


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (httpx.Response(503), HealthStatus.DOWN),
        (httpx.Response(429), HealthStatus.DEGRADED),
        (httpx.Response(200, html="<html></html>"), HealthStatus.DEGRADED),
        (httpx.Response(204), HealthStatus.DEGRADED),
    ],
    ids=["down", "refused", "changed", "no-events"],
)
async def test_healthcheck_never_raises(
    esm: Provider, upstream: respx.MockRouter, response: httpx.Response, expected: HealthStatus
) -> None:
    upstream.get(url__startswith=FDSN_URL).mock(return_value=response)
    health = await esm.healthcheck()
    assert health.status is expected and health.detail


def test_smoke_record_is_the_closest_record(esm: Provider, fixture_loader: Loader) -> None:
    text = fixture_loader("esm", "flatfile_small.csv").decode("utf-8")
    result = esm_adapter.EsmProvider.normalize_flatfile(esm, text, {})  # type: ignore[arg-type]
    assert esm.smoke_record_id(result) == RECORD_ID


# -- token passthrough (P6.3) --------------------------------------------------------------------


def encoded_token(fixture_loader: Loader) -> tuple[str, str]:
    """(header value, clearsign text): the token_ok.txt clearsign text, base64 encoded as
    X-Provider-Token carries it."""
    text = fixture_loader("esm", "token_ok.txt").decode("utf-8").strip()
    return base64.b64encode(text.encode("utf-8")).decode("ascii"), text


async def test_token_path_makes_one_request(
    esm: Provider, upstream: respx.MockRouter, fixture_loader: Loader
) -> None:
    header, text = encoded_token(fixture_loader)
    token_route = upstream.post(TOKEN_URL)
    data = upstream.post(url__startswith=EVENTDATA_URL).respond(
        200, content=fixture_loader("esm", "record_one.zip")
    )
    record = await esm.fetch(RECORD_ID, Credentials(token=header))  # type: ignore[arg-type]
    assert not token_route.called and data.call_count == 1 and len(upstream.calls) == 1
    assert multipart_field(data.calls.last.request, "message") == text
    assert header not in str(data.calls.last.request.url) and "PGP" not in str(
        data.calls.last.request.url
    )
    assert record.metadata.provider_record_id == RECORD_ID


async def test_credentials_path_makes_two_requests(
    esm: Provider, creds: Credentials, offline_upstream: Callable[[str], respx.MockRouter]
) -> None:
    router = offline_upstream("esm")
    await esm.fetch(RECORD_ID, creds)
    assert [str(c.request.url).split("?")[0] for c in router.calls] == [TOKEN_URL, EVENTDATA_URL]


async def test_credentials_and_token_together_are_refused(
    esm: Provider, upstream: respx.MockRouter, fixture_loader: Loader
) -> None:
    header, _ = encoded_token(fixture_loader)
    both = Credentials(username=EMAIL, password=PASSWORD, token=header)  # type: ignore[arg-type]
    with pytest.raises(UnsupportedParameter, match="not both"):
        await esm.fetch(RECORD_ID, both)
    assert not upstream.calls


@pytest.mark.parametrize(
    "token", ["not base64 !!", base64.b64encode(b"just text").decode()], ids=["junk", "no-pgp"]
)
async def test_malformed_token_is_refused_locally(
    esm: Provider, upstream: respx.MockRouter, token: str
) -> None:
    with pytest.raises(UnsupportedParameter, match="base64 encoded clearsign"):
        await esm.fetch(RECORD_ID, Credentials(token=token))  # type: ignore[arg-type]
    assert not upstream.calls


async def test_expired_or_refused_token_passes_through(
    esm: Provider, upstream: respx.MockRouter, fixture_loader: Loader
) -> None:
    """seisgate does not check expiry; ESM does, and its refusal is passed through."""
    header, _ = encoded_token(fixture_loader)
    upstream.post(url__startswith=EVENTDATA_URL).respond(403, text="token expired")
    with pytest.raises(ProviderAuthFailed):
        await esm.fetch(RECORD_ID, Credentials(token=header))  # type: ignore[arg-type]


async def test_token_never_logged(
    esm: Provider,
    upstream: respx.MockRouter,
    fixture_loader: Loader,
    caplog: pytest.LogCaptureFixture,
) -> None:
    header, text = encoded_token(fixture_loader)
    upstream.post(url__startswith=EVENTDATA_URL).respond(
        200, content=fixture_loader("esm", "record_one.zip")
    )
    creds = Credentials(token=header)  # type: ignore[arg-type]
    with caplog.at_level("DEBUG"):
        await esm.fetch(RECORD_ID, creds)
        logging.getLogger("seisgate.test").debug("credentials in use: %r %s", creds, creds)
    for secret in (header, header[:40], "BEGIN PGP", text.splitlines()[-2]):
        assert secret not in caplog.text
