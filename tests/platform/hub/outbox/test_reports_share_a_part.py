"""U-HUB-outbox-reports-share-a-part (ADR-1191): what a device reports of its operations and sessions shares a part.

Events alternate with operation steps, session transitions and audit rows all the time. A part for each change of the
kind stored four items a push, and a busy device fell minutes behind (production, 2026-12-31). One part now stores
them together (`agent_hub.outbox.process`, rule 2a): the audit lock before the first item, the scope heads last.
"""

from __future__ import annotations

import threading
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub import signals
from agent_hub.attention import store as attention
from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.events.store import send_events
from agent_hub.outbox import parts, process, routes
from agent_hub.sessions.derive import ACCESS_UNAVAILABLE
from agent_hub.sessions.taskstate import settle_all
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.events.support import Json
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import Outbox, item
from tests.platform.hub.tasks.support import frames

ALERT = {"alert": "vm_budget_exceeded", "value": 2}
SEQS = "SELECT id::text, scope_seq FROM hub.event WHERE scope_id = %s ORDER BY scope_seq"


@pytest.fixture
def ops(outbox: Outbox, fleet: Fleet) -> Ops:
    return Ops(outbox, fleet)


@pytest.fixture(autouse=True)
def pushes(monkeypatch: pytest.MonkeyPatch) -> parts.Pushes:
    """The figures from zero on, as after a start of the hub."""
    found = parts.Pushes()
    monkeypatch.setattr(parts, "PUSHES", found)
    return found


def counted(pushes: parts.Pushes) -> dict[int, int]:
    return {number: count for number, count in pushes.snapshot()[0].items() if count}


def step(ops: Ops, seq: int, operation: str, state: str, **extra: Any) -> Json:
    at = ops.outbox.now(-0.01)
    return item(seq, "operation_transition", {"operation_id": operation, "state": state, "at": at, **extra})


def ended(ops: Ops, seq: int, operation: str) -> list[Json]:
    """The three items of an operation: begun, its result, its end that names the result."""
    result = ops.scene.wg_event(ops.device, "operation.result", ref=operation)
    return [
        step(ops, seq, operation, "executing"),
        ops.outbox.event(seq + 1, result),
        step(ops, seq + 2, operation, "succeeded", result_event_id=result["header"]["id"]),
    ]


def test_many_operations_end_in_one_part(ops: Ops, pushes: parts.Pushes) -> None:
    session = ops.session()[1]
    operations = [ops.decide(session)[0] for _ in range(process.REPORTS_MOST // 2)]
    before = len(ops.desk.rows(SEQS, ops.desk.wg))
    items = [one for at, name in enumerate(operations) for one in ended(ops, 3 * at + 1, name)]
    assert ops.outbox.statuses(*items) == [(seq, "ok", None) for seq in range(1, len(items) + 1)]
    assert counted(pushes) == {1: 1}
    for name in operations:
        assert ops.state(name) == "succeeded"
        assert [row[1] for row in ops.transitions(name)][-2:] == ["executing", "succeeded"]
    rows = ops.desk.rows(SEQS, ops.desk.wg)
    assert [seq for _id, seq in rows] == list(range(1, before + len(operations) + 1))
    named = ops.desk.rows("SELECT result_event_id::text FROM hub.operation ORDER BY finished_at, id")
    assert {row[0] for row in named} == {event for event, _seq in rows[before:]}


def test_the_tasks_of_the_steps_of_a_part_are_settled_once_after_the_last(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole hub waits for the audit lock behind which a task is settled: each task once a part, however many steps
    name it, before the scope heads; a refused step settles nothing, and the task ends in the state its rows give."""
    order: list[Any] = []

    def settled(connection: Any, tasks: Any, *args: Any, **options: Any) -> None:
        order.append([str(task) for task in tasks])
        settle_all(connection, tasks, *args, **options)

    def sent(*args: Any, **kwargs: Any) -> Any:
        order.append("heads")
        return send_events(*args, **kwargs)

    monkeypatch.setattr(process, "settle_all", settled)
    monkeypatch.setattr(process, "send_events", sent)
    (first, session), (second, other) = ops.session(), ops.session()
    done = [ops.decide(session)[0] for _ in range(3)]
    begun = ops.decide(other)[0]
    items = [one for at, name in enumerate(done) for one in ended(ops, 3 * at + 1, name)]
    assert {found[1] for found in ops.outbox.statuses(*items, step(ops, 10, begun, "executing"))} == {"ok"}
    assert order == [sorted([first, second]), "heads"]
    assert ops.desk.rows("SELECT DISTINCT state FROM hub.task WHERE id = ANY(%s::uuid[])", [first, second]) == [
        ("working",)
    ]
    order.clear()
    refused = step(ops, 11, done[0], "executing")  # it ended already
    assert ops.outbox.statuses(refused) == [(11, "rejected", "request_invalid")]
    assert order == [[]]


@pytest.fixture
def derived(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """The tasks of every derivation of attention records, in the order of the calls."""
    found: list[list[str]] = []
    real = attention.refresh_all

    def noted(connection: Any, tasks: Any, *args: Any, **options: Any) -> Any:
        found.append(sorted(str(task) for task in tasks))
        return real(connection, tasks, *args, **options)

    monkeypatch.setattr(attention, "refresh_all", noted)
    return found


def states(ops: Ops, task: str) -> list[str]:
    rows = ops.desk.rows("SELECT state FROM hub.task_transition WHERE task_id = %s ORDER BY seq", task)
    return [row[0] for row in rows]


def records(ops: Ops, *tasks: str) -> list[tuple[Any, ...]]:
    found: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT t.state, a.category, a.reason FROM hub.task t JOIN hub.task_attention a ON a.task_id = t.id"
        " WHERE t.id = ANY(%s::uuid[])",
        list(tasks),
    )
    return found


@pytest.mark.parametrize("events", [True, False])
def test_the_tasks_of_the_transitions_of_a_part_are_derived_together(
    ops: Ops, derived: list[list[str]], published: MemoryPublisher, events: bool
) -> None:
    """Derived after every transition, the tasks were two thirds of the time a push held the audit lock the whole hub
    waits for. Each step keeps its frame, which carries the meaning the derivation stored, without a second one."""
    begun = [ops.session() for _ in range(6)]
    tasks, sessions = [task for task, _session in begun], [session for _task, session in begun]
    steps = [ops.outbox.transition(seq, session, "idle") for seq, session in enumerate(sessions, 1)]
    if events:
        steps.append(ops.outbox.output(7, sessions[0]))
    published.clear()
    assert {found[1] for found in ops.outbox.statuses(*steps)} == {"ok"}
    assert derived == [sorted(tasks)]
    assert {row[0] for row in records(ops, *tasks)} == {"idle"}
    sent = [frame["session"] for frame in frames(published, "session")]
    assert [(row["session_id"], row["state"], row["meaning"]["kind"]) for row in sent] == [
        (session, "idle", "rest") for session in sessions
    ]
    assert sorted(frame["task_id"] for frame in frames(published, "task")) == sorted(tasks)


def test_a_turn_that_begins_and_ends_in_one_part_is_not_skipped(ops: Ops, derived: list[list[str]]) -> None:
    """Who waits for the end of a turn learns it also when the device reports its beginning in the same push: every
    state a session of the task took is derived, with the tasks left until then."""
    (task, session), (other, beside) = ops.session(), ops.session()
    assert ops.outbox.statuses(ops.outbox.transition(1, session, "idle")) == [(1, "ok", None)]
    [(before,)] = ops.desk.rows("SELECT seq FROM hub.task_attention WHERE task_id = %s", task)
    derived.clear()
    steps = [
        ops.outbox.transition(2, session, "working"),
        ops.outbox.transition(3, beside, "idle"),
        ops.outbox.transition(4, session, "idle"),
    ]
    assert {found[1] for found in ops.outbox.statuses(*steps)} == {"ok"}
    assert derived == [sorted([task, other]), [task]]
    assert states(ops, task)[-3:] == ["idle", "working", "idle"]
    [(after,)] = ops.desk.rows("SELECT seq FROM hub.task_attention WHERE task_id = %s", task)
    assert after > before


def test_a_refused_transition_leaves_no_task(ops: Ops, derived: list[list[str]]) -> None:
    (task, session), (_other, beside) = ops.session(), ops.session()
    steps = [
        ops.outbox.transition(1, session, "idle"),
        ops.outbox.transition(2, beside, "vm_ready"),  # no step back into the start
        ops.outbox.transition(3, new_id(), "idle"),
    ]
    assert [found[1] for found in ops.outbox.statuses(*steps)] == ["ok", "rejected", "rejected"]
    assert derived == [[task]]


def test_an_item_that_reads_the_derived_task_finds_it(ops: Ops, derived: list[list[str]]) -> None:
    """The tasks left so far are settled before an item whose handler may read them; a read of the platform reads none
    of them, and neither does a step of an operation of another task."""
    (task, session), (other, beside) = ops.session(), ops.session()
    operation = ops.decide(beside)[0]
    derived.clear()
    steps = [
        ops.outbox.transition(1, session, "idle"),
        step(ops, 2, operation, "executing"),
        ops.outbox.audit(3, "runner.alert", ALERT, target_kind="device"),
        ops.outbox.transition(4, beside, "idle"),
    ]
    assert {found[1] for found in ops.outbox.statuses(*steps)} == {"ok"}
    assert derived == [[task], [other]]


@pytest.fixture
def signalled(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """The task and the state of every signal `task.state`, in the order they were sent."""
    found: list[tuple[str, str]] = []
    real = signals.emit

    def noted(name: str, **ids: Any) -> Any:
        if name == "task.state":
            found.append((str(ids["task_id"]), str(ids["state"])))
        return real(name, **ids)

    monkeypatch.setattr(signals, "emit", noted)
    return found


def test_a_step_that_puts_a_rested_task_to_work_again_skips_no_state(
    ops: Ops, derived: list[list[str]], signalled: list[tuple[str, str]]
) -> None:
    """The only working session of a task ends its turn while an accepted operation of it still waits, and the same push
    reports that the operation executes: the task waits in between, and who waits for the end of the turn learns it."""
    (task, session), (other, beside) = ops.session(), ops.session()
    operation = ops.decide(session, "workvm.release")[0]
    before = states(ops, task)
    assert ops.desk.rows("SELECT state FROM hub.task WHERE id = %s", task) == [("working",)]
    derived.clear()
    signalled.clear()
    steps = [
        ops.outbox.transition(1, session, "idle"),
        ops.outbox.transition(2, beside, "idle"),
        step(ops, 3, operation, "executing"),
    ]
    assert {found[1] for found in ops.outbox.statuses(*steps)} == {"ok"}
    assert states(ops, task) == [*before, "pending", "working"]
    assert sorted(signalled) == sorted([(task, "pending"), (other, "idle"), (task, "working")])
    assert [state for name, state in signalled if name == task] == ["pending", "working"]
    assert derived == [sorted([task, other]), [task]]


NO_ACCESS = (
    "INSERT INTO hub.session_access (session_id, seq, wait, cause, applied, decided_at)"
    """ VALUES (%(session)s, 1, '{"until": null, "dfx_choice": false}',"""
    """ jsonb_build_object('trigger', 'timer', 'reason', %(reason)s::text), true, %(at)s)"""
    " ON CONFLICT (session_id) DO UPDATE SET kind = NULL, source = NULL, key = NULL, wait = EXCLUDED.wait,"
    " cause = EXCLUDED.cause"
)
STANDS = {
    "held": "UPDATE hub.session SET wait_until = %(later)s, wait_at = %(at)s WHERE id = %(session)s",
    "interrupted": "UPDATE hub.session SET interrupted_at = %(at)s WHERE id = %(session)s",
    "without an access": NO_ACCESS,
}
"""What keeps a `working` session from working."""


@pytest.mark.parametrize(
    ("stands", "follows", "expected"),
    [
        ("held", "a step", ["pending", "working"]),
        ("held", "another session", ["pending", "working"]),
        # the task waits for another device: an operation that executes does not change that
        ("interrupted", "a step", ["scheduling"]),
        ("interrupted", "another session", ["scheduling", "working"]),
        # the session is no wait; the accepted operation is one
        ("without an access", "a step", ["pending", "working"]),
        ("without an access", "another session", ["idle", "working"]),
    ],
)
def test_what_follows_a_session_that_works_in_name_only_skips_no_state(
    ops: Ops,
    derived: list[list[str]],
    signalled: list[tuple[str, str]],
    *,
    stands: str,
    follows: str,
    expected: list[str],
) -> None:
    """Reviews 2 of #5604 and #5677: a session that is held, interrupted or without an access does not work, also while
    it is `working`. Its resume ends in that state, and the same push reports that its resting subagent works again or
    that an operation of it executes: the task waits or rests in between, and who follows it learns it."""
    task, session = ops.session()
    child = new_id()
    ops.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, id, 1, 'working', created_at"
        " FROM hub.session WHERE id = %s",
        child,
        session,
    )
    ops.scene.sessions[child] = (task, ops.desk.wg)
    if follows == "a step":
        behind = step(ops, 6, ops.decide(child, "workvm.release")[0], "executing")
    else:
        behind = ops.outbox.transition(6, child, "working")
    rests = [
        ops.outbox.transition(1, child, "idle"),
        ops.outbox.transition(2, session, "idle"),
        ops.outbox.transition(3, session, "suspended", "device_restart"),
        ops.outbox.transition(4, session, "resuming"),
    ]
    assert {found[1] for found in ops.outbox.statuses(*rests)} == {"ok"}
    before = states(ops, task)
    assert before[-1] == "starting"
    at = ops.hub.clock()
    values = {"session": session, "at": at, "later": at + timedelta(hours=1), "reason": ACCESS_UNAVAILABLE}
    with ops.hub.pool.connection() as connection, connection.transaction():
        connection.execute(STANDS[stands], values)
    derived.clear()
    signalled.clear()
    assert {found[1] for found in ops.outbox.statuses(ops.outbox.transition(5, session, "working"), behind)} == {"ok"}
    assert states(ops, task) == [*before, *expected]
    assert signalled == [(task, state) for state in expected]
    assert derived == [[task], [task]]


def test_the_steps_behind_the_beginning_of_a_turn_derive_its_task_once_more(ops: Ops, derived: list[list[str]]) -> None:
    """The part derives the task of a session that works again before the first step of an operation of it, and once
    more for all of its steps; the task's states stay those of before."""
    task, session = ops.session()
    operation, other = (ops.decide(session, "workvm.release")[0] for _ in range(2))
    assert ops.outbox.statuses(ops.outbox.transition(1, session, "idle")) == [(1, "ok", None)]
    before = states(ops, task)
    derived.clear()
    steps = [
        ops.outbox.transition(2, session, "working"),
        step(ops, 3, operation, "executing"),
        step(ops, 4, other, "executing"),
    ]
    assert {found[1] for found in ops.outbox.statuses(*steps)} == {"ok"}
    assert derived == [[task], [task]]
    assert states(ops, task) == [*before, "working"]


def test_the_end_of_a_session_derives_its_task_at_once(ops: Ops, derived: list[list[str]]) -> None:
    """What follows an end - the next main session, the carry-over of its prompts - reads the derived task."""
    (task, session), (other, beside) = ops.session(), ops.session()
    steps = [
        ops.outbox.transition(1, beside, "idle"),
        ops.outbox.transition(2, session, "stopping"),
        ops.outbox.transition(3, session, "stopped"),
    ]
    assert {found[1] for found in ops.outbox.statuses(*steps)} == {"ok"}
    assert derived[0] == sorted([task, other])
    assert [task] in derived[1:]
    assert ops.desk.session(session)["state"] == "stopped"


def test_an_event_with_an_audit_row_names_its_seq_beside_a_step(ops: Ops, pushes: parts.Pushes) -> None:
    task, session = ops.session()
    operation = ops.decide(session)[0]
    status = ops.scene.wg_event(ops.device, "session.status", task=task, session=session)
    items = [
        ops.outbox.output(1, session),
        step(ops, 2, operation, "executing"),
        ops.outbox.event(3, status),
        ops.outbox.audit(4, "runner.alert", ALERT, target_kind="device"),
        ops.outbox.output(5, session),
    ]
    assert [found[1] for found in ops.outbox.statuses(*items)] == ["ok"] * 5
    assert counted(pushes) == {1: 1}
    [(seq,)] = ops.desk.rows("SELECT scope_seq FROM hub.event WHERE id = %s", status["header"]["id"])
    [(detail,)] = ops.desk.rows(
        "SELECT detail FROM hub.audit WHERE action = 'event.append' AND target_id = %s", status["header"]["id"]
    )
    assert (detail["kind"], detail["scope_seq"]) == ("session.status", seq)
    rows = ops.desk.rows(SEQS, ops.desk.wg)
    assert [found for _id, found in rows] == list(range(1, len(rows) + 1))


@pytest.mark.parametrize("wrong", ["another operation", "another kind", "behind the step", "unknown"])
def test_a_result_that_does_not_stand_before_its_step_is_refused(ops: Ops, wrong: str) -> None:
    """The event of the part counts as the stored one does: the operation's own result, earlier in the queue."""
    task, session = ops.session()
    operation, other = (ops.decide(session)[0] for _ in range(2))
    if wrong == "another kind":
        event = ops.scene.wg_event(ops.device, "session.status", task=task, session=session)
    else:
        event = ops.scene.wg_event(
            ops.device, "operation.result", ref=other if wrong == "another operation" else operation
        )
    named = new_id() if wrong == "unknown" else event["header"]["id"]
    if wrong == "behind the step":
        items = [step(ops, 1, operation, "succeeded", result_event_id=named), ops.outbox.event(2, event)]
        expected = [(1, "rejected", "request_invalid"), (2, "ok", None)]
    else:
        items = [ops.outbox.event(1, event), step(ops, 2, operation, "succeeded", result_event_id=named)]
        expected = [(1, "ok", None), (2, "rejected", "request_invalid")]
    assert ops.outbox.statuses(*items) == expected
    assert ops.state(operation) == "accepted"


def test_a_refused_event_leaves_its_step_to_a_part_of_its_own(ops: Ops) -> None:
    """The event asks for a reseal: the step that names it is not stored either, and both come again."""
    session = ops.session()[1]
    operation = ops.decide(session)[0]
    result = ops.scene.wg_event(ops.device, "operation.result", ref=operation, epoch=3)
    items = [
        step(ops, 1, operation, "executing"),
        ops.outbox.event(2, result),
        step(ops, 3, operation, "succeeded", result_event_id=result["header"]["id"]),
    ]
    assert [found[1] for found in ops.outbox.statuses(*items)] == ["ok", "reseal"]
    assert (ops.outbox.position(), ops.state(operation)) == (1, "executing")


@pytest.mark.parametrize("reason", ["device_failed", "runner_not_updated"])
def test_an_event_behind_the_end_of_its_session_is_judged_by_the_ended_session(
    ops: Ops, pushes: parts.Pushes, reason: str
) -> None:
    """E7: what a device stamped after its session was moved never reaches the task, also when the end of the session
    stands before it in the same push; what it stamped before the end does, and so does another session's event."""
    session, other = ops.session()[1], ops.session()[1]
    early = [ops.outbox.output(seq, session) for seq in (1, 4)]
    ops.hub.clock.advance(20)
    late = ops.outbox.output(6, session)
    ops.hub.clock.advance(-20)
    items = [
        early[0],
        ops.outbox.transition(2, session, "stopping", reason),
        ops.outbox.transition(3, session, "stopped", reason),
        early[1],
        ops.outbox.output(5, other),
        late,
    ]
    expected = [(seq, "ok", None) for seq in range(1, 6)] + [(6, "rejected", "author_not_writer")]
    assert ops.outbox.statuses(*items) == expected
    assert ops.desk.session(session)["state_reason"] == reason
    [(count,)] = ops.desk.rows("SELECT count(*) FROM hub.event WHERE id = %s", late["body"]["event"]["header"]["id"])
    assert count == 0
    assert counted(pushes) == {2: 1}


def test_an_event_of_another_session_shares_the_part_with_the_end_of_a_session(ops: Ops, pushes: parts.Pushes) -> None:
    session, other = ops.session()[1], ops.session()[1]
    items = [
        ops.outbox.output(1, session),
        ops.outbox.transition(2, session, "stopping"),
        ops.outbox.transition(3, session, "stopped"),
        ops.outbox.output(4, other),
    ]
    assert {found[1] for found in ops.outbox.statuses(*items)} == {"ok"}
    assert counted(pushes) == {1: 1}


def test_a_part_with_events_takes_a_bounded_number_of_reports(outbox: Outbox, pushes: parts.Pushes) -> None:
    session = outbox.session()[1]
    alerts = [
        outbox.audit(seq, "runner.alert", ALERT, target_kind="device") for seq in range(2, process.REPORTS_MOST + 3)
    ]
    assert outbox.ok(outbox.output(1, session), *alerts)["acked_through"] == len(alerts) + 1
    assert counted(pushes) == {2: 1}


def test_a_push_with_steps_waits_for_the_audit_lock_without_a_head_or_an_operation(ops: Ops) -> None:
    """While another writer holds the audit lock the push holds neither the scope head nor the row of its operation:
    a registration, which takes the audit lock first, can never wait for the push that waits for it."""
    session = ops.session()[1]
    operation = ops.decide(session)[0]
    items = [ops.outbox.output(1, session), *ended(ops, 2, operation)]
    answers: list[int] = []
    waiting = threading.Thread(target=lambda: answers.append(ops.outbox.push(*items).status_code))
    pool = ops.hub.pool
    with pool.connection() as other, other.transaction():
        other.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        waiting.start()
        until_waiting(pool, what="the push (for the audit lock)")
        with pool.connection() as beside, beside.transaction():
            beside.execute("SELECT seq FROM hub.scope_head WHERE scope_id = %s FOR UPDATE NOWAIT", (ops.desk.wg,))
            beside.execute("SELECT id FROM hub.operation WHERE id = %s FOR UPDATE NOWAIT", (operation,))
    waiting.join(30)
    assert (answers, ops.state(operation)) == ([200], "succeeded")


def test_registrations_and_reports_at_once_end_without_a_deadlock(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    session = ops.session()[1]
    started = [ops.decide(session)[0] for _ in range(8)]
    pushed = [ended(ops, 3 * at + 1, name) for at, name in enumerate(started)]
    bodies = [ops.request(session) for _ in range(8)]
    failed: list[BaseException] = []
    run = process.process

    def noted(*args: Any, **kwargs: Any) -> Any:
        try:
            return run(*args, **kwargs)
        except psycopg.errors.DeadlockDetected as error:
            failed.append(error)
            raise

    monkeypatch.setattr(routes, "process", noted)

    def register() -> None:
        try:
            for body in bodies:
                assert ops.register(body).json() == {"state": "accepted"}
        except BaseException as error:  # reported below
            failed.append(error)

    beside = threading.Thread(target=register)
    beside.start()
    for items in pushed:
        assert {found[1] for found in ops.outbox.statuses(*items)} == {"ok"}
    beside.join(60)
    assert failed == []
    assert {ops.state(name) for name in started} == {"succeeded"}
    rows = ops.desk.rows(SEQS, ops.desk.wg)
    assert [seq for _id, seq in rows] == list(range(1, len(rows) + 1))
