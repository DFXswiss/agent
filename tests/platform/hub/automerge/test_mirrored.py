"""The pull request of a build as GitHub's deliveries hold it (`agent_hub.automerge.mirrored`, ADR-2939 "Requests of a
build", ADR-2032): the same rows in give the same facts out as GitHub's own answers, each condition that proves the
mirror sends the build back to GitHub when it does not hold, and the counted requests of a build.

One state of GitHub (`State`) is told twice: as the answers of GitHub's double (`State.world`) and as the deliveries of
the webhook (`State.deliver`). `built` builds the facts from the one or the other with the real rule modules."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.automerge import heldchecks, hubfacts, mirrored
from agent_hub.automerge.store import PROTECTED_PATHS
from agent_hub.deliveryledger import ledger
from agent_hub.ghmirror import ci
from agent_hub.pulls.github_app import KeptAnswers
from tests.platform.hub.automerge import test_hubfacts_device_parity as parity
from tests.platform.hub.automerge.test_hubfacts_requests import (
    HEAD,
    NUMBER,
    PULL,
    REPO,
    STORED,
    WORKFLOW,
    Desk,
    GitHub,
    stored,
    world,
)
from tests.platform.hub.automerge.test_production_defects import review_comment
from tests.platform.hub.ghmirror import test_checks as checks
from tests.platform.hub.ghmirror.support import Sent

__all__ = ["stored"]

HOOK = "app:1"
MERGE = parity.MERGE
AUTHOR = {"id": 3, "login": "dev-one", "type": "User"}
PERSON = {"id": 5, "login": "person", "type": "User"}
APP = {"id": 9, "login": "dfx-agent[bot]", "type": "Bot"}
ISSUE = f"/repos/{STORED}/issues/{NUMBER}"


def at(minute: int) -> str:
    return checks.at(minute)


@dataclass
class State:
    """GitHub's state of the pull request: its fields beside the usual ones, the comments, the reviews, the draft events
    (action, actor, minute), the check runs of the head and of the merge commit, the statuses and the workflow runs."""

    pull: dict[str, Any] = field(default_factory=dict)
    comments: list[dict[str, Any]] = field(default_factory=list)
    reviews: list[dict[str, Any]] = field(default_factory=list)
    drafts: list[tuple[str, dict[str, Any], int]] = field(default_factory=list)
    runs: list[dict[str, Any]] = field(default_factory=lambda: [checks.run(1, "completed", 4, conclusion="success")])
    merged: list[dict[str, Any]] = field(default_factory=list)
    statuses: list[dict[str, Any]] = field(default_factory=list)
    flows: list[dict[str, Any]] = field(
        default_factory=lambda: [checks.workflow_run(1, "completed", 4, conclusion="success", suite=500)]
    )

    def item(self) -> dict[str, Any]:
        head = {"sha": HEAD, "ref": "feature-x", "repo": {"id": checks.REPO_ID, "full_name": REPO}}
        times = {"created_at": at(0), "updated_at": at(5)}
        return {**parity.pull(number=NUMBER, additions=3, deletions=1, head=head), "id": 1207, **times, **self.pull}

    def world(self) -> parity.World:
        """GitHub's answers."""
        found = world(*self.runs, flows=tuple(self.flows))
        found.answers[PULL] = self.item()
        newest: dict[str, dict[str, Any]] = {}
        listed = []
        for item in reversed(self.statuses):
            listed.append({**item, "creator": item["sender"]})
            newest.setdefault(item["context"], item)
        found.lists[f"/repos/{REPO}/commits/{HEAD}/statuses"] = listed
        found.answers[f"/repos/{REPO}/commits/{HEAD}/status"] = {
            "sha": HEAD, "statuses": list(newest.values()), "total_count": len(newest),
        }  # fmt: skip
        found.lists[f"/repos/{REPO}/commits/{MERGE}/check-runs"] = [item["check_run"] for item in self.merged]
        found.lists[f"/repos/{REPO}/actions/runs?head_sha={MERGE}"] = []
        found.lists[f"/repos/{REPO}/pulls/{NUMBER}/reviews"] = self.reviews
        found.lists[f"/repos/{REPO}/issues/{NUMBER}/comments"] = self.comments
        kinds = mirrored.DRAFTS
        found.lists[f"/repos/{REPO}/issues/{NUMBER}/timeline"] = [
            {"id": 1, "event": "labeled", "actor": APP, "created_at": at(0)},
            *(
                {"id": 100 + minute, "event": kinds[action], "actor": actor, "created_at": at(minute)}
                for action, actor, minute in self.drafts
            ),
        ]
        return found

    def deliveries(self, *, opened: bool = True) -> list[tuple[str, dict[str, Any]]]:
        """The same state as GitHub told it."""
        item = self.item()

        def told(
            action: str, minute: int, sender: dict[str, Any] = AUTHOR, **change: Any
        ) -> tuple[str, dict[str, Any]]:
            pull = {**item, "updated_at": at(minute), "mergeable": None, "mergeable_state": "unknown", **change}
            return "pull_request", {"action": action, "number": NUMBER, "pull_request": pull, "sender": sender}

        found = [told("opened" if opened else "labeled", 0)]
        found += [
            told(action, minute, actor, draft=action == "converted_to_draft") for action, actor, minute in self.drafts
        ]
        found.append(told("edited", 5))
        for item_ in self.comments:
            issue = {"number": NUMBER, "state": "open", "pull_request": {"url": "https://example.invalid"}}
            found.append(("issue_comment", {"action": "created", "issue": issue, "comment": item_}))
        for review in self.reviews:
            sent = {**review, "state": str(review["state"]).lower()}
            named = {"number": NUMBER, "id": 1207}
            found.append(("pull_request_review", {"action": "submitted", "review": sent, "pull_request": named}))
        found += [("workflow_run", payload) for payload in self.flows]
        found += [("check_run", payload) for payload in [*self.runs, *self.merged]]
        found += [("status", payload) for payload in self.statuses]
        return found

    def counts(self) -> tuple[str, dict[str, int]]:
        """What the reader stores of the head's checks."""
        results = [
            item["check_run"]["conclusion"] if item["check_run"]["status"] == "completed" else None
            for item in self.runs
        ]
        newest = {item["context"]: item["state"] for item in self.statuses}
        results += [None if state == "pending" else state for state in newest.values()]
        return ci.derive.rollup(results)


def listed(reviews: list[tuple[int, dict[str, Any], str, str]]) -> list[dict[str, Any]]:
    return [
        {"id": ident, "user": user, "state": state, "commit_id": commit, "submitted_at": at(ident), "body": "Invented"}
        for ident, user, state, commit in reviews
    ]


class Scene:
    """The stored pull request with its mirror, a healthy ledger and a build from either side."""

    def __init__(self, stored: Desk, monkeypatch: pytest.MonkeyPatch, state: State, *, opened: bool = True) -> None:
        self.stored, self.state, self.clock = stored, state, stored.context.clock
        monkeypatch.setattr(ledger, "current_hooks", lambda _config: frozenset({HOOK}))
        self.execute = stored.desk.execute
        self.healthy()
        ci_state, counts = state.counts()
        item = state.item()
        stored.deliver(*state.deliveries(opened=opened))
        self.reader(
            draft=item["draft"], base=item["base"]["ref"], comments=len(state.comments),
            updated_at=checks.when(5), ci=ci_state, ci_counts=json.dumps(counts),
        )  # fmt: skip
        stored.reconciled(self.clock())

    def healthy(self) -> None:
        now = self.clock()
        self.execute(
            "INSERT INTO hub.gh_hook_health (hook, kind, created_at, updated_at, compared_at, compared_through,"
            " listed_at) VALUES (%s, 'app', %s, %s, %s, %s, %s) ON CONFLICT (hook) DO UPDATE SET"
            " compared_at = EXCLUDED.compared_at, listed_at = EXCLUDED.listed_at",
            HOOK, now, now, now, now, now,
        )  # fmt: skip

    def reader(self, **columns: Any) -> None:
        named = ", ".join(f"{name} = %s" for name in columns)
        self.execute(f"UPDATE hub.core_pull SET {named} WHERE repo_id = %s", *columns.values(), str(self.stored.repo))

    def load(self, hooks: tuple[str, ...] = (HOOK,)) -> Any:
        with self.stored.desk.hub.pool.connection() as connection:
            return mirrored.load(
                self.stored.desk.hub.pool, connection, self.stored.repo, NUMBER, self.clock(), hooks=hooks
            )

    def held(self) -> mirrored.Mirrored:
        found = self.load()
        assert isinstance(found, mirrored.Mirrored)
        return found

    def built(self, held: mirrored.Mirrored | None, cache: KeptAnswers | None = None) -> tuple[Any, list[str], int]:
        """The facts, the counted requests and all requests of one build."""
        github = GitHub(self.state.world())
        read = hubfacts.AppRead(github, self.clock, settled=cache or KeptAnswers())  # type: ignore[arg-type]
        token = hubfacts.HELD.set(held)
        try:
            found = asyncio.run(
                hubfacts.build(read, STORED, NUMBER, protected=PROTECTED_PATHS, now=self.clock(), triage=True)
            )
        finally:
            hubfacts.HELD.reset(token)
        return found, github.spent(), github.asked


def failed(name: str = "lint", ident: int = 1, **more: Any) -> dict[str, Any]:
    return checks.run(ident, "completed", 4, conclusion="failure", name=name, **more)


HUMAN = {"id": 77, "created_at": at(3), "updated_at": at(3), "user": PERSON, "body": "A remark."}
STATES = {
    "plain": State(),
    "draft": State(pull={"draft": True}),
    "labels": State(pull={"labels": [{"id": 4, "name": "ci", "color": "ededed"}]}),
    "held": State(pull={"draft": True}, drafts=[("converted_to_draft", PERSON, 3)]),
    "released": State(drafts=[("converted_to_draft", PERSON, 2), ("ready_for_review", PERSON, 3)]),
    "by-the-app": State(drafts=[("converted_to_draft", APP, 2), ("ready_for_review", APP, 3)]),
    "reviewed": State(comments=[HUMAN, {**review_comment(HEAD, 0, user=3), "id": 78, "updated_at": at(4)}]),
    "defects": State(comments=[{**review_comment(HEAD, 2, user=3), "id": 78, "updated_at": at(4)}]),
    "approved": State(reviews=listed([(1, PERSON, "APPROVED", HEAD)])),
    "requested": State(reviews=listed([(1, PERSON, "APPROVED", HEAD), (2, PERSON, "CHANGES_REQUESTED", HEAD)])),
    "dismissed": State(reviews=listed([(1, PERSON, "DISMISSED", HEAD)])),
    "running": State(
        runs=[checks.run(1, "in_progress", 2)], flows=[checks.workflow_run(1, "in_progress", 2, suite=500)]
    ),
    "failed": State(runs=[failed(), checks.run(2, "completed", 4, conclusion="success", name="test")]),
    "two-suites": State(runs=[failed(), checks.run(2, "completed", 4, conclusion="success", suite=501)]),
    "statuses": State(statuses=[checks.status(1, "pending", 1), checks.status(2, "success", 2, context="other")]),
    "migrations": State(statuses=[checks.status(1, "failure", 1, context="agent/migrations")]),
    "no-checks": State(runs=[], flows=[]),
    "merge-commit-red": State(merged=[failed("integration", 9, sha=MERGE)]),
}


@pytest.mark.parametrize("name", STATES)
def test_the_same_rows_give_the_same_facts_as_github_s_answers(
    stored: Desk, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    scene = Scene(stored, monkeypatch, STATES[name])
    (asked, _counted, _all), (told, counted, requests) = scene.built(None), scene.built(scene.held())
    assert json.dumps(told.facts, sort_keys=True) == json.dumps(asked.facts, sort_keys=True)
    assert told.checked.read == asked.checked.read
    assert told.head_sha == asked.head_sha
    # no list of the pull request, its head or its merge commit is asked, and the pull request itself once
    own = ("/check-runs", "/status", "/statuses", "/actions/runs", "/timeline", "/comments", "/reviews")
    assert not [path for path in counted if path.endswith(own)]
    assert counted.count(PULL) == 1
    assert requests < 20
