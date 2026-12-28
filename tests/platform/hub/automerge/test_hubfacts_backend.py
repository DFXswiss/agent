"""ADR-3826: the facts of a head of the repository concerned, whose light checks the platform runs itself and whose
control check `Database change notice` the hub judges itself (`hubfacts._check_facts`, `rules.database_notice`).

The world is a finished pull request of that repository as the hub read it: no GitHub workflow ran on the head, the
three statuses `agent/format`, `agent/checks` and `agent/ci` passed, and the trusted lifecycle requires the workflow of
the notice. GitHub is an in-memory read and the other rule modules stand-ins of their interface, as in
`test_hubfacts_build`.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

import pytest

from agent_hub.automerge import check_details, hubfacts, ignores
from agent_hub.automerge.rules import checks, database_notice, gate
from agent_hub.coordinator import light as platform_light
from agent_hub.mergepolicy.tree import FOUND
from agent_hub.pulls.github_app import GitHubAppError
from tests.platform.hub.automerge.rules.fake_github import FakeGitHub, contents
from tests.platform.hub.automerge.rules.test_rules_read_parity import GUARD_CONFIG, Read
from tests.platform.hub.automerge.test_hubfacts_build import (
    HEAD,
    MERGE,
    NOW,
    NUMBER,
    Answers,
    Rules,
    pull,
    run_,
)

JUDGED = "DFXswiss/backend"
"""The key of the repository concerned in `database_notice.CHECKS`, as GitHub names it."""
OTHER = "DFXswiss/other"
NOTICE = database_notice.CHECKS["dfxswiss/backend"]
LIFECYCLE = {
    "enabled": True,
    "auto_ready": False,
    "required_workflows": [NOTICE.path],
    "light_workflows": [".github/workflows/build.yaml", ".github/workflows/lint.yaml", NOTICE.path],
    "ignored_workflows": [],
    "required_checks": {NOTICE.path: [NOTICE.name]},
}
"""A lifecycle modelled on the trusted `.github/pr-guard.json` of the repository concerned."""
REQUIRES_NONE = {**LIFECYCLE, "required_workflows": [], "required_checks": {}}
"""The lifecycle once a companion change of that repository took the workflow out of the required ones."""
GREEN = ("agent/format", "agent/checks", "agent/ci")
MIGRATION = "migration/1700000000000-example-change.js"


def statuses(*found: tuple[str, str]) -> dict[str, Any]:
    return {"statuses": [{"context": context, "state": state} for context, state in found], "total_count": len(found)}


def finished(repo: str = JUDGED, *, body: str | None = "Summary", files: list[str] | None = None) -> Answers:
    """The read of a finished head: green statuses of the platform, no GitHub run on the head or the merge commit."""
    base = f"/repos/{repo}"
    names = ["src/example/example.service.ts"] if files is None else files
    found = pull(
        head={"sha": HEAD, "ref": "feature", "repo": {"full_name": repo}},
        body=body,
        changed_files=len(names),
        labels=[],
    )
    return Answers(
        answers={
            f"{base}/pulls/{NUMBER}": found,
            f"{base}/pulls/{NUMBER}/files": [{"filename": name, "status": "modified"} for name in names],
            f"{base}/commits/{HEAD}/check-runs": {"check_runs": []},
            f"{base}/commits/{HEAD}/status": statuses(*((context, "success") for context in GREEN)),
            f"{base}/commits/{MERGE}/check-runs": {"check_runs": []},
            f"{base}/commits/{MERGE}/status": statuses(),
            f"{base}/actions/runs": {"workflow_runs": []},
            f"{base}/pulls/{NUMBER}/reviews": [],
            f"{base}/activity": [{"after": HEAD, "timestamp": "2026-12-15T09:00:00Z"}],
            f"{base}/commits/{HEAD}": {"commit": {"committer": {"date": "2026-12-15T08:00:00Z"}}},
            base: {"allow_merge_commit": False, "allow_squash_merge": True, "default_branch": "develop"},
            f"{base}/rules/branches/develop": [],
            f"{base}/rules/branches/staging": [],
        },
        files={".github/auto-merge.json": json.dumps({"schema": "auto-merge/v1", "classes": {}})},
        pulls=[found],
    )


@dataclass
class JudgedRules(Rules):
    """The stand-ins of `test_hubfacts_build` whose light-check rule also takes `judged` and records it."""

    light_calls: list[dict[str, Any]] = field(default_factory=list)

    def modules(self) -> dict[str, Any]:
        found = super().modules()
        rules = self

        async def light_passes(*_: Any, **named: Any) -> bool:
            rules.light_calls.append(named)
            return rules.light

        found["gate"].light_passes = light_passes
        return found


@pytest.fixture
def rules(monkeypatch: pytest.MonkeyPatch) -> JudgedRules:
    found = JudgedRules(config={"lifecycle": dict(LIFECYCLE)})
    monkeypatch.setattr(hubfacts, "_rules", found.modules)
    return found


def build(read: Answers, repo: str = JUDGED, *, triage: bool = False) -> dict[str, Any]:
    built = asyncio.run(hubfacts.build(read, repo, NUMBER, protected=(), now=NOW, triage=triage))
    return built.facts


def checks_of(facts: dict[str, Any]) -> tuple[Any, ...]:
    return facts["checks"], facts["light_missing"], facts["red_checks"], checks.LIFECYCLE_OPEN in facts


def test_a_finished_head_passes_its_checks(rules: JudgedRules) -> None:
    facts = build(finished(), triage=True)
    assert checks_of(facts) == ("success", False, False, False)
    assert facts[check_details.KEY] == {"not_started": [], "helpers": [], "time_limit": []}
    assert checks.RUNNING not in facts
    assert facts["triage"]["checks"] == "success"
    assert rules.light_calls == [{"named": False, "judged": NOTICE.path}]


@pytest.mark.parametrize(
    ("found", "state", "missing"),
    [
        ((), "pending", True),
        ((("agent/format", "success"),), "pending", True),
        ((("agent/format", "success"), ("agent/checks", "success")), "pending", True),
        ((("agent/format", "success"), ("agent/ci", "pending")), "pending", False),
        ((("agent/format", "failure"), ("agent/ci", "failure")), "failure", False),
    ],
    ids=["nothing", "format only", "without the aggregate", "aggregate pending", "aggregate failed"],
)
@pytest.mark.parametrize("lifecycle", [LIFECYCLE, REQUIRES_NONE], ids=["requires the notice", "requires none"])
def test_a_head_without_a_passed_aggregate_does_not_pass(
    rules: JudgedRules, found: tuple[tuple[str, str], ...], state: str, missing: bool, lifecycle: dict[str, Any]
) -> None:
    """Point 5: `agent/ci` passed on the head, also when the lifecycle requires nothing; without it the light checks
    are missing and named as not started."""
    rules.config = {"lifecycle": dict(lifecycle)}
    read = finished()
    read.answers[f"/repos/{JUDGED}/commits/{HEAD}/status"] = statuses(*found)
    facts = build(read, triage=True)
    assert (facts["checks"], facts["light_missing"]) == (state, missing)
    assert facts["triage"]["checks"] == state
    named = [platform_light.STATUS] if missing else []
    assert [name for name, _ in facts[check_details.KEY]["not_started"]] == named


def test_the_aggregate_counts_only_on_the_head_itself(rules: JudgedRules) -> None:
    """`agent/ci` passed only on GitHub's merge commit is no aggregate of the head's own light checks."""
    read = finished()
    base = f"/repos/{JUDGED}"
    read.answers[f"{base}/commits/{HEAD}/status"] = statuses(("agent/format", "success"), ("agent/checks", "success"))
    read.answers[f"{base}/commits/{MERGE}/status"] = statuses(("agent/ci", "success"))
    facts = build(read)
    assert (facts["checks"], facts["light_missing"]) == ("pending", True)


@pytest.mark.parametrize("lifecycle", [LIFECYCLE, REQUIRES_NONE], ids=["requires the notice", "requires none"])
def test_a_migration_without_the_line_is_a_failed_check(rules: JudgedRules, lifecycle: dict[str, Any]) -> None:
    rules.config = {"lifecycle": dict(lifecycle)}
    facts = build(finished(files=[MIGRATION]), triage=True)
    assert checks_of(facts) == ("failure", False, True, False)
    details = facts[check_details.KEY]
    assert details[check_details.NOTICE] == [[NOTICE.name, database_notice.MISSING]]
    assert details[ignores.LIGHT_KEY] == {"red": False, "checks": "success"}  # the light checks alone
    assert facts["triage"] == {**facts["triage"], "checks": "failure", "red": True, "rerun": [], "going": False}
    assert database_notice.MISSING in FOUND


@pytest.mark.parametrize(
    ("body", "files", "changed", "base", "state"),
    [
        (f"Summary\n\n{database_notice.MARKER}", [MIGRATION], None, "develop", "success"),
        ("Summary", ["src/a.ts"], 5, "develop", "failure"),
        (f"Summary\n{database_notice.MARKER}", ["src/a.ts"], 5, "develop", "success"),
        ("Summary", ["src/a.ts", "src/b.ts"], None, "develop", "success"),
        ("Summary", [MIGRATION], None, "staging", "success"),
    ],
    ids=["migration with the line", "cut list", "cut list with the line", "no migration", "base staging"],
)
def test_the_judgement_follows_the_text_and_the_files(
    rules: JudgedRules, *, body: str, files: list[str], changed: int | None, base: str, state: str
) -> None:
    read = finished(body=body, files=files)
    found = read.pulls[0]
    if changed is not None:
        found["changed_files"] = changed  # GitHub listed fewer files than the pull request changes
    found["base"] = {"ref": base, "repo": {"default_branch": "develop"}}
    rules.config = {"lifecycle": dict(LIFECYCLE), "auto_merge": {"bases": ["develop", "staging"]}}
    facts = build(read)
    assert facts["checks"] == state
    assert (check_details.NOTICE in facts[check_details.KEY]) is (state == "failure")


def test_a_rename_out_of_migration_needs_the_line(rules: JudgedRules) -> None:
    read = finished()
    read.answers[f"/repos/{JUDGED}/pulls/{NUMBER}/files"] = [
        {"filename": "scripts/old.js", "previous_filename": "migration/1-add.js", "status": "renamed"}
    ]
    assert build(read)["checks"] == "failure"


def failed_run(status: str = "completed", conclusion: str | None = "failure") -> dict[str, Any]:
    return {
        "id": 5,
        "path": NOTICE.path,
        "status": status,
        "conclusion": conclusion,
        "created_at": "2026-12-15T10:00:00Z",
        "check_suite_id": 3,
        "pull_requests": [{"number": NUMBER}],
    }


@pytest.mark.parametrize("lifecycle", [LIFECYCLE, REQUIRES_NONE], ids=["requires the notice", "requires none"])
@pytest.mark.parametrize(
    ("status", "conclusion", "state"),
    [("completed", "failure", "failure"), ("queued", None, "pending")],
    ids=["failed", "queued"],
)
def test_a_real_run_of_the_workflow_is_not_lifted(
    rules: JudgedRules, lifecycle: dict[str, Any], status: str, conclusion: str | None, state: str
) -> None:
    """A run of the workflow that exists on the head decides as before, though the hub's judgement passed."""
    rules.config = {"lifecycle": dict(lifecycle)}
    read = finished()
    base = f"/repos/{JUDGED}"
    read.answers[f"{base}/actions/runs"] = {"workflow_runs": [failed_run(status, conclusion)]}
    read.answers[f"{base}/commits/{HEAD}/check-runs"] = {
        "check_runs": [run_(NOTICE.name, conclusion, suite=3, status=status, ident=31)]  # type: ignore[arg-type]
    }
    read.answers[f"{base}/check-runs/31/annotations"] = []
    facts = build(read)
    assert facts["checks"] == state
    assert facts["light_missing"] is False


def test_another_repository_is_judged_as_before(rules: JudgedRules) -> None:
    """No judgement and no aggregate: the required workflow that never ran keeps the head waiting, a migration without
    the line is no failed check, and the light-check rule is asked without `judged`."""
    facts = build(finished(OTHER, files=[MIGRATION]), OTHER)
    assert checks_of(facts) == ("pending", True, False, True)
    assert check_details.NOTICE not in facts[check_details.KEY]
    assert [name for name, _ in facts[check_details.KEY]["not_started"]] == [NOTICE.name]
    assert rules.light_calls == [{"named": False}]


def test_a_failed_light_check_rule_holds_the_head(rules: JudgedRules) -> None:
    rules.light = False
    assert build(finished())["checks"] == "failure"


def test_the_files_that_do_not_read_need_the_line(rules: JudgedRules) -> None:
    read = finished()
    read.answers[f"/repos/{JUDGED}/pulls/{NUMBER}/files"] = GitHubAppError("unavailable", 502)
    facts = build(read)
    assert facts["checks"] == "failure"
    assert facts[check_details.KEY][check_details.NOTICE] == [[NOTICE.name, database_notice.MISSING]]


# -- the light-check rule of the gate ------------------------------------------------------------------------------


REPO = "o/r"
GATE_CONFIG = json.dumps({**json.loads(GUARD_CONFIG), "lifecycle": {**LIFECYCLE, "conditional_workflows": []}}).encode()


def gate_world(runs: list[dict[str, Any]], check_runs: list[dict[str, Any]]) -> Read:
    client = FakeGitHub(
        answers={
            f"/repos/{REPO}/pulls/{NUMBER}": {
                "base": {"ref": "develop", "repo": {"default_branch": "develop"}},
                "labels": [],
            },
            f"/repos/{REPO}": {"default_branch": "develop"},
            f"/repos/{REPO}/contents/.github/pr-guard.json": contents(GATE_CONFIG),
        },
        lists={f"/repos/{REPO}/actions/runs": runs, f"/repos/{REPO}/commits/{HEAD}/check-runs?all": check_runs},
    )
    return Read(client)


@pytest.mark.parametrize(
    ("runs", "judged", "passes"),
    [
        ([], NOTICE.path, True),
        ([], None, False),
        ([failed_run()], NOTICE.path, False),
        ([failed_run("queued", None)], NOTICE.path, False),
        ([{**failed_run(conclusion="success")}], NOTICE.path, True),
    ],
    ids=["judged, no run", "not judged, no run", "failed run", "queued run", "passed run"],
)
def test_the_light_check_rule_lets_the_judgement_stand_in_for_a_missing_run(
    runs: list[dict[str, Any]], judged: str | None, passes: bool
) -> None:
    conclusion = runs[0]["conclusion"] if runs else None
    status = runs[0]["status"] if runs else "completed"
    check_runs = [{"id": 31, "name": NOTICE.name, "status": status, "conclusion": conclusion}] if runs else []
    read: Any = gate_world(runs, check_runs)
    assert asyncio.run(gate.light_passes(read, REPO, NUMBER, HEAD, judged=judged)) is passes
