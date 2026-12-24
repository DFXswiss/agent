"""U-HUB-records outside the core repositories (docs/platform/pull-request-records.md, "Order of the work", last step;
switch `pull_records_all_repositories`, `agent_hub.records.outside`), through the device API on a real PostgreSQL:

- `GET /v1/device/core-repos` names `all_repositories` while the switch is on;
- the involvement rows of `github.create_pull_request`, `github.push` and `github.rebase` that name
  `pull {repo, number, head_sha}` write the pull request's row of `hub.pull_record_pull` - also for a session outside
  the core organization -, a newer one moves it, a replay and a repository listed only for the overview write none,
  another role is refused;
- check H3f decides a review record of such a pull request against that row (`not_kept`, `stale_head`, `not_reviewer`,
  `review_recorded`, `not_core` for an overview repository) and stores an accepted one with the row's counts, without
  a decision of the hub;
- a to-do of the row's task is done by such a pull request at the row's head (`task.todo_done` and the route; the
  to-do names the row in `done_pull_id`), another task's to-do or another head is refused;
- with the switch off the device is asked for no head, a `pull` with one is dropped and the review stays a comment
  (`not_core`) and a to-do is done by no such pull request (`not_found` with the reason `repo`), as before."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from agent_hub import features
from agent_hub.operations import limits
from tests.platform.feature_switches import without
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.contexts.test_pr_involvement import done, involve
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_review_records import ACCEPTED, refused, stored_none, told, verdict
from tests.platform.hub.orgs.support import new_id

REPO = "Example-Org/Outside"
HEAD, NEWER, REBASED = "a" * 40, "e" * 40, "f" * 40
OUTSIDE_OFF = without(features.PULL_RECORDS_ALL_REPOSITORIES)
outside_off = pytest.mark.parametrize("switches", [OUTSIDE_OFF], ids=["outside-off"])


@pytest.fixture(autouse=True)
def fresh_budget() -> Iterator[None]:
    limits.configure()
    yield
    limits.configure()


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


def noted(ops: Ops, session: str, op_type: str, role: str, *, head: str = HEAD, number: int = 544) -> tuple[Any, ...]:
    """An operation of the session and its involvement row naming the pull request with its head: the answer."""
    operation = done(ops, session, op_type)
    return involve(ops, session, operation, role, pull={"repo": REPO, "number": number, "head_sha": head})


def rows(ops: Ops) -> list[tuple[Any, ...]]:
    found: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT repo, number, head_sha, task_id::text, open_blockers, todos_left FROM hub.pull_record_pull"
        " ORDER BY created_at, id"
    )
    return found


def records(ops: Ops) -> list[tuple[Any, ...]]:
    found: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT repo_id IS NULL, pull_id IS NOT NULL, run, blockers, head_sha FROM hub.pull_record ORDER BY at, id"
    )
    return found


def overview(ops: Ops) -> None:
    """`REPO` listed by the organization for the overview only (`coordinated` false, ADR-1516)."""
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, coordinated) VALUES (%s, %s, %s, now(), false)",
        new_id(),
        ops.desk.org,
        REPO.lower(),
    )


def test_the_hub_asks_every_device_for_the_heads(ops: Ops) -> None:
    answer = error(ops.fleet.client(ops.device).get("/v1/device/core-repos"))
    every = {"all_repositories": True, "ready_outside": True}
    assert answer == (200, {"org_id": None, "repositories": [], **every})


def test_a_creation_and_a_push_keep_the_row_of_the_pull_request(ops: Ops) -> None:
    task, session = ops.session()
    assert noted(ops, session, "github.create_pull_request", "created") == (200, {"replayed": False})
    assert rows(ops) == [(REPO.lower(), 544, HEAD, task, 0, 0)]
    # a push of another task, later: the row follows it
    ops.hub.clock.advance(5)
    other, pusher = ops.session()
    pushed = done(ops, pusher, "github.push")
    pull = {"repo": REPO, "number": 544, "head_sha": NEWER}
    assert involve(ops, pusher, pushed, "pushed", pull=pull) == (200, {"replayed": False})
    assert rows(ops) == [(REPO.lower(), 544, NEWER, other, 0, 0)]
    # a replay writes nothing, also one that names another head
    assert involve(ops, pusher, pushed, "pushed", pull={**pull, "head_sha": HEAD}) == (200, {"replayed": True})
    assert rows(ops) == [(REPO.lower(), 544, NEWER, other, 0, 0)]
    # a rebase, later: the row follows its new head
    ops.hub.clock.advance(5)
    assert noted(ops, session, "github.rebase", "rebased", head=REBASED) == (200, {"replayed": False})
    assert rows(ops) == [(REPO.lower(), 544, REBASED, task, 0, 0)]
    # another role never names a head
    commented = done(ops, session, "github.comment")
    refusal = (400, {"error": "request_invalid", "detail": {"pointers": ["/pull/head_sha"]}})
    assert involve(ops, session, commented, "commented", pull=pull) == refusal
    assert ops.desk.rows("SELECT count(*) FROM hub.pr_involvement WHERE id = %s", commented) == [(0,)]


def test_a_repository_listed_for_the_overview_gets_no_row(ops: Ops) -> None:
    overview(ops)
    _task, session = ops.session()
    assert noted(ops, session, "github.create_pull_request", "created") == (200, {"replayed": False})
    assert rows(ops) == []
    assert told(ops.register(verdict(ops, session, repo=REPO, number=544)).json()) == stored_none("not_core")


def test_a_review_record_outside_is_decided_against_the_row(ops: Ops) -> None:
    task, session = ops.session()
    facts: dict[str, Any] = {"repo": REPO, "number": 544}
    # no row yet: the review stays a comment
    assert told(ops.register(verdict(ops, session, **facts)).json()) == stored_none("not_kept")
    assert noted(ops, session, "github.create_pull_request", "created") == (200, {"replayed": False})
    assert told(ops.register(verdict(ops, session, **facts, head_sha=NEWER)).json()) == refused("stale_head")
    _other, stranger = ops.session()
    assert told(ops.register(verdict(ops, stranger, **facts)).json()) == refused("not_reviewer")
    assert told(ops.register(verdict(ops, session, **facts, findings=[{"class": "nit"}])).json()) == refused("finding")
    assert records(ops) == []
    assert told(ops.register(verdict(ops, session, **facts)).json()) == ACCEPTED
    assert records(ops) == [(True, True, 1, 1, HEAD)]
    # the merge blocker counts in the row in the same transaction (no row of `hub.core_pull`)
    assert rows(ops) == [(REPO.lower(), 544, HEAD, task, 1, 0)]
    assert told(ops.register(verdict(ops, session, **facts, findings=[])).json()) == refused("review_recorded")
    assert told(ops.register(verdict(ops, session, **facts, run=2, findings=[])).json()) == ACCEPTED
    # both records carry the fixed clock's millisecond, so their IDs do not order them
    assert sorted(row[2] for row in records(ops)) == [1, 2]
    assert told(ops.register(verdict(ops, session, repo=REPO, number=545)).json()) == stored_none("not_kept")


def added(ops: Ops, session: str) -> str:
    """A session's to-do: the ID of its accepted `task.todo_add`."""
    body = {**ops.request(session, "task.todo_add"), "task_todo": {}}
    answer = ops.register(body).json()
    assert answer["state"] == "accepted", answer
    return str(answer["todo"]["todo"]["id"])


def marked(ops: Ops, session: str, todo: str, *, head: str = HEAD) -> Any:
    """The answer of the session's `task.todo_done` naming the pull request `REPO#544` at `head`."""
    fields = {"todo_id": todo, "repo": REPO, "number": 544, "head_sha": head}
    answer = ops.register({**ops.request(session, "task.todo_done"), "task_todo": fields}).json()
    assert answer["state"] == "accepted", answer
    return answer["todo"]


def done_rows(ops: Ops, task: str) -> list[tuple[Any, ...]]:
    found: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT state, done_repo_id IS NULL, done_pull_id IS NOT NULL, done_number, done_head_sha"
        " FROM hub.task_todo_item WHERE task_id = %s ORDER BY position",
        task,
    )
    return found


def test_a_todo_is_done_by_a_pull_request_outside_of_its_task_at_its_head(ops: Ops) -> None:
    task, session = ops.session()
    todo = added(ops, session)
    # no row yet: the pull request is unknown
    assert marked(ops, session, todo) == {"error": "not_found", "reason": "pull"}
    assert noted(ops, session, "github.create_pull_request", "created") == (200, {"replayed": False})
    # another head than the row's
    assert marked(ops, session, todo, head=NEWER) == {"error": "conflict", "reason": "head"}
    # a to-do of another task: the row's task is not its task
    _other, stranger = ops.session()
    assert marked(ops, stranger, added(ops, stranger)) == {"error": "not_found", "reason": "pull"}
    assert done_rows(ops, task) == [("open", True, False, None, None)]
    answer = marked(ops, session, todo)
    assert (answer["todo"]["done"]["repo"], answer["todo"]["done"]["number"], answer["open_todos"]) == (
        REPO.lower(),
        544,
        0,
    )
    assert done_rows(ops, task) == [("done", True, True, 544, HEAD)]
    # a person marks one done the same way, through the route
    writer = ops.scene.writer
    person = writer.browser.post(f"/v1/tasks/{task}/todos", json={"todo_id": new_id()}).json()["todo"]["id"]
    path = f"/v1/tasks/{task}/todos/{person}/done"
    stale = writer.browser.post(path, json={"repo": REPO, "number": 544, "head_sha": NEWER})
    assert (stale.status_code, stale.json()) == (409, {"error": "conflict", "detail": {"reason": "head"}})
    shown = writer.browser.post(path, json={"repo": REPO, "number": 544, "head_sha": HEAD})
    assert shown.status_code == 200, shown.text
    assert shown.json()["todo"]["done"]["repo"] == REPO.lower()
    assert done_rows(ops, task) == [("done", True, True, 544, HEAD), ("done", True, True, 544, HEAD)]


@outside_off
def test_with_the_switch_off_no_todo_is_done_outside(ops: Ops) -> None:
    task, session = ops.session()
    todo = added(ops, session)
    assert noted(ops, session, "github.create_pull_request", "created") == (200, {"replayed": False})
    assert marked(ops, session, todo) == {"error": "not_found", "reason": "repo"}
    writer = ops.scene.writer
    path = f"/v1/tasks/{task}/todos/{todo}/done"
    answer = writer.browser.post(path, json={"repo": REPO, "number": 544, "head_sha": HEAD})
    assert (answer.status_code, answer.json()) == (404, {"error": "not_found", "detail": {"reason": "repo"}})
    assert done_rows(ops, task) == [("open", True, False, None, None)]


@outside_off
def test_with_the_switch_off_nothing_changes(ops: Ops) -> None:
    answer = error(ops.fleet.client(ops.device).get("/v1/device/core-repos"))
    assert answer == (200, {"org_id": None, "repositories": []})
    _task, session = ops.session()
    # a device that read the switch before it went off: its `pull` is dropped, the row stored as without it
    assert noted(ops, session, "github.create_pull_request", "created") == (200, {"replayed": False})
    assert ops.desk.rows("SELECT count(*) FROM hub.pr_involvement") == [(1,)]
    assert rows(ops) == []
    assert told(ops.register(verdict(ops, session, repo=REPO, number=544)).json()) == stored_none("not_core")
    assert records(ops) == []
