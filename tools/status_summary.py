"""Markdown table of a provider status file, for the GitHub Actions step summary.

Usage:
    python -m tools.status_summary status/providers.json >> "$GITHUB_STEP_SUMMARY"

Never fails: a missing or malformed file becomes a one line note, so the summary step cannot
hide the doctor result it reports on.
"""

from __future__ import annotations

import sys
from pathlib import Path

from seisgate.doctor import read_status_file
from seisgate.models.status import ProviderStatus, StatusFile

STATE_MARK = {"ok": "ok", "degraded": "DEGRADED", "broken": "BROKEN", "unknown": "unknown"}


def _cell(status: ProviderStatus, name: str) -> str:
    check = next((c for c in status.checks if c.name == name), None)
    if check is None:
        return "import" if status.kind == "import" else "not run"
    if check.passed:
        return f"ok ({check.duration_ms:.0f} ms)"
    return f"`{check.error_code}`" if check.error_code else "failed"


def _text(value: str | None) -> str:
    return (value or "-").replace("|", "\\|").replace("\n", " ")


def summary(status: StatusFile | None) -> str:
    if status is None:
        return "## Provider health\n\nNo readable status file: `seisgate doctor` did not finish.\n"
    lines = [
        f"## Provider health {status.generated_at:%Y-%m-%d %H:%M} UTC",
        "",
        f"seisgate {status.seisgate_version}",
        "",
        "| Provider | Kind | State | Healthcheck | Search | Fetch | Failing check | Message "
        "| Fixture to re-record | Last ok | Manifest last verified |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for name in sorted(status.providers):
        s = status.providers[name]
        failing = next((c for c in s.checks if c.name == s.failing_check), None)
        last_ok = f"{s.last_ok:%Y-%m-%d %H:%M}" if s.last_ok else "never"
        lines.append(
            f"| {name} | {s.kind} | {STATE_MARK[s.state.value]} | {_cell(s, 'healthcheck')} "
            f"| {_cell(s, 'search')} | {_cell(s, 'fetch')} | {_text(s.failing_check)} "
            f"| {_text(failing.message if failing else s.note)[:200]} "
            f"| {_text(s.detecting_fixture)} | {last_ok} | {s.manifest_last_verified or '-'} |"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    path = Path(args[0] if args else "status/providers.json")
    sys.stdout.write(summary(read_status_file(path)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
