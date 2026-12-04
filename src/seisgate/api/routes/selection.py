"""Target spectrum, scaling and selection routes (docs/selection.md#api).

POST /target-spectrum   TBDY 2018 or user spectrum ordinates (g), horizontal and vertical
POST /scale             one scale factor for an uploaded or provider record; optionally the
                        scaled record (JSON) or AT2
POST /select            SelectionRequest in, SelectionResult out; download "at2" gives a ZIP of
                        the scaled records with manifest.json. As multipart it also takes
                        uploaded_records: archives of an import provider (PEER ZIPs) whose
                        records join the candidate pool without any fetch
AT2 holds acceleration in g, so records are converted to g for AT2 with an explicit units step
(visible in their provenance).
"""

from __future__ import annotations

import io
import json
import math
import zipfile
from typing import Annotated, Any, Literal

import numpy as np
from fastapi import APIRouter, Body, Depends, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.datastructures import UploadFile

from seisgate.api.deps import provider_credentials
from seisgate.api.openapi_docs import (
    FETCH,
    IMPORT,
    INVALID,
    PROCESS,
    SEARCH,
    UPLOAD,
    error_responses,
    merge,
    ok,
)
from seisgate.api.routes.imports import import_provider
from seisgate.api.routes.process import UPLOAD_PROVIDER, validated
from seisgate.guards import check_period_range, check_periods
from seisgate.models.errors import ProcessingError
from seisgate.models.record import Component, Record, Units
from seisgate.processing.export import at2_files, from_at2
from seisgate.processing.spectra import DEFAULT_PERIODS, response_spectrum
from seisgate.processing.units import convert
from seisgate.providers import get_provider
from seisgate.providers.base import Credentials
from seisgate.selection.compliance import REQUIRED_RATIO, period_range_from_tp
from seisgate.selection.scaling import (
    Method,
    ScaleFactor,
    apply_scale,
    period_grid,
    scale_factor,
    scale_factor_srss,
)
from seisgate.selection.select import SelectionRequest, SelectionResult, TargetParameters, select
from seisgate.selection.target import TBDYSpectrum

router = APIRouter(tags=["selection"])

CredentialsDep = Annotated[Credentials | None, Depends(provider_credentials)]


def _finite(values: np.ndarray) -> list[float | None]:
    return [float(v) if math.isfinite(v) else None for v in values]


# -- target spectrum -----------------------------------------------------------------------------


class TargetSpectrumRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target: TargetParameters
    periods: list[float] | None = Field(
        default=None, description="Periods in s; default: T = 0 plus the 110 period default grid."
    )


class TargetSpectrumResponse(BaseModel):
    units: Literal["g"] = "g"
    target: dict[str, Any]
    periods: list[float]
    horizontal: list[float | None]
    vertical: list[float | None] | None = Field(
        default=None, description="TBDY 2018 2.3.5; null beyond TLD, absent for user spectra"
    )
    vertical_target: dict[str, Any] | None = None


TBDY_TARGET = {"sds": 1.2, "sd1": 0.5}
SELECT_EXAMPLE = {
    "target": TBDY_TARGET,
    "analysis": "3D",
    "tp": 1.0,
    "set_size": 11,
    "providers": ["tadas"],
    "fetch_budget": 10,
    "prefilter": {
        "start_time": "2023-02-06T00:00:00Z",
        "end_time": "2023-02-06T23:59:59Z",
        "min_magnitude": 7.0,
        "max_magnitude": 8.0,
        "max_distance_km": 60.0,
    },
}
SELECT_RESULT_EXAMPLE = {
    "analysis": "3D",
    "status": "insufficient set",
    "period_range": [0.2, 1.5],
    "set_size": 11,
    "selected": [
        {"provider": "tadas", "record_id": "20230206120000_9929", "event_id": "90002",
         "components": ["H1", "H2"], "individual_factor": 1.045, "final_factor": 1.390,
         "misfit": 0.128, "within_bounds": True},
    ],
    "common_factor": 1.3298,
    "provider_calls": {"tadas": {"search": 1, "fetch": 10, "fetch_budget": 10, "fetch_limit": 10}},
    "provider_errors": ["tadas fetch 20230206013000_9917: RecordNotDownloadable: ..."],
    "notes": ["tadas: fetch budget 10 is smaller than the set size 11; ..."],
}  # fmt: skip


@router.post(
    "/target-spectrum",
    tags=["selection"],
    summary="TBDY 2018 or user target spectrum",
    description="Ordinates in g of the TBDY 2018 horizontal elastic design spectrum (Eq. 2.2, "
    "from SDS and SD1 or from SS, S1 and site class via Tables 2.1 and 2.2) and of the vertical "
    "spectrum (Eq. 2.5; null beyond TLD, where the code does not define it), or of a user "
    "spectrum (log-log interpolation). The parameters are yours: seisgate does not call any "
    "hazard service. Site class ZF is refused (site specific analysis, 2.3.3.2). No provider "
    "is called.",
    responses=merge(
        ok(
            {
                "units": "g",
                "periods": [0.0, 1.0, 8.0],
                "horizontal": [0.48, 0.5, 0.046875],
                "vertical": [0.384, 0.1333, None],
                "target": {"SDS": 1.2, "SD1": 0.5, "TA": 0.0833, "TB": 0.4167, "TL": 6.0},
            }
        ),
        error_responses(*PROCESS),
    ),
)
def target_spectrum(
    request: Annotated[
        TargetSpectrumRequest,
        Body(
            openapi_examples={
                "sds_sd1": {
                    "summary": "From SDS and SD1",
                    "value": {"target": TBDY_TARGET, "periods": [0.0, 1.0, 8.0]},
                },
                "site_class": {
                    "summary": "From SS, S1 and site class",
                    "value": {"target": {"ss": 1.0, "s1": 0.3, "site_class": "ZC"}},
                },
            }
        ),
    ],
) -> TargetSpectrumResponse:
    """Ordinates in g of a TBDY 2018 elastic design spectrum (horizontal Eq. 2.2 and vertical
    Eq. 2.5) or of a user spectrum."""
    spectrum = request.target.spectrum()
    periods = request.periods if request.periods is not None else [0.0, *DEFAULT_PERIODS]
    check_periods(periods)
    response = TargetSpectrumResponse(
        target=spectrum.describe(),
        periods=periods,
        horizontal=_finite(spectrum.evaluate(periods)),
    )
    if isinstance(spectrum, TBDYSpectrum):
        vertical = spectrum.vertical()
        response.vertical = _finite(vertical.evaluate(periods))
        response.vertical_target = vertical.describe()
    return response


# -- scale -------------------------------------------------------------------------------------


class ScaleRequest(BaseModel):
    """A record (uploaded Record JSON, AT2 text, or provider and record_id) and a target."""

    model_config = ConfigDict(extra="forbid")

    record: Record | None = None
    at2: str | None = None
    provider: str | None = None
    record_id: str | None = None
    target: TargetParameters
    analysis: Literal["2D", "3D"] = "2D"
    component: Component | None = Field(
        default=None, description="2D: the component to scale; default the first horizontal"
    )
    tp: float | None = Field(default=None, gt=0)
    period_range: tuple[float, float] | None = None
    method: Method = "lsq"
    output: Literal["factor", "record", "at2"] = "factor"

    @model_validator(mode="after")
    def _check(self) -> ScaleRequest:
        sources = [self.record is not None, self.at2 is not None, self.provider is not None]
        if sum(sources) != 1 or (self.provider is None) != (self.record_id is None):
            raise ValueError("give exactly one of: record; at2; provider and record_id")
        if (self.tp is None) == (self.period_range is None):
            raise ValueError("give exactly one of tp or period_range")
        return self


class ScaleResponse(BaseModel):
    scale: ScaleFactor
    target: dict[str, Any]
    components: list[Component]
    record: Record | None = None


@router.post(
    "/scale",
    tags=["selection"],
    summary="Amplitude scale factor for one record",
    description="One constant factor (no spectral matching) that fits the record's 5 % PSA to "
    "the target over 0.2 Tp-1.5 Tp or an explicit range: 2D one component, 3D both horizontals "
    "by SRSS against 1.3 x target (TBDY 2018 2.5.2.1). The record is uploaded (Record JSON or "
    "AT2 text) or fetched from a provider (one download; credentials per request). "
    "output: factor (default), record (the scaled Record with a 'scale' step) or at2.",
    responses=merge(
        {
            200: {
                "model": ScaleResponse,
                "description": "Factor, or the scaled record (JSON or AT2).",
                "content": {
                    "application/json": {
                        "example": {
                            "scale": {
                                "factor": 1.045,
                                "misfit": 0.128,
                                "method": "lsq",
                                "period_range": [0.2, 1.5],
                                "n_periods": 50,
                                "srss": True,
                                "target_ratio": 1.3,
                            },
                            "target": {"SDS": 1.2, "SD1": 0.5},
                            "components": ["H1", "H2"],
                        }
                    },
                    "text/plain": {},
                    "application/zip": {},
                },
            }
        },
        error_responses(*FETCH, *PROCESS, *UPLOAD),
    ),
    response_model=None,
)
async def scale(
    request: Annotated[
        ScaleRequest,
        Body(
            openapi_examples={
                "provider_record": {
                    "summary": "Fetch a TADAS record and scale it (3D)",
                    "value": {
                        "provider": "tadas",
                        "record_id": "20230206013000_9901",
                        "target": TBDY_TARGET,
                        "tp": 1.0,
                        "analysis": "3D",
                    },
                },
            }
        ),
    ],
    creds: CredentialsDep,
) -> Response:
    """One amplitude scale factor (2D: one component; 3D: both horizontals by SRSS against
    1.3 x target) over 0.2 Tp-1.5 Tp or an explicit range; optionally the scaled record."""
    if request.provider is not None:
        record = await get_provider(request.provider).fetch(request.record_id or "", creds)
    elif request.at2 is not None:
        record = from_at2(request.at2)
    else:
        assert request.record is not None
        record = request.record
    if request.provider is None:
        metadata = record.metadata.model_copy(update={"provider": UPLOAD_PROVIDER})
        record = record.model_copy(update={"metadata": metadata})
    target = request.target.spectrum()
    t_range = period_range_from_tp(request.tp) if request.tp else request.period_range
    assert t_range is not None
    check_period_range(t_range)
    grid = period_grid(*t_range)
    horizontals = [c for c in record.components if c.component in (Component.H1, Component.H2)]
    if request.analysis == "3D":
        if len(horizontals) != 2:
            raise ProcessingError("3D scaling needs two horizontal components (H1 and H2)")
        h1, h2 = (response_spectrum(ts, grid) for ts in horizontals)
        fit = scale_factor_srss(h1, h2, target, t_range, request.method, REQUIRED_RATIO["3D"])
        used = [Component.H1, Component.H2]
    else:
        wanted = request.component or (horizontals[0].component if horizontals else None)
        ts = record.component(wanted) if wanted else None
        if ts is None:
            raise ProcessingError(f"record has no component {wanted}")
        fit = scale_factor(response_spectrum(ts, grid), target, t_range, request.method)
        used = [ts.component]
    if request.output == "factor":
        return JSONResponse(
            ScaleResponse(scale=fit, target=target.describe(), components=used).model_dump(
                mode="json", exclude_none=True
            )
        )
    scaled = apply_scale(record, fit.factor, note=f"scale to target over {t_range} s")
    if request.output == "record":
        body = ScaleResponse(scale=fit, target=target.describe(), components=used, record=scaled)
        return JSONResponse(body.model_dump(mode="json", exclude_none=True))
    files = at2_files(convert(scaled, Units.G), "scaled")
    headers = {"X-Seisgate-Scale-Factor": repr(fit.factor)}
    if len(files) == 1:
        [(name, text)] = files.items()
        headers["Content-Disposition"] = f'attachment; filename="{name}"'
        return Response(text, media_type="text/plain", headers=headers)
    return _zip(files, None, "scaled", headers)


# -- select ------------------------------------------------------------------------------------


class SelectRequest(SelectionRequest):
    download: Literal["at2"] | None = Field(
        default=None, description="'at2': a ZIP of the scaled records (in g) with manifest.json"
    )


def _zip(
    files: dict[str, str], manifest: dict[str, Any] | None, stem: str, headers: dict[str, str]
) -> Response:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, text in files.items():
            archive.writestr(name, text)
        if manifest is not None:
            archive.writestr("manifest.json", json.dumps(manifest, indent=1))
    headers["Content-Disposition"] = f'attachment; filename="{stem}.zip"'
    return Response(buffer.getvalue(), media_type="application/zip", headers=headers)


async def _select_input(request: Request) -> tuple[SelectRequest, list[Record]]:
    """The SelectRequest and the uploaded records: a JSON body, or multipart with a 'request'
    part (SelectRequest JSON) and any number of 'uploaded_records' parts (import provider
    archives, imported with 'uploaded_provider', default peer)."""
    body = b"".join([chunk async for chunk in request.stream()])
    if not request.headers.get("content-type", "").startswith("multipart/form-data"):
        try:
            data = json.loads(body or b"null")
        except json.JSONDecodeError as exc:
            raise ProcessingError(f"body is not valid JSON: {exc.msg}") from None
        return validated(SelectRequest, data), []

    async def replay() -> dict[str, Any]:
        return {"type": "http.request", "body": body, "more_body": False}

    form = await Request(request.scope, receive=replay).form()
    text = form.get("request")
    if not isinstance(text, str):
        raise ProcessingError("multipart /select needs a 'request' part (SelectRequest JSON)")
    try:
        select_request = validated(SelectRequest, json.loads(text))
    except json.JSONDecodeError as exc:
        raise ProcessingError(f"the 'request' part is not valid JSON: {exc.msg}") from None
    provider = form.get("uploaded_provider") or "peer"
    if not isinstance(provider, str):
        raise ProcessingError("'uploaded_provider' must be a text field")
    adapter = import_provider(provider)
    records: list[Record] = []
    for upload in form.getlist("uploaded_records"):
        if not isinstance(upload, UploadFile):
            raise ProcessingError("'uploaded_records' parts must be files (e.g. a PEER ZIP)")
        records.extend(adapter.import_archive(await upload.read()))
    return select_request, records


SELECT_BODY = {
    "required": True,
    "content": {
        "application/json": {
            "schema": {"$ref": "#/components/schemas/SelectRequest"},
            "examples": {"tadas_3d": {"summary": "A 3D selection from TADAS",
                                      "value": SELECT_EXAMPLE}},
        },
        "multipart/form-data": {
            "schema": {
                "type": "object",
                "required": ["request"],
                "properties": {
                    "request": {"type": "string",
                                "description": "SelectRequest as JSON text; providers may be []"},
                    "uploaded_records": {
                        "type": "array",
                        "items": {"type": "string", "format": "binary"},
                        "description": "Archives you downloaded from an import provider (PEER "
                        "time series ZIPs); their records join the candidate pool, no fetch",
                    },
                    "uploaded_provider": {"type": "string", "default": "peer",
                                          "description": "Import provider of the archives"},
                },
            },
            "example": {
                "request": '{"target": {"sds": 1.2, "sd1": 0.5}, "tp": 1.0, "providers": []}',
                "uploaded_records": ["(binary: UnscaledAccRecord12345.zip)"],
            },
        },
    },
}  # fmt: skip


@router.post(
    "/select",
    tags=["selection"],
    summary="Select and scale a TBDY 2018 ground motion set",
    description="Searches the providers with the metadata prefilter, ranks candidates by "
    "closeness to the scenario, fetches at most the fetch budget per provider (never above the "
    "provider's documented fetch_limit; TADAS guest: 10), computes 5 % PSA, scales each record "
    "and assembles the set under the TBDY 2018 rules (2.5.1.3: at least 11, at most 3 per "
    "earthquake; 2.5.2.1 spectrum rule). Provider refusals are reported in the result and never "
    "retried; a partial set is returned with status 'insufficient set'. download: at2 returns a "
    "ZIP of the scaled records with manifest.json. Credentials per request. As "
    "multipart/form-data the request also takes uploaded_records: PEER time series ZIPs you "
    "downloaded yourself; their records join the candidate pool as provider 'peer' with the "
    "prefilter applied locally and no fetch budget (no provider is called for them). "
    "providers may then be empty. A ZIP of up to a few dozen records is the intended size; "
    "PEER gives no epicentral distance or origin time, so distance and time prefilters drop "
    "PEER records.",
    responses=merge(
        {
            200: {
                "model": SelectionResult,
                "description": "The SelectionResult, or with download=at2 a ZIP.",
                "content": {
                    "application/json": {"example": SELECT_RESULT_EXAMPLE},
                    "application/zip": {},
                },
            }
        },
        error_responses(*SEARCH, *INVALID, *PROCESS, *UPLOAD, *IMPORT),
    ),
    response_model=None,
    openapi_extra={"requestBody": SELECT_BODY},
)
async def select_records(raw_request: Request, creds: CredentialsDep) -> Response:
    """Search, bounded fetch (never above a provider's documented limit, refusals reported and
    not retried), ranking, scaling and TBDY 2018 compliance; see docs/selection.md. Optional
    uploaded records (PEER ZIPs, multipart) join the pool without any fetch."""
    request, uploaded = await _select_input(raw_request)
    outcome = await select(
        SelectionRequest.model_validate(request.model_dump(exclude={"download"})),
        creds,
        uploaded=uploaded,
    )
    result = outcome.result
    if request.download != "at2":
        return JSONResponse(result.model_dump(mode="json"))
    files: dict[str, str] = {}
    entries = []
    for chosen in result.selected:
        key = f"{chosen.provider}:{chosen.record_id}"
        stem = "".join(c if c.isalnum() or c in "-_." else "_" for c in key)
        record_files = at2_files(convert(outcome.scaled_records[key], Units.G), stem)
        files.update(record_files)
        entries.append(
            {
                "provider": chosen.provider,
                "record_id": chosen.record_id,
                "event_id": chosen.event_id,
                "station_code": chosen.station_code,
                "factor": chosen.final_factor,
                "individual_factor": chosen.individual_factor,
                "files": sorted(record_files),
            }
        )
    manifest = {
        "status": result.status,
        "analysis": result.analysis,
        "period_range": result.period_range,
        "common_factor": result.common_factor,
        "target": result.target,
        "records": entries,
        "compliance": result.compliance.model_dump(mode="json") if result.compliance else None,
        "notes": result.notes,
        "provider_errors": result.provider_errors,
    }
    return _zip(files, manifest, "selection", {"X-Seisgate-Selection-Status": result.status})
