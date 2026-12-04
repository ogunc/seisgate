"""Record selection: prefilter, bounded fetch, spectrum based ranking and set assembly
(docs/selection.md#selection-algorithm).

Steps, in order:
1. Search every provider with the metadata prefilter. Fields a provider does not support are
   not sent to it; they are applied locally to the returned metadata and the result says so.
2. Rank candidates by metadata closeness to the scenario (`closeness`, documented below).
3. Fetch at most the fetch budget of top candidates per provider, one record per fetch call.
   The budget never exceeds the provider's documented limit (manifest fetch_limit, else
   DEFAULT_FETCH_LIMIT). A refusal (rate limit, authentication) stops fetching from that
   provider and is reported; nothing is retried. Uploaded records (imported from an import
   provider's archive, e.g. a PEER ZIP) join the pool as candidates of their provider with the
   whole prefilter applied locally; they need no fetch, so no budget applies to them.
4. 5 % damped PSA on the scaling grid for each fetched record (both horizontals for 3D).
5. Individual factor per record (2D: the better fitting horizontal component; 3D: the SRSS of
   both against 1.3 x target); records outside the factor bounds are dropped.
6. Greedy assembly in order of individual misfit under the per earthquake limit, then the TBDY
   2018 compliance check. If the spectrum rule fails, every factor is multiplied by the same
   minimal common factor that makes it pass (compliance.common_factor_to_pass).
7. A SelectionResult with the chosen records, factors, compliance report, every candidate and
   why it was dropped, provider errors and the number of provider calls.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from seisgate.guards import check_fetch_total, check_period_range
from seisgate.models.errors import (
    LimitExceeded,
    ProcessingError,
    ProviderAuthFailed,
    ProviderAuthRequired,
    ProviderError,
    ProviderRateLimited,
    SeisgateError,
)
from seisgate.models.record import Component, Record, RecordMetadata, SearchQuery
from seisgate.processing.spectra import ResponseSpectrum, response_spectrum
from seisgate.providers import get_provider
from seisgate.providers.base import Credentials, Provider
from seisgate.selection.compliance import (
    MIN_SETS,
    REQUIRED_RATIO,
    Analysis,
    ComplianceReport,
    ScaledSet,
    check_compliance,
    period_range_from_tp,
)
from seisgate.selection.scaling import (
    Method,
    ScaleFactor,
    apply_scale,
    period_grid,
    scale_factor,
    scale_factor_srss,
)
from seisgate.selection.target import TargetSpectrum, TBDYSpectrum, UserSpectrum

DEFAULT_FETCH_LIMIT = 10  # providers whose manifest documents no fetch_limit
DEFAULT_FACTOR_BOUNDS = (0.25, 4.0)
# Refusals that end fetching from a provider for this request (never retried).
STOP_FETCHING = (ProviderRateLimited, ProviderAuthFailed, ProviderAuthRequired)
# closeness weights: one "unit" of mismatch is 0.5 magnitude units or a factor of e in distance
# or Vs30; a missing value costs one unit.
MAGNITUDE_SCALE = 0.5
MISSING_PENALTY = 1.0


# -- request -------------------------------------------------------------------------------------


class TargetParameters(BaseModel):
    """TBDY 2018 spectrum from SDS and SD1, or from SS, S1 and site class; or a user spectrum."""

    model_config = ConfigDict(extra="forbid")

    sds: float | None = Field(default=None, gt=0)
    sd1: float | None = Field(default=None, gt=0)
    ss: float | None = Field(default=None, ge=0)
    s1: float | None = Field(default=None, ge=0)
    site_class: str | None = None
    tl: float = Field(default=6.0, gt=0, description="TBDY 2018 2.3.4.1 fixes TL = 6 s.")
    periods: list[float] | None = Field(default=None, description="user spectrum periods, s")
    ordinates: list[float] | None = Field(default=None, description="user spectrum ordinates")
    units: str = Field(default="g", description="units of the user spectrum ordinates")

    @model_validator(mode="after")
    def _one_kind(self) -> TargetParameters:
        kinds = [
            self.sds is not None or self.sd1 is not None,
            self.ss is not None or self.s1 is not None or self.site_class is not None,
            self.periods is not None or self.ordinates is not None,
        ]
        if sum(kinds) != 1:
            raise ValueError(
                "give exactly one of: sds and sd1; ss, s1 and site_class; periods and ordinates"
            )
        return self

    def spectrum(self) -> TBDYSpectrum | UserSpectrum:
        if self.sds is not None or self.sd1 is not None:
            if self.sds is None or self.sd1 is None:
                raise ProcessingError("give both sds and sd1")
            return TBDYSpectrum.from_sds_sd1(self.sds, self.sd1, self.tl)
        if self.periods is not None or self.ordinates is not None:
            if self.periods is None or self.ordinates is None:
                raise ProcessingError("give both periods and ordinates")
            return UserSpectrum.from_pairs(self.periods, self.ordinates, self.units)
        if self.ss is None or self.s1 is None or self.site_class is None:
            raise ProcessingError("give ss, s1 and site_class")
        return TBDYSpectrum.from_ss_s1(self.ss, self.s1, self.site_class, self.tl)


class Prefilter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start_time: datetime | None = None
    end_time: datetime | None = None
    min_magnitude: float | None = None
    max_magnitude: float | None = None
    min_distance_km: float | None = Field(default=None, ge=0)
    max_distance_km: float | None = Field(default=None, ge=0)
    min_vs30: float | None = Field(default=None, gt=0)
    max_vs30: float | None = Field(default=None, gt=0)


class Scenario(BaseModel):
    """The design scenario candidates are ranked against; defaults to the prefilter midpoints."""

    model_config = ConfigDict(extra="forbid")

    magnitude: float | None = None
    distance_km: float | None = Field(default=None, gt=0)
    vs30: float | None = Field(default=None, gt=0)


class SelectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target: TargetParameters
    analysis: Analysis = "3D"
    tp: float | None = Field(default=None, gt=0, description="dominant period Tp, s")
    period_range: tuple[float, float] | None = None
    set_size: int = Field(default=MIN_SETS, ge=1, le=100)
    max_per_event: int = Field(default=3, ge=1)
    factor_bounds: tuple[float, float] = DEFAULT_FACTOR_BOUNDS
    prefilter: Prefilter = Field(default_factory=Prefilter)
    scenario: Scenario = Field(default_factory=Scenario)
    providers: list[str] = Field(
        default_factory=list,
        description="Live providers to search and fetch from; may be empty when the request "
        "carries uploaded records (POST /select multipart, seisgate select --records).",
    )
    fetch_budget: int | dict[str, int] | None = Field(
        default=None,
        description="Records fetched per provider; default and maximum: the provider's limit.",
    )
    method: Method = "lsq"

    @model_validator(mode="after")
    def _check(self) -> SelectionRequest:
        if (self.tp is None) == (self.period_range is None):
            raise ValueError("give exactly one of tp or period_range")
        low, high = self.factor_bounds
        if not 0 < low <= high:
            raise ValueError("factor_bounds must satisfy 0 < low <= high")
        return self

    def range(self) -> tuple[float, float]:
        return period_range_from_tp(self.tp) if self.tp is not None else self.period_range  # type: ignore[return-value]


# -- result --------------------------------------------------------------------------------------


class Candidate(BaseModel):
    provider: str
    record_id: str
    event_id: str | None = None
    station_code: str | None = None
    magnitude: float | None = None
    epicentral_distance_km: float | None = None
    vs30: float | None = None
    rank: int
    closeness: float
    status: Literal["selected", "dropped", "not fetched", "filtered"]
    reason: str | None = None
    individual_factor: float | None = None
    misfit: float | None = None


class SelectedRecord(BaseModel):
    provider: str
    record_id: str
    event_id: str | None = None
    station_code: str | None = None
    magnitude: float | None = None
    epicentral_distance_km: float | None = None
    components: list[Component]
    individual_factor: float
    final_factor: float
    misfit: float
    within_bounds: bool


class ProviderCalls(BaseModel):
    search: int = 0
    fetch: int = 0
    fetch_budget: int = 0
    fetch_limit: int = 0


class SelectionResult(BaseModel):
    analysis: Analysis
    target: dict[str, Any]
    period_range: tuple[float, float]
    set_size: int
    status: Literal["pass", "fail", "insufficient set"]
    selected: list[SelectedRecord]
    common_factor: float
    compliance: ComplianceReport | None
    candidates: list[Candidate]
    provider_calls: dict[str, ProviderCalls]
    provider_errors: list[str]
    notes: list[str]
    spectra_steps: list[dict[str, Any]] = Field(
        default_factory=list, description="provenance of every spectrum computed (P4 steps)"
    )


@dataclass
class SelectionOutcome:
    result: SelectionResult
    scaled_records: dict[str, Record] = field(default_factory=dict)  # "provider:record_id"


# -- algorithm -----------------------------------------------------------------------------------


def _midpoint(low: float | None, high: float | None) -> float | None:
    if low is not None and high is not None:
        return (low + high) / 2
    return high if low is None else low


def scenario_of(request: SelectionRequest) -> Scenario:
    p, s = request.prefilter, request.scenario
    distance = s.distance_km or _midpoint(p.min_distance_km, p.max_distance_km)
    return Scenario(
        magnitude=s.magnitude
        if s.magnitude is not None
        else _midpoint(p.min_magnitude, p.max_magnitude),
        distance_km=distance if distance and distance > 0 else None,
        vs30=s.vs30 or _midpoint(p.min_vs30, p.max_vs30),
    )


def closeness(meta: RecordMetadata, scenario: Scenario) -> float:
    """Lower is closer. |M - M0| / 0.5 + |ln((R + 1) / (R0 + 1))| + |ln(Vs30 / Vs30_0)|, each term
    only when the scenario sets it; a missing record value costs 1.0."""
    score = 0.0
    if scenario.magnitude is not None:
        score += (
            abs(meta.magnitude - scenario.magnitude) / MAGNITUDE_SCALE
            if meta.magnitude is not None
            else MISSING_PENALTY
        )
    if scenario.distance_km is not None:
        r = meta.epicentral_distance_km
        score += (
            abs(math.log((r + 1) / (scenario.distance_km + 1)))
            if r is not None
            else MISSING_PENALTY
        )
    if scenario.vs30 is not None:
        score += abs(math.log(meta.vs30 / scenario.vs30)) if meta.vs30 else MISSING_PENALTY
    return score


def _local_reasons(meta: RecordMetadata, prefilter: Prefilter, local: set[str]) -> str | None:
    """Prefilter fields the provider could not apply, checked on the returned metadata."""
    checks = {
        "start_time": (meta.event_time, lambda v, b: v >= b),
        "end_time": (meta.event_time, lambda v, b: v <= b),
        "min_magnitude": (meta.magnitude, lambda v, b: v >= b),
        "max_magnitude": (meta.magnitude, lambda v, b: v <= b),
        "min_distance_km": (meta.epicentral_distance_km, lambda v, b: v >= b),
        "max_distance_km": (meta.epicentral_distance_km, lambda v, b: v <= b),
        "min_vs30": (meta.vs30, lambda v, b: v >= b),
        "max_vs30": (meta.vs30, lambda v, b: v <= b),
    }
    for name in sorted(local):
        bound = getattr(prefilter, name)
        value, ok = checks[name]
        if value is None:
            return f"{name} applied locally: record has no value"
        if not ok(value, bound):
            return f"{name} applied locally: {value} outside {bound}"
    return None


def budget_for(provider: Provider, requested: int | dict[str, int] | None) -> tuple[int, int]:
    """(budget, limit): the limit is the manifest fetch_limit or DEFAULT_FETCH_LIMIT; the budget
    is the request's value for this provider (default: the limit). A budget above the limit is
    refused explicitly (LimitExceeded), never clamped silently."""
    limit = provider.manifest.fetch_limit or DEFAULT_FETCH_LIMIT
    asked = requested.get(provider.name) if isinstance(requested, dict) else requested
    if asked is not None and asked > limit:
        raise LimitExceeded(
            "fetch_limit",
            f"fetch budget {asked} for {provider.name} is above its documented limit {limit} "
            "(manifest fetch_limit, from the provider's known_limits)",
        )
    return (limit if asked is None else max(0, asked)), limit


@dataclass
class _Fetched:
    candidate: Candidate
    record: Record
    spectra: list[ResponseSpectrum]
    fit: ScaleFactor


async def select(
    request: SelectionRequest,
    creds: Credentials | None = None,
    providers: Mapping[str, Provider] | None = None,
    uploaded: Sequence[Record] = (),
) -> SelectionOutcome:
    target: TargetSpectrum = request.target.spectrum()
    t_range = request.range()
    grid = period_grid(*t_range)
    scenario = scenario_of(request)
    notes: list[str] = []
    errors: list[str] = []
    calls: dict[str, ProviderCalls] = {}
    candidates: list[Candidate] = []
    by_provider: dict[str, list[tuple[Candidate, RecordMetadata]]] = {}
    resolved = {
        name: (providers or {}).get(name) or get_provider(name) for name in request.providers
    }
    if not resolved and not uploaded:
        raise ProcessingError("give at least one provider or uploaded records")
    for name, provider in resolved.items():
        if provider.manifest.is_import:
            raise ProcessingError(
                f"{name} is an import provider: send its archive as uploaded records instead"
            )

    # 0. guards, before any provider request: budgets within each provider's limit and the
    # total within max_fetch_total; the period range within min_period_s
    check_period_range(t_range)
    budgets = {
        name: budget_for(provider, request.fetch_budget) for name, provider in resolved.items()
    }
    check_fetch_total(sum(budget for budget, _ in budgets.values()))

    # 1. search
    wanted = {k for k, v in request.prefilter.model_dump().items() if v is not None}
    for name, provider in resolved.items():
        budget, limit = budgets[name]
        calls[name] = ProviderCalls(fetch_budget=budget, fetch_limit=limit)
        if budget < request.set_size:
            notes.append(
                f"{name}: fetch budget {budget} is smaller than the set size {request.set_size}; "
                "this provider alone cannot complete the set"
            )
        supported = wanted & set(provider.manifest.supported_query_fields)
        local = wanted - supported
        if local:
            notes.append(
                f"{name}: prefilter {sorted(local)} not supported upstream, applied locally"
            )
        query = SearchQuery(**{k: getattr(request.prefilter, k) for k in supported})
        try:
            calls[name].search += 1
            found = await provider.search(query, creds)
        except SeisgateError as exc:
            errors.append(f"{name} search: {exc.error}: {exc.detail}")
            continue
        rows = []
        for meta in found.records:
            reason = _local_reasons(meta, request.prefilter, local)
            rows.append((meta, reason))
        by_provider[name] = []
        for meta, reason in rows:
            candidate = Candidate(
                provider=name,
                record_id=meta.provider_record_id,
                event_id=meta.event_id,
                station_code=meta.station_code,
                magnitude=meta.magnitude,
                epicentral_distance_km=meta.epicentral_distance_km,
                vs30=meta.vs30,
                rank=0,
                closeness=closeness(meta, scenario),
                status="filtered" if reason else "not fetched",
                reason=reason,
            )
            candidates.append(candidate)
            if not reason:
                by_provider[name].append((candidate, meta))

    # 1b. uploaded records: candidates of their provider, the whole prefilter applied locally
    imported: dict[str, Record] = {}
    for record in uploaded:
        meta = record.metadata
        key = f"{meta.provider}:{meta.provider_record_id}"
        if key in imported or meta.provider in resolved:
            notes.append(f"uploaded record {key} given twice (or also searched); kept once")
            continue
        imported[key] = record
        reason = _local_reasons(meta, request.prefilter, wanted)
        candidates.append(
            Candidate(
                provider=meta.provider,
                record_id=meta.provider_record_id,
                event_id=meta.event_id,
                station_code=meta.station_code,
                magnitude=meta.magnitude,
                epicentral_distance_km=meta.epicentral_distance_km,
                vs30=meta.vs30,
                rank=0,
                closeness=closeness(meta, scenario),
                status="filtered" if reason else "not fetched",
                reason=reason,
            )
        )
    for name, count in Counter(r.metadata.provider for r in imported.values()).items():
        applied = f"; prefilter {sorted(wanted)} applied locally" if wanted else ""
        notes.append(
            f"{name}: {count} uploaded records, no provider calls, no fetch budget{applied}"
        )

    # 2. rank (deterministic: closeness, then provider, then record id)
    ranked = sorted(
        (c for c in candidates if c.status != "filtered"),
        key=lambda c: (c.closeness, c.provider, c.record_id),
    )
    for rank, candidate in enumerate(ranked, start=1):
        candidate.rank = rank

    # 3. bounded fetch, 4. spectra, 5. individual factors
    fetched: list[_Fetched] = []
    spectra_steps: list[dict[str, Any]] = []
    low, high = request.factor_bounds

    def consider(candidate: Candidate, record: Record) -> None:
        """Spectra and individual factor; the record joins the pool within the bounds."""
        try:
            item = _fit(candidate, record, request, target, grid, t_range)
        except ProcessingError as exc:
            candidate.status, candidate.reason = "dropped", exc.detail
            return
        spectra_steps.extend(s.step.model_dump(mode="json") for s in item.spectra)
        candidate.individual_factor, candidate.misfit = item.fit.factor, item.fit.misfit
        if not low <= item.fit.factor <= high:
            candidate.status = "dropped"
            candidate.reason = f"scale factor {item.fit.factor:.3g} outside bounds {low:g}-{high:g}"
            return
        fetched.append(item)

    for name, provider in resolved.items():
        queue = sorted((c for c, _ in by_provider.get(name, [])), key=lambda c: c.rank)
        for candidate in queue[: calls[name].fetch_budget]:
            try:
                calls[name].fetch += 1
                record = await provider.fetch(candidate.record_id, creds)
            except STOP_FETCHING as exc:
                candidate.status, candidate.reason = "dropped", f"{exc.error}: {exc.detail}"
                errors.append(
                    f"{name} fetch {candidate.record_id}: {exc.error}: {exc.detail}; "
                    "no further fetches from this provider, nothing retried"
                )
                break
            except ProviderError as exc:
                candidate.status, candidate.reason = "dropped", f"{exc.error}: {exc.detail}"
                errors.append(f"{name} fetch {candidate.record_id}: {exc.error}: {exc.detail}")
                continue
            consider(candidate, record)

    # uploaded records need no fetch: every candidate that passed the prefilter is fitted
    for candidate in sorted(candidates, key=lambda c: c.rank):
        key = f"{candidate.provider}:{candidate.record_id}"
        if key in imported and candidate.status != "filtered":
            consider(candidate, imported[key])

    # 6. greedy assembly under the per earthquake limit
    chosen: list[_Fetched] = []
    per_event: Counter[str] = Counter()
    # misfits rounded to 1e-9 so that floating point noise never overrides the rank order
    for item in sorted(fetched, key=lambda f: (round(f.fit.misfit, 9), f.candidate.rank)):
        event = item.candidate.event_id
        if len(chosen) >= request.set_size:
            item.candidate.status, item.candidate.reason = "dropped", "set already complete"
            continue
        if event is not None and per_event[event] >= request.max_per_event:
            item.candidate.status = "dropped"
            item.candidate.reason = f"already {request.max_per_event} records from event {event}"
            continue
        if event is not None:
            per_event[event] += 1
        item.candidate.status, item.candidate.reason = "selected", None
        chosen.append(item)

    compliance: ComplianceReport | None = None
    common = 1.0
    if chosen:
        sets = [_scaled_set(item, item.fit.factor) for item in chosen]
        compliance = check_compliance(
            sets, target, request.analysis, period_range=t_range,
            max_per_event=request.max_per_event,
        )  # fmt: skip
        if not compliance.rules[-1].passed:
            common = compliance.common_factor_to_pass * (1 + 1e-12)
            notes.append(
                f"mean spectrum below the requirement (ratio {compliance.controlling_ratio:.4f} at "
                f"{compliance.controlling_period:.4g} s): every factor multiplied by {common:.6g}"
            )
            sets = [_scaled_set(item, item.fit.factor * common) for item in chosen]
            compliance = check_compliance(
                sets, target, request.analysis, period_range=t_range,
                max_per_event=request.max_per_event,
            )  # fmt: skip
    if len(chosen) < request.set_size:
        notes.append(
            f"{len(chosen)} of {request.set_size} records: insufficient set (fetch budgets "
            f"{ {n: c.fetch_budget for n, c in calls.items()} })"
        )
    status: Literal["pass", "fail", "insufficient set"] = (
        "insufficient set"
        if len(chosen) < max(request.set_size, MIN_SETS) or compliance is None
        else compliance.status
    )
    selected = [
        SelectedRecord(
            provider=item.candidate.provider,
            record_id=item.candidate.record_id,
            event_id=item.candidate.event_id,
            station_code=item.candidate.station_code,
            magnitude=item.candidate.magnitude,
            epicentral_distance_km=item.candidate.epicentral_distance_km,
            components=[s.component for s in item.spectra],
            individual_factor=item.fit.factor,
            final_factor=item.fit.factor * common,
            misfit=item.fit.misfit,
            within_bounds=low <= item.fit.factor * common <= high,
        )
        for item in chosen
    ]
    if any(not s.within_bounds for s in selected):
        notes.append("after the common factor some final factors are outside the factor bounds")
    scaled = {
        f"{item.candidate.provider}:{item.candidate.record_id}": apply_scale(
            item.record, item.fit.factor * common, note="TBDY 2018 selection scale factor"
        )
        for item in chosen
    }
    result = SelectionResult(
        analysis=request.analysis,
        target=target.describe(),
        period_range=t_range,
        set_size=request.set_size,
        status=status,
        selected=selected,
        common_factor=common,
        compliance=compliance,
        candidates=sorted(candidates, key=lambda c: (c.rank == 0, c.rank, c.provider, c.record_id)),
        provider_calls=calls,
        provider_errors=errors,
        notes=notes,
        spectra_steps=spectra_steps,
    )
    return SelectionOutcome(result, scaled)


def _horizontals(record: Record) -> list[Any]:
    return [c for c in (record.component(Component.H1), record.component(Component.H2)) if c]


def _fit(
    candidate: Candidate,
    record: Record,
    request: SelectionRequest,
    target: TargetSpectrum,
    grid: Sequence[float],
    t_range: tuple[float, float],
) -> _Fetched:
    horizontals = _horizontals(record)
    if request.analysis == "3D":
        if len(horizontals) != 2:
            raise ProcessingError("3D selection needs two horizontal components")
        spectra = [response_spectrum(ts, grid) for ts in horizontals]
        fit = scale_factor_srss(
            spectra[0], spectra[1], target, t_range, request.method, REQUIRED_RATIO["3D"]
        )
        return _Fetched(candidate, record, spectra, fit)
    if not horizontals:
        raise ProcessingError("2D selection needs a horizontal component")
    options = []
    for ts in horizontals:
        spectrum = response_spectrum(ts, grid)
        options.append((scale_factor(spectrum, target, t_range, request.method), spectrum))
    fit, spectrum = min(options, key=lambda o: (o[0].misfit, o[1].component.value))
    return _Fetched(candidate, record, [spectrum], fit)


def _scaled_set(item: _Fetched, factor: float) -> ScaledSet:
    return ScaledSet(
        set_id=f"{item.candidate.provider}:{item.candidate.record_id}",
        event_id=item.candidate.event_id,
        factor=factor,
        spectra=item.spectra,
    )
