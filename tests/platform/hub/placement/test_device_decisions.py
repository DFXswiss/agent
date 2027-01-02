"""The audited ways to set the decisions of the devices (ADR-820, WP-00; `agent_hub.device.decisions`):
`PUT /v1/platform/decisions` for a platform operator (platform default, kind default, device override) and
`PUT /v1/orgs/{org}/devices/{device}/operator-root` for an admin of the organisation that owns the device; each writes
the audit row `device.decision` and reaches the device in its next device state; how fast each answers is judged by the
measurement of the response times, no test (ADR-1191, ADR-3753)."""

from __future__ import annotations

import time
from typing import Any

import pytest

from agent_hub.device import runner_version
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.placement.test_placement import grant_operator
from tests.platform.hub.tasks.support import Desk, audit_rows


def _put(actor: Actor, body: dict[str, Any], *, contract: bool = True) -> Any:
    return actor.browser.put("/v1/platform/decisions", json=body, extensions={"contract": contract})


def _root(actor: Actor, org: str, device: str, value: object, *, contract: bool = True) -> Any:
    path = f"/v1/orgs/{org}/devices/{device}/operator-root"
    return actor.browser.put(path, json={"guest_operator_root": value}, extensions={"contract": contract})


def _decisions(fleet: Fleet, device: Actor) -> dict[str, Any]:
    found: dict[str, Any] = fleet.client(device).get("/v1/device/state").json()["decisions"]
    return found


def _runner(desk: Desk, device: str, version: int | None = runner_version.DECISIONS_VERSION) -> None:
    """The runner version the device reported on its connection (`runner_version.record`)."""
    desk.execute("UPDATE hub.device SET runner_version = %s WHERE id = %s", version, device)


def _scene(world: World) -> Desk:
    """The scene of an organisation's device whose runner takes `decisions`."""
    desk = Desk(org_device_scene(world))
    _runner(desk, desk.scene.device.id)
    return desk


def test_an_operator_sets_a_decision_per_platform_kind_and_device(
    world: World, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every scope as it works once the minimum runner version is `DECISIONS_VERSION` (until then a default other than
    the former runner default is refused, `test_a_decision_runners_below_19_would_ignore_is_refused`)."""
    monkeypatch.setattr(runner_version, "MINIMUM", runner_version.DECISIONS_VERSION)
    desk = _scene(world)
    device, operator = desk.scene.device, desk.scene.writer
    body = {"field": "idle.session_s", "value": 900, "scope": "device", "device_id": device.id}
    assert _put(operator, body).status_code == 403  # no platform role
    grant_operator(desk, fleet, operator)
    answer = _put(operator, body)
    assert (answer.status_code, answer.json()) == (
        200,
        {
            "field": "idle.session_s",
            "scope": "device",
            "kind": None,
            "device_id": device.id,
            "value": 900,
            "changed": True,
        },
    )
    assert _put(operator, body).json()["changed"] is False  # the same value again writes nothing
    assert _decisions(fleet, device)["idle"]["session_s"] == 900
    assert _put(operator, {"field": "idle.vm_s", "value": 1200, "scope": "kind", "kind": "org"}).status_code == 200
    assert _put(operator, {"field": "idle.workvm_s", "value": 900, "scope": "platform"}).status_code == 200
    url = {"field": "browser.search_url", "value": "https://search.example/?q={q}", "scope": "platform"}
    assert _put(operator, url).status_code == 200
    found = _decisions(fleet, device)
    assert (found["idle"]["vm_s"], found["idle"]["workvm_s"]) == (1200, 900)
    assert found["browser"]["search_url"] == url["value"]
    assert _put(operator, {**body, "value": None}).json()["changed"] is True  # the override withdrawn
    assert _decisions(fleet, device)["idle"]["session_s"] == 1800
    rows = audit_rows(desk, "device.decision")
    assert [row[3] for row in rows] == [
        {"field": "idle.session_s", "scope": "device", "kind": None, "value": 900, "value_sha256": None},
        {"field": "idle.vm_s", "scope": "kind", "kind": "org", "value": 1200, "value_sha256": None},
        {"field": "idle.workvm_s", "scope": "platform", "kind": None, "value": 900, "value_sha256": None},
        {
            "field": "browser.search_url",
            "scope": "platform",
            "kind": None,
            "value": None,
            "value_sha256": rows[3][3]["value_sha256"],
        },
        {"field": "idle.session_s", "scope": "device", "kind": None, "value": None, "value_sha256": None},
    ]
    assert {str(row[1]) for row in rows} == {operator.id}
    for refused in (
        {**body, "value": 59},  # outside its form
        {**body, "field": "vm_size.memory_mib"},  # computed by the hub, never stored
        {**body, "scope": "kind"},  # a kind default names a kind, not a device
        {"field": "idle.vm_s", "value": None, "scope": "platform"},  # the platform default is never withdrawn
        {"field": "guest_operator_root", "value": None, "scope": "kind", "kind": "org"},  # no platform default
        # checked before the stored value is compared (Review 1 of #1966): never `200 {changed: false}`
        {"field": "log_max_mib", "value": True, "scope": "device", "device_id": device.id},  # true is no 1
        # contracts/changes/ADR-5856.md: no reserve can be set, not even none
        {"field": "pool.session", "value": 0, "scope": "device", "device_id": device.id},
        {"field": "nothing.known", "value": None, "scope": "device", "device_id": device.id},  # no such field
        {"field": "vm_size.memory_mib", "value": None, "scope": "kind", "kind": "org"},  # computed, never stored
    ):
        assert _put(operator, refused, contract=False).status_code == 400, refused
    # rule E-84 (Review 1 of #1966): a size leaf takes only a size of the class table, never 3 cores
    for size in (
        {"field": "vm_size.cpus", "value": 3, "scope": "platform"},
        {"field": "workvm.max_size", "value": 3, "scope": "kind", "kind": "org"},
        {"field": "vm_size.cpus", "value": 3, "scope": "device", "device_id": device.id},
        {"field": "workvm.max_size", "value": 12, "scope": "platform"},  # not offered by every class
    ):
        answer = _put(operator, size, contract=False)
        assert (answer.status_code, answer.json()) == (
            400,
            {"error": "vm_size_invalid", "detail": {"pointers": ["/value"], "reason": "cores_not_offered"}},
        ), size
    assert _put(operator, {"field": "workvm.max_size", "value": 4, "scope": "platform"}).status_code == 200
    assert _put(operator, {**body, "device_id": new_id()}).status_code == 404
    assert len(audit_rows(desk, "device.decision")) == 6


def test_an_admin_of_the_organisation_sets_operator_root_of_its_device(world: World, fleet: Fleet) -> None:
    desk = _scene(world)
    scene = desk.scene
    org, device = scene.draft.id, scene.device
    assert _decisions(fleet, device)["guest_operator_root"] is False  # the default of an organisation's device
    assert _root(scene.writer, org, device.id, True).status_code == 403  # a member, no admin
    answer = _root(scene.admin, org, device.id, True)
    assert (answer.status_code, answer.json()["changed"], answer.json()["value"]) == (200, True, True)
    assert _decisions(fleet, device)["guest_operator_root"] is True
    assert _root(scene.admin, org, device.id, True).json()["changed"] is False
    assert _root(scene.admin, org, device.id, None).json()["changed"] is True
    assert _decisions(fleet, device)["guest_operator_root"] is False  # the kind default again
    assert _root(scene.admin, org, new_id(), True).status_code == 404
    assert _root(scene.admin, org, device.id, "on", contract=False).status_code == 400
    other = world.public_org()
    assert _root(other.founder, other.id, device.id, True).status_code == 404  # not a device of that organisation
    assert [row[3]["value"] for row in audit_rows(desk, "device.decision")] == [True, None]
    # the organization sees who switched operator root of its device in its own audit
    shown = scene.admin.browser.get(f"/v1/orgs/{org}/audit", params={"action": "device.decision"})
    assert shown.status_code == 200
    rows = sorted((row for row in shown.json()["rows"] if row["action"] == "device.decision"), key=lambda r: r["seq"])
    assert [row["detail"]["value"] for row in rows] == [True, None]
    assert {row["actor_id"] for row in rows} == {scene.admin.id}


def test_a_platform_operators_override_shows_in_the_owners_audit(world: World, fleet: Fleet) -> None:
    desk = _scene(world)
    scene = desk.scene
    operator = scene.writer
    grant_operator(desk, fleet, operator)
    body = {"field": "guest_operator_root", "value": True, "scope": "device", "device_id": scene.device.id}
    assert _put(operator, body).status_code == 200
    shown = scene.admin.browser.get(f"/v1/orgs/{scene.draft.id}/audit", params={"action": "device.decision"})
    rows = [row for row in shown.json()["rows"] if row["action"] == "device.decision"]
    assert [(row["actor_id"], row["detail"]["field"]) for row in rows] == [(operator.id, "guest_operator_root")]


def _ignored(pointer: str) -> dict[str, Any]:
    return {"error": "decision_ignored", "detail": {"pointers": [pointer]}}


def test_a_decision_runners_below_19_would_ignore_is_refused(
    world: World, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A runner before `DECISIONS_VERSION` ignores `decisions` and keeps its former defaults; the minimum runner version
    stays 6 (Review 1 of #1966). Both routes refuse a decision of such a device (`409 decision_ignored`, the pointer of
    the device), and `PUT /v1/platform/decisions` refuses a platform or kind default other than the former runner
    default (pointer `/value`) - the former default itself and the withdrawal of a kind default pass, a value outside
    its form is still `400`; nothing is written for a refusal. Once the minimum is 19 the default passes."""
    assert runner_version.MINIMUM < runner_version.DECISIONS_VERSION
    desk = _scene(world)
    scene = desk.scene
    grant_operator(desk, fleet, scene.writer)
    body = {"field": "idle.vm_s", "value": 900, "scope": "device", "device_id": scene.device.id}
    for version in (None, runner_version.DECISIONS_VERSION - 1):
        _runner(desk, scene.device.id, version)
        answer = _put(scene.writer, body, contract=False)
        assert (answer.status_code, answer.json()) == (409, _ignored("/device_id")), version
        answer = _root(scene.admin, scene.draft.id, scene.device.id, True, contract=False)
        assert (answer.status_code, answer.json()) == (409, _ignored("/device")), version
    for refused in (
        {"field": "idle.vm_s", "value": 900, "scope": "kind", "kind": "org"},
        {"field": "idle.workvm_s", "value": 900, "scope": "platform"},
        {"field": "browser.search_url", "value": "https://search.example/?q={q}", "scope": "platform"},
        {"field": "workvm.max_size", "value": 4, "scope": "platform"},
        {"field": "guest_operator_root", "value": True, "scope": "platform"},  # the former default was per kind
        {"field": "guest_operator_root", "value": True, "scope": "kind", "kind": "org"},
        {"field": "pool.session", "value": 1, "scope": "platform"},  # no decision any more (ADR-5856.md)
    ):
        answer = _put(scene.writer, refused, contract=False)
        expected = 400 if refused["field"] == "pool.session" else 409
        assert answer.status_code == expected, refused
        if expected == 409:
            assert answer.json() == _ignored("/value"), refused
    assert _put(scene.writer, {"field": "vm_size.cpus", "value": 3, "scope": "platform"}, contract=False).json() == {
        "error": "vm_size_invalid",
        "detail": {"pointers": ["/value"], "reason": "cores_not_offered"},
    }  # the form first
    assert not audit_rows(desk, "device.decision")
    # the former runner default passes: a new kind row with it, the seeded values unchanged, a withdrawal
    for allowed, changed in (
        ({"field": "idle.vm_s", "value": 1800, "scope": "kind", "kind": "org"}, True),
        ({"field": "idle.workvm_s", "value": 600, "scope": "platform"}, False),
        ({"field": "guest_operator_root", "value": True, "scope": "kind", "kind": "platform"}, False),
        ({"field": "idle.vm_s", "value": None, "scope": "kind", "kind": "org"}, True),
    ):
        answer = _put(scene.writer, allowed)
        assert (answer.status_code, answer.json()["changed"]) == (200, changed), allowed
    _runner(desk, scene.device.id)
    assert _put(scene.writer, body).status_code == 200
    monkeypatch.setattr(runner_version, "MINIMUM", runner_version.DECISIONS_VERSION)
    assert _put(scene.writer, {"field": "idle.vm_s", "value": 900, "scope": "kind", "kind": "org"}).status_code == 200


def test_both_routes_answer_every_request(world: World, fleet: Fleet) -> None:
    """ADR-1191: every request answered (a few statements, each an index lookup; the runner version comes from the
    device row the route reads anyway); the times are printed and judged by no test (ADR-3753)."""
    desk = _scene(world)
    scene = desk.scene
    grant_operator(desk, fleet, scene.writer)
    decision: list[float] = []
    root: list[float] = []
    size: list[float] = []
    outdated: list[float] = []
    for value in range(600, 2600, 100):  # 20 changes each, every one with its audit row
        started = time.perf_counter()
        response = _put(
            scene.writer, {"field": "idle.vm_s", "value": value, "scope": "device", "device_id": scene.device.id}
        )
        decision.append(time.perf_counter() - started)
        assert response.status_code == 200
        started = time.perf_counter()
        response = _root(scene.admin, scene.draft.id, scene.device.id, value % 200 == 0)
        root.append(time.perf_counter() - started)
        assert response.status_code == 200
        started = time.perf_counter()  # a size leaf reads the device's class (Review 1 of #1966): 3 refused, 4 set
        cores = 3 + value % 200 // 100
        body = {"field": "vm_size.cpus", "value": cores, "scope": "device", "device_id": scene.device.id}
        response = _put(scene.writer, body, contract=cores == 4)
        size.append(time.perf_counter() - started)
        assert response.status_code in (200, 400)
    _runner(desk, scene.device.id, runner_version.DECISIONS_VERSION - 1)
    refused = {"field": "idle.vm_s", "value": 900, "scope": "device", "device_id": scene.device.id}
    for _ in range(20):  # the refusal of an outdated device, 20 per route
        started = time.perf_counter()
        response = _put(scene.writer, refused, contract=False)
        outdated.append(time.perf_counter() - started)
        assert response.status_code == 409
        started = time.perf_counter()
        response = _root(scene.admin, scene.draft.id, scene.device.id, True, contract=False)
        outdated.append(time.perf_counter() - started)
        assert response.status_code == 409
    default = {"field": "idle.vm_s", "value": 900, "scope": "kind", "kind": "org"}
    defaults: list[float] = []
    for _ in range(20):  # a default other than the former runner default (memory only, after the role check)
        started = time.perf_counter()
        response = _put(scene.writer, default, contract=False)
        defaults.append(time.perf_counter() - started)
        assert response.status_code == 409
    for name, found in (
        ("decisions", decision),
        ("operator-root", root),
        ("decisions size", size),
        ("decision_ignored device", outdated),
        ("decision_ignored default", defaults),
    ):
        print(f"timing {name} slowest/median ms {max(found) * 1000:.1f}/{sorted(found)[len(found) // 2] * 1000:.1f}")
