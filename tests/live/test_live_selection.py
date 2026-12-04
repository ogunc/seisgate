"""One bounded live TADAS selection (docs/selection.md#verification). Marker "live": never in CI.

Scenario: Kahramanmaraş, 6 February 2023 (UTC day), Mw 7.0 to 8.0, Repi up to 60 km, 3D,
Tp = 1.0 s, set size 11, fetch budget 10 (the TADAS guest limit). TADAS alone cannot reach 11
records within its limit, so the result must say "insufficient set".

Live requests: one search (guest login + search) and at most ten fetches (guest login +
download each). With SEISGATE_RECORD_SELECTION=1 the run also writes
selection/tadas_kahramanmaras_search.json (the SearchResult, replayed offline by
tests/real/test_real_selection.py) and tadas_kahramanmaras_result.json (the outcome) into the
private folder SEISGATE_REAL_FIXTURES_DIR, never into the repository.
Run it once; do not loop it.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any

import pytest

from seisgate.models.record import Record, SearchQuery, SearchResult
from seisgate.providers import get_provider
from seisgate.providers.base import Credentials, Provider
from seisgate.selection.select import SelectionRequest, select
from tools.record_fixture import private_root

pytestmark = pytest.mark.live

SEARCH_FIXTURE = "tadas_kahramanmaras_search.json"
RESULT_FIXTURE = "tadas_kahramanmaras_result.json"

REQUEST = SelectionRequest.model_validate(
    {
        # illustrative user supplied TBDY 2018 parameters, not a site hazard value
        "target": {"sds": 1.2, "sd1": 0.5},
        "analysis": "3D",
        "tp": 1.0,
        "set_size": 11,
        "providers": ["tadas"],
        "fetch_budget": 10,
        "prefilter": {
            "start_time": datetime(2023, 2, 6, 0, 0, tzinfo=UTC),
            "end_time": datetime(2023, 2, 6, 23, 59, 59, tzinfo=UTC),
            "min_magnitude": 7.0,
            "max_magnitude": 8.0,
            "min_distance_km": 0.0,
            "max_distance_km": 60.0,
        },
    }
)


class Recording:
    """Delegates to a provider and keeps its search result (for the offline replay fixture)."""

    def __init__(self, provider: Provider) -> None:
        self.provider = provider
        self.manifest = provider.manifest
        self.name = provider.name
        self.search_result: SearchResult | None = None
        self.fetches: list[str] = []

    async def search(self, query: SearchQuery, creds: Credentials | None = None) -> SearchResult:
        self.search_result = await self.provider.search(query, creds)
        return self.search_result

    async def fetch(self, record_id: str, creds: Credentials | None = None) -> Record:
        self.fetches.append(record_id)
        return await self.provider.fetch(record_id, creds)


async def test_live_tadas_selection() -> None:
    record = os.environ.get("SEISGATE_RECORD_SELECTION") == "1"
    folder = private_root() / "selection" if record else None  # refused before any request
    tadas = Recording(get_provider("tadas"))
    providers: dict[str, Any] = {"tadas": tadas}
    outcome = await select(REQUEST, None, providers=providers)
    result = outcome.result
    assert result.provider_calls["tadas"].search == 1
    assert len(tadas.fetches) == result.provider_calls["tadas"].fetch <= 10
    assert result.status == "insufficient set"
    assert any("smaller than the set size 11" in note for note in result.notes)
    if folder is not None:
        assert tadas.search_result is not None
        folder.mkdir(parents=True, exist_ok=True)
        search_json = tadas.search_result.model_dump_json(indent=1)
        (folder / SEARCH_FIXTURE).write_text(search_json, encoding="utf-8")
        (folder / RESULT_FIXTURE).write_text(result.model_dump_json(indent=1), encoding="utf-8")
