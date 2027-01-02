"""U-HUB-failover of a retired device (ADR-1006 C4): a retired device has failed at once, whatever its presence and
the failover seconds say; a task that can move, moves as after any device failure, and a task that cannot ends its
sessions there instead of waiting for a device that never returns. The signal `device.retired` runs the sweep right
after the retirement and then the scheduler for the device's workgroups."""

from __future__ import annotations

import logging
import threading
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.device.features import LOG_POLICY
from agent_hub.failover import sweep as failover
from agent_hub.platform import retire as retire_module
from agent_hub.scheduler import load, occupancy, reschedule
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.scheduler.reschedule import BY_DEVICE
from agent_hub.sessions.lifecycle import place
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.failover.test_sweep import FAILOVER, context, mains, operation, sweep, two, working
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.orgs.support import Actor, World
from tests.platform.hub.tasks.support import Desk, audit_rows, hints

__all__ = ["two"]

REASON = "power supply dead"


def operator(world: World, fleet: Fleet, desk: Desk) -> Actor:
    """A user with the platform role `operator` (the platform log as `tests/platform/hub/monitoring/test_fleet.py`
    builds it)."""
    desk.execute("UPDATE hub.device SET features = array_append(features, %s)", LOG_POLICY)
    fleet.platform.ensure_root()
    user = world.user()
    fleet.platform.post({"type": "role_grant", "subject": user.id, "role": "operator"})
    return user


def unbound() -> None:
    """No hub context for the signal subscribers (the tasks routes bind one when a task is created): the test runs
    the sweep itself."""
    scheduler_signals.wait()
    scheduler_signals._context.pop("hub", None)


def retire(user: Actor, device: Actor) -> dict[str, Any]:
    response = user.browser.post(
        f"/v1/platform/devices/{device.id}/retire", json={"reason": REASON, "confirm": device.id}
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


@pytest.fixture
def bound(two: Desk) -> Any:
    """The scheduler's signal subscribers read with the hub's pool (as the tasks routes bind it)."""
    hub = context(two)
    scheduler_signals.bind(hub)
    yield hub
    scheduler_signals.wait()
    scheduler_signals._context.pop("hub", None)


def test_a_retired_device_has_failed_at_once(two: Desk, world: World, fleet: Fleet) -> None:
    device = two.scene.device
    with two.hub.pool.connection() as connection:
        assert str(device.id) not in failover.failed_devices(connection, two.hub.clock(), FAILOVER, 30)
    two.offline(device)
    retire(operator(world, fleet, two), device)
    with two.hub.pool.connection() as connection:
        found = failover.failed_devices(connection, two.hub.clock(), FAILOVER, 30)
    # never offline long enough, never expired: the retirement is its offline time
    assert found[device.id] == failover.Failed(device.id, "org", two.org, two.hub.clock(), True)
    assert two.scene.other_device.id not in found
    # an offline time the presence stored stays the offline time
    two.execute("UPDATE hub.device SET offline_since = %s WHERE id = %s", two.hub.clock().replace(year=2025), device.id)
    with two.hub.pool.connection() as connection:
        again = failover.failed_devices(connection, two.hub.clock(), FAILOVER, 30)
    assert again[device.id].offline_since.year == 2025


def test_a_task_without_another_device_ends_its_sessions(
    two: Desk, world: World, fleet: Fleet, published: MemoryPublisher
) -> None:
    device = two.scene.device
    two.offline(two.scene.other_device)
    task, lost = working(two)
    unbound()
    running = operation(two, task, lost, "github.comment", "executing")
    two.offline(device)
    user = operator(world, fleet, two)
    retire(user, device)
    published.clear()
    # no failover seconds pass: the next sweep (or the signal's) ends the task's sessions there
    assert sweep(two) == 0
    assert mains(two, task) == [(lost, "stopped", "device_failed", device.id, None)]
    assert two.rows("SELECT state, error_code FROM hub.operation WHERE id = %s", running) == [
        ("failed", "device_failed")
    ]
    retired_at = format_time(two.hub.clock())
    assert [(row[0], row[2], row[3]) for row in audit_rows(two, "session.interrupted")] == [
        ("hub", lost, {"offline_since": retired_at})
    ]
    # the device gets the hint `reconcile` as after every end of the sweep (dropped while it is offline)
    reconciles = [
        item
        for item in published.items()
        if item.audience.kind == "device" and str(item.audience.id) == device.id and item.frame == "reconcile"
    ]
    assert len(reconciles) == 1
    assert hints(published, kind="session.start") == []
    assert two.task(task)["state"] != "scheduling"
    # nothing is left for a later sweep
    assert sweep(two) == 0
    assert len(audit_rows(two, "session.interrupted")) == 1


def test_a_task_that_can_move_moves(two: Desk, world: World, fleet: Fleet) -> None:
    device, other = two.scene.device, two.scene.other_device
    task, lost = working(two)
    unbound()
    two.offline(device)
    retire(operator(world, fleet, two), device)
    assert sweep(two) == 1
    found = mains(two, task)
    assert found[0] == (lost, "stopped", "device_failed", device.id, None)
    assert (found[1][3], found[1][4]) == (other.id, lost)


def test_the_work_of_an_online_device_ends_with_its_reason(two: Desk, world: World, fleet: Fleet) -> None:
    """ADR-5845: the device is retired in the middle of its work. The answer counts the session and its VM, the sweep
    ends the session although the device was online a moment ago, and the task names why."""
    device = two.scene.device
    two.offline(two.scene.other_device)
    task, lost = working(two)
    unbound()
    vms = two.rows("SELECT count(*) FROM hub.vm WHERE device_id = %s AND state <> 'deleted'", device.id)[0][0]
    answer = retire(operator(world, fleet, two), device)
    assert (answer["sessions"], answer["vms"]) == (1, vms)
    assert sweep(two) == 0
    assert mains(two, task) == [(lost, "stopped", "device_failed", device.id, None)]
    entries = two.scene.writer.browser.get(f"/v1/tasks/{task}").json()["sessions"]
    shown = [entry["session"] for entry in entries]
    assert [(item["session_id"], item["state"], item["state_reason"]) for item in shown] == [
        (lost, "stopped", "device_failed")
    ]


def test_the_work_of_an_online_device_moves(two: Desk, world: World, fleet: Fleet) -> None:
    device, other = two.scene.device, two.scene.other_device
    task, lost = working(two)
    unbound()
    assert retire(operator(world, fleet, two), device)["sessions"] == 1
    assert sweep(two) == 1
    found = mains(two, task)
    assert found[0] == (lost, "stopped", "device_failed", device.id, None)
    assert (found[1][3], found[1][4]) == (other.id, lost)


def test_a_device_that_is_only_offline_still_waits(two: Desk, world: World, fleet: Fleet) -> None:
    """The rule of ADR-087 stays for a device that may return: without another device the task waits."""
    two.offline(two.scene.other_device)
    task, lost = working(two)
    two.offline(two.scene.device)
    two.hub.clock.advance(FAILOVER + 60)
    two.execute("UPDATE hub.device SET offline_since = %s WHERE id = %s", two.hub.clock(), two.scene.device.id)
    two.hub.clock.advance(FAILOVER)
    assert sweep(two) == 0
    assert mains(two, task) == [(lost, "working", None, two.scene.device.id, None)]
    assert two.task(task)["state_reason"] == "device_failed"


def test_the_signal_sweeps_at_once_and_reschedules(two: Desk, world: World, fleet: Fleet, bound: Any) -> None:
    device = two.scene.device
    two.offline(two.scene.other_device)
    task, lost = working(two)
    two.offline(device)
    retire(operator(world, fleet, two), device)
    scheduler_signals.wait()
    assert mains(two, task) == [(lost, "stopped", "device_failed", device.id, None)]


def test_the_signal_without_a_bound_hub_does_nothing(two: Desk, world: World, fleet: Fleet) -> None:
    device = two.scene.device
    two.offline(two.scene.other_device)
    task, lost = working(two)
    unbound()
    two.offline(device)
    retire(operator(world, fleet, two), device)
    scheduler_signals.wait()
    assert mains(two, task) == [(lost, "working", None, device.id, None)]
    # a context that is bound later but whose pool is closed does nothing either
    closed = type("Closed", (), {"pool": type("Pool", (), {"closed": True})()})()
    scheduler_signals._context["hub"] = closed
    try:
        scheduler_signals.retired("ignored", (UUID(device.id),))
    finally:
        scheduler_signals._context.pop("hub", None)
    assert mains(two, task) == [(lost, "working", None, device.id, None)]


def test_a_failing_sweep_is_logged_and_the_scheduler_still_runs(
    two: Desk, bound: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    ran: list[tuple[str, tuple[Any, ...]]] = []

    def broken(_context: Any) -> int:
        raise RuntimeError("sweep down")

    monkeypatch.setattr(scheduler_signals, "failover_sweep", broken)
    monkeypatch.setattr(scheduler_signals, "run", lambda where, params: ran.append((where, params)))
    device = UUID(two.scene.device.id)
    with caplog.at_level(logging.ERROR, logger="agent_hub.scheduler"):
        scheduler_signals.on_retired("device.retired", {"device_id": device})
        scheduler_signals.wait()
    assert "the sessions of a retired device could not be swept" in caplog.text
    assert ran == [(BY_DEVICE, (device,))]


# --- a placement and a retirement at the same time (ADR-5845) ---------------------------------------------------------


def waiting(desk: Desk) -> tuple[str, str]:
    """A task whose main session waits for a device: none is online."""
    for device in (desk.scene.device, desk.scene.other_device):
        desk.offline(device)
    return desk.started()


def retired_now(desk: Desk, user: Actor, device: str) -> dict[str, Any]:
    """The retirement in a transaction of its own; its answer."""
    hub = context(desk)
    with transaction(hub.pool) as connection:
        return retire_module.retire(
            connection,
            UUID(user.id),
            UUID(device),
            reason=REASON,
            confirm=device,
            root=hub.config.platform_root_key,
            now=desk.hub.clock(),
            online_seconds=hub.config.device_online_seconds,
        ).answer


def test_a_retirement_waits_for_a_placement_and_counts_its_session(
    two: Desk, world: World, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The placement holds the chosen device first: the retirement waits for its commit, counts the session, and the
    sweep ends it."""
    device = two.scene.device
    user = operator(world, fleet, two)
    task, session = waiting(two)
    unbound()
    two.online(device)
    answers: list[dict[str, Any]] = []
    retiring = threading.Thread(target=lambda: answers.append(retired_now(two, user, device.id)))

    def meanwhile(*args: Any, **named: Any) -> Any:
        retiring.start()
        until_waiting(two.hub.pool, 1)
        assert answers == []
        return place(*args, **named)

    monkeypatch.setattr(reschedule, "place", meanwhile)
    assert reschedule.reschedule(context(two), [UUID(two.wg)]) == 1
    retiring.join(timeout=30)
    assert [answer["sessions"] for answer in answers] == [1]
    assert mains(two, task) == [(session, "requested", None, device.id, None)]
    assert sweep(two) == 0
    assert mains(two, task) == [(session, "stopped", "device_failed", device.id, None)]


def test_no_work_is_placed_on_a_device_retired_after_the_decision(
    two: Desk, world: World, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The retirement commits after the placement chose the device and before it holds the device: the same pass decides
    again and places the session on the other device."""
    user = operator(world, fleet, two)
    task, session = waiting(two)
    unbound()
    devices = [two.scene.device, two.scene.other_device]
    for device in devices:
        two.online(device)
    answers: dict[str, dict[str, Any]] = {}
    hold = occupancy.hold_device

    def retired_first(connection: Any, device_id: str) -> None:
        if not answers:
            answers[device_id] = retired_now(two, user, device_id)
        hold(connection, device_id)

    monkeypatch.setattr(occupancy, "hold_device", retired_first)
    assert reschedule.reschedule(context(two), [UUID(two.wg)]) == 1
    [(gone, answer)] = answers.items()
    assert answer["sessions"] == 0
    [other] = [device.id for device in devices if device.id != gone]
    assert mains(two, task) == [(session, "requested", None, other, None)]


def test_a_placement_under_the_audit_lock_leaves_a_retired_device_out(two: Desk, world: World, fleet: Fleet) -> None:
    """The placements that hold the audit lock read under it which candidates are still active (`load.refreshed`)."""
    user = operator(world, fleet, two)
    device, other = two.scene.device, two.scene.other_device
    with transaction(two.hub.pool) as connection:
        found = load.candidates(connection, two.wg, two.hub.clock(), 30)
        assert {item.device_id for item in found if item.online} == {device.id, other.id}
        retired_now(two, user, device.id)
        again = load.refreshed(connection, found)
    assert {item.device_id for item in again if item.online} == {other.id}


def test_a_retired_device_holding_a_task_lock_is_taken_later(two: Desk, world: World, fleet: Fleet) -> None:
    """The sweep keeps its lock order for a retired device: a task another writer holds is skipped."""
    device = two.scene.device
    two.offline(two.scene.other_device)
    task, _lost = working(two)
    unbound()
    two.offline(device)
    retire(operator(world, fleet, two), device)
    with transaction(two.hub.pool) as holder:
        holder.execute("SELECT 1 FROM hub.task WHERE id = %s FOR UPDATE", (task,))
        assert sweep(two) == 0
        assert mains(two, task)[0][1] == "working"
    assert sweep(two) == 0
    assert mains(two, task)[0][1] == "stopped"
