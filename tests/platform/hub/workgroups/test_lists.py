"""U-HUB-scheduler (device lists): `GET /v1/workgroups/{wg}`, `GET /v1/workgroups/{wg}/device-candidates` and
`GET /v1/orgs/{org}/devices` - presence, capacity, `capacity_low`, candidate order and rights (03-api.md sections 4.5,
4.6.1 step 1, 4.6.2; ADR-026; R-3.4)."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.device import runner_version
from agent_hub.errors import HubError
from agent_hub.events import paging
from agent_hub.events.paging import encode_cursor
from agent_hub.scheduler import health
from agent_hub.scheduler.core import LOAD_KEYS as MEASUREMENT_KEYS
from agent_hub.workgroups import read, totals
from tests.platform.hub.conftest import CURRENT_RUNNER_VERSION
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import World, new_id
from tests.platform.hub.tasks.support import CAPACITY, LOAD, Desk

FIGURES = Path(__file__).parents[4] / "contracts/fixtures/api/org-devices.response/valid/capacity-figures.json"
FIGURE_KEYS = ("capacity_low", "capacity_reasons", "memory_use")
LOAD_KEYS = ("score_pct", "cpu_pct", "memory_pct", "fresh")


def load_of(desk: Desk, device: Any, cpu: int = LOAD[0], memory: int = LOAD[1]) -> dict[str, Any]:
    """`load` of a device row for the device's newest measurement (ADR-819 section 9), fresh at the hub's clock; its
    free figure (ADR-2020 D-2020-15) without disk figures: the CPU and memory shares, no figure."""
    found = desk.load(device)
    assert found is not None
    score, measured_at = found
    assert score == max(cpu, memory)
    return {
        "score_pct": score,
        "cpu_pct": cpu,
        "memory_pct": memory,
        "measured_at": format_time(measured_at),
        "fresh": True,
        "free": None,
        "free_binding": None,
        "free_shares": {"cpu": (100 - cpu) / 100, "memory": (100 - memory) / 100, "disk": None},
    }


def capacity(used: int = 0) -> dict[str, int]:
    """What a runner reports: its VM memory budget, the used part and the free RAM."""
    return {
        "vm_memory_budget_mib": 65536,
        "vm_memory_used_mib": used,
        "pool_ready": 0,
        "memory_free_mib": 65536 - used,
    }


UNREPORTED = {key: value for key, value in capacity().items() if key != "memory_free_mib"}
"""The capacity of a runner that reports no free RAM."""


def test_workgroup_lists_devices_and_members(desk: Desk) -> None:
    desk.offline(desk.scene.other_device)
    reported = {**CAPACITY, "memory_free_mib": 57344}
    desk.set_capacity(desk.scene.device, reported)
    desk.set_capacity(desk.scene.other_device, UNREPORTED)
    body = desk.scene.reader.browser.get(f"/v1/workgroups/{desk.wg}").json()
    assert (body["wg_id"], body["org_id"], body["is_default"], body["epoch"]) == (desk.wg, desk.org, False, 1)
    devices = {item["device_id"]: item for item in body["devices"]}
    assert devices[desk.scene.device.id] == {
        "device_id": desk.scene.device.id,
        "kind": "org",
        "online": True,
        "capacity": reported,
        "capacity_low": False,
        "capacity_reasons": [],
        "memory_use": {"used_mib": 8192, "budget_mib": 65536, "share": 0.125, "short": False, "low_below_mib": 6553.6},
        # the device's load score with its two figures (ADR-819); the row has no `cpu_use` any more
        "load": load_of(desk, desk.scene.device),
        "assigned_via": "workgroup",
        "vms": [],
        # the test devices are Mac minis M6 that reported their hardware (`tests/platform/hub/orgs/support.py`)
        "name_hint": "Mac mini M6",
    }
    assert body["placement"] is None
    assert devices[desk.scene.other_device.id]["online"] is False
    assert devices[desk.scene.other_device.id]["capacity_low"] is True
    assert devices[desk.scene.other_device.id]["capacity_reasons"] == ["unreported"]
    members = {item["user_id"]: item["access"] for item in body["members"]}
    assert members == {desk.scene.admin.id: "write", desk.scene.writer.id: "write", desk.scene.reader.id: "read"}
    default = desk.scene.reader.browser.get(f"/v1/workgroups/{desk.scene.draft.default_wg}").json()
    assert (default["is_default"], default["devices"]) == (True, [])


def test_device_lists_carry_the_load_and_the_warning_names_no_cpu(desk: Desk) -> None:
    """ADR-819 sections 3 and 9 (the finding of 2026-12-02 was a load average of 167 % on 36 cores): every device list
    carries the device's load - the score with the CPU and RAM use it was computed from - and the capacity warning
    follows the room alone. A stored capacity that still holds `cpu_load_pct` and `cpu_load_max_pct` of a heartbeat
    before the change gives no figure and no reason `cpu`, and the lists do not serve the two counters."""
    room = {
        "vm_memory_budget_mib": 499712,
        "vm_memory_used_mib": 234496,
        "pool_ready": 0,
        "cpus": 36,
        "memory_free_mib": 265216,
    }
    desk.set_capacity(desk.scene.device, {**room, "cpu_load_pct": 167, "cpu_load_max_pct": 94})
    desk.set_capacity(desk.scene.other_device, room)
    desk.measure(desk.scene.device, 100, 47)
    desk.measure(desk.scene.other_device, 50, 13)
    reader = desk.scene.reader.browser
    for listed in (
        reader.get(f"/v1/workgroups/{desk.wg}").json()["devices"],
        reader.get(f"/v1/orgs/{desk.org}/devices").json()["devices"],
        reader.get(f"/v1/monitoring/overview?org={desk.org}").json()["devices"],
    ):
        found = {item["device_id"]: item for item in listed}
        mine = found[desk.scene.device.id]
        assert (mine["capacity"], mine["capacity_low"], mine["capacity_reasons"]) == (room, False, [])
        assert mine["load"] == load_of(desk, desk.scene.device, 100, 47)
        other = found[desk.scene.other_device.id]
        assert (other["capacity"], other["capacity_low"], other["capacity_reasons"]) == (room, False, [])
        assert other["load"] == load_of(desk, desk.scene.other_device, 50, 13)
        assert "cpu_use" not in mine
        assert "cpu_use" not in other


def test_every_device_list_serves_the_figures_of_the_shared_fixture(desk: Desk) -> None:
    """M6 (`contracts/fixtures/api/org-devices.response/valid/capacity-figures.json`, which the web client renders and
    the agent tool prints as well): for the capacity and the load measurement a device reports, every device list
    serves exactly the fixture's reasons, memory use and load - the scheduler's own rule
    (`Capacity.fields`, `agent_hub.scheduler.load.load_json`)."""
    figures = json.loads(FIGURES.read_text())["devices"]
    reader = desk.scene.reader.browser
    keys = ("capacity", *FIGURE_KEYS)
    assert [row["load"] is None for row in figures].count(True) == 1  # one device that never reported a measurement
    for row in figures:
        desk.set_capacity(desk.scene.device, row["capacity"])
        if row["load"] is None:
            desk.execute(
                "UPDATE hub.device SET load_score = NULL, load_measured_at = NULL WHERE id = %s", desk.scene.device.id
            )
        else:
            desk.measure(desk.scene.device, row["load"]["cpu_pct"], row["load"]["memory_pct"])
        for name, listed in (
            ("workgroup", reader.get(f"/v1/workgroups/{desk.wg}").json()["devices"]),
            ("org", reader.get(f"/v1/orgs/{desk.org}/devices").json()["devices"]),
            ("monitoring", reader.get(f"/v1/monitoring/overview?org={desk.org}").json()["devices"]),
        ):
            served = {item["device_id"]: item for item in listed}[desk.scene.device.id]
            assert {key: served[key] for key in keys} == {key: row[key] for key in keys}, (name, row["device_id"])
            if row["load"] is None:
                assert served["load"] is None, (name, row["device_id"])
            else:
                expected = {key: row["load"][key] for key in LOAD_KEYS}
                assert {key: served["load"][key] for key in LOAD_KEYS} == expected, (name, row["device_id"])


def test_device_lists_carry_the_proposed_hardware_name(desk: Desk) -> None:
    """`name_hint` (`agent_hub.device.name_hint`) in every list that names a device to the web; absent without one."""
    desk.execute("UPDATE hub.device SET name_hint = %s WHERE id = %s", "Mac Studio M5 Ultra", desk.scene.device.id)
    # the test devices reported their hardware (ADR-1085 D15): the other one has none here
    desk.execute("UPDATE hub.device SET name_hint = NULL WHERE id = %s", desk.scene.other_device.id)
    reader = desk.scene.reader.browser
    lists = {
        "workgroup": reader.get(f"/v1/workgroups/{desk.wg}").json()["devices"],
        "org": reader.get(f"/v1/orgs/{desk.org}/devices").json()["devices"],
        "monitoring": reader.get(f"/v1/monitoring/overview?org={desk.org}").json()["devices"],
    }
    for name, devices in lists.items():
        found = {item["device_id"]: item for item in devices}
        assert found[desk.scene.device.id]["name_hint"] == "Mac Studio M5 Ultra", name
        assert "name_hint" not in found[desk.scene.other_device.id], name


def test_the_org_device_list_names_the_host_name_of_a_platform_device(world: World, fleet: Fleet) -> None:
    """ADR-3033: `host_name` beside `name_hint` for a platform device that reported one, absent while none is known;
    an organization's own device never carries one (the hub never stores it)."""
    draft = world.private_org()
    desk = Desk.build(world)
    named, seq = platform_ready(fleet, desk)
    unnamed, other_seq = platform_ready(fleet, desk)
    for device, platform_seq in ((named, seq), (unnamed, other_seq)):
        draft.add("device_assign", draft.founder, device=device.id, wg=draft.default_wg, platform_seq=platform_seq)
        response = draft.post(draft.founder, draft.wraps(draft.founder, "wg", draft.default_wg, 1, [device]))
        assert response.status_code == 200, response.text
    # an enrolment names no hardware: the device reported it on its connection
    named_row = "UPDATE hub.device SET host_name = 'runner-07', name_hint = 'Mac mini M6' WHERE id = %s"
    desk.execute(named_row, named.id)
    listed = draft.founder.browser.get(f"/v1/orgs/{draft.id}/devices").json()["devices"]
    found = {item["device_id"]: item for item in listed}
    assert (found[named.id]["host_name"], found[named.id]["name_hint"]) == ("runner-07", "Mac mini M6")
    assert "host_name" not in found[unnamed.id]
    own = desk.scene.reader.browser.get(f"/v1/orgs/{desk.org}/devices").json()["devices"]
    assert own
    assert all(item["kind"] == "org" and "host_name" not in item for item in own)
    assert read.host_name_json(None) == {}


def test_workgroup_rights(desk: Desk) -> None:
    for path in (f"/v1/workgroups/{desk.wg}", f"/v1/workgroups/{new_id()}", "/v1/workgroups/nope"):
        response = desk.scene.stranger.browser.get(path)
        assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    response = desk.scene.reader.browser.get(f"/v1/workgroups/{desk.wg}/device-candidates")
    assert response.status_code == 404
    response = desk.scene.stranger.browser.get(f"/v1/orgs/{desk.org}/devices")
    assert response.status_code == 404


def platform_ready(fleet: Fleet, desk: Desk, *, online: bool = True, used: int = 0) -> Any:
    device, seq = fleet.platform_device()
    desk.set_capacity(device, capacity(used))
    if online:
        desk.online(device, capacity(used))
    return device, seq


def test_candidates_are_ordered_by_availability(world: World, fleet: Fleet) -> None:
    draft = world.private_org()
    desk = Desk.build(world)
    # the free RAM orders them
    low = platform_ready(fleet, desk, used=60000)
    empty = platform_ready(fleet, desk)
    more_memory = platform_ready(fleet, desk, used=1000)
    less_memory = platform_ready(fleet, desk, used=2000)
    offline = platform_ready(fleet, desk, online=False, used=1000)
    # its connection ended within the online window of its last heartbeat: offline, the stored time stays
    ended = platform_ready(fleet, desk)
    desk.offline(ended[0])
    pending = fleet.platform_device()[0]
    desk.execute("UPDATE hub.device SET certified_seq = NULL WHERE id = %s", pending.id)
    founder = draft.founder.browser
    body = founder.get(f"/v1/workgroups/{draft.default_wg}/device-candidates").json()
    assert [item["device_id"] for item in body["candidates"]] == [
        empty[0].id,
        more_memory[0].id,
        less_memory[0].id,
        low[0].id,
        ended[0].id,
        offline[0].id,
    ]
    first = body["candidates"][0]
    assert first["platform_seq"] == empty[1]
    assert first["pub"] == empty[0].pub
    assert (first["online"], first["capacity_low"], first["capacity_reasons"]) == (True, False, [])
    assert (body["candidates"][3]["capacity_low"], body["candidates"][3]["capacity_reasons"]) == (True, ["memory"])
    assert body["candidates"][4]["online"] is False


def test_candidates_are_ordered_by_the_free_figure_while_every_online_one_has_it(world: World, fleet: Fleet) -> None:
    """The free figure holds the CPU, the RAM and the disk (ADR-2020 D-2020-15): it orders the online candidates before
    their free RAM; while one online device has none the free RAM orders them all, as the placement does."""
    draft = world.private_org()
    desk = Desk.build(world)
    roomy = platform_ready(fleet, desk)[0].id
    freer = platform_ready(fleet, desk, used=30000)[0].id
    away = platform_ready(fleet, desk, online=False)[0].id  # without a figure, and offline: it changes no order
    url = f"/v1/workgroups/{draft.default_wg}/device-candidates"

    def listed() -> list[str]:
        return [item["device_id"] for item in draft.founder.browser.get(url).json()["candidates"]]

    desk.execute("UPDATE hub.device SET free_milli = 100, free_binding = 'cpu' WHERE id = %s", roomy)
    assert listed() == [roomy, freer, away]
    desk.execute("UPDATE hub.device SET free_milli = 500, free_binding = 'memory' WHERE id = %s", freer)
    assert listed() == [freer, roomy, away]


def test_a_candidate_whose_connection_ended_is_offline(world: World, fleet: Fleet) -> None:
    """The hub keeps the presence row of an ended connection (`agent_hub.stream.presence`): its heartbeat is still
    within the online window, yet the candidate is offline and comes after an online one with less free RAM."""
    draft = world.private_org()
    desk = Desk.build(world)
    ended = platform_ready(fleet, desk)
    online = platform_ready(fleet, desk, used=50000)
    desk.offline(ended[0])
    body = draft.founder.browser.get(f"/v1/workgroups/{draft.default_wg}/device-candidates").json()
    found = {item["device_id"]: item for item in body["candidates"]}
    assert (found[ended[0].id]["online"], found[online[0].id]["online"]) == (False, True)
    assert [item["device_id"] for item in body["candidates"]].index(online[0].id) < [
        item["device_id"] for item in body["candidates"]
    ].index(ended[0].id)


REPORTED = json.loads(
    (Path(__file__).resolve().parents[4] / "contracts/fixtures/ws/device/heartbeat/valid/memory-queue.json").read_text()
)["capacity"]
M6 = {key: value for key, value in REPORTED.items() if key not in MEASUREMENT_KEYS}
"""The M6's capacity as its runner reports it (CAPACITY-STATE) and the hub stores it: RAM really free, two VMs waiting
in its queue. The load measurement of that heartbeat is no part of the stored capacity (ADR-819 section 3)."""


def test_candidates_name_what_is_short(world: World, fleet: Fleet) -> None:
    """CAPACITY-STATE: a platform candidate carries the hub's reasons next to `capacity_low`, as every device list."""
    draft = world.private_org()
    desk = Desk.build(world)
    device, _seq = fleet.platform_device()
    desk.online(device, M6)
    body = draft.founder.browser.get(f"/v1/workgroups/{draft.default_wg}/device-candidates").json()
    found = next(item for item in body["candidates"] if item["device_id"] == device.id)
    assert (found["capacity_low"], found["capacity_reasons"], found["capacity"]) == (True, ["queued"], M6)


def test_assigned_devices_and_orgs_without_platform_access_have_no_candidates(world: World, fleet: Fleet) -> None:
    draft = world.private_org()
    desk = Desk.build(world)
    device, seq = platform_ready(fleet, desk)
    draft.add("device_assign", draft.founder, device=device.id, wg=draft.default_wg, platform_seq=seq)
    response = draft.post(draft.founder, draft.wraps(draft.founder, "wg", draft.default_wg, 1, [device]))
    assert response.status_code == 200, response.text
    assert draft.founder.browser.get(f"/v1/workgroups/{draft.default_wg}/device-candidates").json() == {
        "candidates": []
    }
    # public orgs (no platform access) never see platform candidates
    body = desk.scene.admin.browser.get(f"/v1/workgroups/{desk.wg}/device-candidates").json()
    assert body == {"candidates": []}


def test_org_devices(world: World, fleet: Fleet) -> None:
    draft = world.private_org()
    desk = Desk.build(world)
    device, seq = platform_ready(fleet, desk)
    draft.add("device_assign", draft.founder, device=device.id, wg=draft.default_wg, platform_seq=seq)
    assert draft.post(draft.founder, draft.wraps(draft.founder, "wg", draft.default_wg, 1, [device])).status_code == 200
    seen = desk.hub.clock() - timedelta(seconds=40)
    desk.online(device, UNREPORTED, seen=seen, load=None)  # that last heartbeat carried no load measurement
    body = draft.founder.browser.get(f"/v1/orgs/{draft.id}/devices").json()
    assert body == {
        "devices": [
            {
                "device_id": device.id,
                "kind": "platform",
                "state": "active",
                "online": False,
                "last_seen_at": seen.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                "agent_version": "0.1.0",
                "capacity": UNREPORTED,
                "capacity_low": True,
                # an older runner without its free memory: reported as exactly that (contracts/changes/VM-SLOTS.md)
                "capacity_reasons": ["unreported"],
                "memory_use": {"used_mib": 0, "budget_mib": 65536, "share": 0, "short": False, "low_below_mib": 6553.6},
                # the newest measurement the hub stored, of an earlier heartbeat (ADR-819 section 3)
                "load": load_of(desk, device),
                "assigned_wgs": [draft.default_wg],
                "assigned_org": False,
                "vms": [],
                # ADR-471: whom the platform device serves and how much runs on it (counts only)
                "serves": {"orgs": 1, "joined_by_itself": False, "sessions": 0, "vms": 0},
                # ADR-1006: no platform operator retired it
                "retired": None,
                # KONZEPT E-89 (#1299): the runner the test device reported, this release's, meets the minimum
                "runner_version": {
                    "state": "ok",
                    "running": CURRENT_RUNNER_VERSION,
                    "expected": runner_version.MINIMUM,
                },
                # rule E-78 point 6 (task 01a29cae): no start failed there, it is not taken out of the placement
                "start_failures": {
                    "count": 0,
                    "failing": False,
                    "threshold": health.FAILING_THRESHOLD,
                    "window_seconds": health.START_WINDOW_SECONDS,
                },
                # task 01a2cba7: no operation waits for its start
                "operations_waiting": {"count": 0, "oldest_seconds": None, "limit_seconds": 120},
            }
        ]
    }
    scene_devices = desk.scene.admin.browser.get(f"/v1/orgs/{desk.org}/devices").json()["devices"]
    found = {item["device_id"]: item for item in scene_devices}
    assert set(found) == {desk.scene.device.id, desk.scene.other_device.id}
    assert found[desk.scene.device.id]["last_seen_at"] is None
    assert found[desk.scene.device.id]["assigned_wgs"] == [desk.wg]
    assert desk.scene.reader.browser.get(f"/v1/orgs/{desk.org}/devices").status_code == 200


def test_org_devices_page_and_are_capped(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-086 section 2 (KOR-35): `before`/`limit` page in the order `enrolled_at DESC, id DESC`; without them at
    most `DEVICES_MAX` devices (`truncated: true` when cut)."""
    admin = desk.scene.admin.browser
    url = f"/v1/orgs/{desk.org}/devices"
    whole = admin.get(url).json()
    order = [item["device_id"] for item in whole["devices"]]
    assert (len(order), set(whole)) == (2, {"devices"})
    first = admin.get(url, params={"limit": "1"}).json()
    assert [item["device_id"] for item in first["devices"]] == order[:1]
    rest = admin.get(url, params={"limit": "1", "before": first["next_before"]}).json()
    assert ([item["device_id"] for item in rest["devices"]], rest["next_before"]) == (order[1:], None)
    monkeypatch.setattr(read, "DEVICES_MAX", 1)
    capped = admin.get(url).json()
    assert ([item["device_id"] for item in capped["devices"]], capped["truncated"]) == (order[:1], True)
    foreign = encode_cursor(desk.hub.clock(), "not-a-uuid")
    response = admin.get(url, params={"before": foreign}, extensions={"contract": False})
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")


def _retire(desk: Desk, device: str) -> None:
    """The device as a platform operator's retirement leaves it (ADR-1006); its org membership stays."""
    desk.execute(
        "UPDATE hub.device SET state = 'removed', retired_at = %s, retired_by = %s, retire_reason = 'broken'"
        " WHERE id = %s",
        desk.hub.clock(),
        desk.scene.admin.id,
        device,
    )


def test_every_page_of_org_devices_names_the_total(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """LISTS-ORG-DEVICES: the same `total` on every page, also on an empty one, never on the answer without a page; the
    hub counts at most one device more than `DEVICES_TOTAL_MAX`."""
    admin = desk.scene.admin.browser
    url = f"/v1/orgs/{desk.org}/devices"
    totals.count(desk.hub.pool)
    assert "total" not in admin.get(url).json()
    first = admin.get(url, params={"limit": "1"}).json()
    rest = admin.get(url, params={"limit": "1", "before": first["next_before"]}).json()
    assert (first["total"], rest["total"], rest["next_before"]) == (2, 2, None)
    past = encode_cursor(desk.hub.clock() - timedelta(days=3650), new_id())
    assert admin.get(url, params={"before": past}).json() == {"devices": [], "next_before": None, "total": 2}
    monkeypatch.setattr(read, "DEVICES_TOTAL_MAX", 1)
    assert admin.get(url, params={"limit": "1"}).json()["total"] == 2
    monkeypatch.setattr(read, "DEVICES_TOTAL_MAX", 0)
    bounded = admin.get(url, params={"limit": "2"}).json()
    assert (len(bounded["devices"]), bounded["total"]) == (2, 1)


def test_org_devices_with_and_without_the_retired_ones(desk: Desk) -> None:
    """LISTS-ORG-DEVICES: `retired` filters the rows and the total alike; any other value is refused."""
    admin = desk.scene.admin.browser
    url = f"/v1/orgs/{desk.org}/devices"
    kept, gone = desk.scene.device.id, desk.scene.other_device.id

    def found(**params: str) -> tuple[set[str], int | None]:
        totals.count(desk.hub.pool)
        body = admin.get(url, params=params).json()
        return {item["device_id"] for item in body["devices"]}, body.get("total")

    assert found(retired="only", limit="10") == (set(), 0)
    _retire(desk, gone)
    assert found(retired="none", limit="10") == ({kept}, 1)
    assert found(retired="only", limit="10") == ({gone}, 1)
    assert found(limit="10") == ({kept, gone}, 2)
    assert (found(retired="none"), found(retired="only")) == (({kept}, None), ({gone}, None))
    for bad in ("all", ""):
        refused = admin.get(url, params={"retired": bad}, extensions={"contract": False})
        assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")
        assert refused.json()["detail"] == {"pointers": ["/retired"]}


def test_org_devices_of_a_kind_and_one_device_alone(world: World, fleet: Fleet) -> None:
    """LISTS-REST: `kind` and `device` filter before the total is counted and the page is cut, so a retired platform
    device is in no number of the organization's own ones."""
    draft = world.private_org()
    desk = Desk.build(world)
    rented, seq = platform_ready(fleet, desk)
    draft.add("device_assign", draft.founder, device=rented.id, wg=draft.default_wg, platform_seq=seq)
    assert draft.post(draft.founder, draft.wraps(draft.founder, "wg", draft.default_wg, 1, [rented])).status_code == 200
    browser = draft.founder.browser
    url = f"/v1/orgs/{draft.id}/devices"

    def found(**params: str) -> tuple[list[str], int | None]:
        totals.count(desk.hub.pool)
        body = browser.get(url, params=params).json()
        return [item["device_id"] for item in body["devices"]], body.get("total")

    assert found(limit="10") == ([rented.id], 1)
    assert found(kind="platform", limit="10") == ([rented.id], 1)
    assert found(kind="org", limit="10") == ([], 0)
    assert found(device=rented.id, limit="1") == ([rented.id], 1)
    assert found(device=desk.scene.device.id, limit="1") == ([], 0)  # a device of another organization
    for name, bad in (("kind", "mine"), ("kind", ""), ("device", "x"), ("device", "")):
        refused = browser.get(url, params={name: bad}, extensions={"contract": False})
        assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")
        assert refused.json()["detail"] == {"pointers": [f"/{name}"]}


@pytest.mark.parametrize(
    ("params", "pointer"),
    [
        ({"before": ""}, "/before"),
        ({"before": "x"}, "/before"),
        pytest.param({"before": b64u_encode(b"[" * 12000)}, "/before", id="nested deeper than the JSON reader goes"),
        pytest.param({"before": "A" * 257}, "/before", id="longer than the contract admits"),
        ({"limit": ""}, None),
        ({"limit": "0"}, None),
        ({"limit": "201"}, None),
        pytest.param({"limit": "1" * 4301}, "/limit", id="more digits than Python converts"),
    ],
)
def test_a_malformed_page_of_a_device_list_is_refused(desk: Desk, params: dict[str, str], pointer: str | None) -> None:
    for url in (f"/v1/orgs/{desk.org}/devices", f"/v1/workgroups/{desk.wg}/device-candidates"):
        refused = desk.scene.admin.browser.get(url, params=params, extensions={"contract": False})
        assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")
        if pointer is not None:
            assert refused.json()["detail"] == {"pointers": [pointer]}


def test_a_cursor_is_bounded_before_it_is_decoded(monkeypatch: pytest.MonkeyPatch) -> None:
    """A cursor over the bound never reaches the decoder, one of the bound does; JSON nested deeper than the parser
    reads (a `RecursionError`, reached here only without the length bound) is refused as well."""
    deep = b64u_encode(b"[" * 12000)

    def undecodable(*_args: Any) -> Any:
        raise AssertionError("decoded")

    with monkeypatch.context() as patched:
        patched.setattr(paging, "decode_cursor", undecodable)
        with pytest.raises(HubError) as refused:
            read.device_window("A" * (read.CURSOR_MAX + 1), None)
        assert refused.value.detail == {"pointers": ["/before"]}
        with pytest.raises(AssertionError, match="decoded"):
            read.device_window("A" * read.CURSOR_MAX, None)
    monkeypatch.setattr(read, "CURSOR_MAX", len(deep))
    with pytest.raises(HubError) as refused:
        read.device_window(deep, None)
    assert refused.value.detail == {"pointers": ["/before"]}


def test_org_devices_name_the_live_vms_of_readable_workgroups(desk: Desk) -> None:
    """`vms` of a page's device: live VMs of the workgroups the caller reads, none that is deleted, none of a workgroup
    the caller does not read; a page without the device names none of them."""
    device, other = desk.scene.device.id, desk.scene.other_device.id
    unread = new_id()
    vms = (("vm-0000000b", desk.wg, "running"), ("vm-0000000a", desk.wg, "running"))
    for vm, wg, state in (*vms, ("vm-0000000c", desk.wg, "deleted"), ("vm-0000000d", unread, "running")):
        desk.execute(
            "INSERT INTO hub.vm (id, device_id, wg_id, state, golden_version, cpus, memory_mib, disk_gib, created_at,"
            " state_at) VALUES (%s, %s, %s, %s, 'golden-1', 4, 8192, 20, %s, %s)",
            vm,
            device,
            wg,
            state,
            desk.hub.clock(),
            desk.hub.clock(),
        )
    pages: dict[str, Any] = {}
    before: dict[str, str] = {}
    for _ in range(2):
        body = desk.scene.reader.browser.get(f"/v1/orgs/{desk.org}/devices", params={"limit": "1", **before}).json()
        pages[body["devices"][0]["device_id"]] = body["devices"][0]["vms"]
        before = {"before": body["next_before"]}
    stand = {
        "golden_version": "golden-1",
        "outdated": False,
        "sessions": {},
        "stopped_at": None,
        "disk_used_bytes": None,
        "holds": [],
    }
    assert pages == {
        device: [
            {"vm_id": vm, "wg_id": desk.wg, "state": "running", "sessions": 0, "stand": stand}
            for vm in ("vm-0000000a", "vm-0000000b")
        ],
        other: [],
    }


def test_candidates_page_in_enrolment_order_and_are_capped(
    world: World, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    draft = world.private_org()
    desk = Desk.build(world)
    devices = [platform_ready(fleet, desk, used=used)[0].id for used in (3000, 1000, 2000)]
    founder = draft.founder.browser
    url = f"/v1/workgroups/{draft.default_wg}/device-candidates"
    ranked = [item["device_id"] for item in founder.get(url).json()["candidates"]]
    assert ranked == [devices[1], devices[2], devices[0]]
    with desk.hub.pool.connection() as connection:
        rows = connection.execute(
            "SELECT id::text FROM hub.device WHERE id = ANY(%s::uuid[]) ORDER BY enrolled_at DESC, id DESC", (devices,)
        ).fetchall()
    enrolled = [row[0] for row in rows]
    first = founder.get(url, params={"limit": "2"}).json()
    assert [item["device_id"] for item in first["candidates"]] == enrolled[:2]
    rest = founder.get(url, params={"before": first["next_before"]}).json()
    assert ([item["device_id"] for item in rest["candidates"]], rest["next_before"]) == (enrolled[2:], None)
    monkeypatch.setattr(read, "DEVICES_MAX", 2)
    capped = founder.get(url).json()
    assert capped["truncated"] is True
    assert sorted(item["device_id"] for item in capped["candidates"]) == sorted(enrolled[:2])


def test_every_page_of_the_candidates_names_the_total(
    world: World, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LISTS-ORG-DEVICES: as for the devices of an organization, the same `total` on every page, never on the answer
    without a page, and at most one device more than `DEVICES_TOTAL_MAX` counted."""
    draft = world.private_org()
    desk = Desk.build(world)
    for _ in range(3):
        platform_ready(fleet, desk)
    founder = draft.founder.browser
    url = f"/v1/workgroups/{draft.default_wg}/device-candidates"
    totals.count(desk.hub.pool)
    assert "total" not in founder.get(url).json()
    first = founder.get(url, params={"limit": "2"}).json()
    rest = founder.get(url, params={"limit": "2", "before": first["next_before"]}).json()
    assert (first["total"], rest["total"], len(rest["candidates"]), rest["next_before"]) == (3, 3, 1, None)
    past = encode_cursor(desk.hub.clock() - timedelta(days=3650), new_id())
    assert founder.get(url, params={"before": past}).json() == {"candidates": [], "next_before": None, "total": 3}
    # an organization without platform access has none
    none = desk.scene.admin.browser.get(f"/v1/workgroups/{desk.wg}/device-candidates", params={"limit": "2"}).json()
    assert none == {"candidates": [], "next_before": None, "total": 0}
    monkeypatch.setattr(read, "DEVICES_TOTAL_MAX", 1)
    assert founder.get(url, params={"limit": "1"}).json()["total"] == 2


def test_candidates_are_searched_by_their_id(world: World, fleet: Fleet) -> None:
    """LISTS-ORG-DEVICES: `search` keeps the devices whose ID holds the text anywhere, capital and small letters alike
    and never as a pattern, and the total counts them alone; an empty or too long text and a NUL are refused."""
    draft = world.private_org()
    desk = Desk.build(world)
    ids = [platform_ready(fleet, desk)[0].id for _ in range(3)]
    founder = draft.founder.browser
    url = f"/v1/workgroups/{draft.default_wg}/device-candidates"

    def found(search: str, **params: str) -> tuple[list[str], int | None]:
        body = founder.get(url, params={"search": search, **params}).json()
        return sorted(item["device_id"] for item in body["candidates"]), body.get("total")

    assert found(ids[0], limit="10") == ([ids[0]], 1)
    assert found(ids[1][-12:].upper(), limit="10") == ([ids[1]], 1)
    assert found("-", limit="10") == (sorted(ids), 3)
    assert len(found("-", limit="1")[0]) == 1
    assert found("-", limit="1")[1] == 3
    for nothing in ("%", "_", "mac mini"):
        assert found(nothing, limit="10") == ([], 0)
    assert found(ids[2]) == ([ids[2]], None)
    for bad in ("", "0" * (read.SEARCH_MAX + 1), "a\0b"):
        refused = founder.get(url, params={"search": bad}, extensions={"contract": False})
        assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")
        assert refused.json()["detail"] == {"pointers": ["/search"]}
