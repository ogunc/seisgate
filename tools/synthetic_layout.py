"""Shared parts of the synthetic fixture generators (tools/make_<provider>_synthetic_fixtures.py):
reading real layouts from the private folder, rebuilding DYNA style headers with invented values,
writing a fixture and its meta.json."""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any

import numpy as np

from seisgate.models.record import TimeSeries
from seisgate.processing.spectra import response_spectrum
from tools.record_fixture import private_root

REASON = "provider data is not redistributed"
ZIP_TIME = (2000, 1, 1, 0, 0, 0)  # fixed, so regenerating gives the same bytes


def real_bytes(provider: str, name: str) -> bytes:
    return (private_root() / provider / name).read_bytes()


def real_meta(provider: str, name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(real_bytes(provider, f"{name}.meta.json"))
    return data


def split_header(raw: bytes) -> tuple[list[str], int]:
    """The header lines of a real "KEY: value" record file and the decimals of its samples."""
    lines = raw.decode("utf-8").split("\n")
    count = next(i for i, line in enumerate(lines) if ":" not in line)
    return lines[:count], len(lines[count].partition(".")[2])


def rebuild_header(lines: list[str], values: Mapping[str, str], kept: Collection[str]) -> list[str]:
    """The header with invented `values`; keys in `kept` hold format vocabulary and stay. A key
    with any other value stops the generator, so a new upstream key cannot leak its value."""
    out = []
    for line in lines:
        key, sep, value = line.partition(": ")
        if key in values:
            value = values[key]
        elif value.strip() and key not in kept:
            raise SystemExit(f"real header key {key!r} has a value this script does not invent")
        out.append(f"{key}{sep}{value}")
    return out


def housner(ts: TimeSeries) -> float:
    """Integral of the 5 % PSV over 0.1-2.5 s."""
    periods = np.linspace(0.1, 2.5, 121)
    return float(np.trapezoid(response_spectrum(ts, periods.tolist()).psv, periods))


def significant(value: float) -> float:
    return float(f"{value:.12g}")


def write_fixture(
    out: Path, name: str, body: bytes, layout: Mapping[str, Any], note: str, **changes: Any
) -> None:
    """Body and meta.json: the real request and status (`layout`, the real meta.json), no headers
    but the content type; `changes` replace meta fields that carry ids."""
    meta = {
        "provider": layout["provider"],
        "name": name,
        "method": layout["method"],
        "url": layout["url"],
        "status": layout["status"],
        "headers": {k: v for k, v in layout["headers"].items() if k.lower() == "content-type"},
        "data": "synthetic",
        "layout_from": layout["recorded_at"],
        "reason": REASON,
    }
    for key in ("request_json", "redacted_json_keys", "redacted_body", "parse_hint"):
        if key in layout:
            meta[key] = layout[key]
    meta |= changes | {"note": note}
    out.mkdir(parents=True, exist_ok=True)
    (out / name).write_bytes(body)
    (out / f"{name}.meta.json").write_text(
        json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
    )
    print(f"wrote {out / name} ({len(body)} bytes)")
