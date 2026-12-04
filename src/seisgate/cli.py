"""seisgate command line interface."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

import typer

import seisgate
from seisgate.models.errors import ProcessingError, SeisgateError
from seisgate.models.record import Record
from seisgate.providers import list_providers

app = typer.Typer(
    name="seisgate",
    help="Strong motion records from official providers, one canonical model.",
    no_args_is_help=True,
    add_completion=False,
)


def _version(value: bool) -> None:
    if value:
        typer.echo(f"seisgate {seisgate.__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option("--version", callback=_version, is_eager=True, help="Show version and exit."),
    ] = False,
) -> None:
    """seisgate: a free API, not free data. Credentials are per request and never stored."""


@app.command()
def providers() -> None:
    """List registered providers."""
    rows = [
        (
            m.name,
            m.display_name,
            m.kind,
            m.auth.value,
            m.last_verified.isoformat(),
            ", ".join(m.supported_query_fields) or "-",
        )
        for m in list_providers()
    ]
    if not rows:
        typer.echo("no providers registered")
        return
    headers = ("NAME", "DISPLAY NAME", "KIND", "AUTH", "LAST VERIFIED", "QUERY FIELDS")
    widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(headers[:-1])]

    def line(cells: tuple[str, ...]) -> str:
        fixed = "  ".join(c.ljust(w) for c, w in zip(cells[:-1], widths, strict=True))
        return f"{fixed}  {cells[-1]}"

    typer.echo(line(headers))
    for row in rows:
        typer.echo(line(row))


class OutputFormat(StrEnum):
    JSON = "json"
    CSV = "csv"
    AT2 = "at2"


def _read_record(path: Path) -> Record:
    from seisgate.processing.export import from_at2, from_json

    raw = path.read_bytes()
    if path.suffix.lower() == ".at2":
        return from_at2(raw, record_id=path.stem)
    if raw.lstrip()[:1] == b"{":
        return from_json(raw)
    raise ProcessingError(f"{path}: expected a JSON Record or an .AT2 file")


def _write_record(record: Record, out: Path, fmt: OutputFormat) -> list[Path]:
    from seisgate.processing.export import at2_files, to_csv, to_json

    if fmt is OutputFormat.JSON:
        out.write_text(to_json(record), encoding="utf-8")
        return [out]
    if fmt is OutputFormat.CSV:
        out.write_text(to_csv(record), encoding="utf-8")
        return [out]
    # AT2 holds one component: <stem>.AT2, or <stem>_H1.AT2 ... when there are several
    written = []
    for name, text in at2_files(record, out.stem).items():
        path = out.with_name(name)
        path.write_text(text, encoding="utf-8")
        written.append(path)
    return written


@app.command()
def process(
    input_path: Annotated[
        Path,
        typer.Argument(metavar="INPUT", help="A JSON Record (API, to_json) or a PEER .AT2 file."),
    ],
    op: Annotated[
        list[str] | None,
        typer.Option(
            "--op",
            help="Operation, applied in the given order (repeatable): units:to=g, "
            "baseline:mean|linear|polynomial,order=N, filter:lowpass|highpass,F or "
            "filter:bandpass,F1,F2 [,order=4,taper=0.05,zero_phase=true], "
            "resample:dt=S, integrate.",
        ),
    ] = None,
    out: Annotated[Path | None, typer.Option("--out", help="Output path.")] = None,
    fmt: Annotated[
        OutputFormat, typer.Option("--format", help="Output format.")
    ] = OutputFormat.JSON,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Filter or detrend even if the provider already did (double processing).",
        ),
    ] = False,
) -> None:
    """Process a record file: apply operations in order, write the result, print the provenance."""
    from seisgate.processing.pipeline import run
    from seisgate.processing.provenance import describe

    try:
        record = run(_read_record(input_path), op or [], force=force)
        written = _write_record(record, out, fmt) if out else []
    except SeisgateError as exc:
        typer.echo(f"error: {exc.detail}", err=True)
        raise typer.Exit(code=2) from None
    for path in written:
        typer.echo(f"wrote {path}")
    typer.echo("provenance:")
    for number, step in enumerate(record.processing, start=1):
        typer.echo(f"  {number}. {describe(step)}")
    if not record.processing:
        typer.echo("  (none)")


def _target_parameters(
    sds: float | None,
    sd1: float | None,
    ss: float | None,
    s1: float | None,
    site_class: str | None,
    tl: float,
) -> Any:
    from pydantic import ValidationError

    from seisgate.selection.select import TargetParameters

    values = {"sds": sds, "sd1": sd1, "ss": ss, "s1": s1, "site_class": site_class, "tl": tl}
    try:
        return TargetParameters.model_validate({k: v for k, v in values.items() if v is not None})
    except ValidationError as exc:
        raise ProcessingError(exc.errors()[0]["msg"]) from None


SdsOption = Annotated[float | None, typer.Option("--sds", help="TBDY 2018 SDS (g).")]
Sd1Option = Annotated[float | None, typer.Option("--sd1", help="TBDY 2018 SD1 (g).")]
SsOption = Annotated[float | None, typer.Option("--ss", help="Map spectral acceleration SS.")]
S1Option = Annotated[float | None, typer.Option("--s1", help="Map spectral acceleration S1.")]
SiteOption = Annotated[str | None, typer.Option("--site-class", help="ZA to ZE (ZF raises).")]
TlOption = Annotated[float, typer.Option("--tl", help="TL in s; TBDY 2018 fixes 6 s.")]


@app.command("target-spectrum")
def target_spectrum_command(
    sds: SdsOption = None,
    sd1: Sd1Option = None,
    ss: SsOption = None,
    s1: S1Option = None,
    site_class: SiteOption = None,
    tl: TlOption = 6.0,
    period: Annotated[
        list[float] | None,
        typer.Option("--period", help="Period in s (repeatable); default: the anchor periods."),
    ] = None,
) -> None:
    """TBDY 2018 horizontal (Eq. 2.2) and vertical (Eq. 2.5) elastic design spectrum, in g."""
    from seisgate.selection.target import ANCHOR_PERIODS_TABLE, TBDYSpectrum

    try:
        spectrum = _target_parameters(sds, sd1, ss, s1, site_class, tl).spectrum()
    except SeisgateError as exc:
        typer.echo(f"error: {exc.detail}", err=True)
        raise typer.Exit(code=2) from None
    assert isinstance(spectrum, TBDYSpectrum)
    periods = period or list(ANCHOR_PERIODS_TABLE)
    info = spectrum.describe()
    typer.echo(
        "  ".join(
            f"{k}={v:.4g}" if isinstance(v, float) else f"{k}={v}"
            for k, v in info.items()
            if k not in ("type", "units")
        )
    )
    vertical = spectrum.vertical().evaluate(periods)
    typer.echo(f"{'T (s)':>8}  {'Sae (g)':>9}  {'SaeD (g)':>9}")
    for t, h, v in zip(periods, spectrum.evaluate(periods), vertical, strict=True):
        v_text = f"{v:9.4f}" if v == v else f"{'-':>9}"  # NaN beyond TLD
        typer.echo(f"{t:8.3f}  {h:9.4f}  {v_text}")


@app.command("select")
def select_command(
    provider: Annotated[
        list[str] | None, typer.Option("--provider", help="Live provider (repeatable).")
    ] = None,
    records: Annotated[
        list[Path] | None,
        typer.Option(
            "--records",
            exists=True,
            dir_okay=False,
            help="A PEER time series ZIP you downloaded (repeatable); its records join the "
            "candidate pool without any fetch.",
        ),
    ] = None,
    sds: SdsOption = None,
    sd1: Sd1Option = None,
    ss: SsOption = None,
    s1: S1Option = None,
    site_class: SiteOption = None,
    tl: TlOption = 6.0,
    analysis: Annotated[str, typer.Option("--analysis", help="2D or 3D.")] = "3D",
    tp: Annotated[float | None, typer.Option("--tp", help="Dominant period Tp (s).")] = None,
    t_min: Annotated[
        float | None, typer.Option("--t-min", help="Explicit range start (s).")
    ] = None,
    t_max: Annotated[float | None, typer.Option("--t-max", help="Explicit range end (s).")] = None,
    set_size: Annotated[int, typer.Option("--set-size")] = 11,
    max_per_event: Annotated[int, typer.Option("--max-per-event")] = 3,
    factor_min: Annotated[float, typer.Option("--factor-min")] = 0.25,
    factor_max: Annotated[float, typer.Option("--factor-max")] = 4.0,
    budget: Annotated[
        int | None,
        typer.Option("--budget", help="Fetch budget per provider (capped at its limit)."),
    ] = None,
    start: Annotated[
        str | None, typer.Option("--start", help="Event time from (ISO, UTC).")
    ] = None,
    end: Annotated[str | None, typer.Option("--end", help="Event time to (ISO, UTC).")] = None,
    min_magnitude: Annotated[float | None, typer.Option("--min-magnitude")] = None,
    max_magnitude: Annotated[float | None, typer.Option("--max-magnitude")] = None,
    min_distance: Annotated[float | None, typer.Option("--min-distance", help="km")] = None,
    max_distance: Annotated[float | None, typer.Option("--max-distance", help="km")] = None,
    min_vs30: Annotated[float | None, typer.Option("--min-vs30")] = None,
    max_vs30: Annotated[float | None, typer.Option("--max-vs30")] = None,
    username: Annotated[str | None, typer.Option("--username", help="Provider account.")] = None,
    password: Annotated[str | None, typer.Option("--password", help="Never stored.")] = None,
    token: Annotated[str | None, typer.Option("--token", help="Never stored.")] = None,
    json_out: Annotated[Path | None, typer.Option("--json", help="Write the result JSON.")] = None,
) -> None:
    """Select and scale a TBDY 2018 ground motion set (docs/selection.md)."""
    import asyncio

    from pydantic import ValidationError

    from seisgate.providers.base import Credentials
    from seisgate.selection.select import SelectionRequest, select

    prefilter = {
        "start_time": start, "end_time": end,
        "min_magnitude": min_magnitude, "max_magnitude": max_magnitude,
        "min_distance_km": min_distance, "max_distance_km": max_distance,
        "min_vs30": min_vs30, "max_vs30": max_vs30,
    }  # fmt: skip
    creds = (
        Credentials.model_validate({"username": username, "password": password, "token": token})
        if any((username, password, token))
        else None
    )
    try:
        request = SelectionRequest.model_validate(
            {
                "target": _target_parameters(sds, sd1, ss, s1, site_class, tl),
                "analysis": analysis.upper(),
                "tp": tp,
                "period_range": (t_min, t_max) if t_min is not None or t_max is not None else None,
                "set_size": set_size,
                "max_per_event": max_per_event,
                "factor_bounds": (factor_min, factor_max),
                "prefilter": {k: v for k, v in prefilter.items() if v is not None},
                "providers": provider or [],
                "fetch_budget": budget,
            }
        )
        uploaded = [r for path in records or [] for r in _import_archive("peer", path)[0]]
        result = asyncio.run(select(request, creds, uploaded=uploaded)).result
    except ValidationError as exc:
        typer.echo(f"error: {exc.errors()[0]['msg']}", err=True)
        raise typer.Exit(code=2) from None
    except SeisgateError as exc:
        typer.echo(f"error: {exc.detail}", err=True)
        raise typer.Exit(code=2) from None
    if json_out:
        json_out.write_text(result.model_dump_json(indent=1), encoding="utf-8")
        typer.echo(f"wrote {json_out}")
    head = f"{'#':>3}  {'provider':<8} {'record':<28} {'event':<22} {'M':>4} {'R km':>6} "
    typer.echo(head + f"{'factor':>7} {'misfit':>7}")
    for number, s in enumerate(result.selected, start=1):
        typer.echo(
            f"{number:>3}  {s.provider:<8} {s.record_id[:28]:<28} {(s.event_id or '-')[:22]:<22} "
            f"{s.magnitude or 0:4.1f} {s.epicentral_distance_km or 0:6.1f} "
            f"{s.final_factor:7.3f} {s.misfit:7.3f}"
        )
    typer.echo(f"status: {result.status} ({len(result.selected)} of {result.set_size})")
    if result.compliance is not None:
        c = result.compliance
        typer.echo(
            f"controlling period {c.controlling_period:.3g} s, ratio {c.controlling_ratio:.3f} "
            f"(required {c.required_ratio:g}), common factor {result.common_factor:.4g}"
        )
    for name, calls in result.provider_calls.items():
        typer.echo(
            f"{name}: {calls.search} search, {calls.fetch} fetch (budget {calls.fetch_budget}, "
            f"limit {calls.fetch_limit})"
        )
    for line in (*result.notes, *result.provider_errors):
        typer.echo(f"note: {line}")


def _check_cell(status: Any, name: str) -> str:
    check = next((c for c in status.checks if c.name == name), None)
    if check is None:
        return "import" if status.kind == "import" else "-"
    if check.passed:
        return f"ok {check.duration_ms:.0f} ms"
    return check.error_code or "failed"


@app.command()
def doctor(
    provider: Annotated[
        list[str] | None,
        typer.Option("--provider", help="Check only this provider (repeatable)."),
    ] = None,
    live: Annotated[
        bool,
        typer.Option(
            "--live/--no-live",
            help="Also run one smoke search and one smoke fetch (the healthcheck always runs).",
        ),
    ] = False,
    out: Annotated[
        Path, typer.Option("--out", help="Status file to write (merged with an existing one).")
    ] = Path("status/providers.json"),
    json_output: Annotated[
        bool, typer.Option("--json", help="Print the status file JSON instead of the table.")
    ] = False,
) -> None:
    """Check providers and write the status file. Exit 0 all ok, 1 degraded, 2 broken.

    Makes live requests: one healthcheck per provider, plus one search and one fetch with
    --live. Credentials come from SEISGATE_<NAME>_USERNAME (or _EMAIL), _PASSWORD, _TOKEN."""
    import asyncio
    import json

    from seisgate.doctor import (
        doctor_provider_names,
        exit_code,
        read_status_file,
        run_doctor,
        write_status_file,
    )
    from seisgate.providers import get_manifest

    names = provider or doctor_provider_names()
    try:
        for name in names:
            get_manifest(name)
    except SeisgateError as exc:
        typer.echo(f"error: {exc.detail}", err=True)
        raise typer.Exit(code=2) from None
    status = asyncio.run(run_doctor(names, live=live, previous=read_status_file(out)))
    write_status_file(status, out)
    checked = [status.providers[name] for name in names]
    if json_output:
        typer.echo(json.dumps(status.model_dump(mode="json"), indent=2, sort_keys=True))
    else:
        headers = ("PROVIDER", "STATE", "KIND", "HEALTHCHECK", "SEARCH", "FETCH", "DETAIL")
        rows = [
            (
                s.provider,
                s.state.value,
                s.kind,
                *(_check_cell(s, n) for n in ("healthcheck", "search", "fetch")),
                next(
                    (c.message or "" for c in s.checks if c.name == s.failing_check),
                    s.note or "",
                )[:90],
            )
            for s in checked
        ]
        widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(headers[:-1])]
        for cells in (headers, *rows):
            fixed = "  ".join(c.ljust(w) for c, w in zip(cells[:-1], widths, strict=True))
            typer.echo(f"{fixed}  {cells[-1]}".rstrip())
        typer.echo(f"wrote {out}")
    raise typer.Exit(code=exit_code([s.state for s in checked]))


def _import_archive(provider: str, path: Path) -> tuple[list[Record], list[str]]:
    from seisgate.providers import get_provider
    from seisgate.providers.base import ImportProvider

    adapter = get_provider(provider)
    if not isinstance(adapter, ImportProvider):
        raise ProcessingError(f"{provider} is a live provider, not an import provider")
    return adapter.import_report(path.read_bytes())


@app.command("import")
def import_command(
    provider: Annotated[str, typer.Argument(help="Import provider, e.g. peer.")],
    archive: Annotated[
        Path,
        typer.Argument(
            help="The archive as downloaded (PEER: the time series ZIP).",
            exists=True,
            dir_okay=False,
        ),
    ],
    out: Annotated[Path, typer.Option("--out", help="Folder for the output files.")] = Path("."),
    fmt: Annotated[
        OutputFormat, typer.Option("--format", help="Output format.")
    ] = OutputFormat.JSON,
) -> None:
    """Import an archive you downloaded from an import provider (seisgate never contacts it).

    Writes one file per record (<provider>_<record id>.json or .csv; AT2 holds one component,
    so at2 writes <provider>_<record id>_H1.AT2, _H2 and _V). PEER: sign in at
    ngawest2.berkeley.edu in your browser, download the time series ZIP, then
    `seisgate import peer UnscaledAccRecord12345.zip --out records`."""
    try:
        imported, warnings = _import_archive(provider, archive)
        out.mkdir(parents=True, exist_ok=True)
        written: list[Path] = []
        for record in imported:
            stem = f"{provider}_{record.metadata.provider_record_id}"
            target = out / f"{stem}.{fmt.value.upper() if fmt is OutputFormat.AT2 else fmt.value}"
            written.extend(_write_record(record, target, fmt))
    except SeisgateError as exc:
        typer.echo(f"error: {exc.detail}", err=True)
        raise typer.Exit(code=2) from None
    for warning in warnings:
        typer.echo(f"warning: {warning}")
    for record in imported:
        meta = record.metadata
        components = ", ".join(c.component.value for c in record.components)
        typer.echo(
            f"{meta.provider_record_id}  {meta.event_id or '-'}  M {meta.magnitude or '-'}  "
            f"{meta.station_name or meta.station_code or '-'}  [{components}]"
        )
    typer.echo(f"imported {len(imported)} records, wrote {len(written)} files to {out}")


@app.command()
def api(
    host: Annotated[str, typer.Option(help="Interface to bind.")] = "127.0.0.1",
    port: Annotated[int, typer.Option(help="Port to bind.")] = 8000,
    reload: Annotated[bool, typer.Option(help="Reload on code changes (development).")] = False,
) -> None:
    """Run the HTTP API with uvicorn."""
    import uvicorn

    uvicorn.run("seisgate.api.app:create_app", factory=True, host=host, port=port, reload=reload)


if __name__ == "__main__":  # pragma: no cover
    app()
