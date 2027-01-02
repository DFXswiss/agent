"""U-HUB-scheduler (inputs and re-scheduling): candidates from the database, and waiting sessions placed when a device
connects, reports capacity or is assigned (03-api.md section 4.6.2; ADR-013; R-0.3, R-0.4)."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest

from agent_hub import signals
from agent_hub.device.features import AGENT_CODEX
from agent_hub.jobs import check_jobs
from agent_hub.registry import JOBS, SIGNAL_SUBSCRIBERS, concat_sequences, discover
from agent_hub.scheduler import jobs, load, reschedule
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.scheduler.core import NoPlacement, Placement
from agent_hub.sessions import model_retry, transitions
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.failover.test_keyless import EPOCH, _check, _wrap
from tests.platform.hub.failover.test_outdated import _monitor_on
from tests.platform.hub.failover.test_sweep import two
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.starts.support import agent
from tests.platform.hub.tasks.support import CAPACITY, CODEX, Desk, hints

__all__ = ["two"]


def test_candidates_come_from_assignments_presence_capacity_and_vms(desk: Desk) -> None:
    device, other = desk.scene.device, desk.scene.other_device
    desk.vm(other, "assigning")
    desk.vm(other, "deleted")
    desk.vm(device, "pool", wg=desk.scene.draft.default_wg)
    with desk.hub.pool.connection() as connection:
        found = load.candidates(connection, desk.wg, desk.hub.clock(), 30)
        assert [(item.device_id, item.online, [vm.state for vm in item.vms]) for item in found] == sorted(
            [(device.id, True, []), (other.id, True, ["other"])]
        )
        # both report the same score: the smaller device ID decides, a VM that does not run yet attracts nothing
        first = min(device.id, other.id)
        assert load.decide(connection, desk.wg, desk.hub.clock(), 30) == Placement(
            first, 8000 if first == other.id else 3000
        )
        assert [item.load.score for item in found if item.load is not None] == [25, 25]
    # the stored score decides: the lower one takes the session
    desk.measure(other, 10, 5)
    with desk.hub.pool.connection() as connection:
        assert load.decide(connection, desk.wg, desk.hub.clock(), 30) == Placement(other.id, 8000)
    desk.measure(device, 3, 9)
    with desk.hub.pool.connection() as connection:
        assert load.decide(connection, desk.wg, desk.hub.clock(), 30) == Placement(device.id, 3000)
    desk.online(device, seen=desk.hub.clock() - timedelta(seconds=30))
    desk.offline(other)
    with desk.hub.pool.connection() as connection:
        assert load.decide(connection, desk.wg, desk.hub.clock(), 30) == NoPlacement("device_offline")
        assert load.decide(connection, desk.scene.draft.default_wg, desk.hub.clock(), 30) == NoPlacement("no_device")


def test_removed_or_inactive_devices_are_no_candidates(desk: Desk) -> None:
    desk.execute("UPDATE hub.device SET state = 'decertified' WHERE id = %s", desk.scene.device.id)
    desk.execute("UPDATE hub.org_member SET removed_seq = 99 WHERE principal_id = %s", desk.scene.other_device.id)
    with desk.hub.pool.connection() as connection:
        assert load.candidates(connection, desk.wg, desk.hub.clock(), 30) == []


def waiting(desk: Desk, program: dict[str, Any] | None = None) -> tuple[str, str]:
    desk.offline(desk.scene.device)
    desk.offline(desk.scene.other_device)
    return desk.started(program=program)


def test_presence_places_waiting_sessions(desk: Desk, published: MemoryPublisher) -> None:
    task, session = waiting(desk)
    scheduler_signals.bind(desk.hub.app.state.hub)
    published.clear()
    desk.online(desk.scene.other_device)
    signals.emit("device.presence", device_id=UUID(desk.scene.other_device.id), online=1)
    scheduler_signals.wait()
    assert desk.session(session)["device_id"] == desk.scene.other_device.id
    assert desk.task(task)["state"] == "starting"
    assert hints(published, desk.scene.other_device, "session.start") == [
        {"type": "session.start", "session_id": session}
    ]


def test_capacity_changes_the_reason_and_then_places(desk: Desk, published: MemoryPublisher) -> None:
    full = {
        "vm_memory_budget_mib": 8,
        "vm_memory_used_mib": 8,
        "pool_ready": 0,
        "memory_measured_free_mib": 0,
    }
    task, session = waiting(desk)
    scheduler_signals.bind(desk.hub.app.state.hub)
    desk.online(desk.scene.device, full)
    signals.emit("device.presence", device_id=UUID(desk.scene.device.id), online=1)
    scheduler_signals.wait()
    detail = desk.task(task)
    assert (detail["state"], detail["state_reason"]) == ("scheduling", "capacity_exhausted")
    transitions = desk.rows("SELECT count(*) FROM hub.task_transition WHERE task_id = %s", task)
    # the same reason again changes nothing
    signals.emit("device.capacity", device_id=UUID(desk.scene.device.id))
    scheduler_signals.wait()
    assert desk.rows("SELECT count(*) FROM hub.task_transition WHERE task_id = %s", task) == transitions
    desk.set_capacity(desk.scene.device, {**full, "memory_measured_free_mib": 8192})
    signals.emit("device.capacity", device_id=UUID(desk.scene.device.id))
    scheduler_signals.wait()
    assert desk.session(session)["device_id"] == desk.scene.device.id


def test_an_assignment_in_the_log_places_waiting_sessions(world: World) -> None:
    desk = Desk.build(world)
    desk.offline(desk.scene.device)
    desk.online(desk.scene.device)
    desk.execute("UPDATE hub.wg_device SET unassigned_seq = 99 WHERE wg_id = %s", desk.wg)
    response = desk.create(desk.scene.writer)
    assert response.status_code == 200
    # the answer names the session waiting ("queued"); the worker right after it finds no device (ADR-2431 decision 9)
    assert response.json()["task"]["state_reason"] is None
    assert desk.task(response.json()["task"]["task_id"])["state_reason"] == "no_device"
    # a task that waits because its devices went away after it was created
    desk.execute("UPDATE hub.wg_device SET unassigned_seq = NULL WHERE wg_id = %s", desk.wg)
    desk.offline(desk.scene.device)
    task, session = desk.started()
    scheduler_signals.bind(desk.hub.app.state.hub)
    desk.online(desk.scene.device)
    signals.emit("log.appended", org_id=UUID(desk.org), seq=99)
    scheduler_signals.wait()
    assert desk.session(session)["device_id"] == desk.scene.device.id
    assert desk.task(task)["state"] == "starting"


def test_the_sweep_job_binds_and_places(desk: Desk) -> None:
    _, session = waiting(desk)
    closed_task, closed_session = desk.started()
    desk.scene.writer.browser.post(f"/v1/tasks/{closed_task}/close", json={})
    desk.online(desk.scene.device)
    assert jobs.sweep(desk.hub.app.state.hub) == 1
    assert scheduler_signals._context["hub"] is desk.hub.app.state.hub
    assert desk.session(session)["device_id"] == desk.scene.device.id
    assert desk.session(closed_session)["device_id"] is None
    assert jobs.sweep(desk.hub.app.state.hub) == 0


def test_a_session_that_changed_meanwhile_is_skipped(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    _, session = waiting(desk)
    desk.online(desk.scene.device)
    context = desk.hub.app.state.hub
    real = transitions.try_lock_session

    def concurrent(connection: Any, session_id: Any) -> Any:
        """Another writer placed the session between the list and the lock."""
        connection.execute("UPDATE hub.session SET state = 'failed' WHERE id = %s", (session_id,))
        return real(connection, session_id)

    monkeypatch.setattr(reschedule, "try_lock_session", concurrent)
    assert reschedule.reschedule(context, [UUID(desk.wg)]) == 0
    assert desk.session(session)["device_id"] is None
    with desk.hub.pool.connection() as connection:
        assert reschedule.waiting_wgs(connection, desk.hub.clock()) == []


def test_without_assigned_devices_the_reason_is_no_device(desk: Desk) -> None:
    full = {
        "vm_memory_budget_mib": 8,
        "vm_memory_used_mib": 8,
        "pool_ready": 0,
        "memory_measured_free_mib": 0,
    }
    desk.online(desk.scene.device, full)
    desk.online(desk.scene.other_device, full)
    task, _ = desk.started()
    assert desk.task(task)["state_reason"] == "capacity_exhausted"
    desk.execute("UPDATE hub.wg_device SET unassigned_seq = 99 WHERE wg_id = %s", desk.wg)
    reschedule.reschedule(desk.hub.app.state.hub, [UUID(desk.wg)])
    assert desk.task(task)["state_reason"] == "no_device"


def test_signals_without_context_or_with_a_closed_pool_do_nothing(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    _, session = waiting(desk)
    desk.online(desk.scene.device)
    scheduler_signals._context.clear()  # the tasks route bound it
    signals.emit("device.presence", device_id=UUID(desk.scene.device.id), online=1)
    # ADR-2431: the attempts a credential write left for the worker wait for the job's `catch_up` as well
    signals.emit("sessions.model_retry", owner_id=UUID(desk.scene.writer.id))
    assert not scheduler_signals._PLACING.pending
    assert not scheduler_signals._WRITING.pending

    class Closed:
        closed = True

    class Context:
        pool = Closed()

    scheduler_signals.bind(Context())
    signals.emit("device.capacity", device_id=UUID(desk.scene.device.id))
    signals.emit("sessions.model_retry", owner_id=UUID(desk.scene.writer.id))
    scheduler_signals.wait()
    assert desk.session(session)["device_id"] is None


def test_a_failing_reschedule_is_logged(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*_args: Any) -> int:
        raise RuntimeError("database gone")

    monkeypatch.setattr(scheduler_signals, "reschedule", broken)
    scheduler_signals.bind(desk.hub.app.state.hub)
    waiting(desk)
    with caplog.at_level(logging.ERROR, logger="agent_hub.scheduler"):
        signals.emit("log.appended", org_id=UUID(desk.org), seq=1)
        scheduler_signals.wait()
    assert "could not be re-scheduled" in caplog.text


def test_a_failing_model_retry_is_logged(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """ADR-2431: the attempts a credential write left for the worker (`model_retry.continue_later`) that cannot be
    created are logged; the job's `catch_up` creates them later."""

    def broken(*_args: Any) -> int:
        raise RuntimeError("database gone")

    monkeypatch.setattr(model_retry, "continue_later", broken)
    scheduler_signals.bind(desk.hub.app.state.hub)
    with caplog.at_level(logging.ERROR, logger="agent_hub.scheduler"):
        signals.emit("sessions.model_retry", owner_id=UUID(desk.scene.writer.id))
        scheduler_signals.wait()
    assert "the attempts after a model credential could not be created" in caplog.text


def test_a_failing_catch_up_is_logged_and_the_sweep_still_places(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*_args: Any) -> int:
        raise RuntimeError("database gone")

    _, session = waiting(desk)
    desk.online(desk.scene.device)
    monkeypatch.setattr(model_retry, "catch_up", broken)
    with caplog.at_level(logging.ERROR, logger="agent_hub.scheduler"):
        assert jobs.sweep(desk.hub.app.state.hub) == 1
        scheduler_signals.wait()
    assert "could not be caught up" in caplog.text
    assert desk.session(session)["device_id"] == desk.scene.device.id


def test_a_failing_signal_entry_is_logged_and_the_drain_goes_on(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Review 2 of #2046 at 47552016, finding 1: an entry whose work raises is logged as `scheduler.signal_failed`,
    the drain runs the next entry, and it ends with nothing pending and no drain left."""
    ran: list[tuple[str, tuple[Any, ...]]] = []

    def run(where: str, params: tuple[Any, ...]) -> None:
        if where == reschedule.BY_DEVICE:
            raise RuntimeError("signal work broken")
        ran.append((where, params))

    device, org = UUID(int=1), UUID(int=2)
    monkeypatch.setitem(scheduler_signals._context, "hub", object())
    monkeypatch.setattr(scheduler_signals, "run", run)
    with caplog.at_level(logging.ERROR, logger="agent_hub.scheduler"):
        scheduler_signals.on_device("device.presence", {"device_id": device})
        scheduler_signals.on_log("log.appended", {"org_id": org})
        scheduler_signals.wait()
    assert "scheduler.signal_failed work=run" in caplog.text
    assert ran == [(reschedule.BY_ORG, (org,))]
    assert not scheduler_signals._PLACING.pending
    assert not scheduler_signals._PLACING.drain


def test_a_start_somebody_asked_for_does_not_wait_behind_the_signals_of_the_devices(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#4724: a pass of a device's signal does not end; the session a request leaves meanwhile is placed anyway."""
    begun, release = threading.Event(), threading.Event()
    real = scheduler_signals.run

    def run(where: str, params: tuple[Any, ...]) -> None:
        if where == reschedule.BY_DEVICE:
            begun.set()
            assert release.wait(30)
        else:
            real(where, params)

    scheduler_signals.bind(desk.hub.app.state.hub)
    monkeypatch.setattr(scheduler_signals, "run", run)
    _, session = waiting(desk)
    desk.online(desk.scene.device)
    try:
        signals.emit("device.capacity", device_id=UUID(desk.scene.device.id))
        assert begun.wait(30)
        signals.emit("sessions.waiting", wg_id=UUID(desk.wg))
        while (drain := scheduler_signals._STARTING.drain.get("drain")) is not None:
            drain.result(30)
        assert desk.session(session)["device_id"] == desk.scene.device.id
    finally:
        release.set()
        scheduler_signals.wait()


def _two_queues(desk: Desk) -> tuple[list[str], str, UUID]:
    """Three waiting sessions of the scene's workgroup and a younger one of another workgroup, with that workgroup."""
    queue = [session for _task, session in in_turn(desk, None, None, None)]
    draft = desk.scene.draft
    response = desk.create(draft.founder, wg=draft.default_wg)
    assert response.status_code == 200, response.text
    return queue, response.json()["session"]["session_id"], UUID(draft.default_wg)


def _turns_of(monkeypatch: pytest.MonkeyPatch, then: Callable[[], None] = lambda: None) -> list[str]:
    """The sessions in the order of their turns from now on, each left as it is; `then` runs in every turn."""
    turns: list[str] = []

    def turn(_context: Any, _task: UUID, session_id: UUID, *_args: Any, **_kwargs: Any) -> int:
        turns.append(str(session_id))
        then()
        return 0

    monkeypatch.setattr(reschedule, "_placed", turn)
    return turns


def test_a_start_does_not_wait_behind_the_queue_of_another_workgroup(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5918: while the pass of a workgroup with three waiting sessions is under way, another one asks for a start: it
    gets its turn after at most one more session of the queue, not after all of them."""
    queue, asked, other = _two_queues(desk)
    scheduler_signals.bind(desk.hub.app.state.hub)
    scheduler_signals.wait()
    asks = iter([other])

    def ask() -> None:
        for wg in asks:
            scheduler_signals.on_workgroup(wg)

    turns = _turns_of(monkeypatch, ask)
    scheduler_signals.on_workgroup(UUID(desk.wg))
    scheduler_signals.wait()
    assert turns == [queue[0], queue[1], asked, queue[2]]


def test_a_pass_over_two_workgroups_takes_them_in_turn(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """#5918: the pass of a device's signal or of the job: the younger session of the other workgroup comes second."""
    queue, asked, other = _two_queues(desk)
    scheduler_signals.wait()
    turns = _turns_of(monkeypatch)
    assert reschedule.reschedule(desk.hub.app.state.hub, [UUID(desk.wg), other]) == 0
    assert turns == [queue[0], asked, queue[1], queue[2]]


def test_the_urgency_comes_before_the_turn_of_a_workgroup() -> None:
    one, two = UUID(int=1), UUID(int=2)
    rows = [
        (UUID(int=number), UUID(int=number), wg, False, urgency)
        for number, (wg, urgency) in enumerate(
            [(one, "high"), (one, "high"), (one, "normal"), (one, "normal"), (two, "normal")], start=10
        )
    ]
    assert [row[0].int for row in reschedule.in_turn(rows)] == [10, 11, 12, 14, 13]


def test_the_pause_of_a_pass_holds_up_no_other_and_a_failing_step_ends_only_its_own(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    ran: list[tuple[int, int]] = []
    begun, gate = threading.Event(), threading.Event()

    def started(_where: str, params: tuple[Any, ...]) -> Iterator[float]:
        number = params[0].int
        if number == 0:
            begun.set()
            assert gate.wait(30)  # the others are queued while the first step of this pass runs
        for step in range(2):
            ran.append((number, step))
            if number == 2:
                raise RuntimeError("step broken")
            yield 0.2 if number == 1 else 0.0

    monkeypatch.setitem(scheduler_signals._context, "hub", object())
    monkeypatch.setattr(scheduler_signals, "started", started)
    with caplog.at_level(logging.ERROR, logger="agent_hub.scheduler"):
        for number in range(4):
            scheduler_signals.on_workgroup(UUID(int=number))
            assert begun.wait(30)
        gate.set()
        scheduler_signals.wait()
    # the first pass goes on beside the others; the second pauses and comes last; the third ends with its error
    assert ran == [(0, 0), (0, 1), (1, 0), (2, 0), (3, 0), (3, 1), (1, 1)]
    assert "scheduler.signal_failed work=started" in caplog.text
    assert not scheduler_signals._STARTING.pending
    assert not scheduler_signals._STARTING.drain


def test_a_start_that_cannot_be_read_is_logged(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*_args: Any) -> list[UUID]:
        raise RuntimeError("database gone")

    monkeypatch.setattr(scheduler_signals, "waiting_wgs", broken)
    scheduler_signals.bind(desk.hub.app.state.hub)
    with caplog.at_level(logging.ERROR, logger="agent_hub.scheduler"):
        scheduler_signals.on_workgroup(UUID(desk.wg))
        scheduler_signals.wait()
    assert "could not be re-scheduled" in caplog.text
    monkeypatch.setitem(scheduler_signals._context, "hub", SimpleNamespace(pool=SimpleNamespace(closed=True)))
    assert list(scheduler_signals.started(reschedule.BY_WG, (UUID(desk.wg),))) == []


def test_the_attempts_after_a_model_credential_do_not_wait_behind_the_sweep_of_a_retired_device(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#4724: the sweep of a retired device goes on; the attempts a stored credential left are created anyway."""
    begun, release, created = threading.Event(), threading.Event(), list[tuple[Any, ...]]()

    def retired(_where: str, _params: tuple[Any, ...]) -> None:
        begun.set()
        assert release.wait(30)

    def model_retry(_where: str, params: tuple[Any, ...]) -> None:
        created.append(params)

    monkeypatch.setitem(scheduler_signals._context, "hub", object())
    monkeypatch.setattr(scheduler_signals, "retired", retired)
    monkeypatch.setattr(scheduler_signals, "model_retry", model_retry)
    device, owner = UUID(int=1), UUID(int=2)
    try:
        scheduler_signals.on_retired("device.retired", {"device_id": device})
        assert begun.wait(30)
        scheduler_signals.on_model_retry("sessions.model_retry", {"owner_id": owner})
        while (drain := scheduler_signals._WRITING.drain.get("drain")) is not None:
            drain.result(30)
        assert created == [(owner,)]
    finally:
        release.set()
        scheduler_signals.wait()


def test_registrations_are_discovered() -> None:
    subscribers = dict(discover(SIGNAL_SUBSCRIBERS))["scheduler"]
    assert set(subscribers) == {
        "device.presence",
        "device.capacity",
        "wraps.stored",
        "device.pause",
        "device.retired",
        "log.appended",
        "credit.changed",
        "sessions.waiting",  # ADR-2431: a request that left waiting sessions of its workgroup for the worker
        "sessions.model_retry",  # ADR-2431: a credential write that left attempts of the owner's tasks for the worker
    }
    names = [job.name for job in check_jobs(concat_sequences(JOBS))]
    assert "scheduler.reschedule" in names
    assert jobs.JOBS[0].interval_seconds == 15.0


def _waiting_monitor(desk: Desk, epoch: int) -> tuple[str, str]:
    """A monitor task whose main session waits for a device, with a published check sealed under `epoch`; both devices
    online afterwards, the scene's device with the lower score."""
    desk.offline(desk.scene.device)
    desk.offline(desk.scene.other_device)
    task, session = desk.started()
    assert desk.session(session)["device_id"] is None
    _monitor_on(desk, task, check_version=1)
    _check(desk, task, session, epoch)
    desk.online(desk.scene.device, load=(10, 20))
    desk.online(desk.scene.other_device, load=(60, 20))
    return task, session


def _decided(desk: Desk, task: str) -> str:
    """The device `load.decide` gives a new session of the task now."""
    online = desk.hub.app.state.hub.config.device_online_seconds
    with desk.hub.pool.connection() as connection, connection.transaction():
        decision = load.decide(
            connection,
            desk.wg,
            desk.hub.clock(),
            online,
            owner=desk.scene.writer.id,
            task=task,
            model=load.task_model(connection, task),
        )
    assert isinstance(decision, Placement)
    return decision.device_id


def test_the_worker_places_a_monitor_only_where_its_check_s_epochs_are_held(two: Desk) -> None:
    """Finding 2 of Review 1 at 30a48f7 (ADR-940 section 5, ADR-2431): the worker's placement of a waiting monitor
    session (`reschedule._one`, `load.with_monitor_keys`) passes over the device without the wrap of its check's
    epoch, although that device has the lower score and is `load.decide`'s choice without the rule, and places it on
    the device that holds the epoch. While no device holds it, the worker places it where `load.decide` places a new
    session of the task (the monitor never waits for a device that may never come)."""
    low, high = two.scene.device, two.scene.other_device
    context = two.hub.app.state.hub
    scheduler_signals.bind(context)
    task, session = _waiting_monitor(two, EPOCH)
    assert _decided(two, task) == low.id  # nobody holds the epoch: the lower score
    _wrap(two, high)
    assert _decided(two, task) == high.id
    scheduler_signals.on_workgroup(UUID(two.wg))
    scheduler_signals.wait()
    assert two.session(session)["device_id"] == high.id
    # a monitor whose check's epoch no device holds: where `load.decide` places a new session of it
    other_task, other = _waiting_monitor(two, EPOCH + 1)
    expected = _decided(two, other_task)
    scheduler_signals.on_workgroup(UUID(two.wg))
    scheduler_signals.wait()
    assert two.session(other)["device_id"] == expected
    assert two.task(other_task)["state"] == "starting"


def test_a_waiting_session_goes_to_the_device_that_keeps_the_parked_orchestrator(desk: Desk) -> None:
    """ADR-940 section 7: the main session of a hosted orchestrator waited for a device while the state of its parked
    predecessor lies on the busier one: the worker (`reschedule._one`) prefers that device to the lower score."""
    keeper, cool = desk.scene.device, desk.scene.other_device
    task, session = waiting(desk)
    now, owner, ended = desk.hub.clock(), desk.scene.writer.id, new_id()
    desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, state_reason,"
        " created_at, ended_at) SELECT %s, task_id, org_id, wg_id, owner_id, %s, 0, 'failed', 'device_failed', %s, %s"
        " FROM hub.session WHERE id = %s",
        ended,
        keeper.id,
        now - timedelta(hours=2),
        now - timedelta(hours=1),
        session,
    )
    desk.execute(
        "INSERT INTO hub.hosted_orchestrator_task (task_id, user_id, created_at, number) VALUES (%s, %s, %s, 1)",
        task,
        owner,
        now,
    )
    desk.online(keeper, load=(60, 20))
    desk.online(cool, load=(10, 20))
    assert _decided(desk, task) == cool.id  # nothing parked yet: the lower score
    parked = agent(cast(Any, SimpleNamespace(desk=desk, hub=desk.hub, scene=desk.scene)), owner, ended)
    desk.execute(
        "UPDATE hub.agent SET vm_claim = 'missing', vm_claim_at = %s, vm_claim_missing_since = %s WHERE id = %s",
        now,
        now,
        parked,
    )
    assert reschedule.reschedule(desk.hub.app.state.hub, [UUID(desk.wg)]) == 1
    assert desk.session(session)["device_id"] == keeper.id


def runs_both(desk: Desk, device: Actor) -> None:
    """The device's runner announces the second program as well."""
    desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", [AGENT_CODEX], device.id)


def in_turn(desk: Desk, *programs: dict[str, Any] | None) -> list[tuple[str, str]]:
    """A waiting task with its session per program (None: the first one), placed in this order: each a second younger
    than the one before."""
    found = []
    for program in programs:
        found.append(waiting(desk, program))
        desk.hub.clock.advance(1)
    return found


def test_placements_are_booked_on_the_candidates(desk: Desk) -> None:
    """Four waiting sessions - of the first program, the second, the first and the second - and two devices, one of them
    with free RAM for one session VM: the first session's VM is booked there, so no second one fits and the sessions of
    the other program wait; the third session joins the first one's VM and is booked nothing (ADR-3028)."""
    one = {
        "vm_memory_budget_mib": 8192,
        "vm_memory_used_mib": 0,
        "pool_ready": 0,
        "memory_measured_free_mib": 8192,
    }
    found = in_turn(desk, None, CODEX, None, CODEX)
    sessions = [session for _task, session in found]
    low, high = desk.scene.other_device, desk.scene.device
    for device, free, measured in ((low, 8192, (10, 20)), (high, 0, (60, 20))):
        desk.online(device, {**one, "memory_measured_free_mib": free}, load=measured)
        runs_both(desk, device)
    assert reschedule.reschedule(desk.hub.app.state.hub, [UUID(desk.wg)]) == 2
    assert [desk.session(session)["device_id"] for session in sessions] == [low.id, None, low.id, None]
    assert [desk.task(task)["state_reason"] for task, _session in found[1::2]] == ["capacity_exhausted"] * 2
    # with room for a VM of its own the first of them starts one, and the second joins it
    desk.online(high, one, load=(60, 20))
    runs_both(desk, high)
    assert reschedule.reschedule(desk.hub.app.state.hub, [UUID(desk.wg)]) == 2
    assert [desk.session(session)["device_id"] for session in sessions] == [low.id, high.id, low.id, high.id]


def test_a_round_spreads_over_the_devices_by_their_occupancy(desk: Desk, caplog: pytest.LogCaptureFixture) -> None:
    """ADR-1452 (amending ADR-819 section 7): the stored scores do not move within a round, but each session's
    transaction counts the sessions placed before it (`load.refreshed`), so the VMs of the round spread: the first
    goes to the lower score, the second - of the other program, which needs a VM of its own (ADR-3028) - to the other
    device (fewer units), the third joins the VM of the first."""
    sessions = [session for _task, session in in_turn(desk, None, CODEX, None)]
    cool, warm = desk.scene.other_device, desk.scene.device
    desk.online(cool, {**CAPACITY, "cpus": 16}, load=(50, 30))
    desk.online(warm, {**CAPACITY, "cpus": 16}, load=(30, 70))
    runs_both(desk, cool)
    runs_both(desk, warm)
    assert desk.load(cool) is not None
    assert desk.load(warm) is not None
    caplog.set_level(logging.INFO, logger="agent_hub.scheduler")
    assert reschedule.reschedule(desk.hub.app.state.hub, [UUID(desk.wg)]) == 3
    assert [desk.session(session)["device_id"] for session in sessions] == [cool.id, warm.id, cool.id]
    lines = [record.getMessage() for record in caplog.records if "scheduler.placed" in record.getMessage()]
    # each names its round (the hub's counter of decisions, ADR-1452), one more than the one before
    rounds = [int(line.rsplit(" round=", 1)[1]) for line in lines]
    assert rounds == list(range(rounds[0], rounds[0] + len(rounds)))
    placed = [line.rsplit(" round=", 1)[0] for line in lines]
    # the third joins the VM the first one waits for, so the other device is left out
    assert placed == [
        f"scheduler.placed session={sessions[0]} device={cool.id} score=50 new_vm=yes pinned=no"
        f" candidates={cool.id}:50,{warm.id}:70 occupied={cool.id}:0/16,{warm.id}:0/16 not_eligible=-",
        f"scheduler.placed session={sessions[1]} device={warm.id} score=70 new_vm=yes pinned=no"
        f" candidates={warm.id}:70,{cool.id}:50 occupied={warm.id}:0/16,{cool.id}:1/16 not_eligible=-",
        f"scheduler.placed session={sessions[2]} device={cool.id} score=50 new_vm=no pinned=no"
        f" candidates={cool.id}:50 occupied={cool.id}:1/16 not_eligible={warm.id}:running_vm_elsewhere",
    ]
    # nothing was added to the stored score
    stored = desk.load(cool)
    assert stored is not None
    assert stored[0] == 50


def test_a_failing_session_does_not_end_the_pass(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Three waiting sessions; the first one's row is held in the first round, the middle one's turn fails with an
    unexpected error: the error is logged with the session and its task, the other two are placed in the same pass (the
    first in its second round), and the failing one is not taken up again in that round."""
    (_, first), (failing_task, failing), (_, last) = in_turn(desk, None, None, None)
    desk.online(desk.scene.device, {**CAPACITY, "cpus": 16})
    real = reschedule._one
    calls: dict[str, int] = {first: 0, failing: 0, last: 0}

    def flaky(connection: Any, task: Any, waiting: tuple[UUID, UUID, Any], **kwargs: Any) -> int:
        session_id = str(waiting[0])
        calls[session_id] += 1
        if session_id == first and calls[session_id] == 1:
            raise psycopg.errors.LockNotAvailable("another transaction holds the row")
        if session_id == failing:
            raise RuntimeError("unexpected")
        return real(connection, task, waiting, **kwargs)

    monkeypatch.setattr(reschedule, "_one", flaky)
    with caplog.at_level(logging.ERROR, logger="agent_hub.scheduler"):
        assert reschedule.reschedule(desk.hub.app.state.hub, [UUID(desk.wg)]) == 2
    assert desk.session(first)["device_id"] == desk.scene.device.id
    assert desk.session(last)["device_id"] == desk.scene.device.id
    assert desk.session(failing)["device_id"] is None
    assert calls == {first: 2, failing: 1, last: 1}
    failed = [record for record in caplog.records if record.getMessage().startswith("reschedule.failed")]
    assert [record.getMessage() for record in failed] == [f"reschedule.failed session={failing} task={failing_task}"]
    assert failed[0].levelno == logging.ERROR
    assert failed[0].exc_info is not None
