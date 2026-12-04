"""Open, update and close provider breakage issues from a status file (nightly workflow).

Usage:
    python -m tools.report_breakage status/providers.json [--run-url URL] >> "$GITHUB_STEP_SUMMARY"

For each provider in the status file:

- broken or degraded: find the open issue labeled `provider-health` and `provider:<name>`;
  create one ("<Provider> adapter: <state> since <date>") when there is none, otherwise append a
  dated comment with the new status. Never a second issue for the same provider.
- degraded only because this environment has no credentials (every failing check is
  provider_auth_required): no issue, a line in the summary only.
- ok with an open issue: a closing comment, then the issue is closed.
- unknown: nothing.

GitHub is reached only through the `gh` CLI (GH_TOKEN, in Actions the job's GITHUB_TOKEN), and
only through Gh.run, the one seam tests replace. Prints a Markdown list of what it did.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from seisgate.doctor import read_status_file
from seisgate.models.errors import REPAIR_HINT
from seisgate.models.status import ProviderState, ProviderStatus, StatusFile
from seisgate.providers import get_manifest

HEALTH_LABEL = "provider-health"
RUNBOOK = "docs/runbook-provider-change.md"
LABELS = {
    HEALTH_LABEL: ("d73a4a", "Nightly provider health check failed (tools/report_breakage.py)"),
    "provider:{name}": ("0e8a16", "Issues about the {name} provider adapter"),
}

# Runbook section (anchor in docs/runbook-provider-change.md) and the first steps per signal.
SIGNALS: dict[str, tuple[str, str, list[str]]] = {
    "provider_changed": (
        "ProviderChanged with a fixture name",
        "#providerchanged-with-a-fixture-name-shape-test-failed",
        [
            "Fixture `{fixture}`: " + REPAIR_HINT + " (commands in docs/providers/{name}.md).",
            "Run `python -m pytest tests/providers -k {name}`: the shape test names what changed.",
            "Fix `src/seisgate/providers/{name}/` only, bump `last_verified` in its manifest.",
        ],
    ),
    "auth": (
        "401 where none expected",
        "#401-where-none-expected-auth-flow-changed",
        [
            "Check the provider's login page or documentation for a changed auth flow.",
            "Login or token fixture of {name}: " + REPAIR_HINT + " (docs/providers/{name}.md).",
            "If CI credentials expired, renew the repository secrets; no code change.",
        ],
    ),
    "record": (
        "404 on a known record",
        "#404-on-a-known-record-id-format-changed",
        [
            "Search with the smoke query and compare record ids with the search fixtures "
            "of {name}.",
            "Search and record fixtures: " + REPAIR_HINT + ". Then adapt the id handling.",
        ],
    ),
    "parse": (
        "Parse error",
        "#parse-error-file-format-changed",
        [
            "Record fixture of {name}: " + REPAIR_HINT + ". Run its parser tests.",
            "Adapt the parser in `src/seisgate/providers/{name}/`.",
        ],
    ),
    "healthcheck": (
        "Healthcheck failure",
        "#healthcheck-failure-endpoint-moved",
        [
            "Open the provider's site and documentation: did the endpoint move or is it down?",
            "Healthcheck fixture of {name}: " + REPAIR_HINT + ".",
            "Update `base_url` or paths if moved.",
        ],
    ),
    "refusal": (
        "Refusal passed through",
        "#refusals-rate-limited-or-unavailable",
        [
            "Nothing to fix in seisgate while the provider refuses or is down: wait for the next "
            "nightly run. Never retry or work around the refusal.",
            "If it persists for days, check the provider's announcements.",
        ],
    ),
}


def signal_for(status: ProviderStatus) -> str:
    check = next((c for c in status.checks if c.name == status.failing_check), None)
    code = check.error_code if check else None
    if check is not None and check.name == "healthcheck":
        return "provider_changed" if code == "provider_changed" else "healthcheck"
    if code == "provider_changed":
        return "provider_changed"
    if code in ("provider_auth_failed", "provider_auth_required"):
        return "auth" if status.state is ProviderState.BROKEN else "refusal"
    if code in ("record_not_found", "record_not_downloadable"):
        return "record"
    if code in ("provider_rate_limited", "provider_unavailable"):
        return "refusal"
    return "parse"


def auth_only(status: ProviderStatus) -> bool:
    failing = [c for c in status.checks if not c.passed]
    return (
        status.state is ProviderState.DEGRADED
        and bool(failing)
        and all(c.error_code == "provider_auth_required" for c in failing)
    )


def display_name(name: str) -> str:
    try:
        return get_manifest(name).display_name
    except Exception:  # a provider removed since the status was written
        return name


def details(status: ProviderStatus, run_url: str | None) -> str:
    name = status.provider
    check = next((c for c in status.checks if c.name == status.failing_check), None)
    fixture = status.detecting_fixture
    title, anchor, steps = SIGNALS[signal_for(status)]
    checked = f"{status.last_checked:%Y-%m-%d %H:%M} UTC" if status.last_checked else "-"
    last_ok = f"{status.last_ok:%Y-%m-%d %H:%M} UTC" if status.last_ok else "never"
    rows = [
        ("State", f"**{status.state.value}**"),
        ("Checked", checked),
        ("Last ok", last_ok),
        ("Failing check", status.failing_check or "-"),
        ("Error code", f"`{check.error_code}`" if check and check.error_code else "-"),
        ("Message", (check.message or "-") if check else "-"),
        ("Fixture to re-record", f"`{fixture}`: {REPAIR_HINT}" if fixture else "-"),
        ("seisgate version", status.seisgate_version or "-"),
        ("Manifest last_verified", str(status.manifest_last_verified or "-")),
        ("Workflow run", run_url or "-"),
    ]
    lines = ["| | |", "|---|---|"]
    lines += [f"| {k} | {str(v).replace('|', '/').replace(chr(10), ' ')} |" for k, v in rows]
    lines += ["", f"**Runbook: [{title}]({RUNBOOK}{anchor})**", ""]
    lines += [
        f"{i}. {step.format(name=name, fixture=fixture or '<fixture>')}"
        for i, step in enumerate(steps, 1)
    ]
    return "\n".join(lines) + "\n"


Runner = Callable[[Sequence[str], str | None], str]


def gh_subprocess(args: Sequence[str], stdin: str | None) -> str:
    return subprocess.run(
        ["gh", *args], input=stdin, capture_output=True, text=True, check=True
    ).stdout


class Gh:
    """The `gh` calls this tool makes; `runner` is the seam tests replace."""

    def __init__(self, runner: Runner = gh_subprocess, repo: str | None = None) -> None:
        self.runner = runner
        self.repo = repo

    def run(self, *args: str, stdin: str | None = None) -> str:
        repo = ["--repo", self.repo] if self.repo else []
        return self.runner([*args, *repo], stdin)

    def ensure_labels(self, name: str) -> None:
        for label, (color, description) in LABELS.items():
            label = label.format(name=name)
            self.run(
                "label", "create", label, "--color", color,
                "--description", description.format(name=name), "--force",
            )  # fmt: skip

    def open_issue(self, name: str) -> int | None:
        out = self.run(
            "issue", "list", "--state", "open", "--label", HEALTH_LABEL,
            "--label", f"provider:{name}", "--json", "number", "--limit", "5",
        )  # fmt: skip
        numbers = sorted(item["number"] for item in json.loads(out or "[]"))
        return numbers[0] if numbers else None

    def create(self, name: str, title: str, body: str) -> int:
        self.ensure_labels(name)
        out = self.run(
            "issue", "create", "--title", title, "--body-file", "-",
            "--label", HEALTH_LABEL, "--label", f"provider:{name}", stdin=body,
        )  # fmt: skip
        return int(out.strip().rstrip("/").rsplit("/", 1)[-1])

    def comment(self, number: int, body: str) -> None:
        self.run("issue", "comment", str(number), "--body-file", "-", stdin=body)

    def close(self, number: int) -> None:
        self.run("issue", "close", str(number), "--reason", "completed")


def report(status_file: StatusFile, gh: Gh, run_url: str | None = None) -> list[str]:
    """Apply the rules above; return one summary line per provider acted on or skipped."""
    lines = []
    for name in sorted(status_file.providers):
        status = status_file.providers[name]
        when = f"{status.last_checked:%Y-%m-%d}" if status.last_checked else "unknown date"
        if status.state is ProviderState.UNKNOWN:
            continue
        if status.state is ProviderState.OK:
            number = gh.open_issue(name)
            if number is not None:
                run = f" ([run]({run_url}))" if run_url else ""
                gh.comment(number, f"### {when}: ok again\n\n{name} passed every check{run}. "
                                   "Closing.\n")  # fmt: skip
                gh.close(number)
                lines.append(f"- {name}: ok again, closed #{number}")
            continue
        if auth_only(status):
            lines.append(
                f"- {name}: degraded only because this environment has no credentials "
                "(provider_auth_required); no issue"
            )
            continue
        body = details(status, run_url)
        number = gh.open_issue(name)
        if number is None:
            title = f"{display_name(name)} adapter: {status.state.value} since {when}"
            number = gh.create(name, title, body)
            lines.append(f"- {name}: {status.state.value}, opened #{number}")
        else:
            gh.comment(number, f"### {when}: {status.state.value}\n\n{body}")
            lines.append(f"- {name}: {status.state.value}, updated #{number}")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("status_file", type=Path, nargs="?", default=Path("status/providers.json"))
    parser.add_argument("--run-url", default=None, help="Link to the workflow run.")
    args = parser.parse_args(argv)
    status = read_status_file(args.status_file)
    print("## Breakage issues\n")
    if status is None:
        print(f"No readable status file at {args.status_file}; no issue changed.")
        return 0
    lines = report(status, Gh(repo=os.environ.get("GITHUB_REPOSITORY")), args.run_url)
    print("\n".join(lines) if lines else "No provider needs an issue.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
