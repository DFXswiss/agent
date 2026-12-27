"""U-HUB-workflows (ADR-906 section 1; inventory V-PR2190-b): the move of a topic's tasks after a change of its workflow
or an archive, its state on the Agent API, its failures and its retry (`agent_hub.workflows.moves`).

- **The read.** `GET /v1/orgs/{org}/topics/{topic}/workflow/move`: null before any move, `running` with the tasks still
  to move, `done`; for an admin of the organization, null for every other member; an unknown topic `404`; with the
  switch off the route is unknown.
- **Failures and the retry.** Five failed steps in a row end the move `failed` (`attempts_exhausted`), the tasks where
  they are; `POST …/workflow/move/retry` takes it up under a new generation and the admin, the job finishes it; a
  running or done move is `409 conflict`, `move_not_failed`; no move and an unknown topic `404`; a member who is no
  admin `403`. A failure of an earlier generation never touches the move a change or a retry started.
- **Concurrency.** A change while the move runs adds its statuses to it; two changes at once are taken one after the
  other under the organization's lock of the configuration; a change of the moving topic beside a running step waits
  for the step's commit - with the organization's lock held, as every change of develop waits for a row it needs -
  and is then taken and carried out by the next step; from a step's append to its commit an audited write waits for
  the global audit lock as beside any audited request; a step rolled back by a crash is done again by the next pass.
- **Readers.** A task holds a status that is no live status of its topic's workflow only while a move of its topic
  that names that status runs or failed (`_unannounced`).
- **Rules** (WM-14). The job's audit rows name a `cause` and are no event of a rule; a status a person or a rule gives
  a waiting task meanwhile is kept.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest
from psycopg.rows import dict_row

from agent_hub.audit.chain import AUDIT_LOCK, append_audits, touch
from agent_hub.automation import engine
from agent_hub.db.pool import transaction
from agent_hub.sessions import rows
from agent_hub.sessions.effects import Effects
from agent_hub.tasks.fields import STATUS_KEPT
from agent_hub.workflows import moves, store
from agent_hub.workitems import follow
from tests.platform.hub import lock_waits
from tests.platform.hub.conftest import HubDatabase, switched_off
from tests.platform.hub.orgs.support import World, new_id
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workflows.support import (
    UNANNOUNCED,
    Flow,
    assign,
    audited,
    capture,
    fields,
    move,
    refusal,
    status,
    stored,
    topic,
)
from tests.platform.hub.workitems.support import followed, second_wg, task_of, tree

Json = dict[str, Any]


def _context(desk: Desk) -> Any:
    return SimpleNamespace(pool=desk.hub.pool, clock=desk.hub.clock)


def _flow(desk: Desk, count: int = 2) -> tuple[Flow, list[str]]:
    own = [new_id() for _ in range(count)]
    flow = Flow(desk, statuses=[status(found, "inProgress") for found in own])
    flow.transitions = [move(new_id(), None, found) for found in own]
    return flow.saved(), own


def _tasks(desk: Desk, subject: str, status_id: str, count: int) -> list[str]:
    found = [capture(desk) for _ in range(count)]
    for task in found:
        assert fields(desk, task, {"topic_id": subject, "status_id": status_id}).status_code == 200
    return found


def _held(desk: Desk, tasks: list[str]) -> list[str | None]:
    return [stored(desk, task)[1] for task in tasks]


def _read(desk: Desk, subject: str, actor: Any = None) -> Json:
    response = (actor or desk.scene.admin).browser.get(f"/v1/orgs/{desk.org}/topics/{subject}/workflow/move")
    assert response.status_code == 200, response.text
    return cast(Json, response.json())


def _retry(desk: Desk, subject: str, actor: Any = None) -> Any:
    return (actor or desk.scene.admin).browser.post(
        f"/v1/orgs/{desk.org}/topics/{subject}/workflow/move/retry", json={}
    )


def _row(desk: Desk, subject: str) -> tuple[Any, ...]:
    (found,) = desk.rows(
        "SELECT state, attempts, reason, generation, requested_by::text FROM hub.topic_move WHERE topic_id = %s",
        subject,
    )
    return tuple(found)


def _unannounced(desk: Desk) -> list[Any]:
    return desk.rows(UNANNOUNCED, desk.org)


def _drain(desk: Desk) -> None:
    for _ in range(100):
        if not desk.rows("SELECT 1 FROM hub.topic_move WHERE state = 'running'"):
            return
        moves.run(_context(desk))
    raise AssertionError("the moves did not end")


def _changed(desk: Desk, count: int = 3) -> tuple[str, list[str], Flow, list[str]]:
    """A topic of `count` tasks in the first status of workflow A, given workflow B with a mapping to B's first
    status: its move runs."""
    old, (a1, _a2) = _flow(desk)
    new, own = _flow(desk)
    subject = topic(desk)
    assert assign(desk, subject, old.id).status_code == 200
    tasks = _tasks(desk, subject, a1, count)
    assert assign(desk, subject, new.id, {a1: own[0]}).status_code == 200
    return subject, tasks, new, own


def _exhausted(desk: Desk, monkeypatch: pytest.MonkeyPatch, subject: str) -> None:
    """Five failed steps in a row: the move of `subject` ends `failed`, `attempts_exhausted` (as the job ends it)."""
    calls: list[int] = []

    def append(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        raise psycopg.errors.DeadlockDetected("deadlock detected")

    with monkeypatch.context() as patched:
        patched.setattr(moves, "append_audits", append)
        for pause in (1, 2, 4, 8, 0):
            assert moves.run(_context(desk)) == 0
            desk.hub.clock.advance(pause)
    assert len(calls) == 5
    assert _row(desk, subject)[:3] == ("failed", 5, "attempts_exhausted")


# ------------------------------------------------------------------------------------------------------- the read


def test_the_read_follows_the_move_from_none_to_running_to_done(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(moves, "BATCH", 2)
    monkeypatch.setattr(moves, "PASS_STEPS", 1)
    old, (a1, a2) = _flow(desk)
    new, (b1, _b2) = _flow(desk)
    subject = topic(desk)
    assert assign(desk, subject, old.id).status_code == 200
    assert _read(desk, subject) == {"topic_id": subject, "move": None}
    tasks = _tasks(desk, subject, a1, 3) + _tasks(desk, subject, a2, 2)
    requested = desk.hub.clock()
    assert assign(desk, subject, new.id, {a1: b1}).status_code == 200
    read = _read(desk, subject)
    assert read["move"] == {
        "state": "running",
        "requested_at": read["move"]["requested_at"],
        "finished_at": None,
        "attempts": 0,
        "reason": None,
        "moved": 0,
        "pending": 5,
        "pending_more": False,
        "reconciled": False,
    }
    assert read["move"]["requested_at"].startswith(requested.strftime("%Y-%m-%dT%H:%M:%S"))
    assert _unannounced(desk) == []
    assert moves.run(_context(desk)) == 2
    assert (_read(desk, subject)["move"]["moved"], _read(desk, subject)["move"]["pending"]) == (2, 3)
    _drain(desk)
    done = _read(desk, subject, desk.scene.admin)["move"]
    assert (done["state"], done["moved"], done["pending"], done["finished_at"] is not None) == ("done", 5, 0, True)
    assert sorted(_held(desk, tasks), key=str) == sorted([b1, b1, b1, None, None], key=str)
    assert _unannounced(desk) == []


def test_the_read_counts_the_tasks_left_up_to_its_bound(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The count of the tasks still to move stops at `PENDING_MAX` and says that more are left: it reads one index entry
    per task, and a topic of 100,000 took it over 100 ms (inventory M-PR2190)."""
    monkeypatch.setattr(moves, "PENDING_MAX", 2)
    subject = _changed(desk, count=3)[0]
    move_read = _read(desk, subject)["move"]
    assert (move_read["pending"], move_read["pending_more"]) == (2, True)
    monkeypatch.setattr(moves, "PENDING_MAX", 3)
    move_read = _read(desk, subject)["move"]
    assert (move_read["pending"], move_read["pending_more"]) == (3, False)


def test_a_step_goes_on_above_its_cursor_and_forgets_it_with_its_status(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The move's cursor is the status it works on and the highest task ID it moved of it: the next step and the read's
    count start above it, and it is forgotten once the status is done."""
    monkeypatch.setattr(moves, "BATCH", 2)
    monkeypatch.setattr(moves, "PASS_STEPS", 1)
    subject, tasks, _new, own = _changed(desk, count=3)
    (first,) = desk.rows("SELECT statuses[1] FROM hub.topic_move WHERE topic_id = %s", subject)[0]
    assert moves.run(_context(desk)) == 2
    ordered = sorted(UUID(task) for task in tasks)
    assert desk.rows("SELECT cursor_status, cursor FROM hub.topic_move WHERE topic_id = %s", subject) == [
        (first, ordered[1])
    ]
    assert _read(desk, subject)["move"]["pending"] == 1
    assert moves.run(_context(desk)) == 1
    assert moves.run(_context(desk)) == 0
    assert desk.rows("SELECT state, cursor_status, cursor FROM hub.topic_move WHERE topic_id = %s", subject) == [
        ("done", None, None)
    ]
    assert _held(desk, tasks) == [own[0]] * 3


def test_a_probe_starts_above_the_cursor_and_a_status_live_again_forgets_it(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Going back to the old workflow is refused while a task of its status waits (the change's probe, `moves.held_of`),
    and taken once none does - and then the status is live for the topic again, so its cursor is forgotten and no later
    step skips a task given that status."""
    monkeypatch.setattr(moves, "BATCH", 2)
    monkeypatch.setattr(moves, "PASS_STEPS", 1)
    old, (a1, _a2) = _flow(desk)
    new, own = _flow(desk)
    subject = topic(desk)
    assert assign(desk, subject, old.id).status_code == 200
    tasks = _tasks(desk, subject, a1, 3)
    assert assign(desk, subject, new.id, {a1: own[0]}).status_code == 200
    assert moves.run(_context(desk)) == 2
    assert desk.rows("SELECT cursor_status FROM hub.topic_move WHERE topic_id = %s", subject) == [(UUID(a1),)]
    with desk.hub.pool.connection() as connection:
        assert UUID(a1) in moves.held(connection, UUID(desk.org), UUID(subject))
    response = assign(desk, subject, old.id, {own[0]: a1})
    assert refusal(response)[:2] == (409, "conflict"), response.text
    assert moves.run(_context(desk)) == 1
    assert desk.rows("SELECT state, cursor FROM hub.topic_move WHERE topic_id = %s", subject) == [
        ("running", max(UUID(task) for task in tasks))
    ]
    assert assign(desk, subject, old.id, {own[0]: a1}).status_code == 200
    assert desk.rows("SELECT cursor_status, cursor FROM hub.topic_move WHERE topic_id = %s", subject) == [(None, None)]
    _drain(desk)
    assert _held(desk, tasks) == [a1] * 3


BY_STATUS = ("task_topic_status", "task_org_topic_status")
"""The indexes of a topic's tasks by organization, topic and status: this pull request's, and the board's of pull
request 2332, which serves a probe as well."""


def _index_conditions(plan: Any) -> list[str]:
    """The index conditions of every scan of an index of `BY_STATUS` in an `EXPLAIN (FORMAT JSON)` plan."""
    found: list[str] = []
    if isinstance(plan, dict):
        if plan.get("Index Name") in BY_STATUS:
            found.append(str(plan.get("Index Cond")))
        for value in plan.values():
            found += _index_conditions(value)
    elif isinstance(plan, list):
        for value in plan:
            found += _index_conditions(value)
    return found


def test_the_index_of_a_topics_tasks_by_status_and_its_probe_name_the_organization(desk: Desk) -> None:
    """A topic ref is unique only within its organization (ADR-906 section 1, "A topic's identity"): the index
    `task_topic_status` leads with the organization, and the probes of the statuses a topic's tasks hold (`moves.held`,
    `moves.held_of`, the reconciliation's `RECONCILE_SQL`) read only its organization's entries - every probe of such
    an index (`BY_STATUS`) names the organization, so another organization's tasks of the same ref are never stepped
    through."""
    subject = _changed(desk, count=1)[0]
    (definition,) = desk.rows("SELECT pg_get_indexdef('hub.task_topic_status'::regclass)")[0]
    assert "(org_id, topic_id, status_id, id)" in definition, definition
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SET LOCAL enable_seqscan = off")
        (plan,) = connection.execute(
            "EXPLAIN (FORMAT JSON) " + moves.PROBE_SQL,
            {"topic": UUID(subject), "org": UUID(desk.org), "status": UUID(int=1)},
        ).fetchone()
    conditions = _index_conditions(plan)
    assert conditions, plan
    assert all("org_id" in condition and "status_id" in condition for condition in conditions), conditions


def test_the_probe_of_a_change_reads_the_index_when_every_task_holds_one_status(
    desk: Desk, migrated_db: HubDatabase
) -> None:
    """Right after a move every task of a topic holds the same status, and the change's probe of the statuses none holds
    (`moves.HELD_OF_SQL`) still reads only the index of the topic's tasks by status: as an equality with a limit it read
    all of `hub.task` once per status, 549 to 689 ms at 100,000 tasks (inventory V-PR2190-b)."""
    flow, (held, _other) = _flow(desk)
    subject = topic(desk)
    assert assign(desk, subject, flow.id).status_code == 200
    (template,) = _tasks(desk, subject, held, 1)
    asked = sorted([UUID(held), *(UUID(new_id()) for _ in range(8))])
    with psycopg.connect(migrated_db.writer_url, autocommit=True) as seed:
        seed.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, state_reason, created_at, state_at,"
            " last_activity_at, closed_at, number, status, status_id, urgency, assignee_id, topic_id, model_consent)"
            " SELECT (substr(s.id::text, 1, 24) || lpad(to_hex(g), 12, '0'))::uuid, s.org_id, s.wg_id, s.owner_id,"
            " s.state, s.state_reason, s.created_at, s.state_at, s.last_activity_at, s.closed_at, s.number + g,"
            " s.status, s.status_id, s.urgency, s.assignee_id, s.topic_id, s.model_consent"
            " FROM hub.task s, generate_series(1, 3000) g WHERE s.id = %s",
            (template,),
        )
    with migrated_db.admin() as admin:
        admin.execute("ANALYZE hub.task")
    with desk.hub.pool.connection() as connection:
        (plan,) = connection.execute(
            "EXPLAIN (FORMAT JSON) " + moves.HELD_OF_SQL,
            {"statuses": asked, "org": UUID(desk.org), "topic": UUID(subject)},
        ).fetchone()
        assert moves.held_of(connection, UUID(desk.org), UUID(subject), asked) == [UUID(held)]
    assert "Seq Scan" not in str(plan), plan
    conditions = _index_conditions(plan)
    assert conditions, plan
    assert all("org_id" in condition and "status_id" in condition for condition in conditions), conditions


def test_a_change_of_a_topics_workflow_probes_only_the_live_statuses_of_its_old_workflow(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A change of a topic's workflow reads no index range of a status the topic's tasks left: the previous code's moves
    leave dead entries there until vacuum, and a skip scan over them took 402.0 to 420.3 ms with a cold cache in the
    request (inventory V-PR2190-b). It asks whether the topic's tasks hold each live status of the old workflow, and
    takes every other status from the configuration - the topic's move, the old workflow's archived statuses and the
    stored mapping (`store.put_topic_workflow`); a status no move names is the reconciliation's (`moves.reconcile`)."""
    old, (a1, _a2) = _flow(desk)
    new, own = _flow(desk)
    subject = topic(desk)
    assert assign(desk, subject, old.id).status_code == 200
    _tasks(desk, subject, a1, 2)
    sent = _statements(monkeypatch)
    assert assign(desk, subject, new.id, {a1: own[0]}).status_code == 200
    monkeypatch.undo()
    assert sent
    assert not [query for query in sent if "WITH RECURSIVE held" in query]
    assert desk.rows("SELECT statuses::text[] FROM hub.topic_move WHERE topic_id = %s", subject) == [([a1],)]


def test_a_status_live_again_leaves_the_move_and_its_new_tasks_are_not_pending(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The step moved the last task of a status but has not probed it empty yet, and the topic goes back to the
    workflow that has it: the status is live for the topic again, so it leaves the move's list with its cursor - a task
    a person gives it now is no task to move, and the read does not count it as pending."""
    monkeypatch.setattr(moves, "BATCH", 2)
    monkeypatch.setattr(moves, "PASS_STEPS", 1)
    old, (a1, _a2) = _flow(desk)
    new, own = _flow(desk)
    subject = topic(desk)
    assert assign(desk, subject, old.id).status_code == 200
    tasks = _tasks(desk, subject, a1, 2)
    assert assign(desk, subject, new.id, {a1: own[0]}).status_code == 200
    assert moves.run(_context(desk)) == 2
    assert desk.rows("SELECT statuses FROM hub.topic_move WHERE topic_id = %s", subject) == [([UUID(a1)],)]
    assert assign(desk, subject, old.id, {own[0]: a1}).status_code == 200
    late = _tasks(desk, subject, a1, 1)
    assert desk.rows("SELECT statuses, cursor_status FROM hub.topic_move WHERE topic_id = %s", subject) == [
        ([UUID(own[0])], None)
    ]
    read = _read(desk, subject)["move"]
    assert (read["state"], read["pending"], read["pending_more"]) == ("running", 2, False)
    _drain(desk)
    assert _held(desk, [*tasks, *late]) == [a1] * 3
    assert _read(desk, subject)["move"]["pending"] == 0


def test_a_status_whose_archive_is_taken_back_leaves_the_move(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The same for an archive taken back once its tasks moved: the status leaves the move's list."""
    monkeypatch.setattr(moves, "BATCH", 2)
    monkeypatch.setattr(moves, "PASS_STEPS", 1)
    flow, (a1, a2) = _flow(desk)
    subject = topic(desk)
    assert assign(desk, subject, flow.id).status_code == 200
    _tasks(desk, subject, a1, 2)
    gone = next(item for item in flow.statuses if item["status_id"] == a1)
    gone["archived"], gone["move_to"] = True, a2
    response = flow.put()
    assert response.status_code == 200, response.text
    assert moves.run(_context(desk)) == 2
    assert desk.rows("SELECT statuses FROM hub.topic_move WHERE topic_id = %s", subject) == [([UUID(a1)],)]
    del gone["archived"], gone["move_to"]
    response = flow.put()
    assert response.status_code == 200, response.text
    late = _tasks(desk, subject, a1, 1)
    assert desk.rows("SELECT statuses, cursor_status FROM hub.topic_move WHERE topic_id = %s", subject) == [([], None)]
    assert _read(desk, subject)["move"]["pending"] == 0
    _drain(desk)
    assert _held(desk, late) == [a1]


def test_only_an_admin_of_the_organization_reads_the_move(desk: Desk) -> None:
    """Invariant 2 (ADR-906 section 12): nothing tells of a task a person cannot read. A move exists only when a change
    left a task to move, so only an admin of the organization - who alone changes a workflow or retries a move, and
    reads every workgroup (ADR-058) - reads the move with its figures. Every other member reads null, as for a topic
    that never had one, in the move's read and in the topic's `move_state`: a member without access to the workgroup,
    and a member who reads every workgroup of the organization as well."""
    subject, tasks, _new, _own = _changed(desk, count=3)
    outsider = desk.scene.world.user()
    desk.scene.world.join(desk.scene.draft, outsider)
    assert outsider.browser.get(f"/v1/tasks/{tasks[0]}").status_code == 404
    reader = desk.scene.reader
    assert reader.browser.get(f"/v1/tasks/{tasks[0]}").status_code == 200
    for member in (outsider, reader):
        assert _read(desk, subject, member) == {"topic_id": subject, "move": None}
        assert _work(desk, subject, member)["move_state"] is None
    read = _read(desk, subject, desk.scene.admin)["move"]
    assert (read["state"], read["pending"]) == ("running", 3)
    assert _work(desk, subject, desk.scene.admin)["move_state"] == "running"


def test_a_reader_of_one_of_two_workgroups_learns_nothing_of_the_move(desk: Desk) -> None:
    """A topic's tasks may stand in every workgroup of the organization; a reader of one of two workgroups reads no
    move, an admin who reads both reads it with its figures (invariant 2)."""
    subject = _changed(desk, count=2)[0]
    hidden = second_wg(desk)
    capture(desk, actor=desk.scene.admin, wg=hidden)
    assert _read(desk, subject, desk.scene.reader)["move"] is None
    assert _work(desk, subject, desk.scene.reader)["move_state"] is None
    both = _read(desk, subject, desk.scene.admin)["move"]
    assert (both["state"], both["moved"], both["pending"], both["pending_more"]) == ("running", 0, 2, False)


def test_the_retry_tells_an_admin_nothing_the_read_withholds(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The retry tells as much as the read - `404` for a topic without a move, a retry for a failed one -, and it needs
    `org:admin`: an admin reads every workgroup of the organization (ADR-058), also one that joins after a workgroup
    the founder alone created, so every caller of the retry reads the move (invariant 2)."""
    old, (a1, _a2) = _flow(desk)
    new, (b1, _b2) = _flow(desk)
    empty, holding = topic(desk), topic(desk)
    for subject in (empty, holding):
        assert assign(desk, subject, old.id).status_code == 200
    hidden = second_wg(desk)
    task = capture(desk, actor=desk.scene.admin, wg=hidden)
    assert fields(desk, task, {"topic_id": holding, "status_id": a1}, actor=desk.scene.admin).status_code == 200
    for subject in (empty, holding):
        assert assign(desk, subject, new.id, {a1: b1}).status_code == 200
    _exhausted(desk, monkeypatch, holding)
    later = desk.scene.world.user()
    desk.scene.world.join(desk.scene.draft, later, role="admin")
    assert later.browser.get(f"/v1/tasks/{task}").status_code == 200
    assert _read(desk, holding, later)["move"]["state"] == "failed"
    assert refusal(_retry(desk, empty, later))[:2] == (404, "not_found")
    response = _retry(desk, holding, later)
    assert response.status_code == 200, response.text
    assert (response.json()["move"]["state"], response.json()["move"]["pending"]) == ("running", 1)


def test_another_organization_that_names_the_same_topic_reads_and_retries_no_move(
    desk: Desk, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A topic is the `ref` of a `topic.profile` event of an organization, and nothing keeps a second organization from
    naming the same ref. The move belongs to the organization whose change recorded it (`hub.topic_move.org_id`): the
    second organization's admin, who reads every workgroup of that organization, reads no move of the topic - null in
    the move's read and in `move_state` - and cannot retry the first organization's failed move (`404`, nothing
    changed, no audit row), while the first organization's admin reads it and retries it."""
    subject, tasks, _new, own = _changed(desk, count=2)
    _exhausted(desk, monkeypatch, subject)
    other = Desk.build(world)
    writer = other.scene.writer
    response = other.scene.post(writer, other.scene.org_event(writer, "topic.profile", ref=subject))
    assert response.status_code == 200, response.text
    assert _read(other, subject, other.scene.admin) == {"topic_id": subject, "move": None}
    assert _work(other, subject, other.scene.admin)["move_state"] is None
    assert refusal(_retry(other, subject))[:2] == (404, "not_found")
    assert _row(desk, subject)[:4] == ("failed", 5, "attempts_exhausted", 1)
    assert audited(desk, moves.RETRY_ACTION) == []
    assert _read(desk, subject, desk.scene.admin)["move"]["state"] == "failed"
    assert _retry(desk, subject).status_code == 200
    _drain(desk)
    assert _held(desk, tasks) == [own[0]] * 2


def _statements(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every statement the hub sends from now on through `Connection.execute`."""
    sent: list[str] = []
    execute = psycopg.Connection.execute

    def counted(self: psycopg.Connection[Any], query: Any, *args: Any, **kwargs: Any) -> Any:
        sent.append(str(query))
        return execute(self, query, *args, **kwargs)

    monkeypatch.setattr(psycopg.Connection, "execute", counted)
    return sent


def test_the_check_of_the_reader_does_not_grow_with_the_workgroups(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Whether a caller reads the move (`reads_moves`) is the check of the organization's admin role, one statement:
    the move's read and the topic's read of a member send as many statements with twelve workgroups as with two, and so
    do an admin's."""
    subject = _changed(desk, count=1)[0]
    second_wg(desk)

    def sent_by(actor: Any) -> tuple[int, int, Any, Any]:
        statements = _statements(monkeypatch)
        read = _read(desk, subject, actor)["move"]
        reading = len(statements)
        work = _work(desk, subject, actor)["move_state"]
        monkeypatch.undo()
        return reading, len(statements) - reading, read is None, work

    actors = (desk.scene.reader, desk.scene.admin)
    # each read twice, the second counted: a first request of an account sends a few statements once (its session)
    few = [[sent_by(actor) for _ in range(2)][-1] for actor in actors]
    for _ in range(10):
        second_wg(desk)
    many = [[sent_by(actor) for _ in range(2)][-1] for actor in actors]
    assert few == many
    assert [found[2:] for found in few] == [(True, None), (False, "running")]


def _work(desk: Desk, subject: str, actor: Any) -> Json:
    response = actor.browser.get(f"/v1/orgs/{desk.org}/topics/{subject}/work")
    assert response.status_code == 200, response.text
    return cast(Json, response.json()["topic"])


def test_a_member_cannot_tell_zero_hidden_tasks_from_one(desk: Desk) -> None:
    """Invariant 2 (ADR-906 section 12): whether a move exists depends on whether a task held a status that went - a
    change that leaves no task to move records none. So the move's state, its times and `move_state` tell of a task a
    member cannot read as much as a figure would: two topics given the same workflows, one with no task and one with a
    single task in a workgroup the member does not read, must read the same to that member - in the move's read and in
    the topic's read -, while an admin sees the move."""
    old, (a1, _a2) = _flow(desk)
    new, (b1, _b2) = _flow(desk)
    empty, holding = topic(desk), topic(desk)
    for subject in (empty, holding):
        assert assign(desk, subject, old.id).status_code == 200
    hidden = second_wg(desk)
    task = capture(desk, actor=desk.scene.admin, wg=hidden)
    response = fields(desk, task, {"topic_id": holding, "status_id": a1}, actor=desk.scene.admin)
    assert response.status_code == 200, response.text
    for subject in (empty, holding):
        assert assign(desk, subject, new.id, {a1: b1}).status_code == 200
    member = desk.scene.reader
    assert member.browser.get(f"/v1/tasks/{task}").status_code == 404
    for actor in (member, desk.scene.admin):
        seen = [_read(desk, subject, actor)["move"] for subject in (empty, holding)]
        states = [_work(desk, subject, actor)["move_state"] for subject in (empty, holding)]
        if actor is member:
            assert seen[0] == seen[1]
            assert states[0] == states[1]
        else:
            assert (seen[0], seen[1]["state"]) == (None, "running")
            assert states == [None, "running"]
    _drain(desk)
    assert _held(desk, [task]) == [b1]
    assert _read(desk, empty, member)["move"] == _read(desk, holding, member)["move"]
    assert _work(desk, empty, member)["move_state"] == _work(desk, holding, member)["move_state"]


def test_a_small_move_of_another_organization_is_not_held_behind_a_large_one(
    desk: Desk, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job is fair: a pass takes one step of each due move in turn and a move that stepped goes behind the others,
    so a small move of another organization ends within the first pass while a large one, recorded before it, runs on
    (before, a change of up to 2,000 tasks ended inside its request; the job must not make it wait for minutes)."""
    monkeypatch.setattr(moves, "BATCH", 1)
    monkeypatch.setattr(moves, "PASS_STEPS", 4)
    large = _changed(desk, count=8)[0]
    desk.hub.clock.advance(1)
    other = Desk.build(world)
    small, small_tasks, _other_new, other_own = _changed(other, count=1)
    moves.run(_context(desk))
    assert _row(other, small)[0] == "done"
    assert _held(other, small_tasks) == [other_own[0]]
    assert _row(desk, large)[0] == "running"
    _drain(desk)
    assert _row(desk, large)[0] == "done"


def test_a_failed_read_ahead_leaves_the_step_to_run(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The read ahead (`warm`) decides nothing: when it fails, the step goes on, reads the pages itself and moves its
    tasks; the failure is logged without its text and counted against no move."""
    monkeypatch.setattr(moves, "PASS_STEPS", 1)
    subject, tasks, _new, own = _changed(desk, count=2)

    def warm(*args: Any, **kwargs: Any) -> list[UUID]:
        raise psycopg.OperationalError("the connection was lost: secret text")

    monkeypatch.setattr(moves, "warm", warm)
    with caplog.at_level("WARNING", logger="agent_hub.workflows"):
        assert moves.run(_context(desk)) == 2
    assert _held(desk, tasks) == [own[0]] * 2
    assert _row(desk, subject)[:3] == ("running", 0, None)
    logged = [record.getMessage() for record in caplog.records if record.name == "agent_hub.workflows"]
    assert logged == ["workflows.moves: the pages of a step could not be read ahead: OperationalError"]
    assert _unannounced(desk) == []


def test_a_failed_read_of_the_frames_after_the_commit_keeps_the_step(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The frames of a step are read after its commit (`announce`): when that read fails, the step's moves stand - they
    committed -, no failure is counted against the move, no frame is sent, and the error is logged without its text."""
    monkeypatch.setattr(moves, "BATCH", 1)
    monkeypatch.setattr(moves, "PASS_STEPS", 1)
    subject, tasks, _new, own = _changed(desk, count=2)
    flushed: list[int] = []

    def announce(*args: Any, **kwargs: Any) -> None:
        raise psycopg.OperationalError("the connection was lost: secret text")

    monkeypatch.setattr(moves, "announce", announce)
    monkeypatch.setattr(Effects, "flush", lambda self: flushed.append(1))
    with caplog.at_level("ERROR", logger="agent_hub.workflows"):
        assert moves.run(_context(desk)) == 1
    assert _held(desk, tasks).count(own[0]) == 1
    assert _row(desk, subject)[:3] == ("running", 0, None)
    assert flushed == []
    logged = [record.getMessage() for record in caplog.records if record.name == "agent_hub.workflows"]
    assert logged == ["workflows.moves: the frames of a step could not be read: OperationalError"]
    _drain(desk)
    assert _held(desk, tasks) == [own[0]] * 2


def test_a_step_that_finds_probes_max_empty_statuses_stores_the_rest_and_the_next_goes_on(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A step drops at most `PROBES_MAX` statuses it finds without a task; with statuses still left it stores the
    shorter list - the order kept, no cursor - moves nothing and ends, and the next step goes on with the rest."""
    monkeypatch.setattr(moves, "PROBES_MAX", 2)
    monkeypatch.setattr(moves, "PASS_STEPS", 1)
    old, (a1, a2) = _flow(desk)
    new, own = _flow(desk)
    spare, (c1, _c2) = _flow(desk)
    subject = topic(desk)
    assert assign(desk, subject, old.id).status_code == 200
    tasks = _tasks(desk, subject, a1, 2)
    assert assign(desk, subject, new.id, {a1: own[0]}).status_code == 200
    empty = [UUID(a2), UUID(c1), UUID(spare.statuses[1]["status_id"])]
    with desk.hub.pool.connection() as connection:
        connection.execute(
            "UPDATE hub.topic_move SET statuses = %s::uuid[] || statuses WHERE topic_id = %s", (empty, subject)
        )
    assert moves.run(_context(desk)) == 0
    assert desk.rows(
        "SELECT state, statuses, cursor_status, cursor, moved FROM hub.topic_move WHERE topic_id = %s", subject
    ) == [("running", [empty[2], UUID(a1)], None, None, 0)]
    assert _held(desk, tasks) == [a1] * 2
    _drain(desk)
    assert _row(desk, subject)[0] == "done"
    assert _held(desk, tasks) == [own[0]] * 2


def test_a_step_commits_with_the_default_durability(desk: Desk) -> None:
    """A step's commit waits for the disk as every commit of the hub does: whether a commit may skip the flush is the
    owner's decision still open for the read log (ADR-063 section 3), which this job does not take ahead of it."""
    _changed(desk, count=1)
    with desk.hub.pool.connection() as connection:
        found = moves.due(connection, desk.hub.clock())
        default = connection.execute("SHOW synchronous_commit").fetchone()
    assert found is not None
    with transaction(desk.hub.pool) as connection:
        assert moves.step(connection, found, desk.hub.clock(), []) == 1
        assert connection.execute("SHOW synchronous_commit").fetchone() == default
    assert default == ("on",)


def _job_beside_a_held_task(desk: Desk, task: str, check: Any) -> float:
    """One pass of the job while another transaction holds the row of `task` (`FOR UPDATE`, as a person's long
    transaction on it); `check` runs while the row is still held. The seconds the pass took."""
    done: list[float] = []
    with desk.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.task WHERE id = %s FOR UPDATE", (task,))

        def job() -> None:
            started = time.monotonic()
            moves.run(_context(desk))
            done.append(time.monotonic() - started)

        worker = threading.Thread(target=job)
        worker.start()
        worker.join(timeout=5.0)
        finished = not worker.is_alive()
        if finished:
            check()
    worker.join(timeout=30.0)
    assert finished, "the step waited for the task's lock"
    return done[0]


def test_a_task_another_transaction_holds_is_skipped_and_taken_later(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A step holds its topic's configuration rows, which a change of the topic's workflow waits for, so it never waits
    for a task's row lock (`SKIP LOCKED`): a task a person's long transaction holds is
    passed over and remembered (`skipped`), the other tasks move, and the skipped one is taken once it is free - it is
    neither lost nor moved twice, and the read and the probes count it meanwhile."""
    monkeypatch.setattr(moves, "BATCH", 2)
    subject, tasks, _new, own = _changed(desk, count=5)
    ordered = sorted(tasks, key=UUID)
    held = ordered[1]
    (waiting_status,) = {stored(desk, task)[1] for task in tasks}
    assert waiting_status is not None
    ((old_workflow,),) = desk.rows("SELECT workflow_id::text FROM hub.workflow_status WHERE id = %s", waiting_status)

    def meanwhile() -> None:
        assert _held(desk, ordered) == [own[0], waiting_status, own[0], own[0], own[0]]
        assert _row(desk, subject)[:2] == ("running", 0)
        assert desk.rows("SELECT skipped FROM hub.topic_move WHERE topic_id = %s", subject) == [([UUID(held)],)]
        assert _read(desk, subject)["move"]["pending"] == 1
        with desk.hub.pool.connection() as connection:
            assert UUID(waiting_status) in moves.held(connection, UUID(desk.org), UUID(subject))
        # going back to the old workflow stays refused while the skipped task waits
        response = assign(desk, subject, old_workflow, {own[0]: waiting_status})
        assert refusal(response)[:2] == (409, "conflict"), response.text

    assert _job_beside_a_held_task(desk, held, meanwhile) < 1.0
    desk.hub.clock.advance(5)
    _drain(desk)
    assert _held(desk, tasks) == [own[0]] * 5
    assert desk.rows("SELECT state, skipped FROM hub.topic_move WHERE topic_id = %s", subject) == [("done", [])]
    rows = [row for row in audited(desk, "task.fields") if row[2] in tasks and row[3].get("cause")]
    assert sorted(row[2] for row in rows) == sorted(tasks)


def test_a_step_whose_skipped_tasks_are_all_still_held_gives_the_move_back_without_a_failure(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When nothing but held tasks is left, the step neither waits nor counts a failure: the move is taken again after
    `BUSY_SECONDS`, and once the task is free the move ends."""
    subject, tasks, _new, own = _changed(desk, count=1)

    def meanwhile() -> None:
        assert _row(desk, subject)[:2] == ("running", 0)
        assert desk.rows("SELECT skipped FROM hub.topic_move WHERE topic_id = %s", subject) == [([UUID(tasks[0])],)]

    assert _job_beside_a_held_task(desk, tasks[0], meanwhile) < 1.0
    assert moves.run(_context(desk)) == 0  # not due before BUSY_SECONDS
    desk.hub.clock.advance(moves.BUSY_SECONDS)
    _drain(desk)
    assert _held(desk, tasks) == [own[0]]
    assert _row(desk, subject)[:2] == ("done", 0)


def test_the_tasks_a_step_passed_over_are_taken_a_batch_at_a_time(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The tasks a step passed over (`skipped`, up to `SKIPPED_MAX`) are taken at most `BATCH` at a time once no task is
    left above the cursor, as every other step's tasks - one update and one audit append of up to 100 tasks would hold
    the locks of a step for the time of 100 -, and the read ahead reads the pages of exactly that batch. A task of the
    batch still held and the tasks not tried yet stay remembered: none is lost, none moved twice."""
    monkeypatch.setattr(moves, "BATCH", 5)
    monkeypatch.setattr(moves, "PASS_STEPS", 1)
    subject, tasks, _new, own = _changed(desk, count=10)
    ordered = sorted(UUID(task) for task in tasks)
    counts: list[int] = []
    with desk.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.task WHERE id = ANY(%s::uuid[]) FOR UPDATE", (ordered,))
        counts += [moves.run(_context(desk)), moves.run(_context(desk))]
    assert counts == [0, 0]
    assert desk.rows("SELECT skipped FROM hub.topic_move WHERE topic_id = %s", subject) == [(ordered,)]
    with desk.hub.pool.connection() as connection:
        due = moves.due(connection, desk.hub.clock())
        assert due is not None
        assert moves.warm(connection, due, desk.hub.clock()) == ordered[:5]
    with desk.hub.pool.connection() as holder, holder.transaction():
        # the first of the batch is held again: it stays remembered behind the five not tried yet
        holder.execute("SELECT 1 FROM hub.task WHERE id = %s FOR UPDATE", (ordered[0],))
        counts.append(moves.run(_context(desk)))
    assert counts[-1] == 4
    assert desk.rows("SELECT skipped FROM hub.topic_move WHERE topic_id = %s", subject) == [
        ([*ordered[5:], ordered[0]],)
    ]
    for _ in range(10):
        if _row(desk, subject)[0] != "running":
            break
        counts.append(moves.run(_context(desk)))
        desk.hub.clock.advance(moves.BUSY_SECONDS)
    assert _row(desk, subject)[0] == "done"
    assert max(counts) <= moves.BATCH
    assert sum(counts) == 10
    assert _held(desk, tasks) == [own[0]] * 10
    rows = [row for row in audited(desk, "task.fields") if row[2] in tasks and row[3].get("cause")]
    assert sorted(row[2] for row in rows) == sorted(tasks)


def test_tasks_still_held_go_behind_the_others_a_step_passed_over(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """A task of the batch that is still held goes to the end of the remembered tasks (`skipped`), behind those not
    tried yet: a batch of tasks a long transaction holds never keeps the next step from the others, which it takes
    first."""
    monkeypatch.setattr(moves, "BATCH", 5)
    monkeypatch.setattr(moves, "PASS_STEPS", 1)
    subject, tasks, _new, own = _changed(desk, count=10)
    ordered = sorted(UUID(task) for task in tasks)
    with desk.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.task WHERE id = ANY(%s::uuid[]) FOR UPDATE", (ordered,))
        assert [moves.run(_context(desk)), moves.run(_context(desk))] == [0, 0]
    assert desk.rows("SELECT skipped FROM hub.topic_move WHERE topic_id = %s", subject) == [(ordered,)]
    counts: list[int] = []
    with desk.hub.pool.connection() as holder, holder.transaction():
        # the first five stay held across two steps: the second takes the five behind them
        holder.execute("SELECT 1 FROM hub.task WHERE id = ANY(%s::uuid[]) FOR UPDATE", (ordered[:5],))
        counts.append(moves.run(_context(desk)))
        assert desk.rows("SELECT skipped FROM hub.topic_move WHERE topic_id = %s", subject) == [
            ([*ordered[5:], *ordered[:5]],)
        ]
        desk.hub.clock.advance(moves.BUSY_SECONDS)
        counts.append(moves.run(_context(desk)))
    assert counts == [0, 5]
    assert desk.rows("SELECT skipped FROM hub.topic_move WHERE topic_id = %s", subject) == [(ordered[:5],)]
    assert _held(desk, [str(task) for task in ordered[5:]]) == [own[0]] * 5
    desk.hub.clock.advance(moves.BUSY_SECONDS)
    _drain(desk)
    assert _held(desk, tasks) == [own[0]] * 10
    assert _row(desk, subject)[0] == "done"


def test_a_step_reads_the_pages_of_its_next_tasks_before_it_takes_a_lock(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pages a step's update and audit append touch - the next tasks' rows and the places of their audit rows in
    the audit's indexes by task - are read before the step takes its locks (`warm`), in a read of their own that waits
    for no lock, neither the organization's lock of the configuration nor the audit lock nor a task's row: an append
    under the locks that read 4 pages from the disk held them 108 ms (inventory V-PR2190). The step itself reads
    everything again under its locks."""
    monkeypatch.setattr(moves, "BATCH", 2)
    _subject, tasks, _new, own = _changed(desk, count=3)
    ordered = sorted(UUID(task) for task in tasks)
    with desk.hub.pool.connection() as connection:
        found = moves.due(connection, desk.hub.clock())
    assert found is not None
    taken: list[list[UUID]] = []
    with desk.hub.pool.connection() as holder, holder.transaction():
        holder.execute(
            "SELECT pg_advisory_xact_lock(%s, hashtext(%s)), pg_advisory_xact_lock(%s)",
            (store.CONFIG_LOCK, str(desk.org), AUDIT_LOCK),
        )
        holder.execute("SELECT 1 FROM hub.task WHERE id = ANY(%s::uuid[]) FOR UPDATE", (ordered,))

        def read() -> None:
            with desk.hub.pool.connection() as connection:
                taken.append(moves.warm(connection, found))

        worker = threading.Thread(target=read)
        worker.start()
        worker.join(timeout=5.0)
        finished = not worker.is_alive()
    worker.join(timeout=30.0)
    assert finished, "the read of the pages waited for a lock"
    assert taken == [ordered[:2]]
    order: list[str] = []
    real_warm, real_step = moves.warm, moves.step

    def warm(connection: Any, move: moves.Move, now: Any = None) -> list[UUID]:
        order.append("warm")
        return real_warm(connection, move, now)

    def step(*args: Any, **kwargs: Any) -> int | None:
        order.append("step")
        return real_step(*args, **kwargs)

    monkeypatch.setattr(moves, "warm", warm)
    monkeypatch.setattr(moves, "step", step)
    monkeypatch.setattr(moves, "PASS_STEPS", 1)
    assert moves.run(_context(desk)) == 2
    assert order == ["warm", "step"]
    _drain(desk)
    assert _held(desk, tasks) == [own[0]] * 3


def test_a_step_reads_the_leaves_of_the_hash_index_its_audit_rows_go_to_before_its_locks(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The leaf of the index of the hash (`audit_hash_key`) a new audit row goes to follows from its hash, so the read
    ahead builds the very rows the step appends - same tasks, same status, same time - and reads the places of their
    hashes before the locks (`chain.touch`): the hashes it read are those the step's append stores, when no other row
    came first. An append that read 4 such leaves from the disk took 168.8 ms at 100,000 tasks (inventory M-PR2190)."""
    monkeypatch.setattr(moves, "BATCH", 2)
    monkeypatch.setattr(moves, "PASS_STEPS", 1)
    _subject, tasks, _new, _own = _changed(desk, count=3)
    touched: list[list[str]] = []

    def touching(connection: Any, rows: Any) -> list[str]:
        found = touch(connection, rows)
        touched.append(found)
        return found

    monkeypatch.setattr(moves, "touch", touching)
    (top,) = desk.rows("SELECT max(seq) FROM hub.audit")[0]
    assert moves.run(_context(desk)) == 2
    stored_hashes = [row[0] for row in desk.rows("SELECT hash FROM hub.audit WHERE seq > %s ORDER BY seq", top)]
    assert [len(found) for found in touched] == [2]
    assert stored_hashes == touched[0]
    _drain(desk)
    assert len(tasks) == 3


AUDIT_WAITERS = (
    "SELECT count(*) FROM pg_catalog.pg_locks l JOIN pg_catalog.pg_stat_activity a ON a.pid = l.pid"
    " WHERE a.datname = pg_catalog.current_database() AND NOT l.granted AND l.locktype = 'advisory'"
    " AND l.objsubid = 1 AND ((l.classid::bigint << 32) | l.objid::bigint) = %s"
)
"""The connections of the test's database that wait for the global audit lock."""


def _until_waiting_for_the_audit(desk: Desk, count: int = 1) -> None:
    """Return once `count` connections wait for the global audit lock (`AUDIT_LOCK`), no other lock."""
    deadline = time.monotonic() + lock_waits.LIMIT
    while desk.rows(AUDIT_WAITERS, AUDIT_LOCK)[0][0] < count:
        assert time.monotonic() < deadline, "no request waited for the audit lock"
        time.sleep(lock_waits.STEP)


HELD_S = 0.07
"""How long a holder keeps its lock once a change waits for it: longer than the 50 ms after which an earlier version
refused such a change `409 moving`, and short enough that the waiting statement stays within the
statement budget of 100 ms (`statement_budget.py`)."""


def _until_waiting_a_while(desk: Desk, what: str) -> None:
    """Return `HELD_S` after a connection of the test's database came to wait for a lock."""
    lock_waits.until_waiting(desk.hub.pool, what=what)
    time.sleep(HELD_S)


def _step_held_after_its_append(desk: Desk, monkeypatch: pytest.MonkeyPatch, meanwhile: Any) -> None:
    """One pass of the job whose step stops right after its audit append - its rows and the global audit lock held,
    as from the append to the commit - while `meanwhile` runs; then the step commits."""
    reached, release = threading.Event(), threading.Event()

    def append(*args: Any, **kwargs: Any) -> Any:
        appended = append_audits(*args, **kwargs)
        reached.set()
        assert release.wait(timeout=30.0)
        return appended

    monkeypatch.setattr(moves, "append_audits", append)
    monkeypatch.setattr(moves, "PASS_STEPS", 1)
    worker = threading.Thread(target=lambda: moves.run(_context(desk)))
    worker.start()
    try:
        assert reached.wait(timeout=10.0), "the step did not come to its append"
        meanwhile(release)
    finally:
        release.set()
        worker.join(timeout=30.0)


def _step_held_before_its_tasks(desk: Desk, monkeypatch: pytest.MonkeyPatch, meanwhile: Any) -> None:
    """One pass of the job whose step stops right before it moves its tasks - its topic's configuration rows and the
    move's row held, the global audit lock and the task rows not yet - while `meanwhile` runs; then the step goes on."""
    reached, release = threading.Event(), threading.Event()
    real = moves._move

    def move_tasks(*args: Any, **kwargs: Any) -> Any:
        reached.set()
        assert release.wait(timeout=30.0)
        return real(*args, **kwargs)

    monkeypatch.setattr(moves, "_move", move_tasks)
    monkeypatch.setattr(moves, "PASS_STEPS", 1)
    worker = threading.Thread(target=lambda: moves.run(_context(desk)))
    worker.start()
    try:
        assert reached.wait(timeout=10.0), "the step did not come to its tasks"
        meanwhile()
    finally:
        release.set()
        worker.join(timeout=30.0)


def test_before_its_tasks_a_step_holds_nothing_a_configuration_request_of_another_topic_or_workflow_waits_for(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191 section 3, the window of a step before it takes the audit lock and its tasks. The step holds the
    configuration it moves by - the topic's row of `hub.topic_workflow` and its workflow's row, `FOR SHARE` as a status
    change holds them - never the organization's lock of the configuration, so in that window a configuration request of
    another workflow or topic of the organization goes on (a step of 5 tasks held the
    organization's lock up to 228.5 ms at 100,000 tasks
    before, inventory M-PR2190). A change of the moving topic itself waits for the step's commit
    (`test_a_change_of_the_moving_topic_waits_for_the_steps_commit_and_is_then_taken`). From the audit lock to the
    commit every audited request waits for that lock
    (`test_after_its_append_a_change_of_another_topic_waits_for_the_steps_audit_lock_until_its_commit`)."""
    subject, tasks, _new, own = _changed(desk, count=2)
    other, _other_own = _flow(desk)
    elsewhere = topic(desk)
    answers: list[int] = []

    def meanwhile() -> None:
        def write() -> None:
            other.statuses.append(status(new_id(), "todo"))
            answers.append(other.put().status_code)
            answers.append(assign(desk, elsewhere, other.id).status_code)

        writer = threading.Thread(target=write)
        writer.start()
        writer.join(timeout=5.0)
        assert not writer.is_alive(), "a configuration request of the organization waited for the step"

    _step_held_before_its_tasks(desk, monkeypatch, meanwhile)
    assert answers == [200, 200]
    assert _held(desk, tasks) == [own[0]] * 2
    assert _row(desk, subject)[0] == "running"
    _drain(desk)
    assert _row(desk, subject)[0] == "done"
    assert _unannounced(desk) == []


@pytest.mark.parametrize("change", ["topic", "workflow"])
def test_a_change_of_the_moving_topic_waits_for_the_steps_commit_and_is_then_taken(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """ADR-1191 section 3: a change of the moving topic's workflow or of the workflow it uses takes the rows a step
    holds `FOR SHARE` with `FOR UPDATE` and waits for the step's commit, as a change of develop waits for every row it
    needs - it is no refusal: `409 moving` keeps its two meanings (tasks that still wait for a status taken back or a
    workflow given back). Once the step committed the change is taken, and the next step carries it out. The wait is
    the step's commit (inventory M-PR2190)."""
    subject, tasks, new, own = _changed(desk, count=2)
    third, (c1, _c2) = _flow(desk)
    gone = next(item for item in new.statuses if item["status_id"] == own[1])
    gone["archived"], gone["move_to"] = True, own[0]
    answers: list[Any] = []
    writer = threading.Thread(
        target=lambda: answers.append(
            (assign(desk, subject, third.id, {own[0]: c1}) if change == "topic" else new.put()).status_code
        )
    )

    def meanwhile() -> None:
        writer.start()
        _until_waiting_a_while(desk, "the change of the moving topic")
        # the change waits for the rows the step holds: it neither answered nor was refused
        assert writer.is_alive()
        assert answers == []

    _step_held_before_its_tasks(desk, monkeypatch, meanwhile)
    writer.join(timeout=30.0)
    assert not writer.is_alive()
    assert answers == [200]
    _drain(desk)
    assert _held(desk, tasks) == ([c1, c1] if change == "topic" else [own[0]] * 2)
    assert _unannounced(desk) == []


def _writes_beside(desk: Desk, writes: list[Any], hold: Any) -> list[Any]:
    """Run `writes` in threads while `hold` keeps a transaction open; once each waits for the global audit lock and for
    no other lock, `hold` lets it go. The answers in the order of `writes`."""
    answers: list[Any] = [None] * len(writes)

    def one(at: int) -> None:
        answers[at] = writes[at]()

    workers = [threading.Thread(target=one, args=(at,)) for at in range(len(writes))]
    for worker in workers:
        worker.start()
    _until_waiting_for_the_audit(desk, len(writes))
    # every one of them waits for the audit lock alone: none for a row, none for the organization's lock
    assert lock_waits.waiting(desk.hub.pool) == len(writes)
    # and none answered before the holder lets the lock go
    assert answers == [None] * len(writes)
    hold()
    for worker in workers:
        worker.join(timeout=30.0)
        assert not worker.is_alive()
    return answers


def test_beside_a_step_after_its_append_a_write_waits_for_the_audit_lock_as_beside_any_audited_request(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191 section 3; the audit/commit phase of a step. From its append to its commit a step holds the global audit
    lock (`agent_hub.audit.chain`) - as every audited write of the hub does from its append to its commit. Then an
    unrelated audited write of any organization waits for that lock alone and goes on at the step's commit; beside a
    plain audited request's transaction it waits the same way. The wait is the chain's, shared by every audited write;
    the step holds the lock for one append of its at most `BATCH` rows and its commit."""
    _subject, tasks, new, own = _changed(desk, count=2)

    def unrelated() -> bool:
        # a new task: an audited write that takes neither a configuration row nor the organization's lock
        return bool(capture(desk))

    found: list[Any] = []
    _step_held_after_its_append(
        desk, monkeypatch, lambda release: found.extend(_writes_beside(desk, [unrelated], release.set))
    )
    assert found == [True]
    assert _held(desk, tasks) == [own[0]] * 2
    # the same write beside a plain audited request that has appended its row and not committed
    beside: list[bool] = []
    with transaction(desk.hub.pool) as holder:
        store._audit(
            holder,
            UUID(str(desk.scene.admin.id)),
            "workflow.archive",
            ("workflow", UUID(new.id)),
            org=UUID(desk.org),
            now=desk.hub.clock(),
            version=9,
        )
        worker = threading.Thread(target=lambda: beside.append(unrelated()))
        worker.start()
        _until_waiting_for_the_audit(desk)
        assert lock_waits.waiting(desk.hub.pool) == 1
    worker.join(timeout=30.0)
    assert beside == [True]
    _drain(desk)
    assert _unannounced(desk) == []


def test_after_its_append_a_change_of_another_topic_waits_for_the_steps_audit_lock_until_its_commit(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191 section 3, the window of a step from its audit append to its commit. A change of another topic's
    workflow of the same organization (`PUT …/topics/{other}/workflow`) takes the organization's lock and no row the
    step holds, but its own audit append waits for the global audit lock the step holds: it answers only after the
    step's commit, as beside any audited write that has appended and not committed. The wait is the audit chain's,
    shared by every audited request (inventory M-PR2190)."""
    _subject, tasks, _new, own = _changed(desk, count=2)
    other, _other_own = _flow(desk)
    elsewhere = topic(desk)
    found: list[Any] = []
    moved_while_waiting: list[bool] = []

    def release_and_note(release: threading.Event) -> None:
        moved_while_waiting.append(_held(desk, tasks) == [own[0]] * 2)
        release.set()

    _step_held_after_its_append(
        desk,
        monkeypatch,
        lambda release: found.extend(
            _writes_beside(
                desk, [lambda: assign(desk, elsewhere, other.id).status_code], lambda: release_and_note(release)
            )
        ),
    )
    # while the change waited, no other reader saw the step's tasks moved: the step had not committed
    assert moved_while_waiting == [False]
    assert found == [200]
    assert _held(desk, tasks) == [own[0]] * 2
    _drain(desk)
    assert _unannounced(desk) == []


def test_a_step_with_its_skipped_list_full_waits_for_no_task(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The skipped tasks a move remembers are bounded (`SKIPPED_MAX`); with the list full a step takes its tasks
    `NOWAIT` and gives the move back for later when one is held - it still never waits."""
    monkeypatch.setattr(moves, "SKIPPED_MAX", 1)
    subject, tasks, _new, own = _changed(desk, count=3)
    ordered = sorted(tasks, key=UUID)
    with desk.hub.pool.connection() as connection:
        connection.execute(
            "UPDATE hub.topic_move SET cursor_status = statuses[1], cursor = %s, skipped = %s::uuid[]"
            " WHERE topic_id = %s",
            (moves.FIRST_ID, [ordered[0]], subject),
        )

    def meanwhile() -> None:
        assert _held(desk, ordered).count(own[0]) == 0
        assert _row(desk, subject)[:2] == ("running", 0)

    assert _job_beside_a_held_task(desk, ordered[1], meanwhile) < 1.0
    desk.hub.clock.advance(moves.BUSY_SECONDS)
    _drain(desk)
    assert _held(desk, tasks) == [own[0]] * 3


def test_the_read_answers_404_for_an_unknown_topic(desk: Desk) -> None:
    response = desk.scene.reader.browser.get(f"/v1/orgs/{desk.org}/topics/{new_id()}/workflow/move")
    assert refusal(response)[:2] == (404, "not_found")


@switched_off
def test_switched_off_the_routes_are_unknown(desk: Desk) -> None:
    subject = new_id()
    response = desk.scene.reader.browser.get(f"/v1/orgs/{desk.org}/topics/{subject}/workflow/move")
    assert response.status_code == 404
    assert _retry(desk, subject).status_code == 404


# ------------------------------------------------------------------------------------------ failures and the retry


def test_a_retry_after_the_attempts_ran_out_lets_the_job_finish(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    subject, tasks, _new, own = _changed(desk)
    _exhausted(desk, monkeypatch, subject)
    failed = _read(desk, subject)["move"]
    assert (failed["state"], failed["reason"], failed["attempts"], failed["pending"]) == (
        "failed",
        "attempts_exhausted",
        5,
        3,
    )
    # the tasks stay where they are, and the topic's read says the move failed
    assert (
        desk.scene.admin.browser.get(f"/v1/orgs/{desk.org}/topics/{subject}/work").json()["topic"]["move_state"]
        == "failed"
    )
    assert _unannounced(desk) == []
    answer = _retry(desk, subject)
    assert answer.status_code == 200, answer.text
    assert answer.json()["move"]["state"] == "running"
    assert _row(desk, subject) == ("running", 0, None, 2, desk.scene.admin.id)
    (retried,) = audited(desk, moves.RETRY_ACTION)
    assert retried[:2] == ("user", desk.scene.admin.id)
    assert retried[3] == {"reason": "attempts_exhausted", "generation": 2}
    _drain(desk)
    assert _held(desk, tasks) == [own[0]] * 3
    assert _row(desk, subject)[0] == "done"
    # the failed move stays in the row history (E-66)
    states = desk.rows(
        "SELECT old_values ->> 'state' FROM hub.row_history WHERE table_name = 'topic_move'"
        " AND row_key ->> 'topic_id' = %s",
        subject,
    )
    assert ("failed",) in states


def test_a_retry_is_refused_unless_the_move_failed(desk: Desk) -> None:
    subject = _changed(desk)[0]
    assert refusal(_retry(desk, subject)) == (409, "conflict", {"reason": "move_not_failed"})
    _drain(desk)
    assert refusal(_retry(desk, subject)) == (409, "conflict", {"reason": "move_not_failed"})
    # no move at all, an unknown topic
    assert refusal(_retry(desk, topic(desk)))[:2] == (404, "not_found")
    assert refusal(_retry(desk, new_id()))[:2] == (404, "not_found")
    # a member who is no admin
    assert refusal(_retry(desk, subject, desk.scene.reader))[:2] == (403, "forbidden")
    assert audited(desk, moves.RETRY_ACTION) == []


def test_a_failure_of_an_earlier_generation_leaves_the_new_move_alone(desk: Desk) -> None:
    changed = _changed(desk)
    subject, own = changed[0], changed[3]
    with desk.hub.pool.connection() as connection:
        earlier = moves.due(connection, desk.hub.clock())
    assert earlier is not None
    assert earlier.generation == 1
    # a second change starts the next generation before the earlier step's failure is counted
    third, (c1, _c2) = _flow(desk)
    assert assign(desk, subject, third.id, {own[0]: c1}).status_code == 200
    with transaction(desk.hub.pool) as connection:
        moves.failed(connection, earlier, desk.hub.clock())
    assert _row(desk, subject)[:4] == ("running", 0, None, 2)


def _next_at(desk: Desk, subject: str) -> Any:
    ((found,),) = desk.rows("SELECT next_at FROM hub.topic_move WHERE topic_id = %s", subject)
    return found


def test_a_failed_step_counts_against_the_generation_it_carried_out(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pass reads its due moves (`due_moves`) before it steps them; a change that replaced the move meanwhile is the
    move the step carries out, read under the row's lock. So a failure of that step counts against the generation the
    step took - towards its pause and the five failures in a row -, and a step that finds a row held gives that
    generation back for `BUSY_SECONDS`; the entry read before the change touches nothing else."""
    changed = _changed(desk)
    subject, own = changed[0], changed[3]
    with desk.hub.pool.connection() as connection:
        (earlier,) = moves.due_moves(connection, desk.hub.clock(), moves.PASS_STEPS)
    assert earlier.generation == 1
    third, (c1, _c2) = _flow(desk)
    assert assign(desk, subject, third.id, {own[0]: c1}).status_code == 200
    assert _row(desk, subject)[:4] == ("running", 0, None, 2)

    def deadlock(*args: Any, **kwargs: Any) -> Any:
        raise psycopg.errors.DeadlockDetected("deadlock detected")

    with monkeypatch.context() as patched:
        patched.setattr(moves, "append_audits", deadlock)
        assert moves._one_step(_context(desk), earlier) == 0
    assert _row(desk, subject)[:4] == ("running", 1, None, 2)
    assert _next_at(desk, subject) == desk.hub.clock() + moves.backoff(1)

    desk.hub.clock.advance(moves.backoff(1).total_seconds())

    def held(*args: Any, **kwargs: Any) -> Any:
        raise psycopg.errors.LockNotAvailable("lock not available")

    with monkeypatch.context() as patched:
        patched.setattr(moves, "append_audits", held)
        assert moves._one_step(_context(desk), earlier) == 0
    assert _row(desk, subject)[:4] == ("running", 1, None, 2)
    assert _next_at(desk, subject) == desk.hub.clock() + timedelta(seconds=moves.BUSY_SECONDS)
    desk.hub.clock.advance(moves.BUSY_SECONDS)
    _drain(desk)
    assert _held(desk, changed[1]) == [c1] * 3


def test_a_step_that_fails_with_an_error_no_step_expects_counts_one_failure_and_logs_only_its_kind(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """An error that is no lock wait and no transient error of the database (a defect): the step is rolled back, the
    move counts one failure as for a transient one, and the log names the error's kind, never its text."""
    subject, tasks, _new, own = _changed(desk)

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the text of the defect")

    with monkeypatch.context() as patched, caplog.at_level(logging.ERROR, logger=moves.LOG.name):
        patched.setattr(moves, "append_audits", broken)
        assert moves.run(_context(desk)) == 0
    assert _row(desk, subject)[:3] == ("running", 1, None)
    assert "a step failed with RuntimeError" in caplog.text
    assert "the text of the defect" not in caplog.text
    desk.hub.clock.advance(moves.backoff(1).total_seconds())
    _drain(desk)
    assert _held(desk, tasks) == [own[0]] * 3


def test_a_step_of_a_move_that_is_no_longer_due_moves_nothing(desk: Desk) -> None:
    """A pass reads its due moves before it steps them; a move that went back to wait meanwhile (another pass gave it
    back) is not stepped: the step finds no due row, ends with None and moves nothing."""
    subject, _tasks, _new, _own = _changed(desk)
    with desk.hub.pool.connection() as connection:
        (due,) = moves.due_moves(connection, desk.hub.clock(), moves.PASS_STEPS)
    desk.execute(
        "UPDATE hub.topic_move SET next_at = %s WHERE topic_id = %s", desk.hub.clock() + timedelta(seconds=60), subject
    )
    moved_tasks: moves.Moved = []
    with transaction(desk.hub.pool) as connection:
        assert moves.step(connection, due, desk.hub.clock(), moved_tasks) is None
    assert moved_tasks == []
    assert desk.rows("SELECT state, moved FROM hub.topic_move WHERE topic_id = %s", subject) == [("running", 0)]


def test_the_frames_of_a_step_that_moved_nothing_read_nothing(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    def unread(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("no frame is read")

    monkeypatch.setattr(rows, "tasks_json", unread)
    effects = Effects()
    with desk.hub.pool.connection() as connection:
        moves.announce(connection, [], effects)


# ----------------------------------------------------------------------------------------------------- concurrency


def test_a_change_while_the_move_runs_adds_its_statuses(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(moves, "BATCH", 1)
    monkeypatch.setattr(moves, "PASS_STEPS", 1)
    old, (a1, a2) = _flow(desk)
    subject = topic(desk)
    assert assign(desk, subject, old.id).status_code == 200
    tasks = _tasks(desk, subject, a1, 2) + _tasks(desk, subject, a2, 2)
    new, (b1, b2) = _flow(desk)
    assert assign(desk, subject, new.id, {a1: b1, a2: b2}).status_code == 200
    assert moves.run(_context(desk)) == 1
    # an archive of B2 meanwhile: the tasks still waiting in A2 now end in B's default status
    new.statuses[4] = status(b2, "inProgress", archived=True)
    new.transitions[1]["archived"] = True
    assert new.put().status_code == 200
    third, (c1, _c2) = _flow(desk)
    assert assign(desk, subject, third.id, {b1: c1}).status_code == 200
    # one running move of the topic, which names the statuses of every change, under a later generation
    (statuses,) = desk.rows("SELECT statuses FROM hub.topic_move WHERE topic_id = %s", subject)[0]
    assert {str(found) for found in statuses} >= {a1, a2}
    assert _row(desk, subject)[0] == "running"
    assert _row(desk, subject)[3] >= 2
    assert _unannounced(desk) == []
    _drain(desk)
    assert sorted(_held(desk, tasks), key=str) == sorted([c1, c1, None, None], key=str)
    assert _unannounced(desk) == []


def test_two_changes_at_once_are_taken_one_after_the_other(desk: Desk) -> None:
    old, (a1, _a2) = _flow(desk)
    first, (b1, _b2) = _flow(desk)
    second, (c1, _c2) = _flow(desk)
    subject = topic(desk)
    assert assign(desk, subject, old.id).status_code == 200
    tasks = _tasks(desk, subject, a1, 3)
    answers: list[int] = []
    workers = [
        threading.Thread(
            target=lambda flow=flow, target=target: answers.append(
                assign(desk, subject, flow.id, {a1: target}).status_code
            )
        )
        for flow, target in ((first, b1), (second, c1))
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=30.0)
    # the one that came second maps the first's statuses forward (or names A's statuses, which it no longer finds)
    assert 200 in answers
    assert set(answers) <= {200, 400}
    assert _unannounced(desk) == []
    _drain(desk)
    with desk.hub.pool.connection() as connection:
        final = store.topic_workflow(connection, UUID(desk.org), UUID(subject))
    live = {first.id: b1, second.id: c1}
    assert set(_held(desk, tasks)) <= {live[str(final)], None}
    assert _unannounced(desk) == []


def test_a_change_beside_a_running_step_waits_for_its_commit_and_is_carried_out_by_the_next(desk: Desk) -> None:
    """A step that holds its topic's configuration rows, the task rows and - after its append - the global audit lock:
    the change of the topic's workflow waits for the step's commit (the topic's row) and is then taken; the next step
    carries it out."""
    subject, tasks, _new, own = _changed(desk, count=2)
    third, (c1, _c2) = _flow(desk)
    with desk.hub.pool.connection() as connection:
        found = moves.due(connection, desk.hub.clock())
    assert found is not None
    answers: list[Any] = []
    with transaction(desk.hub.pool) as connection:
        assert moves.step(connection, found, desk.hub.clock(), []) == 2
        worker = threading.Thread(target=lambda: answers.append(assign(desk, subject, third.id, {own[0]: c1})))
        worker.start()
        _until_waiting_a_while(desk, "the change beside the step")
        assert worker.is_alive()
    worker.join(timeout=30.0)
    assert [answer.status_code for answer in answers] == [200]
    # the step moved its two tasks to B's status; the change made them wait again, now for C
    assert _held(desk, tasks) == [own[0]] * 2
    assert _row(desk, subject)[:4] == ("running", 0, None, 2)
    assert _unannounced(desk) == []
    _drain(desk)
    assert _held(desk, tasks) == [c1, c1]


def test_a_step_rolled_back_by_a_crash_is_done_again(desk: Desk) -> None:
    subject, tasks, _new, own = _changed(desk, count=2)
    with desk.hub.pool.connection() as connection:
        found = moves.due(connection, desk.hub.clock())
    assert found is not None

    class Crash(Exception):
        pass

    def crashed() -> None:
        with transaction(desk.hub.pool) as connection:
            assert moves.step(connection, found, desk.hub.clock(), []) == 2
            raise Crash

    with pytest.raises(Crash):
        crashed()
    # nothing of the rolled-back step stays: the tasks wait, the move runs
    assert own[0] not in _held(desk, tasks)
    assert _row(desk, subject)[0] == "running"
    _drain(desk)
    assert _held(desk, tasks) == [own[0]] * 2
    # every task has one audit row of its move, never two
    rows = [row for row in audited(desk, "task.fields") if row[2] in tasks and row[3].get("cause")]
    assert sorted(row[2] for row in rows) == sorted(tasks)


@pytest.mark.parametrize("first", ["follow", "move"])
def test_a_sub_task_that_follows_its_parent_ends_where_a_move_in_one_go_takes_it(desk: Desk, first: str) -> None:
    """Two topics of one workflow; a sub-task in the first holds the own status X, its parent moves to the second topic
    (the follow job takes the sub-task along later) and an admin archives X with the successor Y (the moves job moves
    the first topic's tasks later). Whichever job comes first, the sub-task ends in the second topic in Y - where a move
    of both in one go takes it - and its audit rows tell that status: the follow settles a waiting status to its final
    one before it changes the topic (before, a follow that came first left the sub-task in the default status)."""
    flow, (x, y) = _flow(desk)
    source, target = topic(desk), topic(desk)
    for found in (source, target):
        assert assign(desk, found, flow.id).status_code == 200
    _epic, story, sub = tree(desk)
    assert fields(desk, story, {"topic_id": source}).status_code == 200
    followed(desk)
    assert fields(desk, sub, {"status_id": x}).status_code == 200
    assert desk.rows("SELECT topic_id::text, status_id::text FROM hub.task WHERE id = %s", sub) == [(source, x)]
    assert fields(desk, story, {"topic_id": target}).status_code == 200
    gone = next(item for item in flow.statuses if item["status_id"] == x)
    gone["archived"], gone["move_to"] = True, y
    assert flow.put().status_code == 200
    before = len(audited(desk, "task.fields"))
    if first == "follow":
        followed(desk)
        _drain(desk)
    else:
        _drain(desk)
        followed(desk)
    assert desk.rows("SELECT topic_id::text, status_id::text FROM hub.task WHERE id = %s", sub) == [(target, y)]
    rows = [row for row in audited(desk, "task.fields")[before:] if row[2] == sub]
    # one row changes the status; a follow after it names the status it kept (`status_kept`), the same one
    named = [(row[3]["status_id"], STATUS_KEPT in row[3]) for row in rows if "status_id" in row[3]]
    assert named == ([(y, False)] if first == "follow" else [(y, False), (y, True)])
    assert _unannounced(desk) == []


def _archived_beside_a_follow(desk: Desk, count: int) -> tuple[list[str], str, str]:
    """`count` sub-tasks of one story hold the own status X in a first topic; the story moves to a second topic of the
    same workflow and an admin archives X with the successor Y before the follow runs: the sub-tasks, X and Y."""
    flow, (x, y) = _flow(desk)
    source, target = topic(desk), topic(desk)
    for found in (source, target):
        assert assign(desk, found, flow.id).status_code == 200
    _epic, story, first = tree(desk)
    subs = [first, *(task_of(desk, "subtask", story) for _ in range(count - 1))]
    assert fields(desk, story, {"topic_id": source}).status_code == 200
    followed(desk)
    for sub in subs:
        assert fields(desk, sub, {"status_id": x}).status_code == 200
    assert fields(desk, story, {"topic_id": target}).status_code == 200
    gone = next(item for item in flow.statuses if item["status_id"] == x)
    gone["archived"], gone["move_to"] = True, y
    assert flow.put().status_code == 200
    return subs, x, y


def test_the_follow_reads_the_final_status_once_for_sub_tasks_that_hold_the_same_status(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two sub-tasks of one topic hold the same archived status: the follow settles both to its successor with one read
    of that final status (`follow._settled`)."""
    subs, x, y = _archived_beside_a_follow(desk, 2)
    reads: list[tuple[str, ...]] = []
    final_status = store.final_status

    def counted(connection: Any, org: Any, subject: Any, held: Any) -> Any:
        reads.append((str(org), str(subject), str(held)))
        return final_status(connection, org, subject, held)

    monkeypatch.setattr(store, "final_status", counted)
    followed(desk)
    assert [row[2] for row in reads] == [x]
    assert _held(desk, subs) == [y, y]


def test_with_its_reads_of_the_configuration_used_up_the_follow_settles_from_the_last(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reads of the sub-tasks' workflows are bounded (`follow.SETTLE_ROUNDS`): with one read, whose workflows it
    then holds, the follow settles from that read - the sub-task ends in the successor, as with the reads to spare."""
    monkeypatch.setattr(follow, "SETTLE_ROUNDS", 1)
    subs, _x, y = _archived_beside_a_follow(desk, 1)
    followed(desk)
    assert _held(desk, subs) == [y]


# ------------------------------------------------------------------------------------------------------- the rules


def test_the_jobs_rows_are_no_event_of_a_rule_and_a_status_given_meanwhile_is_kept(desk: Desk) -> None:
    old, (a1, _a2) = _flow(desk)
    new, (b1, b2) = _flow(desk)
    subject = topic(desk)
    assert assign(desk, subject, old.id).status_code == 200
    kept, moved = _tasks(desk, subject, a1, 2)
    assert assign(desk, subject, new.id, {a1: b1}).status_code == 200
    # a person gives a waiting task a status of the new workflow before the job comes: it is kept
    assert fields(desk, kept, {"status_id": b2}).status_code == 200
    before = len(audited(desk, "task.fields"))
    _drain(desk)
    assert _held(desk, [kept, moved]) == [b2, b1]
    rows = audited(desk, "task.fields")[before:]
    assert [row[2] for row in rows] == [moved]
    with desk.hub.pool.connection() as connection, connection.cursor(row_factory=dict_row) as cursor:
        audit = cursor.execute(
            "SELECT seq, action, detail, task_id, org_id, result, actor_kind, actor_id, agent_id FROM hub.audit"
            " WHERE task_id = %s AND action = 'task.fields' ORDER BY seq DESC LIMIT 1",
            (moved,),
        ).fetchone()
        assert audit is not None
        assert audit["detail"]["cause"] == "workflow_change"
        assert engine.events_of(connection, audit) == []


# --------------------------------------------------------------------------------------------------- the rollout


def _beside_an_incoming_task(desk: Desk, task: str, subject: str, change: Any) -> list[Any]:
    """`change` - a request - runs while another transaction gives `task` the topic `subject` and keeps its own status
    (as the follow job of a parent's sub-tasks writes it, `agent_hub.workitems.follow`, and every other writer of a
    task's topic), not yet committed; that transaction commits once the request waits for it, and the request answers
    only after that commit. The request's answers."""
    answers: list[Any] = []
    with desk.hub.pool.connection() as mover, mover.transaction():
        mover.execute("UPDATE hub.task SET topic_id = %s WHERE id = %s", (subject, task))
        worker = threading.Thread(target=lambda: answers.append(change()))
        worker.start()
        _until_waiting_a_while(desk, "the change beside the incoming task")
        assert worker.is_alive()
        assert answers == []
    worker.join(timeout=30.0)
    assert not worker.is_alive()
    return answers


def _incoming(desk: Desk) -> tuple[Flow, list[str], str, str]:
    """Two topics of one workflow; a task of the first holds its first own status: the task the other transaction
    gives the second topic (`_beside_an_incoming_task`)."""
    flow, own = _flow(desk)
    source, subject = topic(desk), topic(desk)
    for found in (source, subject):
        assert assign(desk, found, flow.id).status_code == 200
    (task,) = _tasks(desk, source, own[0], 1)
    return flow, own, subject, task


def test_a_change_of_a_topics_workflow_waits_for_a_task_that_comes_in_with_its_own_status(desk: Desk) -> None:
    """A task that comes into a topic and keeps its own status - a live status of the topic's workflow - holds that
    workflow's row `FOR SHARE` until its commit (the trigger `task_workflow_status`, as a status change holds it,
    `agent_hub.workflows.status`): a change of the topic's workflow, which takes the row `FOR UPDATE`, never commits
    beside it - it waits for the task's commit and then records the task's status in the topic's move. Before, the
    change's probe could not see the uncommitted task, recorded no move of its status, and the task kept a status of
    the old workflow that no move named."""
    _flow_a, own, subject, task = _incoming(desk)
    new, (b1, _b2) = _flow(desk)
    answers = _beside_an_incoming_task(desk, task, subject, lambda: assign(desk, subject, new.id, {own[0]: b1}))
    assert [answer.status_code for answer in answers] == [200]
    assert _unannounced(desk) == []
    _drain(desk)
    assert _held(desk, [task]) == [b1]


def test_an_archive_waits_for_a_task_that_comes_in_with_the_status(desk: Desk) -> None:
    """The same for the archive of the status the incoming task keeps: the archive waits for the uncommitted task, and
    after its commit the archive's move names the task's topic."""
    flow, own, subject, task = _incoming(desk)
    gone = next(item for item in flow.statuses if item["status_id"] == own[0])
    gone["archived"], gone["move_to"] = True, own[1]
    answers = _beside_an_incoming_task(desk, task, subject, flow.put)
    assert [answer.status_code for answer in answers] == [200]
    assert _unannounced(desk) == []
    _drain(desk)
    assert _held(desk, [task]) == [own[1]]
