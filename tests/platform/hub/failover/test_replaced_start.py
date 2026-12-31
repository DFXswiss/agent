"""U-HUB-failover (ADR-2928, KONZEPT E-78: no start depends on one certain device): a session that gets no VM on its
device within `watchdog.PLACE_SECONDS` goes on on another device that has room, main session and subagent alike - on
2026-12-26 session 01a2b288 waited 20 minutes on one device and ended `stalled`, and a subagent got no new attempt."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from agent_hub.device.decisions import PRESSURE_IDLE_SECONDS
from agent_hub.device.features import CAPACITY_MOVE, IDLE_LIVE, START_CONFIRMED, SUBAGENT_BESIDE, SUBAGENT_RETRY
from agent_hub.failover import watchdog
from agent_hub.scheduler import health, jobs, occupancy, reschedule, settings
from agent_hub.sessions import child_retry, prompts, recovery
from agent_hub.sessions.effects import Effects
from tests.platform.hub.device.support import CAPACITY
from tests.platform.hub.failover.test_watchdog import (
    context,
    keep_online,
    mains,
    placed_on,
    requests_an_operation,
    run,
)
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_child_retry import _attempts, _child, _refuse, _room, _state
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.outbox.support import item
from tests.platform.hub.tasks.support import Desk

RUNNER = (SUBAGENT_RETRY, CAPACITY_MOVE, START_CONFIRMED, SUBAGENT_BESIDE)
"""What the runner of this change announces, as far as the hub's placement reads it."""


def announce(desk: Desk, *features: str) -> None:
    """Both devices run a runner that announced `features` besides what the scene's devices announce."""
    desk.execute(
        "UPDATE hub.device SET features = features || %s::text[] WHERE id = ANY(%s::uuid[])",
        list(features),
        [desk.scene.device.id, desk.scene.other_device.id],
    )


FULL = {**CAPACITY, "memory_free_mib": 0, "memory_measured_free_mib": 0}
"""The capacity of a device that has no RAM for another session."""


def later(desk: Desk, seconds: float, *, still_full: Sequence[Actor] = ()) -> None:
    """The hub's clock goes on and both devices send a heartbeat: with the scene's capacity, which has room
    (`Desk.online` stores the capacity of each heartbeat), and with `FULL` for the devices of `still_full`."""
    desk.hub.clock.advance(seconds)
    keep_online(desk)
    for device in still_full:
        desk.online(device, FULL)


def full(desk: Desk, device: Actor) -> None:
    """The device has no RAM for another session, until its next heartbeat says otherwise (`later`)."""
    desk.set_capacity(device, FULL)


def other_of(desk: Desk, session: str) -> Actor:
    on_first = desk.session(session)["device_id"] == desk.scene.device.id
    found: Actor = desk.scene.other_device if on_first else desk.scene.device
    return found


@pytest.mark.parametrize("state", ["requested", "vm_assigning"])
def test_a_main_session_without_a_vm_goes_on_on_another_device(desk: Desk, state: str) -> None:
    """The acceptance test of the issue: the start hangs on one device, the task goes on on another."""
    announce(desk, *RUNNER)
    task, first = desk.started()
    if state == "vm_assigning":
        desk.walk(first, state, device=placed_on(desk, first))
    device = desk.session(first)["device_id"]
    later(desk, watchdog.PLACE_SECONDS[state] - 1)
    assert run(desk) == 0
    later(desk, 1)
    assert run(desk) == 1
    found = mains(desk, task)
    assert [row[1:] for row in found] == [("failed", "stalled", None), ("requested", None, "stalled")]
    # the prompt goes with the attempt
    prompt = str(desk.rows("SELECT id FROM hub.event WHERE task_id = %s AND kind = 'prompt'", task)[0][0])
    with desk.hub.pool.connection() as connection:
        assert [each.event_id for each in prompts.routing(connection, [task])[found[1][0]].pending] == [prompt]
    later(desk, 1)  # the scheduler's next run
    assert reschedule.reschedule(context(desk), [UUID(desk.wg)]) == 1
    assert desk.session(found[1][0])["device_id"] not in (None, device)
    assert desk.task(task)["state"] == "starting"


def test_a_start_whose_session_works_is_not_placed_again(desk: Desk) -> None:
    """2026-12-30: the reports of the devices ran behind, and the hub placed starts again whose sessions worked on
    their device, each time one session more. A session that requested an operation has its VM, whatever its
    transitions say yet: it goes nowhere else while it works, although another device has room."""
    announce(desk, *RUNNER)
    task, first = desk.started()
    later(desk, watchdog.PLACE_SECONDS["requested"] - 10)
    requests_an_operation(desk, first)
    later(desk, 10)
    assert run(desk) == 0
    assert [row[1] for row in mains(desk, task)] == ["requested"]  # no second session
    later(desk, watchdog.PLACE_SECONDS["requested"] - 11)
    assert run(desk) == 0
    later(desk, 1)  # it requested nothing since and its transitions never came: the start goes on elsewhere
    assert run(desk) == 1
    assert [row[1:] for row in mains(desk, task)] == [("failed", "stalled", None), ("requested", None, "stalled")]


def test_the_first_device_never_starts_what_goes_on_elsewhere(ops: Ops) -> None:
    """Nothing runs twice: the device whose start hung reports its VM late, and the hub refuses it and names the state
    it ended the session in. Its runner created nothing yet (`agent_runner.sync.confirm`)."""
    desk, outbox = ops.desk, ops.outbox
    announce(desk, *RUNNER)
    task, first = desk.started()
    device = placed_on(desk, first)
    later(desk, watchdog.PLACE_SECONDS["requested"])
    assert run(desk) == 1
    body = {"session_id": first, "state": "vm_ready", "reason": None, "at": outbox.now(-0.01), "vm_id": "vm-0a1b2c3d"}
    answer = outbox.push(item(outbox.position(device) + 1, "session_transition", body), device=device).json()
    [result] = answer["results"]
    assert (result["status"], result["state"]) == ("rejected", "failed")
    assert [row[1] for row in mains(desk, task)] == ["failed", "requested"]
    assert first not in [entry["session_id"] for entry in _state(ops, device)["sessions"]]


def test_a_task_never_ends_because_its_sessions_got_no_vm(desk: Desk) -> None:
    """Beyond `MAX_ATTEMPTS` the attempts wait the hold of a refusal, the task never fails for it."""
    announce(desk, *RUNNER)
    task, _first = desk.started()
    for round_ in range(recovery.MAX_ATTEMPTS + 2):
        later(desk, watchdog.PLACE_SECONDS["requested"])
        assert run(desk) == 1
        attempt = mains(desk, task)[-1][0]
        held = desk.rows("SELECT not_before > created_at FROM hub.session WHERE id = %s", attempt)
        assert held == [(round_ >= recovery.MAX_ATTEMPTS,)]
        later(desk, settings.refusal_hold_seconds() + 1)
        assert reschedule.reschedule(context(desk), [UUID(desk.wg)]) == 1
    assert desk.task(task)["state"] == "starting"


def for_a_terminal(desk: Desk) -> tuple[str, str]:
    """A task started without a first prompt (KONZEPT E-56) and its session."""
    task = new_id()
    meta = desk.scene.wg_event(desk.scene.writer, "task.meta", task=task, scope_id=desk.wg, wg=desk.wg)
    body = {"task_id": task, "wg_id": desk.wg, "events": [meta], "start": True}
    response = desk.scene.writer.browser.post("/v1/tasks", json=body)
    assert response.status_code == 200, response.text
    return task, str(response.json()["session"]["session_id"])


def test_a_session_without_a_prompt_that_only_waits_for_room_counts_as_no_start_failure(desk: Desk) -> None:
    """Review 2 of #4588: without a prompt no attempt of a refusal follows, and the start on a full device ended
    `stalled` after all, which counts against the device."""
    announce(desk, *RUNNER)
    task, first = for_a_terminal(desk)
    device = placed_on(desk, first)
    both = (desk.scene.device, desk.scene.other_device)
    later(desk, watchdog.PLACE_SECONDS["requested"], still_full=both)
    assert run(desk) == 1
    [ended, attempt] = mains(desk, task)
    assert ended[1:3] == ("failed", "capacity_exhausted")
    assert attempt[1:] == ("requested", None, "capacity_exhausted")
    with desk.hub.pool.connection() as connection:
        assert not health.failures(connection, desk.hub.clock(), [str(device.id)])
    later(desk, 1, still_full=both)
    assert reschedule.reschedule(context(desk), [UUID(desk.wg)]) == 0
    assert desk.session(attempt[0])["device_id"] is None
    later(desk, 1, still_full=[other_of(desk, first)])  # the device of the start reports room again, the other none
    assert reschedule.reschedule(context(desk), [UUID(desk.wg)]) == 1
    assert desk.session(attempt[0])["device_id"] == device.id


def test_a_session_started_without_a_prompt_goes_on_elsewhere_too(desk: Desk) -> None:
    """KONZEPT E-56: a session that waits for its person in its terminal has no prompt to carry over; its start goes on
    on another device like any other, and names the person who started it."""
    announce(desk, *RUNNER)
    task, first = for_a_terminal(desk)
    later(desk, watchdog.PLACE_SECONDS["requested"])
    assert run(desk) == 1
    found = mains(desk, task)
    assert [row[1:] for row in found] == [("failed", "stalled", None), ("requested", None, "stalled")]
    started = "SELECT triggered_by FROM hub.session WHERE id = %s"
    assert desk.rows(started, found[1][0]) == desk.rows(started, first)
    later(desk, 1)
    assert reschedule.reschedule(context(desk), [UUID(desk.wg)]) == 1
    assert desk.session(found[1][0])["device_id"] not in (None, desk.session(first)["device_id"])


@pytest.mark.parametrize("why", ["older_runner", "no_room"])
def test_otherwise_the_start_goes_on_until_the_long_limit_and_is_placed_again_then(desk: Desk, why: str) -> None:
    """An older runner may still start a session the hub ended, and without room elsewhere a slow start is the best
    there is: both keep the long limit - half of the former 1200 s -, and then the session is placed again, never
    held as after a start that broke off."""
    announce(desk, *(RUNNER if why == "no_room" else (SUBAGENT_RETRY,)))
    task, first = desk.started()
    if why == "no_room":
        full(desk, other_of(desk, first))
    desk.hub.clock.advance(watchdog.PLACE_SECONDS["requested"])
    desk.online(placed_on(desk, first))
    assert run(desk) == 0
    assert watchdog.MAX_SECONDS["requested"] == watchdog.MAX_SECONDS["vm_assigning"] == 600
    desk.hub.clock.advance(watchdog.MAX_SECONDS["requested"] - watchdog.PLACE_SECONDS["requested"] - 1)
    desk.online(placed_on(desk, first))
    assert run(desk) == 0
    desk.hub.clock.advance(1)
    desk.online(placed_on(desk, first))
    assert run(desk) == 1
    found = mains(desk, task)
    assert found[0][1:3] == ("failed", "stalled")
    assert desk.rows("SELECT not_before = created_at FROM hub.session WHERE id = %s", found[1][0]) == [(True,)]


def test_a_start_its_device_took_up_ends_stalled_also_without_room(desk: Desk) -> None:
    """A session in `vm_assigning` waits for no room: its device took it up instead of refusing it, and its own VM may
    be what fills the device. It ends `stalled` after the long limit, which counts against the device."""
    announce(desk, *RUNNER)
    task, first = desk.started()
    device = placed_on(desk, first)
    desk.walk(first, "vm_assigning", device=device)
    both = (desk.scene.device, desk.scene.other_device)
    later(desk, watchdog.MAX_SECONDS["vm_assigning"] - 1, still_full=both)
    assert run(desk) == 0
    with desk.hub.pool.connection() as connection:
        assert watchdog._full(connection, UUID(task), UUID(first), desk.hub.clock()) is None
    later(desk, 1, still_full=both)
    assert run(desk) == 1
    [ended, attempt] = mains(desk, task)
    assert ended[1:3] == ("failed", "stalled")
    assert attempt[1] == "requested"
    with desk.hub.pool.connection() as connection:
        assert health.failures(connection, desk.hub.clock(), [str(device.id)]) == {str(device.id): 1}


def test_a_start_that_only_waits_for_room_waits_in_the_queue(desk: Desk) -> None:
    """2026-12-30: starts sat on full devices and ended `stalled`. Without room on its device and elsewhere the session
    goes back to the queue as after a refusal, no start failure counts against the device, and the first device with
    room gets it."""
    announce(desk, *RUNNER)
    task, first = desk.started()
    device = placed_on(desk, first)
    both = (desk.scene.device, desk.scene.other_device)
    for each in both:
        full(desk, each)
    # every heartbeat until the end says that the device is full: one that named room again would make the start one
    # that goes on elsewhere or keeps the long limit, and this test would judge the wrong rule
    later(desk, watchdog.PLACE_SECONDS["requested"] - 1, still_full=both)
    assert run(desk) == 0
    later(desk, 1, still_full=both)
    with desk.hub.pool.connection() as connection:
        assert watchdog._full(connection, UUID(task), UUID(first), desk.hub.clock()) == UUID(device.id)
    assert run(desk) == 1
    [ended, attempt] = mains(desk, task)
    assert ended[1:3] == ("failed", "capacity_exhausted")
    assert (attempt[1], desk.session(attempt[0])["device_id"]) == ("requested", None)
    shown = desk.task(task)
    assert (shown["state"], shown["state_reason"]) == ("scheduling", "capacity_exhausted")
    with desk.hub.pool.connection() as connection:
        assert not health.failures(connection, desk.hub.clock(), [str(device.id)])
    later(desk, 1, still_full=both)
    assert reschedule.reschedule(context(desk), [UUID(desk.wg)]) == 0
    later(desk, 1, still_full=[other_of(desk, first)])  # the device of the start reports room again, the other none
    assert reschedule.reschedule(context(desk), [UUID(desk.wg)]) == 1
    assert desk.session(attempt[0])["device_id"] == device.id


def test_a_start_that_joins_a_running_vm_waits_for_no_room(desk: Desk) -> None:
    announce(desk, *RUNNER)
    task, first = desk.started()
    device = placed_on(desk, first)
    vm = desk.full_vm(device)
    both = (desk.scene.device, desk.scene.other_device)
    for each in both:
        full(desk, each)
    later(desk, watchdog.PLACE_SECONDS["requested"], still_full=both)
    with desk.hub.pool.connection() as connection:
        now = desk.hub.clock()
        assert watchdog._full(connection, UUID(task), UUID(first), now) == UUID(device.id)
        assert watchdog._full(connection, UUID(task), uuid4(), now) is None
    desk.execute("UPDATE hub.session SET join_vm_id = %s WHERE id = %s", vm, first)
    with desk.hub.pool.connection() as connection:
        assert watchdog._full(connection, UUID(task), UUID(first), desk.hub.clock()) is None
    assert run(desk) == 0


def test_a_start_that_got_its_vm_meanwhile_is_left(desk: Desk) -> None:
    """The judgment before the locks is only a hint: under them the session must still wait on that device."""
    announce(desk, *RUNNER)
    task, first = desk.started()
    device = placed_on(desk, first)
    later(desk, watchdog.PLACE_SECONDS["requested"])
    with desk.hub.pool.connection() as connection:
        now = desk.hub.clock()
        assert watchdog._elsewhere(connection, UUID(task), UUID(first), now) == UUID(device.id)
        assert watchdog._elsewhere(connection, UUID(task), uuid4(), now) is None
    desk.walk(first, "vm_assigning", "vm_ready", device=device)
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert watchdog._elsewhere(connection, UUID(task), UUID(first), desk.hub.clock()) is None
        assert not watchdog.handle(connection, UUID(task), UUID(first), desk.hub.clock(), Effects())
    assert desk.session(first)["state"] == "vm_ready"


# --- subagents -----------------------------------------------------------------------------------------------------


def child_of(ops: Ops) -> tuple[str, str, str, str]:
    """A task with a working parent and its child on one device, both devices with this change's runner; the other
    device has room for three children."""
    announce(ops.desk, *RUNNER)
    task, parent, operation, child = _child(ops)
    _room(ops, ops.scene.other_device, 3)
    return task, parent, operation, child


def again(ops: Ops, seconds: float, *, room: bool = True) -> None:
    """The time passes, and both devices report again: the parent's one has room, the other one with `room`."""
    ops.hub.clock.advance(seconds)
    keep_online(ops.desk)
    _room(ops, ops.device, 2)
    _room(ops, ops.scene.other_device, 3 if room else 0.5)


@pytest.mark.parametrize("state", ["requested", "vm_assigning"])
def test_a_child_without_a_vm_goes_on_on_another_device(ops: Ops, state: str) -> None:
    other = ops.scene.other_device
    _task, parent, operation, child = child_of(ops)
    if state != "requested":
        ops.desk.walk(child, state)
    again(ops, watchdog.PLACE_SECONDS[state] - 1)
    assert run(ops.desk) == 0
    again(ops, 1)
    assert run(ops.desk) == 1
    ended = ops.desk.session(child)
    assert (ended["state"], ended["state_reason"]) == ("failed", "stalled")
    [(attempt, now_state, device, reason, _hold)] = _attempts(ops, child)
    assert (now_state, device, reason) == ("requested", other.id, "stalled")
    with ops.desk.hub.pool.connection() as connection:
        assert health.avoided(connection, attempt) == ended["device_id"]
    # the request went with it, and the parent's device follows the chain as after a refusal
    [entry] = [each for each in _state(ops, other)["sessions"] if each["session_id"] == attempt]
    assert [each["operation_id"] for each in entry["child_prompts"]] == [operation]
    state_ = _state(ops, ops.device)
    assert state_["refused_children"] == [{"session_id": child, "attempt_id": attempt}]
    assert child not in [each["session_id"] for each in state_["sessions"]]
    assert ops.desk.rows("SELECT state FROM hub.session WHERE id = %s", parent) == [("working",)]


def test_the_attempt_of_a_child_is_replaced_like_the_first(ops: Ops) -> None:
    """The attempt after a refusal hangs on the other device: it goes back to the parent's own device, which has room
    now and is a device like every other."""
    other = ops.scene.other_device
    _task, _parent, operation, child = child_of(ops)
    _refuse(ops, child)
    [(attempt, _was, device, _reason, _hold)] = _attempts(ops, child)
    assert device == other.id
    accepted = {"operation_id": operation, "session_id": attempt, "step": "accepted", "at": ops.outbox.now(-0.01)}
    seq = ops.outbox.position(other) + 1
    assert [each[1] for each in ops.outbox.statuses(item(seq, "child_prompt", accepted), device=other)] == ["ok"]
    again(ops, watchdog.PLACE_SECONDS["requested"])
    assert run(ops.desk) == 1
    found = _attempts(ops, child)
    assert [row[1:4] for row in found] == [
        ("failed", other.id, "capacity_exhausted"),
        ("requested", ops.device.id, "stalled"),
    ]
    # the parent's device gets the request although the hung device had taken it: nothing of it was carried out
    [entry] = [each for each in _state(ops, ops.device)["sessions"] if each["session_id"] == found[1][0]]
    assert "parent_elsewhere" not in entry
    assert entry["retry_of"] == child
    assert [each["operation_id"] for each in entry["child_prompts"]] == [operation]


def test_a_child_waits_the_long_limit_while_no_other_device_has_room(ops: Ops) -> None:
    _task, _parent, _operation, child = child_of(ops)
    again(ops, watchdog.PLACE_SECONDS["requested"], room=False)
    assert run(ops.desk) == 0
    again(ops, watchdog.MAX_SECONDS["requested"] - watchdog.PLACE_SECONDS["requested"], room=False)
    assert run(ops.desk) == 1
    assert ops.desk.session(child)["state_reason"] == "stalled"
    [(_attempt, state, device, reason, _hold)] = _attempts(ops, child)
    # its device is avoided only while another one has room (rule E-78)
    assert (state, device, reason) == ("requested", ops.device.id, "stalled")


def test_a_child_that_only_waits_for_room_waits_in_the_queue(ops: Ops) -> None:
    _task, _parent, _operation, child = child_of(ops)
    ops.hub.clock.advance(watchdog.PLACE_SECONDS["requested"])
    keep_online(ops.desk)
    _room(ops, ops.device, 0.5)
    _room(ops, ops.scene.other_device, 0.5)
    assert run(ops.desk) == 1
    assert ops.desk.session(child)["state_reason"] == "capacity_exhausted"
    [(attempt, state, device, reason, hold)] = _attempts(ops, child)
    assert (state, device, reason, hold) == ("requested", None, "capacity_exhausted", None)
    assert shown(ops, attempt) == "capacity_exhausted"


def idle_times(ops: Ops) -> tuple[int, int, int]:
    """What the hub names a device for the rest of a session, of a session VM and of a work VM."""
    idle = _state(ops, ops.device)["decisions"]["idle"]
    return idle["session_s"], idle["vm_s"], idle["workvm_s"]


@pytest.mark.parametrize("kind", ["main", "attempt", "first_child"])
def test_resting_sessions_give_their_vm_back_sooner_while_others_wait_for_room(ops: Ops, kind: str) -> None:
    """2026-12-30: more than half of the running session VMs belonged to sessions that rested, some for over an hour,
    while others waited. While one waits for room the hub names shorter idle times, afterwards the stored ones. A runner
    that did not announce `idle.live` keeps the stored ones: it would restart itself for each change (2026-12-31)."""
    pressed = (PRESSURE_IDLE_SECONDS, PRESSURE_IDLE_SECONDS, 600)
    if kind == "main":
        announce(ops.desk, *RUNNER)
        for each in (ops.device, ops.scene.other_device):
            full(ops.desk, each)
        assert idle_times(ops) == (1800, 1800, 600)
        task, waiting = ops.desk.started()
        reschedule.reschedule(ops.hub.app.state.hub, [UUID(ops.desk.wg)])
        assert ops.desk.task(task)["state_reason"] == "capacity_exhausted"
    else:
        waiting = waiting_attempt(ops)
        if kind == "first_child":
            ops.desk.execute("UPDATE hub.session SET retry_of = NULL WHERE id = %s", waiting)
    assert idle_times(ops) == (1800, 1800, 600)
    announce(ops.desk, IDLE_LIVE)
    assert idle_times(ops) == pressed
    # one that waits for another reason needs no room
    table, key = ("hub.task", task) if kind == "main" else ("hub.session", waiting)
    ops.desk.execute(f"UPDATE {table} SET state_reason = 'device_offline' WHERE id = %s", key)
    assert idle_times(ops) == (1800, 1800, 600)
    ops.desk.execute(f"UPDATE {table} SET state_reason = 'capacity_exhausted' WHERE id = %s", key)
    assert idle_times(ops) == pressed
    # nor does one whose task is closed
    ops.desk.execute(
        "UPDATE hub.task SET state = 'closed', closed_at = now()"
        " WHERE id = (SELECT task_id FROM hub.session WHERE id = %s)",
        waiting,
    )
    assert idle_times(ops) == (1800, 1800, 600)


def test_a_stalled_start_of_a_child_gets_its_attempt_in_every_start_state(ops: Ops) -> None:
    """The former rule - a subagent gets no new attempt after `stalled` - is gone."""
    _task, _parent, _operation, child = child_of(ops)
    ops.desk.walk(child, "vm_assigning", "vm_ready", "sandbox_ready", "agent_starting")
    again(ops, watchdog.PLACE_SECONDS["vm_assigning"])
    assert run(ops.desk) == 0  # it has its VM: only the limit of the state counts
    again(ops, watchdog.MAX_SECONDS["agent_starting"] - watchdog.PLACE_SECONDS["vm_assigning"])
    assert run(ops.desk) == 1
    [(_attempt, state, device, reason, _hold)] = _attempts(ops, child)
    assert (state, device, reason) == ("requested", ops.scene.other_device.id, "stalled")


def test_a_held_attempt_does_not_end_a_start_early(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """At the refusal limit the next attempt would only wait for its hold: the hanging start keeps its long limit."""
    _task, _parent, _operation, child = child_of(ops)
    monkeypatch.setattr(settings, "capacity_refusals", lambda: 1)
    again(ops, watchdog.PLACE_SECONDS["requested"])
    assert run(ops.desk) == 0
    again(ops, watchdog.MAX_SECONDS["requested"] - watchdog.PLACE_SECONDS["requested"])
    assert run(ops.desk) == 1
    [(attempt, state, device, reason, hold)] = _attempts(ops, child)
    assert (state, device, reason) == ("requested", None, "stalled")
    assert hold is not None
    # it waits for its hold, not for room: the parent's device names no reason that would not be true
    [listed] = [each for each in _state(ops, ops.device)["remote_children"] if each["session_id"] == attempt]
    assert "reason" not in listed


def test_a_child_whose_parent_ends_is_not_placed_again(ops: Ops) -> None:
    """No attempt would follow: the child is judged by the long limit alone and just ends."""
    _task, parent, _operation, child = child_of(ops)
    ops.desk.transition(parent, "stopping")
    again(ops, watchdog.PLACE_SECONDS["requested"])
    assert run(ops.desk) == 0
    again(ops, watchdog.MAX_SECONDS["requested"] - watchdog.PLACE_SECONDS["requested"])
    assert run(ops.desk) >= 1
    assert ops.desk.session(child)["state_reason"] == "stalled"
    assert _attempts(ops, child) == []


# --- why a session waits, and in which order -------------------------------------------------------------------------


def waiting_attempt(ops: Ops) -> str:
    """An attempt after a refusal that waits, as no device has room."""
    _task, _parent, _operation, child = child_of(ops)
    _room(ops, ops.scene.other_device, 0.5)
    _refuse(ops, child)
    [(attempt, _was, device, _reason, _hold)] = _attempts(ops, child)
    assert device is None
    return attempt


def shown(ops: Ops, attempt: str) -> str | None:
    """The reason the parent's device reads for the waiting child (`get_subagent_result` answers it)."""
    [entry] = [each for each in _state(ops, ops.device)["remote_children"] if each["session_id"] == attempt]
    assert entry["state"] == "requested"
    found: str | None = entry.get("reason")
    return found


def test_a_child_whose_turn_did_not_come_is_not_shown_as_without_capacity(
    ops: Ops, caplog: pytest.LogCaptureFixture
) -> None:
    """The passes of the sweep leave a waiting child while another transaction holds the placement lock: after a minute
    without a judgment nothing says any more that no device had room, and the next judgment says what is true."""
    caplog.set_level("INFO", logger="agent_hub.scheduler")
    attempt = waiting_attempt(ops)
    ops.hub.clock.advance(1)
    keep_online(ops.desk)
    _room(ops, ops.device, 0.5)
    _room(ops, ops.scene.other_device, 0.5)
    hub = ops.hub.app.state.hub
    jobs.sweep(hub)
    assert shown(ops, attempt) == "capacity_exhausted"  # judged now, and true
    with _held(ops):
        jobs.sweep(hub)
        assert f"reschedule.held session={attempt} lock=placement" in [record.getMessage() for record in caplog.records]
        assert shown(ops, attempt) == "capacity_exhausted"  # judged a moment ago: still known
        ops.hub.clock.advance(reschedule.JUDGED_FOR.total_seconds())
        jobs.sweep(hub)
        assert shown(ops, attempt) is None
    keep_online(ops.desk)
    _room(ops, ops.device, 0.5)
    _room(ops, ops.scene.other_device, 0.5)
    jobs.sweep(hub)
    assert shown(ops, attempt) == "capacity_exhausted"
    again(ops, 1)
    jobs.sweep(hub)
    assert ops.desk.rows("SELECT device_id IS NOT NULL, state_reason FROM hub.session WHERE id = %s", attempt) == [
        (True, None)
    ]


class _held:
    """Another transaction holds the placement lock (ADR-2964: a placement waits for no other one)."""

    def __init__(self, ops: Ops) -> None:
        self.pool = ops.hub.pool

    def __enter__(self) -> None:
        self.lent = self.pool.connection()
        self.connection: psycopg.Connection[Any] = self.lent.__enter__()
        occupancy.lock_alone(self.connection)

    def __exit__(self, *exc: object) -> None:
        self.connection.rollback()
        self.lent.__exit__(None, None, None)


def test_the_most_urgent_task_is_placed_first_then_the_oldest(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    for device in (desk.scene.device, desk.scene.other_device):
        desk.offline(device)
    waiting: dict[str, str] = {}
    for name in ("normal", "low", "urgent", "normal", "high", "urgent"):
        task, session = desk.started()
        desk.execute("UPDATE hub.task SET urgency = %s WHERE id = %s", name, task)
        waiting[session] = name
        desk.hub.clock.advance(1)
    order: list[str] = []
    turn: Callable[..., int] = reschedule._turn

    def spied(context_: Any, task_id: UUID, session_id: UUID, *args: Any, **kwargs: Any) -> int:
        order.append(str(session_id))
        return turn(context_, task_id, session_id, *args, **kwargs)

    monkeypatch.setattr(reschedule, "_turn", spied)
    reschedule.reschedule(context(desk), [UUID(desk.wg)])
    assert [waiting[session] for session in order] == ["urgent", "urgent", "high", "normal", "normal", "low"]
    ages = {session: at for at, session in enumerate(waiting)}
    assert ages[order[0]] < ages[order[1]]
    assert ages[order[3]] < ages[order[4]]


def test_the_parents_device_takes_a_waiting_child_only_with_the_runner_for_it(ops: Ops) -> None:
    """U4: with the same free resources the parent's device gets the child like every other one; a runner that does
    not announce `subagent.beside` would refuse it (`subagent_not_requested`)."""
    attempt = waiting_attempt(ops)
    hub = ops.hub.app.state.hub
    ops.hub.clock.advance(1)
    keep_online(ops.desk)
    _room(ops, ops.device, 3)
    _room(ops, ops.scene.other_device, 0.5)
    ops.desk.execute(
        "UPDATE hub.device SET features = array_remove(features, %s) WHERE id = %s", SUBAGENT_BESIDE, ops.device.id
    )
    jobs.sweep(hub)
    assert ops.desk.rows("SELECT device_id FROM hub.session WHERE id = %s", attempt) == [(None,)]
    ops.desk.execute(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s", SUBAGENT_BESIDE, ops.device.id
    )
    jobs.sweep(hub)
    assert ops.desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", attempt) == [(ops.device.id,)]


def test_an_attempt_follows_where_the_parents_device_is_the_only_one(ops: Ops) -> None:
    announce(ops.desk, SUBAGENT_RETRY, SUBAGENT_BESIDE)
    with ops.hub.pool.connection() as connection:
        wg, own = UUID(ops.desk.wg), UUID(ops.device.id)
        assert child_retry.other_device(connection, wg, own)
        connection.execute("UPDATE hub.device SET features = '{}' WHERE id <> %s", (own,))
        assert child_retry.other_device(connection, wg, own)
        connection.execute(
            "UPDATE hub.device SET features = array_remove(features, %s) WHERE id = %s", (SUBAGENT_BESIDE, own)
        )
        assert not child_retry.other_device(connection, wg, own)
        connection.rollback()
