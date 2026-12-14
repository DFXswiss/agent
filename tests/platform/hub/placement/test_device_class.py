"""U-HUB-placement (device classes, ADR-1085 D15, D16): the class of a device - the class of the chip its runner
reports, or the one a platform operator chose (`PUT /v1/platform/devices/{device}/vm-class`, audit `device.vm_class`) -,
the device state that names it to the runner, and the guard of every placement while the switch `vm_classes` is on
(`load.CLASS_ALLOWS`): a workgroup of another organization never gets a VM of an M5 device, the class must offer the
workgroup's session VM size, and a device of a chip no class names takes nothing. The hubs of these tests run with every
feature on (`tests/platform/feature_switches.py`)."""

from __future__ import annotations

from typing import Any

from agent_hub.features import VM_CLASSES, Switches
from agent_hub.scheduler import load
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.placement.test_placement import grant_operator
from tests.platform.hub.tasks.support import Desk, audit_rows


def _put(desk: Desk, actor: Actor, device: str, value: object) -> Any:
    return actor.browser.put(
        f"/v1/platform/devices/{device}/vm-class", json={"vm_class": value}, extensions={"contract": False}
    )


def _chosen(desk: Desk, device: str) -> str | None:
    found = desk.rows("SELECT vm_class FROM hub.device WHERE id = %s", device)[0][0]
    return None if found is None else str(found)


def _candidates(desk: Desk) -> list[str]:
    with desk.hub.pool.connection() as connection:
        found = load.candidates(connection, desk.wg, desk.hub.clock(), desk.hub.config.device_online_seconds)
    return [item.device_id for item in found]


def test_an_operator_chooses_the_class_of_a_device(desk: Desk, fleet: Fleet) -> None:
    device = desk.scene.device.id
    assert _chosen(desk, device) is None  # no choice: the class of its chip, a Mac mini M6
    refused = _put(desk, desk.scene.writer, device, "M5")
    assert refused.status_code == 403
    grant_operator(desk, fleet, desk.scene.writer)
    overview = desk.scene.writer.browser.get("/v1/platform/fleet").json()
    assert {row["device_id"]: row["vm_class"] for row in overview["devices"]}[device] == "M6"
    answer = _put(desk, desk.scene.writer, device, "M5")
    assert (answer.status_code, answer.json()) == (200, {"device_id": device, "changed": True, "vm_class": "M5"})
    assert _chosen(desk, device) == "M5"
    again = _put(desk, desk.scene.writer, device, "M5")
    assert again.json() == {"device_id": device, "changed": False, "vm_class": "M5"}
    assert [row[3] for row in audit_rows(desk, "device.vm_class")] == [{"vm_class": "M5", "previous": "M6"}]
    assert _put(desk, desk.scene.writer, device, "M4").status_code == 400
    assert _put(desk, desk.scene.writer, new_id(), "M6").status_code == 404
    overview = desk.scene.writer.browser.get("/v1/platform/fleet").json()
    assert {row["device_id"]: row["vm_class"] for row in overview["devices"]}[device] == "M5"


def test_the_device_state_names_the_class_of_the_chip_with_every_session(world: World, fleet: Fleet) -> None:
    desk = Desk(org_device_scene(world))
    device = desk.scene.device
    desk.online(device)
    desk.started()
    state = fleet.client(device).get("/v1/device/state").json()
    assert state["vm_class"] == "M6"
    assert [(item["vm_cpus"], item["vm_class"]) for item in state["sessions"]] == [(4, "M6")]
    desk.execute("UPDATE hub.device SET name_hint = 'Mac Studio M5 Ultra' WHERE id = %s", device.id)
    state = fleet.client(device).get("/v1/device/state").json()
    assert state["vm_class"] == "M5"
    assert [item["vm_class"] for item in state["sessions"]] == ["M5"]
    # a chip no class names: no class, never a fallback
    desk.execute("UPDATE hub.device SET name_hint = 'MacBook Pro M4 Max' WHERE id = %s", device.id)
    assert fleet.client(device).get("/v1/device/state").json()["vm_class"] is None
    # the operator's choice wins over the chip
    desk.execute("UPDATE hub.device SET vm_class = 'M6' WHERE id = %s", device.id)
    assert fleet.client(device).get("/v1/device/state").json()["vm_class"] == "M6"


def test_an_m5_device_serves_only_its_own_organization(world: World, fleet: Fleet) -> None:
    """The guard of every placement (`load.CLASS_ALLOWS`): an M5 device of the workgroup's own organization is a
    candidate, one owned by another organization or a platform device of class M5 is none (fail closed); an M6 device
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


def test_a_size_is_placed_only_on_a_device_whose_class_offers_it(world: World) -> None:
    """12 cores only on M6, 16 only on M5; a device of a chip no class names takes nothing (ADR-1085 D15, D16)."""
    desk = Desk(org_device_scene(world))
    device = desk.scene.device.id
    desk.online(desk.scene.device)
    desk.execute("UPDATE hub.wg SET session_vm_cpus = 12 WHERE id = %s", desk.wg)
    assert device in _candidates(desk)  # a Mac mini M6
    desk.execute("UPDATE hub.device SET vm_class = 'M5' WHERE id = %s", device)
    assert device not in _candidates(desk)  # M5 offers no 12 cores
    desk.execute("UPDATE hub.wg SET session_vm_cpus = 16 WHERE id = %s", desk.wg)
    assert device in _candidates(desk)  # but 16 (its own organization's workgroup)
    desk.execute("UPDATE hub.device SET vm_class = NULL WHERE id = %s", device)
    assert device not in _candidates(desk)  # M6 offers no 16 cores
    desk.execute("UPDATE hub.wg SET session_vm_cpus = 4 WHERE id = %s", desk.wg)
    assert device in _candidates(desk)
    desk.execute("UPDATE hub.device SET name_hint = 'build-host' WHERE id = %s", device)
    assert device not in _candidates(desk)  # no chip of a class: no new VM


def test_switched_off_the_placement_is_that_of_before_the_classes(world: World) -> None:
    """The switch `vm_classes` (ADR-1085 D15): off, every assigned device takes the workgroup whatever its class or
    owner, and the session VM size is checked only against the sizes of all classes together (`SIZE_ALLOWS`); on, the
    guard of the classes (`CLASS_ALLOWS`). The switches a caller passes win over those the app bound."""
    on, off = Switches("local", frozenset({VM_CLASSES})), Switches("stg")
    assert (load.class_allows(on), load.class_allows(off)) == (load.CLASS_ALLOWS, load.SIZE_ALLOWS)
    desk = Desk(org_device_scene(world))
    device = desk.scene.device.id
    desk.online(desk.scene.device)
    load.bind(off)
    try:
        assert load.class_allows() == load.SIZE_ALLOWS
        other = world.org()
        other.create()
        desk.execute("UPDATE hub.device SET vm_class = 'M5', owner_org = %s WHERE id = %s", other.id, device)
        assert device in _candidates(desk)  # an M5 device of another organization, as before the classes
        desk.execute("UPDATE hub.wg SET session_vm_cpus = 12 WHERE id = %s", desk.wg)
        assert device in _candidates(desk)  # 12 cores, which M5 does not offer: a size of a class all the same
        desk.execute("UPDATE hub.device SET vm_class = NULL, name_hint = 'build-host' WHERE id = %s", device)
        assert device in _candidates(desk)  # a device without a class
        load.bind(on)
        assert device not in _candidates(desk)
    finally:
        load.bind(desk.hub.config.features)
