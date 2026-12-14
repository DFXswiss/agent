"""U-HUB-placement (session VM): the size of a workgroup's session VM in packages of 1 core and 2 GiB - every existing
workgroup has 4, an admin of the organization changes it with the placement route, every reader sees it, the audit
row `wg.placement` names it and the device state sends it with every session as `vm_cpus`; every invalid size is
`400 vm_size_invalid` (13-work-vm.md section 2, `agent_hub.workgroups.session_vm`)."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub import vm_size
from agent_hub.errors import HubError
from agent_hub.workgroups import session_vm
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import Actor, World
from tests.platform.hub.tasks.support import Desk, audit_rows


def _put(desk: Desk, actor: Actor, value: object) -> Any:
    body = {"device_id": None, "vm_id": None, "session_vm_cpus": value}
    return actor.browser.put(f"/v1/workgroups/{desk.wg}/placement", json=body, extensions={"contract": False})


def _size(desk: Desk) -> int:
    return int(desk.scene.reader.browser.get(f"/v1/workgroups/{desk.wg}").json()["session_vm_cpus"])


@pytest.mark.parametrize("cpus", [1, 2, 4, 8, 12])
def test_an_admin_sets_each_of_the_offered_sizes(desk: Desk, cpus: int) -> None:
    assert _size(desk) == 4  # the column default of every existing workgroup
    response = _put(desk, desk.scene.admin, cpus)
    assert response.status_code == 200, response.text
    assert response.json()["session_vm_cpus"] == cpus
    assert desk.scene.reader.browser.get(f"/v1/workgroups/{desk.wg}/placement").json()["session_vm_cpus"] == cpus
    assert _size(desk) == cpus
    [row] = audit_rows(desk, "wg.placement")
    assert row[3]["session_vm_cpus"] == cpus


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        (0, "cores_not_offered"),
        (3, "cores_not_offered"),
        (11, "cores_not_offered"),
        (13, "cores_not_offered"),
        (-4, "cores_not_offered"),
        (4.0, "cores_not_offered"),
        (True, "cores_not_offered"),
        (None, "cores_missing"),
        ("standard", "size_name"),
        ("large", "size_name"),
        ("xlarge", "size_name"),
    ],
)
def test_every_other_size_is_refused_and_nothing_changes(desk: Desk, value: object, reason: str) -> None:
    response = _put(desk, desk.scene.admin, value)
    assert (response.status_code, response.json()) == (
        400,
        {"error": "vm_size_invalid", "detail": {"pointers": ["/session_vm_cpus"], "reason": reason}},
    )
    assert _size(desk) == 4
    assert not audit_rows(desk, "wg.placement")


def test_only_an_admin_of_the_organization_changes_it(desk: Desk) -> None:
    refused = _put(desk, desk.scene.writer, 8)
    assert refused.status_code == 403
    assert (
        desk.scene.reader.browser.put(
            f"/v1/workgroups/{desk.wg}/placement", json={"device_id": None, "vm_id": None, "session_vm_cpus": 8}
        ).status_code
        == 403
    )
    assert _size(desk) == 4
    # without the field a writer changes the rest as before, and the size stays
    kept = desk.scene.writer.browser.put(
        f"/v1/workgroups/{desk.wg}/placement", json={"device_id": None, "vm_id": None, "vm_per_task": True}
    )
    assert kept.status_code == 200
    assert kept.json()["session_vm_cpus"] == 4
    assert [row[3]["session_vm_cpus"] for row in audit_rows(desk, "wg.placement")] == [4]


def test_the_device_state_names_the_size_with_every_session(world: World, fleet: Fleet) -> None:
    desk = Desk(org_device_scene(world))
    device = desk.scene.device
    desk.online(device)
    _task, session = desk.started()
    assert session
    sessions = fleet.client(device).get("/v1/device/state").json()["sessions"]
    assert [item["vm_cpus"] for item in sessions] == [4]
    assert _put(desk, desk.scene.admin, 12).status_code == 200
    sessions = fleet.client(device).get("/v1/device/state").json()["sessions"]
    assert [item["vm_cpus"] for item in sessions] == [12]


def test_the_module_refuses_like_the_routes() -> None:
    assert session_vm.requested(8) == 8
    with pytest.raises(HubError) as raised:
        session_vm.requested("session")
    assert (raised.value.code, raised.value.detail) == (
        "vm_size_invalid",
        {"pointers": [session_vm.POINTER], "reason": "size_name"},
    )
    assert session_vm.created([{"body": {"type": "wg_create", "wg": "w"}}, {"body": "x"}, {}]) == ["w"]
    assert session_vm.for_batch([{"body": {"type": "admit"}}], None, False) is None
    with pytest.raises(HubError) as raised:
        session_vm.for_batch([{"body": {"type": "admit"}}], 4, True)
    assert raised.value.code == "request_invalid"
    assert session_vm.for_batch([{"body": {"type": "wg_create", "wg": "w"}}], 2, True) == 2
    with pytest.raises(HubError, match="vm_size_invalid"):
        session_vm.for_batch([{"body": {"type": "wg_create", "wg": "w"}}], 3, True)  # 3 cores are not offered
    with pytest.raises(HubError, match="vm_size_invalid"):
        session_vm.for_batch([{"body": {"type": "wg_create", "wg": "w"}}], None, False)
    assert vm_size.DEFAULT_SESSION_CPUS == 4
