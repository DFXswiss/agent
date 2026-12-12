"""U-HUB-capacity (ADR-631 section 4 with ADR-641 section 2 as amended 2026-12-12): the next main session of a task
whose model is chosen and that moved off a device short of room goes only to a device that runs the model - also when
the room computed for the move finds no device and `prompts.moved_to` falls back to the scheduler (`load.decide`).
Through the real entry points: the job's release request, the device's answer and end through the outbox, and the
follow-up prompt (`POST /v1/tasks/{task}/prompts`)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from uuid import UUID

import pytest

from agent_hub.capacity import marks, rebalance, room
from agent_hub.db.pool import transaction
from agent_hub.features import Switches
from agent_hub.scheduler.core import Placement
from agent_hub.sessions import prompts
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import TaskRow
from tests.platform.hub.capacity.test_moves import ROOM, SHORT, WARNING, Moves
from tests.platform.hub.conftest import WITHOUT_TASK_HANDLING
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import Actor, World
from tests.platform.hub.tasks.support import Desk

MODEL = "claude-opus-4-8"
TASK_ROW = "SELECT id, org_id, wg_id, owner_id, state, state_reason FROM hub.task WHERE id = %s"


@pytest.fixture
def switches() -> Switches:
    """The tasks here get their model from a person (an SQL write), never a role model of ADR-1012."""
    return WITHOUT_TASK_HANDLING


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


def _stale_scene(moves: Moves, *, model: bool) -> tuple[str, str, Actor]:
    """`S` runs the model and holds the task's idle main session and is short; `O` (the scene's other device) does not
    run it and has room; a third device `C` runs it but is offline until a test brings it back. `model`: the task's
    model is chosen from the start."""
    desk = moves.desk
    capable = moves.device(ROOM)
    desk.offline(capable)
    task, session = moves.task()
    desk.execute(
        "UPDATE hub.device SET features = '{task.model}' WHERE id = ANY(%s::uuid[])", [moves.short.id, capable.id]
    )
    desk.execute("UPDATE hub.device SET features = '{}' WHERE id = %s", moves.room.id)
    if model:
        desk.execute("UPDATE hub.task SET model_id = %s WHERE id = %s", MODEL, task)
    moves.make_short()
    return task, session, capable


def _plan(moves: Moves, task: str) -> tuple[TaskRow, room.Plan]:
    """The move plan of the task off `S`, computed as before the locks (`room.plan`)."""
    with moves.desk.hub.pool.connection() as connection:
        row = TaskRow(*connection.execute(TASK_ROW, (task,)).fetchone())
        source = room.device(connection, moves.short.id, moves.now())
        return row, room.plan(connection, row, source, moves.now(), moves.context.config.device_online_seconds)


def _choose_model(moves: Moves, task: str) -> None:
    response = moves.desk.scene.writer.browser.put(f"/v1/tasks/{task}/model", json={"model_id": MODEL})
    assert response.status_code == 200, response.text


def test_a_move_plan_judged_before_the_model_was_chosen_is_not_taken(scene: Moves) -> None:
    """Review 2: a plan computed for the task without a model names `O`; the owner chooses the model before the locks
    are taken. Under them `room.pick` takes none of the stale plan's candidates and `moved_to` falls back to the
    scheduler with the model: never `O`, but the capable `C` once it is back."""
    moves = scene
    task, _session, capable = _stale_scene(moves, model=False)
    row, plan = _plan(moves, task)
    assert ([item.device_id for item in plan.candidates], plan.model) == ([moves.room.id], False)
    with moves.desk.hub.pool.connection() as connection:
        found = room.pick(connection, plan, moves.now())
        assert found is not None
        assert found.device_id == moves.room.id
    _choose_model(moves, task)
    moves.desk.online(capable, ROOM, load=(1, 1))
    moves.desk.online(moves.short, SHORT, load=(90, 10))
    with moves.desk.hub.pool.connection() as connection:
        assert room.pick(connection, plan, moves.now()) is None
        decision = prompts.moved_to(
            connection, row, prompts.Released(moves.short.id, None, None), moves.now(), plan=plan
        )
    assert isinstance(decision, Placement)
    assert decision.device_id == capable.id


def test_a_move_plan_judged_with_the_model_is_taken(scene: Moves) -> None:
    """The model was chosen before the plan: the plan leaves `O` out and names `C`, and `room.pick` takes it."""
    moves = scene
    task, _session, capable = _stale_scene(moves, model=True)
    moves.desk.online(capable, ROOM, load=(1, 1))
    _row, plan = _plan(moves, task)
    assert ([item.device_id for item in plan.candidates], plan.model) == ([capable.id], True)
    with moves.desk.hub.pool.connection() as connection:
        found = room.pick(connection, plan, moves.now())
    assert found is not None
    assert found.device_id == capable.id


def test_the_release_job_asks_no_release_towards_a_stale_target(scene: Moves) -> None:
    """`rebalance.consider` with a plan judged before the model was chosen asks no release towards `O` and leaves no
    mark; the job's next round, which judges afresh, asks none either while no device that runs the model has room."""
    moves = scene
    task, session, _capable = _stale_scene(moves, model=False)
    _row, plan = _plan(moves, task)
    _choose_model(moves, task)
    device_id = moves.short.id
    with transaction(moves.desk.hub.pool) as connection:
        source = room.device(connection, device_id, moves.now())
        asked = rebalance.consider(
            connection,
            source,
            (UUID(task), UUID(session)),
            moves.now(),
            online=moves.context.config.device_online_seconds,
            effects=Effects(),
            chosen=plan,
        )
    assert asked is False
    assert moves.mark(session).open is False
    assert moves.run() == 0
