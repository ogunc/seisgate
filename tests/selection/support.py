"""Helpers for selection tests: spectra with known PSA and a fake provider whose records have
spectra that are known multiples of one base record."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime

import numpy as np

from seisgate.models.errors import ProviderRateLimited, RecordNotFound
from seisgate.models.record import (
    Component,
    Record,
    RecordMetadata,
    SearchQuery,
    SearchResult,
    TimeSeries,
    Units,
)
from seisgate.processing.provenance import seisgate_step
from seisgate.processing.spectra import ResponseSpectrum, response_spectrum
from seisgate.providers.base import Credentials, Provider
from seisgate.providers.manifest import AuthType, ProviderManifest
from seisgate.selection.scaling import period_grid
from seisgate.selection.target import UserSpectrum


def spectrum_from(
    psa_g: np.ndarray,
    periods: list[float],
    units: Units = Units.G,
    component: Component = Component.H1,
) -> ResponseSpectrum:
    """A ResponseSpectrum whose PSA is given (in g), expressed in `units`."""
    to_units = Units.G.si_factor / units.si_factor
    omega = 2 * np.pi / np.asarray(periods)
    psa = np.asarray(psa_g) * to_units
    sd = psa / omega**2
    return ResponseSpectrum(
        component=component,
        periods=periods,
        damping=0.05,
        sd=sd.tolist(),
        sv=(omega * sd).tolist(),
        sa=psa.tolist(),
        psv=(omega * sd).tolist(),
        psa=psa.tolist(),
        input_units=units,
        acceleration_units=units,
        velocity_units=Units.CM_S,
        displacement_units=Units.CM,
        step=seisgate_step("response_spectrum", {}),
    )


# -- a fake provider with records whose spectra are known multiples of one base record ----------

DT = 0.01
RANGE = (0.2, 1.5)
GRID = period_grid(*RANGE)


def base_signal(seed: int, seconds: float = 30.0) -> np.ndarray:
    """Deterministic band limited noise under an envelope, in g (peak about 0.3 g)."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds / DT)) * DT
    noise = np.convolve(rng.normal(size=t.size), np.ones(5) / 5, mode="same")
    envelope = (t / 5) ** 2 * np.exp(-t / 2.5)
    values = noise * envelope
    return 0.3 * values / np.max(np.abs(values))


BASE = base_signal(1)
OTHER = base_signal(2)


def base_target() -> UserSpectrum:
    """A target equal to the 5 % PSA of BASE on the scaling grid (so a record a * BASE has a
    spectrum exactly a times the target there)."""
    ts = TimeSeries.from_numpy(BASE, dt=DT, units=Units.G, component=Component.H1)
    return UserSpectrum.from_pairs(GRID, response_spectrum(ts, GRID).psa)


@dataclass
class FakeRecord:
    record_id: str
    event_id: str
    amplitude: float
    magnitude: float = 7.0
    distance_km: float = 20.0
    vs30: float = 400.0
    signal: np.ndarray = field(default_factory=lambda: BASE)

    def metadata(self, provider: str) -> RecordMetadata:
        return RecordMetadata(
            provider=provider,
            provider_record_id=self.record_id,
            event_id=self.event_id,
            event_time=datetime(2023, 2, 6, tzinfo=UTC),
            magnitude=self.magnitude,
            magnitude_type="Mw",
            station_code=self.record_id,
            epicentral_distance_km=self.distance_km,
            vs30=self.vs30,
        )

    def record(self, provider: str) -> Record:
        values = self.amplitude * self.signal
        return Record(
            metadata=self.metadata(provider),
            components=[
                TimeSeries.from_numpy(values, dt=DT, units=Units.G, component=c)
                for c in (Component.H1, Component.H2, Component.V)
            ],
        )


class FakeProvider(Provider):
    """In memory provider: search returns every record, fetch counts its calls and can refuse
    from the n-th call on (a rate limit, never to be retried)."""

    def __init__(
        self,
        records: Iterable[FakeRecord],
        *,
        name: str = "fake",
        fetch_limit: int | None = 10,
        refuse_from_call: int | None = None,
    ) -> None:
        manifest = ProviderManifest(
            name=name,
            display_name="Fake provider (tests)",
            homepage="https://fake.seisgate.invalid",  # type: ignore[arg-type]
            base_url="https://fake.seisgate.invalid",  # type: ignore[arg-type]
            auth=AuthType.NONE,
            supported_query_fields=[
                "min_magnitude", "max_magnitude", "min_distance_km", "max_distance_km",
            ],
            known_limits=["test limit"],
            fetch_limit=fetch_limit,
            formats=["memory"],
            last_verified=date(2026, 1, 1),
            fixtures_dir="tests/fixtures/none",
            synthetic=True,
        )  # fmt: skip
        super().__init__(manifest)
        self.records = {r.record_id: r for r in records}
        self.refuse_from_call = refuse_from_call
        self.search_calls = 0
        self.fetch_calls: list[str] = []

    async def _search(self, query: SearchQuery, creds: Credentials | None) -> SearchResult:
        self.search_calls += 1
        rows = [r.metadata(self.name) for r in self.records.values()]
        return SearchResult(records=rows, total=len(rows))

    async def _fetch(self, record_id: str, creds: Credentials | None) -> Record:
        self.fetch_calls.append(record_id)
        if self.refuse_from_call is not None and len(self.fetch_calls) >= self.refuse_from_call:
            raise ProviderRateLimited(self.name, retry_after=60)
        if record_id not in self.records:
            raise RecordNotFound(self.name, record_id)
        return self.records[record_id].record(self.name)

    def parse(self, raw: bytes, hint: str) -> Record:  # pragma: no cover - not used
        raise NotImplementedError

    async def healthcheck(self):  # type: ignore[no-untyped-def]  # pragma: no cover
        raise NotImplementedError
