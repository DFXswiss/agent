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

import pytest

from agent_hub import signals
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
from agent_hub.subscriptions import need
from tests.platform.hub.conftest import contracts_registry, real_decisions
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


def _kept_version(keys: Keys, owner: str, kind: str) -> None:
    """A write of the owner's primary record that keeps its login, as a new name, a new key and a transfer are stored
    (`records.SAME_LOGIN`)."""
    kept = records.SAME_LOGIN.format(c="credential", version="version + 1")
    keys.execute(
        f"UPDATE hub.credential SET version = version + 1, updated_at = %s, {kept}"
        " WHERE owner_id = %s AND kind = %s AND is_primary",
        keys.hub.clock(),
        owner,
        kind,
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
        _kept_version(keys, writer, subscription_kind)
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
    _kept_version(keys, writer, subscription_kind)
    assert _run(keys) == {"planned": 1}


def _renewed(keys: Keys, session: str, stopped_at: datetime) -> bool:
    with transaction(keys.hub.pool) as connection:
        return refused_login.renewed(connection, UUID(session), stopped_at, keys.hub.clock())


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
