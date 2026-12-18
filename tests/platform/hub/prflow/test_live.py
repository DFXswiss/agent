"""U-HUB-prflow live (ADR-1661 step 5; `agent_hub.prflow.live`): the hub carries out its recorded GitHub writes.

The writer over the hub's write installation (`GitHubWriter`) is tested against a fake call for every kind of write;
the job's pass against a real PostgreSQL with a fake writer: once per intent, revalidated against the reader's newest
row, refusals and errors recorded, nothing while the writer is unavailable or a switch is off, a key another process
holds left alone."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub import features
from agent_hub.crypto.ids import uuid7
from agent_hub.prflow import live
from agent_hub.prflow.live import GitHubWriter, Unconfigured, Write, WriteRefused, state_of
from tests.platform.hub.conftest import FixedClock, HubDatabase

REPO = "invented-org/invented-core"
HEAD = "a" * 40
NEXT = "b" * 40
ORG = UUID("01930000-0000-7000-8000-000000000004")
Pool = ConnectionPool[psycopg.Connection[Any]]


class Fake:
    """A call of the write installation that answers from a table and keeps every call."""

    def __init__(self, answers: Mapping[tuple[str, str], tuple[int, Any]] | None = None) -> None:
        self.answers = dict(answers or {})
        self.calls: list[tuple[str, str, Any]] = []

    def __call__(self, method: str, path: str, body: Mapping[str, Any] | None) -> tuple[int, Any]:
        self.calls.append((method, path, body))
        found = self.answers.get((method, path))
        return (200, {}) if found is None else found


def _write(kind: str, **detail: Any) -> Write:
    return Write(REPO, 7, "feature", HEAD, kind, detail)


RUNS = f"/repos/{REPO}/actions/runs?head_sha={HEAD}&per_page=100"


@pytest.mark.parametrize(
    ("explanation", "state"),
    [
        ("merge_allowed", "success"),
        ("ready_allowed", "success"),
        ("release_needs_person", "success"),
        ("held:draft_hold:person", "failure"),
        ("review1_defects", "failure"),
        ("light_failed", "failure"),
        ("not_a_route_of_the_chain", "failure"),
        ("conflict", "failure"),
        ("review1_missing", "pending"),
        ("assessment_pending", "pending"),
    ],
)
def test_the_status_state_of_an_explanation(explanation: str, state: str) -> None:
    assert state_of(explanation) == state


def test_a_status_is_posted_on_the_head() -> None:
    fake = Fake()
    GitHubWriter(fake, {}).write(_write("status", description="review1_missing"))
    assert fake.calls == [
        (
            "POST",
            f"/repos/{REPO}/statuses/{HEAD}",
            {"state": "pending", "context": "agent/hub", "description": "review1_missing"},
        )
    ]


@pytest.mark.parametrize(
    ("kind", "mutation"), [("ready", "markPullRequestReadyForReview"), ("draft_hold", "convertPullRequestToDraft")]
)
def test_ready_and_draft_go_through_the_node_of_the_pull_request(kind: str, mutation: str) -> None:
    fake = Fake({("GET", f"/repos/{REPO}/pulls/7"): (200, {"node_id": "PR_node"})})
    GitHubWriter(fake, {}).write(_write(kind))
    assert fake.calls[1][1] == "/graphql"
    assert mutation in fake.calls[1][2]["query"]
    assert fake.calls[1][2]["variables"] == {"id": "PR_node"}


def test_a_pull_request_without_a_node_or_a_graphql_error_is_refused() -> None:
    with pytest.raises(WriteRefused, match="no_node_id"):
        GitHubWriter(Fake(), {}).write(_write("ready"))
    errors = Fake(
        {("GET", f"/repos/{REPO}/pulls/7"): (200, {"node_id": "PR_node"}), ("POST", "/graphql"): (200, {"errors": [1]})}
    )
    with pytest.raises(WriteRefused, match="graphql_error"):
        GitHubWriter(errors, {}).write(_write("ready"))


def test_cancel_and_rerun_touch_only_the_runs_they_mean() -> None:
    runs = {
        "workflow_runs": [
            {"id": 1, "status": "in_progress"},
            {"id": 2, "status": "queued"},
            {"id": 3, "status": "completed", "conclusion": "failure", "path": ".github/workflows/pr-check.yml"},
            {"id": 4, "status": "completed", "conclusion": "success", "path": ".github/workflows/pr-check.yml"},
            {"id": 5, "status": "completed", "conclusion": "failure", "path": ".github/workflows/heavy-suite.yml"},
            {"id": 6, "status": "completed", "conclusion": "timed_out", "path": ".github/workflows/static.yml"},
            "not a run",
        ]
    }
    light = {REPO: ["pr-check.yml", "static.yml"]}
    fake = Fake({("GET", RUNS): (200, runs)})
    GitHubWriter(fake, {}).write(_write("ci_cancel"))
    assert [path for method, path, _ in fake.calls if method == "POST"] == [
        f"/repos/{REPO}/actions/runs/1/cancel",
        f"/repos/{REPO}/actions/runs/2/cancel",
    ]
    # a re-run starts only the red light runs again, never a heavy suite (ADR-902)
    fake = Fake({("GET", RUNS): (200, runs)})
    GitHubWriter(fake, light).write(_write("ci_rerun"))
    assert [path for method, path, _ in fake.calls if method == "POST"] == [
        f"/repos/{REPO}/actions/runs/3/rerun-failed-jobs",
        f"/repos/{REPO}/actions/runs/6/rerun-failed-jobs",
    ]
    with pytest.raises(WriteRefused, match="no_light_workflows"):
        GitHubWriter(Fake({("GET", RUNS): (200, runs)}), {}).write(_write("ci_rerun"))
    nothing = Fake({("GET", RUNS): (200, [])})
    GitHubWriter(nothing, {}).write(_write("ci_cancel"))
    assert len(nothing.calls) == 1


@pytest.mark.parametrize("kind", ["ci_dispatch", "ci_recover"])
def test_a_dispatch_starts_the_named_light_workflows_for_the_head(kind: str) -> None:
    fake = Fake()
    GitHubWriter(fake, {"Invented-Org/Invented-Core": ["pr-check.yml", "static.yml"]}).write(_write(kind))
    body = {"ref": "feature", "inputs": {"head": HEAD, "pr": "7"}}
    assert fake.calls == [
        ("POST", f"/repos/{REPO}/actions/workflows/pr-check.yml/dispatches", body),
        ("POST", f"/repos/{REPO}/actions/workflows/static.yml/dispatches", body),
    ]
    with pytest.raises(WriteRefused, match="no_light_workflows"):
        GitHubWriter(Fake(), {}).write(_write(kind))


def test_a_refusal_of_github_and_an_unknown_kind_are_refused() -> None:
    refusing = Fake({("POST", f"/repos/{REPO}/statuses/{HEAD}"): (403, {})})
    with pytest.raises(WriteRefused, match="github_403"):
        GitHubWriter(refusing, {}).write(_write("status", description="x"))
    with pytest.raises(WriteRefused, match="unknown_kind"):
        GitHubWriter(Fake(), {}).write(_write("merge_request"))
    assert GitHubWriter(Fake(), {}).available()


def test_the_shipped_writer_is_unconfigured() -> None:
    writer = live.WRITER[0]
    assert isinstance(writer, Unconfigured)
    assert not writer.available()
    with pytest.raises(WriteRefused, match="unconfigured"):
        writer.write(_write("status"))


class Recording:
    """A fake writer that keeps every write and refuses or fails by kind."""

    def __init__(self, refuse: str = "", fail: str = "") -> None:
        self.writes: list[Write] = []
        self.refuse = refuse
        self.fail = fail

    def available(self) -> bool:
        return True

    def write(self, write: Write) -> None:
        if write.kind == self.refuse:
            raise WriteRefused("not_now")
        if write.kind == self.fail:
            raise RuntimeError("the call broke")
        self.writes.append(write)


def _seed(owner: psycopg.Connection[Any], *, state: str = "open", head: str = HEAD, name: str = REPO) -> UUID:
    repo = UUID(str(uuid7()))
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, %s, now(), 'ok', 60, false)",
        (repo, ORG, name),
    )
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, 7,"
        " 'Invented change', 'dev-one', true, %s, 'develop', 'feature', %s, now(), now(), 'draft', true, false,"
        " false, now(), 'reconcile')",
        (uuid7(), ORG, repo, state, head),
    )
    return repo


def _intent(
    owner: psycopg.Connection[Any], repo: UUID, kind: str, at: datetime, *, head: str = HEAD, mode: str = "live"
) -> str:
    key = UUID(str(uuid7())).hex * 2
    owner.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail,"
        " recorded_at) VALUES (%s, %s, %s, 7, %s, %s, %s, %s, %s, %s)",
        (uuid7(), ORG, repo, head, kind, key, mode, json.dumps({"description": "review1_missing"}), at),
    )
    return key


def _runs(owner: psycopg.Connection[Any]) -> dict[str, str]:
    return {str(row[0]): str(row[1]) for row in owner.execute("SELECT key, outcome FROM hub.core_pull_intent_run")}


def test_a_pass_carries_out_each_write_once(hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock) -> None:
    repo = _seed(owner)
    status = _intent(owner, repo, "status", clock())
    ready = _intent(owner, repo, "ready", clock())
    review = _intent(owner, repo, "review_1", clock())
    old = _intent(owner, repo, "status", clock() - live.LIVE_WINDOW - timedelta(minutes=1))
    shadow = _intent(owner, repo, "status", clock(), mode="shadow")
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), writer) == {"done": 2}
    assert sorted(write.kind for write in writer.writes) == ["ready", "status"]
    assert _runs(owner) == {status: "done", ready: "done"}
    assert review not in _runs(owner)
    assert old not in _runs(owner)
    assert shadow not in _runs(owner)
    assert live.run_pass(hub_pool, clock(), writer) == {}
    assert len(writer.writes) == 2


def test_a_moved_or_closed_pull_request_makes_its_writes_stale_but_cancels_its_old_head(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _seed(owner, head=NEXT)
    status = _intent(owner, repo, "status", clock())
    cancel = _intent(owner, repo, "ci_cancel", clock())
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), writer) == {"done": 1, "stale": 1}
    assert _runs(owner) == {status: "stale", cancel: "done"}
    closed = _seed(owner, state="closed", name="invented-org/closed")
    ready = _intent(owner, closed, "ready", clock())
    assert live.run_pass(hub_pool, clock(), writer) == {"stale": 1}
    assert _runs(owner)[ready] == "stale"


def test_a_cancellation_of_the_head_the_open_pull_request_is_at_is_stale(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """A `ci_cancel` made for a head the pull request left never cancels the runs once the branch is back at it."""
    repo = _seed(owner)
    cancel = _intent(owner, repo, "ci_cancel", clock())
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), writer) == {"stale": 1}
    assert (_runs(owner), writer.writes) == ({cancel: "stale"}, [])


def test_a_write_of_a_repository_no_longer_listed_or_coordinated_is_stale(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    unlisted = _seed(owner)
    owner.execute("UPDATE hub.core_repo SET unlisted_at = now() WHERE id = %s", (unlisted,))
    first = _intent(owner, unlisted, "status", clock())
    uncoordinated = _seed(owner, name="invented-org/uncoordinated")
    owner.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", (uncoordinated,))
    second = _intent(owner, uncoordinated, "status", clock())
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), writer) == {"stale": 2}
    assert (_runs(owner), writer.writes) == ({first: "stale", second: "stale"}, [])


def test_a_write_another_process_carried_out_after_the_pending_read_is_not_written_again(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _seed(owner)
    key = _intent(owner, repo, "status", clock())
    taken = live._outcome

    def other_process_first(connection: Any, row: Any, writer: Any) -> str | None:
        owner.execute(
            "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at)"
            " VALUES (%s, %s, %s, 'done', now())",
            (uuid7(), ORG, key),
        )
        return taken(connection, row, writer)

    monkeypatch.setattr(live, "_outcome", other_process_first)
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), writer) == {"locked": 1}
    assert (_runs(owner), writer.writes) == ({key: "done"}, [])


def test_a_refusal_of_github_is_recorded_once_with_its_status(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _seed(owner)
    key = _intent(owner, repo, "status", clock())
    refusing = Fake({("POST", f"/repos/{REPO}/statuses/{HEAD}"): (403, {})})
    assert live.run_pass(hub_pool, clock(), GitHubWriter(refusing, {})) == {"refused:github_403": 1}
    assert _runs(owner) == {key: "refused:github_403"}
    assert live.run_pass(hub_pool, clock(), GitHubWriter(refusing, {})) == {}
    assert len(refusing.calls) == 1


def test_a_refusal_and_an_error_are_recorded_and_the_pass_goes_on(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _seed(owner)
    refused = _intent(owner, repo, "ready", clock())
    failed = _intent(owner, repo, "ci_rerun", clock())
    done = _intent(owner, repo, "status", clock())
    assert live.run_pass(hub_pool, clock(), Recording(refuse="ready", fail="ci_rerun")) == {
        "done": 1,
        "failed": 1,
        "refused:not_now": 1,
    }
    assert _runs(owner) == {refused: "refused:not_now", failed: "failed", done: "done"}


def test_a_broken_transaction_of_one_write_is_counted_and_leaves_no_run(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _seed(owner)
    _intent(owner, repo, "status", clock())

    def broken(connection: Any, row: Any, writer: Any) -> str | None:
        raise RuntimeError("the database went away")

    monkeypatch.setattr(live, "_outcome", broken)
    assert live.run_pass(hub_pool, clock(), Recording()) == {"error": 1}
    assert _runs(owner) == {}


def test_an_unknown_pull_request_makes_its_write_stale(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _seed(owner)
    key = _intent(owner, repo, "status", clock())
    owner.execute("UPDATE hub.core_pull SET number = 8 WHERE repo_id = %s", (repo,))
    assert live.run_pass(hub_pool, clock(), Recording()) == {"stale": 1}
    assert _runs(owner) == {key: "stale"}


def test_a_key_another_process_holds_is_left_alone(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, migrated_db: HubDatabase
) -> None:
    repo = _seed(owner)
    key = _intent(owner, repo, "status", clock())
    with migrated_db.connect(migrated_db.owner_role) as other, other.transaction():
        other.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (live.LOCK, key))
        assert live.run_pass(hub_pool, clock(), Recording()) == {"locked": 1}
    assert _runs(owner) == {}


def test_nothing_runs_without_a_writer_or_with_a_switch_off(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _seed(owner)
    _intent(owner, repo, "status", clock())
    assert live.run_pass(hub_pool, clock(), Unconfigured()) == {}
    writer = Recording()
    monkeypatch.setattr(live, "WRITER", [writer])
    both = features.Switches("dev", frozenset({features.HUB_PR_ORCHESTRATION, features.HUB_PR_LIVE}))
    for switches in (
        features.Switches("dev", frozenset({features.HUB_PR_ORCHESTRATION})),
        features.Switches("dev", frozenset({features.HUB_PR_LIVE})),
    ):
        context = SimpleNamespace(pool=hub_pool, clock=clock, config=SimpleNamespace(features=switches))
        assert live.sweep(context) == {}
    context = SimpleNamespace(pool=hub_pool, clock=clock, config=SimpleNamespace(features=both))
    assert live.sweep(context) == {"done": 1}
    assert _runs(owner) != {}


def test_the_run_table_refuses_rows_out_of_form(owner: psycopg.Connection[Any]) -> None:
    owner.execute(
        "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, now())",
        (uuid7(), ORG, "d" * 64, "refused:github_422"),
    )
    for key, outcome in (("x" * 64, "done"), ("c" * 64, "refused:Not-Now"), ("c" * 64, "maybe")):
        with pytest.raises(psycopg.errors.CheckViolation):
            owner.execute(
                "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at)"
                " VALUES (%s, %s, %s, %s, now())",
                (uuid7(), ORG, key, outcome),
            )
