"""Offline replay of a synthetic TADAS selection (docs/selection.md#verification).

tests/fixtures/selection holds the SearchResult (26 invented rows over two events) and the
SelectionResult that tools/make_selection_synthetic_fixtures.py wrote with the request of
tests/live/test_live_selection.py. Ranking is replayed with no fetches, the whole selection with
the synthetic records. The real run of 2026-10-21 is replayed in tests/real/test_real_selection.py.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

import pytest

from seisgate.models.record import Record, SearchQuery, SearchResult
from seisgate.providers import get_provider
from seisgate.providers.base import Credentials
from seisgate.selection.select import SelectionResult, select
from tests.support import FIXTURES_ROOT
from tools import make_selection_synthetic_fixtures as generator

FIXTURES = FIXTURES_ROOT / "selection"

# Pinned from the generator run; changes only when the synthetic fixtures are regenerated.
# record id: (individual factor, final factor)
EXPECTED_SET = {
    "20230206120000_9929": (1.04534305, 1.39007786),
    "20230206013000_9918": (1.58840332, 2.11222937),
    "20230206120000_9928": (1.56001022, 2.07447275),
    "20230206013000_9915": (1.89681947, 2.52235547),
    "20230206013000_9919": (1.22214867, 1.62519071),
    "20230206120000_9930": (1.35846029, 1.80645539),
}
CONTROLLING_PERIOD = 1.5
COMMON_FACTOR = 1.32978151


def load_search() -> SearchResult:
    text = (FIXTURES / generator.SEARCH).read_text(encoding="utf-8")
    return SearchResult.model_validate_json(text)


@pytest.fixture(scope="module")
def recorded() -> SelectionResult:
    text = (FIXTURES / generator.RESULT).read_text(encoding="utf-8")
    return SelectionResult.model_validate_json(text)


class Replay:
    """The TADAS manifest and the synthetic search; fetching is a test failure."""

    def __init__(self) -> None:
        self.manifest = get_provider("tadas").manifest
        self.name = "tadas"
        self.result = load_search()
        self.queries: list[SearchQuery] = []

    async def search(self, query: SearchQuery, creds: Credentials | None = None) -> SearchResult:
        self.queries.append(query)
        return self.result

    async def fetch(self, record_id: str, creds: Credentials | None = None) -> Record:
        raise AssertionError("the replay must not fetch")


async def test_ranking_replays_the_run(recorded: SelectionResult) -> None:
    replay = Replay()
    providers: dict[str, Any] = {"tadas": replay}
    result = (await select(generator.request(fetch_budget=0), providers=providers)).result
    assert len(replay.queries) == 1
    query = replay.queries[0]
    assert (query.min_magnitude, query.max_magnitude, query.max_distance_km) == (7.0, 8.0, 60.0)
    ranks = {c.record_id: (c.rank, round(c.closeness, 9)) for c in result.candidates}
    recorded_ranks = {c.record_id: (c.rank, round(c.closeness, 9)) for c in recorded.candidates}
    assert ranks == recorded_ranks and len(ranks) == 26
    assert all(c.status == "not fetched" for c in result.candidates)
    assert result.status == "insufficient set" and result.compliance is None


def test_whole_selection_replays_from_synthetic_records(recorded: SelectionResult) -> None:
    provider, outcome = generator.run(load_search())
    result = outcome.result
    assert len(provider.fetches) == 10 and len(provider.queries) == 1
    assert {c.record_id: (c.rank, c.status) for c in result.candidates} == {
        c.record_id: (c.rank, c.status) for c in recorded.candidates
    }
    for ours, theirs in zip(result.selected, recorded.selected, strict=True):
        assert ours.record_id == theirs.record_id
        assert ours.final_factor == pytest.approx(theirs.final_factor, rel=1e-6)
        assert ours.misfit == pytest.approx(theirs.misfit, rel=1e-6)
    assert result.common_factor == pytest.approx(recorded.common_factor, rel=1e-6)
    assert set(outcome.scaled_records) == {f"tadas:{r}" for r in EXPECTED_SET}


def test_expected_set_factors_and_controlling_period(recorded: SelectionResult) -> None:
    chosen = {s.record_id: (s.individual_factor, s.final_factor) for s in recorded.selected}
    assert list(chosen) == list(EXPECTED_SET)
    for record_id, factors in EXPECTED_SET.items():
        assert chosen[record_id] == pytest.approx(factors, rel=1e-6)
    assert recorded.common_factor == pytest.approx(COMMON_FACTOR, rel=1e-6)
    assert recorded.compliance is not None
    assert recorded.compliance.controlling_period == pytest.approx(CONTROLLING_PERIOD, rel=1e-6)


def test_recorded_outcome_respects_the_limits(recorded: SelectionResult) -> None:
    calls = recorded.provider_calls["tadas"]
    assert (calls.search, calls.fetch, calls.fetch_budget, calls.fetch_limit) == (1, 10, 10, 10)
    assert recorded.status == "insufficient set"
    fetched = [c for c in recorded.candidates if c.status in ("selected", "dropped")]
    assert len(fetched) == 10 and max(c.rank for c in fetched) == 10  # the top 10, in order
    assert len(recorded.selected) == 6
    per_event: Counter[str | None] = Counter()
    for chosen in recorded.selected:
        per_event[chosen.event_id] += 1
        assert 0.25 <= chosen.final_factor <= 4.0
    assert max(per_event.values()) == 3 and len(per_event) == 2
    dropped = [c.reason or "" for c in recorded.candidates if c.status == "dropped"]
    assert any("already 3 records from event" in reason for reason in dropped)
    assert recorded.compliance is not None
    assert recorded.compliance.controlling_ratio == pytest.approx(1.3, rel=1e-9)
    refused = [e for e in recorded.provider_errors if "RecordNotDownloadable" in e]
    assert len(refused) == 3 and all("Result 106" in e for e in refused)
    assert recorded.target["SDS"] == 1.2 and recorded.analysis == "3D"
