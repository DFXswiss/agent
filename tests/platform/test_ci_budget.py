"""Charge each automatic job to its originating event, including the jobs it starts in other workflows."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.platform import ci_workflows, dispatch_status

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
CHECK = "platform-pr-check.yml"
STATIC = "platform-static.yml"
REVIEW = "ci-after-review-1.yml"
OPEN = "auto-release-pr.yaml"
SOURCE = "platform-release-source.yml"
GATE = "platform-release-gate.yml"
# The Review 1 gate dispatches both jobs for every feature PR (ADR-1921). A release PR reuses its head's
# push and adds source validation, plus the release judgment for staging -> main.
FANOUT = {
    "feature": (REVIEW, CHECK, STATIC),
    "develop": (CHECK, STATIC, OPEN, SOURCE),
    "staging": (CHECK, STATIC, OPEN, SOURCE, GATE),
    "main": (CHECK, STATIC),
    "merge_group": (CHECK, STATIC),  # both required checks run on the merge result (ADR-1921)
}
LIMIT = 600


def standard_minutes(name: str, job: dict[str, Any], *, target: str, manual: bool = False) -> int:
    """Read the actual job limits. Fail on an unfamiliar expression instead of guessing its upper bound."""
    value = job["timeout-minutes"]
    if name in (CHECK, STATIC):
        prefix = r"\$\{\{ github\.event_name == 'workflow_dispatch' && inputs\.extended && (\d+) \|\| "
        release_branch = target in {"develop", "staging", "main"}
        if name == CHECK:
            prefix += r"github\.event_name == 'push' && github\.ref == 'refs/heads/staging' && (\d+) \|\| "
            condition = "github.event_name == 'push'"
        else:
            condition = (
                "(github.ref == 'refs/heads/develop' || github.ref == 'refs/heads/staging' || "
                "github.ref == 'refs/heads/main')"
            )
        match = re.fullmatch(prefix + re.escape(condition) + r" && (\d+) \|\| (\d+) \}\}", str(value))
        assert match, value
        extended, *staging, release, ordinary = map(int, match.groups())
        assert 0 < extended <= 9
        assert min(*staging, release, ordinary) > 0
        if name == CHECK and manual:
            return ordinary
        if staging and target == "staging":
            return staging[0]
        return release if release_branch else ordinary
    if name == GATE:
        assert value == "${{ github.event_name == 'pull_request' && 1 || 3 }}"
        return 1  # Only the pull_request event belongs to this push.
    assert type(value) is int
    assert value > 0
    return value


def seconds(files: dict[str, Any], event: str) -> int:
    total = 0
    for name in FANOUT[event]:
        jobs = files[name]["jobs"]
        assert len(jobs) == 1, name
        job = next(iter(jobs.values()))
        assert "strategy" not in job, name
        assert "uses" not in job, name
        assert not job.get("continue-on-error"), name
        total += 60 * standard_minutes(name, job, target=event)
    return total


@pytest.fixture(scope="module")
def files() -> dict[str, Any]:
    return {p.name: yaml.safe_load(p.read_text("utf-8")) for p in WORKFLOWS.glob("*.y*ml")}


def test_budget_counts_parallel_jobs_and_release_updates(files: dict[str, Any]) -> None:
    spent = {event: seconds(files, event) for event in FANOUT}
    assert all(0 < total <= LIMIT for total in spent.values()), spent
    assert spent == {"feature": 600, "develop": 600, "staging": 600, "main": 480, "merge_group": 540}
    # ADR-1478: the coordinator can start both before Review 1. That same gate checks the dispatch
    # history for each and only starts missing workflows. Exercise the actual script in test_ci_start_rule.
    gate = files[REVIEW]["jobs"]["dispatch"]["steps"][0]["run"]
    assert gate.index("if already_dispatched(") < gate.index(
        "    dispatch(repo, workflow, branch, number, head, inputs, reporting)"
    )
    assert sorted((CHECK, STATIC, REVIEW)) == sorted(FANOUT["feature"])
    # Increasing just the PR opener by one minute must exceed the combined staging budget.
    larger = {**files, OPEN: {"jobs": {"open": {"timeout-minutes": 2}}}}
    assert seconds(larger, "staging") > LIMIT


@pytest.mark.parametrize("branch", ["develop", "staging", "main"])
def test_release_dispatch_without_extended_gets_time_for_the_work_it_runs(files: dict[str, Any], branch: str) -> None:
    # A dispatch on develop or main runs the full check; one on staging runs what its push run runs (ADR-1998,
    # amendment of 2026-12-24) and keeps the same limit. `static` runs the same light targets as on every other run.
    assert standard_minutes(CHECK, files[CHECK]["jobs"]["check"], target=branch, manual=True) == 7
    assert standard_minutes(STATIC, files[STATIC]["jobs"]["static"], target=branch, manual=True) == 3


STATIC_LIMIT = (
    "${{ github.event_name == 'workflow_dispatch' && inputs.extended && 9 || "
    "(github.ref == 'refs/heads/develop' || github.ref == 'refs/heads/staging' || github.ref == 'refs/heads/main') "
    "&& 3 || 2 }}"
)
STATIC_RUN = "make -j2 --output-sync=target PYTHON=python3 MYPY_WORKERS=2 platform-types platform-lint"
"""The only work of `static` on every event (ADR-1998): Python lint, format, migrations, Markdown and types."""


@pytest.mark.parametrize(
    ("target", "minutes"),
    [("main", 3), ("develop", 3), ("staging", 3), ("feature", 2), ("merge_group", 2)],
)
def test_static_limit_per_branch(files: dict[str, Any], target: str, minutes: int) -> None:
    """`static` keeps 3 minutes on develop, staging and main and 2 on a feature dispatch and in the merge queue, a
    manual `extended` dispatch 9 (CONTRIBUTING.md, "Default CI budget"). Since only light checks run automatically
    (owner decision of 2026-12-22, ADR-1998) every run does the same work, about 1.5 minutes on GitHub's runner, so 3
    minutes leave about half of the limit as headroom on a long-lived branch."""
    job = files[STATIC]["jobs"]["static"]
    assert job["timeout-minutes"] == STATIC_LIMIT
    assert standard_minutes(STATIC, job, target=target) == minutes
    if target in {"develop", "staging", "main"}:
        assert minutes + standard_minutes(CHECK, files[CHECK]["jobs"]["check"], target=target) <= LIMIT // 60


def test_the_automatic_static_run_is_light_only(files: dict[str, Any]) -> None:
    """The push run of `static` runs the Python checks alone, with no condition by branch: no `npm ci`, no web or E2E
    static check, no web consistency or UI test (ADR-1998; they run in platform-web.yml of the release suites)."""
    steps = files[STATIC]["jobs"]["static"]["steps"]
    # the last step posts a dispatched run's result as its commit status and checks nothing (ADR-2111)
    assert steps[-1] == dispatch_status.light_final(STATIC, "static")
    last = steps[-2]
    assert last == {"name": "Static checks for this branch", "run": STATIC_RUN}
    commands = "\n".join(str(step.get("run") or "") for step in steps)
    for moved in ("npm", "light_consistency", "platform-static-web", "platform-static-e2e", "GITHUB_REF"):
        assert moved not in commands, moved
    assert not any("setup-node" in str(step.get("uses") or "") for step in steps)


def test_no_unaccounted_automatic_or_heavy_work(files: dict[str, Any]) -> None:
    # test_ci_workflows pins the branch filters, event types and job conditions of this inventory.
    automatic = {
        name
        for name, workflow in files.items()
        if name not in ci_workflows.DISABLED
        and set(ci_workflows.events_of(workflow)) - {"workflow_call", "workflow_dispatch"}
        and not ci_workflows.is_canceller(workflow, files)
    }
    assert automatic == {CHECK, STATIC, REVIEW, OPEN, SOURCE, GATE}
    assert not ci_workflows.PLATFORM_CI
    assert set(ci_workflows.triggers(files["platform-release-suites.yml"])) == {"workflow_dispatch"}
    assert files[GATE]["permissions"]["actions"] == "read"
    assert "workflow_run.run_attempt == 1" in files[GATE]["jobs"]["gate"]["if"]
    assert "extended" not in (WORKFLOWS / REVIEW).read_text("utf-8")
    for name in (CHECK, STATIC):
        inputs = ci_workflows.triggers(files[name])["workflow_dispatch"]["inputs"]
        assert inputs["extended"]["type"] == "boolean"
        assert inputs["extended"]["default"] is False
        assert inputs["head"]["required"] is True
        assert files[name]["concurrency"] == {
            "group": name.removesuffix(".yml") + "-${{ github.ref }}",
            "cancel-in-progress": "${{ github.event_name != 'push' || github.ref != 'refs/heads/develop' }}",
        }


@pytest.mark.parametrize(
    ("base", "checks"),
    [
        # develop has no rule file: no ruleset of develop requires a check (the correction of ADR-1921, owner order of
        # 2026-12-21; tests/platform/test_develop_merge_gate.py keeps it so)
        ("staging", ["check", "static", "release source branch"]),
        ("main", ["check", "static", "release source branch", "release gate"]),
    ],
)
def test_direct_merge_protection_has_no_queue_or_base_update(base: str, checks: list[str]) -> None:
    path = ROOT / "docs/platform/runbooks/ci-rules" / f"{base}.json"
    data = json.loads(path.read_text("utf-8"))
    assert data["target"] == "branch"
    assert data["enforcement"] == "active"
    assert data["conditions"] == {"ref_name": {"include": [f"refs/heads/{base}"], "exclude": []}}
    assert not data.get("bypass_actors")
    (rule,) = data["rules"]
    assert rule["type"] == "required_status_checks"
    params = rule["parameters"]
    assert params["strict_required_status_checks_policy"] is False
    assert params["required_status_checks"] == [{"context": name, "integration_id": 15368} for name in checks]
