"""U-HUB-failover (KONZEPT E-89, ADR-1299 section 3): a new prompt to a device whose runner is below the minimum runner
version is not delivered there - the device counts as offline for it - and the failover sweep continues the resting
session as a successor on a device that meets the minimum, from the newest checkpoint; without such a device the
successor waits `device_outdated` until the rescheduling places it. A running turn is never ended."""

from __future__ import annotations

from typing import cast
from uuid import UUID

import pytest

from agent_hub.device import runner_version
from agent_hub.failover import outdated
from agent_hub.failover import sweep as failed
from agent_hub.scheduler import load, reschedule
from agent_hub.scheduler.core import DEVICE_OUTDATED, NoPlacement
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import TaskRow, lock_task
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.failover.test_sweep import context, mains, routed, state, sweep, two, working
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import Desk, hints

__all__ = ["two"]


def _old(desk: Desk, device: Actor, version: int | None = None) -> None:
    desk.execute("UPDATE hub.device SET runner_version = %s WHERE id = %s", version, device.id)


def _prompted(desk: Desk, task: str) -> str:
    """A follow-up prompt of the writer; its event ID."""
    desk.hub.clock.advance(1)
    response = desk.prompt(desk.scene.writer, task)
    assert response.status_code == 200, response.text
    newest = desk.rows(
        "SELECT id FROM hub.event WHERE task_id = %s AND kind = 'prompt' ORDER BY scope_seq DESC LIMIT 1", task
    )
    return str(newest[0][0])


def test_a_prompt_to_a_resting_session_on_an_old_device_continues_on_a_compliant_one(
    two: Desk, fleet: Fleet, published: MemoryPublisher
) -> None:
    device, other = two.scene.device, two.scene.other_device
    task, lost = working(two)
    two.transition(lost, "idle")
    _old(two, device)
    published.clear()
    event = _prompted(two, task)
    # not delivered there: no hint, and the device state withholds it
    assert hints(published, device, kind="prompt") == []
    assert state(fleet, device)["pending_prompts"] == []
    assert sweep(two) == 1
    found = mains(two, task)
    successor = found[1][0]
    assert found == [
        (lost, "stopped", "device_failed", device.id, None),
        (successor, "requested", None, other.id, lost),
    ]
    assert [prompt.event_id for prompt in routed(two, task)[successor].pending] == [event]
    assert [entry["event_id"] for entry in state(fleet, other)["pending_prompts"]] == [event]
    # nothing more to do
    assert sweep(two) == 0


def test_without_a_compliant_device_the_successor_waits_device_outdated(two: Desk) -> None:
    device, other = two.scene.device, two.scene.other_device
    task, lost = working(two)
    two.transition(lost, "idle")
    _old(two, device)
    _old(two, other)
    _prompted(two, task)
    assert sweep(two) == 1
    found = mains(two, task)
    successor = found[1][0]
    assert found[1] == (successor, "requested", None, None, lost)
    assert (two.task(task)["state"], two.task(task)["state_reason"]) == ("scheduling", "device_outdated")
    # a device that meets the minimum again: the rescheduling places it there
    _old(two, other, runner_version.MINIMUM)
    assert reschedule.reschedule(context(two), [UUID(two.wg)]) == 1
    assert mains(two, task)[1][3] == other.id


def test_a_running_turn_on_an_old_device_is_never_ended(two: Desk, fleet: Fleet) -> None:
    """The prompt waits (withheld) while the turn runs; once the session rests, the sweep continues it elsewhere."""
    device, other = two.scene.device, two.scene.other_device
    task, lost = working(two)
    _old(two, device)
    _prompted(two, task)
    assert state(fleet, device)["pending_prompts"] == []
    assert sweep(two) == 0
    assert mains(two, task)[0][1] == "working"
    two.transition(lost, "idle")
    assert sweep(two) == 1
    assert mains(two, task)[1][3] == other.id


def test_two_prompts_before_one_turn_leave_the_second_pending_and_it_moves(two: Desk) -> None:
    """Review 1 at 74fee18: each delivery step takes one older prompt (`prompts.delivered_count`), so two prompts sent
    before one turn leave the second pending although no prompt came after that turn; the sweep finds it."""
    device, other = two.scene.device, two.scene.other_device
    task, lost = working(two)
    two.transition(lost, "idle")
    _prompted(two, task)
    second = _prompted(two, task)
    two.hub.clock.advance(1)
    two.transition(lost, "working")  # one turn: it delivers the first of the two
    two.transition(lost, "idle")
    assert [prompt.event_id for prompt in routed(two, task)[lost].pending] == [second]
    _old(two, device)
    with two.hub.pool.connection() as connection:
        assert outdated.due(connection, {device.id}, two.hub.clock()) == [UUID(task)]
    assert sweep(two) == 1
    found = mains(two, task)
    assert found[1][3:] == (other.id, lost)
    assert [prompt.event_id for prompt in routed(two, task)[found[1][0]].pending] == [second]


def test_prompts_carried_into_a_resting_session_move_with_it(two: Desk) -> None:
    """A prompt the previous main session did not deliver is carried into the next one (`prompts.carry_over`): the
    next one rests on the old device without having delivered it, and the sweep finds it."""
    device, other = two.scene.device, two.scene.other_device
    task, lost = working(two)
    carried = _prompted(two, task)
    # the device ends the session after its turn with the prompt still pending: the next main session takes it
    two.offline(other)
    two.hub.clock.advance(1)
    two.transition(lost, "stopped")
    nxt = mains(two, task)[1]
    assert nxt[3] == device.id
    two.online(other)
    two.walk(nxt[0], "vm_assigning", "prompt_delivering", "idle")
    assert [prompt.event_id for prompt in routed(two, task)[nxt[0]].pending] == [carried]
    _old(two, device)
    with two.hub.pool.connection() as connection:
        assert outdated.due(connection, {device.id}, two.hub.clock()) == [UUID(task)]
    assert sweep(two) == 1
    successor = mains(two, task)[2]
    assert successor[3:] == (other.id, nxt[0])
    assert [prompt.event_id for prompt in routed(two, task)[successor[0]].pending] == [carried]


def test_the_successor_without_any_candidate_waits_device_outdated_or_for_its_program(
    two: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`decision` without any candidate besides the old device: `device_outdated`, or the program's reason for a task
    pinned to a program no other device runs (`load.no_runtime`)."""
    task, _lost = working(two)
    device = two.scene.device
    source = failed.Failed(device.id, "org", None, two.hub.clock())
    with two.hub.pool.connection() as connection:
        row = cast(TaskRow, lock_task(connection, UUID(task)))
        monkeypatch.setattr(load, "elsewhere", lambda *_args, **_options: load.Inputs([], None, None))
        assert outdated.decision(connection, row, source, two.hub.clock(), 30) == NoPlacement(DEVICE_OUTDATED)
        runtime = "agent.codex-app-server"
        monkeypatch.setattr(load, "elsewhere", lambda *_args, **_options: load.Inputs([], None, runtime))
        assert outdated.decision(connection, row, source, two.hub.clock(), 30) == load.no_runtime(runtime)
        connection.rollback()


def test_the_check_under_the_lock_decides_again(two: Desk) -> None:
    """`handle` reads everything again under the audit lock: a task that no longer exists, a session there that works
    again and a resting one without anything pending are left alone."""
    device = two.scene.device
    window = context(two).config.device_online_seconds
    with two.hub.pool.connection() as connection, connection.transaction():
        assert not outdated.handle(connection, UUID(new_id()), two.hub.clock(), window, Effects())  # no such task
    task, lost = working(two)
    two.transition(lost, "idle")
    _old(two, device)

    def handled() -> bool:
        with two.hub.pool.connection() as connection, connection.transaction():
            return outdated.handle(connection, UUID(task), two.hub.clock(), window, Effects())

    assert not handled()  # it rests with nothing pending
    _prompted(two, task)
    two.transition(lost, "working")  # it works again (the turn of a prompt the runner had taken before)
    assert not handled()  # running work is never ended
    assert mains(two, task) == [(lost, "working", None, device.id, None)]
    two.transition(lost, "idle")
    assert not handled()  # that turn took the prompt: nothing pending
    assert mains(two, task)[0][:2] == (lost, "idle")


def test_a_resting_monitor_session_with_an_undelivered_wake_continues_elsewhere(two: Desk, fleet: Fleet) -> None:
    """A wake is work as well: an old device gets no run, wake or notice (`monitor` of its device state), and the
    resting monitor session with an undelivered wake continues on a compliant device, where the wake is listed."""
    device, other = two.scene.device, two.scene.other_device
    task, lost = working(two)
    two.transition(lost, "idle")
    now = two.hub.clock()
    two.execute(
        "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at, changed_by)"
        " VALUES (%s, 'monitor', 1, 'on', %s, 'web', %s, %s)",
        task,
        two.scene.writer.id,
        now,
        two.scene.writer.id,
    )
    two.execute(
        "INSERT INTO hub.monitor (task_id, org_id, wg_id, state, interval_s, wakes_per_hour, daily_cost_cap_micro_usd,"
        " state_at, created_at, updated_at) SELECT id, org_id, wg_id, 'running', 180, 6, 10000000, %s, %s, %s"
        " FROM hub.task WHERE id = %s",
        now,
        now,
        now,
        task,
    )
    two.execute(
        "INSERT INTO hub.monitor_wake (id, task_id, kind, new_hits, changed_hits, cleared_hits, ordered_at)"
        " VALUES (%s, %s, 'hits', 1, 0, 0, %s)",
        new_id(),
        task,
        now,
    )
    assert state(fleet, device)["monitor"]["wakes"] != []
    _old(two, device)
    assert state(fleet, device)["monitor"]["wakes"] == []
    with two.hub.pool.connection() as connection:
        assert outdated.due(connection, {device.id}, two.hub.clock()) == [UUID(task)]
    assert sweep(two) == 1
    successor = mains(two, task)[1]
    assert successor[3:] == (other.id, lost)


def test_a_presence_from_before_the_migration_ends_nothing(two: Desk) -> None:
    """A connection made before the migration (`runner_reported` false) names a version nobody reported yet: the sweep
    ends no session of that device for it; once the runner connects to this hub and is judged, it does."""
    device, other = two.scene.device, two.scene.other_device
    task, lost = working(two)
    two.transition(lost, "idle")
    _old(two, device)
    _prompted(two, task)
    two.execute("UPDATE hub.device_presence SET runner_reported = false WHERE device_id = %s", device.id)
    assert sweep(two) == 0
    assert mains(two, task)[0][:2] == (lost, "idle")
    two.online(device)  # a connection judged by this hub's live channel
    assert sweep(two) == 1
    assert mains(two, task)[1][3] == other.id


def test_a_resting_session_without_a_new_prompt_stays(two: Desk) -> None:
    task, lost = working(two)
    two.transition(lost, "idle")
    _old(two, two.scene.device)
    with two.hub.pool.connection() as connection:
        assert outdated.devices(connection, two.hub.clock(), context(two).config.device_online_seconds)
    assert sweep(two) == 0
    assert mains(two, task) == [(lost, "idle", None, two.scene.device.id, None)]
