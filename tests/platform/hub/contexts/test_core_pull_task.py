"""U-HUB-pulls (ADR-1137 section 6): the responsible task of a core pull request, on a real PostgreSQL - the list of
core repositories the hub names to its devices, the task link a device's involvement row writes for a core repository,
the link of a title's task prefix and the responsible task the read routes answer (`agent_hub.pulls.tasks`)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.crypto.encoding import format_time
from agent_hub.features import TASK_TODOS
from agent_hub.operations import limits
from agent_hub.pulls import tasks
from tests.platform import feature_switches
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.contexts.test_pr_involvement import OTHER, REPO, TAG, done, involve
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import Outbox
from tests.platform.hub.tasks.support import audit_rows

CoreOrg = Callable[[str | None], None]
"""The fixture `core_org`: run the hub with another `AGENT_HUB_CORE_REPOS_ORG` (`HubConfig.core_repos_org`)."""
SHA = "a" * 40


@pytest.fixture(autouse=True)
def fresh_budget() -> Iterator[None]:
    limits.configure()
    yield
    limits.configure()


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


@pytest.fixture
def core_org(outbox: Outbox) -> Iterator[CoreOrg]:
    state = outbox.hub.app.state
    original = state.hub

    def change(org: str | None) -> None:
        state.hub = replace(original, config=replace(original.config, core_repos_org=org))

    yield change
    state.hub = original


def repo(ops: Ops, full_name: str | None, *, org: str | None = None, unlisted: bool = False) -> str:
    """A row of `hub.core_repo` (an alias without its mapping when `full_name` is None)."""
    row_id, now = new_id(), ops.hub.clock()
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, alias, listed_at, unlisted_at, read_error)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s)",
        row_id,
        org or ops.scene.org,
        full_name,
        "api" if full_name is None else None,
        now,
        now if unlisted else None,
        "alias_unmapped" if full_name is None else None,
    )
    return row_id


def pull_row(ops: Ops, repo_id: str, number: int, title: str) -> None:
    now = ops.hub.clock()
    ops.desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, %s,"
        " %s, 'someone', false, 'open', 'develop', 'feature', %s, %s, %s, 'waiting', true, false, false, %s, 'read')",
        new_id(),
        ops.scene.org,
        repo_id,
        number,
        title,
        SHA,
        now,
        now,
        now,
    )


def link(ops: Ops, repo_id: str, number: int, task: str, *, role: str | None, at: float) -> None:
    """A row of `hub.core_pull_task` `at` seconds after the hub's time: of an operation with `role`, or of the title."""
    operation = None if role is None else new_id()
    ops.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        operation or new_id(),
        ops.scene.org,
        repo_id,
        number,
        task,
        operation,
        role,
        "title" if role is None else "operation",
        ops.hub.clock() + timedelta(seconds=at),
    )


def links(ops: Ops) -> list[tuple[Any, ...]]:
    found: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT id::text, repo_id::text, number, task_id::text, session_id::text, operation_id::text, role, source,"
        " at FROM hub.core_pull_task ORDER BY at, id"
    )
    return found


def connection(ops: Ops) -> Any:
    return ops.hub.pool.connection()


def clone(ops: Ops, task: str, prefix: str) -> str:
    """A copy of `task` under an ID that starts with `prefix` (8 hex digits) and the next number, without sessions: the
    tasks a test makes share the prefix of their creation time (UUIDv7, 65.536 s per prefix). The copy takes a rank of
    its own (the trigger `task_rank_assign`): a copied rank breaks `task_rank_unique` of migration
    `20261214072649_boards`."""
    copy = f"{prefix}-0000-7000-8000-{new_id()[-12:]}"
    ops.desk.execute(
        "INSERT INTO hub.task SELECT (jsonb_populate_record(NULL::hub.task, to_jsonb(t)"
        " || jsonb_build_object('id', %s::text, 'number', NULL, 'rank', NULL))).* FROM hub.task t WHERE t.id = %s",
        copy,
        task,
    )
    return copy


def test_the_hub_names_its_core_repositories_to_the_devices_of_the_organization(ops: Ops, core_org: CoreOrg) -> None:
    client = ops.fleet.client(ops.device)
    # the test hub has every switch on: `all_repositories` of `pull_records_all_repositories` names itself to every
    # device (with the switch off the field is absent: tests/platform/hub/contexts/test_records_outside.py), and with it
    # `ready_outside`, the facts of a Ready outside the list the hub takes (`agent_hub.records.outside_ready`)
    every = {"all_repositories": True, "ready_outside": True}
    nothing: dict[str, Any] = {"org_id": None, "repositories": [], **every}
    assert error(client.get("/v1/device/core-repos")) == (200, nothing)  # no organization configured
    repo(ops, "example-org/zeta")
    repo(ops, REPO.lower())
    repo(ops, "example-org/gone", unlisted=True)
    repo(ops, None)  # an alias without its mapping names nothing to compare
    repo(ops, "example-org/foreign", org=new_id())
    core_org(ops.scene.org)
    listed = {"org_id": ops.scene.org, "repositories": [REPO.lower(), "example-org/zeta"], **every}
    assert error(client.get("/v1/device/core-repos")) == (200, listed)
    # a repository the hub reads only for the overview of ADR-1516 is no core repository for the devices
    ops.desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE full_name = 'example-org/zeta'")
    assert error(client.get("/v1/device/core-repos")) == (200, {**listed, "repositories": [REPO.lower()]})
    # a device of no workgroup of that organization gets nothing, not even the organization's ID
    core_org(new_id())
    assert error(client.get("/v1/device/core-repos")) == (200, nothing)
    assert [row[0] for row in audit_rows(ops.desk, "read.device.core_repos")] == ["device"]  # the read log


def test_a_device_row_of_a_core_repository_links_its_task(ops: Ops, core_org: CoreOrg) -> None:
    repo_id = repo(ops, REPO.lower())
    task, session = ops.session()
    pull = {"repo": REPO, "number": 544}
    refused = (400, {"error": "request_invalid", "detail": {"pointers": ["/pull"]}})
    # a hub without the organization configured refuses the field and stores nothing
    early = done(ops, session, "github.get_pull_request")
    assert involve(ops, session, early, "read", pull=pull) == refused
    assert ops.desk.rows("SELECT count(*) FROM hub.pr_involvement") == [(0,)]
    assert involve(ops, session, early, "read") == (200, {"replayed": False})
    core_org(ops.scene.org)
    created = done(ops, session, "github.create_pull_request")
    assert involve(ops, session, created, "created", pull=pull) == (200, {"replayed": False})
    [(at,)] = ops.desk.rows("SELECT at FROM hub.pr_involvement WHERE id = %s", created)
    assert links(ops) == [(created, repo_id, 544, task, session, created, "created", "operation", at)]
    # a replay writes nothing, also one that names the pull request now (the first row did not)
    assert involve(ops, session, created, "created", pull=pull) == (200, {"replayed": True})
    assert involve(ops, session, early, "read", pull=pull) == (200, {"replayed": True})
    assert len(links(ops)) == 1
    # a repository the hub does not list writes none
    comment = done(ops, session, "github.comment")
    assert involve(ops, session, comment, "commented", tag=OTHER, pull={**pull, "number": 614}) == (
        200,
        {"replayed": False},
    )
    unlisted = done(ops, session, "github.comment")
    elsewhere = {"repo": "example-org/unlisted", "number": 7}
    assert involve(ops, session, unlisted, "commented", tag=OTHER, pull=elsewhere) == (200, {"replayed": False})
    assert [(row[0], row[2], row[6]) for row in links(ops)] == [(created, 544, "created"), (comment, 614, "commented")]
    assert ops.desk.rows("SELECT count(*) FROM hub.pr_involvement") == [(4,)]
    # a session of another organization than the core repositories' is refused: a wrong device is visible
    core_org(new_id())
    read = done(ops, session, "github.get_pull_request")
    assert involve(ops, session, read, "read", pull=pull) == refused
    assert ops.desk.rows("SELECT count(*) FROM hub.pr_involvement WHERE id = %s", read) == [(0,)]
    assert len(links(ops)) == 2


@pytest.mark.parametrize("on", [False, True])
def test_a_device_row_that_links_a_merged_pull_request_queues_its_release_count_only_while_on(
    ops: Ops, outbox: Outbox, core_org: CoreOrg, on: bool
) -> None:
    """The route reads the switch `task_todos` (`contexts.routes`) and passes it to `involvement.register`: the task
    link of a merged pull request queues the count of its repository's release pull requests
    (`agent_hub.records.contained.LINKED`) only while the switch is on."""
    repo_id = repo(ops, REPO.lower())
    task, session = ops.session()
    pull_row(ops, repo_id, 544, "Invented change")
    ops.desk.execute(
        "UPDATE hub.core_pull SET state = 'merged', merged_at = updated_at, closed_at = updated_at WHERE repo_id = %s",
        repo_id,
    )
    core_org(ops.scene.org)
    if not on:
        state = outbox.hub.app.state
        state.hub = replace(state.hub, config=replace(state.hub.config, features=feature_switches.without(TASK_TODOS)))
    created = done(ops, session, "github.create_pull_request")
    assert involve(ops, session, created, "created", pull={"repo": REPO, "number": 544}) == (200, {"replayed": False})
    assert [(row[2], row[3]) for row in links(ops)] == [(544, task)]
    queued = ops.desk.rows("SELECT counted_at FROM hub.release_todos_due WHERE repo_id = %s", repo_id)
    assert queued == ([(None,)] if on else [])


@pytest.mark.parametrize(
    "pull",
    [
        {"repo": REPO, "number": 0},
        {"repo": REPO},
        {"repo": "no-slash", "number": 1},
        {"repo": REPO, "number": 1, "sha": SHA},
        {"repo": REPO, "number": True},
    ],
)
def test_a_malformed_pull_is_refused(ops: Ops, pull: dict[str, Any]) -> None:
    _task, session = ops.session()
    created = done(ops, session, "github.create_pull_request")
    body = {"session_id": session, "operation_id": created, "epoch": 1, "tag": TAG, "role": "created", "pull": pull}
    body["sealed"] = "S" * 378 + "Q"
    refused = ops.fleet.client(ops.device).post("/v1/device/pr-involvement", json=body, extensions=NOT_CONTRACT)
    assert refused.status_code == 400
    assert ops.desk.rows("SELECT count(*) FROM hub.pr_involvement") == [(0,)]


def test_the_responsible_task(ops: Ops) -> None:
    """The owner's rule (via): the open task of the newest `created` row (`created`), else the newest open task with
    a row in a working role of the conflict watch (`working`), else the closed creator (`created_closed`), else the
    title - its row or the match of the stored title (`title`) -, else none; a row whose task no longer exists is
    skipped."""
    first, _ = ops.session()
    second, third = clone(ops, first, "0bbbbbbb"), clone(ops, first, "0ccccccc")
    closed = closed_clone(ops, first)
    repo_id = repo(ops, REPO.lower())
    link(ops, repo_id, 1, second, role="pushed", at=1)
    link(ops, repo_id, 1, first, role="created", at=0)
    link(ops, repo_id, 1, third, role=None, at=2)
    link(ops, repo_id, 2, second, role="pushed", at=0)
    link(ops, repo_id, 2, third, role="commented", at=1)  # no working role
    link(ops, repo_id, 2, first, role=None, at=2)
    # a closed creator without an open worker stays responsible, not living
    link(ops, repo_id, 13, closed, role="created", at=0)
    link(ops, repo_id, 13, first, role="reviewed", at=1)
    link(ops, repo_id, 13, second, role=None, at=2)
    link(ops, repo_id, 3, first, role=None, at=0)
    link(ops, repo_id, 3, second, role=None, at=1)
    pull_row(ops, repo_id, 4, f"{second[:8]} - Hub pulls: something")
    pull_row(ops, repo_id, 5, "Release: develop -> staging")
    link(ops, repo_id, 7, new_id(), role="created", at=0)  # a task that no longer exists
    pull_row(ops, repo_id, 8, f"{new_id()[:8]}-x - not the convention")
    wanted = [(UUID(repo_id), number) for number in range(1, 14)]
    with connection(ops) as conn:
        found = tasks.responsible(conn, ops.scene.org, wanted + wanted[:1])
        assert tasks.responsible(conn, ops.scene.org, []) == {}
        assert tasks.responsible(conn, new_id(), wanted[:1]) == {wanted[0]: None}
    by_number = {
        number: None if answer is None else (answer["task_id"], answer["via"]) for (_, number), answer in found.items()
    }
    assert by_number == {
        1: (first, "created"),
        2: (second, "working"),
        3: (second, "title"),
        4: (second, "title"),
        5: None,
        6: None,
        7: None,
        8: None,
        9: None,
        10: None,
        11: None,
        12: None,
        13: (closed, "created_closed"),
    }
    creator = found[wanted[12]]
    assert creator is not None
    assert (creator["state"], creator["living"], creator["source"], creator["role"]) == (
        "closed",
        False,
        "operation",
        "created",
    )
    answer = found[wanted[0]]
    assert answer is not None
    [(number, state, activity)] = ops.desk.rows(
        "SELECT number, state, last_activity_at FROM hub.task WHERE id = %s", first
    )
    assert answer == {
        "task_id": first,
        "number": None if number is None else int(number),
        "state": state,
        "last_activity_at": format_time(activity),
        "living": True,
        "via": "created",
        "source": "operation",
        "role": "created",
        "at": format_time(ops.hub.clock()),
    }
    titled = found[wanted[2]]
    assert titled is not None
    assert (titled["source"], titled["role"]) == ("title", None)
    matched = found[wanted[3]]
    assert matched is not None
    assert (matched["source"], matched["role"], matched["at"]) == ("title", None, None)
    assert matched["living"] is False  # a task without a main session
    # a second task with the same 8 hex digits makes the stored title name none
    clone(ops, first, second[:8])
    with connection(ops) as conn:
        assert tasks.responsible(conn, ops.scene.org, [wanted[3]]) == {wanted[3]: None}
    # a task whose newest main session ended is no living one
    ops.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE task_id = %s", first)
    with connection(ops) as conn:
        again = tasks.responsible(conn, ops.scene.org, wanted[:1])[wanted[0]]
    assert again is not None
    assert again["living"] is False


def closed_clone(ops: Ops, task: str) -> str:
    closed = clone(ops, task, "0eeeeeee")
    ops.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", closed)
    return closed


def answer_of(ops: Ops, repo_id: str, number: int = 1) -> dict[str, Any]:
    pull = (UUID(repo_id), number)
    with connection(ops) as conn:
        found = tasks.responsible(conn, ops.scene.org, [pull])[pull]
    assert found is not None
    return found


def _reads(plan: Any, table: str) -> int:
    """The nodes of an `EXPLAIN (FORMAT JSON)` plan that read `table`."""
    if isinstance(plan, list):
        return sum(_reads(item, table) for item in plan)
    if isinstance(plan, dict):
        own = 1 if plan.get("Relation Name") == table else 0
        return own + sum(_reads(value, table) for value in plan.values() if isinstance(value, (dict, list)))
    return 0


def test_the_rules_read_the_rows_of_a_pull_request_once(ops: Ops) -> None:
    """ADR-1191 section 6: the statement of the responsible task reads the rows of a pull request in one node for all
    three rules (`created`, `working`, `title`), not once per rule - a page of 1,000 pull requests read them three times
    each since #1167 and took 123-158 ms. The answer stays the rule's."""
    first, _ = ops.session()
    second = clone(ops, first, "0bbbbbbb")
    repo_id = repo(ops, REPO.lower())
    link(ops, repo_id, 1, first, role="pushed", at=0)
    link(ops, repo_id, 1, second, role=None, at=1)
    params = {"org": ops.scene.org, "repos": [UUID(repo_id)], "numbers": [1]}
    with connection(ops) as conn:
        row = conn.execute("EXPLAIN (FORMAT JSON) " + tasks.RESPONSIBLE, params).fetchone()
    assert row is not None
    assert _reads(row[0], "core_pull_task") == 1
    found = answer_of(ops, repo_id)
    assert (found["task_id"], found["via"], found["role"]) == (first, "working", "pushed")


def test_a_newer_read_only_row_does_not_win_over_the_pusher(ops: Ops) -> None:
    first, _ = ops.session()
    second = clone(ops, first, "0bbbbbbb")
    repo_id = repo(ops, REPO.lower())
    link(ops, repo_id, 1, first, role="pushed", at=0)
    for at, role in enumerate(("read", "commented", "reviewed", "updated", "merged"), start=1):
        link(ops, repo_id, 1, second, role=role, at=at)
    found = answer_of(ops, repo_id)
    assert (found["task_id"], found["via"], found["role"]) == (first, "working", "pushed")


def test_a_closed_pusher_does_not_win_over_an_older_open_one(ops: Ops) -> None:
    first, _ = ops.session()
    second, closed = clone(ops, first, "0bbbbbbb"), closed_clone(ops, first)
    repo_id = repo(ops, REPO.lower())
    link(ops, repo_id, 1, second, role="pushed", at=0)
    link(ops, repo_id, 1, closed, role="pushed", at=1)
    found = answer_of(ops, repo_id)
    assert (found["task_id"], found["via"], found["source"]) == (second, "working", "operation")


def test_a_closed_creator_falls_back_to_the_newest_open_worker(ops: Ops) -> None:
    first, _ = ops.session()
    second, third, closed = clone(ops, first, "0bbbbbbb"), clone(ops, first, "0ccccccc"), closed_clone(ops, first)
    repo_id = repo(ops, REPO.lower())
    link(ops, repo_id, 1, closed, role="created", at=0)
    link(ops, repo_id, 1, second, role="pushed", at=1)
    link(ops, repo_id, 1, third, role="resolved_conflicts", at=2)
    link(ops, repo_id, 1, first, role="read", at=3)
    found = answer_of(ops, repo_id)
    assert (found["task_id"], found["via"], found["role"]) == (third, "working", "resolved_conflicts")


def test_a_title_names_a_task_only_when_exactly_one_matches(ops: Ops) -> None:
    first = clone(ops, ops.session()[0], "0aaaaaaa")
    repo_id = repo(ops, REPO.lower())
    pull = (UUID(repo_id), 9)
    now = ops.hub.clock()
    title = f"{first[:8]} - Hub pulls: the responsible task"
    with connection(ops) as conn, conn.transaction():
        assert tasks.link_title(conn, org_id=UUID(ops.scene.org), pull=pull, title=title, now=now) == UUID(first)
        # the same task again writes no second row
        assert tasks.link_title(conn, org_id=UUID(ops.scene.org), pull=pull, title=title, now=now) == UUID(first)
        assert tasks.link_title(conn, org_id=UUID(ops.scene.org), pull=pull, title="No prefix", now=now) is None
        assert tasks.title_task(conn, new_id(), title) is None  # another organization's task never matches
    assert [(row[3], row[6], row[7]) for row in links(ops)] == [(first, None, "title")]
    # a newer title naming another task writes its row
    third = clone(ops, first, "0ddddddd")
    later = now + timedelta(seconds=1)
    with connection(ops) as conn, conn.transaction():
        found = tasks.link_title(conn, org_id=UUID(ops.scene.org), pull=pull, title=f"{third[:8]} - x", now=later)
    assert found == UUID(third)
    assert [row[3] for row in links(ops)] == [first, third]
    # a second task with the same 8 hex digits makes the prefix ambiguous
    clone(ops, first, first[:8])
    with connection(ops) as conn, conn.transaction():
        assert tasks.link_title(conn, org_id=UUID(ops.scene.org), pull=pull, title=title, now=later) is None
        assert tasks.title_task(conn, ops.scene.org, title) is None
    assert len(links(ops)) == 2


def involve_waiting(ops: Ops, session: str, operation: str, holder: Any, then: Callable[[Any], None]) -> Any:
    """Post a `pushed` row of the core pull request 544 while `holder` holds the global audit lock in its open
    transaction; once the route waits for a lock, run `then` on `holder` (a writer of the task that took the audit lock
    first) and commit it. The route's answer (Review 2 of #1167: before the lock order, the route held its task's row
    while it waited for the audit lock, `then` waited for that row, and PostgreSQL ended the route after
    `deadlock_timeout`: 503)."""
    answers: list[tuple[int, Any]] = []
    pull = {"repo": REPO, "number": 544}
    worker = threading.Thread(target=lambda: answers.append(involve(ops, session, operation, "pushed", pull=pull)))
    with holder.transaction():
        holder.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        worker.start()
        deadline = time.monotonic() + 10
        while not ops.desk.rows(
            "SELECT 1 FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
        ):
            assert time.monotonic() < deadline, "the route never waited for the audit lock"
            time.sleep(0.01)
        started = time.monotonic()
        then(holder)
        assert time.monotonic() - started < 0.5  # the writer never waited for the route
    worker.join(10)
    return answers


def test_a_working_row_takes_the_audit_lock_before_its_task_and_repository(ops: Ops, core_org: CoreOrg) -> None:
    """The route and a writer of its task that holds the audit lock and then touches the task (as
    `sessions.taskstate.refresh_task` its `last_activity_at`) or closes it (`close_task`, the claims' trigger): the
    route waits for the audit lock without holding a lock the writer needs, and answers 200 after its commit; the claim
    follows the task's state the writer committed."""
    core_org(ops.scene.org)
    repo_id = repo(ops, REPO.lower())
    pull_row(ops, repo_id, 544, "Pull")
    claimed = "SELECT claimed FROM hub.core_pull WHERE repo_id = %s AND number = 544"
    task, session = ops.session()
    pushed = done(ops, session, "github.push")
    with connection(ops) as holder:

        def touch(conn: Any) -> None:
            conn.execute("UPDATE hub.task SET last_activity_at = now() WHERE id = %s", (task,))

        assert involve_waiting(ops, session, pushed, holder, touch) == [(200, {"replayed": False})]
    assert ops.desk.rows(claimed, repo_id) == [(True,)]
    other, second = ops.session()
    again = done(ops, second, "github.push")
    with connection(ops) as holder:

        def close(conn: Any) -> None:
            conn.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", (other,))

        # the route's own task closes while the route waits: its row counts for no claim
        assert involve_waiting(ops, second, again, holder, close) == [(200, {"replayed": False})]
    assert ops.desk.rows(claimed, repo_id) == [(True,)]  # the first task is open
    with connection(ops) as conn, conn.transaction():
        conn.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", (task,))
    assert ops.desk.rows(claimed, repo_id) == [(False,)]  # both workers closed
    assert [row[6] for row in links(ops)] == ["pushed", "pushed"]


@pytest.mark.parametrize("pull", [None, {"repo": REPO, "number": 544}], ids=["plain", "core"])
def test_a_new_row_never_deadlocks_with_a_writer_that_locks_its_task_after_the_audit_lock(
    ops: Ops, core_org: CoreOrg, pull: dict[str, Any] | None
) -> None:
    """The production deadlock of 2026-12-17 (22:19 and 22:28 UTC): the route inserted its row - whose foreign key holds
    its task's row `FOR KEY SHARE` - and then waited for the audit lock, while a writer of the tasks area held the audit
    lock and locked that task with `sessions.taskstate.lock_tasks`; PostgreSQL ended the route after `deadlock_timeout`
    (503). Now the task lock (`taskstate.ROW_LOCK`, `FOR NO KEY UPDATE`) never conflicts with a foreign key's share:
    the writer locks the task at once and the route answers 200 after its commit. Real
    transactions, bounded: the writer's wait is asserted below 0.5 s and the route's thread is joined within 10 s."""
    from agent_hub.sessions import taskstate  # noqa: PLC0415

    core_org(ops.scene.org)
    if pull is not None:
        pull_row(ops, repo(ops, REPO.lower()), 544, "Pull")
    task, session = ops.session()
    pushed = done(ops, session, "github.push")
    answers: list[tuple[int, Any]] = []
    extra: dict[str, Any] = {} if pull is None else {"pull": pull}
    worker = threading.Thread(target=lambda: answers.append(involve(ops, session, pushed, "pushed", **extra)))
    with connection(ops) as holder, holder.transaction():
        holder.execute("SET LOCAL lock_timeout = '5s'")  # a regression fails the assertion below, it never hangs
        holder.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        worker.start()
        deadline = time.monotonic() + 10
        while not ops.desk.rows(
            "SELECT 1 FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
        ):
            assert time.monotonic() < deadline, "the route never waited for the audit lock"
            time.sleep(0.01)
        started = time.monotonic()
        locked = taskstate.lock_task(holder, task)  # as `refresh_task`, `close_task` and `completion.report`
        assert locked is not None
        assert str(locked.id) == task
        assert time.monotonic() - started < 0.5  # the writer never waited for the route
    worker.join(10)
    assert not worker.is_alive()
    assert answers == [(200, {"replayed": False})]
    assert ops.desk.rows("SELECT count(*) FROM hub.pr_involvement WHERE id = %s", pushed) == [(1,)]
    assert [row[0] for row in audit_rows(ops.desk, "pr.involved")] == ["device"]


def test_the_link_rows_are_append_only(ops: Ops) -> None:
    task, _ = ops.session()
    repo_id = repo(ops, REPO.lower())
    link(ops, repo_id, 1, task, role=None, at=0)
    for statement in ("UPDATE hub.core_pull_task SET number = 2", "DELETE FROM hub.core_pull_task"):
        with pytest.raises(psycopg.Error):
            ops.desk.execute(statement)
