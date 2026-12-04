"""Generate the synthetic selection replay in tests/fixtures/selection.

The live TADAS selection of P5 (SearchResult and SelectionResult) stays outside the repository.
This script makes the replay the repository uses: 26 invented rows over two invented events, the
synthetic records behind them (tools/synthetic_motion.py), and one `select()` run with the request
of tests/live/test_live_selection.py. Three of the ten fetches are answered like the records TADAS
lists but cannot deliver. Writes

- tadas_synthetic_search.json: the SearchResult, as the TADAS adapter normalizes the rows;
- tadas_synthetic_result.json: the SelectionResult.

Layouts come from the synthetic TADAS fixtures, so no private folder is needed:
    python -m tools.make_selection_synthetic_fixtures
Run it after tools/make_tadas_synthetic_fixtures; the recorded outcome is re-pinned in
tests/selection/test_select_replay.py.
"""

from __future__ import annotations

import asyncio
import functools
import json
import sys
from datetime import UTC, datetime
from typing import Any

import numpy as np

from seisgate.models.errors import RecordNotDownloadable, RecordNotFound
from seisgate.models.record import Record, SearchQuery, SearchResult
from seisgate.providers import get_provider
from seisgate.providers.base import Credentials
from seisgate.selection.select import SelectionOutcome, SelectionRequest, select
from tools.make_tadas_synthetic_fixtures import (
    EVENT_A,
    Event,
    Station,
    measured,
    record_zip,
    search_row,
)
from tools.record_fixture import FIXTURES_ROOT
from tools.synthetic_layout import REASON
from tools.synthetic_motion import Motion

OUT = FIXTURES_ROOT / "selection"
SEARCH, RESULT = "tadas_synthetic_search.json", "tadas_synthetic_result.json"
EVENT_B = Event("Synthetic Event B", 90002, "20230206120000", 7.4, 40.5, 30.5, 8.0)
PER_EVENT = 13
RETRIEVED_AT = datetime(2000, 1, 1, tzinfo=UTC)
# Ranks (1 is the closest) whose download TADAS refuses in this replay.
REFUSED_RANKS = (2, 6, 9)


def sites() -> list[tuple[Event, Station]]:
    """The 26 invented recordings: distances over the request's 0-60 km, mixed strengths."""
    rng = np.random.default_rng(2600)
    out = []
    for k, event in enumerate((EVENT_A, EVENT_B)):
        for i in range(PER_EVENT):
            number = 9911 + k * PER_EVENT + i
            repi = round(4.0 + 4.25 * i + float(rng.uniform(0, 3)), 2)
            horizontal = float(rng.uniform(260, 520))
            motion = Motion(
                seed=number,
                duration=70.0,
                pga=(
                    round(horizontal, 1),
                    round(horizontal * float(rng.uniform(0.7, 1.2)), 1),
                    round(horizontal * 0.5, 1),
                ),
                onset=8.0,
                rise=round(float(rng.uniform(2.5, 5.0)), 2),
                strong=round(float(rng.uniform(6.0, 13.0)), 2),
                decay=round(float(rng.uniform(4.0, 7.0)), 2),
                corner=round(float(rng.uniform(0.3, 1.1)), 2),
            )
            azimuth = round(float(rng.uniform(0, 360)), 1)
            out.append((event, Station(str(number), repi, azimuth, 360, "B", 7000, motion)))
    return out


@functools.lru_cache(maxsize=64)
def record_of(event: Event, site: Station) -> Record:
    layout = (FIXTURES_ROOT / "tadas" / "record_one.zip").read_bytes()
    return get_provider("tadas").parse(record_zip(layout, event, site), "asc2-zip")


def search_result() -> SearchResult:
    layout = json.loads((FIXTURES_ROOT / "tadas" / "search_small.json").read_bytes())[0]
    rows = [
        search_row(layout, event, site, 910000 + int(site.code), measured(record_of(event, site)))
        for event, site in sites()
    ]
    provider: Any = get_provider("tadas")
    result: SearchResult = provider.normalize_search(rows)
    for meta in result.records:
        meta.retrieved_at = RETRIEVED_AT
    return result


class SyntheticTadas:
    """The TADAS manifest, the synthetic search and the synthetic downloads."""

    name = "tadas"

    def __init__(self, search: SearchResult, refused: frozenset[str] = frozenset()) -> None:
        self.manifest = get_provider("tadas").manifest
        self.result = search
        self.refused = refused
        self.records = {site.record_id(event): (event, site) for event, site in sites()}
        self.queries: list[SearchQuery] = []
        self.fetches: list[str] = []

    async def search(self, query: SearchQuery, creds: Credentials | None = None) -> SearchResult:
        self.queries.append(query)
        return self.result

    async def fetch(self, record_id: str, creds: Credentials | None = None) -> Record:
        self.fetches.append(record_id)
        if record_id in self.refused:
            raise RecordNotDownloadable(
                self.name,
                record_id,
                f"TADAS has no downloadable record {record_id!r} (Result 106)",
            )
        if record_id not in self.records:
            raise RecordNotFound(self.name, record_id)
        return record_of(*self.records[record_id])


def request(**changes: Any) -> SelectionRequest:
    from tests.live.test_live_selection import REQUEST

    return REQUEST.model_copy(update=changes)


def run(search: SearchResult) -> tuple[SyntheticTadas, SelectionOutcome]:
    """One selection: a ranking without fetches tells which records the replay refuses."""

    def choose(provider: SyntheticTadas, **changes: Any) -> SelectionOutcome:
        providers: dict[str, Any] = {"tadas": provider}
        return asyncio.run(select(request(**changes), providers=providers))

    ranking = choose(SyntheticTadas(search), fetch_budget=0).result
    refused = frozenset(c.record_id for c in ranking.candidates if c.rank in REFUSED_RANKS)
    provider = SyntheticTadas(search, refused)
    return provider, choose(provider)


def write(name: str, text: str, note: str) -> None:
    layout = json.loads((FIXTURES_ROOT / "tadas" / "search_small.json.meta.json").read_bytes())
    meta = {
        "provider": "selection",
        "name": name,
        "data": "synthetic",
        "layout_from": layout["layout_from"],
        "reason": REASON,
        "note": note,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / name).write_text(text + "\n", encoding="utf-8", newline="\n")
    (OUT / f"{name}.meta.json").write_text(
        json.dumps(meta, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    print(f"wrote {OUT / name}")


def main() -> int:
    search = search_result()
    write(
        SEARCH,
        search.model_dump_json(indent=1),
        "Generated by tools/make_selection_synthetic_fixtures.py: 26 invented TADAS rows over two "
        "invented events, normalized by the TADAS adapter.",
    )
    _, outcome = run(SearchResult.model_validate_json((OUT / SEARCH).read_text("utf-8")))
    write(
        RESULT,
        outcome.result.model_dump_json(indent=1),
        "Generated by tools/make_selection_synthetic_fixtures.py: select() on the synthetic "
        "search and records.",
    )
    for chosen in outcome.result.selected:
        print(chosen.record_id, chosen.individual_factor, chosen.final_factor)
    report = outcome.result.compliance
    print(outcome.result.status, report and (report.controlling_period, report.controlling_ratio))
    return 0


if __name__ == "__main__":
    sys.exit(main())
