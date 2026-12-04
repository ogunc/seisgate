from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING

import pytest
import respx

from seisgate.models.record import Record
from seisgate.providers import get_provider
from seisgate.providers.base import Credentials
from tests.support import (
    FAKE_PASSWORD,
    FAKE_TOKEN,
    FAKE_USERNAME,
    load_fixture,
    load_real_fixture,
    mount_fixtures,
    needs_real_fixtures,
)

if TYPE_CHECKING:
    from fastapi.testclient import TestClient


@pytest.fixture(autouse=True)
def no_provider_status_file(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """Tests never see a status file written by a local `seisgate doctor` run."""
    from seisgate.api.routes.providers import clear_status_cache

    missing = tmp_path_factory.mktemp("status") / "providers.json"
    monkeypatch.setenv("SEISGATE_PROVIDER_STATUS_FILE", str(missing))
    clear_status_cache()
    yield
    clear_status_cache()


@pytest.fixture
def client() -> Iterator[TestClient]:
    """FastAPI test client for the app factory."""
    from fastapi.testclient import TestClient

    from seisgate.api.app import create_app

    with TestClient(create_app()) as test_client:
        yield test_client


@pytest.fixture
def fixture_loader() -> Callable[[str, str], bytes]:
    """fixture_loader(provider, name) -> bytes of tests/fixtures/<provider>/<name>."""
    return load_fixture


@pytest.fixture
def offline_upstream() -> Iterator[Callable[[str], respx.MockRouter]]:
    """Route all httpx traffic to recorded fixtures: offline_upstream("dummy").

    Every request must match a recorded fixture; anything else raises, so tests never touch
    the network."""
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        yield lambda provider: mount_fixtures(router, provider)


@pytest.fixture
def fake_credentials() -> Credentials:
    return Credentials(username=FAKE_USERNAME, password=FAKE_PASSWORD, token=FAKE_TOKEN)  # type: ignore[arg-type]


@pytest.fixture(params=["synthetic", pytest.param("real", marks=needs_real_fixtures)])
def tadas_long(request: pytest.FixtureRequest) -> Record:
    """A 120 s TADAS record: the synthetic station 9901, and with the private folder also the
    real station 4615 (expected numbers per station: tests.support.TADAS_LONG_PGA)."""
    raw = (
        load_fixture("tadas", "record_9901.zip")
        if request.param == "synthetic"
        else load_real_fixture("tadas", "record_4615.zip")
    )
    return get_provider("tadas").parse(raw, "asc2-zip")
