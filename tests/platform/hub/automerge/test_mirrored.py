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
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from agent_hub.automerge import buildhours, hubfacts, mirrored, standing, unchanged
from agent_hub.automerge.store import PROTECTED_PATHS
from agent_hub.deliveryledger import askstore, ledger, listing
from agent_hub.deliveryledger import store as ledger_store
from agent_hub.dfx_app import display
from agent_hub.ghmirror import ci, losses, sessionread
from agent_hub.pulls import derive
from agent_hub.pulls.github_app import KeptAnswers
from tests.platform.hub.automerge import test_hubfacts_device_parity as parity
from tests.platform.hub.automerge.test_hubfacts_requests import (
    BASE,
    CONFIG,
    HEAD,
    NUMBER,
    OWNER,
    PULL,
    REPO,
    STORED,
    Desk,
    GitHub,
    stored,
    world,
)
from tests.platform.hub.automerge.test_production_defects import review_comment
from tests.platform.hub.ghmirror import test_checks as checks
from tests.platform.hub.ghmirror.support import Sent
from tests.platform.hub.ghmirror.support import stored as arrived

__all__ = ["stored"]

HOOK = "app:1"
MERGE = parity.MERGE
OTHER_FLOW = ".github/workflows/other.yml"
AUTHOR = {"id": 3, "login": "dev-one", "type": "User"}
PERSON = {"id": 5, "login": "person", "type": "User"}
APP = {"id": 9, "login": "dfx-agent[bot]", "type": "Bot"}


def at(minute: int) -> str:
    return checks.at(minute)


def flow(attempt: int, action: str, minute: int, sha: str = HEAD, **more: Any) -> dict[str, Any]:
    """A workflow run of the pull request: the runs of another one are none of its required workflow."""
    found = checks.workflow_run(attempt, action, minute, pulls=(NUMBER,), **more)
    return {**found, "workflow_run": {**found["workflow_run"], "head_sha": sha}}


@dataclass
class State:
    """GitHub's state of the pull request: its fields beside the usual ones, the comments, the reviews, the draft events
    (action, actor, minute), the check runs of the head and of the merge commit, the merge commit's workflow runs, the
    statuses and the workflow runs of the head."""

    pull: dict[str, Any] = field(default_factory=dict)
    comments: list[dict[str, Any]] = field(default_factory=list)
    reviews: list[dict[str, Any]] = field(default_factory=list)
    drafts: list[tuple[str, dict[str, Any], int]] = field(default_factory=list)
    runs: list[dict[str, Any]] = field(default_factory=lambda: [checks.run(1, "completed", 4, conclusion="success")])
    merged: list[dict[str, Any]] = field(default_factory=list)
    merged_flows: list[dict[str, Any]] = field(default_factory=list)
    statuses: list[dict[str, Any]] = field(default_factory=list)
    flows: list[dict[str, Any]] = field(
        default_factory=lambda: [flow(1, "completed", 4, conclusion="success", suite=500)]
    )
    ignored: tuple[str, ...] = ()
    """The workflows the trusted lifecycle ignores."""

    def item(self) -> dict[str, Any]:
        head = {"sha": HEAD, "ref": "feature-x", "repo": {"id": checks.REPO_ID, "full_name": REPO}}
        times = {"created_at": at(0), "updated_at": at(5)}
        return {**parity.pull(number=NUMBER, additions=3, deletions=1, head=head), "id": 1207, **times, **self.pull}

    def world(self) -> parity.World:
        """GitHub's answers."""
        found = world(*self.runs, flows=tuple(self.flows))
        found.answers[PULL] = self.item()
        if self.ignored:
            lifecycle = {**CONFIG["lifecycle"], "ignored_workflows": list(self.ignored)}
            found.files[(".github/pr-guard.json", "main")] = json.dumps({**CONFIG, "lifecycle": lifecycle})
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
        found.lists[f"/repos/{REPO}/actions/runs?head_sha={MERGE}"] = [
            item["workflow_run"] for item in self.merged_flows
        ]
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
        found += [("workflow_run", payload) for payload in [*self.flows, *self.merged_flows]]
        found += [("check_run", payload) for payload in [*self.runs, *self.merged]]
        found += [("status", payload) for payload in self.statuses]
        return found

    def counts(self) -> tuple[str, dict[str, int]]:
        """What the reader stores of the head's checks."""
        results = [
            item["check_run"]["conclusion"] if item["check_run"]["status"] == "completed" else None
            for item in self.runs
            if not display.is_display(item["check_run"])
        ]
        newest = {
            item["context"]: item["state"]
            for item in self.statuses
            if derive.counts_as_check("status", item["context"])
        }
        results += [None if state == "pending" else state for state in newest.values()]
        state, counts = derive.rollup(results)
        return state, counts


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

    def healthy(self, ahead: float = mirrored.PROVEN_S) -> None:
        """The ledger compared the list, beyond the pull request's newest change (`ahead` seconds from now)."""
        now = self.clock()
        through = now + timedelta(seconds=ahead)
        self.execute(
            "INSERT INTO hub.gh_hook_health (hook, kind, created_at, updated_at, compared_at, compared_through,"
            " listed_at, first_floor) VALUES (%s, 'app', %s, %s, %s, %s, %s, %s) ON CONFLICT (hook) DO UPDATE SET"
            " compared_at = EXCLUDED.compared_at, compared_through = EXCLUDED.compared_through,"
            " listed_at = EXCLUDED.listed_at",
            HOOK, now, now, now, through, now, checks.when(0) - timedelta(seconds=mirrored.BEFORE_S),
        )  # fmt: skip

    def reader(self, **columns: Any) -> None:
        named = ", ".join(f"{name} = %s" for name in columns)
        self.execute(f"UPDATE hub.core_pull SET {named} WHERE repo_id = %s", *columns.values(), str(self.stored.repo))

    def load(self, hooks: tuple[str, ...] = (HOOK,)) -> Any:
        with self.stored.desk.hub.pool.connection() as connection:
            return mirrored.load(
                self.stored.desk.hub.pool, connection, self.stored.repo, NUMBER, self.clock(), hooks=hooks
            )

    def proof(self) -> buildhours.Proof:
        """What the mirror proves of the pull request now and the first reason why it proves no more."""
        found = buildhours.Proof()
        with self.stored.desk.hub.pool.connection() as connection:
            mirrored.load(
                self.stored.desk.hub.pool, connection, self.stored.repo, NUMBER, self.clock(), hooks=(HOOK,),
                proof=found,
            )  # fmt: skip
        return found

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


GREEN = [checks.run(1, "completed", 4, conclusion="success")]
SHOWN = checks.run(9, "in_progress", 4, name="test", app=(6080269, "dfx-agent"))
"""A check run of the hub that only shows a run (ADR-3794)."""
ENTRY = checks.run(8, "in_progress", 4, name=derive.LIGHT_STATUS, app=(6080269, "dfx-agent"))
"""The entry of the light checks as the hub writes it since ADR-3794."""
DONE = flow(1, "completed", 4, conclusion="success", suite=500)
HUMAN = {"id": 77, "created_at": at(3), "updated_at": at(3), "user": PERSON, "body": "A remark."}
STATES = {
    "plain": State(),
    "shown": State(runs=[*GREEN, SHOWN]),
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
    "running": State(runs=[checks.run(1, "in_progress", 2)], flows=[flow(1, "in_progress", 2, suite=500)]),
    "failed": State(runs=[failed(), checks.run(2, "completed", 4, conclusion="success", name="test")]),
    "two-suites": State(
        runs=[failed(), checks.run(2, "completed", 4, conclusion="success", suite=501)],
        flows=[
            flow(1, "completed", 4, conclusion="success", suite=500),
            flow(1, "completed", 4, conclusion="success", suite=501, run_id=901, path=OTHER_FLOW),
        ],
    ),
    "statuses": State(statuses=[checks.status(1, "pending", 1), checks.status(2, "success", 2, context="other")]),
    "migrations": State(statuses=[checks.status(1, "failure", 1, context="agent/migrations")]),
    "no-checks": State(runs=[], flows=[]),
    "merge-commit-red": State(merged=[failed("integration", 9, sha=MERGE)]),
    "light-status": State(statuses=[checks.status(9, "pending", 2, context=derive.LIGHT_STATUS)]),
}
ALONE = {
    "startup_failure": ("completed", "startup_failure"),
    "action_required": ("completed", "action_required"),
    "queued": ("requested", None),
}
"""A workflow run of a commit that has no check run and no status, by its action and its conclusion."""
STATES |= {
    f"{commit}-with-a-run-alone-{name}": State(
        runs=[] if commit == "head" else GREEN,
        flows=[flow(1, action, 4, conclusion=conclusion, suite=500)] if commit == "head" else [DONE],
        merged_flows=[]
        if commit == "head"
        else [flow(1, action, 4, conclusion=conclusion, suite=600, run_id=990, sha=MERGE)],
    )
    for commit in ("head", "merge")
    for name, (action, conclusion) in ALONE.items()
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
    # no list of the pull request, its head or its merge commit is asked, and the pull request itself once; the checks
    # of a commit that has a workflow run alone are GitHub's to tell
    own = ("/check-runs", "/status", "/statuses", "/actions/runs", "/timeline", "/comments", "/reviews")
    lists = {path for path in counted if path.endswith(own)}
    alone, sha = "run-alone" in name, HEAD if name.startswith("head") else MERGE
    kinds = {f"/repos/{REPO}/commits/{sha}/{kind}" for kind in ("check-runs", "status", "statuses")}
    assert not lists - kinds - {f"/repos/{REPO}/actions/runs"}
    assert bool(lists) is alone
    assert counted.count(PULL) == 1
    assert requests < 20


# --------------------------------------------------------------------------------------------- what proves the mirror


def gap(
    scene: Scene,
    event: str | None,
    *,
    closed_by: str | None = None,
    minute: float = 3,
    repository: int | None = checks.REPO_ID,
    reason: str = "size",
) -> None:
    """A delivery of the pull request's life that never arrived: its gap is open, or closed without it; `reason`: why
    the route refused a `settled` one."""
    settled = closed_by == "settled"
    status = {"size": 413, "owner": 403, "request": 400}[reason] if settled else 500
    scene.execute(
        "INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at,"
        " repository_id, closed_at, closed_by) VALUES (%s, gen_random_uuid()::text, %s, %s, %s, %s, now(), %s,"
        " CASE WHEN %s::text IS NOT NULL THEN now() END, %s)",
        HOOK, event, status, reason if settled else "failed",
        checks.when(0) + timedelta(minutes=minute), repository, closed_by, closed_by,
    )  # fmt: skip
    if closed_by is None:
        scene.execute("UPDATE hub.gh_hook_health SET open_failed = 1 WHERE hook = %s", HOOK)


UNPROVEN: dict[str, Callable[[Scene], object]] = {
    "reader-failed": lambda scene: scene.execute(
        "UPDATE hub.core_repo SET read_error = 'forbidden' WHERE id = %s", str(scene.stored.repo)
    ),
    "not-reconciled": lambda scene: scene.stored.reconciled(
        scene.clock() - timedelta(seconds=mirrored.RECONCILED_S + 1)
    ),
    "closed": lambda scene: scene.reader(state="closed"),
    "another-head": lambda scene: scene.reader(head_sha="e" * 40),
    "another-base": lambda scene: scene.reader(base="main"),
    "another-draft": lambda scene: scene.reader(draft=True),
    "a-later-change": lambda scene: scene.reader(updated_at=scene.clock() + timedelta(hours=1)),
    "a-rebuild": lambda scene: scene.execute(
        "UPDATE hub.gh_position SET rebuild_requested_at = now() WHERE name = 'projector'"
    ),
    "a-lost-delivery": lambda scene: gap(scene, "check_run"),
    "a-lost-review": lambda scene: gap(scene, "pull_request_review"),
    "a-lost-draft-event": lambda scene: gap(scene, "pull_request"),
    "not-compared": lambda scene: scene.execute("UPDATE hub.gh_hook_health SET compared_at = NULL"),
}


@pytest.mark.parametrize("name", UNPROVEN)
def test_without_a_proof_the_build_asks_github(stored: Desk, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    scene = Scene(stored, monkeypatch, State())
    assert scene.held().sha == HEAD
    UNPROVEN[name](scene)
    assert scene.load() is None


def test_a_hub_that_compares_no_webhook_or_misses_one_proves_nothing(
    stored: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Scene(stored, monkeypatch, State())
    assert scene.load(hooks=()) is None
    assert scene.load(hooks=(HOOK, "app:2")) is None
    gap(scene, "deployment")  # of no fact of a merge
    assert isinstance(scene.load(), mirrored.Mirrored)
    scene.execute("UPDATE hub.gh_hook_health SET open_unstored = %s", ledger.MAX_MISSING)
    assert scene.load() is None  # more than are looked through


@pytest.mark.parametrize(
    "event", ["check_run", "status", "workflow_run", "pull_request_review", "push", "pull_request", None]
)
def test_an_open_gap_holds_the_pull_requests_of_its_repository_alone(
    stored: Desk, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, event: str | None
) -> None:
    """A lost check run, review or push of repository A, and of any other fact of a merge, holds the builds of A until
    its gap is closed and none of another repository on the same webhook. Red before 2026-12-31: every open gap held
    every build of the hub."""
    other = checks.REPO_ID + 1
    scene = Scene(stored, monkeypatch, STATES["reviewed"])
    gap(scene, event, repository=other)
    assert scene.held().whole  # the pull request of the scene is of another repository than the gap
    of(owner, checks.REPO_ID)
    assert scene.load() is None  # and here of the same one
    scene.execute("UPDATE hub.gh_delivery_gap SET closed_at = now(), closed_by = 'stored'")
    scene.execute("UPDATE hub.gh_hook_health SET open_failed = 0")
    assert scene.held().whole


def test_an_open_gap_that_names_no_repository_holds_every_pull_request(
    stored: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Scene(stored, monkeypatch, STATES["reviewed"])
    gap(scene, "check_run", repository=None)
    assert scene.load() is None
    assert scene.proof() == buildhours.Proof(buildhours.NONE, buildhours.GAP)
    with scene.stored.desk.hub.pool.connection() as connection:
        for repository in (checks.REPO_ID, checks.REPO_ID + 1):
            assert mirrored.gapless(connection, (HOOK,), repository, scene.clock()) is None


def of(owner: psycopg.Connection[Any], repository: int) -> None:
    """The gap of the scene names `repository` from now on: the scene's own one, or another one beside it. Written by
    the database's owner, since the hub's writer may not change the column."""
    owner.execute("UPDATE hub.gh_delivery_gap SET repository_id = %s", (repository,))


@pytest.mark.parametrize(("closed_by", "reason"), [("expired", "failed"), ("settled", "owner")])
@pytest.mark.parametrize("event", ["check_run", "pull_request_review", "push"])
def test_a_lost_check_review_or_push_holds_its_repository_and_counts_as_lost_once_given_up(
    stored: Desk,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
    *,
    event: str,
    closed_by: str,
    reason: str,
) -> None:
    """A lost failed check run, review or push of repository A: while its gap is open the mirror answers no build of A,
    and once the gap closed without the delivery A still counts it as lost, so GitHub is asked for what it may have
    changed. Repository B on the same webhook stays on the mirror all along."""
    own, other = checks.REPO_ID, checks.REPO_ID + 1
    scene = Scene(stored, monkeypatch, STATES["reviewed"])
    gap(scene, event)
    assert scene.load() is None
    assert scene.proof() == buildhours.Proof(buildhours.NONE, buildhours.GAP)
    of(owner, other)
    assert scene.proof() == buildhours.Proof(buildhours.WHOLE, "")
    of(owner, own)
    scene.execute("UPDATE hub.gh_delivery_gap SET closed_at = now(), closed_by = %s, reason = %s", closed_by, reason)
    scene.execute("UPDATE hub.gh_hook_health SET open_failed = 0")
    assert not scene.held().whole
    given_up = scene.proof()
    assert (given_up.mirror, given_up.reason) == (buildhours.PART, buildhours.LOST)
    assert {"comments", "reviews", "timeline", "flows"} <= set(given_up.missing.split(","))
    of(owner, other)
    assert scene.proof() == buildhours.Proof(buildhours.WHOLE, "")


@pytest.mark.parametrize("spent", [False, True])
def test_a_delivery_of_a_repository_the_hub_does_not_read_never_holds_the_builds_of_another_one(
    stored: Desk, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, spent: bool
) -> None:
    """The first try met a hub that was away and the route refuses every later one for its owner (`403`): the build of
    the pull request of another repository stays whole while the gap is open and after it closed `settled`, by the
    refusal GitHub lists or, with every ask spent before (`spent`), by the read of its content. Red before 2026-12-31:
    the gap stayed open and held the build. The ledger's own pass is in `test_delivery_reserve`."""
    whole = buildhours.Proof(buildhours.WHOLE, "")
    scene, foreign = Scene(stored, monkeypatch, STATES["reviewed"]), checks.REPO_ID + 1
    gap(scene, "push", repository=foreign)
    pool, now = scene.stored.desk.hub.pool, scene.clock()
    assert scene.proof() == whole
    if spent:
        asked = (askstore.MAX_ASKS, now)
        owner.execute("UPDATE hub.gh_delivery_gap SET attempt_id = 1, asks = %s, asked_at = %s", asked)
        with pool.connection() as connection:
            assert askstore.arm_spent(connection, HOOK, now, wait=0, most=10) == 1
            [due] = askstore.due(connection, HOOK, now, 1)
            assert askstore.take_content(
                connection, HOOK, due, identity=HOOK, bound=1, next_at=now + timedelta(hours=1),
                hour=now.replace(minute=0, second=0, microsecond=0), rest=0.0, now=now,
            )  # fmt: skip
        assert scene.proof() == whole
        with pool.connection() as connection:
            closed = askstore.close_content(connection, HOOK, due.delivery_id, by="settled", reason="owner", now=now)
            ledger_store.count_open(connection, HOOK, (), closed, now)
    else:
        [[delivery, sent]] = scene.stored.desk.rows("SELECT delivery_id, delivered_at FROM hub.gh_delivery_gap")
        again = listing.Attempt(2, delivery, sent + timedelta(minutes=1), True, 403, "push", None, None, foreign)
        with pool.connection() as connection:
            settled = ledger_store.settle_listed(connection, HOOK, [again], now)
            assert [how for _, how in settled] == ["settled"]
            closed = [was for was, _ in settled]
            ledger_store.count_open(connection, HOOK, (), closed, now)
            assert ledger_store.settle_listed(connection, HOOK, [again], now) == []  # a later refusal changes nothing
    assert closed == ["failed"]
    rows = scene.stored.desk.rows("SELECT reason, closed_by, repository_id FROM hub.gh_delivery_gap")
    assert [tuple(row) for row in rows] == [("owner", "settled", foreign)]
    [[left]] = scene.stored.desk.rows("SELECT open_failed FROM hub.gh_hook_health WHERE hook = %s", HOOK)
    assert left == 0
    assert scene.proof() == whole


def test_a_later_refusal_for_the_owner_hides_no_lost_check_of_a_repository_the_mirror_holds(
    stored: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A check run of the pull request's repository failed to arrive, and a later try is refused for its owner (`403`).
    The mirror holds that repository, so the refusal settles nothing: the gap closes `expired` with the reason it had
    and the readers of losses count it. Red before 2027-01-01: it closed `settled` with the reason `owner`, which
    `ghmirror.losses` leaves out, so a lost failed run stayed hidden behind a newer pass of its name."""
    scene = Scene(stored, monkeypatch, STATES["reviewed"])
    gap(scene, "check_run")
    pool, now = scene.stored.desk.hub.pool, scene.clock()
    [[delivery, sent]] = scene.stored.desk.rows("SELECT delivery_id, delivered_at FROM hub.gh_delivery_gap")
    later = sent + timedelta(minutes=1)
    again = listing.Attempt(2, delivery, later, True, 403, "check_run", None, None, checks.REPO_ID)
    with pool.connection() as connection:
        settled = ledger_store.settle_listed(connection, HOOK, [again], now)
        ledger_store.count_open(connection, HOOK, (), [was for was, _ in settled], now)
    assert settled == [("failed", "expired")]
    rows = scene.stored.desk.rows("SELECT reason, closed_by FROM hub.gh_delivery_gap")
    assert [tuple(row) for row in rows] == [("failed", "expired")]
    with pool.connection() as connection:
        assert losses.lost(connection, checks.REPO_ID, losses.CHECK_EVENTS, sent)
        assert not losses.lost(connection, checks.REPO_ID + 1, losses.CHECK_EVENTS, sent)
    assert not scene.held().whole


def test_more_open_gaps_than_are_looked_through_hold_every_repository(
    stored: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also when every gap known names another repository: above the bound nobody looks at which ones they are."""
    scene = Scene(stored, monkeypatch, State())
    gap(scene, "check_run", repository=checks.REPO_ID + 1)
    scene.execute("UPDATE hub.gh_hook_health SET open_failed = %s", ledger.MAX_MISSING)
    assert isinstance(scene.load(), mirrored.Mirrored)
    scene.execute("UPDATE hub.gh_hook_health SET open_failed = %s", ledger.MAX_MISSING + 1)
    assert scene.load() is None


def test_an_open_reason_of_the_pull_request_proves_nothing(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    scene = Scene(stored, monkeypatch, State())
    # two deliveries of one second that contradict each other: the mirror cannot say which one holds
    item = scene.state.item()
    for draft in (True, False):
        told = {**item, "draft": draft, "updated_at": at(6)}
        stored.deliver(("pull_request", {"action": "edited", "number": NUMBER, "pull_request": told, "sender": AUTHOR}))
    opened = scene.stored.desk.rows("SELECT cause FROM hub.gh_sync_reason WHERE closed_at IS NULL")
    assert opened
    assert scene.load() is None


def test_each_list_needs_its_own_proof(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    scene = Scene(stored, monkeypatch, STATES["reviewed"])
    whole = scene.held()
    assert whole.comments is not None
    assert whole.head is not None
    assert whole.reviews is not None
    assert whole.timeline
    scene.reader(comments=3)  # GitHub counts one more than was delivered
    found = scene.held()
    assert found.comments is None
    assert found.reviews is not None
    assert found.answer(f"/repos/{STORED}/issues/{NUMBER}/comments", ()) is None
    scene.reader(comments=2, ci="failure")
    assert scene.held().head is None
    assert scene.held().answer(f"/repos/{STORED}/commits/{HEAD}/check-runs", ()) is None


LISTS = (f"issues/{NUMBER}/comments", f"pulls/{NUMBER}/reviews", f"issues/{NUMBER}/timeline")


def unproven(scene: Scene) -> bool:
    """Whether GitHub is asked for the three lists no other witness than the ledger proves; all or none of them."""
    found = scene.held()
    answers = [found.answer(f"/repos/{STORED}/{path}", ()) for path in LISTS]
    assert len({answer is None for answer in answers}) == 1
    return answers[0] is None


def test_a_pull_request_opened_before_the_webhook_is_asked_at_github(
    stored: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Scene(stored, monkeypatch, STATES["reviewed"], opened=False)
    assert unproven(scene)
    assert scene.held().answer(f"/repos/{STORED}/commits/{MERGE}/check-runs", (), MERGE) is None


LOST: dict[str, Callable[[Scene], object]] = {
    "a review, given up": lambda scene: gap(scene, "pull_request_review", closed_by="expired"),
    "a draft event, given up": lambda scene: gap(scene, "pull_request", closed_by="expired"),
    "a review an import replaced": lambda scene: gap(scene, "pull_request_review", closed_by="import"),
    "a review the route refused": lambda scene: gap(scene, "pull_request_review", closed_by="settled"),
    "a delivery without a name": lambda scene: gap(scene, None, closed_by="expired"),
    "a review of an unknown repository": lambda scene: gap(
        scene, "pull_request_review", closed_by="expired", repository=None
    ),
    "a pause beyond GitHub's list": lambda scene: scene.execute(
        "UPDATE hub.gh_hook_health SET unlisted_until = %s", checks.when(3)
    ),
    "a list compared only since later": lambda scene: scene.execute(
        "UPDATE hub.gh_hook_health SET first_floor = %s", checks.when(3)
    ),
    "a list without a first walk": lambda scene: scene.execute("UPDATE hub.gh_hook_health SET first_floor = NULL"),
}


@pytest.mark.parametrize("name", LOST)
def test_a_delivery_lost_since_the_opening_leaves_the_lists_to_github(
    stored: Desk, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    scene = Scene(stored, monkeypatch, STATES["reviewed"])
    assert not unproven(scene)
    LOST[name](scene)
    assert unproven(scene)
    # the reader counted the head's checks itself; only a lost delivery that may be of a check leaves them to GitHub
    assert (scene.held().head is None) is (name == "a delivery without a name")
    # and the merge commit's checks, which the reader does not count
    assert scene.held().merge_of(MERGE) is None


def test_what_was_lost_before_the_opening_or_is_of_no_fact_changes_nothing(
    stored: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Scene(stored, monkeypatch, STATES["reviewed"])
    gap(scene, "pull_request_review", closed_by="expired", minute=-1)
    gap(scene, "deployment", closed_by="expired")
    gap(scene, "pull_request_review", closed_by="settled", repository=checks.REPO_ID + 1)
    gap(scene, "pull_request_review", closed_by="stored")
    scene.execute("UPDATE hub.gh_hook_health SET unlisted_until = %s", checks.when(-1))
    assert not unproven(scene)


def own_hook_only(scene: Scene) -> None:
    """The route holds one hook since long before the pull request: an `owner` hook of the repository's owner."""
    scene.execute(
        "INSERT INTO hub.github_hook (id, owner, secret, created_at, created_by)"
        " VALUES (gen_random_uuid(), %s, decode(repeat('ab', 32), 'hex'), %s, gen_random_uuid())",
        STORED.partition("/")[0], checks.when(0) - timedelta(days=30),
    )  # fmt: skip


@pytest.mark.parametrize("event", mirrored.EVENTS)
def test_a_refusal_of_a_repository_github_names_as_another_one_is_no_loss(
    stored: Desk, monkeypatch: pytest.MonkeyPatch, event: str
) -> None:
    """The App's webhook also brings the deliveries of its other installations, which the route refuses; the only
    evidence that one is another repository's is the repository GitHub's list names."""
    scene = Scene(stored, monkeypatch, STATES["reviewed"])
    own_hook_only(scene)
    for reason in ("owner", "request"):
        gap(scene, event, closed_by="settled", reason=reason, repository=checks.REPO_ID + 1)
    assert not unproven(scene)
    assert scene.held().whole
    assert scene.held().merge_of(MERGE) is not None


@pytest.mark.parametrize("event", [*mirrored.EVENTS, None])
@pytest.mark.parametrize("repository", [checks.REPO_ID, None])
@pytest.mark.parametrize("reason", ["owner", "request"])
def test_a_refusal_that_may_be_of_the_repository_counts_whatever_hook_the_route_held(
    stored: Desk, monkeypatch: pytest.MonkeyPatch, event: str | None, repository: int | None, reason: str
) -> None:
    """Review 2 of #3406: the one hook, of the repository's own owner, shows who signed and not whose repository the
    delivery names - the route also refused an own review whose owner it could not read, `403` until 2026-12-27 and
    `400` since. So a refusal that names this repository or none leaves the lists to GitHub."""
    scene = Scene(stored, monkeypatch, STATES["reviewed"])
    own_hook_only(scene)
    assert not unproven(scene)
    gap(scene, event, closed_by="settled", reason=reason, repository=repository)
    assert unproven(scene)
    assert not scene.held().whole


@pytest.mark.parametrize("repository", [checks.REPO_ID, None])
def test_a_push_too_large_to_store_counts_until_the_reader_read_the_repository(
    stored: Desk, monkeypatch: pytest.MonkeyPatch, repository: int | None
) -> None:
    scene = Scene(stored, monkeypatch, STATES["reviewed"])
    pushed = scene.clock()
    minute = (pushed - checks.when(0)) / timedelta(minutes=1)
    gap(scene, "push", closed_by="settled", repository=repository, minute=minute)
    scene.clock.advance(mirrored.PROVEN_S + 1)
    scene.healthy()
    stored.reconciled(pushed + timedelta(seconds=mirrored.PROVEN_S))
    assert unproven(scene)
    stored.reconciled(pushed + timedelta(seconds=mirrored.PROVEN_S + 1))
    assert not unproven(scene)
    assert scene.held().whole


@pytest.mark.parametrize(
    ("event", "closed_by"), [("pull_request", "settled"), (None, "settled"), ("push", "expired"), ("push", "import")]
)
def test_only_a_push_refused_for_its_size_is_made_good_by_the_reader(
    stored: Desk, monkeypatch: pytest.MonkeyPatch, event: str | None, closed_by: str
) -> None:
    scene = Scene(stored, monkeypatch, STATES["reviewed"])
    gap(scene, "push", closed_by="settled")
    assert not unproven(scene)
    gap(scene, event, closed_by=closed_by)
    assert unproven(scene)


def test_a_loss_the_ledger_has_not_looked_for_yet_leaves_the_lists_to_github(
    stored: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Scene(stored, monkeypatch, STATES["reviewed"])
    scene.healthy(ahead=mirrored.PROVEN_S - 1)
    assert unproven(scene)
    scene.execute("UPDATE hub.gh_hook_health SET compared_through = NULL")
    assert unproven(scene)
    scene.healthy()
    assert not unproven(scene)


def test_a_lost_change_request_and_a_lost_hold_still_reach_the_facts(
    stored: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GitHub knows a review that requests changes and a draft hold whose deliveries were given up."""
    lost = State(
        reviews=listed([(2, PERSON, "CHANGES_REQUESTED", HEAD)]),
        drafts=[("converted_to_draft", PERSON, 2), ("ready_for_review", PERSON, 3)],
    )
    scene = Scene(stored, monkeypatch, State())
    scene.state = lost
    gap(scene, "pull_request_review", closed_by="expired")
    gap(scene, "pull_request", closed_by="import")
    (asked, _, _), (told, _, _) = scene.built(None), scene.built(scene.held())
    assert json.dumps(told.facts, sort_keys=True) == json.dumps(asked.facts, sort_keys=True)
    assert told.facts != scene_facts(scene)


def scene_facts(scene: Scene) -> Any:
    """The facts of the pull request without what was lost."""
    scene.state = State()
    return scene.built(None)[0].facts


# (what the mirror got, what GitHub has, the fact `checks` GitHub gives): one delivery between the two was lost
FLOWS = {
    "a newer run that failed to start": (
        State(runs=GREEN, flows=[DONE]),
        State(runs=GREEN, flows=[flow(1, "completed", 5, conclusion="startup_failure", suite=502, run_id=902), DONE]),
        "failure",
    ),
    "the end of a green run": (
        State(runs=GREEN, flows=[flow(1, "in_progress", 2, suite=500)]),
        State(runs=GREEN, flows=[DONE]),
        "success",
    ),
}


@pytest.mark.parametrize("closed_by", ["expired", "import", "settled", None])
@pytest.mark.parametrize("name", FLOWS)
def test_a_lost_workflow_run_still_reaches_the_facts(
    stored: Desk, monkeypatch: pytest.MonkeyPatch, name: str, closed_by: str | None
) -> None:
    """The reader's counts of the head are the same with and without the run, so only the ledger shows the loss; without
    a loss (None) the mirror answers."""
    before, after, state = FLOWS[name]
    scene = Scene(stored, monkeypatch, before)
    scene.state = after
    if closed_by is None:
        stored.deliver(("workflow_run", after.flows[0]))
    else:
        gap(scene, "workflow_run", closed_by=closed_by)
    held = scene.held()
    assert held.whole is (closed_by is None)
    # rows that let the head pass are GitHub's to confirm where a delivery of its checks was lost
    assert (held.head is None) is (closed_by is not None)
    (asked, _, _), (told, counted, _) = scene.built(None), scene.built(held)
    assert json.dumps(told.facts, sort_keys=True) == json.dumps(asked.facts, sort_keys=True)
    assert told.facts["checks"] == state
    assert (f"/repos/{REPO}/actions/runs" in counted) is (closed_by is not None)


def test_a_check_that_runs_again_is_not_read_as_its_old_green_result(
    stored: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second attempt began and its check runs are not delivered yet: the workflow run alone keeps the head from
    being green, as with GitHub's own answers."""
    scene = Scene(stored, monkeypatch, State())
    assert scene.built(scene.held())[0].facts["checks"] == "success"
    again = flow(2, "in_progress", 5, suite=500)
    stored.deliver(("workflow_run", again))
    scene.state = State(flows=[again])
    held = scene.held()
    assert held.whole
    asked, told = scene.built(None)[0].facts, scene.built(held)[0].facts
    assert json.dumps(told, sort_keys=True) == json.dumps(asked, sort_keys=True)
    assert told["checks"] == "failure"


@pytest.mark.parametrize("event", ["check_run", "status", "workflow_run"])
def test_a_check_the_ledger_has_not_reached_leaves_the_workflow_runs_to_github(
    stored: Desk, monkeypatch: pytest.MonkeyPatch, event: str
) -> None:
    scene = Scene(stored, monkeypatch, State())
    scene.clock.advance(100)
    news = {"check_run": GREEN[0], "status": checks.status(9, "success", 6), "workflow_run": DONE}
    # another run of the same name, a context the counts then hold, another workflow run
    sent = json.loads(json.dumps(news[event]))
    if event != "status":
        sent[event]["id"] = 950
    stored.deliver((event, sent))
    if event == "status":
        scene.reader(ci_counts='{"success": 2}')
    stored.reconciled(scene.clock())
    scene.healthy(ahead=0)
    found, path = scene.held(), f"/repos/{STORED}/actions/runs"
    assert found.head is not None
    assert found.timeline  # nothing of the pull request itself changed
    assert not found.whole
    assert found.answer(path, (("head_sha", HEAD),)) is None
    scene.healthy()
    assert scene.held().whole
    assert scene.held().answer(path, (("head_sha", HEAD),)) is not None


# a delivery that no check of a commit without checks counts
BARELY = {
    "a status that does not count": ("status", checks.status(9, "pending", 2, context=derive.LIGHT_STATUS), "sha"),
    **{
        f"a run {name}": ("workflow_run", flow(1, action, 4, conclusion=conclusion, suite=500), "head_sha")
        for name, (action, conclusion) in ALONE.items()
    },
}


@pytest.mark.parametrize("name", BARELY)
def test_a_commit_with_anything_stored_is_never_read_as_one_without_checks(
    stored: Desk, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """GitHub lists what no count of the hub holds, and `ci.head_checks` calls such a commit `not_held`."""
    event, payload, key = BARELY[name]
    scene = Scene(stored, monkeypatch, State(runs=[], flows=[]))
    before = scene.held()
    assert before.whole
    merged = unchanged.merged_of(before, MERGE)
    assert merged is not None
    stored.deliver((event, payload))
    scene.healthy()
    after = scene.held()
    assert after.head is None
    assert not after.whole
    assert after.digest != before.digest
    assert after.merge_of(MERGE) is not None  # the other commit still has nothing
    of_merge = json.loads(json.dumps(payload))
    (of_merge if event == "status" else of_merge[event]).update({key: MERGE, "id": 991})
    stored.deliver((event, of_merge))
    scene.healthy()
    assert scene.held().merge_of(MERGE) is None
    assert unchanged.merged_of(scene.held(), MERGE) != merged


def test_every_news_of_a_commit_the_mirror_cannot_say_changes_the_digest(
    stored: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Scene(stored, monkeypatch, STATES["head-with-a-run-alone-queued"])
    first = scene.held().digest
    assert scene.held().digest == first
    scene.clock.advance(1)
    stored.deliver(("workflow_run", flow(1, "completed", 5, conclusion="startup_failure", suite=500)))
    assert scene.held().digest != first


@pytest.mark.parametrize("event", ["check_run", "status", "workflow_run"])
def test_a_check_of_the_merge_commit_the_ledger_has_not_reached_is_github_s(
    stored: Desk, monkeypatch: pytest.MonkeyPatch, event: str
) -> None:
    news = {
        "check_run": checks.run(9, "completed", 4, conclusion="success", sha=MERGE),
        "status": {**checks.status(9, "success", 4), "sha": MERGE},
        "workflow_run": flow(1, "completed", 4, conclusion="success", suite=500, run_id=990, sha=MERGE),
    }
    green = checks.run(8, "completed", 4, conclusion="success", name="other", sha=MERGE)
    scene = Scene(stored, monkeypatch, State(merged=[green]))
    scene.clock.advance(100)
    stored.deliver((event, news[event]))
    stored.reconciled(scene.clock())
    scene.healthy(ahead=0)
    assert scene.held().timeline  # nothing of the pull request itself changed
    assert scene.held().merge_of(MERGE) is None
    scene.healthy()
    assert scene.held().merge_of(MERGE) is not None


HEAD_LISTS: tuple[tuple[str, Any], ...] = (
    (f"commits/{HEAD}/check-runs", ()),
    (f"commits/{HEAD}/status", (("per_page", "100"),)),
    (f"commits/{HEAD}/statuses", ()),
    ("actions/runs", (("head_sha", HEAD),)),
)


def told(scene: Scene) -> list[bool]:
    """Which of the lists of the head's checks the mirror answers."""
    found = scene.held()
    return [found.answer(f"/repos/{STORED}/{path}", query) is not None for path, query in HEAD_LISTS]


# (the state, which lists the mirror still answers where the ledger proves nothing of the head's checks)
ABSENT = {
    "no check at all": (State(runs=[], flows=[]), [False] * 4),
    # without the entry or a shown run nothing says whether one was lost, and a rule asks for it (ADR-3794)
    "no status": (State(), [False] * 4),
    "no entry of the light checks": (STATES["statuses"], [False] * 4),
    # an empty list of statuses may be one whose red status was lost (ADR-2939 point 5)
    "the entry of the light checks and no status": (State(runs=[*GREEN, ENTRY]), [True, False, False, False]),
    "the entry of the light checks": (
        State(runs=[*GREEN, ENTRY], statuses=[checks.status(1, "success", 1)]),
        [True, True, True, False],
    ),
    # the hub's own statuses are no other word of the list: another one may be lost beside them
    "the entry of the light checks and a status of the hub": (
        State(runs=[*GREEN, ENTRY], statuses=[checks.status(1, "success", 1, context=derive.HUB_STATUS)]),
        [True, False, False, False],
    ),
    "the entry as a status, from before ADR-3794": (STATES["light-status"], [True, False, False, False]),
    "a shown run": (STATES["shown"], [True, False, False, False]),
    "no check run": (State(runs=[], flows=[], statuses=[checks.status(1, "success", 1)]), [False] * 4),
    "only a shown run": (
        State(runs=[SHOWN], flows=[], statuses=[checks.status(1, "success", 1)]),
        [False, True, True, False],
    ),
}


@pytest.mark.parametrize("name", ABSENT)
def test_what_a_head_lacks_is_an_answer_only_where_the_ledger_proves_it(
    stored: Desk, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """The reader's row of a head just pushed comes from deliveries as well, so it shows no lost one."""
    state, unproven_lists = ABSENT[name]
    scene = Scene(stored, monkeypatch, state)
    assert told(scene) == [True] * 4
    scene.healthy(ahead=mirrored.PROVEN_S - 1)
    assert told(scene) == unproven_lists
    scene.healthy()
    # a branch pushed and checked before its pull request was opened
    gap(scene, "workflow_run", closed_by="expired", minute=-60)
    assert told(scene) == [False] * 4
    assert scene.held().timeline  # nothing of the pull request itself was lost


def test_a_lost_entry_of_the_light_checks_still_reaches_the_rule_that_asks_for_it(
    stored: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: the mirror answered the check runs without the entry, so GitHub's word `unstable`, which came from
    the entry alone, held a green head."""
    scene = Scene(stored, monkeypatch, State(runs=GREEN))
    gap(scene, "check_run", closed_by="expired")
    held = scene.held()
    for query in ((), (("filter", "all"),)):
        assert held.answer(f"/repos/{STORED}/commits/{HEAD}/check-runs", query) is None


def test_a_lost_red_status_is_never_read_as_no_status(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The entry of the light checks proves no status: its delivery is another event."""
    scene = Scene(stored, monkeypatch, State(runs=[*GREEN, ENTRY]))
    scene.healthy(ahead=mirrored.PROVEN_S - 1)
    assert told(scene) == [True, False, False, False]
    gap(scene, "status", closed_by="expired")
    assert told(scene) == [False] * 4


def test_the_checks_of_a_head_are_proven_from_before_its_pull_request(
    stored: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Scene(stored, monkeypatch, State())
    early = checks.when(0) - timedelta(seconds=mirrored.BEFORE_S)
    gap(scene, "workflow_run", closed_by="expired", minute=-mirrored.BEFORE_S // 60 - 1)
    gap(scene, "pull_request_review", closed_by="expired", minute=-1)  # tells of no commit
    assert scene.held().whole
    scene.execute("UPDATE hub.gh_hook_health SET first_floor = %s", early + timedelta(minutes=1))
    assert scene.held().timeline
    assert not scene.held().whole


# (what the hub's own rows know of the merge commit's check, whether the mirror's rows stand)
KNOWN = {
    "the same": (1, "completed", "success", True),
    "running again": (1, "in_progress", None, False),
    "a newer run": (2, "queued", None, False),
    "an older run": (0, "completed", "failure", True),
    "another result": (1, "completed", "failure", False),
}


@pytest.mark.parametrize("name", KNOWN)
@pytest.mark.parametrize("kind", ["check_run", "status"])
def test_a_merge_commit_s_check_the_hub_knows_otherwise_is_asked_at_github(
    stored: Desk, monkeypatch: pytest.MonkeyPatch, name: str, kind: str
) -> None:
    more, state, conclusion, stands = KNOWN[name]
    if kind == "status":
        held = State(merged=[], statuses=[])
        scene = Scene(stored, monkeypatch, held)
        stored.deliver(("status", {**checks.status(8, "pending", 1, context="x"), "sha": MERGE}))
        stored.deliver(("status", {**checks.status(9, "success", 2, context="lint"), "sha": MERGE}))
        scene.healthy()
    else:
        green = checks.run(9, "completed", 4, conclusion="success", name="lint", sha=MERGE)
        scene = Scene(stored, monkeypatch, State(merged=[green]))
    assert scene.held().merge_of(MERGE) is not None
    scene.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
        " github_id, read_at) VALUES (gen_random_uuid(), %s, %s, %s, %s, '', 'lint', %s, %s, %s, %s)",
        stored.desk.org, str(stored.repo), MERGE, kind, state, conclusion, 8 + more, scene.clock(),
    )  # fmt: skip
    assert (scene.held().merge_of(MERGE) is not None) is stands


def test_only_the_reads_of_the_pull_request_are_answered(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    found = Scene(stored, monkeypatch, State()).held()
    runs = f"/repos/{STORED}/commits/{MERGE}/check-runs"
    assert found.answer(runs, (), MERGE) == []
    for path, query, merge in (
        ("/repos/dfxswiss/other/issues/7/comments", (), None),
        (f"/repos/{STORED}/issues/8/comments", (), None),
        (f"/repos/{STORED}/issues/{NUMBER}/comments", (("since", "x"),), None),
        (runs, (), None),
        (runs, (), "e" * 40),
    ):
        assert found.answer(path, query, merge) is None


def test_a_merge_commit_the_mirror_is_unsure_of_is_asked_at_github(
    stored: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    # a run of GitHub Actions whose workflow run is not held
    unknown = failed("integration", 9, sha=MERGE, suite=777, app=(15368, ci.ACTIONS_SLUG))
    found = Scene(stored, monkeypatch, State(merged=[unknown])).held()
    assert found.merge_of(MERGE) is None


WHO: dict[str, tuple[dict[str, Any], dict[str, Any] | None]] = {
    "another App": ({"id": 778, "slug": "other-ci"}, None),
    "a workflow": ({"id": checks.ACTIONS[0], "slug": checks.ACTIONS[1]}, None),
    "a slug of the hub's without an ID": ({"slug": "dfx-agent"}, None),
    "a slug of the hub's in another App's suite": ({"slug": "dfx-agent"}, {"id": 777, "slug": "other-ci"}),
    "the hub's ID in a suite of another slug": ({"id": 6080269}, {"id": 6080269, "slug": "other-ci"}),
}
"""Who posted the older run: the App it names, and the App its suite names."""


@pytest.mark.parametrize("conclusion", ["failure", None])
@pytest.mark.parametrize("where", [(HEAD, True), (HEAD, False), (MERGE, True), (MERGE, False)])
@pytest.mark.parametrize("who", WHO)
def test_a_failed_or_unfinished_run_reaches_the_facts_whoever_posted_it_and_whatever_passed_later(
    stored: Desk, monkeypatch: pytest.MonkeyPatch, who: str, where: tuple[str, bool], conclusion: str | None
) -> None:
    """The mirror's state is the reader's rollup, in which a newer pass of any App hides the run; the build judges the
    rows (`ghmirror.ci`, "The state is a witness"). Two of the cases are Review 2 of #4451 at `7c909cd1`: GitHub's own
    list reads those runs as displays of the hub, so a build sent there would lose the failure. Since Review 2 of #4535
    the mirror counts a run whose App contradicts itself beside the newer pass; the reader does not see that, so at the
    head GitHub is asked and the rows are judged beside its list."""
    sha, newer = where  # the commit, and whether another App's newer run of the name passed
    status = "in_progress" if conclusion is None else "completed"
    older = checks.run(8, status, 4, conclusion=conclusion, name="integration", sha=sha, suite=700)
    app, of = WHO[who]
    older["check_run"]["app"] = app
    older["check_run"]["check_suite"] |= {} if of is None else {"app": of}
    passed = checks.run(9, "completed", 4, conclusion="success", name="integration", sha=sha, suite=701)
    runs = [older, passed] if newer else [older]
    flows = [flow(1, "completed", 4, conclusion="success", suite=700, run_id=990, sha=sha, path=OTHER_FLOW)]
    flows = flows if who == "a workflow" else []
    state = State(runs=[*GREEN, *runs], flows=[DONE, *flows]) if sha == HEAD else State(merged=runs, merged_flows=flows)
    scene = Scene(stored, monkeypatch, state)
    with stored.desk.hub.pool.connection() as connection:
        found = ci.head_checks(connection, checks.REPO_ID, STORED.partition("/")[0], sha, scene.clock(), enabled=True)
    apart = newer and who not in {"another App", "a workflow"}
    assert found.state == ("success" if newer and not apart else "failure" if conclusion else "pending")
    if sha == HEAD:  # the reader's rollup is the same one, but knows no App
        read = ("success", {"success": 2}) if apart else (found.state, found.counts)
        scene.reader(ci=read[0], ci_counts=json.dumps(read[1]))
    built, counted, _requests = scene.built(scene.held())
    assert (f"/repos/{REPO}/commits/{sha}/check-runs" in counted) is (apart and sha == HEAD)
    assert built.facts["checks"] != "success"
    assert conclusion is None or built.facts["checks"] == "failure"
    assert built.facts["red_checks"] is (conclusion is not None)


@pytest.mark.parametrize("last_first", [False, True], ids=["in order", "the newer one first"])
def test_a_pass_whose_app_contradicts_itself_makes_the_build_ask_github_and_keep_the_failure(
    stored: Desk, monkeypatch: pytest.MonkeyPatch, last_first: bool
) -> None:
    """Review 2 of #4535 through a whole build: another App's build 40 failed and build 41 passed with the hub's ID
    beside another slug. Red before: the mirror called the head `success` as the reader does, and nothing asked."""
    vendor = failed("build", 40, suite=501, app=(778, "vendor"))
    doubted = checks.run(41, "completed", 4, conclusion="success", name="build", suite=502, app=(6080269, "other-ci"))
    runs = [doubted, vendor] if last_first else [vendor, doubted]
    scene = Scene(stored, monkeypatch, State(runs=[*GREEN, *runs]))
    scene.reader(ci="success", ci_counts=json.dumps({"success": 2}))  # by name alone
    held = scene.held()
    assert (held.head, held.whole) == (None, False)
    assert held.doubted is not None
    assert (held.doubted.checks.state, held.doubted.checks.counts) == ("failure", {"failure": 1, "success": 2})
    built, counted, _requests = scene.built(held)
    assert f"/repos/{REPO}/commits/{HEAD}/check-runs" in counted
    assert (built.facts["checks"], built.facts["red_checks"]) == ("failure", True)
    # once the reader's counts are these too, the rows answer again
    scene.reader(ci="failure", ci_counts=json.dumps({"failure": 1, "success": 2}))
    built, counted, _requests = scene.built(scene.held())
    assert f"/repos/{REPO}/commits/{HEAD}/check-runs" not in counted
    assert built.facts["checks"] == "failure"


CANCELLER = ".github/workflows/ci-cancel.yml"


def cancelled(conclusion: str = "skipped", minute: int = 1) -> dict[str, Any]:
    """The check run the canceller leaves on every head of a branch, in a check suite of its own."""
    name = "cancel older runs / cancel / nothing to run"
    return checks.run(30, "completed", minute, conclusion=conclusion, name=name, suite=730, app=checks.ACTIONS)


CANCELLED = flow(1, "completed", 1, conclusion="success", suite=730, run_id=930, path=CANCELLER)
HIDDEN = checks.run(21, "completed", 4, conclusion="failure", name="integration", suite=700, app=(778, "other-ci"))
"""A failed run of another App, which `PASSED` of the same name hides in the reader's state."""
PASSED = checks.run(22, "completed", 4, conclusion="success", name="integration", suite=701)


def ordinary(*runs: dict[str, Any], **more: Any) -> State:
    """A head as it looks in this repository: green, with the entry of the light checks, a display of the hub and the
    skipped run of the canceller, whose workflow the lifecycle ignores."""
    shown = [*more.pop("displays", [ENTRY, SHOWN]), more.pop("canceller", cancelled())]
    return State(runs=[*GREEN, *runs, *shown], flows=[DONE, CANCELLED], ignored=(CANCELLER,), **more)


GIVEN_UP: dict[str, dict[str, Any]] = {
    "expired": {"closed_by": "expired"},
    "replaced by an import": {"closed_by": "import"},
    "refused": {"closed_by": "settled", "reason": "request"},
    "of no named event": {"closed_by": "expired", "event": None},
    "of no named repository": {"closed_by": "expired", "repository": None},
    "older than every row": {"closed_by": "expired", "minute": -60},
}


def hidden(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> Scene:
    """An ordinary head whose failed run was never delivered; GitHub lists it."""
    scene = Scene(stored, monkeypatch, ordinary(PASSED))
    scene.state = ordinary(HIDDEN, PASSED)
    return scene


@pytest.mark.parametrize("name", GIVEN_UP)
def test_a_lost_failed_run_a_newer_pass_hides_still_reaches_the_facts(
    stored: Desk, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Review 1 of #4451 at `05dd3cab`: the reader's state and counts are the mirror's with and without the lost run,
    so only the ledger shows that the rows lack it. At `727f7a1d`: the canceller's skipped run changes nothing."""
    scene = hidden(stored, monkeypatch)
    assert scene.built(scene.held())[0].facts["checks"] == "success"
    gap(scene, **{"event": "check_run", **GIVEN_UP[name]})
    held = scene.held()
    assert held.head is None
    assert not held.whole
    (asked, _, _), (told_, _, _) = scene.built(None), scene.built(held)
    assert (told_.facts["checks"], told_.facts["red_checks"]) == ("failure", True)
    assert json.dumps(told_.facts, sort_keys=True) == json.dumps(asked.facts, sort_keys=True)


@pytest.mark.parametrize("repository", [checks.REPO_ID, None])
def test_a_lost_failed_run_refused_later_for_its_owner_still_reaches_the_facts(
    stored: Desk, monkeypatch: pytest.MonkeyPatch, repository: int | None
) -> None:
    """The failed run's delivery is lost, and a later try is refused for its owner (`403`), as after a change of the
    secret or while the installation is not bound. The gap names the repository of the pull request, which the mirror
    holds, or none. The refusal settles nothing: GitHub is asked for the head's checks and the facts name the failure.
    Red before 2027-01-01: the gap took the reason `owner`, no reader of losses counted it, and the facts said
    `success` from the rows of the newer pass."""
    scene = hidden(stored, monkeypatch)
    gap(scene, "check_run", repository=repository)
    pool, now = scene.stored.desk.hub.pool, scene.clock()
    [[delivery, sent]] = scene.stored.desk.rows("SELECT delivery_id, delivered_at FROM hub.gh_delivery_gap")
    later = sent + timedelta(minutes=1)
    again = listing.Attempt(2, delivery, later, True, 403, "check_run", None, None, repository)
    with pool.connection() as connection:
        settled = ledger_store.settle_listed(connection, HOOK, [again], now)
        ledger_store.count_open(connection, HOOK, (), [was for was, _ in settled], now)
    assert settled == [("failed", "expired")]
    held = scene.held()
    assert held.head is None
    assert not held.whole
    (asked, _, _), (told_, _, _) = scene.built(None), scene.built(held)
    assert (told_.facts["checks"], told_.facts["red_checks"]) == ("failure", True)
    assert json.dumps(told_.facts, sort_keys=True) == json.dumps(asked.facts, sort_keys=True)


@pytest.mark.parametrize("ahead", [mirrored.PROVEN_S - 1, mirrored.PROVEN_S])
def test_a_loss_on_a_branch_checked_long_before_its_opening_reaches_the_facts(
    stored: Desk, monkeypatch: pytest.MonkeyPatch, ahead: float
) -> None:
    """Review 1 of #4451 at `727f7a1d`: from `PROVEN_S` on the ledger proves what the head does not have, but only from
    `BEFORE_S` before the opening; the loss counts from the oldest row on all the same."""
    early = -5 * 24 * 60
    old = {**HIDDEN, "check_run": {**HIDDEN["check_run"], "started_at": at(early - 1), "completed_at": at(early)}}
    first = checks.run(20, "completed", early, conclusion="success", name="test", suite=701)
    scene = Scene(stored, monkeypatch, ordinary(first, PASSED, canceller=cancelled(minute=early)))
    scene.state = ordinary(first, old, PASSED, canceller=cancelled(minute=early))
    scene.healthy(ahead=ahead)
    assert scene.held().head is not None
    gap(scene, "check_run", closed_by="expired", minute=early)
    held = scene.held()
    assert held.head is None
    assert not held.whole
    assert held.timeline is (ahead == mirrored.PROVEN_S)
    facts = scene.built(held)[0].facts
    assert (facts["checks"], facts["red_checks"]) == ("failure", True)


def test_a_loss_as_old_as_a_status_a_newer_one_replaced_reaches_the_facts(
    stored: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The security finding of the reviews of #4451: the only early row of the head is a status replaced at the opening.
    Red before: the loss was looked for from the oldest row that still counts, so it lay before the bound."""
    early = -5 * 24 * 60
    old = {**HIDDEN, "check_run": {**HIDDEN["check_run"], "started_at": at(early - 1), "completed_at": at(early)}}
    statuses = [checks.status(1, "pending", early, context="other"), checks.status(2, "success", 0, context="other")]
    scene = Scene(stored, monkeypatch, ordinary(PASSED, statuses=statuses))
    scene.state = ordinary(old, PASSED, statuses=statuses)
    assert scene.built(scene.held())[0].facts["checks"] == "success"
    gap(scene, "check_run", closed_by="expired", minute=early)
    held = scene.held()
    assert (held.head, held.doubted is None) == (None, False)
    facts = scene.built(held)[0].facts
    assert (facts["checks"], facts["red_checks"]) == ("failure", True)


def test_a_loss_as_old_as_the_first_attempt_of_a_workflow_run_reaches_the_facts(
    stored: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The security finding of the reviews of #4477: the only early row of the head is the first attempt of a workflow
    run, and the second one names no time of its creation. Red before: the loss was looked for from the newest attempt
    alone, so it lay before the bound."""
    early = -5 * 24 * 60
    old = {**HIDDEN, "check_run": {**HIDDEN["check_run"], "started_at": at(early - 1), "completed_at": at(early)}}

    def attempt(number: int, minute: int, created: str | None) -> dict[str, Any]:
        found = flow(number, "completed", minute, conclusion="success", suite=500)
        return {**found, "workflow_run": {**found["workflow_run"], "created_at": created}}

    sent = [attempt(1, early, at(early)), attempt(2, 4, None), CANCELLED]
    scene = Scene(stored, monkeypatch, replace(ordinary(PASSED), flows=sent))
    scene.state = ordinary(old, PASSED)
    assert scene.built(scene.held())[0].facts["checks"] == "success"
    gap(scene, "check_run", closed_by="expired", minute=early)
    held = scene.held()
    assert (held.head, held.doubted is None) == (None, False)
    facts = scene.built(held)[0].facts
    assert (facts["checks"], facts["red_checks"]) == ("failure", True)


AFTER_A_LOSS = {
    "before the opening, proven": (mirrored.PROVEN_S, -60, 5),
    "since the opening, proven": (mirrored.PROVEN_S, 3, 11),
    "not proven": (mirrored.PROVEN_S - 1, 3, 2),
}
"""How far the ledger looked, the minute of the loss, and how many requests more than before the loss a build of an
ordinary head costs."""


@pytest.mark.parametrize("name", AFTER_A_LOSS)
def test_the_requests_of_a_build_after_a_loss(stored: Desk, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """The figures of `docs/platform/github-request-inventory/hub.md` note 7: a head whose workflow runs the ledger
    proved is asked for them too, one it did not prove asked for them before the loss already. A loss since the opening
    also takes the proof of the lists of the pull request and of its merge commit (`_broken`), as before #4451."""
    ahead, minute, more = AFTER_A_LOSS[name]
    scene = Scene(stored, monkeypatch, ordinary(PASSED))
    scene.healthy(ahead=ahead)
    before = scene.built(scene.held())[1]
    gap(scene, "check_run", closed_by="expired", minute=minute)
    after = scene.built(scene.held())[1]
    print("requests after a loss", name, len(before), len(after), sorted(set(after) - set(before)))
    assert len(after) - len(before) == more


def test_a_loss_counts_from_the_ledger_s_look_and_costs_an_ordinary_head_nothing(
    stored: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The older gap that stays (`mirrored`, "Check runs and statuses of the head"): the ledger proves a commit only
    `PROVEN_S` after its newest delivery, so the build of a head whose checks just ended would always ask GitHub."""
    scene = hidden(stored, monkeypatch)
    scene.healthy(ahead=mirrored.PROVEN_S - 1)
    held = scene.held()
    assert held.answer(f"/repos/{STORED}/commits/{HEAD}/check-runs", ()) is not None
    assert scene.built(held)[0].facts["checks"] == "success"
    gap(scene, "check_run")  # the ledger found it: nothing of the pull request is proven while it is open
    assert scene.load() is None
    scene.execute("UPDATE hub.gh_delivery_gap SET closed_at = now(), closed_by = 'expired'")
    scene.execute("UPDATE hub.gh_hook_health SET open_failed = 0")
    held = scene.held()
    assert held.head is None
    assert scene.built(held)[0].facts["checks"] == "failure"


# what another repository lost, or what tells of no check
NO_LOSS: dict[str, dict[str, Any]] = {
    "stored later": {"event": "check_run", "closed_by": "stored"},
    "of another repository": {"event": "check_run", "closed_by": "expired", "repository": checks.REPO_ID + 1},
    "a review": {"event": "pull_request_review", "closed_by": "expired"},
    "a push too large": {"event": "push", "closed_by": "settled"},
    "long before": {"event": "check_run", "closed_by": "expired", "minute": -mirrored.BEFORE_S // 60 - 1},
}


@pytest.mark.parametrize("name", NO_LOSS)
def test_a_loss_of_no_check_of_the_head_leaves_its_runs_to_the_mirror(
    stored: Desk, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    scene = Scene(stored, monkeypatch, ordinary(PASSED))
    scene.healthy(ahead=mirrored.PROVEN_S - 1)
    gap(scene, **NO_LOSS[name])
    held = scene.held()
    assert held.head is not None
    assert held.doubted is None


# (the App the held run names, its conclusion): GitHub's own list reads a run without an ID as a display of the hub
HELD_BACK = [
    ((778, "other-ci"), "failure"),
    ((778, "other-ci"), None),
    ((778, "other-ci"), "neutral"),  # the state counts it as good, the merge does not
    ((778, "other-ci"), "skipped"),
    ((None, "dfx-agent"), "failure"),
    ((None, "dfx-agent"), None),
    ((None, "dfx-agent"), "neutral"),
]


@pytest.mark.parametrize("listed_too", [True, False])
@pytest.mark.parametrize(("app", "conclusion"), HELD_BACK)
def test_a_loss_never_drops_a_row_that_holds_the_head(
    stored: Desk, monkeypatch: pytest.MonkeyPatch, app: tuple[int | None, str], conclusion: str | None, listed_too: bool
) -> None:
    """GitHub's lists are read by other rules (Review 2 of #4451 at `7c909cd1`) and may name a row no more, so the
    build judges the rows beside them (`hubfacts.check_lists`)."""
    action = "completed" if conclusion else "in_progress"
    older = checks.run(21, action, 4, conclusion=conclusion, name="integration", suite=700)
    older["check_run"]["app"] = {"slug": app[1], **({} if app[0] is None else {"id": app[0]})}
    scene = Scene(stored, monkeypatch, ordinary(older, PASSED))
    with stored.desk.hub.pool.connection() as connection:
        found = ci.head_checks(connection, checks.REPO_ID, STORED.partition("/")[0], HEAD, scene.clock(), enabled=True)
    # the hand-off keeps a run whose suite names another App beside the newer pass, so the reader counts it as well
    scene.reader(ci=found.state, ci_counts=json.dumps(found.counts))
    held = scene.held()
    assert held.head is not None
    before = scene.built(held)[0].facts
    assert before["checks"] != "success"
    gap(scene, "check_run", closed_by="expired")
    if not listed_too:
        scene.state = ordinary(PASSED)
    held = scene.held()
    assert held.head is None
    after = scene.built(held)[0].facts
    assert (after["checks"], after["red_checks"]) == (before["checks"], before["red_checks"])


def test_a_loss_never_drops_a_status_that_holds_the_head(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    red = checks.status(1, "failure", 1, context="other")
    scene = Scene(stored, monkeypatch, ordinary(statuses=[red]))
    gap(scene, "check_run", closed_by="expired")
    scene.state = ordinary()
    built = scene.built(scene.held())[0].facts
    assert (built["checks"], built["red_checks"]) == ("failure", True)


@pytest.mark.parametrize("conclusion", ["skipped", "failure"])
def test_a_run_of_an_ignored_workflow_holds_no_head_after_a_loss(
    stored: Desk, monkeypatch: pytest.MonkeyPatch, conclusion: str
) -> None:
    """The build leaves it out of the rows and of GitHub's lists by the same configuration, whatever it concluded."""
    scene = Scene(stored, monkeypatch, ordinary(PASSED, canceller=cancelled(conclusion)))
    before = scene.built(scene.held())[0].facts
    gap(scene, "check_run", closed_by="expired")
    after = scene.built(scene.held())[0].facts
    assert before["checks"] == after["checks"] == "success"


def test_a_two_attempts_row_stays_github_s_to_tell_after_a_loss(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two runs of one name in one suite are two attempts, of which the rows never answered: GitHub names the latest."""
    first = checks.run(21, "completed", 3, conclusion="failure", name="integration", suite=701)
    scene = Scene(stored, monkeypatch, ordinary(first, PASSED))
    scene.reader(ci="success", ci_counts='{"success": 2, "skipped": 1}')
    gap(scene, "check_run", closed_by="expired")
    scene.state = ordinary(PASSED)  # GitHub's list of the latest runs
    assert scene.built(scene.held())[0].facts["checks"] == "success"


def test_a_list_is_read_in_pages_and_never_past_a_change_or_the_bound(
    stored: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    comments = [{**HUMAN, "id": 70 + number} for number in range(3)]
    scene = Scene(stored, monkeypatch, State(comments=comments))
    monkeypatch.setattr(sessionread, "PAGE", 1)
    path = f"/repos/{STORED}/issues/{NUMBER}/comments"
    first = scene.held()
    assert [item["id"] for item in first.answer(path, ())] == [70, 71, 72]
    late = scene.held()
    monkeypatch.setattr(mirrored, "PAGES_MAX", 2)
    assert scene.held().answer(path, ()) is None
    issue = {"number": NUMBER, "state": "open", "pull_request": {"url": "https://example.invalid"}}
    more = {"action": "created", "issue": issue, "comment": {**HUMAN, "id": 90}}
    stored.deliver(("issue_comment", more))
    assert late.answer(path, ()) is None
    assert len(first.answer(path, ())) == 3  # read once for the build


def test_draft_events_of_one_second_are_github_s_to_order(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    scene = Scene(stored, monkeypatch, STATES["released"])
    path = f"/repos/{STORED}/issues/{NUMBER}/timeline"
    assert [item["event"] for item in scene.held().answer(path, ())] == ["convert_to_draft", "ready_for_review"]
    same = replace(STATES["released"], drafts=[("converted_to_draft", PERSON, 4), ("ready_for_review", PERSON, 4)])
    stored.deliver(*same.deliveries()[1:3])
    assert scene.held().answer(path, ()) is None  # which of the two came first no delivery says
    assert scene.held().answer(path, ()) is None


def test_too_many_draft_events_are_github_s_to_tell(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    scene = Scene(stored, monkeypatch, STATES["released"])
    monkeypatch.setattr(mirrored, "DRAFTS_MAX", 1)
    assert scene.held().answer(f"/repos/{STORED}/issues/{NUMBER}/timeline", ()) is None


def test_the_digest_follows_what_a_rule_reads(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    runs = [checks.run(1, "queued", 2)]
    scene = Scene(stored, monkeypatch, State(runs=runs, flows=[flow(1, "requested", 2, suite=500)]))
    first = scene.held().digest
    assert scene.held().digest == first
    stored.deliver(("check_run", checks.run(1, "in_progress", 3)))
    assert scene.held().digest == first  # no rule tells a queued run from a running one
    stored.deliver(("check_run", checks.run(1, "completed", 4, conclusion="success")))
    scene.reader(ci="success", ci_counts=json.dumps({"success": 1}))
    assert scene.held().digest != first


# --------------------------------------------------------------------------------------------- the build around it


def waiting(scene: Scene) -> int:
    """A delivery of the repository that is stored and not projected; its number."""
    with scene.stored.desk.hub.pool.connection() as connection, connection.transaction():
        return arrived(connection, Sent("push", {"ref": "refs/heads/x", **OWNER}), scene.clock())


def mirror_of(scene: Scene) -> Any:
    pull = SimpleNamespace(repo_id=scene.stored.repo, number=NUMBER)
    job = hubfacts._Job(pull, scene.stored.desk.org, False, (), scene.clock())  # type: ignore[arg-type]
    return asyncio.run(hubfacts._mirror(scene.stored.context, job)).held


def test_a_build_waits_for_the_projector_and_then_asks_github(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    scene = Scene(stored, monkeypatch, State())
    seq = waiting(scene)
    assert scene.load() == mirrored.Projecting(seq)
    monkeypatch.setattr(hubfacts, "PROJECTED_S", 0.1)
    assert mirror_of(scene) is None
    monkeypatch.setattr(hubfacts, "PROJECTED_S", 60.0)
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)
        stored.deliver()

    monkeypatch.setattr(asyncio, "sleep", sleep)
    assert isinstance(mirror_of(scene), mirrored.Mirrored)
    assert slept == [hubfacts.PROJECTED_POLL_S]


@pytest.mark.parametrize(("repository", "holds"), [(checks.REPO_ID, True), (None, True), (checks.REPO_ID + 1, False)])
def test_a_lost_delivery_that_arrived_holds_the_build_until_it_is_projected(
    stored: Desk, monkeypatch: pytest.MonkeyPatch, repository: int | None, holds: bool
) -> None:
    """A build waits for the projector through the delivery stored when it began. Meanwhile a lost delivery arrives: it
    is stored and its gap closes in one step, before its content is projected. The build goes on waiting for it, where
    the gap names the repository or none. Red before 2027-01-01: the gap was closed, the number the build waited through
    was projected, and the lists of the mirror answered without what the lost delivery says."""
    scene = Scene(stored, monkeypatch, STATES["reviewed"])
    pool = scene.stored.desk.hub.pool
    through = waiting(scene)
    assert scene.load() == mirrored.Projecting(through)
    stored.deliver()
    late = waiting(scene)
    [[delivery]] = scene.stored.desk.rows("SELECT delivery_id FROM hub.github_delivery_raw WHERE seq = %s", late)
    scene.execute(
        "INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at,"
        " repository_id, closed_at, closed_by) VALUES (%s, %s, 'pull_request_review', 500, 'failed', %s, now(), %s,"
        " now(), 'stored')",
        HOOK, delivery, checks.when(3), repository,
    )  # fmt: skip

    def load() -> tuple[Any, buildhours.Proof]:
        proof, key = buildhours.Proof(), (scene.stored.repo, NUMBER)
        with pool.connection() as connection:
            found = mirrored.load(pool, connection, *key, scene.clock(), hooks=(HOOK,), through=through, proof=proof)
        return found, proof

    if holds:
        assert load() == (mirrored.Projecting(late), buildhours.Proof(buildhours.NONE, buildhours.PROJECTING))
    else:
        assert isinstance(load()[0], mirrored.Mirrored)
    stored.deliver()
    assert isinstance(load()[0], mirrored.Mirrored)


def test_a_build_asks_github_without_the_mirror_or_the_ledger(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    scene = Scene(stored, monkeypatch, State())
    assert isinstance(mirror_of(scene), mirrored.Mirrored)
    monkeypatch.setattr(ledger, "current_hooks", lambda _config: frozenset())
    assert mirror_of(scene) is None
    stored.context.config.features = None
    assert mirror_of(scene) is None


def test_a_head_that_moved_during_the_build_is_asked_at_github(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    scene = Scene(stored, monkeypatch, State())
    held, github = scene.held(), GitHub(scene.state.world())
    read = hubfacts.AppRead(github, scene.clock, settled=KeptAnswers())  # type: ignore[arg-type]
    path = f"/repos/{STORED}/pulls/{NUMBER}"

    async def asks() -> list[int]:
        found = []
        await read.fresh(path)  # nothing known yet
        found.append(github.asked)
        await read.get(path)
        found.append(github.asked)
        await read.fresh(path)
        found.append(github.asked)
        scene.reader(head_sha="e" * 40)
        await read.fresh(path)
        return [*found, github.asked]

    token = hubfacts.HELD.set(held)
    try:
        assert asyncio.run(asks()) == [1, 2, 2, 3]
    finally:
        hubfacts.HELD.reset(token)


def test_the_push_of_a_head_is_asked_until_github_names_it_and_then_never_again(
    stored: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = Scene(stored, monkeypatch, State())
    path = f"/repos/{STORED}/activity"
    github, cache = GitHub(scene.state.world()), KeptAnswers()
    github.world.answers[f"/repos/{REPO}/activity"] = [{"after": "e" * 40, "timestamp": at(1)}, "odd"]

    def pushed(held: mirrored.Mirrored) -> tuple[Any, int]:
        read = hubfacts.AppRead(github, scene.clock, settled=cache)  # type: ignore[arg-type]
        token = hubfacts.HELD.set(held)
        try:
            return asyncio.run(read.get(path, {"ref": "feature-x"})), github.asked
        finally:
            hubfacts.HELD.reset(token)

    held = scene.held()
    assert (pushed(held)[1], pushed(held)[1]) == (1, 2)
    named = {"after": HEAD, "timestamp": at(2), "actor": {"login": "dev-one"}}
    github.world.answers[f"/repos/{REPO}/activity"] = [named]
    assert pushed(held) == ([named], 3)
    assert pushed(held) == ([{"after": HEAD, "timestamp": at(2)}], 3)
    # the head left the branch and came back: a push of its own
    assert pushed(replace(held, since=held.since + 1))[1] == 4


# ------------------------------------------------------------------------------------------------- the requests

MEASURED = {"before": {"first": (26, 25), "again": (14, 0)}, "after": {"first": (14, 14), "again": (1, 0)}}
"""All requests of a build and the counted ones of them, with GitHub's lists and with the mirror."""


def test_the_requests_of_a_build(stored: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    scene = Scene(stored, monkeypatch, STATES["reviewed"])
    found: dict[str, dict[str, tuple[int, int]]] = {}
    for way in ("before", "after"):
        hubfacts.reset()
        github = GitHub(scene.state.world())
        found[way] = {}
        for step in ("first", "settled", "again"):
            scene.clock.advance(60)
            scene.healthy()
            stored.reconciled(scene.clock())
            token = hubfacts.HELD.set(scene.held() if way == "after" else None)
            tips = hubfacts.TIPS.set({"develop": BASE, "main": BASE})
            before = github.asked
            app: Any = github
            read = hubfacts.AppRead(app, scene.clock, settled=hubfacts.SETTLED, stands=standing.STANDING)
            asyncio.run(hubfacts.build(read, STORED, NUMBER, protected=PROTECTED_PATHS, now=scene.clock()))
            hubfacts.HELD.reset(token)
            hubfacts.TIPS.reset(tips)
            found[way][step] = (github.asked - before, len(github.spent()))
        del found[way]["settled"]
    assert found == MEASURED
