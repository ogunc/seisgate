"""Record the pyrotd goldens for the response spectrum cross check (docs/processing.md).

pyrotd is a reference implementation used only to record these goldens; it is never a seisgate
dependency. Install it outside the project environment and put it on PYTHONPATH for one run:

    python -m pip install --no-deps --target <scratch>/pyrotd_lib pyrotd "setuptools<81"
    PYTHONPATH=<scratch>/pyrotd_lib python -m tools.record_pyrotd_golden

then delete <scratch>/pyrotd_lib. Writes tests/fixtures/processing/psa_verification_set_pyrotd.json:
5 % damped PSA (cm/s2) of the 24 motions of tools/spectrum_verification.py on seisgate's default
period grid. With --real it writes the golden of the real record 4615 into the private folder
instead ($SEISGATE_REAL_FIXTURES_DIR/processing/psa_4615_h1_pyrotd.json); that golden derives from
provider data and never goes into the repository. pyrotd settings and why:

- the input is zero padded to four times its length: pyrotd multiplies Fourier spectra, which
  is a circular convolution; without padding the oscillator ringing at the record end wraps to
  its start (3.9 % at T = 10 s on the real 4615);
- max_freq_ratio=50 instead of 5: pyrotd's output time step is about T / (2 * max_freq_ratio),
  so the default samples a short period response only ~10 times per cycle and misses its peak
  by up to a few percent;
- pyrotd.processes = 1: no multiprocessing pool (Windows spawn would re-import this script).
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

import numpy as np

from seisgate.models.record import TimeSeries
from seisgate.processing.spectra import DEFAULT_PERIODS
from seisgate.providers import get_provider
from tools.record_fixture import private_root
from tools.spectrum_verification import (
    DAMPING,
    DURATION,
    GOLDEN_PATH,
    PADDING_FACTOR,
    PGA,
    cases,
)

MAX_FREQ_RATIO = 50


def pyrotd_psa(ts: TimeSeries) -> list[float]:
    import pyrotd  # only importable when put on PYTHONPATH for this run

    pyrotd.processes = 1
    acceleration = ts.to_numpy()
    padded = np.concatenate([acceleration, np.zeros((PADDING_FACTOR - 1) * acceleration.size)])
    psa = pyrotd.calc_spec_accels(
        ts.dt, padded, 1 / np.array(DEFAULT_PERIODS), DAMPING, max_freq_ratio=MAX_FREQ_RATIO
    ).spec_accel
    return [float(v) for v in psa]


def common() -> dict[str, Any]:
    return {
        "reference": {"package": "pyrotd", "version": version("pyrotd")},
        "settings": {
            "damping": DAMPING,
            "osc_type": "psa",
            "zero_padding_factor": PADDING_FACTOR,
            "max_freq_ratio": MAX_FREQ_RATIO,
            "processes": 1,
        },
        "units": "cm/s2",
        "recorded_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "periods": list(DEFAULT_PERIODS),
    }


def verification_set() -> tuple[str, dict[str, Any]]:
    """The golden of the set, one line per motion (12 significant digits)."""
    golden = {
        "description": "5 % damped PSA of the verification set of tools/spectrum_verification.py "
        "(H1 of the synthetic motions, seeds 1 to 12 at dt 0.01 and 0.005 s) computed by pyrotd, "
        "the reference for tests/processing/test_spectrum_reference.py",
        **common(),
        "motion": {"duration_s": DURATION, "pga_cm_s2": list(PGA), "component": "H1"},
    }
    lines = []
    for case in cases():
        values = [float(f"{v:.12g}") for v in pyrotd_psa(case.series())]
        lines.append(f'"{case.key}": {json.dumps(values, separators=(",", ":"))}')
        print(f"{case.key} done", flush=True)
    text = json.dumps(golden)[:-1] + ',\n"psa": {\n' + ",\n".join(lines) + "\n}}\n"
    meta = {
        "provider": "processing",
        "name": GOLDEN_PATH.name,
        "data": "synthetic",
        "layout_from": "no provider response: motions of tools/synthetic_motion.py",
        "reason": "synthetic motions, not derived from any provider record",
    }
    return text, meta


def real_record() -> tuple[str, dict[str, Any]]:
    path = private_root() / "tadas" / "record_4615.zip"
    ts = get_provider("tadas").parse(path.read_bytes(), "asc2-zip").components[0]
    golden = {
        "description": "5 % damped PSA of H1 of the real TADAS record 4615 "
        "(tadas/record_4615.zip) computed by pyrotd, the reference for "
        "tests/processing/test_spectrum_reference.py",
        **common(),
        "record": {
            "fixture": "tadas/record_4615.zip",
            "component": ts.component.value,
            "original_channel": ts.original_channel,
            "dt": ts.dt,
            "npts": ts.npts,
        },
        "psa": pyrotd_psa(ts),
    }
    meta = {"provider": "processing", "name": "psa_4615_h1_pyrotd.json", "data": "recorded"}
    return json.dumps(golden, indent=1) + "\n", meta


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--real", action="store_true", help="real 4615, into the private folder")
    if parser.parse_args(argv).real:
        path: Path = private_root() / "processing" / "psa_4615_h1_pyrotd.json"
        text, meta = real_record()
    else:
        path = GOLDEN_PATH
        text, meta = verification_set()
    json.loads(text)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    path.with_name(f"{path.name}.meta.json").write_text(
        json.dumps(meta, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    print(f"wrote {path} (pyrotd {version('pyrotd')})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
