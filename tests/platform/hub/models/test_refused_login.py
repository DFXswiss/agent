"""U-HUB-models (ADR-4686): a login the model provider refused gives one notification to the person who can renew it,
however many tasks wait for it, and those tasks go on by themselves once it is renewed - for every kind of subscription
alike. The case of task 01a2c87d (a revoked login of 2026-12-31) is the first test. Against a real PostgreSQL."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.db.pool import transaction
from agent_hub.models import limits, pending, refused_login
from agent_hub.models import signals as model_signals
from agent_hub.models.access import SHARED, Order
from agent_hub.notifications import signals as worker
from agent_hub.scheduler import settings
from agent_hub.sessions import model_wake
from agent_hub.subscriptions import need
from tests.platform.hub.conftest import real_decisions
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.held_lock import brief, held
from tests.platform.hub.models.pending_support import drained
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _further
from tests.platform.hub.models.test_limits import _observe, _placed
from tests.platform.hub.models.test_own_new_login import _new_version, _stored
from tests.platform.kind_cases import each_kind

LOGIN = refused_login.REASON
BELOW = "UPDATE hub.session SET depth = 1, parent_session_id = %s, agent_path = '1' WHERE id = %s"
"""A session becomes a subagent of another one."""


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    """The configuration of the decisions bound, and the job at its first page."""
    settings.bind(keys.hub.config)
    model_wake._Cursor.last = model_wake._FIRST
    yield
    settings.unbind()
    model_wake.LOGINS.clear()
    model_wake.CHILDREN.clear()


def _run(keys: Keys) -> dict[str, int]:
    return model_wake.logins(keys.hub.app.state.hub)


def _listed(keys: Keys, fleet: Fleet) -> list[dict[str, Any]]:
    """The continuations the device is to hand now."""
    answer = fleet.client(keys.device).get("/v1/device/notices")
    assert answer.status_code == 200, answer.text
    return [item for item in answer.json()["notices"] if item["kind"] == "supervision"]


def _stopped(keys: Keys, session: str) -> None:
    keys.bill.meter.desk.transition(session, "idle", LOGIN)


def _told(keys: Keys) -> list[tuple[Any, ...]]:
    return keys.rows(
        "SELECT recipient_id::text, ref FROM hub.notification WHERE kind = %s ORDER BY created_at, id", need.KIND
    )


def _record_id(keys: Keys, owner: str) -> str:
    return str(keys.rows("SELECT id::text FROM hub.credential WHERE owner_id = %s AND is_primary", owner)[0][0])


def _steps(keys: Keys) -> list[tuple[Any, ...]]:
    return keys.rows("SELECT session_id::text, event FROM hub.model_wake ORDER BY session_id::text, at, id")


def _on_own(keys: Keys, kind: str, count: int = 2) -> list[str]:
    """`count` sessions of the writer that work on the writer's own subscription of `kind`."""
    keys.kind = kind
    keys.bill.meter.subscribe(keys.bill.scene.writer)
    found = []
    for _n in range(count):
        session, order = _placed(keys)
        assert order == Order("subscription", "own")
        found.append(session)
    _settled(keys)
    return found


def _settled(keys: Keys) -> None:
    """The login was stored so long ago that no request still carries its former token (`limits.REACH`)."""
    keys.hub.clock.advance(limits.REACH.total_seconds() + 1)


@each_kind()
def test_a_revoked_login_is_one_notice_and_its_tasks_go_on_once_it_is_renewed(
    keys: Keys, fleet: Fleet, subscription_kind: str
) -> None:
    writer = keys.bill.scene.writer.id
    sessions = _on_own(keys, subscription_kind)
    assert _observe(keys, sessions[0], "401") == ("ok", None)
    drained(keys)
    for session in sessions:
        _stopped(keys, session)
    expected = [(writer, f"manual:{_record_id(keys, writer)}:provider_refused")]
    assert _run(keys) == {}
    assert _told(keys) == expected  # one, not one per task
    keys.hub.clock.advance(400)
    assert _run(keys) == {}  # no wait helps a refused login: nothing is continued on it
    keys.execute("UPDATE hub.notification SET read_at = %s", keys.hub.clock())
    assert _run(keys) == {}
    assert _told(keys) == expected  # read, and the login is still the refused one: not told again
    _new_version(keys, writer, subscription_kind)
    _stored(keys, writer, subscription_kind)
    settings.bind(keys.hub.config)
    for _event in range(2):  # a second event of the same renewal writes nothing
        model_wake.after_access(keys.hub.app.state.hub)
    assert _steps(keys) == [(session, "planned") for session in sorted(sessions)]
    keys.hub.clock.advance(61)
    handed = []
    for _session in sessions:  # one after the other: they share the login
        [notice] = _listed(keys, fleet)
        assert "a refused login" in notice["text"]
        keys.bill.meter.desk.transition(notice["session_id"], "working", "platform_prompt")
        handed.append(notice["session_id"])
    assert sorted(handed) == sorted(sessions)
    assert _listed(keys, fleet) == []
    assert _told(keys) == expected


LIMITED = (
    "INSERT INTO hub.access_limit (id, access_key, kind, at, until, org_id, session_id, device_id, created_at)"
    " SELECT gen_random_uuid(), %s, 'exhausted', %s, %s, s.org_id, s.id, s.device_id, %s FROM hub.session s"
    " WHERE s.id = %s"
)


@each_kind()
def test_no_continuation_starts_before_the_known_end_of_a_limit(
    keys: Keys, fleet: Fleet, subscription_kind: str
) -> None:
    """The limit is known when the continuation is planned, or only once it is due."""
    context = keys.hub.app.state.hub
    [session] = _on_own(keys, subscription_kind, 1)
    with transaction(keys.hub.pool) as connection:
        key = model_wake.accesses(connection, [UUID(session)])[UUID(session)]
    ends = keys.hub.clock() + timedelta(hours=2)
    now = keys.hub.clock()
    keys.execute(LIMITED, key, now, ends, now, session)
    keys.bill.meter.desk.transition(session, "idle", "model_rate_limit")
    keys.hub.clock.advance(30)
    assert model_wake.run(context) == {"planned": 1}
    [(due,)] = keys.rows("SELECT due_at FROM hub.model_wake WHERE session_id = %s", session)
    assert ends <= due <= ends + timedelta(seconds=60)
    keys.hub.clock.advance((due - keys.hub.clock()).total_seconds())
    now = keys.hub.clock()
    keys.execute(LIMITED, key, now, now + timedelta(minutes=15), now, session)
    assert _listed(keys, fleet) == []
    keys.hub.clock.advance(900)
    assert [notice["session_id"] for notice in _listed(keys, fleet)] == [session]


@each_kind()
def test_a_login_the_hub_does_not_count_as_blocked_is_told_after_the_runners_own_time(
    keys: Keys, subscription_kind: str
) -> None:
    writer = keys.bill.scene.writer.id
    [session] = _on_own(keys, subscription_kind, 1)
    _stopped(keys, session)
    keys.hub.clock.advance(300)
    assert _run(keys) == {}
    assert _told(keys) == []
    keys.hub.clock.advance(31)
    assert _run(keys) == {}
    assert _told(keys) == [(writer, f"manual:{_record_id(keys, writer)}:provider_refused")]


def _unread(keys: Keys) -> list[bool]:
    """Per notice of a refused login, oldest first, whether it is still open."""
    found = keys.rows("SELECT read_at IS NULL FROM hub.notification WHERE kind = %s ORDER BY created_at, id", need.KIND)
    return [row[0] for row in found]


@each_kind()
def test_the_notice_ends_with_the_renewal_and_a_later_refusal_is_told_anew(keys: Keys, subscription_kind: str) -> None:
    writer = keys.bill.scene.writer.id
    [session] = _on_own(keys, subscription_kind, 1)
    assert _observe(keys, session, "401") == ("ok", None)
    drained(keys)
    _stopped(keys, session)
    assert _run(keys) == {}
    assert _run(keys) == {}
    assert _unread(keys) == [True]  # the login is still the refused one
    keys.hub.clock.advance(60)
    _new_version(keys, writer, subscription_kind)
    _stored(keys, writer, subscription_kind)
    settings.bind(keys.hub.config)
    model_wake.after_access(keys.hub.app.state.hub)
    assert _unread(keys) == [False]
    _settled(keys)
    keys.bill.meter.desk.transition(session, "working", "platform_prompt")
    _stopped(keys, session)
    keys.hub.clock.advance(331)
    for _look in range(2):
        _run(keys)
        assert _unread(keys) == [False, True]
    assert _told(keys) == [(writer, f"manual:{_record_id(keys, writer)}:provider_refused")] * 2


def test_an_open_notice_of_the_former_login_holds_no_new_one(keys: Keys) -> None:
    """The renewed login is refused before the hub looked at the notice of the former one: one stays open."""
    writer = keys.bill.scene.writer.id
    [session] = _on_own(keys, keys.kind, 1)
    _stopped(keys, session)
    keys.hub.clock.advance(331)
    _run(keys)
    assert _unread(keys) == [True]
    keys.hub.clock.advance(1)  # the renewal comes after the notice; one of the same instant would count as told for it
    _new_version(keys, writer)
    keys.hub.clock.advance(1)
    keys.bill.meter.desk.transition(session, "working", "platform_prompt")
    _stopped(keys, session)
    stop = refused_login.Stop(UUID(session), keys.hub.clock())
    keys.hub.clock.advance(331)
    with transaction(keys.hub.pool) as connection:
        assert len(refused_login.tell(connection, stop, keys.hub.clock(), waited=True) or []) == 1
    assert _unread(keys) == [False, True]


def test_a_login_that_answers_again_ends_its_notice_and_continues_its_task(keys: Keys) -> None:
    """Nobody wrote the login: a reading or an answered request ended the block of the provider."""
    writer = keys.bill.scene.writer.id
    [session] = _on_own(keys, keys.kind, 1)
    assert _observe(keys, session, "401") == ("ok", None)
    _stopped(keys, session)
    _run(keys)
    keys.hub.clock.advance(400)
    now = keys.hub.clock()
    with transaction(keys.hub.pool) as connection:
        assert not refused_login.renewed(connection, UUID(session), now - timedelta(seconds=400), now)
    keys.execute("UPDATE hub.access_limit SET ended_at = %s, ended_by = 'success' WHERE kind = 'blocked'", now)
    with transaction(keys.hub.pool) as connection:
        assert refused_login.close(connection, now) == 1
        assert refused_login.close(connection, now) == 0
        assert refused_login.renewed(connection, UUID(session), now - timedelta(seconds=400), now)
        stop = refused_login.Stop(UUID(session), now - timedelta(seconds=400))
        assert refused_login.tell(connection, stop, now, waited=True) == []
    assert _told(keys) == [(writer, f"manual:{_record_id(keys, writer)}:provider_refused")]


def test_a_failing_close_is_logged(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def failing(*_args: Any) -> None:
        raise RuntimeError("planned to fail")

    monkeypatch.setattr(refused_login, "close", failing)
    with caplog.at_level(logging.ERROR, logger="agent_hub.sessions.model_wake"):
        assert _run(keys) == {}
    assert "model_wake close failed" in caplog.text


@each_kind()
def test_a_login_renewed_right_after_the_refusal_tells_nobody(keys: Keys, subscription_kind: str) -> None:
    [session] = _on_own(keys, subscription_kind, 1)
    _stopped(keys, session)
    keys.hub.clock.advance(5)
    _new_version(keys, keys.bill.scene.writer.id, subscription_kind)
    keys.hub.clock.advance(400)
    assert _run(keys) == {"planned": 1}
    assert _told(keys) == []


@each_kind()
def test_the_owner_of_a_shared_subscription_is_the_one_who_is_told(keys: Keys, subscription_kind: str) -> None:
    keys.kind = subscription_kind
    owner = keys.bill.scene.reader.id
    record = _further(keys, owner, 20)
    session, order = _placed(keys)
    assert order == Order("subscription", SHARED, record)
    _settled(keys)
    _stopped(keys, session)
    keys.hub.clock.advance(331)
    assert _run(keys) == {}
    assert _told(keys) == [(owner, f"manual:{record}:provider_refused")]


def test_a_renewal_wakes_through_the_notification_worker(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """The event path: `access.pending` queues the look behind the decisions of the worker, page by page."""
    sessions = _on_own(keys, keys.kind)
    for session in sessions:
        _stopped(keys, session)
    keys.hub.clock.advance(30)
    _new_version(keys, keys.bill.scene.writer.id)
    monkeypatch.setattr(model_wake, "PAGE_LIMIT", 1)
    with real_decisions(keys.hub.app.state.hub):
        model_wake.on_access("access.pending", {})
        worker.wait()
    assert _steps(keys) == [(session, "planned") for session in sorted(sessions)]


def test_the_look_after_a_change_of_an_access_waits_for_its_decisions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both run on the thread of the decisions made again, in the order they were queued: on another one the look could
    read the orders from before the decision."""
    queued: list[tuple[Any, str]] = []
    with monkeypatch.context() as patch:
        patch.setattr(pending, "worker", worker)  # not the one of the test hub, which runs the work at once
        patch.setattr(worker, "queue", lambda work, lane="": queued.append((work, lane)))
        for subscriber in model_signals.SUBSCRIBERS[pending.SIGNAL]:
            subscriber(pending.SIGNAL, {})
    assert queued == [(pending.after_answer, worker.DECISIONS), (model_wake.after_access, worker.DECISIONS)]


@each_kind()
def test_the_refused_login_of_a_subagent_alone_is_told_once(keys: Keys, subscription_kind: str) -> None:
    """Its task goes on working, so no job finds it standing still: the refusal itself tells the person, once per login
    and not once per subagent. A main session is told of by its task's record."""
    writer = keys.bill.scene.writer.id
    main, child = _on_own(keys, subscription_kind)
    context = keys.hub.app.state.hub
    assert _observe(keys, child, "401") == ("ok", None)
    drained(keys)
    model_wake.tell_child(context, UUID(child))  # still a main session
    assert _told(keys) == []
    keys.execute(BELOW, main, child)
    with real_decisions(context):
        for _refusal in range(2):
            model_wake.on_refused("session.login_refused", {"session_id": child})
        worker.wait()
    assert _told(keys) == [(writer, f"manual:{_record_id(keys, writer)}:provider_refused")]
    model_wake.tell_child(context, UUID(int=1))  # a session that is gone


def test_a_held_notice_lock_neither_holds_the_worker_nor_loses_the_notice(keys: Keys) -> None:
    """ADR-4716 section 7: the notices of a subagent and of a standing task are left over within a moment, on the event
    path and in the job, and the next pass of the job writes the one notice."""
    writer = keys.bill.scene.writer.id
    main, child = _on_own(keys, keys.kind)
    context = keys.hub.app.state.hub
    assert _observe(keys, child, "401") == ("ok", None)
    drained(keys)
    keys.execute(BELOW, main, child)
    _stopped(keys, main)
    ref = f"manual:{_record_id(keys, writer)}:provider_refused"
    with transaction(keys.hub.pool) as connection:
        connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (refused_login.NOTICE_LOCK, ref))
        brief(lambda: model_wake.tell_child(context, UUID(child)))
        assert [stop.session for stop in model_wake.CHILDREN.left()] == [UUID(child)]
        assert brief(lambda: _run(keys)) == {}
    assert _told(keys) == []
    assert (len(model_wake.LOGINS.left()), list(model_wake.CHILDREN.left().values())) == (1, [2])
    assert _run(keys) == {}
    assert _told(keys) == [(writer, ref)]
    assert (model_wake.LOGINS.left(), model_wake.CHILDREN.left()) == ({}, {})


def test_a_held_audit_lock_leaves_the_renewed_task_to_the_next_pass(keys: Keys) -> None:
    [session] = _on_own(keys, keys.kind, 1)
    _stopped(keys, session)
    keys.hub.clock.advance(5)
    _new_version(keys, keys.bill.scene.writer.id)
    keys.hub.clock.advance(400)
    with held(keys.hub.pool):
        brief(lambda: model_wake.after_access(keys.hub.app.state.hub))
    assert _steps(keys) == []
    assert len(model_wake.LOGINS.left()) == 1
    assert _run(keys) == {"planned": 1}
    assert _steps(keys) == [(session, "planned")]


def test_a_failing_notice_of_a_subagent_is_logged(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    main, child = _on_own(keys, keys.kind)
    keys.execute(BELOW, main, child)

    def failing(*_args: Any, **_options: Any) -> None:
        raise RuntimeError("planned to fail")

    monkeypatch.setattr(refused_login, "tell", failing)
    with caplog.at_level(logging.ERROR, logger="agent_hub.sessions.model_wake"):
        model_wake.tell_child(keys.hub.app.state.hub, UUID(child))
    assert f"model_wake tell session_id={child} failed" in caplog.text


def test_a_failing_notice_is_logged(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    [session] = _on_own(keys, keys.kind, 1)
    _stopped(keys, session)

    def failing(*_args: Any) -> None:
        raise RuntimeError("planned to fail")

    monkeypatch.setattr(refused_login, "stop_of", failing)
    with caplog.at_level(logging.ERROR, logger="agent_hub.sessions.model_wake"):
        assert _run(keys) == {}
    assert "model_wake tell task_id=" in caplog.text


def test_what_is_no_renewed_login(keys: Keys) -> None:
    """A session without an order, a task that stands still for nothing, and an access no record serves."""
    [session] = _on_own(keys, keys.kind, 1)
    now = keys.hub.clock()
    stop = refused_login.Stop(UUID(session), now)
    with transaction(keys.hub.pool) as connection:
        assert not refused_login.renewed(connection, UUID(int=1), now, now)
        assert refused_login.stop_of(connection, UUID(int=1)) is None
        assert refused_login.tell(connection, refused_login.Stop(UUID(int=1), now), now, waited=True) is None
        # another access ordered after the stop may work, whatever became of the former login
        assert refused_login.renewed(connection, UUID(session), now - timedelta(hours=1), now)
        platform = refused_login.Order("platform", "platform", False, now, None, "", UUID(int=1))
        assert refused_login.record_of(connection, platform) is None
        assert refused_login._blocked(connection, platform, now) is False
        keys.execute("DELETE FROM hub.credential WHERE owner_id = %s", keys.bill.scene.writer.id)
        assert refused_login.tell(connection, stop, now, waited=True) is None
