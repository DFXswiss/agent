"""WP-29c (items RG-02 and RG-03 of ADR-1932): the device's pre-check of `github.merge` judges no A38 reviews, no
Review 2 model and no light checks any more. Which reviews and light checks a merge needs is the hub's decision alone:
its merge executor assesses the kept facts of exactly the pinned head (ADR-1660, `agent_hub.mergepolicy.assess`) and
refuses with its reason. `github.merge` through the operation pipeline against the GitHub double: a head without
reviews, with a Review 2 of another model, without its light checks, or under an approval policy that does not load
reaches the hub's merge request (ADR-1905, `merge_answer`), and the device merges nothing and refuses nothing of its
own (`review_rule=` and `checks_rule=` are gone from the pre-check)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_doubles.github.objects import Commit, Signature
from agent_doubles.github.repos import CheckRun, WorkflowRun
from agent_runner.github import approval_policy

from .comment_texts import FIRST_RUN, SECOND_RUN, example
from .conftest import REPO
from .run10_kit import R10, hub_requested, run10

SHIPPED = json.loads(approval_policy.PATH.read_text("utf-8"))
FABLE = "claude-fable-5-2"


def policy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The shipped approval policy, serving the double's organization with `main` (the base of pull request #1) as a
    base that asks for `a38` reviews and names a Review 2 model: what the pre-check judged before WP-29c."""
    base: dict[str, Any] = {"heads": "feature", "reviews": "a38", "merge": "agent", "review2_model": FABLE}
    data = {**SHIPPED, "repositories": ["octo-org/*"], "bases": {"main": base}}
    path = tmp_path / "approval-policy.json"
    path.write_text(json.dumps(data), "utf-8")
    monkeypatch.setattr(approval_policy, "PATH", path)


def repo(github: Any) -> Any:
    return github.double.world.repo("octo-org", "hello")


def head_of(github: Any) -> str:
    return str(repo(github).refs["refs/heads/feature"])


def merge_base_into_head(github: Any) -> str:
    """The base moves on with a code change and the pull request's branch merges it, nothing else (a head that only
    merged the base, `a38_head_class` `merge`); the new head. Kept for the Ready rule's tests (`test_ready_rule.py`)."""
    found = repo(github)
    github.double.world.add_commit({"repo": REPO, "branch": "main", "commit": {"files": {"src/base.py": "y = 1\n"}}})
    base, head = found.branch("main"), found.branch("feature")
    when = Signature("Octo User", "octo@example.invalid", github.double.world.stamp())
    merged = Commit(found.merged_tree(base, head), (head, base), when, when, "Merge branch 'main' into feature")
    sha = found.objects.put_commit(merged)
    found.refs["refs/heads/feature"] = sha
    return str(sha)


def merge(head: str) -> dict[str, Any]:
    return {"repo": REPO, "number": 1, "head_sha": head}


def asked_the_hub(r: R10, op: Any, head: str) -> None:
    """The pre-check let the merge through to the hub's merge request of exactly `head`; the device merged nothing."""
    hub_requested(r, op, head)
    assert "review_rule=" not in json.dumps(op.answer)
    assert "checks_rule=" not in json.dumps(op.answer)


def test_a_head_without_reviews_goes_to_the_hub(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Before WP-29c the device refused `review_rule=review1_missing`; now the hub's executor decides (and refuses
    `review1` with its own reason)."""
    policy(tmp_path, monkeypatch)
    github = start_github()
    head = head_of(github)

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        sid = await r.session()
        asked_the_hub(r, await r.run(sid, "github.merge", merge(head)), head)
        assert repo(github).pulls[1].state == "open"

    run10(store_dsn, github, tmp_path, body)


def test_a_review_2_of_another_model_is_no_refusal_of_the_device(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Review 2 model is the hub's decision (ADR-1882, `agent_hub.automerge.rules.policy.decide`): the device takes
    no model of its own policy or device state for a merge, so a runner release never decides which model counts."""
    policy(tmp_path, monkeypatch)
    github = start_github()
    head = head_of(github)
    github.double.world.add_comment(repo(github), 1, example(FIRST_RUN, head), "octo-user")
    other = example(SECOND_RUN, head).replace(FABLE, "claude-opus-5-5").replace("Claude Fable 5.2", "Claude Opus 5.5")
    github.double.world.add_comment(repo(github), 1, other, "octo-user")

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        sid = await r.session()
        asked_the_hub(r, await r.run(sid, "github.merge", merge(head)), head)

    run10(store_dsn, github, tmp_path, body)


PR_CHECK = ".github/workflows/platform-pr-check.yml"
LIGHT = {
    "schema": "pr-guard/v1",
    "a38": {"enforce": ["main"], "exclude": [], "default": "enforce"},
    "workflow_approval": {"enabled": True, "workflows": [PR_CHECK]},
    "lifecycle": {
        "enabled": True,
        "auto_ready": True,
        "required_workflows": [PR_CHECK],
        "ignored_workflows": [],
        "required_checks": {PR_CHECK: ["check"]},
    },
}
"""Light checks as a trusted `.github/pr-guard.json` names them: `check` of `platform-pr-check` required."""


def test_missing_or_failed_light_checks_are_the_hub_s_to_judge(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Before WP-29c the device refused `checks_rule=light_missing` and `light_failed`; the hub folds the light checks
    into its fact `checks` (`agent_hub.automerge.rules.gate.light_passes`) and its executor refuses such a head."""
    policy(tmp_path, monkeypatch)
    github = start_github()
    github.double.world.add_commit(
        {"repo": REPO, "branch": "main", "commit": {"files": {".github/pr-guard.json": json.dumps(LIGHT)}}}
    )
    head = head_of(github)

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        sid = await r.session()
        asked_the_hub(r, await r.run(sid, "github.merge", merge(head)), head)
        world = github.double.world
        failed: dict[str, Any] = {"status": "completed", "conclusion": "failure", "created": 1}
        run = WorkflowRun(world.new_id(), "platform-pr-check", head, "feature", event="push", path=PR_CHECK, **failed)
        repo(github).workflow_runs.append(run)
        repo(github).check_runs.append(CheckRun(world.new_id(), "check", head, "completed", "failure"))
        asked_the_hub(r, await r.run(sid, "github.merge", merge(head), key="failed"), head)
        assert repo(github).pulls[1].state == "open"

    run10(store_dsn, github, tmp_path, body)


def test_a_policy_that_does_not_load_refuses_nothing_on_the_device(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The runner's copy of the approval policy decides no merge: before WP-29c a policy that did not load refused
    `review_rule=review_unreadable`; the hub decides from the policy it ships."""
    broken = tmp_path / "broken.json"
    broken.write_text("{", "utf-8")
    monkeypatch.setattr(approval_policy, "PATH", broken)
    github = start_github()
    head = head_of(github)

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        sid = await r.session()
        asked_the_hub(r, await r.run(sid, "github.merge", merge(head)), head)

    run10(store_dsn, github, tmp_path, body)
