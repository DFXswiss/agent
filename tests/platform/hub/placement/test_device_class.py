"""U-HUB-placement (device classes, owner decision of 2026-12-14): the class of a device a platform operator sets
(`PUT /v1/platform/devices/{device}/vm-class`, audit `device.vm_class`), the device state that names it to the runner,
and the guard that a workgroup of another organization never gets a VM of an M5 device (`load.CLASS_ALLOWS`)."""

from __future__ import annotations

from typing import Any

from agent_hub.scheduler import load
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.placement.test_placement import grant_operator
from tests.platform.hub.tasks.support import Desk, audit_rows


def _put(desk: Desk, actor: Actor, device: str, value: object) -> Any:
    return actor.browser.put(
        f"/v1/platform/devices/{device}/vm-class", json={"vm_class": value}, extensions={"contract": False}
    )


def _class(desk: Desk, device: str) -> str:
    return str(desk.rows("SELECT vm_class FROM hub.device WHERE id = %s", device)[0][0])


def _candidates(desk: Desk) -> list[str]:
    with desk.hub.pool.connection() as connection:
        found = load.candidates(connection, desk.wg, desk.hub.clock(), desk.hub.config.device_online_seconds)
    return [item.device_id for item in found]


def test_an_operator_sets_the_class_of_a_device(desk: Desk, fleet: Fleet) -> None:
    device = desk.scene.device.id
    assert _class(desk, device) == "M6"  # every device: today's ratio of 2 GiB per core
    refused = _put(desk, desk.scene.writer, device, "M5")
    assert refused.status_code == 403
    grant_operator(desk, fleet, desk.scene.writer)
    answer = _put(desk, desk.scene.writer, device, "M5")
    assert (answer.status_code, answer.json()) == (200, {"device_id": device, "changed": True, "vm_class": "M5"})
    assert _class(desk, device) == "M5"
    again = _put(desk, desk.scene.writer, device, "M5")
    assert again.json() == {"device_id": device, "changed": False, "vm_class": "M5"}
    assert [row[3] for row in audit_rows(desk, "device.vm_class")] == [{"vm_class": "M5", "previous": "M6"}]
    assert _put(desk, desk.scene.writer, device, "M4").status_code == 400
    assert _put(desk, desk.scene.writer, new_id(), "M6").status_code == 404
    overview = desk.scene.writer.browser.get("/v1/platform/fleet").json()
    assert {row["device_id"]: row["vm_class"] for row in overview["devices"]}[device] == "M5"


def test_the_device_state_names_the_class_with_every_session(world: World, fleet: Fleet) -> None:
    desk = Desk(org_device_scene(world))
    device = desk.scene.device
    desk.online(device)
    desk.started()
    state = fleet.client(device).get("/v1/device/state").json()
    assert state["vm_class"] == "M6"
    assert [(item["vm_cpus"], item["vm_class"]) for item in state["sessions"]] == [(4, "M6")]
    desk.execute("UPDATE hub.device SET vm_class = 'M5' WHERE id = %s", device.id)
    state = fleet.client(device).get("/v1/device/state").json()
    assert state["vm_class"] == "M5"
    assert [item["vm_class"] for item in state["sessions"]] == ["M5"]


def test_an_m5_device_serves_only_its_own_organization(world: World, fleet: Fleet) -> None:
    """The guard of every placement (`load.CLASS_ALLOWS`): an M5 device of the workgroup's own organization is a
    candidate, one owned by another organization or a platform device marked M5 is none (fail closed); an M6 device
    stays a candidate whatever owns it. The assignments are not touched."""
    desk = Desk(org_device_scene(world))
    device = desk.scene.device.id
    desk.online(desk.scene.device)
    assert device in _candidates(desk)
    desk.execute("UPDATE hub.device SET vm_class = 'M5' WHERE id = %s", device)
    assert device in _candidates(desk)  # its own organization's workgroup
    other = world.org()
    other.create()
    desk.execute("UPDATE hub.device SET owner_org = %s WHERE id = %s", other.id, device)
    assert device not in _candidates(desk)  # a workgroup of another organization never gets an M5 VM
    desk.execute("UPDATE hub.device SET vm_class = 'M6' WHERE id = %s", device)
    assert device in _candidates(desk)
    desk.execute("UPDATE hub.device SET kind = 'platform', owner_org = NULL, vm_class = 'M5' WHERE id = %s", device)
    assert device not in _candidates(desk)
    # the choice of a platform operator is refused the same way, with the fixed code of a forbidden choice
    grant_operator(desk, fleet, desk.scene.writer)
    task = new_id()
    body = {
        "task_id": task,
        "wg_id": desk.wg,
        "events": desk.task_events(desk.scene.writer, task),
        "placement": {"device_id": device},
    }
    refused = desk.scene.writer.browser.post("/v1/tasks", json=body, extensions={"contract": False})
    assert (refused.status_code, refused.json()["error"]) == (403, "placement_forbidden")
