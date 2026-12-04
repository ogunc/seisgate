"""Operation strings and running them in order (docs/processing.md#cli).

An operation is `name[:arguments]`, the arguments comma separated, positional or key=value:

    units:to=g               units:g
    baseline:mean            baseline:linear          baseline:polynomial,order=3
    filter:bandpass,0.1,25   filter:lowpass,25,order=4,taper=0.05,zero_phase=false
    resample:dt=0.01         resample:0.01
    integrate

`force` is passed to the guarded operations (baseline, filter). One parser and one executor
for the CLI and the processing API: `run` applies operation strings, `process` runs a
ProcessRequest (operations, outputs, force, spectrum options) and builds its outputs.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from seisgate.guards import check_damping, check_operations, check_periods
from seisgate.models.errors import ProcessingError
from seisgate.models.record import ProcessingStep, Record, Units
from seisgate.processing import baseline, export, integrate, resample, units
from seisgate.processing import filter as filtering
from seisgate.processing.intensity import IntensityMeasures, intensity_measures
from seisgate.processing.peaks import PeakValues, peak_values
from seisgate.processing.spectra import (
    InputInterpolation,
    Method,
    ResponseSpectrum,
    response_spectra,
)

OPERATIONS = ("units", "baseline", "filter", "resample", "integrate")
BASELINE_METHODS = ("mean", "linear", "polynomial")
TRUE, FALSE = {"true", "yes", "1"}, {"false", "no", "0"}


@dataclass(frozen=True)
class Operation:
    name: str
    args: list[str] = field(default_factory=list)
    kwargs: dict[str, str] = field(default_factory=dict)
    text: str = ""


def parse_operation(text: str) -> Operation:
    name, _, rest = text.strip().partition(":")
    name = name.strip().lower()
    if name not in OPERATIONS:
        raise ProcessingError(f"unknown operation {name!r} in {text!r}; one of {OPERATIONS}")
    args: list[str] = []
    kwargs: dict[str, str] = {}
    for token in (t.strip() for t in rest.split(",") if t.strip()):
        key, sep, value = token.partition("=")
        if sep:
            kwargs[key.strip().lower()] = value.strip()
        elif kwargs:
            raise ProcessingError(f"positional argument {token!r} after key=value in {text!r}")
        else:
            args.append(token)
    return Operation(name, args, kwargs, text.strip())


def _number(op: Operation, value: str, what: str) -> float:
    try:
        return float(value)
    except ValueError:
        raise ProcessingError(f"{op.text!r}: {what} must be a number, got {value!r}") from None


def _flag(op: Operation, value: str) -> bool:
    if value.lower() in TRUE:
        return True
    if value.lower() in FALSE:
        return False
    raise ProcessingError(f"{op.text!r}: expected true or false, got {value!r}")


def _one(op: Operation, key: str) -> str:
    """The single argument, given positionally or as key=value."""
    values = [*op.args, *([op.kwargs[key]] if key in op.kwargs else [])]
    unknown = set(op.kwargs) - {key}
    if len(values) != 1 or unknown:
        raise ProcessingError(f"{op.text!r}: expected exactly one argument {key}=...")
    return values[0]


def apply_operation(record: Record, op: Operation, force: bool = False) -> Record:
    if op.name == "units":
        try:
            target = Units(_one(op, "to").lower())
        except ValueError:
            raise ProcessingError(
                f"{op.text!r}: unknown unit; one of {[u.value for u in Units]}"
            ) from None
        return units.convert(record, target)
    if op.name == "resample":
        return resample.resample(record, _number(op, _one(op, "dt"), "dt"))
    if op.name == "integrate":
        if op.args or op.kwargs:
            raise ProcessingError(f"{op.text!r}: integrate takes no arguments")
        return integrate.integrate(record)
    if op.name == "baseline":
        method = (op.args[0] if op.args else op.kwargs.get("method", "")).lower()
        if method not in BASELINE_METHODS:
            raise ProcessingError(f"{op.text!r}: baseline method must be one of {BASELINE_METHODS}")
        if method == "mean":
            return baseline.remove_mean(record, force=force)
        if method == "linear":
            return baseline.detrend_linear(record, force=force)
        order_text = op.args[1] if len(op.args) > 1 else op.kwargs.get("order")
        if order_text is None:
            raise ProcessingError(f"{op.text!r}: polynomial needs order=<n>")
        return baseline.detrend_polynomial(
            record, int(_number(op, order_text, "order")), force=force
        )
    # filter:<kind>,<corner>[,<corner>][,order=..][,taper=..][,zero_phase=..]
    if not op.args:
        raise ProcessingError(f"{op.text!r}: filter needs a kind and corner frequencies")
    kind, corners = op.args[0].lower(), [_number(op, c, "corner") for c in op.args[1:]]
    unknown = set(op.kwargs) - {"order", "taper", "zero_phase"}
    if unknown:
        raise ProcessingError(f"{op.text!r}: unknown filter option(s) {sorted(unknown)}")
    return filtering.butterworth(
        record,
        kind,
        corners,
        order=int(_number(op, op.kwargs.get("order", "4"), "order")),
        zero_phase=_flag(op, op.kwargs.get("zero_phase", "true")),
        taper=_number(op, op.kwargs.get("taper", "0.05"), "taper"),
        force=force,
    )


def run(record: Record, operations: Sequence[str], force: bool = False) -> Record:
    """Parse every operation first (so a typo fails before any work), then apply in order."""
    parsed = [parse_operation(text) for text in operations]
    for op in parsed:
        record = apply_operation(record, op, force)
    return record


# -- requests shared by the CLI and the API (docs/processing.md#api) ---------------------------

OutputName = Literal["record", "peaks", "intensity", "spectrum", "at2", "csv"]
JSON_OUTPUTS: tuple[OutputName, ...] = ("record", "peaks", "intensity", "spectrum")
FILE_OUTPUTS: tuple[OutputName, ...] = ("at2", "csv")


def _default_outputs() -> list[OutputName]:
    return ["record"]


class SpectrumOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    periods: list[float] | None = Field(
        default=None, description="Periods in s; default grid (110 periods, 0.01-10 s) if empty."
    )
    damping: float = Field(default=0.05, ge=0, lt=1)
    method: Method = Field(
        default="exact",
        description="exact (Nigam and Jennings, piecewise linear acceleration) or newmark (average "
        "acceleration; less accurate where the spectrum is steep).",
    )
    input_interpolation: InputInterpolation = Field(
        default="bandlimited",
        description="The input between its samples: bandlimited or linear (exact only).",
    )


class ProcessRequest(BaseModel):
    """Operations applied in order, then the requested outputs."""

    model_config = ConfigDict(extra="forbid")

    operations: list[str] = Field(
        default_factory=list,
        description="Operation strings as in the CLI, e.g. 'units:to=g', 'baseline:linear', "
        "'filter:bandpass,0.1,25', 'resample:dt=0.01', 'integrate'.",
    )
    outputs: list[OutputName] = Field(default_factory=_default_outputs, min_length=1)
    force: bool = Field(
        default=False,
        description="Repeat a baseline or filter the provider already applied (double processing).",
    )
    spectrum: SpectrumOptions | None = None


class ProcessResult(BaseModel):
    """JSON outputs; each requested output under its own key, provenance always present."""

    provenance: list[ProcessingStep]
    record: Record | None = None
    peaks: PeakValues | None = None
    intensity: IntensityMeasures | None = None
    spectrum: list[ResponseSpectrum] | None = None


@dataclass(frozen=True)
class ProcessOutcome:
    record: Record
    result: ProcessResult
    files: dict[str, tuple[str, str]]  # file name -> (content, media type)


def process(record: Record, request: ProcessRequest, stem: str = "record") -> ProcessOutcome:
    """Run request.operations on `record`, then build every requested output. The request
    guards (operation count, spectrum periods and damping) apply before any work."""
    wanted = set(request.outputs)
    options = request.spectrum or SpectrumOptions()
    check_operations(len(request.operations))
    if "spectrum" in wanted:
        check_periods(options.periods or [])
        check_damping(options.damping)
    processed = run(record, request.operations, request.force)
    result = ProcessResult(
        provenance=processed.processing,
        record=processed if "record" in wanted else None,
        peaks=peak_values(processed) if "peaks" in wanted else None,
        intensity=intensity_measures(processed) if "intensity" in wanted else None,
        spectrum=response_spectra(
            processed,
            options.periods or None,
            options.damping,
            method=options.method,
            input_interpolation=options.input_interpolation,
        )
        if "spectrum" in wanted
        else None,
    )
    files: dict[str, tuple[str, str]] = {}
    if "at2" in wanted:
        for name, text in export.at2_files(processed, stem).items():
            files[name] = (text, "text/plain")
    if "csv" in wanted:
        files[f"{stem}.csv"] = (export.to_csv(processed), "text/csv")
    return ProcessOutcome(processed, result, files)
