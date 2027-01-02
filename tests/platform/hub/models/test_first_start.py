"""U-HUB-models (#4724): the first start of a child on another device than its parent's waits in no queue of the hub.
The registration decides and announces it in its own transaction (`agent_hub.operations.children.create_child`),
whatever the queue of `hub.access_pending` holds and whatever its worker does; `agent_hub.sessions.first_start` finds a
child whose start is missing all the same. Through the real routes and a real PostgreSQL."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents.combinations import PROGRAM_FAMILIES
from agent_hub.alerts.rules import RULES
from agent_hub.audit.chain import AUDIT_LOCK, brief_audit_lock
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.device.features import CAPACITY_MOVE, MODEL_ACCESS_ORDER, SUBAGENT_RETRY
from agent_hub.models import access, limits, pending
from agent_hub.models.occasions import SUBSCRIPTION
from agent_hub.notifications import signals as worker
from agent_hub.operations import copies
from agent_hub.scheduler import jobs as scheduler_jobs
from agent_hub.scheduler import settings
from agent_hub.sessions import child_retry, first_start, jobs, start_figures
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.start_figures import ORDER, State
from agent_hub.stream import publish
from agent_hub.subscription_kinds import BY_KIND, SUBSCRIPTION_KINDS
from tests.platform.hub.conftest import HubDatabase, real_decisions
from tests.platform.hub.held_lock import passes_until, queued
from tests.platform.hub.lock_waits import LIMIT, STEP, until_waiting, waiting
from tests.platform.hub.models.pending_support import drained, open_count
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _current, _log, _session
from tests.platform.hub.models.test_choice import _record
from tests.platform.hub.models.test_occasions import _mark
from tests.platform.hub.models.test_pinned import _desk
from tests.platform.hub.models.test_review_child import (
    ASTRA,
    CODEX_RUNTIME,
    ROOM,
    _accepted,
    _attempts_of,
    _closed,
    _features,
    _main,
    _refused_review_child,
    _review,
)
from tests.platform.hub.quiet import quiet
from tests.platform.hub.tasks.support import frames, hints
from tests.platform.kind_cases import each_kind

QUEUED = 640
"""Open rows of the queue, as many as production held on 2026-12-31 while children waited."""


@pytest.fixture
def published() -> Iterator[publish.MemoryPublisher]:
    """A publisher that records every live frame."""
    recorder = publish.MemoryPublisher()
    previous = publish.set_publisher(recorder)
    yield recorder
    publish.set_publisher(previous)


@pytest.fixture
def parent(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> tuple[str, Any]:
    """A working session whose review child of the second program goes to the other device, since the older runner of
    its own does not start it (ADR-1882), and the operations of the scene."""
    _accepted(monkeypatch, accepted=True)
    _task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    return session, ops


def _registered(parent: tuple[str, Any]) -> tuple[str, dict[str, Any]]:
    """The child of a new registration and its answer."""
    session, ops = parent
    _operation, answer = _review(ops, session, ASTRA)
    assert answer["child_elsewhere"] is True
    return str(answer["child_session_id"]), answer


def _starts(keys: Keys) -> set[str]:
    """The sessions the state of the child's device lists."""
    return {str(item["session_id"]) for item in keys.state(keys.issuer)["sessions"]}


def _hinted(keys: Keys, published: publish.MemoryPublisher, child: str) -> int:
    """How often the child's device got the hint to start it."""
    return hints(published, keys.issuer, "session.start").count({"type": "session.start", "session_id": child})


def _started_once(keys: Keys, published: publish.MemoryPublisher, child: str) -> None:
    """The child has one decision, one order and one hint, and its device lists it."""
    assert _current(keys, child)[0:3] == (1, "subscription", "own")
    assert [row[1] for row in _log(keys, child)] == [access.CHILD]
    assert _hinted(keys, published, child) == 1
    assert child in _starts(keys)


def _lost(keys: Keys, parent: tuple[str, Any], monkeypatch: pytest.MonkeyPatch, *, queued: bool) -> str:
    """A placed child without an order: `queued` as the hub before #4724 left it, with an open row that nobody was
    told of; else as a defect of the registration would."""

    def left(connection: Any, child: UUID, now: Any, *, trigger: str, effects: Effects) -> None:
        if queued:
            pending.sessions(connection, Effects(), [child], trigger, now)

    with monkeypatch.context() as patch:
        patch.setattr(access, "decide_placed", left)
        patch.setattr(Effects, "hint", lambda *_args: None)
        child, _answer = _registered(parent)
    assert keys.rows("SELECT 1 FROM hub.session_access WHERE session_id = %s", child) == []
    return child


def _lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.name == first_start.LOG.name]


def _fill(keys: Keys) -> None:
    """The queue with `QUEUED` open rows, whose signal reached nobody."""
    with keys.hub.pool.connection() as connection, connection.transaction():
        for _ in range(QUEUED):
            pending.task(connection, Effects(), UUID(uuid7()), access.MODEL, keys.hub.clock(), user=UUID(uuid7()))


def test_the_registration_decides_and_announces_the_child_whatever_the_queue_holds(
    keys: Keys, parent: tuple[str, Any], published: publish.MemoryPublisher
) -> None:
    """Hundreds of open rows and a worker that is stuck in a piece of work: the child has its order, its hint and its
    frame once the registration answered, and left no row in the queue."""
    _fill(keys)
    gate, stuck = threading.Event(), threading.Event()

    def held(_context: Any) -> None:
        stuck.set()
        gate.wait(60)

    with real_decisions(keys.hub):
        try:
            worker.queue(held, worker.DECISIONS)
            assert stuck.wait(10)
            child, answer = _registered(parent)
            assert answer["child_model"] == {"model_id": ASTRA, "required": True}
            assert keys.rows("SELECT device_id::text, state FROM hub.session WHERE id = %s", child) == [
                (keys.issuer.id, "requested")
            ]
            _started_once(keys, published, child)
            [listed] = [item for item in keys.state(keys.issuer)["sessions"] if item["session_id"] == child]
            assert answer["child_access"] == listed["access"]
            assert child in [str(frame["session"]["session_id"]) for frame in frames(published, "session")]
            assert keys.rows("SELECT 1 FROM hub.access_pending WHERE subject = %s", child) == []
            assert open_count(keys) == QUEUED
        finally:
            gate.set()


def test_the_registration_starts_the_child_while_a_subscription_stored_again_is_worked_through(
    keys: Keys, parent: tuple[str, Any], published: publish.MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker is at a session of the owner whose further subscription was stored again: the child starts all the
    same."""
    session, _ops = parent
    [(owner,)] = keys.rows("SELECT owner_id::text FROM hub.session WHERE id = %s", session)
    reached, go_on = threading.Event(), threading.Event()

    def look(*_args: Any) -> bool:
        reached.set()
        assert go_on.wait(60)
        return False

    monkeypatch.setattr(access, "changes", look)
    with real_decisions(keys.hub):
        try:
            effects = Effects()
            with keys.hub.pool.connection() as connection, connection.transaction():
                now = keys.hub.clock()
                pending.credential(connection, effects, UUID(owner), SUBSCRIPTION, now, record=UUID(uuid7()))
            effects.flush()
            assert reached.wait(10)
            child, _answer = _registered(parent)
            _started_once(keys, published, child)
            assert open_count(keys) == 1
        finally:
            go_on.set()


def test_the_registration_starts_the_child_while_a_row_of_the_queue_fails(
    keys: Keys, parent: tuple[str, Any], published: publish.MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, _ops = parent
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.sessions(connection, Effects(), [UUID(session)], access.READING, keys.hub.clock())

    def refused(*_args: Any, **_options: Any) -> None:
        raise RuntimeError("the hub's own state")

    with monkeypatch.context() as patch:
        patch.setattr(access, "changes", refused)
        assert drained(keys) == []
        child, _answer = _registered(parent)
    assert open_count(keys) == 1  # the failed row waits for its next try
    _started_once(keys, published, child)


def test_a_repeated_registration_answers_the_same_order_and_starts_nothing_again(
    keys: Keys, parent: tuple[str, Any], published: publish.MemoryPublisher
) -> None:
    session, ops = parent
    body = {**ops.request(session, "subagent.request"), "child_model": ASTRA, "child_profile": "review"}

    def answered() -> dict[str, Any]:
        response = ops.register(body)
        assert response.status_code == 200, response.text
        return dict(response.json())

    first = answered()
    assert first["child_access"]["kind"] == "subscription"
    assert answered() == {**first, "replayed": True}
    keys.hub.clock.advance(first_start.GRACE_SECONDS + 1)
    assert first_start.run(keys.hub) == 0
    _started_once(keys, published, str(first["child_session_id"]))


@pytest.mark.parametrize("queued", [True, False], ids=["an open row", "no trace"])
def test_a_start_that_got_lost_is_found_and_logged(  # noqa: PLR0917 - the fixtures and the case
    keys: Keys,
    parent: tuple[str, Any],
    published: publish.MemoryPublisher,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    queued: bool,
) -> None:
    """After a restart the first pass starts the child, once, and names it as a defect. Until then no device lists a
    child whose start an open row holds."""
    child = _lost(keys, parent, monkeypatch, queued=queued)
    if queued:
        assert child not in _starts(keys)
    else:
        assert first_start.run(keys.hub) == 0  # it may still be on its way
    assert drained(keys) == []  # the queue never carries a start out
    keys.hub.clock.advance(first_start.GRACE_SECONDS + 1)
    with caplog.at_level(logging.WARNING, logger=first_start.LOG.name):
        assert first_start.run(keys.hub) == 1
        assert first_start.run(keys.hub) == 0
    path = first_start.QUEUE if queued else first_start.MISSING
    assert _lines(caplog) == [f"first_start.recovered session={child} age_seconds=4.0 path={path}"]
    _started_once(keys, published, child)
    assert open_count(keys) == 0


def test_the_pass_runs_at_start_and_every_few_seconds(keys: Keys) -> None:
    """Its run at the start binds what the first registration needs to decide an access."""
    [job] = [found for found in jobs.JOBS if found.name == first_start.JOB]
    assert (job.at_start, job.interval_seconds, job.run) == (True, first_start.JOB_SECONDS, first_start.run)
    settings.unbind()
    assert job.run(keys.hub) == 0
    assert settings.access() is not None


def test_two_that_start_the_same_child_at_once_start_it_once(
    keys: Keys, parent: tuple[str, Any], published: publish.MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    child = _lost(keys, parent, monkeypatch, queued=True)
    settings.bind(keys.hub.config)
    together, answers = threading.Barrier(2), list[bool]()

    def start() -> None:
        effects = Effects()
        together.wait(10)
        with keys.hub.pool.connection() as connection, connection.transaction():
            answers.append(child_retry.begin(connection, UUID(child), keys.hub.clock(), effects))
        effects.flush()

    threads = [threading.Thread(target=start) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert sorted(answers) == [False, True]
    _started_once(keys, published, child)


@pytest.mark.parametrize("joins", [True, False], ids=["same process", "another process"])
def test_a_registration_its_repetition_and_the_net_start_the_child_once(  # noqa: PLR0917 - the fixtures
    keys: Keys,
    parent: tuple[str, Any],
    published: publish.MemoryPublisher,
    monkeypatch: pytest.MonkeyPatch,
    migrated_db: HubDatabase,
    joins: bool,
) -> None:
    """The runner sends the same registration twice at the same moment and the net runs beside both, all of them held
    up at a lock: one child, one decision, one order and one hint. The holder has a connection of its own, since the
    waiting ones and the look at them take every connection of the test's pool.

    A repetition takes one of two ways (`agent_hub.operations.copies`). In the process of the registration that still
    runs it joins that one: it waits without a connection, so one registration and the net wait for the lock, and both
    requests get the one answer. In another process of the hub it is a registration of its own, which the test gets by
    leaving the join out: three wait for the lock, and the database answers the later one as a repetition. A repetition
    that comes after the end is answered by the database in either case."""
    session, ops = parent
    settings.bind(keys.hub.config)
    monkeypatch.setattr(first_start, "GRACE_SECONDS", 0.0)
    monkeypatch.setattr(first_start, "WAITS_MS", (10_000,))
    left = _lost(keys, parent, monkeypatch, queued=True)
    body = {**ops.request(session, "subagent.request"), "child_model": ASTRA, "child_profile": "review"}
    asked: list[None] = []
    join = copies.joined

    async def counted(device: UUID, request: Any, registered: Any) -> Any:
        asked.append(None)
        return await (join(device, request, registered) if joins else registered())

    monkeypatch.setattr(copies, "joined", counted)
    answers: list[dict[str, Any]] = []
    passes: list[int] = []
    threads = [
        *(threading.Thread(target=lambda: answers.append(dict(ops.register(body).json()))) for _ in range(2)),
        threading.Thread(target=lambda: passes.append(first_start.run(keys.hub))),
    ]
    try:
        with migrated_db.admin() as holder, holder.transaction():
            holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
            for thread in threads:
                thread.start()
            if joins:
                until_waiting(keys.hub.pool, 2, what="the registration and the net")
                until = time.monotonic() + LIMIT
                while len(asked) < 2:
                    assert time.monotonic() < until, "the repetition never reached the hub"
                    time.sleep(STEP)
                assert waiting(keys.hub.pool) == 2
            else:
                until_waiting(keys.hub.pool, 3, what="both registrations and the net")
    finally:  # no request of a failed test is left to the end of the hub
        for thread in threads:
            thread.join(30)
    [child] = {str(answer["child_session_id"]) for answer in answers}
    assert sorted(answer.get("replayed", False) for answer in answers) == [False, not joins]
    assert answers[0]["child_access"] == answers[1]["child_access"] is not None
    if joins:  # the one answer, whole
        assert answers[0] == answers[1]
    assert passes == [1]
    late = ops.register(body).json()
    assert (late["replayed"], late["child_session_id"]) == (True, child)
    assert late["child_access"] == answers[0]["child_access"]
    assert len(asked) == 3
    assert not copies._RUNNING
    assert first_start.run(keys.hub) == 0
    for started in (left, child):
        _started_once(keys, published, started)


def test_the_net_waits_longer_after_each_pass_that_did_not_get_the_lock(
    keys: Keys,
    parent: tuple[str, Any],
    published: publish.MemoryPublisher,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The audit lock is granted in the order of the waits, so a net that only ever waits briefly starts nothing under
    load. A pass ends at the first refusal and names every child it leaves."""
    children = [_lost(keys, parent, monkeypatch, queued=True) for _ in range(2)]
    real, waits = brief_audit_lock, list[int]()

    def noted(connection: Any, wait_ms: int) -> None:
        waits.append(wait_ms)
        real(connection, 1)

    monkeypatch.setattr(first_start, "brief_audit_lock", noted)
    with keys.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        with caplog.at_level(logging.WARNING, logger=first_start.LOG.name):
            assert [first_start.run(keys.hub) for _ in range(4)] == [0] * 4
    assert waits == [80, 320, 400, 400]  # none longer than a statement may take
    assert _lines(caplog) == 4 * [f"first_start.held session={child} age_seconds=0.0 path=queue" for child in children]
    assert first_start.run(keys.hub) == 2
    assert first_start.REFUSALS.wait_ms() == 80
    for child in children:
        _started_once(keys, published, child)


def test_a_start_that_finds_the_row_of_its_task_held_changes_nothing_and_the_next_pass_starts_it(  # noqa: PLR0917
    keys: Keys,
    parent: tuple[str, Any],
    migrated_db: HubDatabase,
    published: publish.MemoryPublisher,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The audit lock is free, but another transaction holds the row of the child's task, which the start locks after
    it (`child_retry.begin`). The start waits for it only briefly and is rolled back whole: the row of the queue stays
    open, the child has no decision, no order and no hint, and it is named as held with the wait it has by then. It is
    no refusal of the audit lock, so the next pass waits for that no longer. Once the row is free, a pass starts the
    child, once."""
    child = _lost(keys, parent, monkeypatch, queued=True)
    [(task,)] = keys.rows("SELECT task_id FROM hub.session WHERE id = %s", child)
    keys.hub.clock.advance(4)
    with caplog.at_level(logging.WARNING, logger=first_start.LOG.name):
        with migrated_db.admin() as holder, holder.transaction():
            holder.execute("SELECT 1 FROM hub.task WHERE id = %s FOR NO KEY UPDATE", (task,))
            assert first_start.run(keys.hub) == 0
            assert _lines(caplog) == [f"first_start.held session={child} age_seconds=4.0 path=queue"]
            assert open_count(keys) == 1
            assert keys.rows("SELECT 1 FROM hub.session_access WHERE session_id = %s", child) == []
        assert first_start.REFUSALS.wait_ms() == 80
        assert _hinted(keys, published, child) == 0
        assert child not in _starts(keys)
        caplog.clear()
        assert first_start.run(keys.hub) == 1
    assert _lines(caplog) == [f"first_start.recovered session={child} age_seconds=4.0 path=queue"]
    assert open_count(keys) == 0
    assert first_start.run(keys.hub) == 0
    _started_once(keys, published, child)


def test_a_wait_for_the_lock_that_takes_a_start_over_the_alarm_is_counted(  # noqa: PLR0917 - the fixtures
    keys: Keys,
    parent: tuple[str, Any],
    migrated_db: HubDatabase,
    published: publish.MemoryPublisher,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """#5348: the pass measures a start just below the threshold of the alarm and then waits for the audit lock until
    the start is over it. The start is named with the wait it had when it was decided, so the alarm fires."""
    [rule] = [found for found in RULES if found.id == "agent-hub-start-undecided"]
    monkeypatch.setattr(start_figures, "STATE", State())
    monkeypatch.setattr(first_start, "WAITS_MS", (10_000,))
    child = _lost(keys, parent, monkeypatch, queued=True)
    keys.hub.clock.advance(rule.threshold - 0.5)

    def order() -> float:
        return start_figures.STATE.worst(keys.hub.clock())[ORDER]

    net = threading.Thread(target=first_start.run, args=(keys.hub,))
    with caplog.at_level(logging.WARNING, logger=first_start.LOG.name):
        with migrated_db.admin() as holder, holder.transaction():
            holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
            net.start()
            until_waiting(keys.hub.pool, 1, what="the net")
            assert order() == rule.threshold - 0.5
            keys.hub.clock.advance(1)
        net.join(30)
    assert order() == rule.threshold + 0.5
    assert _lines(caplog) == [f"first_start.recovered session={child} age_seconds=10.5 path=queue"]
    _started_once(keys, published, child)


def test_the_net_starts_a_child_while_writers_queue_for_the_audit_lock(
    keys: Keys, parent: tuple[str, Any], published: publish.MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-4716 section 7: the audit lock is never free and several writers wait for it. The net gets its turn all the
    same, holds its thread no longer than a pass may, and the child is announced once."""
    child = _lost(keys, parent, monkeypatch, queued=True)
    with queued(keys.hub.config.database):
        passes_until(lambda: open_count(keys) == 0, lambda: first_start.run(keys.hub))
    assert first_start.REFUSALS.wait_ms() == 80
    _started_once(keys, published, child)


def test_a_child_that_fails_or_is_held_stops_no_other(
    keys: Keys,
    parent: tuple[str, Any],
    published: publish.MemoryPublisher,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The first child of the pass fails, or no pass gets the lock: each is named, stays out of its device's state and
    is started by a later pass; the other child starts at once."""
    broken = _lost(keys, parent, monkeypatch, queued=True)
    other = _lost(keys, parent, monkeypatch, queued=True)
    real = access.decide_placed

    def refused(connection: Any, child: UUID, now: Any, **options: Any) -> Any:
        return None if str(child) == broken else real(connection, child, now, **options)

    with monkeypatch.context() as patch, caplog.at_level(logging.WARNING, logger=first_start.LOG.name):
        patch.setattr(access, "decide_placed", refused)
        assert first_start.run(keys.hub) == 1
    assert _lines(caplog) == [
        f"first_start.failed session={broken} age_seconds=0.0 path=queue error=Undecided",
        f"first_start.recovered session={other} age_seconds=0.0 path=queue",
    ]
    _started_once(keys, published, other)
    assert broken not in _starts(keys)
    caplog.clear()
    with keys.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        with caplog.at_level(logging.WARNING, logger=first_start.LOG.name):
            assert first_start.run(keys.hub) == 0
    assert _lines(caplog) == [f"first_start.held session={broken} age_seconds=0.0 path=queue"]
    assert first_start.run(keys.hub) == 1
    _started_once(keys, published, broken)


def _login(keys: Keys, kind: str, after: float = 0.0, **columns: Any) -> None:
    """The owner stored the own login of `kind` `after` seconds from now: its open row, which no worker decided yet."""
    at, writer = keys.hub.clock() + timedelta(seconds=after), UUID(keys.bill.scene.writer.id)
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.credential(connection, Effects(), writer, kind, at, **columns)


def _renewed(keys: Keys, session: str, after: float = 0.0) -> str:
    """A block of the owner's own login of the second program, which a request of `session` made, and the login stored
    again since (`_login`); the key of the login."""
    key = limits.own_key(keys.bill.scene.writer.id, "openai")
    _mark(keys, key, "blocked", session)
    _login(keys, "openai_subscription", after)
    return key


def _ends(keys: Keys, key: str) -> list[Any]:
    return [ended for (ended,) in keys.rows("SELECT ended_at FROM hub.access_limit WHERE access_key = %s", key)]


@pytest.mark.parametrize("after", [0.0, 2.0], ids=["before the child", "at a later time than the child's"])
@pytest.mark.parametrize("path", ["the registration", "the net"])
def test_a_login_stored_before_a_child_counts_for_its_first_decision(  # noqa: PLR0917 - the fixtures and the case
    keys: Keys,
    parent: tuple[str, Any],
    published: publish.MemoryPublisher,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    after: float,
) -> None:
    """#5159: a login ends the blocks of the one before from its commit on. Whoever decides a child reads it so and
    writes nothing of it, while another transaction holds the task of another live session of the owner; the end is
    written by the worker alone."""
    session, _ops = parent
    lost = _lost(keys, parent, monkeypatch, queued=True) if path == "the net" else None
    other = _session(keys)
    key = _renewed(keys, session, after)
    with keys.hub.pool.connection() as holder, holder.transaction():
        holder.execute(
            "SELECT 1 FROM hub.task WHERE id = (SELECT task_id FROM hub.session WHERE id = %s) FOR UPDATE", (other,)
        )
        if lost is None:
            child, _answer = _registered(parent)
        else:
            child = lost
            assert first_start.run(keys.hub) == 1
    _started_once(keys, published, child)
    assert _ends(keys, key) == [None]
    assert keys.rows("SELECT occasion FROM hub.access_pending WHERE decided_at IS NULL") == [("credential",)]
    keys.hub.clock.advance(after)
    drained(keys)
    assert (open_count(keys), _ends(keys, key)) == (0, [keys.hub.clock()])


@pytest.mark.parametrize("waits", [False, True], ids=["placed at once", "placed after a wait"])
def test_a_login_stored_before_the_next_attempt_of_a_child_counts_for_it(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, waits: bool
) -> None:
    """#5159: the next attempt of a refused child is decided where it is placed, in the transaction of the refusal
    (`child_retry.start`) or by the sweep (`child_retry.place`). Both see the login as the registration does."""

    def stored(parent: str) -> None:
        _renewed(keys, parent)

    before = stored if not waits else lambda _parent: None
    _task, session, child, other = _refused_review_child(keys, monkeypatch, runs=True, closed=waits, before=before)
    [(attempt, device)] = _attempts_of(keys, child)
    if waits:
        assert device is None
        stored(session)
        _closed(keys, other, closed=False)
        _desk(keys).online(other, ROOM)
        scheduler_jobs.sweep(keys.hub.app.state.hub)
    assert _attempts_of(keys, child) == [(attempt, other.id)]
    assert _current(keys, attempt)[1:3] == ("subscription", "own")
    assert _ends(keys, limits.own_key(keys.bill.scene.writer.id, "openai")) == [None]


@each_kind()
def test_a_block_is_over_for_every_reader_from_the_commit_of_the_login_on(keys: Keys, subscription_kind: str) -> None:
    """#5159: the one read of the limits that hold (`limits.active`) leaves the blocks out that a stored own login of
    the same kind ends, also before the worker wrote their end. A block made after the login holds, and neither the
    login of another kind, nor a further subscription, nor the removal of the login ends any."""
    writer, family = keys.bill.scene.writer.id, BY_KIND[subscription_kind].family
    key = limits.own_key(writer, family if family in PROGRAM_FAMILIES else None)
    session = _session(keys)

    def held() -> int:
        with keys.hub.pool.connection() as connection:
            return len(limits.active(connection, [key], keys.hub.clock()).get(key, []))

    _mark(keys, key, "blocked", session)
    assert held() == 1
    for other in SUBSCRIPTION_KINDS - {subscription_kind}:
        _login(keys, other)
    assert held() == 1
    _login(keys, subscription_kind, record=UUID(uuid7()))
    assert held() == 1
    _login(keys, subscription_kind, removed=True)
    assert held() == 1
    _login(keys, subscription_kind)
    assert (held(), _ends(keys, key)) == (0, [None])
    keys.hub.clock.advance(5)
    _mark(keys, key, "blocked", session)
    assert held() == 1
    drained(keys)
    assert (held(), sorted(ended is None for ended in _ends(keys, key))) == (1, [False, True])


def test_a_start_an_older_hub_left_is_named_to_its_person_and_its_parents_device(
    keys: Keys, parent: tuple[str, Any], published: publish.MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`GET /v1/me` counts it, a person with a platform role sees it of everybody, and the parent's device names the
    wait of the child and reads its state again once it is over."""
    child = _lost(keys, parent, monkeypatch, queued=True)
    none = {"pending": 0, "oldest_requested_at": None}
    waiting = {"pending": 1, "oldest_requested_at": format_time(keys.hub.clock())}

    def served(person: str) -> dict[str, Any]:
        with keys.hub.pool.connection() as connection:
            return pending.open_count(connection, UUID(person), platform=True)

    writer, admin = keys.bill.scene.writer.id, keys.bill.scene.admin.id
    assert (served(writer)["children"], served(writer)["all_children"]) == (waiting, waiting)
    assert (served(admin)["children"], served(admin)["all_children"]) == (none, waiting)
    _features(keys, keys.device, MODEL_ACCESS_ORDER, CAPACITY_MOVE, CODEX_RUNTIME, SUBAGENT_RETRY)
    assert [item.get("reason") for item in keys.state(keys.device)["remote_children"]] == [pending.UNDECIDED]
    published.clear()
    assert first_start.run(keys.hub) == 1
    assert keys.device.id in [str(item.audience.id) for item in published.items() if item.frame == "reconcile"]
    assert ["reason" in item for item in keys.state(keys.device)["remote_children"]] == [False]
    assert (served(writer)["children"], served(writer)["all_children"]) == (none, none)
    _started_once(keys, published, child)


def test_a_child_stopped_before_its_start_gets_no_access(
    keys: Keys, parent: tuple[str, Any], published: publish.MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    child = _lost(keys, parent, monkeypatch, queued=True)
    keys.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", child)
    assert first_start.run(keys.hub) == 0
    assert open_count(keys) == 0
    assert keys.rows("SELECT 1 FROM hub.session_access WHERE session_id = %s", child) == []
    assert _hinted(keys, published, child) == 0


def test_an_order_another_decision_recorded_stays_and_is_announced(
    keys: Keys, parent: tuple[str, Any], published: publish.MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The child's device connected anew before the start was carried out: the hub decided its sessions then."""
    child = _lost(keys, parent, monkeypatch, queued=True)
    settings.bind(keys.hub.config)
    with keys.hub.pool.connection() as connection, connection.transaction():
        access.adopt(connection, UUID(keys.issuer.id), keys.hub.clock())
    before = _current(keys, child)
    assert first_start.run(keys.hub) == 1
    assert _current(keys, child) == before
    assert _hinted(keys, published, child) == 1


def test_the_reads_of_a_pass_use_the_indexes_of_the_open_work(keys: Keys, migrated_db: HubDatabase) -> None:
    """Both reads look at the sessions on their way to a VM and at the open rows alone, never at the hub's history."""
    keys.execute(
        "INSERT INTO hub.access_pending (occasion, subject, trigger, removed, requested_at, decided_at)"
        " SELECT 'session', gen_random_uuid()::text, 'child', false, %s, %s FROM generate_series(1, 2000)",
        keys.hub.clock(),
        keys.hub.clock(),
    )
    quiet(migrated_db, "hub.access_pending")
    with keys.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SET LOCAL enable_seqscan = off")
        connection.execute("SET LOCAL enable_sort = on")
        missing = connection.execute(f"EXPLAIN {first_start.MISSING_SQL}", (keys.hub.clock(),)).fetchall()
        left = connection.execute(f"EXPLAIN {first_start.LEFT_SQL}").fetchall()
    assert any("access_pending_open" in row[0] for row in left), left
    assert not any("Seq Scan" in row[0] for row in missing), missing
    awaited = ("session_vm_awaited", "session_vm_pending")  # both hold only sessions on their way to a VM
    assert any(name in row[0] for name in awaited for row in missing), "\n".join(row[0] for row in missing)
