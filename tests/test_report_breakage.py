"""tools/report_breakage.py against a fake `gh` (the Gh.run seam): no GitHub access."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, date, datetime

from seisgate.models.status import Check, ProviderState, ProviderStatus, StatusFile
from tools.report_breakage import Gh, report

CHECKED = datetime(2026, 10, 22, 3, 17, tzinfo=UTC)
RUN = "https://github.com/ogunc/seisgate/actions/runs/1"


class FakeGh:
    """Records every gh call; `open_issues` maps provider name -> open issue number."""

    def __init__(self, open_issues: dict[str, int] | None = None) -> None:
        self.open_issues = dict(open_issues or {})
        self.calls: list[tuple[list[str], str | None]] = []

    def __call__(self, args: Sequence[str], stdin: str | None) -> str:
        args = list(args)
        self.calls.append((args, stdin))
        if args[:2] == ["issue", "list"]:
            name = next(a for a in args if a.startswith("provider:")).split(":", 1)[1]
            number = self.open_issues.get(name)
            return json.dumps([{"number": number}] if number else [])
        if args[:2] == ["issue", "create"]:
            return "https://github.com/ogunc/seisgate/issues/42\n"
        return ""

    def verbs(self) -> list[str]:
        return [" ".join(args[:2]) for args, _ in self.calls]


def entry(name: str, state: ProviderState, *failing: tuple[str, str | None]) -> ProviderStatus:
    checks = [Check(name="healthcheck", passed=True, duration_ms=500.0)]
    checks += [
        Check(name=n, passed=False, duration_ms=10.0, error_code=code, message=f"{n} failed")
        for n, code in failing
    ]
    return ProviderStatus(
        provider=name,
        state=state,
        last_checked=CHECKED,
        checks=checks,
        failing_check=failing[0][0] if failing else None,
        detecting_fixture="search_small.json" if state is ProviderState.BROKEN else None,
        seisgate_version="0.1.0",
        manifest_last_verified=date(2026, 10, 21),
    )


def status_of(*entries: ProviderStatus) -> StatusFile:
    return StatusFile(
        generated_at=CHECKED, seisgate_version="0.1.0", providers={e.provider: e for e in entries}
    )


def test_broken_without_an_open_issue_creates_one() -> None:
    fake = FakeGh()
    lines = report(
        status_of(entry("tadas", ProviderState.BROKEN, ("search", "provider_changed"))),
        Gh(fake, repo="ogunc/seisgate"),
        RUN,
    )
    assert lines == ["- tadas: broken, opened #42"]
    assert fake.verbs() == ["issue list", "label create", "label create", "issue create"]
    args, body = fake.calls[-1]
    assert args[args.index("--title") + 1] == "AFAD TADAS adapter: broken since 2026-10-22"
    assert {"provider-health", "provider:tadas"} <= set(args)
    assert args[-2:] == ["--repo", "ogunc/seisgate"]
    assert body is not None
    for expected in (
        "| Failing check | search |",
        "`provider_changed`",
        "search failed",
        "`search_small.json`: re-record into SEISGATE_REAL_FIXTURES_DIR, then regenerate synthetic",
        "| seisgate version | 0.1.0 |",
        "| Manifest last_verified | 2026-10-21 |",
        RUN,
        "runbook-provider-change.md#providerchanged-with-a-fixture-name-shape-test-failed",
        "python -m pytest tests/providers -k tadas",
    ):
        assert expected in body


def test_an_open_issue_gets_a_dated_comment_not_a_second_issue() -> None:
    fake = FakeGh({"tadas": 7})
    lines = report(
        status_of(entry("tadas", ProviderState.BROKEN, ("fetch", "record_not_found"))),
        Gh(fake),
        RUN,
    )
    assert lines == ["- tadas: broken, updated #7"]
    assert fake.verbs() == ["issue list", "issue comment"]
    args, body = fake.calls[-1]
    assert args[2] == "7"
    assert body is not None and body.startswith("### 2026-10-22: broken")
    assert "#404-on-a-known-record-id-format-changed" in body


def test_ok_again_closes_the_open_issue_with_a_comment() -> None:
    fake = FakeGh({"esm": 9})
    lines = report(status_of(entry("esm", ProviderState.OK)), Gh(fake), RUN)
    assert lines == ["- esm: ok again, closed #9"]
    assert fake.verbs() == ["issue list", "issue comment", "issue close"]
    assert "ok again" in (fake.calls[1][1] or "")


def test_ok_without_an_issue_does_nothing() -> None:
    fake = FakeGh()
    assert report(status_of(entry("esm", ProviderState.OK)), Gh(fake)) == []
    assert fake.verbs() == ["issue list"]


def test_degraded_only_for_missing_credentials_opens_no_issue() -> None:
    fake = FakeGh()
    lines = report(
        status_of(entry("esm", ProviderState.DEGRADED, ("fetch", "provider_auth_required"))),
        Gh(fake),
    )
    assert lines == [
        "- esm: degraded only because this environment has no credentials "
        "(provider_auth_required); no issue"
    ]
    assert fake.calls == []


def test_degraded_by_a_rate_limit_opens_an_issue_pointing_at_the_refusal_section() -> None:
    fake = FakeGh()
    report(
        status_of(entry("esm", ProviderState.DEGRADED, ("search", "provider_rate_limited"))),
        Gh(fake),
    )
    args, body = fake.calls[-1]
    assert args[args.index("--title") + 1].endswith("adapter: degraded since 2026-10-22")
    assert body is not None and "#refusals-rate-limited-or-unavailable" in body


def test_unknown_is_ignored() -> None:
    fake = FakeGh()
    assert report(status_of(ProviderStatus(provider="tadas")), Gh(fake)) == []
    assert fake.calls == []


def test_every_runbook_link_points_at_a_runbook_heading() -> None:
    import re
    from pathlib import Path

    from tools.report_breakage import RUNBOOK, SIGNALS

    text = (Path(__file__).resolve().parent.parent / RUNBOOK).read_text(encoding="utf-8")
    slugs = set()
    for heading in re.findall(r"^#{2,4} (.+)$", text, flags=re.MULTILINE):
        slug = re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")
        slugs.add(slug)
    for _, anchor, _ in SIGNALS.values():
        assert anchor.lstrip("#") in slugs, anchor
