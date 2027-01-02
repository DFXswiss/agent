"""U-HUB-sessions: the hub ends a subagent whose job is done (ADR-4700 point 5 and its amendment PR-5811;
`agent_hub.sessions.finished`, the job `sessions.end_finished`), against a real PostgreSQL.

Every condition of "finished" has its case, on both sides of it: the subagent that is ended and the one that stays. The
review subagent of ADR-4700 point 5 is the first case: the one rule ends it as the coordinator's pass did."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK, AuditRow, append_audit
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.operations.remote import CONTROL_HINT
from agent_hub.requests.store import TTL_BY_KIND
from agent_hub.sessions import finished, jobs
from agent_hub.stream.publish import MemoryPublisher
from agent_hub.supervision.rules import DELIVERY_BOUND
from tests.platform.hub.tasks.support import Desk, audit_rows

MINUTE = timedelta(minutes=1)
Profile = dict[str, Any] | None
REVIEW: Profile = {"name": "review", "operations": [], "reads": "all"}
"""The snapshot of a profile that allows no operation of the class `write`."""
WRITER: Profile = {"name": "development", "operations": ["github.commit", "github.push"], "reads": "all"}
PROFILES: dict[str, Profile] = {
    "may write": WRITER,
    "no profile": None,
    "profile without operations": {"name": "review", "reads": "all"},
}
"""The profiles of the cases that are named by theirs."""


@pytest.fixture(autouse=True)
def fresh_cursor(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test begins with the cursor of a new process."""
    monkeypatch.setattr(finished._Cursor, "last", finished._FIRST)


def _pass(desk: Desk, now: datetime) -> int:
    return finished.end_finished(SimpleNamespace(pool=desk.hub.pool, clock=lambda: now))


def _child(desk: Desk, parent: str, profile: Profile = REVIEW) -> str:
    """A `working` subagent of `parent` on its device, with the snapshot of its rights profile."""
    child = str(uuid7())
    desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at, agent_profile) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, id, depth + 1, 'working',"
        " created_at, %s::jsonb FROM hub.session WHERE id = %s",
        child,
        None if profile is None else json.dumps(profile),
        parent,
    )
    return child


def _moved(desk: Desk, session: str, state: str, at: datetime, reason: str | None = None) -> None:
    """The session is in `state` since `at`: its row and the transition of that time."""
    desk.execute("UPDATE hub.session SET state = %s, state_reason = %s WHERE id = %s", state, reason, session)
    desk.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at) SELECT %s,"
        " COALESCE(max(seq), 0) + 1, %s, %s, %s, %s FROM hub.session_transition WHERE session_id = %s",
        session,
        state,
        reason,
        at,
        at,
        session,
    )


def _done(
    desk: Desk, profile: Profile = REVIEW, *, worked: bool = True, reason: str | None = None
) -> tuple[str, str, datetime]:
    """A main session and a subagent of it whose turn ended at the returned time, regularly unless a `reason` names
    why (not `worked`: it came to rest without a turn): `(parent, child, ended)`."""
    _task, parent = desk.scene.start_session()
    now: datetime = desk.hub.clock()
    child = _child(desk, parent, profile)
    if worked:
        _moved(desk, child, "working", now)
    _moved(desk, child, "idle", now + MINUTE, reason)
    return parent, child, now + MINUTE


def _state(desk: Desk, session: str) -> tuple[str, str | None]:
    [(state, reason)] = desk.rows("SELECT state, state_reason FROM hub.session WHERE id = %s", session)
    return str(state), reason


def _operation(
    desk: Desk, session: str, kind: str, state: str, created: datetime, ended: datetime | None = None
) -> None:
    desk.execute(
        "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
        " created_at, finished_at) SELECT %s, org_id, wg_id, task_id, id, device_id, owner_id, %s, %s, %s, %s"
        " FROM hub.session WHERE id = %s",
        str(uuid7()),
        kind,
        state,
        created,
        ended,
        session,
    )


def _tunnel(desk: Desk, action: str, request: str, detail: dict[str, Any], at: datetime) -> None:
    """An audit row of a terminal tunnel, as the relay writes it (`agent_hub.vnc.routes.auditor`)."""
    row = AuditRow(
        at=at,
        actor_kind="user",
        actor_id=UUID(desk.scene.writer.id),
        action=action,
        result="ok",
        device_id=UUID(desk.scene.device.id),
        target_kind="device_request",
        target_id=request,
        detail=detail,
    )
    with transaction(desk.hub.pool) as connection:
        append_audit(connection, row)


def _later(desk: Desk, ended: datetime, after: timedelta = DELIVERY_BOUND + MINUTE) -> datetime:
    """The time `after` the turn end, with the device heard of a moment before."""
    later = ended + after
    desk.online(desk.scene.device, seen=later)
    return later


def test_the_job_is_registered() -> None:
    [job] = [job for job in jobs.JOBS if job.name == finished.JOB]
    assert (job.name, job.interval_seconds, job.run) == ("sessions.end_finished", 30.0, finished.end_finished)


def test_a_subagent_whose_job_is_done_is_ended(desk: Desk, published: MemoryPublisher) -> None:
    """Red on the old state: only the coordinator's pass ended a review, and only in a task with that mode in a
    workgroup the hub leads; this task has neither."""
    parent, child, ended = _done(desk)
    published.clear()
    assert _pass(desk, _later(desk, ended)) == 1
    assert _state(desk, child) == ("stopping", finished.REASON)
    assert _state(desk, parent)[0] == "working"
    [(actor, _actor_id, target, detail)] = audit_rows(desk, "session.stopping")
    assert (actor, target, detail["reason"]) == ("hub", child, "job_done")
    hints = [item for item in published.items() if item.frame == CONTROL_HINT]
    assert [(str(item.audience.id), dict(item.data)) for item in hints] == [
        (desk.scene.device.id, {"session_id": child, "action": "stop"})
    ]
    shown = desk.session(child)
    assert (shown["state"], shown["state_reason"]) == ("stopping", "job_done")
    assert _pass(desk, _later(desk, ended, DELIVERY_BOUND + 2 * MINUTE)) == 0  # it is ending: no second row
    assert len(audit_rows(desk, "session.stopping")) == 1


def test_the_bound_counts_from_the_end_of_the_turn(desk: Desk) -> None:
    """A subagent suspended in between is ended by the time of its turn end, not of its suspension."""
    _parent, child, ended = _done(desk)
    assert _pass(desk, _later(desk, ended, DELIVERY_BOUND - MINUTE)) == 0
    assert _state(desk, child)[0] == "idle"
    _moved(desk, child, "suspended", ended + DELIVERY_BOUND)
    assert _pass(desk, _later(desk, ended)) == 1
    assert _state(desk, child) == ("stopping", "job_done")


def test_a_subagent_below_a_subagent_is_ended_and_a_main_session_never(desk: Desk) -> None:
    parent, child, ended = _done(desk)
    below = _child(desk, child)
    _moved(desk, below, "working", ended)
    _moved(desk, below, "idle", ended + MINUTE)
    _moved(desk, parent, "working", ended - 2 * MINUTE)
    _moved(desk, parent, "idle", ended + MINUTE)
    later = _later(desk, ended + MINUTE)
    # the subagent in the middle has a living subagent of its own: only the lowest one ends in this pass
    assert _pass(desk, later) == 1
    assert [_state(desk, each)[0] for each in (parent, child, below)] == ["idle", "idle", "stopping"]


@pytest.mark.parametrize(
    "case",
    [
        "works",
        "never worked",
        "refused turn",
        "continuation waits",
        "cut by a pause",
        "operation",
        "reported job",
        "job in a work VM",
        "undelivered ping",
        "terminal",
        "parent ended",
        "parent ending",
        "offline",
        "no device",
        "may write",
        "no profile",
        "profile without operations",
    ],
)
def test_a_subagent_with_something_open_stays(desk: Desk, case: str) -> None:
    """Each condition alone keeps the subagent that would be ended without it."""
    parent, child, ended = _done(
        desk,
        PROFILES.get(case, REVIEW),
        worked=case != "never worked",
        reason="model_rate_limit" if case == "refused turn" else None,
    )
    expected = "idle"
    if case == "works":
        _moved(desk, child, "working", ended + MINUTE)
        expected = "working"
    elif case == "continuation waits":
        desk.execute("UPDATE hub.session SET retry_wait_until = %s WHERE id = %s", ended + timedelta(hours=1), child)
    elif case == "cut by a pause":
        _moved(desk, child, "suspended", ended + timedelta(seconds=5), "credit_exhausted")
        expected = "suspended"
    elif case == "operation":
        _operation(desk, child, "test.run", "executing", ended - MINUTE)
    elif case == "reported job":
        desk.execute(
            "INSERT INTO hub.child_jobs (id, session_id, reported_at) VALUES (%s, %s, %s)", str(uuid7()), child, ended
        )
    elif case == "job in a work VM":
        desk.execute(
            "INSERT INTO hub.workvm_assignment (vm_id, session_id, device_id, ts, role, executing)"
            " VALUES ('work-1', %s, %s, %s, 'session', true)",
            child,
            desk.scene.device.id,
            ended + DELIVERY_BOUND,
        )
    elif case == "undelivered ping":
        desk.execute(
            "INSERT INTO hub.session_ping (id, session_id, kind, ref, created_at, attempts, next_at)"
            " VALUES (%s, %s, 'subagent.finished', %s, %s, 1, %s)",
            *(str(uuid7()), parent, child, ended, ended + DELIVERY_BOUND + timedelta(hours=1)),
        )
    elif case == "terminal":
        _tunnel(desk, "terminal.connect", str(uuid7()), {"session_id": child, "access": "write"}, ended)
    elif case == "parent ended":
        _moved(desk, parent, "stopped", ended)
    elif case == "parent ending":
        _moved(desk, parent, "stopping", ended)
    later = _later(desk, ended)
    if case == "offline":
        desk.offline(desk.scene.device)
    elif case == "no device":
        desk.execute("UPDATE hub.session SET device_id = NULL WHERE id = %s", child)
    assert _pass(desk, later) == 0
    assert _state(desk, child)[0] == expected
    assert audit_rows(desk, "session.stopping") == []


@pytest.mark.parametrize(
    "case",
    [
        "ended operation",
        "ended job",
        "old sample of a work VM",
        "idle work VM",
        "delivered ping",
        "closed terminal",
        "terminal of an expired request",
        "ended subagent of its own",
        "rest before a pause",
    ],
)
def test_what_is_over_keeps_no_subagent(desk: Desk, case: str) -> None:
    """The other side of each condition: what ended, was delivered or closed keeps nothing."""
    parent, child, ended = _done(desk)
    after = DELIVERY_BOUND + MINUTE
    if case == "ended operation":
        _operation(desk, child, "test.run", "succeeded", ended - MINUTE, ended)
    elif case == "ended job":
        desk.execute(
            "INSERT INTO hub.child_jobs (id, session_id, reported_at, ended_at) VALUES (%s, %s, %s, %s)",
            *(str(uuid7()), child, ended - MINUTE, ended),
        )
    elif case in ("old sample of a work VM", "idle work VM"):
        desk.execute(
            "INSERT INTO hub.workvm_assignment (vm_id, session_id, device_id, ts, role, executing)"
            " VALUES ('work-1', %s, %s, %s, 'session', %s)",
            child,
            desk.scene.device.id,
            ended if case == "old sample of a work VM" else ended + DELIVERY_BOUND,
            case == "old sample of a work VM",
        )
    elif case == "delivered ping":
        desk.execute(
            "INSERT INTO hub.session_ping (id, session_id, kind, ref, created_at, attempts, delivered_at)"
            " VALUES (%s, %s, 'subagent.finished', %s, %s, 1, %s)",
            *(str(uuid7()), parent, child, ended, ended + MINUTE),
        )
    elif case == "closed terminal":
        request = str(uuid7())
        _tunnel(desk, "terminal.connect", request, {"session_id": child, "access": "read"}, ended)
        _tunnel(desk, "terminal.close", request, {"reason": "client_left", "seconds": 60, "bytes": 0}, ended + MINUTE)
    elif case == "terminal of an expired request":
        _tunnel(desk, "terminal.connect", str(uuid7()), {"session_id": child, "access": "write"}, ended)
        after = TTL_BY_KIND[finished.TERMINAL] + MINUTE
    elif case == "ended subagent of its own":
        below = _child(desk, child)
        _moved(desk, below, "stopped", ended)
    elif case == "rest before a pause":
        # it rested for minutes before the pause suspended it: the pause cut no turn
        _moved(desk, child, "suspended", ended + 5 * MINUTE, "credit_exhausted")
    assert _pass(desk, _later(desk, ended, after)) == 1
    assert _state(desk, child) == ("stopping", "job_done")


@pytest.mark.parametrize("case", ["received", "executing", "created", "ended"])
def test_no_subagent_ends_while_its_parent_instructs_one(desk: Desk, case: str) -> None:
    """The hub cannot read which subagent an instruction is for, so none of that parent ends until it was taken and
    its turn had the time to begin."""
    parent, child, ended = _done(desk)
    told = ended + DELIVERY_BOUND
    if case in ("received", "executing"):
        _operation(desk, parent, "subagent.instruct", case, ended - timedelta(hours=1))
    elif case == "created":
        _operation(desk, parent, "subagent.instruct", "rejected", told)
    else:
        _operation(desk, parent, "subagent.instruct", "succeeded", ended - timedelta(hours=1), told)
    _operation(desk, parent, "subagent.stop", "executing", told)  # another type keeps nothing
    assert _pass(desk, _later(desk, told, 3 * MINUTE)) == 0
    assert _state(desk, child)[0] == "idle"
    still = case in ("received", "executing")
    assert _pass(desk, _later(desk, told, DELIVERY_BOUND + MINUTE)) == (0 if still else 1)
    assert _state(desk, child)[0] == ("idle" if still else "stopping")


def test_an_instruction_that_arrives_before_the_locks_keeps_the_subagent(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The judgement is made once more under the locks of the task and the subagent: an instruction stored after the
    pass read its subagents, before the end takes its first lock, keeps the subagent."""
    parent, child, ended = _done(desk)
    later = _later(desk, ended)
    lock = finished.brief_audit_lock

    def instructed(connection: Any) -> None:
        _operation(desk, parent, "subagent.instruct", "accepted", later)
        lock(connection)

    monkeypatch.setattr(finished, "brief_audit_lock", instructed)
    assert _pass(desk, later) == 0
    assert _state(desk, child)[0] == "idle"


def test_a_subagent_whose_task_is_gone_is_left(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    _parent, child, ended = _done(desk)
    monkeypatch.setattr(finished, "lock_task", lambda _connection, _task: None)
    assert _pass(desk, _later(desk, ended)) == 0
    assert _state(desk, child)[0] == "idle"


@pytest.mark.parametrize("held", ["audit lock", "row"])
def test_a_lock_another_writer_holds_leaves_the_subagent_to_the_next_pass(desk: Desk, held: str) -> None:
    """The pass waits for no lock longer than a moment, and its cursor stays, so the next pass reads the same
    subagents."""
    _parent, child, ended = _done(desk)
    later = _later(desk, ended)
    with transaction(desk.hub.pool) as other:
        if held == "audit lock":
            other.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
        else:
            other.execute("SELECT 1 FROM hub.session WHERE id = %s FOR NO KEY UPDATE", (child,))
        assert _pass(desk, later) == 0
        assert _state(desk, child)[0] == "idle"
    assert finished._Cursor.last == finished._FIRST
    assert _pass(desk, later) == 1
    assert _state(desk, child)[0] == "stopping"


def test_a_failure_of_one_subagent_stops_no_other(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    parent, first, ended = _done(desk)
    second = _child(desk, parent)
    _moved(desk, second, "working", ended - MINUTE)
    _moved(desk, second, "idle", ended)
    broken, record = min(first, second), finished.record

    def failing(connection: Any, task: Any, session: Any, *args: Any, **values: Any) -> None:
        if str(session.id) == broken:
            raise RuntimeError("an invented failure")
        record(connection, task, session, *args, **values)

    monkeypatch.setattr(finished, "record", failing)
    later = _later(desk, ended)
    with caplog.at_level(logging.ERROR, logger="agent_hub.sessions"):
        assert _pass(desk, later) == 1
    assert [entry.getMessage() for entry in caplog.records if "end_finished.failed" in entry.getMessage()] == [
        f"end_finished.failed session={broken} error=RuntimeError"
    ]
    assert sorted(_state(desk, each)[0] for each in (first, second)) == ["idle", "stopping"]
    monkeypatch.setattr(finished, "record", record)
    assert _pass(desk, later) == 1
    assert {_state(desk, each)[0] for each in (first, second)} == {"stopping"}


def test_a_pass_reads_a_batch_and_the_next_one_goes_on(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The cursor walks the resting subagents in the order of their IDs and begins again after the last one."""
    monkeypatch.setattr(finished, "BATCH", 2)
    parent, first, ended = _done(desk, WRITER)  # a subagent that stays and is read in every round
    others = []
    for _ in range(2):
        child = _child(desk, parent)
        _moved(desk, child, "working", ended - MINUTE)
        _moved(desk, child, "idle", ended)
        others.append(child)
    resting = sorted([first, *others])
    later = _later(desk, ended)
    ended_by_pass = [_pass(desk, later)]
    assert str(finished._Cursor.last) == resting[1]
    ended_by_pass.append(_pass(desk, later))
    assert finished._Cursor.last == finished._FIRST
    assert sum(ended_by_pass) == 2
    assert {_state(desk, each)[0] for each in others} == {"stopping"}
    assert _state(desk, first)[0] == "idle"
    assert _pass(desk, later) == 0  # the next round reads the one that stays, alone
    assert finished._Cursor.last == finished._FIRST


def test_a_pass_without_a_resting_subagent_reads_nothing_more(desk: Desk) -> None:
    desk.scene.start_session()
    assert _pass(desk, desk.hub.clock()) == 0
    assert finished._Cursor.last == finished._FIRST


INDEXES = {
    "session_child_rested": "state = ANY (ARRAY['idle'::text, 'suspended'::text])",
    "operation_instruct": "type = 'subagent.instruct'::text",
    "workvm_assignment_executing": "WHERE executing",
    "audit_terminal_connect": "action = 'terminal.connect'::text",
    "audit_terminal_close": "action = 'terminal.close'::text",
}
"""The partial indexes of the job's migration, each with the predicate whose literals a statement repeats."""


def test_the_indexes_of_the_job_are_built_and_valid(owner: psycopg.Connection[Any]) -> None:
    """Each was built outside a transaction (`CONCURRENTLY`), so a build that failed would leave it invalid."""
    found = {
        str(name): (bool(valid), str(definition))
        for name, valid, definition in owner.execute(
            "SELECT c.relname, i.indisvalid, pg_get_indexdef(i.indexrelid) FROM pg_index i"
            " JOIN pg_class c ON c.oid = i.indexrelid JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE n.nspname = 'hub' AND c.relname = ANY(%s)",
            (list(INDEXES),),
        ).fetchall()
    }
    assert sorted(found) == sorted(INDEXES)
    for name, predicate in INDEXES.items():
        valid, definition = found[name]
        assert valid, name
        assert predicate in definition, definition
