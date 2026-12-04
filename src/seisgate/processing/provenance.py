"""Shared helpers: building seisgate ProcessingSteps and applying an operation to a Record."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import numpy as np
import scipy

from seisgate.models.errors import AlreadyProcessed
from seisgate.models.record import ProcessingStep, Record, StepSource, TimeSeries

LIBRARY_VERSIONS = {"numpy": np.__version__, "scipy": scipy.__version__}


def seisgate_step(
    operation: str,
    parameters: dict[str, Any],
    *,
    library: str = "numpy",
    note: str | None = None,
) -> ProcessingStep:
    return ProcessingStep(
        operation=operation,
        parameters=parameters,
        source=StepSource.SEISGATE,
        library=library,
        library_version=LIBRARY_VERSIONS[library],
        timestamp=datetime.now(UTC),
        note=note,
    )


def describe(step: ProcessingStep) -> str:
    """One line naming a step, e.g. 'provider filter: type=butterworth, order=1, ...'."""
    params = ", ".join(f"{k}={v}" for k, v in step.parameters.items())
    where = f" on {', '.join(c.value for c in step.components)}" if step.components else ""
    return f"{step.source.value} {step.operation}{where}: {params}"


def guard(record: Record, operation: str, force: bool) -> ProcessingStep | None:
    """Double processing guard (docs/processing.md#double-processing-guard): refuse an operation
    the provider already applied unless force is set. Returns the provider step that a forced
    operation overrides, or None when the provider did not apply it."""
    done = next(
        (
            s
            for s in record.processing
            if s.source is StepSource.PROVIDER and s.operation == operation
        ),
        None,
    )
    if done is not None and not force:
        raise AlreadyProcessed(operation, describe(done))
    return done


def guarded_parameters(
    parameters: dict[str, Any], overridden: ProcessingStep | None
) -> dict[str, Any]:
    """Parameters of a guarded step; a forced run says so and names what it overrode."""
    if overridden is None:
        return parameters
    return {**parameters, "force": True, "overrides": describe(overridden)}


def apply(
    record: Record, transform: Callable[[TimeSeries], TimeSeries], step: ProcessingStep
) -> Record:
    """A new Record with every component transformed and `step` appended to the provenance.
    provider_series (e.g. PEER VT2, DT2) no longer match the transformed record and are
    dropped."""
    return record.model_copy(
        update={
            "components": [transform(c) for c in record.components],
            "processing": [*record.processing, step],
            "provider_series": [],
        }
    )


def with_values(ts: TimeSeries, values: np.ndarray, **changes: Any) -> TimeSeries:
    """A copy of `ts` with new samples (and optionally a new dt or units)."""
    return ts.model_copy(update={"values": np.asarray(values, dtype=float).tolist(), **changes})
