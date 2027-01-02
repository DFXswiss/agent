"""U-HUB-models (ADR-4686): a login the model provider refused gives one notification to the person who can renew it,
however many tasks wait for it, and those tasks go on by themselves once it is renewed - for every kind of subscription
alike. The case of task 01a2c87d (a revoked login of 2026-12-31) is the first test. Against a real PostgreSQL."""

from __future__ import annotations

import contextlib
import logging
import threading
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub import signals
from agent_hub.attention.derive import MODEL_REFUSED
from agent_hub.credentials import records
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.jobs import turns
from agent_hub.models import limits, pending, refused_login
from agent_hub.models import signals as model_signals
from agent_hub.models.access import SHARED, Order
from agent_hub.notifications import signals as worker
from agent_hub.scheduler import settings
from agent_hub.sessions import model_wake, transitions
from agent_hub.sessions.effects import Effects
from agent_hub.stream.publish import MemoryPublisher, Published
from agent_hub.subscriptions import need, order, refusals, store
from agent_hub.subscriptions.reported import by_owner
from agent_hub.subscriptions.store import access_keys
from tests.platform.hub.conftest import contracts_registry, real_decisions, uuid7
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.held_lock import brief, held
from tests.platform.hub.lock_waits import LIMIT
from tests.platform.hub.models.pending_support import drained
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _further, _limit
from tests.platform.hub.models.test_limits import _observe, _placed
from tests.platform.hub.models.test_own_new_login import _again, _new_version, _stored
from tests.platform.hub.usage.support import window
from tests.platform.kind_cases import each_kind

LOGIN = refused_login.REASON
BELOW = "UPDATE hub.session SET depth = 1, parent_session_id = %s, agent_path = '1' WHERE id = %s"
"""A session becomes a subagent of another one."""


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    """The configuration of the decisions bound, and both jobs at their first page."""
    settings.bind(keys.hub.config)
    model_wake._Cursor.last = model_wake._FIRST
    _restarted()
    yield
    settings.unbind()
    _restarted()
    model_wake.LOGINS.clear()
    model_wake.CHILDREN.clear()


def _restarted() -> None:
    """The process knows no open circle, as after a restart of the hub."""
    model_wake._Look.after, model_wake._Look.again = model_wake._FIRST, False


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


def _frames(published: MemoryPublisher) -> list[Published]:
    """The live frames of the notices of refused logins, each checked against its contract."""
    found = [item for item in published.items() if item.frame == "notification" and item.data["kind"] == need.KIND]
    for item in found:
        contracts_registry().validate("ws/sse/frame.json", {"event": item.frame, "data": dict(item.data)})
    return found


@each_kind()
def test_the_end_of_a_notice_reaches_an_open_page_at_once(
    keys: Keys, published: MemoryPublisher, monkeypatch: pytest.MonkeyPatch, subscription_kind: str
) -> None:
    """The resolved notice and the count of its recipient are published after the commit, once and without a push."""
    writer = keys.bill.scene.writer
    [session] = _on_own(keys, subscription_kind, 1)
    assert _observe(keys, session, "401") == ("ok", None)
    drained(keys)
    _stopped(keys, session)
    assert _run(keys) == {}
    [(notice,)] = keys.rows("SELECT id::text FROM hub.notification WHERE kind = %s", need.KIND)
    assert [(item.data["notification_id"], item.data["read_at"]) for item in _frames(published)] == [(notice, None)]
    keys.hub.clock.advance(60)
    _new_version(keys, writer.id, subscription_kind)
    _stored(keys, writer.id, subscription_kind)
    settings.bind(keys.hub.config)
    published.clear()
    pushed: list[Any] = []
    monkeypatch.setattr("agent_hub.push.sender.deliver", pushed.extend)
    for _look in range(2):  # the second one ends nothing more
        model_wake.after_access(keys.hub.app.state.hub)
    [frame] = _frames(published)
    [(read_at,)] = keys.rows("SELECT read_at FROM hub.notification WHERE id = %s", notice)
    assert (frame.audience.kind, str(frame.audience.id)) == ("user", writer.id)
    assert (frame.data["notification_id"], frame.data["read_at"]) == (notice, format_time(read_at))
    assert frame.data["unread"] == writer.browser.get("/v1/me").json()["unread_notifications"]
    assert pushed == []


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
        told = refused_login.tell(connection, stop, keys.hub.clock(), waited=True) or []
    assert [notice.read_at is None for notice in told] == [False, True]  # an open page ends the one and shows the other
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
        assert [notice.read_at for notice in refused_login.close(connection, now)] == [now]
        assert refused_login.close(connection, now) == []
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
    record = _further(keys, owner, 20)  # read before the refusal; its device's clock runs days ahead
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
    monkeypatch.setattr(model_wake, "LOGIN_PAGE_LIMIT", 1)
    with real_decisions(keys.hub.app.state.hub):
        model_wake.on_access("access.pending", {})
        worker.wait()
    assert _steps(keys) == [(session, "planned") for session in sorted(sessions)]


def test_the_look_after_changes_of_accesses_comes_once_and_after_the_last_drain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A drain whose time was up goes on in a further piece behind the others: a look before the last one would read the
    orders from before the remaining decisions, and every event would look at all waiting tasks."""
    ran: list[str] = []
    begin = threading.Event()

    def drain(_context: Any) -> None:
        ran.append("drain")
        if len(ran) <= 4:  # its time was up
            worker.queue(drain, worker.DECISIONS)

    def look(_context: Any) -> tuple[dict[str, int], bool]:
        ran.append("look")
        return {}, False

    def hold(_context: Any) -> None:
        begin.wait(30)

    monkeypatch.setattr(pending, "worker", worker)  # not the one of the test hub, which runs the work at once
    monkeypatch.setattr(pending, "after_answer", drain)
    monkeypatch.setattr(model_wake, "_look", look)
    worker.bind(SimpleNamespace(pool=SimpleNamespace(closed=False)))
    try:
        worker.queue(hold, worker.DECISIONS)
        for _event in range(3):
            for subscriber in model_signals.SUBSCRIBERS[pending.SIGNAL]:
                subscriber(pending.SIGNAL, {})
        begin.set()
        worker.wait()
        assert ran == ["drain"] * 7 + ["look"]
        model_wake.on_access(pending.SIGNAL, {})  # an event after the look is looked at again
        worker.wait()
        assert ran[7:] == ["look"] * 2
    finally:
        begin.set()
        worker.wait()
        worker.bind(None)


def test_a_stream_of_other_decisions_never_puts_the_look_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each drain meets the event of a further unrelated decision, so the lane never empties: the look comes after the
    drain that waited at the event, and the events behind the later drains get theirs as well."""
    ran: list[str] = []
    begin = threading.Event()

    def event() -> None:
        for subscriber in model_signals.SUBSCRIBERS[pending.SIGNAL]:
            subscriber(pending.SIGNAL, {})

    def drain(_context: Any) -> None:
        ran.append("drain")
        if ran.count("drain") < 20:
            other = threading.Thread(target=event)
            other.start()
            other.join()

    def look(_context: Any) -> tuple[dict[str, int], bool]:
        ran.append("look")
        return {}, False

    def hold(_context: Any) -> None:
        begin.wait(30)

    monkeypatch.setattr(pending, "worker", worker)  # not the one of the test hub, which runs the work at once
    monkeypatch.setattr(pending, "after_answer", drain)
    monkeypatch.setattr(model_wake, "_look", look)
    worker.bind(SimpleNamespace(pool=SimpleNamespace(closed=False)))
    try:
        worker.queue(hold, worker.DECISIONS)
        event()
        begin.set()
        worker.wait()
        assert ran[:2] == ["drain", "look"]
        assert (ran.count("drain"), ran[-1]) == (20, "look")
    finally:
        begin.set()
        worker.wait()
        worker.bind(None)


def test_a_pass_of_a_circle_that_is_closed_already_does_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """The job may have closed the circle while the next pass waited on the worker: it opens no new one."""
    looked: list[Any] = []

    def look(context: Any) -> tuple[dict[str, int], bool]:
        looked.append(context)
        return {}, False

    monkeypatch.setattr(model_wake, "_look", look)
    monkeypatch.setattr(model_wake._Look, "after", model_wake._FIRST)
    monkeypatch.setattr(model_wake._Look, "again", False)
    model_wake.go_on("context")
    assert looked == []
    model_wake.after_access("context")
    assert looked == ["context"]


def _two_waiting(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Two tasks that stood still for a login that works again, looked at one per pass."""
    sessions = _on_own(keys, keys.kind)
    for session in sessions:
        _stopped(keys, session)
    keys.hub.clock.advance(30)
    _new_version(keys, keys.bill.scene.writer.id)
    monkeypatch.setattr(model_wake, "LOGIN_PAGE_LIMIT", 1)
    return sessions


def test_a_pass_looks_at_one_page_and_is_woken_until_the_circle_is_closed(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    sessions = _two_waiting(keys, monkeypatch)
    woken: list[tuple[str, float]] = []
    monkeypatch.setattr(model_wake, "wake_job", lambda job, after: woken.append((job, after)))
    assert _run(keys) == {"planned": 1}
    assert woken == [(model_wake.LOGIN_JOB, turns.AGAIN_S)]
    _restarted()  # the position is lost, and nothing is done twice
    assert [_run(keys) for _pass in range(3)] == [{}, {"planned": 1}, {}]
    assert len(woken) == 3  # not after the last page
    assert model_wake._Look.after == model_wake._FIRST
    assert _steps(keys) == [(session, "planned") for session in sorted(sessions)]


def test_a_change_within_an_open_circle_adds_one_more(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """The pages before the change were looked at without it; however many changes come, one circle follows."""
    sessions = _two_waiting(keys, monkeypatch)
    context = keys.hub.app.state.hub
    queued: list[Any] = []
    monkeypatch.setattr(worker, "queue_last", lambda work, _lane: queued.append(work))
    starts: list[bool] = []
    close = model_wake._close

    def closing(*rest: Any) -> None:
        starts.append(True)
        close(*rest)

    monkeypatch.setattr(model_wake, "_close", closing)
    _run(keys)
    for _change in range(2):  # the second and the empty last page: the circle ends
        model_wake.after_access(context)
    assert (len(starts), model_wake._Look.after, model_wake._Look.again) == (1, model_wake._FIRST, True)
    assert queued == [model_wake.go_on] * 2
    passes = 0
    queued[1:] = []  # the worker queues it once
    while queued:
        queued.pop()(context)
        passes += 1
    assert (passes, len(starts)) == (3, 2)
    assert (model_wake._Look.after, model_wake._Look.again) == (model_wake._FIRST, False)
    assert _steps(keys) == [(session, "planned") for session in sorted(sessions)]


class _Between:
    """The lock of the circle; `then` runs once, right after it was given back for the first time: what another thread
    does at exactly that moment."""

    def __init__(self, then: Callable[[], None]) -> None:
        self._lock = threading.Lock()
        self._then = [then]

    def __enter__(self) -> None:
        self._lock.acquire()

    def __exit__(self, *_rest: object) -> None:
        self._lock.release()
        if self._then:
            self._then.pop()()


def _woken(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The pauses after which the job is woken from here on, beginning with the first one."""
    pauses: list[float] = []
    monkeypatch.setattr(model_wake._Look, "pause", turns.AGAIN_S)
    monkeypatch.setattr(model_wake, "wake_job", lambda _job, after: pauses.append(after))
    return pauses


def _position() -> tuple[UUID, bool]:
    return model_wake._Look.after, model_wake._Look.again


def _closing(keys: Keys) -> int:
    """The passes of the job until the circle is closed and every change is settled; they end."""
    passes = 0
    while _position() != (model_wake._FIRST, False):
        _run(keys)
        passes += 1
        assert passes < 10
    return passes


@pytest.mark.parametrize("fails", [True, False])
def test_a_change_makes_its_first_pass_whatever_the_job_does(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, *, fails: bool
) -> None:
    """The job begins a circle right after the change was noted, before the worker looks: whether its read fails or it
    closes the circle, the worker makes the pass of its event, and the renewed login is not left to the interval."""
    [session] = _on_own(keys, keys.kind, 1)
    _stopped(keys, session)
    keys.hub.clock.advance(30)
    _new_version(keys, keys.bill.scene.writer.id)
    context = keys.hub.app.state.hub
    reads: list[bool] = []
    page = model_wake._page

    def reading(*rest: Any, **options: Any) -> Any:
        reads.append(True)
        if fails and len(reads) == 1:
            raise RuntimeError("planned to fail")
        return page(*rest, **options)

    def job() -> None:
        with contextlib.suppress(RuntimeError):
            model_wake.logins(context)

    monkeypatch.setattr(model_wake, "_page", reading)
    monkeypatch.setattr(model_wake, "_LOOK_LOCK", _Between(job))
    model_wake.after_access(context)
    assert len(reads) == 2
    assert _steps(keys) == [(session, "planned")]
    assert _position() == (model_wake._FIRST, False)


def test_a_change_waits_for_a_pass_that_succeeds(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """The next pass of the worker is queued behind a closed circle while a change waits for another one: a job that
    begins it and fails takes nothing away, and repeats it after a pause that grows to its interval."""
    [session] = _on_own(keys, keys.kind, 1)
    _stopped(keys, session)
    keys.hub.clock.advance(30)
    _new_version(keys, keys.bill.scene.writer.id)
    context = keys.hub.app.state.hub
    pauses = _woken(monkeypatch)

    def failing(*_rest: Any, **_options: Any) -> None:
        raise RuntimeError("planned to fail")

    with monkeypatch.context() as patch:
        patch.setattr(model_wake, "_page", failing)
        with pytest.raises(RuntimeError, match="planned"):
            model_wake.logins(context)
        assert pauses == []  # a look of the safety net alone: nothing waits for it
        model_wake._Look.again = True
        for _pass in range(11):
            with pytest.raises(RuntimeError, match="planned"):
                model_wake.logins(context)
    assert pauses == [1, 2, 4, 8, 16, 32, 64, 128, 256, 300, 300]
    assert _position() == (model_wake._FIRST, True)
    model_wake.go_on(context)
    assert _steps(keys) == [(session, "planned")]
    assert _position() == (model_wake._FIRST, False)
    assert model_wake._Look.pause == turns.AGAIN_S


@pytest.mark.parametrize("stop", [RuntimeError, SystemExit])
def test_a_job_stopped_in_the_middle_of_a_circle_loses_neither_the_page_nor_the_change(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, stop: type[BaseException]
) -> None:
    """A change comes while the job reads the second page, then the job stops: the circle goes on behind the page the
    worker looked at, and one more circle follows for the change."""
    sessions = _two_waiting(keys, monkeypatch)
    context = keys.hub.app.state.hub
    queued: list[Any] = []
    monkeypatch.setattr(worker, "queue_last", lambda work, _lane: queued.append(work))
    _run(keys)
    pauses = _woken(monkeypatch)
    page, reads = model_wake._page, 0

    def stopping(*rest: Any, **options: Any) -> Any:
        nonlocal reads
        reads += 1
        if reads == 1:
            model_wake.after_access(context)
            raise stop("planned to stop")
        return page(*rest, **options)

    with monkeypatch.context() as patch:
        patch.setattr(model_wake, "_page", stopping)
        with pytest.raises(stop, match="planned"):
            model_wake.logins(context)
    assert (queued, pauses) == ([model_wake.go_on], [turns.AGAIN_S])
    assert (model_wake._Look.after != model_wake._FIRST, model_wake._Look.again) == (True, True)
    assert _steps(keys) == [(session, "planned") for session in sorted(sessions)]
    assert _closing(keys) == 4  # the empty last page, and the three passes of one more circle


def test_a_late_pass_skips_no_page_of_a_newer_circle(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """The job reads the second page and is slow. Meanwhile the worker closes the circle and, after a change, begins
    the next one up to the same page: what the job read before the change does not move the new circle past it."""
    _two_waiting(keys, monkeypatch)
    context = keys.hub.app.state.hub
    monkeypatch.setattr(worker, "queue_last", lambda _work, _lane: None)
    _run(keys)
    begun = _position()
    page = model_wake._page

    def slow(*rest: Any, **options: Any) -> Any:
        found = page(*rest, **options)
        with monkeypatch.context() as patch:
            patch.setattr(model_wake, "_page", page)
            model_wake.after_access(context)  # the second page
            model_wake.go_on(context)  # the empty last one
            assert _position() == (model_wake._FIRST, True)
            model_wake.go_on(context)  # the first page of the next circle
            assert _position() == begun
        return found

    with monkeypatch.context() as patch:
        patch.setattr(model_wake, "_page", slow)
        _run(keys)
    assert _position() == begun
    assert _closing(keys) == 2


def test_a_change_the_first_page_was_read_before_adds_another_circle(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job read its one page before the change was noted and closes the circle before the worker looks: the change
    stays noted, and the job goes on with one more circle by itself."""
    [session] = _on_own(keys, keys.kind, 1)
    _stopped(keys, session)
    keys.hub.clock.advance(30)
    context = keys.hub.app.state.hub
    pauses = _woken(monkeypatch)
    page = model_wake._page

    def early(*rest: Any, **options: Any) -> Any:
        found = page(*rest, **options)
        model_wake.after_access(context)
        return found

    with monkeypatch.context() as patch:
        patch.setattr(model_wake, "_page", early)
        patch.setattr(model_wake, "_look_on", lambda _context: None)  # the worker has not come to its pass
        assert _run(keys) == {}
    assert (_position(), pauses) == ((model_wake._FIRST, True), [turns.AGAIN_S])
    _new_version(keys, keys.bill.scene.writer.id)
    assert _run(keys) == {"planned": 1}
    assert (_position(), pauses) == ((model_wake._FIRST, False), [turns.AGAIN_S])


def _kept_version(keys: Keys, record: str) -> None:
    """A write of a record that keeps its login, as a new name, a new key and a transfer are stored
    (`records.SAME_LOGIN`)."""
    kept = records.SAME_LOGIN.format(c="credential", version="version + 1")
    keys.execute(
        f"UPDATE hub.credential SET version = version + 1, updated_at = %s, {kept} WHERE id = %s",
        keys.hub.clock(),
        record,
    )


@each_kind()
def test_a_write_that_keeps_the_login_is_no_renewal(keys: Keys, subscription_kind: str) -> None:
    """Nothing is continued on the refused login, its notice stays and nobody is told again, until a login is stored."""
    writer = keys.bill.scene.writer.id
    context = keys.hub.app.state.hub
    [session] = _on_own(keys, subscription_kind, 1)
    _stopped(keys, session)
    keys.hub.clock.advance(400)
    assert _run(keys) == {}
    told = [(writer, f"manual:{_record_id(keys, writer)}:provider_refused")]
    for _write in range(2):
        keys.hub.clock.advance(60)
        _kept_version(keys, _record_id(keys, writer))
        model_wake.after_access(context)
        assert (_steps(keys), _told(keys), _unread(keys)) == ([], told, [True])
    keys.hub.clock.advance(60)
    _new_version(keys, writer, subscription_kind)
    model_wake.after_access(context)
    assert (_steps(keys), _told(keys), _unread(keys)) == ([(session, "planned")], told, [False])


@each_kind()
def test_a_renewal_stays_one_after_a_write_that_keeps_it(keys: Keys, subscription_kind: str) -> None:
    writer = keys.bill.scene.writer.id
    [session] = _on_own(keys, subscription_kind, 1)
    _stopped(keys, session)
    keys.hub.clock.advance(30)
    _new_version(keys, writer, subscription_kind)
    keys.hub.clock.advance(30)
    _kept_version(keys, _record_id(keys, writer))
    assert _run(keys) == {"planned": 1}


def _renewed(keys: Keys, session: str, stopped_at: datetime) -> bool:
    with transaction(keys.hub.pool) as connection:
        return refused_login.renewed(connection, UUID(session), stopped_at, keys.hub.clock())


def _measured(keys: Keys, record: str, fetched: datetime, received: datetime | None) -> records.Identity:
    """A readable reading of a subscription record kept as the push of a device does, taken at `fetched` by the clock of
    the device; `received` None: kept by the hub before it kept that time."""
    device = UUID(keys.device.id)
    with transaction(keys.hub.pool) as connection:
        identity = records.load_subscription(connection, UUID(record))
        assert identity is not None
        owner, family = identity.owner.id, store.KIND_FAMILIES.get(identity.kind)
        if by_owner(identity.kind, identity.primary):
            shown = [("five_hour", 20.0, None, None)]
            order.worked(connection, owner, fetched, device, shown, whole=True, received=received)
            return identity
        kept: dict[str, Any] = {"owner": owner, "windows": [window("five_hour", 20)], "fetched_at": fetched}
        kept |= {"device": device, "received": received}
        if family is None:
            store.store_reading(connection, subscription=UUID(record), whole_at=fetched, **kept)
        else:
            store.store_family_reading(connection, family=family, record=UUID(record), whole=True, **kept)
    return identity


def _readable(keys: Keys, record: str) -> int:
    """A readable reading of a subscription record a minute later, kept and applied as the push of a device does; the
    limits it ended."""
    keys.hub.clock.advance(60)
    now = keys.hub.clock()
    identity = _measured(keys, record, now, now)
    with transaction(keys.hub.pool) as connection:
        return sum(limits.read(connection, key, now, full=False) for key in access_keys(identity))


@each_kind()
@pytest.mark.parametrize("own", [True, False])
@pytest.mark.parametrize("known", [True, False])
def test_a_reading_from_before_the_refusal_by_a_fast_clock_is_no_proof(
    keys: Keys, subscription_kind: str, *, own: bool, known: bool
) -> None:
    """The device's clock runs an hour ahead, so the reading it sent before the refusal is dated after it. The person is
    told and nothing is continued, also when the hub kept the reading before it kept when it received one (`known`). The
    next reading of the same device arrives after the refusal and shows that the login works."""
    ahead = timedelta(hours=1)
    if own:
        person = keys.bill.scene.writer.id
        [session] = _on_own(keys, subscription_kind, 1)
        record = _record_id(keys, person)
    else:
        keys.kind, person = subscription_kind, keys.bill.scene.reader.id
        record = _further(keys, person, 20, fetched=keys.hub.clock())
        session, _order = _placed(keys)
        _settled(keys)
    now = keys.hub.clock()
    _measured(keys, record, now + ahead, now if known else None)
    keys.hub.clock.advance(60)
    stopped_at = keys.hub.clock()
    _stopped(keys, session)
    keys.hub.clock.advance(331)
    assert not _renewed(keys, session, stopped_at)
    assert _run(keys) == {}
    assert (_told(keys), _unread(keys)) == ([(person, f"manual:{record}:provider_refused")], [True])
    keys.hub.clock.advance(60)
    now = keys.hub.clock()
    _measured(keys, record, now + ahead, now)
    assert _renewed(keys, session, stopped_at)
    assert (_run(keys), _unread(keys)) == ({"planned": 1}, [False])


def _blocks(keys: Keys) -> list[tuple[Any, ...]]:
    return keys.rows("SELECT ended_at, ended_by FROM hub.access_limit WHERE kind = 'blocked' ORDER BY at, id")


def _confirming(keys: Keys, key: str, session: str, identity: str | None = None) -> None:
    """A reading ended a block of the access `key` right when the session was placed, so the session's next refusal is a
    confirmed one. `identity`: the record under the key of an own subscription, its version under a record's key."""
    keys.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, identity, at, ended_at, ended_by, org_id, session_id,"
        " device_id, created_at) SELECT gen_random_uuid(), %s, 'blocked', %s, a.decided_at - interval '1 second',"
        " a.decided_at, 'reading', s.org_id, s.id, s.device_id, a.decided_at FROM hub.session s"
        " JOIN hub.session_access a ON a.session_id = s.id WHERE s.id = %s",
        key,
        identity,
        session,
    )


@each_kind()
@pytest.mark.parametrize("own", [True, False])
def test_a_reading_after_a_write_that_keeps_the_login_shows_that_it_works(
    keys: Keys, subscription_kind: str, own: bool
) -> None:
    """A new name or key raises the version of the record the block was made for. The fact that the login works still
    counts and the session goes on; an end that is written stays as it is."""
    writer = keys.bill.scene.writer.id
    if own:
        [session] = _on_own(keys, subscription_kind, 1)
        record = _record_id(keys, writer)
    else:
        keys.kind = subscription_kind
        record = _further(keys, keys.bill.scene.reader.id, 20)
        session, _order = _placed(keys)
        _settled(keys)
    stopped_at = keys.hub.clock()
    assert _observe(keys, session, "401") == ("ok", None)
    drained(keys)
    keys.hub.clock.advance(60)
    _kept_version(keys, record)
    if own:
        _stored(keys, writer, subscription_kind, same_account=True)
        settings.bind(keys.hub.config)
    else:
        _again(keys, session)
    before = _blocks(keys)
    assert not _renewed(keys, session, stopped_at)
    assert _readable(keys, record) == (0 if own else 1)
    assert _renewed(keys, session, stopped_at)
    if own:
        assert _blocks(keys) == before
        [(ended, cause)] = before
        assert (ended is None, cause) == (False, None)
        with transaction(keys.hub.pool) as connection:
            identity = records.load_subscription(connection, UUID(record))
            assert identity is not None
            shown = refusals.answer(connection, identity, UUID(writer), None, keys.hub.clock())
        assert [item["end"] for item in shown["limits"]] == [{"cause": "version", "at": format_time(ended)}]


@each_kind()
def test_a_reading_after_a_new_name_continues_the_task_and_ends_its_notice(keys: Keys, subscription_kind: str) -> None:
    writer = keys.bill.scene.writer.id
    [session] = _on_own(keys, subscription_kind, 1)
    assert _observe(keys, session, "401") == ("ok", None)
    drained(keys)
    _stopped(keys, session)
    assert _run(keys) == {}
    keys.hub.clock.advance(60)
    _kept_version(keys, _record_id(keys, writer))
    _stored(keys, writer, subscription_kind, same_account=True)
    settings.bind(keys.hub.config)
    assert (_run(keys), _unread(keys)) == ({}, [True])
    _readable(keys, _record_id(keys, writer))
    assert (_run(keys), _unread(keys)) == ({"planned": 1}, [False])


@each_kind()
def test_a_new_name_makes_no_confirmed_block_of_an_own_login_a_wrong_one(keys: Keys, subscription_kind: str) -> None:
    """The usage endpoint accepts a login whose requests are refused: no reading shows that it works, however often the
    record is renamed, also before the worker ended the block for the write."""
    writer = keys.bill.scene.writer.id
    [session] = _on_own(keys, subscription_kind, 1)
    record = _record_id(keys, writer)
    _confirming(keys, keys.own_key(writer), session, record)
    stopped_at = keys.hub.clock()
    assert _observe(keys, session, "401") == ("ok", None)
    drained(keys)
    for _write in range(2):
        keys.hub.clock.advance(60)
        _kept_version(keys, record)
        assert _readable(keys, record) == 0
        _stored(keys, writer, subscription_kind, same_account=True)
        settings.bind(keys.hub.config)
        assert _readable(keys, record) == 0
        assert not _renewed(keys, session, stopped_at)
    assert [cause for _ended, cause in _blocks(keys)] == ["reading", None]
    keys.hub.clock.advance(60)
    _new_version(keys, writer, subscription_kind)
    assert _renewed(keys, session, stopped_at)


@each_kind()
def test_a_refusal_under_an_older_order_leaves_a_confirmed_one_proven(keys: Keys, subscription_kind: str) -> None:
    """A session placed before the end that the confirmed block followed is refused later. Its own block is an ordinary
    one, but the login stays the refused one: no reading ends that block or shows that the login works."""
    writer = keys.bill.scene.writer.id
    [older] = _on_own(keys, subscription_kind, 1)
    session, _order = _placed(keys)
    _settled(keys)
    record, own = _record_id(keys, writer), keys.own_key(writer)
    _confirming(keys, own, session, record)
    stopped_at = keys.hub.clock()

    def renamed() -> None:
        keys.hub.clock.advance(60)
        _kept_version(keys, record)
        with transaction(keys.hub.pool) as connection:
            limits.renewed(connection, writer, keys.hub.clock(), keys.bill.meter.family)

    _limit(keys, own, "blocked", session, at=stopped_at, identity=record)
    renamed()
    keys.hub.clock.advance(60)
    _limit(keys, own, "blocked", older, at=keys.hub.clock(), identity=record)
    assert _readable(keys, record) == 0
    renamed()
    assert _readable(keys, record) == 0
    assert [cause for _ended, cause in _blocks(keys)] == ["reading", None, None]
    assert not _renewed(keys, session, stopped_at)
    keys.hub.clock.advance(60)
    _new_version(keys, writer, subscription_kind)
    assert _renewed(keys, session, stopped_at)


@each_kind()
def test_a_new_name_of_a_record_of_the_organization_confirms_its_next_refusal(
    keys: Keys, subscription_kind: str
) -> None:
    """A reading ended a block of the version before the new name. The next refusal is one of the same login, so it is
    confirmed: no reading ends it, and no further name makes the login a working one."""
    keys.kind = subscription_kind
    record = _further(keys, keys.bill.scene.reader.id, 20)
    session, _order = _placed(keys)
    _settled(keys)
    _confirming(keys, record, session, "1")
    stopped_at = keys.hub.clock()
    keys.hub.clock.advance(60)
    _kept_version(keys, record)
    keys.hub.clock.advance(60)
    _limit(keys, record, "blocked", session, at=keys.hub.clock(), identity="2")
    assert _readable(keys, record) == 0
    assert not _renewed(keys, session, stopped_at)
    keys.hub.clock.advance(60)
    _kept_version(keys, record)  # the block was made for the version before: it holds no more
    assert _readable(keys, record) == 0
    assert _blocks(keys)[-1] == (None, None)
    assert not _renewed(keys, session, stopped_at)
    keys.hub.clock.advance(60)
    now = keys.hub.clock()
    keys.execute("UPDATE hub.credential SET version = version + 1, updated_at = %s WHERE id = %s", now, record)
    assert _renewed(keys, session, stopped_at)


def test_a_reading_takes_no_block_over_that_a_new_login_ended(keys: Keys) -> None:
    writer = keys.bill.scene.writer.id
    [session] = _on_own(keys, keys.kind, 1)
    assert _observe(keys, session, "401") == ("ok", None)
    drained(keys)
    keys.hub.clock.advance(60)
    _new_version(keys, writer, keys.kind)
    _stored(keys, writer, keys.kind)
    keys.hub.clock.advance(60)
    _kept_version(keys, _record_id(keys, writer))
    before = _blocks(keys)
    assert _readable(keys, _record_id(keys, writer)) == 0
    assert _blocks(keys) == before
    assert [cause for _ended, cause in before] == [None]


ORDERED = "UPDATE hub.session_access SET source = 'shared', key = %s, decided_at = %s WHERE session_id = %s"


@each_kind()
@pytest.mark.parametrize("marked", [True, False])
def test_another_login_after_the_refused_one_was_removed_is_a_renewal(
    keys: Keys, subscription_kind: str, marked: bool
) -> None:
    """The owner removes the refused record, and their other one, stored long before, serves the session: by an order
    that names it, or as the marked one without a new order. The refused one is never looked up as the other."""
    writer = keys.bill.scene.writer.id
    [session] = _on_own(keys, subscription_kind, 1)
    other = _further(keys, writer, 20)
    _settled(keys)
    stopped_at = keys.hub.clock()
    keys.hub.clock.advance(60)
    keys.execute("DELETE FROM hub.credential WHERE id = %s", _record_id(keys, writer))
    if marked:
        keys.execute("UPDATE hub.credential SET is_primary = true WHERE id = %s", other)
    else:
        keys.execute(ORDERED, other, keys.hub.clock(), session)
    assert _renewed(keys, session, stopped_at)
    with transaction(keys.hub.pool) as connection:  # and nobody is told that the other one was refused
        stop = refused_login.Stop(UUID(session), stopped_at)
        assert refused_login.tell(connection, stop, keys.hub.clock(), waited=True) is None


@each_kind()
@pytest.mark.parametrize("confirmed", [False, True])
def test_the_refused_record_at_another_owner_works_again_with_a_reading(
    keys: Keys, subscription_kind: str, confirmed: bool
) -> None:
    """A moved record keeps its login, so an order that names it there is one for the refused login. Its block stayed
    under the former owner's key: a reading of the record shows that the login works, unless that block is confirmed."""
    writer, reader = keys.bill.scene.writer.id, keys.bill.scene.reader.id
    [session] = _on_own(keys, subscription_kind, 1)
    record, stopped_at = _record_id(keys, writer), keys.hub.clock()
    if confirmed:
        _confirming(keys, keys.own_key(writer), session, record)
    assert _observe(keys, session, "401") == ("ok", None)
    drained(keys)
    keys.hub.clock.advance(60)
    _kept_version(keys, record)
    keys.execute("UPDATE hub.credential SET owner_id = %s, is_primary = false WHERE id = %s", reader, record)
    with transaction(keys.hub.pool) as connection:
        limits.renewed(connection, writer, keys.hub.clock(), keys.bill.meter.family)
    keys.execute(ORDERED, record, keys.hub.clock(), session)
    before = _blocks(keys)
    assert not _renewed(keys, session, stopped_at)
    assert _readable(keys, record) == 0
    assert _renewed(keys, session, stopped_at) is not confirmed
    assert _blocks(keys) == before


def _given(keys: Keys, record: str, owner: str, holder: str, kind: str) -> None:
    """The marked record of `owner` goes to `holder` as a further one and keeps its login: the write, what the hub
    carries with it (`store.carry`) and the end of the owner's blocks after the commit. `holder` may be the owner."""
    _kept_version(keys, record)
    keys.execute("UPDATE hub.credential SET owner_id = %s, is_primary = false WHERE id = %s", holder, record)
    now = keys.hub.clock()
    with transaction(keys.hub.pool) as connection:
        store.carry(connection, UUID(record), UUID(owner), kind, now, holder=UUID(holder))
    with transaction(keys.hub.pool) as connection:
        limits.renewed(connection, owner, now, keys.bill.meter.family)


def _taken(keys: Keys, record: str, owner: str, kind: str) -> None:
    """The other way of `_given`: the record becomes the marked one of `owner` (`store.carry_back`)."""
    _kept_version(keys, record)
    keys.execute("UPDATE hub.credential SET owner_id = %s, is_primary = true WHERE id = %s", owner, record)
    now = keys.hub.clock()
    with transaction(keys.hub.pool) as connection:
        store.carry_back(connection, UUID(record), UUID(owner), kind, now)
    with transaction(keys.hub.pool) as connection:
        limits.renewed(connection, owner, now, keys.bill.meter.family)


def _older(keys: Keys, owner: str) -> str:
    """A further record of `owner` whose login was written a day ago, before every block of the test."""
    record = _further(keys, owner, 20)
    written = keys.hub.clock() - timedelta(days=1)
    keys.execute("UPDATE hub.credential SET updated_at = %s WHERE id = %s", written, record)
    return record


def _causes(keys: Keys, key: str) -> list[str | None]:
    """What ended the blocks under one access key, oldest first; None for a stored record and for one that holds."""
    found = keys.rows(
        "SELECT ended_by FROM hub.access_limit WHERE kind = 'blocked' AND access_key = %s ORDER BY at, id", key
    )
    return [row[0] for row in found]


@each_kind()
@pytest.mark.parametrize("moved", [True, False])
def test_the_proof_of_a_refused_record_is_none_of_another_one_of_the_owner(
    keys: Keys, subscription_kind: str, moved: bool
) -> None:
    """The marked record is really refused. It leaves for another owner and one of that owner comes in its place, or the
    owner marks their other record instead. Both keep their older logins: one wrong refusal of the working record ends
    with the next reading, and the refused one stays refused."""
    writer, reader = keys.bill.scene.writer.id, keys.bill.scene.reader.id
    [session] = _on_own(keys, subscription_kind, 1)
    refused, own = _record_id(keys, writer), keys.own_key(writer)
    working = _older(keys, reader if moved else writer)
    _confirming(keys, own, session, refused)
    _limit(keys, own, "blocked", session, at=keys.hub.clock(), identity=refused)
    keys.hub.clock.advance(60)
    _given(keys, refused, writer, reader if moved else writer, subscription_kind)
    _taken(keys, working, writer, subscription_kind)
    keys.hub.clock.advance(60)
    _limit(keys, own, "blocked", session, at=keys.hub.clock(), identity=working)
    assert _readable(keys, working) == 1
    assert _causes(keys, own) == ["reading", None, "reading"]
    _limit(keys, refused, "blocked", session, at=keys.hub.clock(), identity="2")
    assert _readable(keys, refused) == 0
    assert _causes(keys, own) == ["reading", None, "reading"]


@each_kind()
def test_one_wrong_refusal_of_a_moved_record_ends_without_a_new_login(keys: Keys, subscription_kind: str) -> None:
    """One refusal before the move and one after it: neither is confirmed, and a reading shows that the login works."""
    writer, reader = keys.bill.scene.writer.id, keys.bill.scene.reader.id
    [session] = _on_own(keys, subscription_kind, 1)
    record, stopped_at = _record_id(keys, writer), keys.hub.clock()
    _limit(keys, keys.own_key(writer), "blocked", session, at=stopped_at, identity=record)
    keys.hub.clock.advance(60)
    _given(keys, record, writer, reader, subscription_kind)
    keys.execute(ORDERED, record, keys.hub.clock(), session)
    assert _causes(keys, record) == []  # an unconfirmed block proves nothing, so nothing goes along
    assert not _renewed(keys, session, stopped_at)
    keys.hub.clock.advance(60)
    _limit(keys, record, "blocked", session, at=keys.hub.clock(), identity="2")
    assert _readable(keys, record) == 1
    assert _renewed(keys, session, stopped_at)


@each_kind()
def test_a_refused_record_stays_refused_after_a_move_and_back(keys: Keys, subscription_kind: str) -> None:
    """The proof goes with the record both ways: no reading ends a block of it or shows that it works until a new
    login, and its owner is told once."""
    writer, reader = keys.bill.scene.writer.id, keys.bill.scene.reader.id
    [session] = _on_own(keys, subscription_kind, 1)
    record, own, stopped_at = _record_id(keys, writer), keys.own_key(writer), keys.hub.clock()
    _confirming(keys, own, session, record)
    _limit(keys, own, "blocked", session, at=stopped_at, identity=record)
    _stopped(keys, session)
    assert _run(keys) == {}
    told = [(writer, f"manual:{record}:provider_refused")]
    assert _told(keys) == told
    keys.hub.clock.advance(60)
    _given(keys, record, writer, reader, subscription_kind)
    keys.execute(ORDERED, record, keys.hub.clock(), session)
    assert _causes(keys, record) == ["reading", "version"]
    with transaction(keys.hub.pool) as connection:  # the new owner's history names what went along, each block once
        moved = records.load_subscription(connection, UUID(record))
        assert moved is not None
        shown = refusals.answer(connection, moved, UUID(reader), None, keys.hub.clock(), size=50)
    assert ([item["end"]["cause"] for item in shown["limits"]], shown["total"]) == (["version", "reading"], 2)
    assert _readable(keys, record) == 0
    assert not _renewed(keys, session, stopped_at)
    _limit(keys, record, "blocked", session, at=keys.hub.clock(), identity="2")
    assert _readable(keys, record) == 0  # a later block of the refused login
    _taken(keys, record, writer, subscription_kind)
    keys.execute(
        "UPDATE hub.session_access SET source = 'own', key = NULL, decided_at = %s WHERE session_id = %s",
        keys.hub.clock(),
        session,
    )
    assert _readable(keys, record) == 0
    assert not _renewed(keys, session, stopped_at)
    _limit(keys, own, "blocked", session, at=keys.hub.clock(), identity=record)
    assert _readable(keys, record) == 0
    assert (_run(keys), _told(keys)) == ({}, told)
    with transaction(keys.hub.pool) as connection:
        identity = records.load_subscription(connection, UUID(record))
        assert identity is not None
        shown = refusals.answer(connection, identity, UUID(writer), None, keys.hub.clock(), size=50)
    # a block under the record's own key names the version it was made for; one under the key of the owner names the
    # record, which the history never shows
    kept = {
        limit: version if key == record else None
        for limit, key, version in keys.rows("SELECT id::text, access_key, identity FROM hub.access_limit")
    }
    assert [item["identity"] for item in shown["limits"]] == [kept[item["id"]] for item in shown["limits"]]
    assert {item["kind"] for item in shown["limits"]} == {"blocked"}
    # a block that is kept under both keys since the move back is listed and counted once
    assert len({item["at"] for item in shown["limits"]}) == len(shown["limits"]) == shown["total"]
    assert shown["total"] == len(_causes(keys, own))
    keys.hub.clock.advance(60)
    _new_version(keys, writer, subscription_kind)
    with transaction(keys.hub.pool) as connection:
        limits.renewed(connection, writer, keys.hub.clock(), keys.bill.meter.family)
    assert _renewed(keys, session, stopped_at)


@each_kind()
def test_a_later_confirmed_refusal_takes_back_what_ended_an_earlier_block(keys: Keys, subscription_kind: str) -> None:
    """A reading ends the block of the first refusal. A session placed after that is refused, which confirms that the
    provider refuses the login, and the record moves before the first session may be continued. Its new key holds both
    facts and no block: the first session is not continued, its notice stays and the new owner is told, until a new
    login."""
    writer, reader = keys.bill.scene.writer.id, keys.bill.scene.reader.id
    [session] = _on_own(keys, subscription_kind, 1)
    record, own, stopped_at = _record_id(keys, writer), keys.own_key(writer), keys.hub.clock()
    _limit(keys, own, "blocked", session, at=stopped_at, identity=record)
    _stopped(keys, session)
    assert (_run(keys), _unread(keys)) == ({}, [True])
    assert _readable(keys, record) == 1
    keys.hub.clock.advance(30)
    later, placed = _placed(keys)
    assert placed == Order("subscription", "own")
    keys.hub.clock.advance(30)
    _limit(keys, own, "blocked", later, at=keys.hub.clock(), identity=record)
    keys.hub.clock.advance(30)
    _given(keys, record, writer, reader, subscription_kind)
    keys.execute(ORDERED, record, keys.hub.clock(), session)
    assert _causes(keys, record) == ["reading", "version"]
    assert not _renewed(keys, session, stopped_at)
    with transaction(keys.hub.pool) as connection:
        assert refused_login.close(connection, keys.hub.clock()) == []
    keys.hub.clock.advance(331)
    for _look in range(2):
        assert (_run(keys), _unread(keys)) == ({}, [True, True])
    ref = f"manual:{record}:provider_refused"
    assert _told(keys) == [(writer, ref), (reader, ref)]
    keys.hub.clock.advance(60)
    renewed = "UPDATE hub.credential SET version = version + 1, updated_at = %s WHERE id = %s"
    keys.execute(renewed, keys.hub.clock(), record)
    assert _renewed(keys, session, stopped_at)
    with transaction(keys.hub.pool) as connection:
        assert len(refused_login.close(connection, keys.hub.clock())) == 2


@each_kind()
def test_a_block_of_the_next_record_under_the_key_tells_nobody_of_the_one_that_works(
    keys: Keys, subscription_kind: str
) -> None:
    """The refused record moves and a reading shows that it works. The record that takes its place under the key of the
    former owner is refused there: that says nothing of the one that moved, only a block of its own does."""
    writer, reader = keys.bill.scene.writer.id, keys.bill.scene.reader.id
    [session] = _on_own(keys, subscription_kind, 1)
    moved, own = _record_id(keys, writer), keys.own_key(writer)
    stop = _refused_now(keys, session)
    _limit(keys, own, "blocked", session, at=stop.at, identity=moved)
    following = _older(keys, writer)
    keys.hub.clock.advance(60)
    _given(keys, moved, writer, reader, subscription_kind)
    _readable(keys, moved)
    _taken(keys, following, writer, subscription_kind)
    keys.hub.clock.advance(60)
    _limit(keys, own, "blocked", session, at=keys.hub.clock(), identity=following)

    def told() -> int:
        with transaction(keys.hub.pool) as connection:
            return len(refused_login.tell(connection, stop, keys.hub.clock(), waited=True) or [])

    assert (told(), _told(keys)) == (0, [])
    keys.hub.clock.advance(60)
    [(version,)] = keys.rows("SELECT version::text FROM hub.credential WHERE id = %s", moved)
    _limit(keys, moved, "blocked", session, at=keys.hub.clock(), identity=version)
    assert (told(), _told(keys)) == (1, [(reader, f"manual:{moved}:provider_refused")])


@each_kind()
def test_a_block_kept_before_it_named_its_record_ends_with_the_next_reading(keys: Keys, subscription_kind: str) -> None:
    """Such a block holds until its end as any other and proves nothing, however it was confirmed before. A login that
    is really refused is confirmed again by the blocks that name it, after one more round."""
    writer = keys.bill.scene.writer.id
    [session] = _on_own(keys, subscription_kind, 1)
    record, own, stopped_at = _record_id(keys, writer), keys.own_key(writer), keys.hub.clock()
    _confirming(keys, own, session)
    _limit(keys, own, "blocked", session, at=stopped_at)
    assert not _renewed(keys, session, stopped_at)  # it still holds
    assert _readable(keys, record) == 1
    assert _renewed(keys, session, stopped_at)
    for ended in (1, 0):
        later, order = _placed(keys)
        assert order == Order("subscription", "own")
        keys.hub.clock.advance(60)
        _limit(keys, own, "blocked", later, at=keys.hub.clock(), identity=record)
        assert _readable(keys, record) == ended
    assert _causes(keys, own) == ["reading", "reading", "reading", None]


KEPT_ROW = (
    "INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id, changed_at)"
    " VALUES ('credential', %s, %s, %s, 'user', %s, %s)"
)


@each_kind()
@pytest.mark.parametrize(
    ("then", "was", "now", "found"),
    [
        ("update", {"is_primary": True}, False, True),  # moved with its mark, which it lost there
        ("move", {"is_primary": False}, True, False),  # moved without the mark, which the next move gave it
        ("delete", {"is_primary": True}, None, True),
        ("delete", {"is_primary": False}, None, False),
        ("delete", {}, None, True),  # removed before the history kept the mark
        (None, {}, True, True),
        (None, {}, False, False),
    ],
)
def test_the_mark_at_a_time_is_read_from_the_next_kept_row(
    keys: Keys,
    owner: psycopg.Connection[Any],
    subscription_kind: str,
    *,
    then: str | None,
    was: dict[str, Any],
    now: bool | None,
    found: bool,
) -> None:
    """A move that leaves the mark as it is does not name it, and the record as it is now may say something else."""
    keys.kind = subscription_kind
    writer, reader = keys.bill.scene.writer.id, keys.bill.scene.reader.id
    at, record = keys.hub.clock(), str(uuid7())
    if now is not None:
        record = _further(keys, reader, 20)
        owner.execute("UPDATE hub.credential SET is_primary = %s WHERE id = %s", (now, record))
    key = Jsonb({"id": record})
    owner.execute(KEPT_ROW, ("update", key, Jsonb({"owner_id": writer}), writer, at + timedelta(minutes=1)))
    if then is not None:
        kept = {**was, **({"kind": subscription_kind} if then == "delete" else {})}
        if then == "move":
            kept["owner_id"] = reader
        op = "delete" if then == "delete" else "update"
        owner.execute(KEPT_ROW, (op, key, Jsonb(kept), reader, at + timedelta(minutes=2)))
    names = {"owner": UUID(writer), "kind": subscription_kind, "at": at}
    with transaction(keys.hub.pool) as connection:
        rows = connection.execute(refused_login._MARKED_AT, names).fetchall()
    assert rows == ([(UUID(record),)] if found else [])


def test_the_marked_record_at_a_time_reads_no_row_of_a_renewal(keys: Keys, owner: psycopg.Connection[Any]) -> None:
    """Every renewal keeps a row of its owner; the question reads the index none of them is found in."""
    writer = keys.bill.scene.writer.id
    owner.execute(
        "INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id)"
        " SELECT 'credential', 'update', jsonb_build_object('id', gen_random_uuid()),"
        " jsonb_build_object('version', n), 'user', %s FROM generate_series(1, 5000) n",
        (writer,),
    )
    owner.execute("ANALYZE hub.row_history")
    names = {"owner": UUID(writer), "kind": keys.kind, "at": datetime(2026, 1, 1, tzinfo=UTC)}
    with transaction(keys.hub.pool) as connection:
        rows = connection.execute(f"EXPLAIN {refused_login._MARKED_AT}", names).fetchall()
    assert "row_history_credential_former" in "\n".join(str(row[0]) for row in rows)


def test_a_new_order_for_the_refused_record_is_no_renewal(keys: Keys) -> None:
    """The hub orders the same access again, for example after its device came back; only another one may work."""
    [session] = _on_own(keys, keys.kind, 1)
    stopped_at = keys.hub.clock()
    keys.hub.clock.advance(60)
    keys.execute("UPDATE hub.session_access SET decided_at = %s WHERE session_id = %s", keys.hub.clock(), session)
    assert not _renewed(keys, session, stopped_at)
    other = _further(keys, keys.bill.scene.reader.id, 20)
    keys.execute("UPDATE hub.session_access SET source = 'shared', key = %s WHERE session_id = %s", other, session)
    assert _renewed(keys, session, stopped_at)


@pytest.mark.parametrize(("ended_by", "expected"), [("version", False), ("reading", True), ("success", True)])
def test_a_block_that_ended_without_an_answer_shows_no_working_login(keys: Keys, ended_by: str, expected: bool) -> None:
    [session] = _on_own(keys, keys.kind, 1)
    assert _observe(keys, session, "401") == ("ok", None)
    stopped_at = keys.hub.clock()
    keys.hub.clock.advance(60)
    ended = "UPDATE hub.access_limit SET ended_at = %s, ended_by = %s WHERE kind = 'blocked'"
    keys.execute(ended, keys.hub.clock(), ended_by)
    assert _renewed(keys, session, stopped_at) is expected


@each_kind()
def test_the_refused_login_of_a_subagent_alone_is_told_once(keys: Keys, subscription_kind: str) -> None:
    """Its task goes on working, so no job finds it standing still: the refusal itself tells the person, once per login
    and not once per subagent. A main session is told of by its task's record."""
    writer = keys.bill.scene.writer.id
    main, child = _on_own(keys, subscription_kind)
    context = keys.hub.app.state.hub
    assert _observe(keys, child, "401") == ("ok", None)
    drained(keys)
    model_wake.tell_child(context, _refused_now(keys, child))  # still a main session
    assert _told(keys) == []
    keys.execute(BELOW, main, child)
    with real_decisions(context):
        for _refusal in range(2):
            model_wake.on_refused(*_signal(child, keys.hub.clock()))
        worker.wait()
    assert _told(keys) == [(writer, f"manual:{_record_id(keys, writer)}:provider_refused")]
    model_wake.tell_child(context, _refused_now(keys, str(UUID(int=1))))  # a session that is gone


def _refused_now(keys: Keys, session: str) -> refused_login.Stop:
    return refused_login.Stop(UUID(session), keys.hub.clock())


def _signal(session: str, stopped_at: datetime) -> tuple[str, dict[str, Any]]:
    """The signal the transition of a turn sends whose login was refused at `stopped_at`."""
    step: Any = SimpleNamespace(
        state="idle",
        reason=LOGIN,
        received_at=stopped_at,
        task=SimpleNamespace(id=UUID(int=2)),
        session=SimpleNamespace(id=UUID(session)),
    )
    effects = Effects()
    transitions._rested([step], effects)
    [(name, ids)] = [found for found in effects.signals if found[0] == transitions.LOGIN_REFUSED_SIGNAL]
    signals._check_ids(ids)
    return name, ids


def test_the_signal_of_a_refused_login_carries_the_exact_time_of_the_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    told: list[refused_login.Stop] = []
    monkeypatch.setattr(model_wake, "tell_child", lambda _context, stop: told.append(stop))
    monkeypatch.setattr(worker, "queue", lambda work: work(None))
    stopped_at = datetime(2026, 12, 31, 12, 4, 7, 123457, tzinfo=UTC)
    model_wake.on_refused(*_signal(str(UUID(int=3)), stopped_at))
    assert told == [refused_login.Stop(UUID(int=3), stopped_at)]


REPLACED = (
    "INSERT INTO hub.access_decision (id, session_id, seq, org_id, device_id, trigger, kind, source, chosen, wait,"
    " reason, candidates, applied, decided_at) SELECT gen_random_uuid(), session_id, seq + 1, org_id, device_id,"
    " trigger, 'subscription', 'shared', %s, NULL, NULL, candidates, applied, %s FROM hub.access_decision"
    " WHERE session_id = %s ORDER BY seq DESC LIMIT 1"
)
"""A later order of a session names another record."""


@each_kind()
def test_a_late_worker_tells_the_owner_of_the_refused_login_not_of_its_replacement(
    keys: Keys, subscription_kind: str
) -> None:
    """The hub orders another access for the subagent before the worker comes: the refused login is the one of the order
    at the stop."""
    writer = keys.bill.scene.writer.id
    main, child = _on_own(keys, subscription_kind)
    context = keys.hub.app.state.hub
    assert _observe(keys, child, "401") == ("ok", None)
    drained(keys)
    keys.execute(BELOW, main, child)
    stopped_at = keys.hub.clock()
    other = _further(keys, keys.bill.scene.reader.id, 20)
    keys.hub.clock.advance(5)
    keys.execute(REPLACED, other, keys.hub.clock(), child)
    keys.hub.clock.advance(5)
    with real_decisions(context):
        model_wake.on_refused(*_signal(child, stopped_at))
        worker.wait()
    assert _told(keys) == [(writer, f"manual:{_record_id(keys, writer)}:provider_refused")]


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
        brief(lambda: model_wake.tell_child(context, _refused_now(keys, child)))
        assert [stop.session for stop in model_wake.CHILDREN.left()] == [UUID(child)]
        assert brief(lambda: _run(keys)) == {}
    assert _told(keys) == []
    assert (len(model_wake.LOGINS.left()), list(model_wake.CHILDREN.left().values())) == (1, [2])
    assert _run(keys) == {}
    assert _told(keys) == [(writer, ref)]
    assert (model_wake.LOGINS.left(), model_wake.CHILDREN.left()) == ({}, {})


def test_a_held_notice_lock_holds_up_no_other_notice(keys: Keys) -> None:
    """Red before: the rule of the attention record waited for the lock of this login's notices without a bound, on the
    one thread of all notices. It is refused within a moment now and runs again until it tells."""
    writer = keys.bill.scene.writer.id
    [session] = _on_own(keys, keys.kind, 1)
    assert _observe(keys, session, "401") == ("ok", None)
    drained(keys)
    _stopped(keys, session)
    [(task, category, reason, seq)] = keys.rows(
        "SELECT a.task_id, a.category, a.reason, a.seq FROM hub.task_attention a JOIN hub.session s"
        " ON s.task_id = a.task_id WHERE s.id = %s",
        session,
    )
    assert (category, reason) == MODEL_REFUSED
    occasion = {"task_id": task, "category": category, "reason": reason, "seq": seq, "task_state": "idle"}
    ref = f"manual:{_record_id(keys, writer)}:provider_refused"
    other = threading.Event()
    with real_decisions(keys.hub.app.state.hub):
        with transaction(keys.hub.pool) as connection:
            connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (refused_login.NOTICE_LOCK, ref))
            worker.on_task_attention("task.attention", occasion)
            worker.queue(lambda _context: other.set())
            assert other.wait(LIMIT), "the other work of the lane waits for the lock of this notice"
            assert _told(keys) == []
        worker.wait()
        assert _told(keys) == [(writer, ref)]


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
        model_wake.tell_child(keys.hub.app.state.hub, _refused_now(keys, child))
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
