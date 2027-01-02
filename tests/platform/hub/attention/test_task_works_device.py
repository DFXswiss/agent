"""U-HUB-tasks (ADR-4581, the follow-up of its reviews): the task state follows a device through the real paths - the
device socket that connects, sends a heartbeat and goes away (`agent_hub.stream.service`) and the route that retires a
device (`agent_hub.platform.retire`) -, in batches, with a batch that fails; the comparison of the job of the
operations runs in every pass of `operations.expire`, corrects every task in transactions bounded by the time they hold
the audit lock and logs only what it corrected, once and outside the audit lock; a session row keeps the stop of its
last turn through a pause and a resume without a turn; and `GET /v1/tasks/{task}` names the continuation the
runner scheduled whichever record wins, and the refused last turn of the task's main session whatever its row names. A
heartbeat that clears an offline time announces the device as a connect does, and the tasks that depend on the device
follow at once, also one that has no running operation and whose session is being woken."""

from __future__ import annotations

import itertools
import logging
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import wait as wait_all
from dataclasses import fields
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from agent_hub.audit import chain
from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.crypto.encoding import format_time
from agent_hub.notifications import signals as notification_signals
from agent_hub.operations import jobs as operation_jobs
from agent_hub.sessions import derive
from agent_hub.sessions import rows as session_rows
from agent_hub.sessions import signals as session_signals
from agent_hub.sessions import transitions as session_transitions
from agent_hub.sessions.derive import RETRY_STARTS_S
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, lock_task, refresh_task, settle_all
from agent_hub.stream import presence
from agent_hub.stream.publish import MemoryPublisher
from agent_hub.tasks import read
from tests.platform.hub.attention.support import Situation
from tests.platform.hub.attention.test_task_works import _resting_with_operation, _state
from tests.platform.hub.conftest import HubHarness, contracts_registry
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.failover.test_retired_device import operator, retire, unbound
from tests.platform.hub.orgs.support import World
from tests.platform.hub.stream.support import CAPACITY, device_key, free_port, live_hub, wait_for

LIVE_PORT_OFFSET = 14
TASKS = 5
BATCH = 2
"""The batch the tests set: `TASKS` tasks then take three batches, as more than ten take several of ten."""
IDLE, WORKING, SILENT = ("idle", None), ("working", None), ("unknown", "device_silent")
WAITS_FOR_VM = ("pending", "test_vm")


def _resting(situation: Situation, count: int = TASKS) -> list[str]:
    """Tasks whose main session rests on the scene's device while an operation of it runs, in the order of their IDs:
    each is stored `working`."""
    return sorted((_resting_with_operation(situation)[0] for _ in range(count)), key=UUID)


def _states(situation: Situation, tasks: list[str]) -> list[tuple[str, str | None]]:
    return [_state(situation, task) for task in tasks]


def _batches(monkeypatch: pytest.MonkeyPatch, module: Any, *, failing: int | None = None) -> list[list[str]]:
    """The tasks of every `settle_all` the module calls, in the order of the calls; the call number `failing` (from 0)
    raises before it writes anything."""
    seen: list[list[str]] = []
    real = module.settle_all

    def recorded(connection: Any, tasks: Any, now: datetime, actor: Any, effects: Effects) -> list[UUID]:
        seen.append([str(task) for task in tasks])
        if failing is not None and len(seen) == failing + 1:
            raise RuntimeError("batch down")
        found: list[UUID] = real(connection, tasks, now, actor, effects)
        return found

    monkeypatch.setattr(module, "settle_all", recorded)
    return seen


def _lagging_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == "agent_hub.operations" and operation_jobs.LAGGING_METRIC in record.getMessage()
    ]


def _finds_nothing(context: Any, caplog: pytest.LogCaptureFixture) -> None:
    """The comparison has nothing to correct and logs nothing: the event path settled every task."""
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="agent_hub.operations"):
        assert operation_jobs.settle_lagging(context) == 0
    assert _lagging_lines(caplog) == []


def _announcements(monkeypatch: pytest.MonkeyPatch) -> list[tuple[UUID, bool]]:
    """Every `device.presence` the hub announces from now on, in order; each is still announced."""
    announced: list[tuple[UUID, bool]] = []
    real = presence.announce_presence

    def announce(device_id: UUID, online: bool) -> None:
        announced.append((device_id, online))
        real(device_id, online)

    monkeypatch.setattr(presence, "announce_presence", announce)
    return announced


def _offline_unseen(situation: Situation) -> None:
    """The device row says the device is away, and no signal reached a subscriber (the hub process ended first)."""
    device = situation.scene.device.id
    situation.desk.execute("UPDATE hub.device SET offline_since = %s WHERE id = %s", situation.hub.clock(), device)


# --- the device socket (agent_hub.stream.service) ---


def test_the_tasks_follow_a_device_socket_that_goes_away_and_returns_and_a_heartbeat_that_clears_an_offline_time(
    situation: Situation,
    hub: HubHarness,
    bound: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The real path of `device.presence`: the socket of the device closes and opens again. Each change reaches the
    subscriber by its signal, and more tasks than a batch are settled in several transactions. A heartbeat that finds
    an offline time left on the device row while its connection lives (what a connect through a hub process of an
    older release leaves; the sweep that marks a device offline ends the row of its connection as well) clears the
    time and announces the device as a connect does: its tasks follow at once by that event, the comparison of the job
    has nothing left to correct, and a heartbeat that clears nothing announces nothing."""
    monkeypatch.setattr(session_signals, "BATCH", BATCH)
    tasks = _resting(situation)
    assert _states(situation, tasks) == [WORKING] * TASKS
    seen = _batches(monkeypatch, session_signals)
    announced = _announcements(monkeypatch)
    device = situation.scene.device
    key = device_key(hub.keys, device, situation.desk.org)
    with live_hub(hub, free_port(LIVE_PORT_OFFSET)) as live:
        first = live.device(key)
        assert first.hint()["type"] == "hello"
        # the desk's presence row was fresh, so the connect is no change of the presence and settles nothing
        notification_signals.wait()
        assert seen == []
        first.close()
        assert wait_for(lambda: _states(situation, tasks) == [SILENT] * TASKS)  # not idle: the hub cannot know
        notification_signals.wait()
        assert seen == [tasks[0:2], tasks[2:4], tasks[4:5]]
        assert situation.desk.rows("SELECT offline_since IS NOT NULL FROM hub.device WHERE id = %s", device.id) == [
            (True,)
        ]
        assert {situation.kind(task) for task in tasks} == {("unknown", "device_silent")}
        # the device returns: the connect clears the offline time and announces it
        seen.clear()
        second = live.device(key)
        assert second.hint()["type"] == "hello"
        assert wait_for(lambda: _states(situation, tasks) == [WORKING] * TASKS)
        notification_signals.wait()
        assert seen == [tasks[0:2], tasks[2:4], tasks[4:5]]
        assert {situation.kind(task) for task in tasks} == {("working", "operation")}
        # an offline time left on the device row while its connection lives (a connect through a hub process of an
        # older release): the heartbeat clears it and announces the device, and its tasks follow at once by that event
        _offline_unseen(situation)
        assert session_signals.follow_device(hub.app.state.hub, UUID(device.id)) == TASKS
        assert _states(situation, tasks) == [SILENT] * TASKS
        seen.clear()
        announced.clear()
        second.heartbeat()
        assert wait_for(lambda: _states(situation, tasks) == [WORKING] * TASKS)
        notification_signals.wait()
        assert announced == [(UUID(device.id), True)]
        assert seen == [tasks[0:2], tasks[2:4], tasks[4:5]]
        assert situation.desk.rows("SELECT offline_since FROM hub.device WHERE id = %s", device.id) == [(None,)]
        assert {situation.kind(task) for task in tasks} == {("working", "operation")}
        # no pass of the job was needed: the comparison finds nothing to correct and logs no loss of the event path
        _finds_nothing(hub.app.state.hub, caplog)
        # a heartbeat that clears nothing announces nothing; the socket handles its frames in order, so once the
        # heartbeat after it is stored it is done with
        seen.clear()
        announced.clear()
        second.heartbeat()
        second.heartbeat({**CAPACITY, "pool_ready": 3})
        ready = "SELECT capacity ->> 'pool_ready' FROM hub.device WHERE id = %s"
        assert wait_for(lambda: situation.desk.rows(ready, device.id) == [("3",)])
        notification_signals.wait()
        assert announced == []
        assert seen == []
        assert _states(situation, tasks) == [WORKING] * TASKS


def test_a_task_that_is_only_being_woken_follows_the_heartbeat_that_clears_an_offline_time(
    situation: Situation,
    hub: HubHarness,
    bound: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A task without a running operation whose resting main session is being woken for the end of a step (ADR-4685):
    its state is `idle` whatever its device does, and only its attention record says whether the device can be asked
    (`blocked/wake_pending`) or not (`blocked/wake_unknown`). The comparison of the job starts from the running
    operations and compares the task state, so it never finds such a task; the subscriber of the device's signal reads
    the open wakes as well. So the heartbeat that clears an offline time reaches it by its event, at once."""
    task, operation = _resting_with_operation(situation)
    situation.ops.finish(operation)
    assert _state(situation, task) == IDLE
    assert situation.kind(task) == ("blocked", "wake_pending")
    running = "SELECT count(*) FROM hub.operation WHERE task_id = %s AND state IN ('accepted', 'executing')"
    assert situation.desk.rows(running, task) == [(0,)]
    context = hub.app.state.hub
    device = situation.scene.device
    seen = _batches(monkeypatch, session_signals)
    announced = _announcements(monkeypatch)
    key = device_key(hub.keys, device, situation.desk.org)
    with live_hub(hub, free_port(LIVE_PORT_OFFSET)) as live:
        socket = live.device(key)
        assert socket.hint()["type"] == "hello"
        notification_signals.wait()
        assert seen == []
        # the device row says the device is away and no signal told it: the record is stale, and the comparison does
        # not find the task, since its stored state does not disagree with the derivation
        _offline_unseen(situation)
        _finds_nothing(context, caplog)
        assert situation.kind(task) == ("blocked", "wake_pending")
        assert session_signals.follow_device(context, UUID(device.id)) == 1
        assert situation.kind(task) == ("blocked", "wake_unknown")
        # the heartbeat clears the offline time and announces the device: the record follows by the event
        seen.clear()
        announced.clear()
        socket.heartbeat()
        assert wait_for(lambda: situation.kind(task) == ("blocked", "wake_pending"))
        notification_signals.wait()
        assert announced == [(UUID(device.id), True)]
        assert seen == [[task]]
        assert _state(situation, task) == IDLE  # a wait for the wake is never stored as work
        _finds_nothing(context, caplog)


def _stored_after(situation: Situation, task: str, seq: int) -> list[tuple[str, str | None]]:
    """Every state the hub stored for the task after its transition `seq`, in order."""
    later = "SELECT state, reason FROM hub.task_transition WHERE task_id = %s AND seq > %s ORDER BY seq"
    return [tuple(row) for row in situation.desk.rows(later, task, seq)]


def _last_transition(situation: Situation, task: str) -> int:
    ((seq,),) = situation.desk.rows("SELECT max(seq) FROM hub.task_transition WHERE task_id = %s", task)
    return int(seq)


def _pushed(published: MemoryPublisher, task: str) -> list[tuple[str, str | None]]:
    """The state and the reason of every `task` frame of the task the hub pushed, in order."""
    frames = [item.data for item in published.items() if item.frame == "task"]
    return [(frame["state"], frame["state_reason"]) for frame in frames if str(frame["task_id"]) == task]


def test_a_resting_task_whose_accepted_test_waits_for_its_vm_is_never_working_when_its_device_returns(
    situation: Situation,
    bound: None,
    published: MemoryPublisher,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """KONZEPT E-106 on the event path of the heartbeat (the second review of the pull request that put the
    announcement back): the main session ended its turn, and its `test.run` is `accepted` and only waits for a VM. A
    heartbeat that clears an offline time announces the device and the task follows by that event, but a wait is
    never stored and never pushed as work: the task is `pending` with the cause `test_vm`, before and after the
    return. The counterpart: once the runner reports that the command runs, the task works, and the same return of
    the device stores and pushes it as `working`."""
    task, session = situation.working()
    situation.hub.clock.advance(1)
    operation, _answer = situation.ops.decide(session, "test.run")
    situation.step(session, "idle")
    assert situation.ops.state(operation) == "accepted"
    assert _state(situation, task) == WAITS_FOR_VM
    assert situation.kind(task) == WAITS_FOR_VM
    hub: HubHarness = situation.hub
    context = hub.app.state.hub
    device = situation.scene.device
    seen = _batches(monkeypatch, session_signals)
    announced = _announcements(monkeypatch)
    key = device_key(hub.keys, device, situation.desk.org)

    def away_and_back(socket: Any, expected: tuple[str, str | None]) -> None:
        """The device row says the device is away, the task is unknown, and the heartbeat brings it back."""
        _offline_unseen(situation)
        assert session_signals.follow_device(context, UUID(device.id)) == 1
        assert _state(situation, task) == SILENT
        before = _last_transition(situation, task)
        published.clear()
        seen.clear()
        announced.clear()
        socket.heartbeat()
        assert wait_for(lambda: _state(situation, task) == expected)
        notification_signals.wait()
        assert announced == [(UUID(device.id), True)]
        assert seen == [[task]]
        # exactly one state was stored for the return, the one the derivation gives, and no frame pushed another one
        assert _stored_after(situation, task, before) == [expected]
        pushed = _pushed(published, task)
        assert pushed
        assert set(pushed) == {expected}
        _finds_nothing(context, caplog)

    with live_hub(hub, free_port(LIVE_PORT_OFFSET)) as live:
        socket = live.device(key)
        assert socket.hint()["type"] == "hello"
        notification_signals.wait()
        away_and_back(socket, WAITS_FOR_VM)
        assert situation.kind(task) == WAITS_FOR_VM
        ((waits,),) = situation.desk.rows("SELECT waits FROM hub.task WHERE id = %s", task)
        assert [(wait["cause"], wait["operation_id"]) for wait in waits] == [("test_vm", operation)]
        # the run really runs: the runner's report alone makes the task work
        statuses = situation.ops.step(operation, "executing", test_vm="running")
        assert [status for _seq, status, _error in statuses] == ["ok"]
        assert _state(situation, task) == WORKING
        assert situation.kind(task) == ("working", "operation")
        away_and_back(socket, WORKING)
        assert situation.kind(task) == ("working", "operation")


def test_the_comparison_corrects_a_task_whose_signal_is_still_queued_and_the_subscriber_finds_it_settled(
    situation: Situation, bound: None, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A healthy signal can still wait in the queue of the notification worker when the comparison of the job wins the
    audit lock: the comparison corrects the task and logs a lag, whose line names both causes and claims no proven
    loss. The queued work then runs, reads the task and finds nothing left to store: the transitions are counted
    before the worker is released, so no write of the subscriber escapes, and its `settle_all` corrects no task."""
    task, _operation = _resting_with_operation(situation)
    context = situation.hub.app.state.hub
    device = UUID(situation.scene.device.id)
    seen = _batches(monkeypatch, session_signals)
    corrected: list[list[UUID]] = []
    subscriber: Any = session_signals
    recorded = subscriber.settle_all  # the recording call of `_batches`

    def kept(*call: Any) -> list[UUID]:
        found: list[UUID] = recorded(*call)
        corrected.append(found)
        return found

    monkeypatch.setattr(session_signals, "settle_all", kept)
    gate = threading.Event()

    def busy(_context: Any) -> None:
        gate.wait(30)

    assert notification_signals.queue(busy)
    try:
        _offline_unseen(situation)
        presence.announce_presence(device, False)  # the signal is emitted and its work waits behind the busy worker
        assert device in session_signals._pending
        with caplog.at_level(logging.WARNING, logger="agent_hub.operations"):
            assert operation_jobs.settle_lagging(context) == 1
        assert _state(situation, task) == SILENT
        assert seen == []  # the subscriber has not run yet
        before = _last_transition(situation, task)  # read while the worker is still held: nothing of it is missed
    finally:
        gate.set()
    (line,) = _lagging_lines(caplog)
    assert f"tasks={task}:" in line
    assert "the signal of the change was still queued or the event path lost it" in line
    assert "defect" not in line
    notification_signals.wait()
    assert seen == [[task]]
    assert corrected == [[]]  # the subscriber read the task and corrected nothing
    assert session_signals._pending == set()
    assert _stored_after(situation, task, before) == []
    assert _state(situation, task) == SILENT
    _finds_nothing(context, caplog)


def test_a_heartbeat_clears_an_offline_time_only_for_the_connection_of_the_device(situation: Situation) -> None:
    """The heartbeat of the device's connection clears an offline time left on its row and says so once (`returned`):
    the heartbeats before and after it clear nothing and name no return. A heartbeat of a connection that is no longer
    the device's clears nothing and names none."""
    device = UUID(situation.scene.device.id)
    now = situation.hub.clock()
    row = situation.desk.rows("SELECT hub_instance, connected_at FROM hub.device_presence WHERE device_id = %s", device)
    instance, connected_at = row[0]

    def beat() -> presence.Heartbeat:
        with situation.hub.pool.connection() as connection, connection.transaction():
            return presence.heartbeat(
                connection, device, instance=instance, connected_at=connected_at, now=now, capacity={}
            )

    def outcome(found: presence.Heartbeat) -> tuple[bool, bool, bool]:
        return found.current, found.revoked, found.returned

    names = [field.name for field in fields(presence.Heartbeat)]
    assert names == ["current", "revoked", "capacity_changed", "returned", "refused"]
    assert outcome(beat()) == (True, False, False)
    _offline_unseen(situation)
    assert outcome(beat()) == (True, False, True)
    assert situation.desk.rows("SELECT offline_since FROM hub.device WHERE id = %s", device) == [(None,)]
    assert outcome(beat()) == (True, False, False)
    # a heartbeat of a connection that is no longer the device's clears nothing
    _offline_unseen(situation)
    with situation.hub.pool.connection() as connection, connection.transaction():
        stale = presence.heartbeat(
            connection, device, instance="another", connected_at=connected_at, now=now, capacity={}
        )
    assert stale == presence.Heartbeat(current=False)
    assert situation.desk.rows("SELECT offline_since IS NULL FROM hub.device WHERE id = %s", device) == [(False,)]


def test_a_heartbeat_of_a_device_that_may_no_longer_be_used_clears_no_offline_time_and_announces_no_presence(
    situation: Situation, hub: HubHarness, bound: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A device removed while its socket lives, with an offline time on its row: its heartbeat says `revoked`, leaves
    the offline time and ends the socket, and no `device.presence` says the device is online."""
    device = situation.scene.device
    beats: list[presence.Heartbeat] = []
    announced: list[tuple[UUID, bool]] = []
    real_heartbeat, real_announce = presence.heartbeat, presence.announce_presence

    def heartbeat(*args: Any, **named: Any) -> presence.Heartbeat:
        found = real_heartbeat(*args, **named)
        beats.append(found)
        return found

    def announce(device_id: UUID, online: bool) -> None:
        announced.append((device_id, online))
        real_announce(device_id, online)

    monkeypatch.setattr(presence, "heartbeat", heartbeat)
    monkeypatch.setattr(presence, "announce_presence", announce)
    key = device_key(hub.keys, device, situation.desk.org)
    with live_hub(hub, free_port(LIVE_PORT_OFFSET)) as live:
        socket = live.device(key)
        assert socket.hint()["type"] == "hello"
        _offline_unseen(situation)
        situation.desk.execute("UPDATE hub.device SET state = 'removed' WHERE id = %s", device.id)
        socket.heartbeat()
        # the hub ends the socket after it handled the heartbeat, whatever it announced by then
        assert socket.close_code() is not None
        notification_signals.wait()
    assert beats == [presence.Heartbeat(current=False, revoked=True)]
    assert (UUID(device.id), True) not in announced
    assert situation.desk.rows("SELECT offline_since IS NULL FROM hub.device WHERE id = %s", device.id) == [(False,)]


# --- the retire route (agent_hub.platform.retire) ---


def test_the_tasks_follow_a_retired_device_and_a_failing_batch_is_logged_and_left_to_the_comparison(
    situation: Situation,
    world: World,
    fleet: Fleet,
    *,
    bound: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The real path of `device.retired`: the route stores the retirement, its signal reaches the subscriber, and the
    tasks with a running operation on the device rest. The second of three batches fails: it is logged with its tasks,
    the batch after it still runs, and the comparison of the job corrects what is left and logs it."""
    monkeypatch.setattr(session_signals, "BATCH", BATCH)
    tasks = _resting(situation)
    device = situation.scene.device
    unbound()  # the sweep of the scheduler's subscriber would end the sessions: the states follow the device alone here
    situation.desk.offline(device)  # its connection ended; the device row carries no offline time yet
    assert _states(situation, tasks) == [WORKING] * TASKS
    seen = _batches(monkeypatch, session_signals, failing=1)
    user = operator(world, fleet, situation.desk)
    with caplog.at_level(logging.WARNING):
        answer = retire(user, device)
        notification_signals.wait()
    assert answer["changed"] is True
    assert situation.desk.rows("SELECT retired_at IS NOT NULL, state FROM hub.device WHERE id = %s", device.id) == [
        (True, "removed")
    ]
    assert seen == [tasks[0:2], tasks[2:4], tasks[4:5]]
    assert _states(situation, tasks) == [IDLE, IDLE, WORKING, WORKING, IDLE]
    failed = [record for record in caplog.records if "sessions.follow_device_failed" in record.getMessage()]
    assert [record.name for record in failed] == ["agent_hub.sessions"]
    assert failed[0].getMessage() == f"sessions.follow_device_failed device={device.id} tasks={','.join(tasks[2:4])}"
    assert failed[0].exc_info is not None
    assert _lagging_lines(caplog) == []
    # the comparison beside the event path corrects the two tasks of the lost batch and names exactly them
    context = situation.hub.app.state.hub
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="agent_hub.operations"):
        assert operation_jobs.settle_lagging(context) == 2
        assert operation_jobs.settle_lagging(context) == 0
    assert _states(situation, tasks) == [IDLE] * TASKS
    assert _logged(caplog) == [[tasks[2]], [tasks[3]]]  # the first part has one task, the second what is left


def test_a_retired_device_ends_its_resting_sessions_at_once(
    situation: Situation, world: World, fleet: Fleet, *, bound: None, caplog: pytest.LogCaptureFixture
) -> None:
    """A session that merely rests on the device, without a running operation or a wake, has ended for the hub with the
    retirement: the signal alone stores that, and the comparison has nothing left to correct."""
    task, session = situation.working()
    situation.step(session, "idle")
    device = situation.scene.device
    meaning = "SELECT meaning ->> 'kind' FROM hub.session WHERE id = %s"
    context = situation.hub.app.state.hub
    assert situation.desk.rows(meaning, session) == [("rest",)]
    assert session_signals.follow_device(context, UUID(device.id)) == 0  # a device in use: nothing of it depends on it
    unbound()  # as above: the sweep of the scheduler's subscriber would end the session
    situation.desk.offline(device)
    assert retire(operator(world, fleet, situation.desk), device)["changed"] is True
    notification_signals.wait()
    assert situation.desk.rows(meaning, session) == [("end",)]
    assert _state(situation, task) == IDLE
    _finds_nothing(context, caplog)
    assert session_signals.follow_device(context, UUID(device.id)) == 0  # stored as ended: read no more


# --- one piece of work per device (agent_hub.sessions.signals) ---


def test_signals_of_one_device_that_wait_in_the_queue_are_one_piece_of_work(
    situation: Situation, bound: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    device, other = UUID(situation.scene.device.id), UUID(situation.scene.other_device.id)
    calls: list[UUID] = []
    again: list[UUID] = []

    def followed(_context: Any, device_id: UUID) -> int:
        calls.append(device_id)
        if again:  # a signal that comes while the work runs is pending again: one more pass
            session_signals.on_device("device.retired", {"device_id": again.pop()})
        return 0

    def busy(_context: Any) -> None:
        gate.wait(30)

    monkeypatch.setattr(session_signals, "follow_device", followed)
    gate = threading.Event()
    assert notification_signals.queue(busy)
    try:
        for online in (False, True, False, True, False):  # the device flaps while the worker is busy
            presence.announce_presence(device, online)  # the discovered subscribers, among them `on_device`
        session_signals.on_device("device.retired", {"device_id": device})
        presence.announce_presence(other, False)
        assert session_signals._pending == {device, other}
    finally:
        gate.set()
    notification_signals.wait()
    assert calls == [device, other]
    assert session_signals._pending == set()
    # the next signal queues again, and one that arrives during its pass gives a further pass
    again.append(device)
    presence.announce_presence(device, True)
    notification_signals.wait()
    assert calls == [device, other, device, device]
    assert session_signals._pending == set()


def test_a_signal_without_a_bound_context_leaves_nothing_pending(
    situation: Situation, bound: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    device = UUID(situation.scene.device.id)
    calls: list[UUID] = []

    def followed(_context: Any, device_id: UUID) -> int:
        calls.append(device_id)
        return 0

    monkeypatch.setattr(session_signals, "follow_device", followed)
    context = notification_signals._context.get("hub")
    notification_signals.bind(None)
    try:
        assert notification_signals.queue(lambda _context: None) is False
        session_signals.on_device("device.presence", {"device_id": device, "online": 0})
        assert session_signals._pending == set()
    finally:
        notification_signals.bind(context)
    session_signals.on_device("device.presence", {"device_id": str(device), "online": 0})
    notification_signals.wait()
    assert calls == [device]


# --- the comparison of the job (agent_hub.operations.jobs) ---


def test_every_pass_of_the_expiry_job_runs_the_comparison(
    situation: Situation, caplog: pytest.LogCaptureFixture
) -> None:
    """`operations.expire` ends with `settle_lagging`: a pass that expires nothing still corrects a lagging task."""
    task, operation = _resting_with_operation(situation)
    _offline_unseen(situation)
    context = situation.hub.app.state.hub
    with caplog.at_level(logging.WARNING, logger="agent_hub.operations"):
        assert operation_jobs.expire(context) == 0  # nothing expired
    assert situation.ops.state(operation) == "executing"
    assert _state(situation, task) == SILENT
    assert len(_lagging_lines(caplog)) == 1
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="agent_hub.operations"):
        assert operation_jobs.expire(context) == 0
    assert _lagging_lines(caplog) == []


class Clock:
    """The clock of the comparison in place of `time`: it goes on only with a pause, which then calls `paused`, and
    with the time a test adds."""

    def __init__(self) -> None:
        self.now = 0.0
        self.paused: Callable[[], None] = lambda: None

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.paused()


def _timed(monkeypatch: pytest.MonkeyPatch, *seconds: float) -> tuple[Clock, list[str]]:
    """The comparison on a `Clock` by which each task takes `seconds` under the audit lock, one value per part and the
    last one for all further parts; the tasks it settled, in their order."""
    clock = Clock()
    seen: list[str] = []
    per_task = itertools.chain(seconds, itertools.repeat(seconds[-1]))

    def settled(connection: Any, tasks: Any, now: datetime, actor: Any, effects: Effects) -> list[UUID]:
        seen.extend(str(task) for task in tasks)
        clock.now += next(per_task) * len(tasks)
        return settle_all(connection, tasks, now, actor, effects)

    monkeypatch.setattr(operation_jobs, "time", clock)
    monkeypatch.setattr(operation_jobs, "settle_all", settled)
    return clock, seen


def _logged(caplog: pytest.LogCaptureFixture) -> list[list[str]]:
    """The tasks of each line of the comparison."""
    return [line.split("tasks=")[1].split(":")[0].split(",") for line in _lagging_lines(caplog)]


@pytest.mark.parametrize(
    ("seconds", "batch", "sizes"),
    [
        ([0.001], 10, [1, 4]),  # after the first task all others fit into one hold
        ([0.001], BATCH, [1, 2, 2]),  # no part has more tasks than a batch
        ([0.02], 10, [1, 2, 2]),  # a third task would end after the bound
        ([0.3], 10, [1, 1, 1, 1, 1]),  # a task longer than the bound is a part of its own
        ([0.02, 0.06, 0.02], 10, [1, 2, 1, 1]),  # a part that held the lock too long makes the next one smaller
    ],
)
def test_the_comparison_holds_the_audit_lock_by_time_and_corrects_every_task_in_one_pass(
    situation: Situation,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    seconds: list[float],
    batch: int,
    sizes: list[int],
) -> None:
    """However many tasks lag, a part has as many as fit into the bound by the time the part before took. Between two
    parts the lock is free and what the part corrected is committed; each part is logged once."""
    monkeypatch.setattr(operation_jobs, "BATCH", batch)
    tasks = _resting(situation)
    _offline_unseen(situation)
    context = situation.hub.app.state.hub
    clock, seen = _timed(monkeypatch, *seconds)
    committed: list[int] = []

    def between() -> None:
        with situation.hub.pool.connection() as other, other.transaction():
            chain.try_audit_lock(other)  # raises while the comparison holds the lock
        states = _states(situation, tasks)
        assert states == [SILENT] * len(seen) + [WORKING] * (TASKS - len(seen))
        committed.append(len(seen))

    clock.paused = between
    with caplog.at_level(logging.WARNING, logger="agent_hub.operations"):
        assert operation_jobs.settle_lagging(context) == TASKS
        assert _states(situation, tasks) == [SILENT] * TASKS
        assert operation_jobs.settle_lagging(context) == 0
    assert seen == tasks
    ends = list(itertools.accumulate(sizes))
    assert committed == ends[:-1]
    assert _logged(caplog) == [tasks[end - size : end] for end, size in zip(ends, sizes, strict=True)]


@pytest.mark.parametrize(
    ("tasks", "held", "size"),
    [
        (1, 0.0, 10),  # too short to measure: a whole batch, never more
        (1, 0.004, 10),
        (1, 0.01, 5),
        (4, 0.01, 10),
        (10, 0.1, 5),
        (10, 2.0, 1),  # never less than one task
    ],
)
def test_the_size_of_the_next_part_follows_the_time_per_task_of_the_part_before(
    tasks: int, held: float, size: int
) -> None:
    assert operation_jobs.HOLD_SECONDS * 1000 < chain.BRIEF_WAIT_MS
    assert operation_jobs._size(tasks, held) == size


def test_a_held_audit_lock_does_not_end_the_comparison_before_its_retry_time(
    situation: Situation, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Another writer holds the lock for 0.9 s before every part, longer in all than `RETRY_SECONDS`: the time counts
    from the last part, so the same pass still corrects every task."""
    tasks = _resting(situation)
    _offline_unseen(situation)
    context = situation.hub.app.state.hub
    clock, seen = _timed(monkeypatch, 0.3)
    with situation.hub.pool.connection() as holder:
        holder.autocommit = True
        busy = {"until": 0.9, "parts": 0}

        def writer() -> None:
            if busy["until"] and clock.now >= busy["until"]:
                holder.execute("SELECT pg_advisory_unlock(%s)", (AUDIT_LOCK,))
                busy["until"] = 0.0
            elif not busy["until"] and len(seen) > busy["parts"]:
                holder.execute("SELECT pg_advisory_lock(%s)", (AUDIT_LOCK,))
                busy.update(until=clock.now + 0.9, parts=len(seen))

        clock.paused = writer
        holder.execute("SELECT pg_advisory_lock(%s)", (AUDIT_LOCK,))
        try:
            with caplog.at_level(logging.WARNING, logger="agent_hub.operations"):
                assert operation_jobs.settle_lagging(context) == TASKS
        finally:
            holder.execute("SELECT pg_advisory_unlock_all()")
            holder.autocommit = False
    assert seen == tasks
    assert clock.now > TASKS * 0.9
    assert _states(situation, tasks) == [SILENT] * TASKS
    assert _logged(caplog) == [[task] for task in tasks]


def test_the_comparison_takes_no_audit_lock_for_tasks_that_were_settled_after_the_search(
    situation: Situation, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Each part is compared once more without a lock, so what the event path settled meanwhile costs no writer a
    wait and is no finding."""
    tasks = _resting(situation)
    _offline_unseen(situation)
    context = situation.hub.app.state.hub
    search = operation_jobs._lagging

    def searched(found_by: Any, now: datetime) -> dict[UUID, bool]:
        found = search(found_by, now)
        assert session_signals.follow_device(context, UUID(situation.scene.device.id)) == TASKS
        return found

    def tried(_connection: Any) -> None:
        raise AssertionError("the comparison tried the audit lock")

    monkeypatch.setattr(operation_jobs, "_lagging", searched)
    monkeypatch.setattr(operation_jobs, "try_audit_lock", tried)
    with caplog.at_level(logging.WARNING, logger="agent_hub.operations"):
        assert operation_jobs.settle_lagging(context) == 0
    assert _states(situation, tasks) == [SILENT] * TASKS
    assert _lagging_lines(caplog) == []


def test_the_comparison_never_waits_for_the_audit_lock_and_logs_nothing_while_it_is_held(
    situation: Situation, caplog: pytest.LogCaptureFixture
) -> None:
    """It only tries the lock, again and again for `RETRY_SECONDS`, and then leaves the task to the next pass."""
    task, _operation = _resting_with_operation(situation)
    _offline_unseen(situation)
    context = situation.hub.app.state.hub
    with caplog.at_level(logging.WARNING, logger="agent_hub.operations"):
        with ThreadPoolExecutor(1) as executor, situation.hub.pool.connection() as holder:
            with holder.transaction():
                holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
                running = executor.submit(operation_jobs.settle_lagging, context)
                done, _waiting = wait_all([running], timeout=10)
            assert done, "the comparison waited for the audit lock"
            assert running.result() == 0
        assert _state(situation, task) == WORKING
        assert _lagging_lines(caplog) == []
        # the next pass finds the task again and corrects it
        assert operation_jobs.settle_lagging(context) == 1
    assert _state(situation, task) == SILENT
    assert len(_lagging_lines(caplog)) == 1


def test_a_task_an_event_settled_between_the_search_and_the_lock_is_no_finding(
    situation: Situation, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The search holds no lock: the subscriber of the device's signal may settle the task before the comparison takes
    the audit lock. The comparison reads the task again under the lock of its row and names nothing."""
    tasks = _resting(situation, 2)
    _offline_unseen(situation)
    context = situation.hub.app.state.hub
    device = UUID(situation.scene.device.id)
    stolen: list[str] = []

    def after_the_search(connection: Any) -> None:
        if not stolen:  # the event path settles the first task meanwhile
            stolen.append(tasks[0])
            effects = Effects()
            with context.pool.connection() as other, other.transaction():
                chain.wait_audit_lock(other)
                settle_all(other, [UUID(tasks[0])], context.clock(), HUB, effects)
            effects.flush()
        chain.try_audit_lock(connection)

    monkeypatch.setattr(operation_jobs, "try_audit_lock", after_the_search)
    with caplog.at_level(logging.WARNING, logger="agent_hub.operations"):
        assert operation_jobs.settle_lagging(context) == 1
    assert stolen == [tasks[0]]
    assert _states(situation, tasks) == [SILENT, SILENT]
    lines = _lagging_lines(caplog)
    assert len(lines) == 1
    assert f"tasks={tasks[1]}:" in lines[0]
    assert session_signals.follow_device(context, device) == 2  # and nothing is left to settle
    assert operation_jobs.settle_lagging(context) == 0


def test_the_comparison_logs_after_its_commit_and_outside_the_audit_lock(situation: Situation) -> None:
    """Every audited writer of the hub waits while the audit lock is held, so the line is written after the
    transaction ended: at that time the lock is free and the corrected state is visible to every other transaction."""
    task, _operation = _resting_with_operation(situation)
    _offline_unseen(situation)
    context = situation.hub.app.state.hub
    seen: list[tuple[bool, tuple[str, str | None]]] = []

    class Probe(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if operation_jobs.LAGGING_METRIC not in record.getMessage():
                return
            with situation.hub.pool.connection() as other, other.transaction():
                free = other.execute("SELECT pg_try_advisory_xact_lock(%s)", (AUDIT_LOCK,)).fetchone()
                stored = other.execute("SELECT state, state_reason FROM hub.task WHERE id = %s", (task,)).fetchone()
            assert free is not None
            assert stored is not None
            seen.append((bool(free[0]), (stored[0], stored[1])))

    probe = Probe(level=logging.WARNING)
    operation_jobs.LOG.addHandler(probe)
    try:
        assert operation_jobs.settle_lagging(context) == 1
    finally:
        operation_jobs.LOG.removeHandler(probe)
    assert seen == [(True, SILENT)]


# --- the stop a session row keeps (agent_hub.sessions.transitions) ---


def _session(situation: Situation, session: str) -> tuple[str, str | None]:
    return tuple(situation.desk.rows("SELECT state, state_reason FROM hub.session WHERE id = %s", session)[0])


def test_a_session_row_keeps_the_stop_through_pauses_and_resumes_without_a_turn(situation: Situation) -> None:
    """The row answers whether the session's last turn was refused in every state between that turn and the next,
    however long its history is: more cycles of a pause and a resume than the 100 transitions the hub serves of a
    session change nothing, the next turn ends it."""
    task, session = situation.working()
    situation.hub.clock.advance(60)
    situation.step(session, "idle", "model_rate_limit")
    assert _session(situation, session) == ("idle", "model_rate_limit")
    for _ in range(40):  # 120 transitions after the stop
        situation.step(session, "suspended")
        assert _session(situation, session) == ("suspended", "model_rate_limit")
        situation.step(session, "resuming")
        assert _session(situation, session) == ("resuming", "model_rate_limit")
        situation.step(session, "idle")
        assert _session(situation, session) == ("idle", "model_rate_limit")
    assert _state(situation, task) == ("idle", "model_rate_limit")
    # suspended once more: the task is still `idle` with the stop, and the served row of its main session names it
    situation.step(session, "suspended")
    assert _state(situation, task) == ("idle", "model_rate_limit")
    body = situation.scene.writer.browser.get(f"/v1/tasks/{task}").json()
    contracts_registry().validate("api/task-get.response.json", body)
    (item,) = body["sessions"]
    assert (item["session"]["state"], item["session"]["state_reason"]) == ("suspended", "model_rate_limit")
    # the served transitions no longer hold the refusal, and they stay as the runner reported them
    assert len(item["transitions"]) == 100
    assert all(move["reason"] is None for move in item["transitions"])
    assert item["transitions"][-1]["state"] == "suspended"
    situation.step(session, "resuming")
    situation.step(session, "idle")
    stored = situation.desk.rows(
        "SELECT count(*) FROM hub.session_transition WHERE session_id = %s AND state = 'idle' AND reason IS NOT NULL",
        session,
    )
    assert stored == [(1,)]
    # the next turn ends the stop: a plain idle after it carries no reason
    situation.step(session, "working")
    assert _session(situation, session) == ("working", None)
    situation.step(session, "idle")
    assert _session(situation, session) == ("idle", None)
    situation.step(session, "suspended")
    situation.step(session, "resuming", "platform_wake")
    situation.step(session, "idle")
    assert _session(situation, session) == ("idle", None)
    assert _state(situation, task) == ("idle", None)


def test_a_session_row_takes_the_reason_an_idle_reports_itself(situation: Situation) -> None:
    """Only a state reported without a reason reads the stop that holds: a pause or a resume with a reason of its own
    names that reason while it lasts, the stop is back with the next state without one, and a newer refusal replaces
    an older one."""
    task, session = situation.working()
    situation.step(session, "idle", "model_overloaded")
    situation.hub.clock.advance(60)  # no continuation was reported: nothing continues the turn any more
    situation.step(session, "suspended", "credit_exhausted")
    assert _session(situation, session) == ("suspended", "credit_exhausted")
    assert _state(situation, task) == ("idle", "model_overloaded")  # the task reads the transitions, not the row
    situation.step(session, "resuming", "platform_wake")
    assert _session(situation, session) == ("resuming", "platform_wake")
    situation.step(session, "idle")
    assert _session(situation, session) == ("idle", "model_overloaded")
    situation.step(session, "working")
    situation.step(session, "idle", "model_billing_error")
    assert _session(situation, session) == ("idle", "model_billing_error")
    situation.step(session, "suspended")
    assert _session(situation, session) == ("suspended", "model_billing_error")
    situation.step(session, "idle")
    assert _session(situation, session) == ("idle", "model_billing_error")
    # the end of the session names the reason of the end, here none
    situation.step(session, "stopping")
    assert _session(situation, session) == ("stopping", None)
    situation.step(session, "stopped")
    assert _session(situation, session) == ("stopped", None)


# --- `retry_at` of GET /v1/tasks/{task} (agent_hub.tasks.read) ---


def _get(situation: Situation, task: str) -> dict[str, Any]:
    response = situation.scene.writer.browser.get(f"/v1/tasks/{task}")
    assert response.status_code == 200, response.text
    body = dict(response.json())
    contracts_registry().validate("api/task-get.response.json", body)
    return body


def _meaning(situation: Situation, task: str, session: str) -> dict[str, Any]:
    """What the row of the session says it does, in the task's answer; the session's own answer and the frame's row say
    the same."""
    (listed,) = [row for row in _get(situation, task)["sessions"] if row["session"]["session_id"] == session]
    response = situation.scene.writer.browser.get(f"/v1/sessions/{session}")
    contracts_registry().validate("api/session-get.response.json", response.json())
    with situation.hub.pool.connection() as connection:
        frame = session_rows.session_frame(connection, session)["session"]
    found: dict[str, Any] = listed["session"]["meaning"]
    assert response.json()["session"]["meaning"] == frame["meaning"] == found
    return found


def test_the_row_of_a_session_says_what_it_does(situation: Situation) -> None:
    """Each meaning in the row the Agent API serves: work, the wait of a held session, a device that does not answer,
    rest after the turn, and the end."""
    task, session = situation.working()
    nothing = {"cause": None, "since": None}
    assert _meaning(situation, task, session) == {"kind": "work", **nothing}
    device = situation.scene.device.id
    context = situation.hub.app.state.hub
    away = situation.hub.clock()
    situation.desk.execute("UPDATE hub.device SET offline_since = %s WHERE id = %s", away, device)
    assert session_signals.follow_device(context, UUID(device)) == 1
    silent = {"kind": "unknown", "cause": "device_silent", "since": format_time(away)}
    assert _meaning(situation, task, session) == silent
    situation.desk.execute("UPDATE hub.device SET offline_since = NULL WHERE id = %s", device)
    session_signals.follow_device(context, UUID(device))
    assert _meaning(situation, task, session) == {"kind": "work", **nothing}
    until = away + timedelta(hours=1)
    held = "UPDATE hub.session SET wait_until = %s, wait_at = %s WHERE id = %s"
    situation.desk.execute(held, until, away, session)
    assert operation_jobs.settle_lagging(context) == 1  # the comparison covers the meaning of a session as well
    assert _meaning(situation, task, session) == {"kind": "wait", "cause": "quota_wait", "since": format_time(away)}
    situation.desk.execute(held, None, None, session)
    situation.hub.clock.advance(1)
    situation.step(session, "idle")
    assert _meaning(situation, task, session) == {"kind": "rest", **nothing}
    situation.step(session, "stopped")
    assert _meaning(situation, task, session) == {"kind": "end", **nothing}


def test_the_frame_of_a_transition_carries_the_new_meaning(situation: Situation) -> None:
    """The frame is recorded before the task is derived: it takes the meaning the derivation stores, without a read of
    its own, and a session whose meaning changes without a transition gets a frame."""
    task, session = situation.working()
    situation.desk.execute("UPDATE hub.session SET state = 'idle' WHERE id = %s", session)
    effects = Effects()
    with situation.hub.pool.connection() as connection, connection.transaction():
        row = lock_task(connection, task)
        assert row is not None
        effects.org_frame(row.org_id, "session", session_rows.session_frame(connection, session))
        refresh_task(connection, row, situation.hub.clock(), HUB, effects)
        again = Effects()
        connection.execute("UPDATE hub.session SET state = 'working' WHERE id = %s", (session,))
        refresh_task(connection, row, situation.hub.clock(), HUB, again)
    for recorded, kind in ((effects, "rest"), (again, "work")):
        frames = [data["session"] for _to, name, data, _wg in recorded.frames if name == "session"]
        assert [(frame["session_id"], frame["meaning"]["kind"]) for frame in frames] == [(session, kind)]


def test_the_task_names_the_continuation_whichever_record_wins(situation: Situation) -> None:
    task, session = situation.working()
    assert _get(situation, task)["retry_at"] is None
    situation.hub.clock.advance(60)
    situation.step(session, "idle", "model_rate_limit")
    assert _get(situation, task)["retry_at"] is None  # the runner reported no continuation yet
    due = situation.hub.clock() + timedelta(minutes=3)
    situation.desk.execute("UPDATE hub.session SET retry_wait_until = %s WHERE id = %s", due, session)
    assert operation_jobs.settle_lagging(situation.hub.app.state.hub) == 1
    body = _get(situation, task)
    assert (body["attention"]["category"], body["attention"]["reason"]) == ("blocked", "model_retry")
    assert body["retry_at"] == body["attention"]["wait_until"] == format_time(due)
    # a record that outranks the continuation carries no time of it: the task still names it
    situation.desk.execute(
        "UPDATE hub.task_attention SET category = 'blocked', reason = 'quota_wait', wait_until = %s WHERE task_id = %s",
        due + timedelta(hours=2),
        task,
    )
    body = _get(situation, task)
    assert (body["attention"]["category"], body["attention"]["reason"]) == ("blocked", "quota_wait")
    assert body["retry_at"] == format_time(due)
    # the hub's clock decides: from the time itself on the turn starts within a bounded time, after it nothing is due
    situation.hub.clock.advance(179)
    assert _get(situation, task)["retry_at"] == format_time(due)
    for seconds in (1, RETRY_STARTS_S - 1):
        situation.hub.clock.advance(seconds)
        assert _get(situation, task)["retry_at"] == format_time(due + timedelta(seconds=RETRY_STARTS_S))
    situation.hub.clock.advance(1)
    assert _get(situation, task)["retry_at"] is None


def test_the_continuation_is_the_earliest_of_the_live_sessions(situation: Situation) -> None:
    task, session = situation.working()
    situation.hub.clock.advance(1)
    operation, answer = situation.ops.decide(session, "subagent.request", dedupe="helper")
    child = answer["child_session_id"]
    situation.scene.sessions[child] = (task, situation.desk.wg)
    situation.ops.finish(operation)
    situation.step(child, "working")
    situation.step(session, "idle", "model_rate_limit")
    situation.step(child, "idle", "model_overloaded")
    now = situation.hub.clock()
    later, sooner = now + timedelta(minutes=10), now + timedelta(minutes=3)
    situation.desk.execute("UPDATE hub.session SET retry_wait_until = %s WHERE id = %s", later, session)
    situation.desk.execute("UPDATE hub.session SET retry_wait_until = %s WHERE id = %s", sooner, child)
    assert _get(situation, task)["retry_at"] == format_time(sooner)
    # a session that ended continues nothing
    situation.step(child, "stopped")
    situation.desk.execute("UPDATE hub.session SET retry_wait_until = %s WHERE id = %s", sooner, child)
    assert _get(situation, task)["retry_at"] == format_time(later)


# --- `main_stop` of GET /v1/tasks/{task} (agent_hub.tasks.read, agent_hub.sessions.derive.main_stop_sql) ---

CYCLES = 35
"""Pauses and resumes without a turn: 105 transitions, more than the 100 the hub serves of a session."""


def _cycle(situation: Situation, session: str, count: int = CYCLES) -> None:
    for _ in range(count):
        situation.step(session, "suspended")
        situation.step(session, "resuming")
        situation.step(session, "idle")


def _main(situation: Situation, task: str) -> tuple[str | None, tuple[str, str | None], list[dict[str, Any]]]:
    """`main_stop` of the task answer, and the state and reason of the row and the served transitions of its one
    session."""
    body = _get(situation, task)
    (item,) = body["sessions"]
    return body["main_stop"], (item["session"]["state"], item["session"]["state_reason"]), item["transitions"]


def test_the_statement_of_the_stop_reads_the_session_as_the_write_of_its_row_does() -> None:
    """`main_stop` and the reason a session row keeps are one rule, written once for each of the two statements."""
    assert derive.held_stop_sql("s.id") == session_transitions._STOP_HELD
    assert derive.MAIN_STOP_STATES == session_transitions._STOP_KEPT


def test_the_task_names_the_refused_last_turn_of_its_main_session_behind_a_pause_with_a_reason_of_its_own(
    situation: Situation,
) -> None:
    """The main session's turn is refused, the session is suspended and resumed 35 times without a turn and then
    suspended for model quota: its row names the pause, the served transitions no longer hold the refusal, and the
    task answer still says that the last turn of the main session was refused, with its class. A resume with a wake
    reason changes nothing; the next turn ends it."""
    task, session = situation.working()
    assert _main(situation, task)[:2] == (None, ("working", None))
    situation.hub.clock.advance(60)
    situation.step(session, "idle", "model_rate_limit")
    assert _main(situation, task)[:2] == ("model_rate_limit", ("idle", "model_rate_limit"))
    _cycle(situation, session)
    situation.step(session, "suspended", "model_quota_exhausted")
    stop, row, served = _main(situation, task)
    assert row == ("suspended", "model_quota_exhausted")
    assert len(served) == 100
    assert not [move for move in served if move["reason"] in derive.MODEL_STOP_REASONS]
    assert stop == "model_rate_limit"
    assert _state(situation, task) == ("idle", "model_rate_limit")
    # a pause for credit or the cost bound, and a resume with a wake reason, name their reason on the row as well
    situation.step(session, "resuming", "platform_wake")
    assert _main(situation, task)[:2] == ("model_rate_limit", ("resuming", "platform_wake"))
    for pause in ("credit_exhausted", "budget_exceeded"):
        situation.step(session, "suspended", pause)
        assert _main(situation, task)[:2] == ("model_rate_limit", ("suspended", pause))
        situation.step(session, "resuming", "terminal_wake")
        assert _main(situation, task)[:2] == ("model_rate_limit", ("resuming", "terminal_wake"))
    situation.step(session, "idle")
    assert _main(situation, task)[:2] == ("model_rate_limit", ("idle", "model_rate_limit"))
    # a newer refusal replaces the older one, and the turn that works ends it
    situation.step(session, "working")
    assert _main(situation, task)[:2] == (None, ("working", None))
    situation.step(session, "idle", "model_overloaded")
    assert _main(situation, task)[0] == "model_overloaded"
    situation.step(session, "working")
    situation.step(session, "idle")
    assert _main(situation, task)[:2] == (None, ("idle", None))


def test_the_task_names_no_refusal_of_a_main_session_whose_later_turn_worked(situation: Situation) -> None:
    """A refusal, then a turn that worked and ended normally, then the same pauses and the quota pause: the newest
    `working` transition decides over the whole history, so the task answer names no refused last turn."""
    task, session = situation.working()
    situation.hub.clock.advance(60)
    situation.step(session, "idle", "model_rate_limit")
    _cycle(situation, session, 2)
    situation.step(session, "working")
    situation.step(session, "idle")
    _cycle(situation, session)
    situation.step(session, "suspended", "model_quota_exhausted")
    stop, row, served = _main(situation, task)
    assert row == ("suspended", "model_quota_exhausted")
    assert len(served) == 100
    assert not [move for move in served if move["state"] == "working"]  # the turn that worked is cut off as well
    assert stop is None
    assert _state(situation, task) == ("idle", None)


def test_the_stop_of_a_subagent_and_an_ended_main_session_are_no_refused_last_turn_of_the_main_session(
    situation: Situation,
) -> None:
    """`main_stop` is the main session's alone: a task that carries the stop of a subagent names none while its main
    session ended its own turn normally. A main session that ends has no last turn anybody waits for."""
    task, session = situation.working()
    situation.hub.clock.advance(1)
    operation, answer = situation.ops.decide(session, "subagent.request", dedupe="helper")
    child = answer["child_session_id"]
    situation.scene.sessions[child] = (task, situation.desk.wg)
    situation.ops.finish(operation)
    situation.step(child, "working")
    situation.step(session, "idle")
    situation.step(child, "idle", "model_overloaded")
    body = _get(situation, task)
    # the runner's report of the continuation is still expected: the task waits for nothing else (ADR-4759)
    assert (body["task"]["state"], body["task"]["state_reason"]) == ("pending", "model_retry")
    assert body["main_stop"] is None
    # the main session's own refusal is named, and its end takes it away
    situation.step(session, "working")
    situation.step(session, "idle", "model_billing_error")
    assert _get(situation, task)["main_stop"] == "model_billing_error"
    situation.step(session, "stopping")
    assert _get(situation, task)["main_stop"] is None
    situation.step(session, "stopped")
    assert _get(situation, task)["main_stop"] is None


def test_the_statement_of_the_stop_answers_one_row_also_without_a_session(situation: Situation) -> None:
    """The statement is an aggregate: a task without a session, here an ID no task has, gives both values as null."""
    with situation.hub.pool.connection() as connection:
        found = connection.execute(read.STOP_SQL, {"now": situation.hub.clock(), "task": uuid4()}).fetchall()
        assert found == [(None, None)]
        assert read.stop_facts(connection, uuid4(), situation.hub.clock()) == {"retry_at": None, "main_stop": None}
