"""U-HUB-failover (ADR-2928, KONZEPT E-78: no start depends on one certain device): a session that gets no VM on its
device within `watchdog.PLACE_SECONDS` is placed again on another device - on 2026-12-26 session 01a2b288 waited 20
minutes on one device and ended `stalled`."""

from __future__ import annotations

from uuid import UUID

import pytest

from agent_hub.device.features import SUBAGENT_RETRY
from agent_hub.failover import watchdog
from agent_hub.scheduler import health, settings
from agent_hub.scheduler.reschedule import reschedule
from agent_hub.sessions import recovery
from tests.platform.hub.failover.test_watchdog import context, keep_online, mains, placed_on, run
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_child_retry import _announce, _attempts, _child, _room
from tests.platform.hub.tasks.support import Desk


def announce(desk: Desk) -> None:
    desk.execute(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE id = ANY(%s::uuid[])",
        SUBAGENT_RETRY,
        [desk.scene.device.id, desk.scene.other_device.id],
    )


def late(desk: Desk, state: str) -> None:
    desk.hub.clock.advance(watchdog.PLACE_SECONDS[state])
    keep_online(desk)


@pytest.mark.parametrize("state", ["requested", "vm_assigning"])
def test_a_main_session_without_a_vm_starts_on_another_device_at_once(desk: Desk, state: str) -> None:
    announce(desk)
    task, first = desk.started()
    if state == "vm_assigning":
        desk.walk(first, state, device=placed_on(desk, first))
    device = desk.session(first)["device_id"]
    desk.hub.clock.advance(watchdog.PLACE_SECONDS[state] - 1)
    keep_online(desk)
    assert run(desk) == 0
    desk.hub.clock.advance(1)
    keep_online(desk)
    assert run(desk) == 1
    found = mains(desk, task)
    assert [row[1:] for row in found] == [("failed", "stalled", None), ("requested", None, "stalled")]
    desk.hub.clock.advance(1)  # the scheduler's next run
    keep_online(desk)
    assert reschedule(context(desk), [UUID(desk.wg)]) == 1
    assert desk.session(found[1][0])["device_id"] not in (None, device)


def test_a_task_never_ends_because_its_sessions_got_no_vm(desk: Desk) -> None:
    """Beyond `MAX_ATTEMPTS` the attempts wait the hold of a refusal, the task never fails for it."""
    announce(desk)
    task, _first = desk.started()
    for round_ in range(recovery.MAX_ATTEMPTS + 2):
        late(desk, "requested")
        assert run(desk) == 1
        attempt = mains(desk, task)[-1][0]
        held = desk.rows("SELECT not_before > created_at FROM hub.session WHERE id = %s", attempt)
        assert held == [(round_ >= recovery.MAX_ATTEMPTS,)]
        desk.hub.clock.advance(settings.refusal_hold_seconds() + 1)
        keep_online(desk)
        assert reschedule(context(desk), [UUID(desk.wg)]) == 1
    assert desk.task(task)["state"] == "starting"


def test_without_another_device_the_session_keeps_the_long_limit(desk: Desk) -> None:
    """No other device announced that it takes a session placed again: a slow start goes on until `MAX_SECONDS`."""
    task, _first = desk.started()
    late(desk, "requested")
    assert run(desk) == 0
    assert len(mains(desk, task)) == 1


def test_a_child_without_a_vm_gets_its_attempt_as_after_a_refusal(ops: Ops) -> None:
    """The parent's device follows only a refusal, so the child ends with that reason; its attempt avoids the device
    that never gave the child a VM."""
    other = ops.scene.other_device
    _announce(ops, ops.device, other)
    _room(ops, other, 3)
    _task, _parent, _operation, child = _child(ops)
    ops.desk.walk(child, "vm_assigning")
    late(ops.desk, "vm_assigning")
    _room(ops, other, 3)
    assert run(ops.desk) == 1
    ended = ops.desk.session(child)
    assert (ended["state"], ended["state_reason"]) == ("failed", "capacity_exhausted")
    found = _attempts(ops, child)
    assert [row[1:4] for row in found] == [("requested", other.id, "capacity_exhausted")]
    with ops.desk.hub.pool.connection() as connection:
        assert health.avoided(connection, found[0][0]) == ended["device_id"]
