"""U-HUB-placement (device classes, ADR-1085 D15, D16): the stored class of a device - derived once from its chip, set
by a platform operator (`PUT /v1/platform/devices/{device}/vm-class`, audit `device.vm_class`) -, the device state that
names it to the runner, and the guard of every placement: the class must offer the workgroup's session VM size and a
device without a class takes nothing; while the switch `vm_classes` is on also a workgroup of another organization never
gets a VM of an M5 device (`load.CLASS_ALLOWS`). The hubs of these tests run with every feature on
(`tests/platform/feature_switches.py`)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import agent_hub
from agent_hub.features import VM_CLASSES, Switches
from agent_hub.scheduler import load
from agent_hub.scheduler.core import Decision, NoPlacement, Placement
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.fleet_beat import built
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.placement.test_placement import grant_operator
from tests.platform.hub.tasks.support import Desk, audit_rows

MIGRATIONS = Path(agent_hub.__file__).parent / "db" / "migrations"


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


def _decide(desk: Desk) -> Decision:
    """The scheduler's real decision for a new session of the workgroup (`load.decide`, the bound switches)."""
    with desk.hub.pool.connection() as connection:
        return load.decide(connection, desk.wg, desk.hub.clock(), desk.hub.config.device_online_seconds)


def test_an_operator_chooses_the_class_of_a_device(desk: Desk, fleet: Fleet) -> None:
    device = desk.scene.device.id
    assert _chosen(desk, device) == "M6"  # the class the hub stored from its chip, a Mac mini M6
    refused = _put(desk, desk.scene.writer, device, "M5")
    assert refused.status_code == 403
    grant_operator(desk, fleet, desk.scene.writer)
    built()  # the fleet's answer holds the device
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
    # the operator's own change at once, before any build of the beat (`fleet.marked`)
    overview = desk.scene.writer.browser.get("/v1/platform/fleet").json()
    assert {row["device_id"]: row["vm_class"] for row in overview["devices"]}[device] == "M5"


def test_the_device_state_names_the_stored_class_with_every_session(world: World, fleet: Fleet) -> None:
    """The device state names the stored class (ADR-1085 D15): a changed hardware name changes nothing, the
    operator's class does; a device without a class gets null, never a fallback."""
    desk = Desk(org_device_scene(world))
    device = desk.scene.device
    desk.online(device)
    desk.started()
    state = fleet.client(device).get("/v1/device/state").json()
    assert state["vm_class"] == "M6"
    assert [(item["vm_cpus"], item["vm_class"]) for item in state["sessions"]] == [(4, "M6")]
    desk.execute("UPDATE hub.device SET name_hint = 'Mac Studio M5 Ultra' WHERE id = %s", device.id)
    assert fleet.client(device).get("/v1/device/state").json()["vm_class"] == "M6"  # the name decides nothing
    desk.execute("UPDATE hub.device SET vm_class = 'M5' WHERE id = %s", device.id)
    state = fleet.client(device).get("/v1/device/state").json()
    assert state["vm_class"] == "M5"
    assert [item["vm_class"] for item in state["sessions"]] == ["M5"]
    desk.execute("UPDATE hub.device SET vm_class = NULL WHERE id = %s", device.id)
    assert fleet.client(device).get("/v1/device/state").json()["vm_class"] is None


def test_the_migration_stores_the_class_of_every_existing_device_from_its_chip(world: World) -> None:
    """`20261214163000_device_class_from_chip` (Review 1): before it every device had M6; it stores the class of the
    chip its hardware name names, and every other device keeps M6 as the operator's choice - no existing device is
    left without a class by a host name, an older chip or no name at all. Its statement runs here on such devices."""
    desk = Desk(org_device_scene(world))
    text = (MIGRATIONS / "20261214163000_device_class_from_chip.sql").read_text(encoding="utf-8")
    [statement] = re.findall(r"^UPDATE hub\.device .*?;", text, re.MULTILINE | re.DOTALL)
    names = {
        "Mac Studio M5 Ultra": "M5",
        "MacBook Pro M5 Max": "M5",
        "Mac mini M6": "M6",
        "Mac mini M6 Pro": "M6",
        "MacBook Pro M4 Max": "M6",
        "build-host": "M6",
        None: "M6",
    }
    devices = {name: str(desk.hub.keys.device().principal.principal_id) for name in names}
    for name, device in devices.items():
        desk.execute("UPDATE hub.device SET vm_class = 'M6', name_hint = %s WHERE id = %s", name, device)
    desk.execute(statement)
    for name, device in devices.items():
        assert _chosen(desk, device) == names[name], name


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
    desk.execute("UPDATE hub.device SET vm_class = 'M6' WHERE id = %s", device)
    desk.execute("UPDATE hub.wg SET session_vm_cpus = 4 WHERE id = %s", desk.wg)
    assert device in _candidates(desk)
    desk.execute("UPDATE hub.device SET name_hint = 'build-host' WHERE id = %s", device)
    assert device in _candidates(desk)  # a hardware name changes nothing: the stored class decides
    desk.execute("UPDATE hub.device SET vm_class = NULL WHERE id = %s", device)
    assert device not in _candidates(desk)  # no class: no new VM


def test_switched_off_the_class_still_has_to_offer_the_size(world: World) -> None:
    """The switch `vm_classes` (ADR-1085 D12, D15; Review 1): off, an M5 device takes a workgroup of another
    organization as before (the organizations are moved off the Mac Studios by the owner), but the device's class must
    still offer the session VM size (`SIZE_ALLOWS`, the `offered_sql` part of `CLASS_ALLOWS`) - that moves no
    organization. On, the guard of the classes (`CLASS_ALLOWS`). Judged by the scheduler's real decision; the switches
    a caller passes win over those the app bound."""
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
        placed = _decide(desk)
        assert isinstance(placed, Placement)
        assert placed.device_id == device  # as before the classes
        desk.execute("UPDATE hub.wg SET session_vm_cpus = 12 WHERE id = %s", desk.wg)
        assert isinstance(_decide(desk), NoPlacement)  # M5 offers no 12 cores, also with the switch off
        desk.execute("UPDATE hub.wg SET session_vm_cpus = 16 WHERE id = %s", desk.wg)
        assert _decide(desk) == placed  # 16 cores: a size of M5
        desk.execute("UPDATE hub.device SET vm_class = NULL WHERE id = %s", device)
        assert isinstance(_decide(desk), NoPlacement)  # a device without a class offers no size
        desk.execute("UPDATE hub.device SET vm_class = 'M5' WHERE id = %s", device)
        load.bind(on)
        assert isinstance(_decide(desk), NoPlacement)  # on: an M5 device of another organization takes nothing
    finally:
        load.bind(desk.hub.config.features)
