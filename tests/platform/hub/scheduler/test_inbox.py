"""U-HUB-scheduler (inbox catch-up): a device whose last pull did not drain the workgroup's scope is still catching up
- a prompt placed there waits behind the older events - so a new session goes to another device with room; it is
chosen when no other device has room (03-api.md section 4.6.2, `agent_hub.scheduler.load`)."""

from __future__ import annotations

from typing import Any

from agent_hub.scheduler import load
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import Actor, World
from tests.platform.hub.tasks.support import CAPACITY, Desk

LOW = {**CAPACITY, "vm_slots_free": 1, "pool_ready": 0}


def pull(fleet: Fleet, desk: Desk, device: Actor, **params: Any) -> None:
    """A pull in the runner's form: a cursor for every scope the device reads (the org scope with its three profiles
    first, so that a page of one event leaves the workgroup's scope behind)."""
    query = {"cursor": [f"{desk.org}:0", f"{desk.wg}:0"], **params}
    response = fleet.client(device).get("/v1/device/pull", params=query)
    assert response.status_code == 200, response.text


def catching_up(desk: Desk) -> dict[str, bool]:
    with desk.hub.pool.connection() as connection:
        found = load.candidates(connection, desk.wg, desk.hub.clock(), 30)
    return {item.device_id: item.catching_up for item in found}


def test_a_device_still_catching_up_is_passed_over(world: World, fleet: Fleet) -> None:
    desk = Desk(org_device_scene(world))
    device, other = desk.scene.device, desk.scene.other_device
    desk.online(device)  # the better device: more free slots and a warm pool
    desk.online(other, LOW)
    # nobody pulled since the connect: both count as catching up, the ordinary order decides
    assert catching_up(desk) == {device.id: True, other.id: True}
    _task, session = desk.started()
    assert desk.session(session)["device_id"] == device.id
    # the incident: the better device still pages through the workgroup's events, the other one has drained them
    pull(fleet, desk, device, limit="1")
    pull(fleet, desk, other)
    assert catching_up(desk) == {device.id: True, other.id: False}
    _task, second = desk.started()
    assert desk.session(second)["device_id"] == other.id
    # once the device has drained the scope too, the ordinary order is back
    pull(fleet, desk, device)
    assert catching_up(desk) == {device.id: False, other.id: False}
    _task, third = desk.started()
    assert desk.session(third)["device_id"] == device.id


def test_a_device_catching_up_is_chosen_when_it_is_the_only_one(world: World, fleet: Fleet) -> None:
    desk = Desk(org_device_scene(world))
    device, other = desk.scene.device, desk.scene.other_device
    desk.online(device)
    desk.online(other, {**LOW, "vm_slots_free": 0})  # online, but no room
    desk.started()
    pull(fleet, desk, device, limit="1")
    pull(fleet, desk, other)
    assert catching_up(desk) == {device.id: True, other.id: False}
    task, session = desk.started()
    assert desk.session(session)["device_id"] == device.id
    assert desk.task(task)["state_reason"] is None
