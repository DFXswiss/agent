"""U-HUB-capacity (ADR-631 section 4 with ADR-641 section 2 as amended 2026-12-12): the next main session of a task
whose model is chosen and that moved off a device short of room goes only to a device that runs the model - also when
the room computed for the move finds no device and `prompts.moved_to` falls back to the scheduler (`load.decide`).
Through the real entry points: the job's release request, the device's answer and end through the outbox, and the
follow-up prompt (`POST /v1/tasks/{task}/prompts`)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace

import pytest

from agent_hub.capacity import marks
from tests.platform.hub.capacity.test_moves import ROOM, SHORT, WARNING, Moves
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.tasks.support import Desk

MODEL = "claude-opus-4-8"


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Iterator[Moves]:
    """`S` short, `B` with room, the hub's gate on (as `test_moves.moves`)."""
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, SHORT)
    desk.online(desk.scene.other_device, ROOM)
    found = Moves(desk, fleet)
    state = desk.hub.app.state
    original = state.hub
    state.hub = replace(original, config=replace(original.config, capacity_move=True))
    yield found
    state.hub = original


def test_a_follow_up_after_a_move_without_room_goes_to_the_device_that_runs_the_model(scene: Moves) -> None:
    """`S` (the source) and the idle third device `T` do not run the model, `B` does. After the move `B` has no room
    for the task (its capacity warning is on), so the room finds nothing and `moved_to` asks the scheduler: it places
    the follow-up's session on `B`, not on the idler `T`."""
    moves = scene
    desk = moves.desk
    task, session = moves.task()
    desk.execute("UPDATE hub.task SET model_id = %s WHERE id = %s", MODEL, task)
    third = moves.device(ROOM)
    desk.execute("UPDATE hub.device SET features = '{}' WHERE id = ANY(%s::uuid[])", [moves.short.id, third.id])
    desk.execute("UPDATE hub.device SET features = '{task.model}' WHERE id = %s", moves.room.id)
    moves.make_short()
    assert moves.run() == 1
    desk.hub.clock.advance(marks.RELEASE_TIMEOUT + marks.DELIVERY_WINDOW + 1)
    desk.online(moves.short, SHORT)
    moves.run()
    moves.answer(session, "releasing")
    moves.end(session)
    desk.online(moves.room, {**ROOM, **WARNING}, load=(50, 10))  # no room for the task, still eligible
    desk.online(third, ROOM, load=(1, 1))
    desk.online(moves.short, SHORT, load=(90, 10))
    moves.prompt(task)
    found = moves.mains(task)
    assert [(row[1], row[2]) for row in found] == [("stopped", moves.short.id), ("requested", moves.room.id)]
