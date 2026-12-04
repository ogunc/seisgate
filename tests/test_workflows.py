"""Static checks of the GitHub Actions workflows (they cannot run here)."""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from seisgate.cli import app

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
HEALTH = WORKFLOWS / "provider-health.yml"


def load(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    data["on"] = data.pop(True, data.get("on"))  # YAML 1.1 reads the key `on` as True
    return data


def run_lines(workflow: dict[str, Any]) -> list[str]:
    lines = []
    for job in workflow["jobs"].values():
        for step in job["steps"]:
            lines += [line.strip() for line in step.get("run", "").splitlines()]
    return lines


def all_workflows() -> list[Path]:
    return sorted(WORKFLOWS.glob("*.yml"))


@pytest.mark.parametrize("path", all_workflows(), ids=lambda p: p.name)
def test_workflow_parses(path: Path) -> None:
    workflow = load(path)
    assert workflow["on"]
    assert workflow["jobs"]


def test_health_schedule_permissions_and_concurrency() -> None:
    workflow = load(HEALTH)
    assert workflow["on"]["schedule"] == [{"cron": "17 3 * * *"}]
    assert "workflow_dispatch" in workflow["on"]
    assert workflow["permissions"] == {"contents": "write", "issues": "write"}
    assert workflow["concurrency"]["group"] == "provider-health"
    assert workflow["concurrency"]["cancel-in-progress"] is False


def test_doctor_command_line_matches_the_cli() -> None:
    doctor_lines = [line for line in run_lines(load(HEALTH)) if line.startswith("seisgate doctor")]
    assert len(doctor_lines) == 1, "exactly one doctor run per night"
    used = {arg.split("=")[0] for arg in shlex.split(doctor_lines[0]) if arg.startswith("--")}
    assert used == {"--live", "--out", "--json"}
    help_text = CliRunner().invoke(app, ["doctor", "--help"], env={"COLUMNS": "200"}).output
    # GitHub Actions sets GITHUB_ACTIONS, which makes rich force colour; strip ANSI codes first.
    help_text = re.sub(r"\x1b\[[0-9;]*m", "", help_text)
    offered = set(re.findall(r"--[a-z][a-z-]*", help_text))
    assert used <= offered, f"workflow uses options the CLI lacks: {used - offered}"


def test_secrets_reach_doctor_only_as_environment_variables() -> None:
    text = HEALTH.read_text(encoding="utf-8")
    secrets = re.findall(r"\$\{\{\s*secrets\.(\w+)\s*\}\}", text)
    assert sorted(secrets) == ["SEISGATE_ESM_EMAIL", "SEISGATE_ESM_PASSWORD"]
    for line in run_lines(load(HEALTH)):
        assert "secrets." not in line and "SEISGATE_ESM" not in line  # never on a command line


def test_health_workflow_pushes_only_the_status_branch() -> None:
    lines = run_lines(load(HEALTH))
    assert not any(re.search(r"\bgit\b.*\bpush\b", line) for line in lines)
    assert "bash tools/publish_status.sh status/providers.json provider-status" in lines
    script = (ROOT / "tools" / "publish_status.sh").read_text(encoding="utf-8")
    pushes = [line.strip() for line in script.splitlines() if re.search(r"\bpush\b", line)]
    pushes = [line for line in pushes if not line.startswith("#")]
    assert pushes == ['git -C "$workdir" push --quiet origin "HEAD:refs/heads/$branch"']
    assert 'main|master) echo "refusing' in script


def test_status_summary_table() -> None:
    from datetime import UTC, datetime

    from seisgate.models.status import Check, ProviderState, ProviderStatus, StatusFile
    from tools.status_summary import summary

    assert "did not finish" in summary(None)
    status = StatusFile(
        generated_at=datetime(2026, 10, 21, 3, 17, tzinfo=UTC),
        seisgate_version="0.1.0",
        providers={
            "tadas": ProviderStatus(
                provider="tadas",
                state=ProviderState.BROKEN,
                checks=[
                    Check(name="healthcheck", passed=True, duration_ms=512.0),
                    Check(
                        name="search",
                        passed=False,
                        duration_ms=80.0,
                        error_code="provider_changed",
                        message="row 0 lacks a|b",
                    ),
                ],
                failing_check="search",
                detecting_fixture="search_small.json",
            ),
            "peer": ProviderStatus(
                provider="peer",
                kind="import",
                state=ProviderState.OK,
                checks=[Check(name="healthcheck", passed=True, duration_ms=0.1)],
                note="import provider, no live endpoint; not live checked",
            ),
        },
    )
    text = summary(status)
    peer = next(line for line in text.splitlines() if line.startswith("| peer"))
    assert peer.startswith("| peer | import | ok |") and "| import | import |" in peer
    assert "not live checked" in peer
    row = next(line for line in text.splitlines() if line.startswith("| tadas"))
    assert "BROKEN" in row and "`provider_changed`" in row and "not run" in row
    assert "search_small.json" in row and r"a\|b" in row and "never" in row


def test_docker_workflow_builds_probes_reports_and_never_pushes() -> None:
    workflow = load(WORKFLOWS / "docker.yml")
    assert workflow["on"]["push"] == {"branches": ["main"]}
    assert "workflow_dispatch" in workflow["on"]
    assert workflow["permissions"] == {"contents": "read"}
    text = "\n".join(run_lines(workflow))
    assert "docker build --tag seisgate:ci ." in text
    assert "docker exec seisgate-ci" in text and "http://127.0.0.1:8000/health" in text
    assert "http://localhost:8000/health" in text and "http://localhost:8000/providers" in text
    assert "docker image inspect seisgate:ci --format '{{.Size}}'" in text
    assert "GITHUB_STEP_SUMMARY" in text
    assert not re.search(r"\b(docker|git)\b.*\bpush\b", text)
    stop = workflow["jobs"]["image"]["steps"][-1]
    assert stop["if"] == "always()" and "docker rm --force seisgate-ci" in stop["run"]


# Current major versions (from each action's releases page, 2026-12-02); pinned by major.
ACTION_MAJORS = {
    "actions/checkout": "v7",
    "actions/setup-python": "v7",
    "actions/upload-artifact": "v7",
}


def uses(workflow: dict[str, Any]) -> list[str]:
    return [
        step["uses"] for job in workflow["jobs"].values() for step in job["steps"] if "uses" in step
    ]


@pytest.mark.parametrize("path", all_workflows(), ids=lambda p: p.name)
def test_actions_pinned_by_current_major(path: Path) -> None:
    for ref in uses(load(path)):
        action, _, version = ref.partition("@")
        assert re.fullmatch(r"v\d+", version), f"{ref}: pin by major version"
        assert ACTION_MAJORS.get(action) == version, f"{ref}: expected {ACTION_MAJORS.get(action)}"


def test_ci_has_read_only_permissions() -> None:
    assert load(WORKFLOWS / "ci.yml")["permissions"] == {"contents": "read"}


def test_health_runs_only_on_schedule_and_manual_dispatch() -> None:
    """The ESM secrets must never reach a workflow run started by a fork's pull request."""
    triggers = load(HEALTH)["on"]
    assert set(triggers) == {"schedule", "workflow_dispatch"}
    assert "pull_request" not in triggers and "pull_request_target" not in triggers


def test_dependabot_covers_pip_and_actions_weekly() -> None:
    config = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8"))
    updates = {entry["package-ecosystem"]: entry for entry in config["updates"]}
    assert set(updates) == {"pip", "github-actions"}
    for entry in updates.values():
        assert entry["schedule"]["interval"] == "weekly"
        groups = list(entry["groups"].values())
        assert groups and set(groups[0]["update-types"]) == {"minor", "patch"}
