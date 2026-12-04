"""TBDY 2018 Section 2.5 compliance check for a scaled ground motion set
(docs/selection.md#tbdy-2018-compliance-rules).

Encoded from the Resmî Gazete text of 18 March 2018. Clause numbers are the code's:

- 2.5.1.3: "the number of records for one or two dimensional analysis and of record sets for
  three dimensional analysis shall be at least eleven. The number of records or record sets
  selected from the same earthquake shall not exceed three."
- 2.5.2.1(a), 2D: the mean of the spectra of all selected (scaled) records, between 0.2 Tp and
  1.5 Tp, shall not be smaller than the design spectrum (2.3.4 or 2.4.1) in that range.
- 2.5.2.1(b), 3D: for each record set the SRSS of the two horizontal component spectra is the
  resultant spectrum; the ratio of the mean resultant spectrum to the design spectrum between
  0.2 Tp and 1.5 Tp shall not be smaller than 1.3. Both horizontal components are scaled with
  the same factor. (The range may differ for isolated buildings, 14.14.4.2: pass an explicit
  period range.)
- The code sets no limit on scale factors; bounds are a selection parameter, not a rule here.

Spectra are 5 % damped PSA (the damping of the 2.3.4 design spectrum). "Not smaller than" is
checked with a relative tolerance of 1e-9 so that exact equality passes in floating point.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from typing import Literal

import numpy as np
from pydantic import BaseModel, Field

from seisgate.models.errors import ProcessingError
from seisgate.processing.spectra import ResponseSpectrum
from seisgate.selection.scaling import periods_in_range, psa_in_g, srss_psa
from seisgate.selection.target import TargetSpectrum

Analysis = Literal["2D", "3D"]
MIN_SETS = 11  # 2.5.1.3
MAX_PER_EVENT = 3  # 2.5.1.3
REQUIRED_RATIO = {"2D": 1.0, "3D": 1.3}  # 2.5.2.1(a), (b)
PERIOD_RANGE_FACTORS = (0.2, 1.5)  # 2.5.2.1: 0.2 Tp to 1.5 Tp
EQUALITY_TOLERANCE = 1e-9


class ScaledSet(BaseModel):
    """One ground motion (2D: one horizontal spectrum) or record set (3D: two horizontal
    spectra) with its scale factor."""

    set_id: str
    event_id: str | None = None
    factor: float = Field(gt=0)
    spectra: list[ResponseSpectrum] = Field(min_length=1, max_length=2)


class RuleResult(BaseModel):
    rule: str  # clause
    passed: bool
    detail: str


class ComplianceReport(BaseModel):
    analysis: Analysis
    passed: bool
    status: Literal["pass", "fail", "insufficient set"]
    rules: list[RuleResult]
    period_range: tuple[float, float]
    required_ratio: float
    controlling_period: float
    controlling_ratio: float
    common_factor_to_pass: float  # multiply every factor by this to meet the spectrum rule
    factors: dict[str, float]
    periods: list[float]
    mean_spectrum: list[float]  # g; 2D mean scaled PSA, 3D mean scaled SRSS
    target_spectrum: list[float]  # g, the design spectrum (not multiplied by 1.3)


def period_range_from_tp(tp: float) -> tuple[float, float]:
    """2.5.2.1: 0.2 Tp to 1.5 Tp."""
    if tp <= 0:
        raise ProcessingError(f"Tp must be positive, got {tp}")
    return (PERIOD_RANGE_FACTORS[0] * tp, PERIOD_RANGE_FACTORS[1] * tp)


def _set_spectrum(scaled: ScaledSet, analysis: Analysis) -> np.ndarray:
    if analysis == "2D":
        if len(scaled.spectra) != 1:
            raise ProcessingError(f"{scaled.set_id}: a 2D set member has one spectrum")
        return scaled.factor * psa_in_g(scaled.spectra[0])
    if len(scaled.spectra) != 2:
        raise ProcessingError(f"{scaled.set_id}: a 3D record set has two horizontal spectra")
    return scaled.factor * srss_psa(scaled.spectra[0], scaled.spectra[1])


def check_compliance(
    sets: Sequence[ScaledSet],
    target: TargetSpectrum,
    analysis: Analysis,
    *,
    tp: float | None = None,
    period_range: tuple[float, float] | None = None,
    min_sets: int = MIN_SETS,
    max_per_event: int = MAX_PER_EVENT,
) -> ComplianceReport:
    """Check a scaled set against TBDY 2018 2.5.1.3 and 2.5.2.1. Give Tp or an explicit range."""
    if analysis not in REQUIRED_RATIO:
        raise ProcessingError(f"analysis must be '2D' or '3D', got {analysis!r}")
    if (tp is None) == (period_range is None):
        raise ProcessingError("give exactly one of tp or period_range")
    if not sets:
        raise ProcessingError("an empty set cannot be checked")
    t_range = period_range_from_tp(tp) if tp is not None else period_range
    assert t_range is not None
    reference = sets[0].spectra[0].periods
    mask = periods_in_range(reference, t_range)
    if any(s.periods != reference for scaled in sets for s in scaled.spectra):
        raise ProcessingError("all spectra of a set must share one period grid")
    periods = np.asarray(reference)[mask]
    mean = np.mean([_set_spectrum(scaled, analysis)[mask] for scaled in sets], axis=0)
    design = target.evaluate(periods)
    ratio = mean / design
    required = REQUIRED_RATIO[analysis]
    worst = int(np.argmin(ratio))
    spectrum_ok = bool(ratio[worst] >= required * (1 - EQUALITY_TOLERANCE))

    rules = [
        RuleResult(
            rule="2.5.1.3 number of records" if analysis == "2D" else "2.5.1.3 number of sets",
            passed=len(sets) >= min_sets,
            detail=f"{len(sets)} {'records' if analysis == '2D' else 'record sets'}, "
            f"at least {min_sets} required",
        )
    ]
    per_event = Counter(s.event_id for s in sets if s.event_id is not None)
    crowded = {event: n for event, n in per_event.items() if n > max_per_event}
    unknown = sum(1 for s in sets if s.event_id is None)
    rules.append(
        RuleResult(
            rule="2.5.1.3 records per earthquake",
            passed=not crowded,
            detail=(
                f"more than {max_per_event} from {crowded}"
                if crowded
                else f"at most {max(per_event.values(), default=0)} per earthquake "
                f"(limit {max_per_event})"
            )
            + (f"; {unknown} without an event id were not counted" if unknown else ""),
        )
    )
    clause = "2.5.2.1(a) mean spectrum" if analysis == "2D" else "2.5.2.1(b) mean SRSS spectrum"
    rules.append(
        RuleResult(
            rule=clause,
            passed=spectrum_ok,
            detail=f"lowest ratio to the design spectrum {ratio[worst]:.4f} at "
            f"T = {periods[worst]:.4g} s, required {required:g} over "
            f"{t_range[0]:.4g}-{t_range[1]:.4g} s",
        )
    )
    passed = all(r.passed for r in rules)
    status: Literal["pass", "fail", "insufficient set"] = (
        "pass" if passed else "insufficient set" if len(sets) < min_sets else "fail"
    )
    return ComplianceReport(
        analysis=analysis,
        passed=passed,
        status=status,
        rules=rules,
        period_range=t_range,
        required_ratio=required,
        controlling_period=float(periods[worst]),
        controlling_ratio=float(ratio[worst]),
        common_factor_to_pass=1.0 if spectrum_ok else float(required / ratio[worst]),
        factors={s.set_id: s.factor for s in sets},
        periods=periods.tolist(),
        mean_spectrum=mean.tolist(),
        target_spectrum=design.tolist(),
    )
