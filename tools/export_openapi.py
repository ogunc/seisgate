"""Export the OpenAPI schema of the seisgate API to docs/openapi.json.

Usage:
    python -m tools.export_openapi          write docs/openapi.json
    python -m tools.export_openapi --check  exit 1 if docs/openapi.json is out of date

tests/api/test_openapi.py runs the check, so the exported schema cannot drift from the code.
Keys are sorted and the file ends with a newline, so diffs stay readable.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from seisgate.api.app import create_app

REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_FILE = REPO_ROOT / "docs" / "openapi.json"


def schema() -> dict[str, Any]:
    return create_app().openapi()


def render() -> str:
    return json.dumps(schema(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if docs/openapi.json is stale")
    args = parser.parse_args(argv)
    wanted = render()
    if args.check:
        current = SCHEMA_FILE.read_text(encoding="utf-8") if SCHEMA_FILE.exists() else ""
        if current != wanted:
            print("docs/openapi.json is out of date: run python -m tools.export_openapi")
            return 1
        return 0
    SCHEMA_FILE.write_text(wanted, encoding="utf-8", newline="\n")
    print(f"wrote {SCHEMA_FILE} ({len(schema()['paths'])} paths)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
