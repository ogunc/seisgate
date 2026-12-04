"""Selection with a fake provider (docs/selection.md#selection-algorithm).

Every fake record is an exact multiple a of one base signal, and the target is the base's PSA
on the scaling grid, so a record's spectrum is exactly a times the target and its individual
factor is 1/a (3D: 1.3 / (sqrt(2) a), both horizontals being a times the base).
"""

from __future__ import annotations

import numpy as np
import pytest

from seisgate.models.errors import LimitExceeded
from seisgate.selection.select import SelectionRequest, TargetParameters, select
from tests.selection.support import GRID, OTHER, RANGE, FakeProvider, FakeRecord, base_target

TARGET = base_target()


def request(**changes: object) -> SelectionRequest:
    data: dict[str, object] = {
        "target": TargetParameters(periods=list(TARGET.periods), ordinates=list(TARGET.ordinates)),
        "analysis": "2D",
        "period_range": RANGE,
        "providers": ["fake"],
        "prefilter": {"min_magnitude": 6.0, "max_magnitude": 8.0, "max_distance_km": 50.0},
        "scenario": {"magnitude": 7.0, "distance_km": 20.0},
    }
    data.update(changes)
    return SelectionRequest.model_validate(data)


def five_events(n: int = 15) -> list[FakeRecord]:
    """n records, three per event, distances 5, 10, ... km (closer = better ranked)."""
    return [
        FakeRecord(
            record_id=f"R{i:02d}",
            event_id=f"EV{i // 3}",
            amplitude=0.5 + 0.1 * i,
            distance_km=20.0 + i,  # R00 is closest to the 20 km scenario
        )
        for i in range(n)
    ]


async def test_selects_expected_set_and_factors() -> None:
    provider = FakeProvider(five_events(15), fetch_limit=15)
    outcome = await select(request(fetch_budget=15), providers={"fake": provider})
    result = outcome.result
    # every misfit is zero, so the order is the rank: R00..R10 by distance to the scenario
    assert [s.record_id for s in result.selected] == [f"R{i:02d}" for i in range(11)]
    for s in result.selected:
        amplitude = 0.5 + 0.1 * int(s.record_id[1:])
        assert s.individual_factor == pytest.approx(1 / amplitude, rel=1e-9)
        assert s.final_factor == s.individual_factor and s.misfit < 1e-9
    assert result.status == "pass" and result.compliance is not None
    assert result.compliance.controlling_ratio == pytest.approx(1.0, abs=1e-9)
    assert result.common_factor == 1.0
    assert result.provider_calls["fake"].search == 1 and result.provider_calls["fake"].fetch == 15
    dropped = {c.record_id: c.reason for c in result.candidates if c.status == "dropped"}
    assert dropped == {f"R{i:02d}": "set already complete" for i in range(11, 15)}
    scaled = outcome.scaled_records["fake:R00"]
    assert scaled.processing[-1].operation == "scale"
    assert scaled.processing[-1].parameters == {"factor": pytest.approx(2.0)}
    assert max(abs(v) for v in scaled.components[0].values) == pytest.approx(0.3, rel=1e-9)
    assert result.spectra_steps and result.spectra_steps[0]["operation"] == "response_spectrum"


async def test_event_limit() -> None:
    """Six records from EV0 rank first; only three may join the set."""
    records = [FakeRecord(f"A{i}", "EV0", 1.0, distance_km=20.0 + 0.1 * i) for i in range(6)]
    records += [FakeRecord(f"B{i}", f"EV{1 + i}", 1.0, distance_km=30.0) for i in range(8)]
    provider = FakeProvider(records, fetch_limit=14)
    result = (await select(request(fetch_budget=14), providers={"fake": provider})).result
    chosen = [s.record_id for s in result.selected]
    assert chosen.count("A0") + chosen.count("A1") + chosen.count("A2") == 3
    assert not {"A3", "A4", "A5"} & set(chosen) and len(chosen) == 11
    reasons = {c.record_id: c.reason for c in result.candidates}
    assert reasons["A3"] == "already 3 records from event EV0"
    assert result.compliance is not None and result.compliance.rules[1].passed


async def test_fetch_budget_is_respected_exactly() -> None:
    provider = FakeProvider(five_events(20), fetch_limit=15)
    result = (await select(request(fetch_budget=12), providers={"fake": provider})).result
    assert len(provider.fetch_calls) == 12 and result.provider_calls["fake"].fetch == 12
    assert provider.fetch_calls == [f"R{i:02d}" for i in range(12)]  # in rank order
    not_fetched = [c.record_id for c in result.candidates if c.status == "not fetched"]
    assert not_fetched == [f"R{i:02d}" for i in range(12, 20)]


async def test_budget_never_exceeds_the_provider_limit() -> None:
    """A budget above the provider's fetch_limit is refused explicitly (P6.5) before any
    provider request; no budget means the limit itself."""
    provider = FakeProvider(five_events(20), fetch_limit=10)
    with pytest.raises(LimitExceeded, match="fetch budget 50 for fake is above its documented"):
        await select(request(fetch_budget=50), providers={"fake": provider})
    assert provider.search_calls == 0 and not provider.fetch_calls
    at_limit = (await select(request(fetch_budget=10), providers={"fake": provider})).result
    assert len(provider.fetch_calls) == 10 and at_limit.provider_calls["fake"].fetch_budget == 10
    assert any("smaller than the set size 11" in n for n in at_limit.notes)
    assert at_limit.status == "insufficient set" and len(at_limit.selected) == 10
    default = FakeProvider(five_events(20), fetch_limit=10)
    await select(request(), providers={"fake": default})  # no budget: the limit
    assert len(default.fetch_calls) == 10


async def test_refusal_is_reported_and_not_retried() -> None:
    provider = FakeProvider(five_events(15), fetch_limit=15, refuse_from_call=4)
    result = (await select(request(fetch_budget=15), providers={"fake": provider})).result
    assert len(provider.fetch_calls) == 4  # the 4th call was refused; nothing after, no retry
    assert len(result.provider_errors) == 1
    assert "ProviderRateLimited" in result.provider_errors[0]
    assert "nothing retried" in result.provider_errors[0]
    assert result.status == "insufficient set" and len(result.selected) == 3
    assert result.compliance is not None and result.compliance.status == "insufficient set"


async def test_factor_bounds_drop_records() -> None:
    records = [*five_events(12), FakeRecord("WEAK", "EV9", 0.1, distance_km=20.0)]
    provider = FakeProvider(records, fetch_limit=13)
    result = (await select(request(fetch_budget=13), providers={"fake": provider})).result
    weak = next(c for c in result.candidates if c.record_id == "WEAK")
    assert weak.status == "dropped" and weak.reason == "scale factor 10 outside bounds 0.25-4"
    assert "WEAK" not in [s.record_id for s in result.selected]


async def test_3d_factors_use_srss_and_1_3() -> None:
    provider = FakeProvider(five_events(11), fetch_limit=11)
    result = (
        await select(request(analysis="3D", fetch_budget=11), providers={"fake": provider})
    ).result
    for s in result.selected:
        amplitude = 0.5 + 0.1 * int(s.record_id[1:])
        assert s.individual_factor == pytest.approx(1.3 / (np.sqrt(2) * amplitude), rel=1e-9)
        assert len(s.components) == 2
    assert result.status == "pass" and result.compliance is not None
    assert result.compliance.required_ratio == 1.3
    assert result.compliance.controlling_ratio == pytest.approx(1.3, rel=1e-9)


async def test_common_factor_is_raised_minimally() -> None:
    """Half the records have another signal: individual factors fit on average but leave the
    mean below the target somewhere; every factor is raised by the same minimal factor."""
    records = five_events(12)
    for record in records[1::2]:
        record.signal = OTHER
    provider = FakeProvider(records, fetch_limit=12)
    result = (await select(request(fetch_budget=12), providers={"fake": provider})).result
    assert result.common_factor > 1.0
    assert result.compliance is not None and result.compliance.passed
    assert result.compliance.controlling_ratio == pytest.approx(1.0, rel=1e-9)
    for s in result.selected:
        assert s.final_factor == pytest.approx(s.individual_factor * result.common_factor)
    assert any("every factor multiplied by" in n for n in result.notes)


async def test_local_prefilter_for_unsupported_fields() -> None:
    records = five_events(12)
    records[0].vs30 = 150.0
    provider = FakeProvider(records, fetch_limit=12)
    req = request(
        fetch_budget=12,
        prefilter={"min_magnitude": 6.0, "max_magnitude": 8.0, "min_vs30": 200.0},
    )
    result = (await select(req, providers={"fake": provider})).result
    filtered = next(c for c in result.candidates if c.record_id == "R00")
    assert filtered.status == "filtered" and "min_vs30 applied locally" in (filtered.reason or "")
    assert "R00" not in provider.fetch_calls
    assert any("['min_vs30'] not supported upstream" in n for n in result.notes)


def test_request_validation() -> None:
    with pytest.raises(ValueError, match="exactly one of tp or period_range"):
        request(tp=1.0)
    with pytest.raises(ValueError, match="exactly one of"):
        TargetParameters(sds=1.0, sd1=0.4, ss=1.0)
    assert request(period_range=None, tp=1.0).range() == (0.2, 1.5)
    assert GRID[0] == pytest.approx(0.2)
