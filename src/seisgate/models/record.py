"""Canonical record, query and search result models.

Every provider adapter converts its native data into these models. They are the only shapes that
cross the API boundary, so they stay plain (lists of floats, ISO datetimes, provider strings kept
verbatim where we do not normalize them).
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Component(StrEnum):
    """Canonical component. The provider's own channel name lives in TimeSeries.original_channel."""

    H1 = "H1"
    H2 = "H2"
    V = "V"


class Quantity(StrEnum):
    ACCELERATION = "acceleration"
    VELOCITY = "velocity"
    DISPLACEMENT = "displacement"


class Units(StrEnum):
    """Sample units. Converting is one explicit operation (seisgate.processing.units.convert);
    nothing converts implicitly. gal is an alias of cm/s2."""

    G = "g"
    M_S2 = "m/s2"
    CM_S2 = "cm/s2"
    GAL = "gal"
    M_S = "m/s"
    CM_S = "cm/s"
    M = "m"
    CM = "cm"

    @property
    def quantity(self) -> Quantity:
        return _UNIT_QUANTITY[self]

    @property
    def si_factor(self) -> float:
        """Multiply by this to get SI (m/s2, m/s, m)."""
        return _UNIT_SI_FACTOR[self]


STANDARD_GRAVITY = 9.80665  # m/s2 per g
_UNIT_QUANTITY = {
    Units.G: Quantity.ACCELERATION,
    Units.M_S2: Quantity.ACCELERATION,
    Units.CM_S2: Quantity.ACCELERATION,
    Units.GAL: Quantity.ACCELERATION,
    Units.M_S: Quantity.VELOCITY,
    Units.CM_S: Quantity.VELOCITY,
    Units.M: Quantity.DISPLACEMENT,
    Units.CM: Quantity.DISPLACEMENT,
}
_UNIT_SI_FACTOR = {
    Units.G: STANDARD_GRAVITY,
    Units.M_S2: 1.0,
    Units.CM_S2: 0.01,
    Units.GAL: 0.01,
    Units.M_S: 1.0,
    Units.CM_S: 0.01,
    Units.M: 1.0,
    Units.CM: 0.01,
}

# The P0 name, from when only acceleration units existed; provider parsers still use it.
AccelerationUnits = Units


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class TimeSeries(BaseModel):
    """One component of a record, sampled at constant dt. Providers deliver acceleration;
    integration (seisgate.processing.integrate) yields velocity and displacement series."""

    dt: float = Field(gt=0, description="Sampling interval in seconds.")
    values: list[float]
    units: Units
    component: Component
    original_channel: str | None = Field(
        default=None, description="Channel name exactly as the provider labels it (e.g. HNE, N-S)."
    )

    @property
    def npts(self) -> int:
        return len(self.values)

    @property
    def duration(self) -> float:
        return self.dt * max(self.npts - 1, 0)

    def to_numpy(self) -> np.ndarray:
        """Internal helper for processing code; the API boundary always uses lists."""
        return np.asarray(self.values, dtype=float)

    @classmethod
    def from_numpy(
        cls,
        values: np.ndarray,
        *,
        dt: float,
        units: Units,
        component: Component,
        original_channel: str | None = None,
    ) -> TimeSeries:
        return cls(
            dt=dt,
            values=np.asarray(values, dtype=float).tolist(),
            units=units,
            component=component,
            original_channel=original_channel,
        )


class RecordMetadata(BaseModel):
    """Provider independent description of one record (event + station + recording)."""

    provider: str
    provider_record_id: str

    event_id: str | None = None
    event_time: datetime | None = Field(default=None, description="Origin time, UTC.")
    magnitude: float | None = None
    magnitude_type: str | None = None
    hypocenter_lat: float | None = Field(default=None, ge=-90, le=90)
    hypocenter_lon: float | None = Field(default=None, ge=-180, le=180)
    hypocenter_depth_km: float | None = None

    station_code: str | None = None
    station_name: str | None = None
    station_lat: float | None = Field(default=None, ge=-90, le=90)
    station_lon: float | None = Field(default=None, ge=-180, le=180)
    vs30: float | None = Field(default=None, gt=0, description="m/s")
    site_class: str | None = Field(
        default=None, description="Site class string as the provider gives it."
    )
    instrument_type: str | None = None

    epicentral_distance_km: float | None = Field(default=None, ge=0)
    hypocentral_distance_km: float | None = Field(default=None, ge=0)
    rjb_km: float | None = Field(default=None, ge=0)
    rrup_km: float | None = Field(default=None, ge=0)

    source_url: str | None = None
    retrieved_at: datetime | None = Field(
        default=None, description="When seisgate fetched it, UTC."
    )
    raw: dict[str, Any] = Field(
        default_factory=dict, description="Provider fields that the canonical model does not cover."
    )

    @field_validator("event_time", "retrieved_at")
    @classmethod
    def _utc(cls, value: datetime | None) -> datetime | None:
        return _as_utc(value)


class StepSource(StrEnum):
    PROVIDER = "provider"  # done by the provider before download, read from its header
    SEISGATE = "seisgate"  # applied by seisgate's processing code


class ProcessingStep(BaseModel):
    """One entry of a record's provenance (docs/processing.md#provenance-model)."""

    operation: str = Field(description="baseline, filter, units, resample, integrate, ...")
    parameters: dict[str, Any] = Field(default_factory=dict)
    source: StepSource
    library: str | None = Field(default=None, description="e.g. scipy; empty for provider steps")
    library_version: str | None = None
    timestamp: datetime | None = Field(
        default=None, description="When seisgate applied it, UTC; empty for provider steps."
    )
    components: list[Component] = Field(
        default_factory=list, description="Components the step applies to; empty means all."
    )
    note: str | None = None

    @field_validator("timestamp")
    @classmethod
    def _utc(cls, value: datetime | None) -> datetime | None:
        return _as_utc(value)


class Record(BaseModel):
    metadata: RecordMetadata
    components: list[TimeSeries] = Field(min_length=1)
    processing: list[ProcessingStep] = Field(
        default_factory=list, description="Provenance, oldest first."
    )
    provider_series: list[TimeSeries] = Field(
        default_factory=list,
        description="Velocity and displacement series the provider delivered with the "
        "acceleration (PEER VT2 and DT2), as delivered. They describe the unprocessed record, "
        "so every processing operation drops them.",
    )

    @model_validator(mode="after")
    def _unique_components(self) -> Record:
        seen = [c.component for c in self.components]
        if len(seen) != len(set(seen)):
            raise ValueError(f"duplicate components in record: {[str(c) for c in seen]}")
        return self

    def component(self, component: Component) -> TimeSeries | None:
        return next((c for c in self.components if c.component == component), None)


class SearchQuery(BaseModel):
    """Common search parameters. Every field is optional.

    Each provider lists in its manifest which fields it supports. A provider receiving a set field
    it does not support raises UnsupportedParameter; fields are never silently ignored.
    """

    model_config = ConfigDict(extra="forbid")

    start_time: datetime | None = None
    end_time: datetime | None = None
    min_magnitude: float | None = None
    max_magnitude: float | None = None
    min_distance_km: float | None = Field(default=None, ge=0)
    max_distance_km: float | None = Field(default=None, ge=0)
    min_vs30: float | None = Field(default=None, gt=0)
    max_vs30: float | None = Field(default=None, gt=0)
    station_code: str | None = None
    event_id: str | None = None
    min_lat: float | None = Field(default=None, ge=-90, le=90)
    max_lat: float | None = Field(default=None, ge=-90, le=90)
    min_lon: float | None = Field(default=None, ge=-180, le=180)
    max_lon: float | None = Field(default=None, ge=-180, le=180)
    page: int | None = Field(default=None, ge=1)
    limit: int | None = Field(default=None, ge=1)

    @field_validator("start_time", "end_time")
    @classmethod
    def _utc(cls, value: datetime | None) -> datetime | None:
        return _as_utc(value)

    @model_validator(mode="after")
    def _ranges(self) -> SearchQuery:
        pairs = [
            ("start_time", "end_time"),
            ("min_magnitude", "max_magnitude"),
            ("min_distance_km", "max_distance_km"),
            ("min_vs30", "max_vs30"),
            ("min_lat", "max_lat"),
            ("min_lon", "max_lon"),
        ]
        for low, high in pairs:
            lo, hi = getattr(self, low), getattr(self, high)
            if lo is not None and hi is not None and lo > hi:
                raise ValueError(f"{low} must not exceed {high}")
        return self

    def set_fields(self) -> set[str]:
        """Names of fields the caller actually set to a non-null value."""
        return {name for name, value in self if value is not None}


class SearchResult(BaseModel):
    records: list[RecordMetadata] = Field(default_factory=list)
    total: int | None = Field(
        default=None, ge=0, description="Total matches if the provider reports it."
    )
    truncated: bool = False
    provider_notes: list[str] = Field(default_factory=list)
