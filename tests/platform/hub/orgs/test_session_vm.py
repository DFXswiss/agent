"""U-HUB-log (session VM): a request that creates a workgroup names the size of its session VM in packages of 1 core
and 2 GiB - `POST /v1/orgs` for the default workgroup, `POST /v1/orgs/{org}/log` for every `wg_create` - stored in the
same transaction; a missing or invalid size is `400 vm_size_invalid` and nothing is stored (13-work-vm.md section 2,
`agent_hub.workgroups.session_vm`)."""

from __future__ import annotations

import pytest

from tests.platform.hub.orgs.support import OrgDraft, World, new_id

INVALID = [
    (None, "cores_missing"),
    (0, "cores_not_offered"),
    (3, "cores_not_offered"),
    (13, "cores_not_offered"),
    ("standard", "size_name"),
    ("large", "size_name"),
    ("xlarge", "size_name"),
]


def _refusal(reason: str) -> dict[str, object]:
    return {"error": "vm_size_invalid", "detail": {"pointers": ["/session_vm_cpus"], "reason": reason}}


def _size(world: World, wg: str) -> int:
    return int(world.rows("SELECT session_vm_cpus FROM hub.wg WHERE id = %s", wg)[0][0])


@pytest.mark.parametrize("cpus", [1, 8, 12])
def test_a_new_organization_names_the_size_of_its_default_workgroup(world: World, cpus: int) -> None:
    draft = world.org()
    response = draft.founder.browser.post("/v1/orgs", json={**draft.create_body(), "session_vm_cpus": cpus})
    assert response.status_code == 200, response.text
    assert _size(world, draft.default_wg) == cpus
    # a repetition answers the stored organization and keeps its size
    again = draft.founder.browser.post("/v1/orgs", json={**draft.create_body(), "session_vm_cpus": 2})
    assert again.json()["replayed"] is True
    assert _size(world, draft.default_wg) == cpus


@pytest.mark.parametrize(("value", "reason"), INVALID)
def test_a_new_organization_without_a_valid_size_is_refused(world: World, value: object, reason: str) -> None:
    draft = world.org()
    body = {**draft.create_body(), "session_vm_cpus": value}
    if value is None:
        del body["session_vm_cpus"]
    response = draft.founder.browser.post("/v1/orgs", json=body, extensions={"contract": False})
    assert (response.status_code, response.json()) == (400, _refusal(reason))
    assert world.rows("SELECT count(*) FROM hub.org WHERE id = %s", draft.id) == [(0,)]


def _wg_batch(draft: OrgDraft) -> tuple[str, dict[str, object]]:
    admin = draft.founder
    wg = new_id()
    draft.add("wg_create", admin, wg=wg, epoch=1)
    body = {
        "expected_seq": draft.submitted,
        "entries": draft.pending(),
        "wraps": draft.wraps(admin, "wg", wg, 1, [admin]),
        "events": [],
    }
    return wg, body


@pytest.mark.parametrize("cpus", [1, 12])
def test_a_new_workgroup_names_its_size(world: World, cpus: int) -> None:
    draft = world.public_org()
    wg, body = _wg_batch(draft)
    response = draft.founder.browser.post(f"/v1/orgs/{draft.id}/log", json={**body, "session_vm_cpus": cpus})
    assert response.status_code == 200, response.text
    assert _size(world, wg) == cpus
    assert _size(world, draft.default_wg) == 4


@pytest.mark.parametrize(("value", "reason"), INVALID)
def test_a_new_workgroup_without_a_valid_size_is_refused(world: World, value: object, reason: str) -> None:
    draft = world.public_org()
    wg, body = _wg_batch(draft)
    if value is not None:
        body["session_vm_cpus"] = value
    response = draft.founder.browser.post(f"/v1/orgs/{draft.id}/log", json=body, extensions={"contract": False})
    assert (response.status_code, response.json()) == (400, _refusal(reason))
    assert world.rows("SELECT count(*) FROM hub.wg WHERE id = %s", wg) == [(0,)]


def test_a_batch_without_a_new_workgroup_names_no_size(world: World) -> None:
    draft = world.public_org()
    member = world.user()
    draft.add("grant", draft.founder, subject=member.id, wg=draft.default_wg, access="read")
    body = {
        "expected_seq": draft.submitted,
        "entries": draft.pending(),
        "wraps": [],
        "events": [],
        "session_vm_cpus": 4,
    }
    response = draft.founder.browser.post(f"/v1/orgs/{draft.id}/log", json=body, extensions={"contract": False})
    assert (response.status_code, response.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/session_vm_cpus"]}},
    )
