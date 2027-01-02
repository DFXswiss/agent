"""U-HUB-sessions: the hub ends a subagent whose job is done (ADR-4700 point 5 and its amendment PR-5811;
`agent_hub.sessions.finished`, the job `sessions.end_finished`), against a real PostgreSQL.

Every condition of "finished" has its case, on both sides of it: the subagent that is ended and the one that stays. The
review subagent of ADR-4700 point 5 is the first case: the one rule ends it as the coordinator's pass did.

Those cases run the walk of the job (`end_finished`), which judges every resting subagent. The cases of "the events"
run the job itself with its walk held back (`_woken`), so only what an event noted is judged."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub import signals
from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK, AuditRow, append_audit, brief_audit_lock
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.notifications import signals as worker
from agent_hub.notifications import steps
from agent_hub.operations import remote
from agent_hub.operations.remote import CONTROL_HINT
from agent_hub.requests.store import TTL_BY_KIND
from agent_hub.sessions import due, finished, jobs
from agent_hub.sessions import signals as session_signals
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.transitions import record
from agent_hub.stream.publish import MemoryPublisher
from agent_hub.supervision.rules import DELIVERY_BOUND
from agent_hub.terminal import routes as terminal
from tests.platform.hub.tasks.support import Desk, audit_rows

MINUTE = timedelta(minutes=1)
Profile = dict[str, Any] | None
REVIEW: Profile = {"name": "review", "operations": ["review.verdict"], "reads": "all"}
PROFILES: dict[str, Profile] = {
    "development": {"name": "development", "operations": ["github.commit", "github.push"], "reads": "all"},
    "review": REVIEW,
    "read_only": {"name": "read_only", "operations": [], "reads": "all"},
    "merge": {"name": "merge", "operations": ["github.merge"], "reads": "all"},
    "no profile": None,
}
"""The snapshots of the rights profiles; none of them makes a difference."""


@pytest.fixture(autouse=True)
def fresh_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test begins with the cursor, the walks and the notes of a new process."""
    monkeypatch.setattr(finished._Cursor, "last", finished._FIRST)
    for name, value in (("began", None), ("at", None), ("rounds", 0), ("round_at", None), ("ended", ())):
        monkeypatch.setattr(finished._Walk, name, value)
    monkeypatch.setattr(due, "DUE", due.Due())


class Events:
    """The job as the events drive it: which wakes they gave, and the wait each pass asked for."""

    def __init__(self, desk: Desk) -> None:
        self.desk = desk
        self.woken: list[str] = []
        self.waits: list[float] = []

    def woken_by(self, name: str) -> None:
        self.woken.append(name)

    def heard(self) -> list[str]:
        """The wakes since the last call, once every noted event was worked off."""
        worker.wait()
        found, self.woken = self.woken, []
        return found

    def run(self, *, walk: bool = False) -> int:
        """One pass of the job now; without `walk` the safety net has just run, so only the notes are judged."""
        finished._Walk.at = None if walk else time.monotonic()
        return finished.run(self.desk.hub.app.state.hub)

    def after(self, seconds: float) -> None:
        """Let the time pass; the device stays online."""
        self.desk.hub.clock.advance(seconds)
        self.desk.online(self.desk.scene.device)


@pytest.fixture
def events(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> Iterator[Events]:
    found = Events(desk)
    monkeypatch.setattr(session_signals, "wake", found.woken_by)
    monkeypatch.setattr(finished, "next_pass", lambda _name, seconds: found.waits.append(seconds))
    worker.bind(desk.hub.app.state.hub)
    yield found
    worker.wait()
    worker.bind(None)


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
    desk: Desk, session: str, kind: str, state: str, created: datetime, *, ended: datetime | None = None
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
    assert (job.name, job.interval_seconds, job.run) == ("sessions.end_finished", 30.0, finished.run)
    assert (job.wakeable, job.spacing_seconds) == (True, 0.5)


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


@pytest.mark.parametrize("profile", PROFILES)
def test_the_profile_of_a_subagent_makes_no_difference(desk: Desk, profile: str) -> None:
    """Every kind of subagent ends by the same conditions: it stays within the bound and while an operation of it goes
    on, and is ended after that. Red before: one that may commit and push, and one without a profile, stayed."""
    _parent, child, ended = _done(desk, PROFILES[profile])
    assert _pass(desk, _later(desk, ended, DELIVERY_BOUND - MINUTE)) == 0
    _operation(desk, child, "test.run", "executing", ended - MINUTE)
    later = _later(desk, ended)
    assert _pass(desk, later) == 0
    assert _state(desk, child) == ("idle", None)
    desk.execute("DELETE FROM hub.operation WHERE session_id = %s", child)
    assert _pass(desk, later) == 1
    assert _state(desk, child) == ("stopping", "job_done")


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
    ],
)
def test_a_subagent_with_something_open_stays(desk: Desk, case: str) -> None:
    """Each condition alone keeps the subagent that would be ended without it."""
    parent, child, ended = _done(
        desk,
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
        "rejected instruction",
        "failed instruction",
        "expired instruction",
        "rest before a pause",
    ],
)
def test_what_is_over_keeps_no_subagent(desk: Desk, case: str) -> None:
    """The other side of each condition: what ended, was delivered or closed keeps nothing."""
    parent, child, ended = _done(desk)
    after = DELIVERY_BOUND + MINUTE
    if case == "ended operation":
        _operation(desk, child, "test.run", "succeeded", ended - MINUTE, ended=ended)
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
        desk.execute("UPDATE hub.session SET ended_at = %s WHERE id = %s", ended, below)
    elif case == "rejected instruction":
        # the hub or the device refused it: it gives nobody work, whenever it was asked
        _operation(desk, parent, "subagent.instruct", "rejected", ended + DELIVERY_BOUND)
    elif case in ("failed instruction", "expired instruction"):
        # it ended a moment ago and gave nobody work. Red before: its end kept them all for the bound
        state = case.removesuffix(" instruction")
        _operation(desk, parent, "subagent.instruct", state, ended, ended=ended + DELIVERY_BOUND)
    elif case == "rest before a pause":
        # it rested for minutes before the pause suspended it: the pause cut no turn
        _moved(desk, child, "suspended", ended + 5 * MINUTE, "credit_exhausted")
    assert _pass(desk, _later(desk, ended, after)) == 1
    assert _state(desk, child) == ("stopping", "job_done")


@pytest.mark.parametrize("case", ["operation", "subagent of its own"])
def test_an_end_its_runner_wakes_it_with_keeps_a_subagent_for_the_bound(desk: Desk, case: str) -> None:
    """The turn for the result may not have begun yet. Red before: the hub ended the subagent at that very moment."""
    _parent, child, ended = _done(desk)
    told = ended + DELIVERY_BOUND
    if case == "operation":
        _operation(desk, child, "test.run", "succeeded", ended - MINUTE, ended=told)
    else:
        below = _child(desk, child)
        _moved(desk, below, "stopped", told)
        desk.execute("UPDATE hub.session SET ended_at = %s WHERE id = %s", told, below)
    assert _pass(desk, _later(desk, told, MINUTE)) == 0
    assert _state(desk, child)[0] == "idle"
    assert _pass(desk, _later(desk, told)) == 1
    assert _state(desk, child) == ("stopping", "job_done")


@pytest.mark.parametrize("case", ["received", "executing", "ended"])
def test_no_subagent_ends_while_its_parent_instructs_one(desk: Desk, case: str) -> None:
    """The hub cannot read which subagent an instruction is for, so none of that parent ends until it was taken and
    its turn had the time to begin."""
    parent, child, ended = _done(desk)
    told = ended + DELIVERY_BOUND
    if case in ("received", "executing"):
        _operation(desk, parent, "subagent.instruct", case, ended - timedelta(hours=1))
    else:
        _operation(desk, parent, "subagent.instruct", "succeeded", ended - timedelta(hours=1), ended=told)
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
    lock = brief_audit_lock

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
    broken = min(first, second)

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
    assert due.DUE.wait(later) == finished.INTERVAL_SECONDS  # and it is tried again
    monkeypatch.setattr(finished, "record", record)
    assert _pass(desk, later) == 1
    assert {_state(desk, each)[0] for each in (first, second)} == {"stopping"}


def test_a_pass_reads_a_batch_and_the_next_one_goes_on(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The cursor walks the resting subagents in the order of their IDs and begins again after the last one."""
    monkeypatch.setattr(finished, "BATCH", 2)
    parent, first, ended = _done(desk)
    _operation(desk, first, "test.run", "executing", ended)  # a subagent that stays and is read in every round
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


def _working(desk: Desk) -> tuple[str, str]:
    """A main session and a subagent of it in its turn: `(parent, child)`."""
    _task, parent = desk.scene.start_session()
    child = _child(desk, parent)
    _moved(desk, child, "working", desk.hub.clock())
    return parent, child


def test_the_end_of_a_turn_brings_the_end_of_the_subagent(desk: Desk, events: Events) -> None:
    """The bound is no reason to look at an interval: the pass begins when it runs out. Red before: only the next
    pass of every 30 seconds looked, and only when the cursor came by."""
    _parent, child = _working(desk)
    desk.transition(child, "idle")
    assert events.heard() == []  # every pass plans the next one by the notes, so nothing has to begin now
    bound = DELIVERY_BOUND.total_seconds()
    assert due.DUE.wait(desk.hub.clock()) == bound
    events.after(bound - 1)
    assert (events.run(), events.waits) == (0, [1.0])
    events.after(1)
    assert events.run() == 1
    assert _state(desk, child) == ("stopping", "job_done")
    assert due.DUE.wait(desk.hub.clock()) is None


def _emit_end(desk: Desk, session: str) -> None:
    """The signal of an operation of the session that ended (`agent_hub.operations.outbox`)."""
    [(task, org)] = desk.rows("SELECT task_id, org_id FROM hub.session WHERE id = %s", session)
    ids = {"operation_id": uuid7(), "session_id": UUID(session), "task_id": task, "org_id": org}
    assert signals.emit("operation.finished", state="succeeded", **ids) == 0


@pytest.mark.parametrize("case", ["operation", "instruction", "subagent of its own"])
def test_what_wakes_a_subagent_or_its_parent_looks_again_after_the_bound(desk: Desk, events: Events, case: str) -> None:
    """The last open thing of a subagent whose turn ended long ago: the bound counts from the end of that thing."""
    parent, child, _ended = _done(desk)
    below = _child(desk, child) if case == "subagent of its own" else None
    events.after(2 * DELIVERY_BOUND.total_seconds())
    now = desk.hub.clock()
    if below is not None:
        _moved(desk, below, "stopping", now)
        desk.transition(below, "stopped")
    else:
        session, kind = (child, "test.run") if case == "operation" else (parent, "subagent.instruct")
        _operation(desk, session, kind, "succeeded", now - MINUTE, ended=now)
        _emit_end(desk, session)
    assert events.heard() == []
    events.after(DELIVERY_BOUND.total_seconds() - 1)
    assert events.run(walk=True) == 0  # the walk judges it too: the condition keeps it, not the note alone
    events.after(1)
    assert events.run() == 1
    assert _state(desk, child) == ("stopping", "job_done")


def _told(desk: Desk, parent: str, child: str) -> Callable[[], None]:
    ping = str(uuid7())
    now = desk.hub.clock()
    desk.execute(
        "INSERT INTO hub.session_ping (id, session_id, kind, ref, created_at, attempts, next_at)"
        " VALUES (%s, %s, 'subagent.finished', %s, %s, 1, %s)",
        *(ping, parent, child, now, now + timedelta(hours=1)),
    )

    def over() -> None:
        effects = Effects()
        with transaction(desk.hub.pool) as connection:
            steps.told(connection, UUID(parent), [(UUID(ping), steps.SUBAGENT, child, now)], now, effects)
        effects.flush()

    return over


def _reported(desk: Desk, _parent: str, child: str) -> Callable[[], None]:
    now = desk.hub.clock()
    desk.execute(
        "INSERT INTO hub.child_jobs (id, session_id, reported_at) VALUES (%s, %s, %s)", str(uuid7()), child, now
    )

    def over() -> None:
        effects = Effects()
        with transaction(desk.hub.pool) as connection:
            remote.jobs(connection, child, False, now, effects)
            remote.jobs(connection, child, False, now, effects)  # reported again: nothing ended
        assert len(effects.signals) == 1
        effects.flush()

    return over


def _attached(desk: Desk, _parent: str, child: str) -> Callable[[], None]:
    request, detail, now = str(uuid7()), {"session_id": child, "access": "write"}, desk.hub.clock()
    _tunnel(desk, "terminal.connect", request, detail, now)

    def over() -> None:
        _tunnel(desk, "terminal.close", request, {"reason": "client_left", "seconds": 1, "bytes": 0}, now)
        terminal.freed(detail)

    return over


def _away(desk: Desk, _parent: str, _child: str) -> Callable[[], None]:
    device = desk.scene.device
    desk.offline(device)

    def over() -> None:
        assert signals.emit("device.presence", device_id=UUID(device.id), online=0) == 0
        desk.online(device)
        assert signals.emit("device.presence", device_id=UUID(device.id), online=1) == 0

    return over


def _resuming(desk: Desk, _parent: str, child: str) -> Callable[[], None]:
    now = desk.hub.clock()
    _moved(desk, child, "suspended", now)
    _moved(desk, child, "resuming", now)

    def over() -> None:
        desk.transition(child, "idle")

    return over


@pytest.mark.parametrize("keeps", [_told, _reported, _attached, _away, _resuming])
def test_the_end_of_what_kept_a_subagent_ends_it_at_once(
    desk: Desk, events: Events, keeps: Callable[[Desk, str, str], Callable[[], None]]
) -> None:
    """The last open thing of a subagent whose turn ended long ago has no bound of its own: its end wakes the job."""
    parent, child, _ended = _done(desk)
    events.after(2 * DELIVERY_BOUND.total_seconds())
    over = keeps(desk, parent, child)
    due.DUE.note((due.SESSION, UUID(child)), desk.hub.clock())
    assert events.run() == 0
    assert events.heard() == []
    over()
    assert events.heard() == [finished.JOB]
    assert events.run() == 1
    assert _state(desk, child) == ("stopping", "job_done")


def _several(desk: Desk, count: int) -> tuple[str, list[str]]:
    """A main session with `count` finished subagents in the order of their IDs."""
    parent, first, ended = _done(desk)
    children = [first]
    for _ in range(count - 1):
        child = _child(desk, parent)
        _moved(desk, child, "working", ended - MINUTE)
        _moved(desk, child, "idle", ended)
        children.append(child)
    return parent, sorted(children)


@pytest.mark.parametrize("kind", [due.SESSION, due.DEVICE])
def test_a_note_of_many_subagents_is_worked_off_in_batches(
    desk: Desk, events: Events, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    monkeypatch.setattr(finished, "BATCH", 2)
    parent, children = _several(desk, 5)
    events.after(2 * DELIVERY_BOUND.total_seconds())
    key = UUID(parent if kind == due.SESSION else desk.scene.device.id)
    due.DUE.note((kind, key), desk.hub.clock())
    left = []
    for _ in range(3):
        assert events.run() > 0
        left.append([_state(desk, each)[0] for each in children].count("idle"))
    assert left == [3, 1, 0]
    assert events.waits[:2] == [0.0, 0.0]  # the rest of the note is the next pass, at once
    assert events.waits[2] > 1


def test_a_held_lock_leaves_the_noted_subagent_to_a_pass_soon(desk: Desk, events: Events) -> None:
    _parent, child, _ended = _done(desk)
    events.after(2 * DELIVERY_BOUND.total_seconds())
    due.DUE.note((due.SESSION, UUID(child)), desk.hub.clock())
    with transaction(desk.hub.pool) as other:
        other.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
        assert events.run(walk=True) == 0  # nor does the walk wait for the same lock
    assert events.waits == [finished.HELD_SECONDS]
    assert events.run() == 1
    assert _state(desk, child)[0] == "stopping"


@pytest.mark.parametrize("case", ["lost event", "late event", "new process"])
def test_the_safety_net_logs_what_no_event_announced(
    desk: Desk, events: Events, caplog: pytest.LogCaptureFixture, case: str
) -> None:
    """KONZEPT E-105 point 6: what only the walk found is a defect of the event path, unless the event came a moment
    later or may have been lost with the process before."""
    _parent, child, _ended = _done(desk)  # written past the transitions, so nothing was signalled
    events.after(2 * DELIVERY_BOUND.total_seconds())
    if case != "new process":
        finished._Walk.began, finished._Walk.rounds = desk.hub.clock() - 2 * DELIVERY_BOUND, 1
    with caplog.at_level(logging.INFO, logger="agent_hub.sessions"):
        assert events.run(walk=True) == 1
        assert "end_finished." not in caplog.text
        if case == "late event":
            due.DUE.note((due.SESSION, UUID(child)), desk.hub.clock())
        assert events.run() == 0
        events.run()
    said = [(entry.levelname, entry.getMessage()) for entry in caplog.records if "end_finished." in entry.getMessage()]
    assert [(level, text.split(":")[0]) for level, text in said] == {
        "lost event": [("WARNING", f"end_finished.unannounced session={child}")],
        "late event": [],
        "new process": [("INFO", f"end_finished.found session={child}")],
    }[case]


def test_an_end_after_notes_were_dropped_is_logged_as_found_after_an_overflow(
    desk: Desk, events: Events, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The event named the subagent, and its note was dropped at the bound: no defect of the event path. Once the walk
    went round since, an end no event named is one again. Red before: both were logged as unannounced."""
    monkeypatch.setattr(due, "NOTES_MAX", 1)
    parent, children = _several(desk, 1)
    events.after(2 * DELIVERY_BOUND.total_seconds())
    finished._Walk.began, finished._Walk.rounds = desk.hub.clock() - 2 * DELIVERY_BOUND, 1
    now = desk.hub.clock()
    due.DUE.note((due.SESSION, UUID(children[0])), now)
    due.DUE.note((due.SESSION, UUID(str(uuid7()))), now)  # one more than there is room for
    assert due.DUE.dropped()
    with caplog.at_level(logging.INFO, logger="agent_hub.sessions"):
        assert events.run(walk=True) == 1
        assert not due.DUE.dropped()
        late = _child(desk, parent)
        _moved(desk, late, "working", now - 2 * DELIVERY_BOUND)
        _moved(desk, late, "idle", now - DELIVERY_BOUND - MINUTE)
        assert events.run(walk=True) == 1
        events.run()
    said = [entry.getMessage().split(":")[0] for entry in caplog.records if "end_finished." in entry.getMessage()]
    assert said == [f"end_finished.overflow session={children[0]}", f"end_finished.unannounced session={late}"]


def test_a_round_counts_once_the_notes_of_an_earlier_process_fell_due(desk: Desk, events: Events) -> None:
    """The first round that begins `DELIVERY_BOUND` after the start still ends what an earlier process noted."""
    rounds = []
    for after in (0.0, DELIVERY_BOUND.total_seconds() - 1, 1.0, 30.0):
        events.after(after)
        events.run(walk=True)
        rounds.append(finished._Walk.rounds)
    assert rounds == [0, 0, 1, 2]


def test_the_walk_waits_for_its_interval(desk: Desk, events: Events) -> None:
    """A woken pass judges the notes alone; the walk runs at its own distance."""
    _parent, child, _ended = _done(desk)
    events.after(2 * DELIVERY_BOUND.total_seconds())
    assert events.run() == 0
    [wait] = events.waits
    assert finished.INTERVAL_SECONDS - 10 < wait <= finished.INTERVAL_SECONDS
    assert events.run(walk=True) == 1
    assert _state(desk, child)[0] == "stopping"


def test_the_notes_keep_the_later_time_and_their_number(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(due, "NOTES_MAX", 2)
    now = datetime(2027, 1, 2, 12, tzinfo=UTC)
    notes = due.Due()
    one, two, three = ((due.SESSION, UUID(int=number)) for number in (1, 2, 3))
    assert (notes.wait(now), notes.take(now)) == (None, None)
    notes.note(one, now + 2 * MINUTE)
    notes.note(one, now)  # what noted the later time keeps the subagent until then
    assert (notes.wait(now), notes.take(now + MINUTE)) == (120.0, None)
    notes.note(two, now)
    assert notes.take(now) == (two, due.FIRST)
    notes.back(two, now, UUID(int=9))
    notes.back(two, now + MINUTE)  # a note that is there stays
    assert notes.take(now) == (two, UUID(int=9))
    notes.note(two, now)
    notes.note(three, now + MINUTE)
    assert (notes.holds(two), notes.holds(one, two), notes.holds(three)) == (False, True, True)
    assert notes.wait(now + timedelta(hours=1)) == 0.0


def test_a_drop_is_remembered_until_a_round_began_after_it_was_due(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(due, "NOTES_MAX", 1)
    now = datetime(2027, 1, 2, 12, tzinfo=UTC)
    notes = due.Due()
    one, two, three = ((due.SESSION, UUID(int=number)) for number in (1, 2, 3))
    notes.note(one, now)
    assert not notes.dropped()
    notes.note(two, now + MINUTE)
    notes.note(three, now + 2 * MINUTE)
    notes.settled(now + MINUTE)  # a round that began before the last one was due may have passed its subagents
    assert (notes.dropped(), notes.holds(one, two), notes.holds(three)) == (True, False, True)
    notes.settled(now + 2 * MINUTE)
    assert not notes.dropped()


INDEXES = {
    "session_child_rested": "state = ANY (ARRAY['idle'::text, 'suspended'::text])",
    "operation_session_finished": "finished_at IS NOT NULL",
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
