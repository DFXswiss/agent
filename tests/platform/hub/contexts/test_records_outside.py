"""U-HUB-records outside the core repositories (docs/platform/pull-request-records.md, "Order of the work", last step;
switch `pull_records_all_repositories`, `agent_hub.records.outside`), through the device API on a real PostgreSQL:

- `GET /v1/device/core-repos` names `all_repositories` while the switch is on;
- the involvement rows of `github.create_pull_request`, `github.push` and `github.rebase` that name
  `pull {repo, number, head_sha}` write the pull request's row of `hub.pull_record_pull` - also for a session outside
  the core organization -, a newer one moves it, a replay and a repository listed only for the overview write none,
  another role is refused;
- check H3f decides a review record of such a pull request against that row (`not_core` without a row and for an
  overview repository, `other_task` for a session of another task, `review_recorded`; #2434, ADR-4405) and stores
  an accepted one with the row's counts, without a decision of the hub; its `task_todo` finding opens a to-do of the
  row's task, and a later record opens it again once it is done;
- a to-do of the row's task is done by such a pull request at the row's head (`task.todo_done` and the route; the
  to-do names the row in `done_pull_id`), another task's to-do, until the pull request is merged, or another head is
  refused;
- with the switch off the device is asked for no head, a `pull` with one is dropped and the review stays a comment
  (`not_core`) and a to-do is done by no such pull request (`not_found` with the reason `repo`), as before."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub import features
from agent_hub.automerge import admins
from agent_hub.cistart import store as cistart
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.features import Switches
from agent_hub.operations import limits, review_records
from agent_hub.pulls.covered import created as created_pulls
from agent_hub.records import review
from agent_hub.sessions import taskstate
from agent_hub.sessions.effects import Effects
from agent_hub.tasks import completion
from tests.platform.feature_switches import without
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.contexts.test_pr_involvement import OTHER, TAG, done, involve
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_review_records import (
    ACCEPTED,
    open_todos,
    refused,
    stored_none,
    told,
    verdict,
)
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.records.test_store import Explaining
from tests.platform.hub.tasks.support import audit_rows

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


def noted(
    ops: Ops, session: str, op_type: str, role: str, *, head: str = HEAD, number: int = 544, **changes: Any
) -> tuple[Any, ...]:
    """An operation of the session and its involvement row naming the pull request with its head: the answer."""
    operation = done(ops, session, op_type)
    pull = {"repo": REPO, "number": number, "head_sha": head}
    return involve(ops, session, operation, role, pull=pull, **changes)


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
    assert answer == (200, {"org_id": None, "repositories": [], "all_repositories": True})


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


def released(ops: Ops, session: str, ident: str, role: str = "created", **changes: Any) -> tuple[Any, ...]:
    """The device's CI controller opened `REPO#544` by a release rule: the answer to its registration."""
    given: dict[str, Any] = {"pull": {"repo": REPO, "number": 544, "head_sha": HEAD}, "release": True, **changes}
    return involve(ops, session, ident, role, **given)


COVERED = (
    "SELECT r.full_name, p.number, p.head_sha, p.state, p.platform, p.responsible_task"
    " FROM hub.covered_pull p JOIN hub.covered_repo r ON r.id = p.repo_id ORDER BY p.number"
)
WORK = ("pr_involvement", "pr_link", "pr_link_pull", "pull_record_pull", "core_pull_task")
"""The tables that name a task's work on a pull request."""


def work(ops: Ops) -> dict[str, list[tuple[Any, ...]]]:
    """Every row of `WORK`."""
    return {table: ops.desk.rows(f"SELECT to_jsonb(t) FROM hub.{table} t ORDER BY 1") for table in WORK}


@pytest.fixture
def in_core_org(ops: Ops) -> Iterator[None]:
    """The hub whose core organization is the session's: a device's row names its pull request in the clear there."""
    state = ops.hub.app.state
    original = state.hub
    state.hub = replace(original, config=replace(original.config, core_repos_org=str(ops.scene.org)))
    yield
    state.hub = original


@pytest.mark.usefixtures("in_core_org")
def test_a_release_pull_request_is_kept_without_an_operation(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-4675: its state with its head, once, and no row that names work of a task, since nobody works on it."""
    _task, session = ops.session()
    woken: list[str] = []
    monkeypatch.setattr(created_pulls, "wake_job", woken.append)
    ident = new_id()
    assert involve(ops, session, ident, "created")[0] == 404  # without the field an operation has to be known
    for replayed in (False, True):
        assert released(ops, session, ident) == (200, {"replayed": replayed})
    assert ops.desk.rows(COVERED) == [(REPO.lower(), 544, HEAD, "open", True, None)]
    assert work(ops) == {table: [] for table in WORK}
    assert woken == [created_pulls.JOB, created_pulls.READ_JOB]
    assert len(audit_rows(ops.desk, "pr.involved")) == 1


@pytest.mark.usefixtures("in_core_org")
def test_a_release_registration_is_no_creation_for_the_merge_and_the_start_of_checks(ops: Ops) -> None:
    """Finding 1 of Review 1 of #4787 at fa2b84cf: `admins.OUTSIDE` (`from_admin`) and `store.PULL_OUTSIDE` (whose
    session created it) answer the same before and after a release was registered for a task of an admin."""
    given = {"org": ops.desk.org, "repo": REPO.lower(), "number": 544}

    def read() -> tuple[Any, ...]:
        with ops.hub.pool.connection() as connection:
            admin = connection.execute(f"SELECT {admins.OUTSIDE} FROM hub.pull_record_pull p").fetchall()
            starts = [connection.execute(query, given).fetchone() for query in cistart.PULL_OUTSIDE.values()]
        return admin, starts

    task, session = ops.session()
    ops.desk.execute(
        "UPDATE hub.org_member SET role = 'admin' WHERE org_id = %s AND kind = 'user'"
        " AND principal_id = (SELECT owner_id FROM hub.task WHERE id = %s)",
        *(ops.desk.org, task),
    )
    _fixed, runner = ops.session()
    # nobody works on it: the hub keeps no facts of it for either of them
    assert released(ops, runner, new_id()) == (200, {"replayed": False})
    assert read() == ([], [None, None])
    # a task pushed to another one before the release rule's controller registered it
    given["number"] = 545
    assert noted(ops, session, "github.push", "pushed", head=NEWER, number=545) == (200, {"replayed": False})
    rows_before, before = work(ops), read()
    assert before[0] == [(False,)]
    assert [found[4] for found in before[1]] == [[], []]
    ops.hub.clock.advance(5)
    other = {"repo": REPO, "number": 545, "head_sha": HEAD}
    assert released(ops, runner, new_id(), pull=other) == (200, {"replayed": False})
    assert (work(ops), read()) == (rows_before, before)
    assert [row[1:3] for row in ops.desk.rows(COVERED)] == [(544, HEAD), (545, HEAD)]
    # the control: an operation that created it is one for both
    assert noted(ops, session, "github.create_pull_request", "created", number=545) == (200, {"replayed": False})
    admin, starts = read()
    assert admin == [(True,)]
    assert [found[4] for found in starts] == [[UUID(ops.scene.wg)]] * 2


@outside_off
def test_a_release_is_refused_while_the_switch_is_off(ops: Ops) -> None:
    """The device read `all_repositories` before the switch went off: the refusal makes it ask again, where an opaque
    row would tell it that the hub has the pull request (finding 2 of the same review)."""
    _task, session = ops.session()
    refusal = (400, {"error": "request_invalid", "detail": {"pointers": ["/release"]}})
    assert released(ops, session, new_id()) == refusal
    assert ops.desk.rows(COVERED) == []
    assert work(ops) == {table: [] for table in WORK}


def test_a_release_registration_that_does_not_fit_is_refused(ops: Ops) -> None:
    _task, session = ops.session()

    def refusal(pointer: str) -> tuple[int, dict[str, Any]]:
        return 400, {"error": "request_invalid", "detail": {"pointers": [pointer]}}

    assert released(ops, session, new_id(), "pushed") == refusal("/release")
    assert released(ops, session, new_id(), pull={"repo": REPO, "number": 544}) == refusal("/release")
    operation = done(ops, session, "github.create_pull_request")
    assert released(ops, session, operation) == refusal("/operation_id")
    assert released(ops, session, new_id(), epoch=9) == refusal("/epoch")
    assert ops.desk.rows(COVERED) == []
    assert work(ops) == {table: [] for table in WORK}


def test_a_repository_listed_for_the_overview_gets_no_row(ops: Ops) -> None:
    overview(ops)
    _task, session = ops.session()
    assert noted(ops, session, "github.create_pull_request", "created") == (200, {"replayed": False})
    assert rows(ops) == []
    assert told(ops.register(verdict(ops, session, repo=REPO, number=544)).json()) == stored_none("not_core")


def test_a_review_record_outside_is_decided_against_the_row(ops: Ops) -> None:
    task, session = ops.session()
    facts: dict[str, Any] = {"repo": REPO, "number": 544}
    # no row yet: accepted without a record, the review stays a comment (#2434, D1)
    assert told(ops.register(verdict(ops, session, **facts)).json()) == stored_none("not_core")
    assert noted(ops, session, "github.create_pull_request", "created") == (200, {"replayed": False})
    # another head than the row's waits for the hub's read of the pull request (ADR-4405, `test_records_true_head`)
    assert ops.register(verdict(ops, session, **facts, head_sha=NEWER)).status_code == 503
    # the hub's read of exactly this head found no changed file; one of another head says nothing of it
    empty = "UPDATE hub.pull_record_pull SET facts = jsonb_build_object('no_change_yet', true, 'head_sha', %s::text)"
    ops.desk.execute(empty, HEAD)
    assert told(ops.register(verdict(ops, session, **facts)).json()) == refused("no_change_yet")
    ops.desk.execute(empty, NEWER)
    # a session of another task: accepted without a record, the review stays a comment (D2)
    _other, stranger = ops.session()
    assert told(ops.register(verdict(ops, stranger, **facts)).json()) == stored_none("other_task")
    assert told(ops.register(verdict(ops, session, **facts, findings=[{"class": "nit"}])).json()) == refused("finding")
    assert records(ops) == []
    assert told(ops.register(verdict(ops, session, **facts)).json()) == ACCEPTED
    assert records(ops) == [(True, True, 1, 1, HEAD)]
    # the merge blocker counts in the row in the same transaction (no row of `hub.core_pull`), and its `task_todo`
    # finding opened a to-do of the row's task (D5)
    assert rows(ops) == [(REPO.lower(), 544, HEAD, task, 1, 1)]
    assert told(ops.register(verdict(ops, session, **facts, findings=[])).json()) == refused("review_recorded")
    assert told(ops.register(verdict(ops, session, **facts, run=2, findings=[])).json()) == ACCEPTED
    # both records carry the fixed clock's millisecond, so their IDs do not order them
    assert sorted(row[2] for row in records(ops)) == [1, 2]
    assert told(ops.register(verdict(ops, session, repo=REPO, number=545)).json()) == stored_none("not_core")


def origin_rows(ops: Ops, task: str) -> list[tuple[Any, ...]]:
    """The to-dos of `task` by position: origin, state, the position of the finding, whether it names a row of
    `hub.pull_record_pull` instead of a repository, its number."""
    found: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT origin, state, record_position, repo_id IS NULL AND pull_id IS NOT NULL, number"
        " FROM hub.task_todo_item WHERE task_id = %s ORDER BY position",
        task,
    )
    return found


def test_a_todo_finding_outside_opens_a_todo_of_the_task_of_the_row(ops: Ops) -> None:
    """#2434, D5: a `task_todo` finding of a review record outside the core repositories opens a to-do of the row's task
    (the task that created or last pushed to it), named by the row; a later record that finds it not done after it was
    done opens it again; a session of another task opens nothing."""
    task, session = ops.session()
    facts: dict[str, Any] = {"repo": REPO, "number": 544}
    assert noted(ops, session, "github.create_pull_request", "created") == (200, {"replayed": False})
    other, stranger = ops.session()
    assert told(ops.register(verdict(ops, stranger, **facts)).json()) == stored_none("other_task")
    assert (origin_rows(ops, task), origin_rows(ops, other)) == ([], [])
    assert told(ops.register(verdict(ops, session, **facts)).json()) == ACCEPTED
    assert origin_rows(ops, task) == [("review", "open", 2, True, 544)]
    assert open_todos(ops, task) == 1
    [(todo,)] = ops.desk.rows("SELECT id::text FROM hub.task_todo_item WHERE task_id = %s", task)
    marked(ops, session, todo)
    assert open_todos(ops, task) == 0
    reopen = [{"class": "task_todo", "reopens": todo}]
    assert told(ops.register(verdict(ops, session, **facts, run=2, findings=reopen)).json()) == ACCEPTED
    assert origin_rows(ops, task) == [("review", "open", 2, True, 544)]
    assert open_todos(ops, task) == 1
    # a reopened to-do stays counted at the pull request that first left it: once
    assert rows(ops) == [(REPO.lower(), 544, HEAD, task, 1, 1)]


OUTSIDE_TODOS = Switches(
    "dev",
    frozenset(
        {features.PULL_RECORDS, features.PULL_RECORDS_ALL_REPOSITORIES, features.FINDING_CLASSES, features.TASK_TODOS}
    ),
)


def todo_record() -> review_records.RecordFacts:
    """The facts of a review record of `REPO#544` at `HEAD` with one `task_todo` finding."""
    given = {"repo": REPO, "number": 544, "head_sha": HEAD, "run": 1, "passes": 1, "models": ["model-a"]}
    return review_records.RecordFacts.model_validate({**given, "findings": [{"class": "task_todo"}]})


V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"


def further(owner: psycopg.Connection[Any], task: str) -> None:
    """400 further tasks of the organization of `task`, each with a pull request of `REPO`, and the statistics of both
    tables: on nearly empty tables every index costs the planner the same, so its choice there says nothing."""
    owner.execute(
        "WITH further AS (INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at,"
        f" last_activity_at, number) SELECT {V7}, t.org_id, t.wg_id, t.owner_id, 'idle', t.created_at, t.created_at,"
        " t.created_at, (SELECT coalesce(max(number), 0) FROM hub.task WHERE org_id = t.org_id) + n"
        " FROM hub.task t CROSS JOIN generate_series(1, 400) AS n WHERE t.id = %(task)s RETURNING id, number)"
        " INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at,"
        " updated_at) SELECT gen_random_uuid(), p.org_id, p.wg_id, p.repo, 1000 + f.number, p.head_sha, f.id,"
        " p.head_at, p.created_at, p.updated_at FROM hub.pull_record_pull p CROSS JOIN further f"
        " WHERE p.task_id = %(task)s",
        {"task": task},
    )
    owner.execute("ANALYZE hub.task, hub.pull_record_pull")


def test_the_task_of_the_row_is_read_by_keys(ops: Ops, owner: psycopg.Connection[Any]) -> None:
    """`review.RESPONSIBLE_LISTED` and `review.RESPONSIBLE_OUTSIDE` (ADR-1191, #2434): with scans off and further tasks
    and pull requests stored, the listing is read by `core_repo_listed_name`, the row by `pull_record_pull_key` and its
    task by its primary key - no sequential scan, no sort; a repository the organization lists for the overview only
    reads no task of a row."""
    task, session = ops.session()
    assert noted(ops, session, "github.create_pull_request", "created") == (200, {"replayed": False})
    further(owner, task)
    named: dict[str, Any] = {"switches": OUTSIDE_TODOS, "org": ops.desk.org}
    with ops.hub.pool.connection() as connection, connection.transaction():
        for setting in ("enable_seqscan", "enable_bitmapscan"):
            connection.execute(f"SET LOCAL {setting} = off")
        explaining: Any = Explaining(connection)
        held = review_records.responsible(explaining, review_records.TYPE, todo_record(), **named)
    assert held == UUID(task)
    assert [query for query, _plan in explaining.plans] == [review.RESPONSIBLE_LISTED, review.RESPONSIBLE_OUTSIDE]
    indexes = (("core_repo_listed_name",), ("pull_record_pull_key", "task_pkey"))
    for (_query, plan), used in zip(explaining.plans, indexes, strict=True):
        assert "Seq Scan" not in plan, plan
        assert "Sort" not in plan, plan
        for index in used:
            assert index in plan, (index, plan)
    overview(ops)
    with ops.hub.pool.connection() as connection:
        listed: Any = Explaining(connection)
        found = review_records.responsible(listed, review_records.TYPE, todo_record(), **named)
    assert found is None
    assert [query for query, _plan in listed.plans] == [review.RESPONSIBLE_LISTED]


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
    # another head than the row's: the operation's code for the route's `conflict` (contracts/changes/TASK-TODOS.md)
    assert marked(ops, session, todo, head=NEWER) == {"error": "params_invalid", "reason": "head"}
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


def test_a_merged_pull_request_outside_of_another_task_does_a_todo_of_its_repository(ops: Ops) -> None:
    """`todos.done_pull`: once merged, the pull request of another task does a to-do at the row's head - one without a
    pull request of origin, and a review's to-do whose own pull request is of the same repository, not of another."""
    _task, session = ops.session()
    other, stranger = ops.session()
    assert noted(ops, session, "github.create_pull_request", "created") == (200, {"replayed": False})
    assert noted(ops, stranger, "github.create_pull_request", "created", number=545) == (200, {"replayed": False})
    assert told(ops.register(verdict(ops, stranger, repo=REPO, number=545)).json()) == ACCEPTED
    [(left,)] = ops.desk.rows("SELECT id::text FROM hub.task_todo_item WHERE task_id = %s", other)
    own = added(ops, stranger)
    state = "UPDATE hub.pull_record_pull SET state = %s WHERE number = 544"
    for unmerged in ("open", "closed"):
        ops.desk.execute(state, unmerged)
        assert marked(ops, stranger, left) == {"error": "not_found", "reason": "pull"}
        assert marked(ops, stranger, own) == {"error": "not_found", "reason": "pull"}
    ops.desk.execute(state, "merged")
    assert marked(ops, stranger, left, head=NEWER) == {"error": "params_invalid", "reason": "head"}
    ops.desk.execute("UPDATE hub.pull_record_pull SET repo = 'example-org/elsewhere' WHERE number = 545")
    assert marked(ops, stranger, left) == {"error": "not_found", "reason": "pull"}
    ops.desk.execute("UPDATE hub.pull_record_pull SET repo = %s WHERE number = 545", REPO.lower())
    assert marked(ops, stranger, left)["todo"]["done"]["number"] == 544
    assert marked(ops, stranger, own)["open_todos"] == 0


def test_a_merge_a_device_reported_does_a_todo_of_another_task_outside(ops: Ops) -> None:
    """`todos.OUTSIDE_PULL`: while the hub reads no pull request outside the core repositories itself, its row has no
    state; the outcome a device reported for the link of that very pull request says that it is merged - not a link
    without an outcome, and not the outcome of another pull request."""
    _task, session = ops.session()
    other, stranger = ops.session()
    assert noted(ops, session, "github.create_pull_request", "created") == (200, {"replayed": False})
    assert noted(ops, session, "github.create_pull_request", "created", number=546, tag=OTHER)[0] == 200
    todo = added(ops, stranger)
    refusal = {"error": "not_found", "reason": "pull"}
    assert marked(ops, stranger, todo) == refusal
    device = ops.fleet.client(ops.device)
    for tag, expected in ((OTHER, refusal), (TAG, None)):
        link = {"session_id": session, "epoch": 1, "tag": tag}
        assert error(device.post("/v1/device/pr-links", json=link))[0] == 200
        assert marked(ops, stranger, todo) == refusal
        ops.hub.clock.advance(1)
        item = {**link, "outcome": "merged", "at": format_time(ops.hub.clock())}
        reported = device.post("/v1/device/pr-outcomes", json={"items": [item]})
        assert reported.status_code == 200, reported.text
        answer = marked(ops, stranger, todo)
        assert answer == refusal if expected else answer["todo"]["state"] == "done", answer
    assert ops.desk.rows("SELECT state FROM hub.pull_record_pull") == [(None,), (None,)]
    assert done_rows(ops, other) == [("done", True, True, 544, HEAD)]


def named(ops: Ops, tag: str, number: int, source: str) -> None:
    """The name `REPO#number` the hub keeps of the link `tag`, not read yet."""
    ops.desk.execute(
        "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at)"
        " VALUES (%s, 1, %s, %s, %s, %s, %s, %s)",
        *(ops.scene.wg, tag, ops.desk.org, REPO.lower(), number, source, ops.hub.clock()),
    )


def test_a_merge_is_known_after_the_key_of_the_workgroup_changed(ops: Ops) -> None:
    """`todos.OUTSIDE_PULL`: a push after a rotation registers a tag of the new epoch without a link; the merge is then
    known by the hub's own read of the pull request by its name (`hub.pr_link_pull`), whoever named it - not by a name
    that is not read, nor by the read of another pull request or for another organization."""
    _task, session = ops.session()
    _other, stranger = ops.session()
    assert noted(ops, session, "github.create_pull_request", "created") == (200, {"replayed": False})
    named(ops, OTHER, 544, "member")
    todo, refusal = added(ops, stranger), {"error": "not_found", "reason": "pull"}
    assert marked(ops, stranger, todo) == refusal
    ops.desk.execute("UPDATE hub.pr_link_pull SET state = 'merged', read_at = now(), github_at = now(), number = 545")
    assert marked(ops, stranger, todo) == refusal
    ops.desk.execute("UPDATE hub.pr_link_pull SET number = 544, org_id = %s", new_id())
    assert marked(ops, stranger, todo) == refusal
    ops.desk.execute("UPDATE hub.pr_link_pull SET org_id = %s", ops.desk.org)
    assert marked(ops, stranger, todo)["todo"]["state"] == "done"


def booked_by_the_hub(ops: Ops, task: str) -> None:
    """The merge of the task's link `TAG` as the hub books it from the watch (`completion.settle_watched`), at its own
    time of the read."""
    ops.desk.execute(
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at)"
        " VALUES (%s, 1, %s, 'merged', date_trunc('milliseconds', now()), now())"
        " ON CONFLICT (wg_id, epoch, tag) DO UPDATE SET state = 'merged', checked_at = EXCLUDED.checked_at",
        ops.scene.wg,
        TAG,
    )
    with transaction(ops.hub.pool) as connection:
        found = (UUID(ops.scene.wg), 1, TAG, UUID(task))
        assert completion.watched_outcomes(connection) == [found]
        completion.settle_watched(connection, found, ops.hub.clock(), Effects())
    assert ops.desk.rows("SELECT outcome FROM hub.pr_link WHERE tag = %s", TAG) == [("merged",)]


def booked_at(ops: Ops) -> str:
    """The stored time of the outcome of the link `TAG`, as a device names one."""
    [(at,)] = ops.desk.rows("SELECT outcome_at FROM hub.pr_link WHERE tag = %s", TAG)
    return format_time(at)


KEPT = "SELECT seq, review1, review2 FROM hub.merge_review WHERE tag = %s ORDER BY seq"


def test_a_report_proves_the_merge_of_a_closed_task_at_the_stored_time(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`completion._quiet`: the report of a merge the hub had booked, with the very time the link has and without
    review facts, changes nothing else of a closed task; it is still kept, once, and only then locks nothing."""
    task, session = ops.session()
    _other, stranger = ops.session()
    assert noted(ops, session, "github.create_pull_request", "created") == (200, {"replayed": False})
    device = ops.fleet.client(ops.device)
    link = {"session_id": session, "epoch": 1, "tag": TAG}
    assert error(device.post("/v1/device/pr-links", json=link))[0] == 200
    todo = added(ops, stranger)
    ops.hub.clock.advance(1)
    booked_by_the_hub(ops, task)
    assert ops.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={}).status_code == 200
    assert marked(ops, stranger, todo) == {"error": "not_found", "reason": "pull"}
    locked: list[list[str]] = []
    lock = taskstate.lock_tasks_sent

    def spied(connection: Any, task_ids: Any, **options: Any) -> Any:
        locked.append([str(task_id) for task_id in task_ids])
        return lock(connection, task_ids, **options)

    monkeypatch.setattr(completion, "lock_tasks_sent", spied)
    item = {**link, "outcome": "merged", "at": booked_at(ops)}
    for _ in range(2):
        reported = device.post("/v1/device/pr-outcomes", json={"items": [item]})
        assert reported.status_code == 200, reported.text
        assert reported.json()["items"][0]["task"] == {"task_id": task, "state": "closed"}
        assert ops.desk.rows(KEPT, TAG) == [(1, None, None), (2, None, None)]
    assert locked == [[task], []]
    assert marked(ops, stranger, todo)["todo"]["state"] == "done"


@pytest.mark.parametrize("same_time", [False, True], ids=["another-time", "same-time"])
@pytest.mark.parametrize(
    ("reviews", "rows"),
    [
        ({}, [(1, None, None), (2, None, None)]),
        ({"reviews": {"review1": "unread", "review2": "unread"}}, [(1, None, None), (2, None, None)]),
        ({"reviews": {"review1": "ok", "review2": "clean"}}, [(1, None, None), (2, "ok", "clean")]),
    ],
    ids=["none", "unread", "read"],
)
def test_only_a_devices_report_makes_the_merge_of_a_link(
    ops: Ops, reviews: dict[str, Any], rows: list[tuple[Any, ...]], same_time: bool
) -> None:
    """`todos.OUTSIDE_PULL`: the hub books a link's outcome and settles its watch from its read of the pull request the
    link is named by and from the links marked as the same one, and the booking stays when the name or the mark is
    gone. So an outcome the hub booked says nothing, with or without them; a device's report does, also of a link a
    member named or marked, and also when the hub had booked the merge before, whether it names the time the link has
    already or another one."""
    task, session = ops.session()
    _other, stranger = ops.session()
    assert noted(ops, session, "github.create_pull_request", "created") == (200, {"replayed": False})
    device = ops.fleet.client(ops.device)
    link = {"session_id": session, "epoch": 1, "tag": TAG}
    assert error(device.post("/v1/device/pr-links", json=link))[0] == 200
    todo, refusal = added(ops, stranger), {"error": "not_found", "reason": "pull"}
    ops.desk.execute(
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at)"
        " VALUES (%s, 1, %s, 'merged', now(), now())"
        " ON CONFLICT (wg_id, epoch, tag) DO UPDATE SET state = 'merged'",
        ops.scene.wg,
        TAG,
    )
    assert marked(ops, stranger, todo) == refusal  # the watch alone says nothing
    ops.hub.clock.advance(1)
    booked_by_the_hub(ops, task)
    assert marked(ops, stranger, todo) == refusal  # booked by the hub, no name and no mark (left)
    assert ops.desk.rows(KEPT, TAG) == [(1, None, None)]
    # the device reports the same merge later, its review facts not read or, by an older one, not named: no change of
    # the outcome, but the hub keeps once that a device reported it
    other_time = format_time(ops.hub.clock())
    assert other_time != booked_at(ops)
    item = {**link, "outcome": "merged", "at": booked_at(ops) if same_time else other_time, **reviews}
    for _ in range(2):
        reported = device.post("/v1/device/pr-outcomes", json={"items": [item]})
        assert reported.status_code == 200, reported.text
    assert ops.desk.rows(KEPT, TAG) == rows
    named(ops, TAG, 545, "member")
    second = {**link, "tag": OTHER}
    assert error(device.post("/v1/device/pr-links", json=second))[0] == 200
    ops.desk.execute("UPDATE hub.pr_link SET same_epoch = 1, same_tag = %s WHERE tag = %s", OTHER, TAG)
    assert marked(ops, stranger, todo)["todo"]["state"] == "done"


def test_a_todo_of_another_task_answers_outside_as_one_that_does_not_exist(ops: Ops) -> None:
    """`todos._same_repo`: with a merged pull request outside the core repositories, whether the to-do of another task
    is of its repository or not, a session learns nothing of it."""
    _task, session = ops.session()
    other, stranger = ops.session()
    assert noted(ops, session, "github.create_pull_request", "created") == (200, {"replayed": False})
    assert noted(ops, stranger, "github.create_pull_request", "created", number=545) == (200, {"replayed": False})
    assert told(ops.register(verdict(ops, stranger, repo=REPO, number=545)).json()) == ACCEPTED
    [(left,)] = ops.desk.rows("SELECT id::text FROM hub.task_todo_item WHERE task_id = %s", other)
    _third, reader = ops.session()
    ops.desk.execute("UPDATE hub.pull_record_pull SET state = 'merged' WHERE number = 544")
    for repo in (REPO.lower(), "example-org/elsewhere"):
        ops.desk.execute("UPDATE hub.pull_record_pull SET repo = %s WHERE number = 545", repo)
        for todo in (left, new_id()):
            assert marked(ops, reader, todo) == {"error": "not_found"}
            assert marked(ops, reader, todo, head=NEWER) == {"error": "params_invalid", "reason": "head"}
    assert open_todos(ops, other) == 1


def test_a_todo_keeps_its_repository_when_the_organization_lists_or_unlists_it(ops: Ops) -> None:
    """`todos._same_repo`: a to-do a review left while its repository was outside the core repositories is done by a
    merged pull request of the same repository once it is listed, and the other way round."""
    task, session = ops.session()
    other, stranger = ops.session()
    assert noted(ops, session, "github.create_pull_request", "created") == (200, {"replayed": False})
    assert told(ops.register(verdict(ops, session, repo=REPO, number=544)).json()) == ACCEPTED
    [(left,)] = ops.desk.rows("SELECT id::text FROM hub.task_todo_item WHERE task_id = %s", task)
    listed, now = new_id(), ops.hub.clock()
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (%s, %s, %s, %s)",
        listed,
        ops.desk.org,
        REPO.lower(),
        now,
    )
    ops.desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, merged_at, closed_at, class, counted, merge_ready, release, read_at, written_by)"
        " VALUES (%s, %s, %s, 547, 'Invented change', 'dev-one', false, 'merged', 'develop', 'feature/x', %s, %s, %s,"
        " %s, %s, 'waiting', true, false, false, %s, 'reconcile')",
        *(new_id(), ops.desk.org, listed, HEAD, now, now, now, now, now),
    )
    named = {"todo_id": left, "repo": REPO, "number": 547, "head_sha": HEAD}
    listing = ops.register({**ops.request(session, "task.todo_done"), "task_todo": named}).json()["todo"]
    assert listing["todo"]["state"] == "done", listing
    # the other way round: the to-do names the listed repository, which the organization no longer lists
    ops.desk.execute("UPDATE hub.core_repo SET unlisted_at = %s WHERE id = %s", now, listed)
    assert noted(ops, stranger, "github.create_pull_request", "created", number=545)[0] == 200
    assert told(ops.register(verdict(ops, stranger, repo=REPO, number=545)).json()) == ACCEPTED
    [(later,)] = ops.desk.rows("SELECT id::text FROM hub.task_todo_item WHERE task_id = %s", other)
    ops.desk.execute("UPDATE hub.task_todo_item SET repo_id = %s, pull_id = NULL WHERE id = %s", listed, later)
    ops.desk.execute("UPDATE hub.pull_record_pull SET state = 'merged' WHERE number = 544")
    assert marked(ops, stranger, later)["todo"]["state"] == "done"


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
    task, session = ops.session()
    # a device that read the switch before it went off: its `pull` is dropped, the row stored as without it
    assert noted(ops, session, "github.create_pull_request", "created") == (200, {"replayed": False})
    assert ops.desk.rows("SELECT count(*) FROM hub.pr_involvement") == [(1,)]
    assert rows(ops) == []
    assert told(ops.register(verdict(ops, session, repo=REPO, number=544)).json()) == stored_none("not_core")
    assert records(ops) == []
    assert origin_rows(ops, task) == []  # its `task_todo` finding opens no to-do (#2434)
