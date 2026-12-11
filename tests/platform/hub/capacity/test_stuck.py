"""ADR-953: a task whose work VM start waited longer than the queue time-out moves to a device with room, also with the
gate `AGENT_HUB_CAPACITY_MOVE` off; without room it keeps waiting, visibly; a task that moved lately stays.

The scene of `test_moves` (ADR-631): the device `S` (here full: the start of the task waits in its queue) and the
device `B` with room, with the hub's gate OFF. The job `capacity.rebalance`, the device state and the end of a released
session run through the hub's real code; the device's answers are outbox items as the runner sends them.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.capacity import marks, room, stuck
from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.sessions.effects import Effects
from tests.platform.hub.capacity.test_moves import ROOM, SHORT, Moves
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World, new_id
from tests.platform.hub.tasks.support import Desk

STUCK = stuck.STUCK_QUEUE_SECONDS + 1
"""A wait just over the queue time-out."""


@pytest.fixture
def moves(world: World, fleet: Fleet) -> Iterator[Moves]:
    """The scene of `test_moves` with the gate off (the production setting the owner's finding was made with)."""
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, SHORT)
    desk.online(desk.scene.other_device, ROOM)
    found = Moves(desk, fleet)
    state = desk.hub.app.state
    original = state.hub
    state.hub = replace(original, config=replace(original.config, capacity_move=False))
    yield found
    state.hub = original


def waits(moves: Moves, task: str) -> list[dict[str, Any]]:
    """The details of the task's audit rows `task.queue_wait`, oldest first."""
    return [
        dict(row[0])
        for row in moves.desk.rows(
            "SELECT detail FROM hub.audit WHERE task_id = %s AND action = %s ORDER BY seq", task, marks.QUEUE_WAIT
        )
    ]


def test_a_stuck_start_on_a_full_device_moves_its_task_to_a_device_with_room(moves: Moves) -> None:
    """Owner, 2026-12-11: the start of the task waited out the queue time-out on `S` while `B` has room - with the gate
    off the hub asks `S` to release the task's main session to `B`, lists the request to `S` (with `queue_move`, without
    `capacity_move`), records it on the task, and the device's release moves the task: its next session runs on `B`."""
    task, session = moves.task()
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.run() == 1
    found = moves.mark(session)
    assert (found.open, found.target, found.cut) == (True, moves.room.id, False)
    [detail] = waits(moves, task)
    assert detail == {
        "device": moves.short.id,
        "waited_s": STUCK,
        "outcome": "moving",
        "need_mib": 8192,  # its work VM of 4096 MiB and the stuck start of 4096 MiB
        "to_device": moves.room.id,
    }
    listed = moves.state(moves.short)
    assert "capacity_move" not in listed
    assert listed["queue_move"] == {"api": 1}
    assert [entry.get("release") for entry in listed["sessions"]] == [
        {
            "reason": "device_short",
            "within_s": marks.RELEASE_TIMEOUT,
            "cut": False,
            "requested_at": format_time(moves.desk.hub.clock()),
        }
    ]
    assert moves.run() == 0  # the mark is open: nothing more is asked
    assert [status for _seq, status, _error in moves.answer(session, "releasing")] == ["ok"]
    moves.end(session)
    assert moves.desk.rows(
        "SELECT detail->>'to_device' FROM hub.audit WHERE task_id = %s AND action = 'task.moved'", task
    ) == [(moves.room.id,)]  # the task page shows the move (ADR-631 section 9)
    moves.prompt(task)  # its next follow-up starts on the device with room, continuing the move
    assert [(row[1], row[2], row[3]) for row in moves.mains(task)] == [
        ("stopped", moves.short.id, None),
        ("requested", moves.room.id, session),
    ]


def test_a_start_that_waited_less_than_the_queue_time_out_does_not_move(moves: Moves) -> None:
    task, session = moves.task()
    moves.queue(moves.short, task, waited=stuck.STUCK_QUEUE_SECONDS)
    assert moves.run() == 0
    assert (moves.mark(session).requested_at, waits(moves, task)) == (None, [])


def test_without_room_anywhere_the_task_keeps_waiting_and_says_why(moves: Moves) -> None:
    """No device has room: no release, the start keeps waiting, and the task names it - once per cooldown."""
    task, session = moves.task()
    moves.desk.online(moves.room, SHORT)
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.run() == 0
    assert moves.mark(session).requested_at is None
    assert waits(moves, task) == [
        {"device": moves.short.id, "waited_s": STUCK, "outcome": "no_room", "need_mib": 8192, "to_device": None}
    ]
    assert moves.run() == 0
    assert len(waits(moves, task)) == 1  # said once, not every round
    moves.desk.hub.clock.advance(marks.MOVE_COOLDOWN.total_seconds() + 1)
    moves.desk.online(moves.short, SHORT)
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.run() == 0
    assert [detail["outcome"] for detail in waits(moves, task)] == ["no_room", "no_room"]


def test_a_task_that_moved_lately_stays_and_says_so(moves: Moves) -> None:
    """The bound against a ping-pong: a task that moved within `MOVE_COOLDOWN` is not moved again by the rule, also
    while another device has room."""
    task, session = moves.task()
    moves.desk.execute("UPDATE hub.task SET moved_at = %s WHERE id = %s", moves.now() - timedelta(minutes=10), task)
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.run() == 0
    assert moves.mark(session).requested_at is None
    assert [detail["outcome"] for detail in waits(moves, task)] == ["moved_lately"]
    moves.desk.execute(
        "UPDATE hub.task SET moved_at = %s WHERE id = %s",
        moves.now() - marks.MOVE_COOLDOWN - timedelta(seconds=1),
        task,
    )
    assert moves.run() == 1
    assert moves.mark(session).target == moves.room.id


def test_a_task_that_cannot_move_now_is_named_held(moves: Moves) -> None:
    """An operation of the task in progress keeps it (`marks.busy`): no release, the outcome `held`; once it ended
    the next round moves the task."""
    task, session = moves.task(state="working")
    operation, _answer = moves.ops.decide(session, "test.run")
    moves.desk.transition(session, "idle")
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.run() == 0
    assert moves.mark(session).requested_at is None
    assert [detail["outcome"] for detail in waits(moves, task)] == ["held"]
    moves.ops.finish(operation)
    assert moves.run() == 1
    assert [detail["outcome"] for detail in waits(moves, task)] == ["held", "moving"]


def test_a_working_turn_that_waits_for_the_start_is_cut_and_moves(moves: Moves) -> None:
    """A turn that waits for its stuck start with no effect yet: the release is a cut (ADR-631 section 6)."""
    task, session = moves.task(state="working")
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.run() == 1
    found = moves.mark(session)
    assert (found.cut, found.target, found.prompt_event_id is not None) == (True, moves.room.id, True)


def test_only_the_tasks_own_device_and_a_live_main_session_count(moves: Moves) -> None:
    """A stuck start on another device than the task's main session, a closed task, an open mark, a hold and an
    unreadable entry move nothing."""
    task, session = moves.task()
    moves.queue(moves.room, task, waited=STUCK)  # the start waits on `B`, the session runs on `S`
    assert moves.run() == 0
    moves.queue(moves.short, new_id(), waited=STUCK)  # a task the hub does not know
    assert moves.run() == 0
    moves.desk.execute(
        "UPDATE hub.task SET state = 'closed', closed_at = %s, status = 'completed' WHERE id = %s", moves.now(), task
    )
    moves.queue(moves.short, task, waited=STUCK)
    assert moves.run() == 0
    assert (moves.mark(session).requested_at, waits(moves, task)) == (None, [])


def test_stuck_starts_reads_only_waiting_work_starts() -> None:
    sampled = parse_time("2026-12-11T15:08:00.000Z")
    old = format_time(sampled - timedelta(seconds=STUCK))
    task, other = new_id(), new_id()
    entries = [
        {"kind": "work", "task_id": task, "since": format_time(sampled - timedelta(seconds=1792))},
        {"kind": "work", "task_id": task, "since": old},  # the same task: its longest wait counts
        {"kind": "work", "task_id": other, "since": old},
        {"kind": "work", "task_id": new_id(), "since": old, "hold": True},
        {"kind": "session", "task_id": new_id(), "since": old},
        {"kind": "work", "task_id": None, "since": old},
        {"kind": "work", "task_id": new_id(), "since": "2026-02-30T00:00:00.000Z"},
        {"kind": "work", "task_id": new_id(), "since": format_time(sampled - timedelta(seconds=600))},
        "not an entry",
    ]
    capacity: Any = None
    device = room.Device(new_id(), "org", None, capacity, (sampled, entries))
    assert [(item.task_id, item.waited_s) for item in stuck.stuck_starts(device)] == [(task, 1792), (other, STUCK)]
    assert stuck.stuck_starts(replace(device, queue=None)) == []
    assert stuck.stuck_starts(replace(device, queue=(sampled, {"entries": entries}))) == []


def test_the_job_runs_the_rule_with_the_gate_on_as_well(moves: Moves) -> None:
    """With the gate on the rule runs first in the round and the general rule of ADR-631 finds the mark open."""
    task, session = moves.task()
    moves.queue(moves.short, task, waited=STUCK)
    with moves.gate(True):
        assert moves.run() == 1
        assert moves.state(moves.short)["capacity_move"] == {"api": 1}
    assert [detail["outcome"] for detail in waits(moves, task)] == ["moving"]
    assert moves.mark(session).target == moves.room.id


def test_a_mark_of_the_general_rule_is_not_listed_with_the_gate_off(moves: Moves) -> None:
    """With the gate off only the rule's own marks are listed (`marks.QUEUE_MARK_SQL`)."""
    _task, session = moves.task()
    effects = Effects()
    with moves.desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SELECT id FROM hub.session WHERE id = %s FOR UPDATE", (session,))
        marks.request(
            connection,
            moves.room.id,
            moves.now(),
            effects,
            session_id=session,
            device_id=moves.short.id,
            task_id=_task,
            need_mib=4096,
        )
    assert moves.mark(session).open
    assert [entry.get("release") for entry in moves.state(moves.short)["sessions"]] == [None]
    with moves.gate(True):
        assert moves.state(moves.short)["sessions"][0]["release"]["reason"] == "device_short"
