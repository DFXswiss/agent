"""U-HUB-operations (KONZEPT E-89, ADR-1299): the next attempt of a child its device refused for lack of capacity
(`agent_hub.sessions.child_retry`) never goes to a device whose runner is below the minimum runner version.

The scene of `test_child_retry`: the parent works on `device`, `other_device` has room and announced `subagent.retry`.
Its runner reports a version below the minimum on its live channel: the attempt is created without a device and waits;
once that runner reconnects with the release's version, the rescheduling places the attempt there."""

from __future__ import annotations

from uuid import UUID

from agent_hub.device import runner_version
from agent_hub.scheduler import reschedule
from agent_hub.stream import presence
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_child_retry import _announce, _attempts, _child, _refuse, _room


def _connect(ops: Ops, device: str, version: int) -> None:
    """A connection of the device's runner that names `version` (`agent_hub.stream.presence.connect`) and announces
    the features it announced before (`Agent-Features` of every connection): only its version changes."""
    with ops.desk.hub.pool.connection() as connection, connection.transaction():
        found = connection.execute("SELECT features FROM hub.device WHERE id = %s", (device,)).fetchone()
        presence.connect(
            connection,
            UUID(device),
            "a",
            ops.desk.hub.clock(),
            ops.desk.hub.config.device_online_seconds,
            features=list(found[0] or []) if found else [],
            runner=runner_version.Reported(version),
        )


def test_a_refused_childs_attempt_waits_for_a_device_that_meets_the_minimum(ops: Ops) -> None:
    other = ops.scene.other_device
    _announce(ops, ops.device, other)
    _room(ops, other, 3)
    _task, _parent, _operation, child = _child(ops)
    _connect(ops, other.id, runner_version.MINIMUM - 1)
    _refuse(ops, child)
    found = _attempts(ops, child)
    # the only other device is below the minimum: the attempt waits without a device, never on the parent's
    assert [(state, device) for _id, state, device, _reason, _hold in found] == [("requested", None)]
    attempt = found[0][0]
    assert reschedule.reschedule(ops.desk.hub.app.state.hub, [UUID(ops.desk.wg)]) == 0
    assert ops.desk.rows("SELECT device_id FROM hub.session WHERE id = %s", attempt) == [(None,)]
    # the runner of the release reconnects: the same attempt is placed there
    _connect(ops, other.id, runner_version.MINIMUM)
    assert reschedule.reschedule(ops.desk.hub.app.state.hub, [UUID(ops.desk.wg)]) == 1
    assert ops.desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", attempt) == [(other.id,)]
