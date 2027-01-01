"""U-HUB-models (ADR-818 section 6, ADR-1191 section 4 "accept and return"; migration
`20261218193348_access_pending`): a change that can change the model access of live sessions writes its fact and one
open row of `hub.access_pending` in its own transaction, and the notification worker decides the sessions right after
the answer, one session per transaction (`agent_hub.models.pending`). `GET /v1/me` counts a person's open rows until
the worker made them; the job `models.access_pending` decides the rows left over. Through the real routes, the real
notification worker and a real PostgreSQL."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterator
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.device.features import CAPACITY_MOVE, MODEL_ACCESS_ORDER, SUBAGENT_RETRY
from agent_hub.jobs import turns
from agent_hub.models import access, jobs, limits, occasions, pending
from agent_hub.models import signals as model_signals
from agent_hub.models.access import SHARED
from agent_hub.notifications import signals as worker
from agent_hub.sessions import model_wake
from agent_hub.sessions.effects import Effects
from agent_hub.stream import publish
from agent_hub.subscriptions import shared
from tests.platform.hub.conftest import real_decisions
from tests.platform.hub.held_lock import brief, held, passes_until, queued
from tests.platform.hub.models.pending_support import drained, left, open_count
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _current, _decide, _further, _log, _session, _settings
from tests.platform.hub.models.test_choice import _record
from tests.platform.hub.models.test_occasions import OWN, SUBSCRIPTION, _mark, _placed
from tests.platform.hub.models.test_review_child import ASTRA, CODEX_RUNTIME, _accepted, _features, _main, _review
from tests.platform.hub.tasks.support import frames, hints

NO_CHILD = {"pending": 0, "oldest_requested_at": None}
ME_NONE = {"pending": 0, "oldest_requested_at": None, "failed": 0, "children": NO_CHILD}


def _now(keys: Keys) -> datetime:
    found: datetime = keys.hub.clock()
    return found


def _me(keys: Keys) -> Any:
    response = keys.bill.scene.writer.browser.get("/v1/me")
    assert response.status_code == 200, response.text
    return response.json()["access_decisions"]


def _waiting(keys: Keys) -> tuple[str, str]:
    """A session of the writer that waits for its used-up own subscription while the organization's subscription is
    free, and that subscription: a change of the writer's fallback moves it (`test_occasions`)."""
    writer = keys.bill.scene.writer.id
    _record(keys, writer, SUBSCRIPTION)
    pooled = _further(keys, keys.bill.scene.reader.id, 20)
    session, _order = _placed(keys)
    _mark(keys, OWN(writer), "exhausted", session, until=_now(keys) + timedelta(hours=2))
    left(
        keys,
        lambda connection, effects: pending.sessions(connection, effects, [UUID(session)], "observation", _now(keys)),
    )
    assert _current(keys, session)[4] is not None  # it waits
    return session, pooled


def test_the_worker_decides_after_the_answer_and_me_shows_it_open_until_then(keys: Keys) -> None:
    """The real path: the settings answer at once with the open decision kept; the worker, held back here by a piece
    of work queued before, decides it after the answer; `GET /v1/me` serves the open count until then."""
    session, pooled = _waiting(keys)
    writer = keys.bill.scene.writer
    assert _me(keys) == ME_NONE
    gate, started = threading.Event(), threading.Event()

    def held(_context: Any) -> None:
        started.set()
        gate.wait(10)

    body = {"model_access": "auto", "model_id": None, "locale": "en"}
    with real_decisions(keys.hub):
        worker.queue(held, worker.DECISIONS)
        assert started.wait(10)
        answered = writer.browser.put(
            "/v1/me/settings", json={**body, "fallback": {"own_to_dfx": True, "operator_to_platform": True}}
        )
        assert answered.status_code == 200, answered.text
        # answered, not decided yet: the order stays, and the person sees the open decision with its request's time
        assert _current(keys, session)[0] == 2
        assert _me(keys) == {**ME_NONE, "pending": 1, "oldest_requested_at": format_time(_now(keys))}
        gate.set()
        worker.wait()
    assert _me(keys) == ME_NONE
    assert _current(keys, session)[1:5] == ("subscription", SHARED, pooled, None)
    assert _log(keys, session)[-1][1] == access.SETTING
    assert model_signals.SUBSCRIBERS[pending.SIGNAL] == [pending.on_pending, model_wake.on_access]


def _elsewhere(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> tuple[str, dict[str, Any]]:
    """A review child of the second program, which an older runner of its parent's device does not start (ADR-1882), so
    it goes to the other one, registered while the worker runs nothing: its start is left open. The child and the
    registration's answer."""
    _accepted(monkeypatch, accepted=True)
    _task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    with monkeypatch.context() as patch:
        patch.setattr(pending, "worker", SimpleNamespace(queue=lambda _work, _lane: None))
        _operation, answer = _review(ops, session, ASTRA)
    return str(answer["child_session_id"]), answer


def _starts(keys: Keys) -> set[str]:
    """The sessions the state of the child's device lists."""
    return {str(item["session_id"]) for item in keys.state(keys.issuer)["sessions"]}


def _hinted(keys: Keys, published: publish.MemoryPublisher, child: str) -> int:
    """How often the child's device got the hint to start it."""
    return hints(published, keys.issuer, "session.start").count({"type": "session.start", "session_id": child})


@pytest.fixture
def published() -> Iterator[publish.MemoryPublisher]:
    """A publisher that records every live frame."""
    recorder = publish.MemoryPublisher()
    previous = publish.set_publisher(recorder)
    yield recorder
    publish.set_publisher(previous)


def test_a_child_on_another_device_is_decided_and_announced_after_the_answer(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, published: publish.MemoryPublisher
) -> None:
    """ADR-1191 section 4: the registration places the child and answers without its access. Until the hub decided it
    the state of its device does not list the child - a runner fails a session without an order - and `GET /v1/me`
    counts the open decision; then the order, the hint `session.start` and the browsers' frame exist and the child is
    listed."""
    child, answer = _elsewhere(keys, monkeypatch)
    assert (answer["child_elsewhere"], answer["child_access"]) == (True, None)
    assert answer["child_model"] == {"model_id": ASTRA, "required": True}
    assert keys.rows("SELECT device_id::text, state FROM hub.session WHERE id = %s", child) == [
        (keys.issuer.id, "requested")
    ]
    assert keys.rows("SELECT 1 FROM hub.session_access WHERE session_id = %s", child) == []
    since = format_time(_now(keys))
    waiting = {"pending": 1, "oldest_requested_at": since}
    assert _me(keys) == {**waiting, "failed": 0, "children": waiting}
    with keys.hub.pool.connection() as connection:  # another person with a platform role sees it as well
        served = pending.open_count(connection, UUID(keys.bill.scene.admin.id), platform=True)
    assert (served["children"], served["all_children"]) == (NO_CHILD, waiting)
    assert child not in _starts(keys)
    assert _hinted(keys, published, child) == 0
    # the parent's device names the wait of the child, and reads its state again once it is over
    _features(keys, keys.device, MODEL_ACCESS_ORDER, CAPACITY_MOVE, CODEX_RUNTIME, SUBAGENT_RETRY)
    assert [item.get("reason") for item in keys.state(keys.device)["remote_children"]] == [pending.UNDECIDED]
    published.clear()
    assert drained(keys) == [child]
    assert keys.device.id in [str(item.audience.id) for item in published.items() if item.frame == "reconcile"]
    assert ["reason" in item for item in keys.state(keys.device)["remote_children"]] == [False]
    assert (_me(keys), open_count(keys)) == (ME_NONE, 0)
    assert _current(keys, child)[1:3] == ("subscription", "own")
    assert [row[1] for row in _log(keys, child)] == [access.CHILD]
    assert _hinted(keys, published, child) == 1
    assert child in [str(frame["session"]["session_id"]) for frame in frames(published, "session")]
    assert child in _starts(keys)
    # a second run of the same work, as after a hub that stopped before it closed the row: the order stays
    left(
        keys,
        lambda connection, effects: pending.sessions(connection, effects, [UUID(child)], access.CHILD, _now(keys)),
    )
    assert _current(keys, child)[0] == 1


def test_a_repeated_registration_answers_the_order_as_it_stands(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """The first answer of a child on another device names no order. A repetition of the registration names none either
    until the hub decided it, then the order the child's device gets, and it leaves no new decision."""
    _accepted(monkeypatch, accepted=True)
    _task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    body = {**ops.request(session, "subagent.request"), "child_model": ASTRA, "child_profile": "review"}

    def answered() -> dict[str, Any]:
        response = ops.register(body)
        assert response.status_code == 200, response.text
        return dict(response.json())

    with monkeypatch.context() as patch:
        patch.setattr(pending, "worker", SimpleNamespace(queue=lambda _work, _lane: None))
        first = answered()
        early = answered()
    assert (first["child_elsewhere"], first["child_access"]) == (True, None)
    assert early == {**first, "replayed": True}
    child = str(first["child_session_id"])
    assert drained(keys) == [child]
    [listed] = [item for item in keys.state(keys.issuer)["sessions"] if item["session_id"] == child]
    assert listed["access"] is not None
    assert answered() == {**early, "child_access": listed["access"]}
    assert (open_count(keys), _current(keys, child)[0]) == (0, 1)


def test_a_child_stopped_before_its_start_gets_no_access(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, published: publish.MemoryPublisher
) -> None:
    """A child that ended between the answer and its start is not started: no order, no hint, and its row closes."""
    child, _answer = _elsewhere(keys, monkeypatch)
    keys.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", child)
    drained(keys)
    assert open_count(keys) == 0
    assert keys.rows("SELECT 1 FROM hub.session_access WHERE session_id = %s", child) == []
    assert _hinted(keys, published, child) == 0


def test_a_childs_start_that_failed_stays_hidden_and_is_tried_again(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed decision leaves nothing half done: the child stays out of its device's state until the job's next try
    decides it."""
    child, _answer = _elsewhere(keys, monkeypatch)

    def refused(*_args: Any, **_options: Any) -> None:
        raise RuntimeError("the hub's own state")

    with monkeypatch.context() as patch:
        patch.setattr(access, "decide_placed", refused)
        assert drained(keys) == []
    assert _me(keys)["failed"] == 1
    assert child not in _starts(keys)
    keys.hub.clock.advance(pending.RETRY_SECONDS)
    assert pending.left_over(keys.hub) == 0  # the other lane's job leaves it alone
    assert pending.children_left_over(keys.hub) == 1
    assert _me(keys) == ME_NONE
    assert child in _starts(keys)
    [job] = [found for found in jobs.JOBS if found.name == "models.access_children"]
    assert (job.interval_seconds, job.run) == (pending.CHILD_JOB_SECONDS, pending.children_left_over)


def test_a_child_waits_for_no_decision_made_again(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """Red before: the first decision of a subagent waited behind every row opened before it. Here the queue is full
    of other rows and the decision of the first one hangs; the child requested after them is decided all the same,
    through the real worker, while every other row is still open."""
    _accepted(monkeypatch, accepted=True)
    _task, session, ops = _main(keys)
    writer = keys.bill.scene.writer.id
    _record(keys, writer, "openai_subscription")
    gate, hangs = threading.Event(), threading.Event()
    real = access.changes

    def slow(*args: Any, **options: Any) -> Any:
        hangs.set()
        gate.wait(60)
        return real(*args, **options)

    with real_decisions(keys.hub):
        try:
            effects = Effects()
            with keys.hub.pool.connection() as connection, connection.transaction():
                pending.sessions(connection, effects, [UUID(session)], access.READING, _now(keys))
                for _ in range(pending.BATCH):
                    pending.task(connection, effects, UUID(uuid7()), access.MODEL, _now(keys), user=UUID(writer))
            others = open_count(keys)
            with monkeypatch.context() as patch:
                patch.setattr(access, "changes", slow)
                effects.flush()
                assert hangs.wait(10)
                _operation, answer = _review(ops, session, ASTRA)
                child = str(answer["child_session_id"])
                assert answer["child_elsewhere"] is True
                ends = time.monotonic() + 10
                while not keys.rows("SELECT 1 FROM hub.session_access WHERE session_id = %s", child):
                    assert time.monotonic() < ends, "the child waits behind the other rows"
                    time.sleep(0.02)
                assert open_count(keys) >= others
                assert not gate.is_set()
                gate.set()
                worker.wait()
        finally:
            gate.set()
    assert open_count(keys) == 0
    assert child in _starts(keys)
    assert model_signals.SUBSCRIBERS[pending.CHILD_SIGNAL] == [pending.on_pending_child]


@pytest.mark.parametrize("later", [False, True], ids=["before the request", "after the request"])
def test_a_login_stored_until_a_childs_first_decision_counts_for_it(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, later: bool
) -> None:
    """A stored own login ends the blocks of the one before. The child's lane does not wait for that row, so it ends
    them itself before it decides the child, whether the login was stored before or after the child was requested, and
    at no time before the store; the row stays open for the live sessions."""
    child, _answer = _elsewhere(keys, monkeypatch)
    writer, kind = keys.bill.scene.writer.id, "openai_subscription"
    key = limits.own_key(writer, "openai")
    _mark(keys, key, "blocked", child)
    keys.hub.clock.advance(1)
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.credential(connection, Effects(), UUID(writer), kind, _now(keys))
        if not later:
            pending.sessions(connection, Effects(), [UUID(child)], access.CHILD, _now(keys))
    pending.children_after_answer(keys.hub)
    assert keys.rows("SELECT ended_at FROM hub.access_limit WHERE access_key = %s", key) == [(_now(keys),)]
    assert _current(keys, child)[1:3] == ("subscription", "own")
    assert keys.rows("SELECT occasion FROM hub.access_pending WHERE decided_at IS NULL") == [("credential",)]


@pytest.mark.parametrize("lasting", [False, True])
def test_a_stored_login_that_cannot_be_looked_at_holds_a_child_for_one_try(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, lasting: bool
) -> None:
    """Review 2 of #4843: the child was decided by the block of the former login although the look at the new one had
    failed. It is tried once more; a failure that lasts does not keep it from its first decision."""
    child, _answer = _elsewhere(keys, monkeypatch)
    writer = keys.bill.scene.writer.id
    _mark(keys, limits.own_key(writer, "openai"), "blocked", child)
    keys.hub.clock.advance(1)
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.credential(connection, Effects(), UUID(writer), "openai_subscription", _now(keys))

    def refused(*_args: Any, **_options: Any) -> list[UUID]:
        raise RuntimeError("the hub's own state")

    decided = "SELECT 1 FROM hub.session_access WHERE session_id = %s"
    with monkeypatch.context() as patch:
        patch.setattr(occasions, "credential_sessions", refused)
        pending.children_after_answer(keys.hub)
        assert keys.rows(decided, child) == []
        assert (_me(keys)["children"]["pending"], _me(keys)["failed"]) == (1, 1)
        keys.hub.clock.advance(pending.RETRY_SECONDS)
        if lasting:
            pending.children_after_answer(keys.hub)
    if not lasting:
        pending.children_after_answer(keys.hub)
        assert _current(keys, child)[1:3] == ("subscription", "own")
    assert keys.rows(decided, child) == [(1,)]
    assert keys.rows("SELECT occasion FROM hub.access_pending WHERE decided_at IS NULL") == [("credential",)]


def _beside_a_login(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> tuple[str, int]:
    """A child whose first decision is open beside a login its owner stored, both due for the job; the child and the
    version of its row."""
    child, _answer = _elsewhere(keys, monkeypatch)
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.credential(connection, Effects(), UUID(keys.bill.scene.writer.id), "openai_subscription", _now(keys))
    keys.hub.clock.advance(pending.GRACE_SECONDS)
    [(pos,)] = keys.rows("SELECT pos FROM hub.access_pending WHERE trigger = %s", access.CHILD)
    return child, int(pos)


TRIED = "SELECT attempts, decided_at IS NULL FROM hub.access_pending WHERE pos = %s"


def test_the_note_of_a_failed_look_does_not_wait_for_the_audit_lock(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-4716 section 7: a child's row that was refused several times waits long for the audit lock, and the look at
    the stored login then fails. Another writer gets the lock before the failure is noted, which needs none. Red
    before: the note waited for that lock as well, was refused, and the row had to begin again."""
    child, pos = _beside_a_login(keys, monkeypatch)
    left_rows = pending.LEFT[pending.CHILDREN]
    for _ in range(4):
        left_rows._refused(pos)
    free = threading.Event()

    def writes() -> None:
        with held(keys.hub.pool):
            free.wait(30)

    other = threading.Thread(target=writes, daemon=True)
    waiting = "SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND NOT granted AND classid = 0 AND objid = %s"

    def refused(*_args: Any, **_options: Any) -> list[UUID]:
        other.start()  # the look holds the lock to its end, and the other writer is next
        ends = time.monotonic() + 20
        while not keys.rows(waiting, AUDIT_LOCK):
            assert time.monotonic() < ends, "the other writer does not queue"
            time.sleep(0.01)
        raise RuntimeError("the hub's own state")

    monkeypatch.setattr(occasions, "credential_sessions", refused)
    try:
        assert brief(lambda: pending.children_left_over(keys.hub)) == 1
        assert other.is_alive()
        assert keys.rows(TRIED, pos) == [(1, True)]
        assert left_rows.left() == {}
    finally:
        free.set()
        other.join(20)
    assert keys.rows("SELECT 1 FROM hub.session_access WHERE session_id = %s", child) == []


def test_a_note_of_a_failed_look_that_is_refused_leaves_the_row_as_it_is(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another transaction holds the row: no attempt counts, and the row comes first in the next pass."""
    _child, pos = _beside_a_login(keys, monkeypatch)

    def refused(*_args: Any, **_options: Any) -> list[UUID]:
        raise RuntimeError("the hub's own state")

    monkeypatch.setattr(occasions, "credential_sessions", refused)
    left_rows = pending.LEFT[pending.CHILDREN]
    with keys.hub.pool.connection() as other, other.transaction():
        other.execute("SELECT 1 FROM hub.access_pending WHERE pos = %s FOR UPDATE", (pos,))
        assert brief(lambda: pending.children_left_over(keys.hub)) == 1
    assert (keys.rows(TRIED, pos), left_rows.left()) == ([(0, True)], {pos: 1})
    assert pending.children_left_over(keys.hub) == 1
    assert (keys.rows(TRIED, pos), left_rows.left()) == ([(1, True)], {})


def test_a_stored_login_is_looked_at_for_a_session_seen_before_it(keys: Keys) -> None:
    """A row of a stored login ends blocks itself, so what the same read of rows saw before it no longer holds: a
    session looked at for an earlier row, without an access because of the block, is decided for the login."""
    writer = keys.bill.scene.writer.id
    _record(keys, writer, SUBSCRIPTION)
    _settings(keys, "subscription")
    session = _session(keys)
    _mark(keys, OWN(writer), "blocked", session)
    _decide(keys, session, _now(keys), applied=True)
    assert _current(keys, session)[1] is None
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.sessions(connection, Effects(), [UUID(session)], access.READING, _now(keys))
        pending.credential(connection, Effects(), UUID(writer), SUBSCRIPTION, _now(keys))
    assert pending.drain(keys.hub) == 2
    assert _current(keys, session)[1:3] == ("subscription", "own")
    assert _log(keys, session)[-1][1] == access.STORED


def test_no_row_is_decided_by_two_drains(keys: Keys) -> None:
    """Red before: the job decided the rows older than the grace once more while the worker was still at them. It
    leaves a lane alone that is being drained, and still takes the other one."""
    writer = UUID(keys.bill.scene.writer.id)
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.owner(connection, Effects(), writer, _now(keys))
    keys.hub.clock.advance(pending.GRACE_SECONDS + 1)
    found: list[int] = []

    def jobs_run() -> None:
        found.append(pending.left_over(keys.hub))
        found.append(pending.children_left_over(keys.hub))

    with pending._DRAINS[pending.DECISIONS]:  # the worker drains the lane
        job = threading.Thread(target=jobs_run)
        job.start()
        job.join(30)
    assert found == [0, 0]
    assert open_count(keys) == 1
    assert pending.left_over(keys.hub) == 1
    assert open_count(keys) == 0


def test_many_readings_look_at_a_waiting_session_once(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """Red before: every row of a reading looked at every waiting session again and read the releases again, so the
    work was rows times sessions. One read of rows looks at a session once and reads the releases once."""
    writer = keys.bill.scene.writer.id
    _settings(keys, "subscription")  # there is none: the session has no access, and its order stays
    session = _session(keys)
    _decide(keys, session, _now(keys), applied=True)
    assert _current(keys, session)[1] is None
    read = [OWN(writer), limits.own_key(writer, "openai"), *(str(uuid7()) for _ in range(3))]
    looked: list[UUID] = []
    released: list[int] = []
    real_changes, real_released = access.changes, shared.released_in

    def changes(connection: Any, found: UUID, *args: Any, **options: Any) -> Any:
        looked.append(found)
        return real_changes(connection, found, *args, **options)

    def released_in(*args: Any, **options: Any) -> Any:
        released.append(1)
        return real_released(*args, **options)

    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.accesses(connection, Effects(), read, access.READING, _now(keys))
        pending.sessions(connection, Effects(), [UUID(session)], access.READING, _now(keys))
    monkeypatch.setattr(access, "changes", changes)
    monkeypatch.setattr(occasions, "released_in", released_in)
    assert pending.drain(keys.hub) == len(read) + 1
    assert looked == [UUID(session)]
    assert released == [1]
    assert open_count(keys) == 0
    # a later fact is looked at again
    keys.hub.clock.advance(1)
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.sessions(connection, Effects(), [UUID(session)], access.READING, _now(keys))
    assert pending.drain(keys.hub) == 1
    assert looked == [UUID(session)] * 2


def test_a_held_audit_lock_neither_holds_the_job_nor_counts_as_a_failure(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, published: publish.MemoryPublisher
) -> None:
    """ADR-4716 section 7: the row the lock left over stays open as it is, without a failed attempt, and the next pass
    decides it once."""
    child, _answer = _elsewhere(keys, monkeypatch)
    keys.hub.clock.advance(pending.GRACE_SECONDS)
    with held(keys.hub.pool):
        assert brief(lambda: pending.children_left_over(keys.hub)) == 1
    left_rows = pending.LEFT[pending.CHILDREN]
    assert (_me(keys)["pending"], _me(keys)["failed"], len(left_rows.left())) == (1, 0, 1)
    assert pending.LEFT[pending.DECISIONS].left() == {}
    assert child not in _starts(keys)
    assert pending.children_left_over(keys.hub) == 1
    assert (_me(keys), left_rows.left(), pending._PART[pending.CHILDREN]) == (ME_NONE, {}, {})
    assert child in _starts(keys)
    assert _hinted(keys, published, child) == 1


def test_the_job_decides_every_session_of_a_row_while_writers_queue_for_the_audit_lock(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, published: publish.MemoryPublisher
) -> None:
    """ADR-4716 section 7: the audit lock is never free and several writers wait for it; the jobs of both lanes decide
    their rows all the same, also a stored login's, which locks its tasks before any decision, the child's start is
    announced once and no row counts a failed attempt."""
    child, _answer = _elsewhere(keys, monkeypatch)
    writer = UUID(keys.bill.scene.writer.id)
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.credential(connection, Effects(), writer, "openai_subscription", _now(keys))
        pending.owner(connection, Effects(), writer, _now(keys))
        # requested after the store, so the child's lane ends the blocks of the former login first
        pending.sessions(connection, Effects(), [UUID(child)], access.CHILD, _now(keys))
    assert open_count(keys) == 3
    keys.hub.clock.advance(pending.GRACE_SECONDS)
    with queued(keys.hub.config.database):
        passes_until(lambda: _me(keys)["children"] == NO_CHILD, lambda: pending.children_left_over(keys.hub))
        passes_until(lambda: open_count(keys) == 0, lambda: pending.left_over(keys.hub))
    assert _me(keys) == ME_NONE
    for lane in (pending.CHILDREN, pending.DECISIONS):
        assert (pending.LEFT[lane].left(), pending._PART[lane], pending._FOUND[lane]) == ({}, {}, {})
    assert child in _starts(keys)
    assert _hinted(keys, published, child) == 1
    assert _current(keys, child)[0] == 1
    assert keys.rows("SELECT max(attempts) FROM hub.access_pending") == [(0,)]


def test_a_row_left_over_goes_on_with_the_sessions_it_did_not_decide(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row of many sessions whose pass ends at a held lock decides only the rest in the next one, so it comes to its
    end however often a lock is held."""
    writer = keys.bill.scene.writer.id
    _record(keys, writer, SUBSCRIPTION)
    first, second = sorted(_placed(keys)[0] for _ in range(2))
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.owner(connection, Effects(), UUID(writer), _now(keys))
    keys.hub.clock.advance(pending.GRACE_SECONDS)
    decided: list[str] = []
    decide_again = access.decide_again

    def once_held(connection: Any, sessions: Any, *args: Any, **options: Any) -> Any:
        decided.extend(str(session) for session in sessions)
        if decided == [first, second]:
            raise psycopg.errors.LockNotAvailable
        return decide_again(connection, sessions, *args, **options)

    monkeypatch.setattr(access, "changes", lambda *_args: True)  # the look before the lock finds a change in each
    monkeypatch.setattr(access, "decide_again", once_held)
    assert pending.left_over(keys.hub) == 1
    assert _me(keys)["pending"] == 1
    assert pending.left_over(keys.hub) == 1
    assert decided == [first, second, second]
    assert (_me(keys), pending._PART[pending.DECISIONS]) == (ME_NONE, {})


def test_a_row_of_many_sessions_stops_between_two_of_them_when_its_pass_is_over(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each session of a row waits for the audit lock by itself, so the pass is over after a second of them and the
    next one goes on: each session is decided once, and no attempt counts as failed."""
    writer = keys.bill.scene.writer.id
    _record(keys, writer, SUBSCRIPTION)
    first, second = sorted(_placed(keys)[0] for _ in range(2))
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.owner(connection, Effects(), UUID(writer), _now(keys))
    keys.hub.clock.advance(pending.GRACE_SECONDS)
    now, refusals, decided = [0.0], [2], list[str]()
    decide_again = access.decide_again

    def slow(connection: Any, sessions: Any, *args: Any, **options: Any) -> Any:
        if refusals[0]:  # so its next waits are longer than the first two, and their time counts
            refusals[0] -= 1
            raise psycopg.errors.LockNotAvailable
        decided.extend(str(session) for session in sessions)
        now[0] += 1.0
        return decide_again(connection, sessions, *args, **options)

    monkeypatch.setattr(turns, "monotonic", lambda: now[0])
    monkeypatch.setattr(access, "changes", lambda *_args: True)  # the look before the lock finds a change in each
    monkeypatch.setattr(access, "decide_again", slow)
    for _ in range(2):
        assert pending.left_over(keys.hub) == 1
    assert (decided, refusals) == ([], [0])
    assert pending.left_over(keys.hub) == 1
    left_rows = pending.LEFT[pending.DECISIONS]
    assert (decided, _me(keys)["pending"], list(left_rows.left().values())) == ([first], 1, [2])
    assert pending.left_over(keys.hub) == 1
    assert decided == [first, second]
    assert (_me(keys), left_rows.left(), pending._PART[pending.DECISIONS]) == (ME_NONE, {}, {})


def test_a_pass_that_waited_long_for_a_stored_login_goes_on_after_it_in_the_next_one(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stored own login locks its tasks before the first session is decided, so its row could wait twice as long as a
    pass may: the pass ends after the first wait, and the next one does not lock the tasks again."""
    writer = keys.bill.scene.writer.id
    _record(keys, writer, SUBSCRIPTION)
    session, _order = _placed(keys)
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.credential(connection, Effects(), UUID(writer), SUBSCRIPTION, _now(keys))
    keys.hub.clock.advance(pending.GRACE_SECONDS)
    now, refusals, locked, looked = [0.0], [2], list[int](), list[UUID]()
    lock_tasks, changes = access.lock_tasks, access.changes

    def slow(*args: Any, **options: Any) -> Any:
        if refusals[0]:
            refusals[0] -= 1
            raise psycopg.errors.LockNotAvailable
        locked.append(1)
        now[0] += 1.0
        return lock_tasks(*args, **options)

    def look(connection: Any, found: UUID, *args: Any, **options: Any) -> Any:
        looked.append(found)
        return changes(connection, found, *args, **options)

    monkeypatch.setattr(turns, "monotonic", lambda: now[0])
    monkeypatch.setattr(access, "lock_tasks", slow)
    monkeypatch.setattr(access, "changes", look)
    for _ in range(3):
        assert pending.left_over(keys.hub) == 1
    assert (locked, looked, _me(keys)["pending"]) == ([1], [], 1)
    monkeypatch.setattr(access, "lock_tasks", lock_tasks)
    assert pending.left_over(keys.hub) == 1
    assert (locked, looked, _me(keys)) == ([1], [UUID(session)], ME_NONE)
    assert (pending.LEFT[pending.DECISIONS].left(), pending._FOUND[pending.DECISIONS]) == ({}, {})


def test_a_row_opened_again_while_it_is_decided_stays_open(keys: Keys) -> None:
    """The worker closes only the version it decided (`pos`): a request that opened the row again meanwhile keeps it
    open, with its own time, for the next drain."""
    writer = UUID(keys.bill.scene.writer.id)
    effects = Effects()
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.owner(connection, effects, writer, _now(keys))
        pending.owner(connection, effects, writer, _now(keys))  # one row, one signal per `Effects`
    assert effects.signals == [(pending.SIGNAL, {})]
    with keys.hub.pool.connection() as connection:
        with connection.transaction():
            [row] = pending.open_rows(connection, None, _now(keys))
        keys.hub.clock.advance(1)
        with connection.transaction():
            pending.owner(connection, Effects(), writer, _now(keys))
        verified = access.platform_once(keys.hub.config.platform_root_key)
        assert pending.decide(keys.hub, connection, row, verified) == []
    assert open_count(keys) == 1
    assert _me(keys) == {**ME_NONE, "pending": 1, "oldest_requested_at": format_time(_now(keys))}
    assert drained(keys) == []
    assert open_count(keys) == 0
    # writing nothing records nothing
    nothing = Effects()
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.sessions(connection, nothing, [], access.READING, _now(keys))
        pending.credential(connection, nothing, writer, "github", _now(keys))
    assert (nothing.signals, open_count(keys)) == ([], 0)


def test_a_failure_is_logged_served_and_tried_again(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Neither a failure to find the sessions nor one of a session's decision reaches the request, which answered
    already: each is logged, the other sessions are decided, and the row stays open with its failed attempt -
    `GET /v1/me` serves it as failed - until its next try, which doubles its wait each time and decides it."""
    session, _pooled = _waiting(keys)
    writer = UUID(keys.bill.scene.writer.id)

    def broken(_connection: Any, _owner: UUID) -> list[UUID]:
        raise RuntimeError("the hub's own state")

    with monkeypatch.context() as patch, caplog.at_level(logging.WARNING, logger="agent_hub.scheduler"):
        patch.setattr(occasions, "owner_sessions", broken)
        assert left(keys, lambda connection, effects: pending.owner(connection, effects, writer, _now(keys))) == []
    failed = [record.getMessage() for record in caplog.records if "pending_failed" in record.getMessage()]
    assert failed == ["access.pending_failed occasion=owner trigger=setting error=RuntimeError"]
    requested = format_time(_now(keys))
    assert _me(keys) == {**ME_NONE, "pending": 1, "oldest_requested_at": requested, "failed": 1}
    # not before its next try, then the same row again: a failing session now, the wait doubles
    assert drained(keys) == []
    keys.hub.clock.advance(pending.RETRY_SECONDS)
    real = access.changes

    def refused(*_args: Any, **_options: Any) -> bool:
        raise RuntimeError("the hub's own state")

    with monkeypatch.context() as patch:
        patch.setattr(access, "changes", refused)
        assert drained(keys) == []
    [(attempts, retry)] = keys.rows("SELECT attempts, retry_at FROM hub.access_pending WHERE decided_at IS NULL")
    assert (attempts, retry) == (2, _now(keys) + timedelta(seconds=2 * pending.RETRY_SECONDS))
    keys.hub.clock.advance(2 * pending.RETRY_SECONDS)
    assert access.changes is real
    assert drained(keys) == [session]
    assert _me(keys) == ME_NONE
    assert pending.retry_at(_now(keys), 30) == _now(keys) + timedelta(seconds=pending.RETRY_MAX_SECONDS)


def test_a_retried_store_keeps_a_block_made_after_it(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """A stored own subscription ends the blocks the hub kept by its store; when its decision is made again later (a
    retry), a block a refusal of the new record made after the store holds."""
    writer = keys.bill.scene.writer.id
    _record(keys, writer, SUBSCRIPTION)
    session, _order = _placed(keys)
    _mark(keys, OWN(writer), "blocked", session)  # before the store: the store ends it
    stored = _now(keys)

    def refused(*_args: Any, **_options: Any) -> bool:
        raise RuntimeError("the hub's own state")

    with monkeypatch.context() as patch:
        patch.setattr(access, "changes", refused)
        left(
            keys,
            lambda connection, effects: pending.credential(connection, effects, UUID(writer), SUBSCRIPTION, stored),
        )
    open_blocks = "SELECT count(*) FROM hub.access_limit WHERE access_key = %s AND ended_at IS NULL"
    assert keys.rows(open_blocks, OWN(writer)) == [(0,)]
    keys.hub.clock.advance(5)
    _mark(keys, OWN(writer), "blocked", session)  # a refusal of the new record, after the store
    keys.hub.clock.advance(pending.RETRY_SECONDS)
    assert drained(keys) == [session]
    assert keys.rows(open_blocks, OWN(writer)) == [(1,)]


def test_a_device_report_and_a_reading_are_served_to_the_person_they_concern(keys: Keys) -> None:
    """The rows of a device's push name the person whose live sessions they concern: the owner of the session it
    reported on, the owner of an own subscription and of a further subscription's record; the key of a
    former token file of the platform, as a row left over from an earlier hub has it, names nobody."""
    writer = keys.bill.scene.writer.id
    session, _pooled = _waiting(keys)
    record = _further(keys, writer, 20)
    keys_read = [OWN(writer), record, "operator:max-01"]
    with keys.hub.pool.connection() as connection, connection.transaction():
        assert pending.owners(connection, keys_read) == {
            OWN(writer): UUID(writer),
            record: UUID(writer),
            "operator:max-01": None,
        }
        pending.sessions(connection, Effects(), [UUID(session)], access.READING, _now(keys))
        pending.accesses(connection, Effects(), keys_read, access.READING, _now(keys))
    rows = keys.rows(
        "SELECT occasion, subject, user_id::text FROM hub.access_pending WHERE decided_at IS NULL ORDER BY pos"
    )
    assert sorted(rows) == sorted(
        [
            ("session", session, writer),
            ("access", OWN(writer), writer),
            ("access", record, writer),
            ("access", "operator:max-01", None),
        ]
    )
    assert _me(keys)["pending"] == 3
    # the row that names nobody is served to the platform's operators (`GET /v1/me` of a user with a platform role)
    with keys.hub.pool.connection() as connection:
        served = pending.open_count(connection, UUID(writer), platform=True)
    assert served["platform"] == {"pending": 1, "oldest_requested_at": format_time(_now(keys)), "failed": 0}
    assert "platform" not in _me(keys)
    drained(keys)
    assert _me(keys) == ME_NONE


def test_the_job_decides_the_rows_left_over_at_a_time_not_long_past(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row whose signal was lost (a hub that stopped after the commit) is the job's once it is older than the
    grace: it is decided then, at the hub's time less the grace - a fresh row at its request's time. Many rows are
    read in batches."""
    session, _pooled = _waiting(keys)
    [(task,)] = keys.rows("SELECT task_id FROM hub.session WHERE id = %s", session)
    asked: list[datetime] = []
    real = access.changes

    def changes(connection: Any, found: UUID, now: datetime, *args: Any) -> Any:
        asked.append(now)
        return real(connection, found, now, *args)

    monkeypatch.setattr(access, "changes", changes)
    requested = _now(keys)
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.task(connection, Effects(), task, access.MODEL, requested, user=UUID(keys.bill.scene.writer.id))
        # further tasks without a live session: more rows than one read takes
        for _ in range(pending.BATCH):
            pending.task(connection, Effects(), UUID(uuid7()), access.MODEL, requested, user=UUID(uuid7()))
    assert pending.left_over(keys.hub) == 0  # the worker's alone while younger than the grace
    keys.hub.clock.advance(pending.GRACE_SECONDS + 50)
    assert pending.left_over(keys.hub) == pending.BATCH + 1
    assert asked == [_now(keys) - timedelta(seconds=pending.GRACE_SECONDS)]
    assert open_count(keys) == 0
    # a fresh row is decided at its request's time
    asked.clear()
    requested = _now(keys)
    keys.hub.clock.advance(2)
    with keys.hub.pool.connection() as connection, connection.transaction():
        pending.task(connection, Effects(), task, access.CONSENT, requested, user=UUID(keys.bill.scene.writer.id))
    assert pending.drain(keys.hub) == 1
    assert asked == [requested]
    [job] = [found for found in jobs.JOBS if found.name == "models.access_pending"]
    assert (job.interval_seconds, job.run) == (pending.JOB_SECONDS, pending.left_over)
