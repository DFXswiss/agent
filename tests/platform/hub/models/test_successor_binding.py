"""U-HUB-models (ADR-791 section 2, ADR-818 section 11): a main session that continues another one takes the binding
of that session over - through the paths that create it. The hub decides the model access of a session in the
transaction that places it, so the session it continues (`failover_of`) is part of its row before that decision: the
successor after a device failure, the hub's attempt after a refused successor and the next session after a cut move
stay in the provider family and on the model of the session they continue, also while an access of the other family
is free."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from agent_hub.device.features import CAPACITY_MOVE, MODEL_ACCESS_ORDER
from agent_hub.models.access import SHARED
from tests.platform.hub.capacity.test_moves import ROOM, Moves, _cut_scene
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.failover.test_sweep import fail, mains, sweep
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _current, _further, _log, _settings
from tests.platform.hub.models.test_binding import OPENROUTER, PRO, _bound, _dfx
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.tasks.support import Desk

ON_DFX = ("platform", None, None)
"""`(kind, source, key)` of an order for DFX access."""


def _session_model(keys: Keys, model: str) -> None:
    """The organization's model of a session that works alone (ADR-1012 section 4): the hub stores it on a new task as
    its role model, which precedes the owner's default model."""
    keys.execute(
        "INSERT INTO hub.org_task_handling (org_id, orchestrator_model, executor_model, session_model,"
        " default_handling, set_by, set_at) VALUES (%s, 'claude-fable-5-2', 'claude-opus-5-5', %s, 'session', %s,"
        " now()) ON CONFLICT (org_id) DO UPDATE SET session_model = EXCLUDED.session_model",
        keys.org,
        model,
        keys.bill.scene.writer.id,
    )


def _scene(keys: Keys) -> tuple[Desk, str]:
    """The scene's org device carries the hub's orders out, DFX access is ready, and a subscription of the
    organization is free: `(desk, the subscription's record)`."""
    desk: Desk = keys.bill.meter.desk
    pooled = _further(keys, keys.bill.scene.writer.id, 20)
    _dfx(keys)
    keys.execute(
        "UPDATE hub.device SET features = %s WHERE id = %s", [MODEL_ACCESS_ORDER, CAPACITY_MOVE], keys.device.id
    )
    desk.online(keys.device)
    return desk, pooled


def _working_on_dfx(keys: Keys, desk: Desk) -> tuple[str, str]:
    """A task whose main session works on the org device, bound to DFX access and `PRO` by its first order; then the
    owner prefers nothing any more, so a session without a binding takes the free subscription."""
    _settings(keys, "platform", PRO)
    _session_model(keys, PRO)
    with _on_dfx_by_default(keys):
        task, session = desk.started()
    desk.walk(session, "vm_assigning", "prompt_delivering", "working")
    assert _bound(keys, session) == (OPENROUTER, PRO)
    _settings(keys)
    return task, session


@contextmanager
def _on_dfx_by_default(keys: Keys) -> Iterator[None]:
    """While the feature `multi_agent` is on a new task keeps its workgroup's default combination (ADR-1027): the
    tasks created inside take DFX access by default, those after it the workgroup's derived default again."""
    upsert = (
        "INSERT INTO hub.wg_agent_default (wg_id, org_id, agent_program, provider_family, access_kind, model_id,"
        " set_by, set_at) VALUES (%s, %s, 'claude-code', %s, %s, NULL, NULL, now()) ON CONFLICT (wg_id) DO UPDATE"
        " SET provider_family = EXCLUDED.provider_family, access_kind = EXCLUDED.access_kind"
    )
    keys.execute(upsert, keys.bill.scene.wg, keys.org, "openrouter", "platform")
    yield
    keys.execute(upsert, keys.bill.scene.wg, keys.org, "claude", "subscription")


def _order(keys: Keys, session: str) -> tuple[Any, ...]:
    """`(kind, source, key)` of the session's current order."""
    return tuple(_current(keys, session)[1:4])


def _further_device(keys: Keys, desk: Desk, capacity: dict[str, int] | None = None) -> Actor:
    """A further org device of the workgroup: online, it carries the hub's orders out and holds a DFX key."""
    world = desk.scene.world
    device: Actor = world.device()
    world.join(desk.scene.draft, device, wgs={desk.wg: "device"})
    keys.execute(
        "UPDATE hub.device SET owner_org = %s, features = %s WHERE id = %s",
        keys.org,
        [MODEL_ACCESS_ORDER, CAPACITY_MOVE],
        device.id,
    )
    desk.online(device, capacity)
    keys.plan()
    assert keys.issue(keys.request_id(device), "dfx-key-0002", device_id=device.id) == ("ok", None)
    return device


def _failed_over(keys: Keys, desk: Desk) -> tuple[str, str, str]:
    """The device of a task that works on DFX access failed and came back after a restart: `(task, lost session,
    successor)`; the hub created the successor on the same device with the interrupted instruction
    (`agent_hub.sessions.failover.successor`)."""
    task, lost = _working_on_dfx(keys, desk)
    fail(desk, keys.device)
    sweep(desk)
    desk.online(keys.device)
    # the successor goes to the device that came back: the equal issuer is away for that one placement, else the
    # devices take turns (ADR-1452)
    desk.offline(keys.issuer)
    desk.transition(lost, "failed", "device_shutdown")
    keys.online(keys.issuer)
    found = mains(desk, task)
    assert found[1][1:] == ("requested", None, keys.device.id, lost)
    return task, lost, found[1][0]


def test_the_successor_after_a_device_failure_takes_the_binding_over(keys: Keys) -> None:
    desk, pooled = _scene(keys)
    _task, _lost, successor = _failed_over(keys, desk)
    # its first order is for the family of the lost session, and no subscription was even read for it
    assert _order(keys, successor) == ON_DFX
    assert _log(keys, successor)[-1][8] == []
    assert _bound(keys, successor) == (OPENROUTER, PRO)
    # the binding alone keeps it there: a new task's session takes the free subscription
    _other, unbound = desk.started()
    assert _order(keys, unbound) == ("subscription", SHARED, pooled)


def test_the_attempt_after_a_refused_successor_takes_the_binding_over(keys: Keys) -> None:
    """The device refuses the successor for lack of capacity: the hub's attempt on another device keeps the failover
    marks (`agent_hub.sessions.retry`), so it continues the same lost session - in its family, on its model."""
    desk, _pooled = _scene(keys)
    task, lost, successor = _failed_over(keys, desk)
    second = _further_device(keys, desk)
    desk.offline(keys.issuer)  # the platform device is away: the other org device is the only one with room
    desk.walk(successor, "vm_assigning")
    desk.transition(successor, "failed", "capacity_exhausted")
    attempt = mains(desk, task)[2]
    assert attempt[1:] == ("requested", None, second.id, lost)
    assert _order(keys, attempt[0]) == ON_DFX
    assert _bound(keys, attempt[0]) == (OPENROUTER, PRO)


@pytest.fixture
def moves(keys: Keys, fleet: Fleet) -> Moves:
    """The moves scene (`tests.platform.hub.capacity.test_moves`) on the scene of `keys` (no gate since ADR-1284)."""
    desk: Desk = keys.bill.meter.desk
    return Moves(desk, fleet)


def test_the_next_session_after_a_cut_move_takes_the_binding_over(keys: Keys, moves: Moves) -> None:
    """A turn that waits for its work VM on a device short of room is cut and continued on a device with room
    (`agent_hub.sessions.prompts.carry_over`): the next session continues the cut session and takes its binding."""
    desk, _pooled = _scene(keys)
    moves.room = _further_device(keys, desk, ROOM)
    _settings(keys, "platform", PRO)
    _session_model(keys, PRO)
    with _on_dfx_by_default(keys):
        task, session, prompt = _cut_scene(moves)
    assert _bound(keys, session) == (OPENROUTER, PRO)
    _settings(keys)
    desk.offline(keys.issuer)  # the platform device is away: the further org device is the only one with room
    assert moves.run() == 1
    moves.answer(session, "cutting")
    moves.end(session, cut=prompt)
    found = moves.mains(task)
    successor = found[1][0]
    assert found[1][1:] == ("requested", moves.room.id, session)
    assert desk.session(successor)["failover_of"] == session
    assert _order(keys, successor) == ON_DFX
    assert _bound(keys, successor) == (OPENROUTER, PRO)
