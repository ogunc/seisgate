"""Offline replay of the one live TADAS selection (docs/selection.md#verification), from the
private folder.

selection/tadas_kahramanmaras_search.json is the SearchResult and tadas_kahramanmaras_result.json
the SelectionResult of tests/live/test_live_selection.py, run once on 2026-10-21.
Ranking is replayed with no fetches; the recorded outcome is checked for
the limits it had to respect.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from seisgate.models.record import Record, SearchQuery, SearchResult
from seisgate.providers import get_provider
from seisgate.providers.base import Credentials
from seisgate.selection.select import SelectionRequest, SelectionResult, select
from tests.support import load_real_fixture, needs_real_fixtures

pytestmark = needs_real_fixtures


@pytest.fixture(scope="module")
def recorded() -> SelectionResult:
    text = load_real_fixture("selection", "tadas_kahramanmaras_result.json")
    return SelectionResult.model_validate_json(text)


class Replay:
    """The TADAS manifest and the recorded search; fetching is a test failure."""

    def __init__(self) -> None:
        self.manifest = get_provider("tadas").manifest
        self.name = "tadas"
        text = load_real_fixture("selection", "tadas_kahramanmaras_search.json")
        self.result = SearchResult.model_validate_json(text)
        self.queries: list[SearchQuery] = []

    async def search(self, query: SearchQuery, creds: Credentials | None = None) -> SearchResult:
        self.queries.append(query)
        return self.result

    async def fetch(self, record_id: str, creds: Credentials | None = None) -> Record:
        raise AssertionError("the replay must not fetch")


def live_request(**changes: Any) -> SelectionRequest:
    from tests.live.test_live_selection import REQUEST

    return REQUEST.model_copy(update=changes)


async def test_ranking_replays_the_live_run(recorded: SelectionResult) -> None:
    replay = Replay()
    providers: dict[str, Any] = {"tadas": replay}
    result = (await select(live_request(fetch_budget=0), providers=providers)).result
    assert len(replay.queries) == 1
    query = replay.queries[0]
    assert (query.min_magnitude, query.max_magnitude, query.max_distance_km) == (7.0, 8.0, 60.0)
    ranks = {c.record_id: (c.rank, round(c.closeness, 9)) for c in result.candidates}
    recorded_ranks = {c.record_id: (c.rank, round(c.closeness, 9)) for c in recorded.candidates}
    assert ranks == recorded_ranks and len(ranks) == 26
    assert all(c.status == "not fetched" for c in result.candidates)
    assert result.status == "insufficient set" and result.compliance is None


def test_recorded_outcome_respects_the_limits(recorded: SelectionResult) -> None:
    calls = recorded.provider_calls["tadas"]
    assert (calls.search, calls.fetch, calls.fetch_budget, calls.fetch_limit) == (1, 10, 10, 10)
    assert recorded.status == "insufficient set"
    fetched = [c for c in recorded.candidates if c.status in ("selected", "dropped")]
    assert len(fetched) == 10 and max(c.rank for c in fetched) == 10  # the top 10, in order
    assert len(recorded.selected) == 5
    per_event: dict[str | None, int] = {}
    for chosen in recorded.selected:
        per_event[chosen.event_id] = per_event.get(chosen.event_id, 0) + 1
        assert 0.25 <= chosen.final_factor <= 4.0
    assert max(per_event.values()) <= 3
    assert recorded.compliance is not None
    assert recorded.compliance.controlling_ratio == pytest.approx(1.3, rel=1e-9)
    refused = [e for e in recorded.provider_errors if "RecordNotFound" in e]
    assert len(refused) == 3 and all("Result 106" in e for e in refused)
    data = json.loads(load_real_fixture("selection", "tadas_kahramanmaras_result.json"))
    assert data["target"]["SDS"] == 1.2 and data["analysis"] == "3D"
