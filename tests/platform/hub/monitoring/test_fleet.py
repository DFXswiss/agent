"""U-HUB-fleet: the platform overview of every device and VM for platform admins (`GET /v1/platform/fleet`, 03-api.md
section 4.11, 08-monitoring.md section 6.2): only holders of the platform role `operator` or `inviter` read it (the
switch `open_platform_invites` grants nothing), every read is in the audit, it lists the devices of every org with
presence, version, capacity and the newest sample, their workgroup, pool, work, stopped and broken VMs with size,
org, workgroup and sessions, and the orgs they name - IDs and operational values only, never a name or a task."""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import threading
import time
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.device.features import CENTRAL_HOST, LOG_POLICY
from agent_hub.errors import HubError
from agent_hub.health import restarts
from agent_hub.monitoring.read import STALE_SECONDS
from agent_hub.platform import fleet, routes
from agent_hub.scheduler.core import LOAD_KEYS
from agent_hub.scheduler.load import OCCUPYING
from tests.platform.hub.fleet_beat import built
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_stream import MEMORY
from tests.platform.hub.orgs.support import Actor

FIGURES = Path(__file__).parents[4] / "contracts/fixtures/api/platform-fleet.response/valid/figures.json"

WVM = "wvm-0a1b2c3d"
STOPPED_WVM = "wvm-11111111"
OTHER_WVM = "wvm-22222222"
OLD_WVM = "wvm-33333333"


def policy_ready(watch: Watch) -> None:
    """Every device announced `log.policy`: the hub refuses `role_grant operator` and switches before (ADR-079)."""
    watch.desk.execute("UPDATE hub.device SET features = array_append(features, %s)", LOG_POLICY)


def grant(watch: Watch, user: Actor, role: str) -> None:
    policy_ready(watch)
    watch.fleet.platform.ensure_root()
    watch.fleet.platform.post({"type": "role_grant", "subject": user.id, "role": role})


def admin(watch: Watch, role: str = "operator") -> Actor:
    user = watch.world.user()
    grant(watch, user, role)
    return user


def read(user: Actor, **kwargs: Any) -> dict[str, Any]:
    """The answer after the next build of the fleet's beat (`fleet_beat.built`): it holds what the test committed."""
    built()
    return at_once(user, **kwargs)


def at_once(user: Actor, **kwargs: Any) -> dict[str, Any]:
    """The answer the hub serves now, without waiting for a build."""
    response = user.browser.get("/v1/platform/fleet", **kwargs)
    assert response.status_code == 200, response.text
    return dict(response.json())


def refused(user: Actor) -> None:
    response = user.browser.get("/v1/platform/fleet")
    assert (response.status_code, response.json()["error"]) == (403, "forbidden")


def test_only_platform_admins_read_the_fleet(watch: Watch) -> None:
    refused(watch.admin)  # an org admin is no platform admin
    assert watch.hub.anon.get("/v1/platform/fleet").status_code == 401
    policy_ready(watch)
    watch.fleet.platform.ensure_root()
    watch.fleet.platform.post({"type": "platform_policy", "name": "open_platform_invites", "on": True})
    refused(watch.member)  # the switch lets everybody invite, but grants no admin right
    operator = admin(watch, "operator")
    inviter = admin(watch, "inviter")
    assert read(operator)["devices"]
    assert read(inviter)["devices"]
    watch.fleet.platform.post({"type": "role_revoke", "subject": operator.id, "role": "operator"})
    refused(operator)
    watch.hub.flush_read_log()
    with watch.hub.pool.connection() as connection:
        rows = connection.execute(
            "SELECT actor_id, result FROM hub.audit WHERE action = 'read.platform.fleet' ORDER BY seq"
        ).fetchall()
    assert {str(row[0]) for row in rows} >= {operator.id, inviter.id}


def test_the_fleet_names_the_hubs_own_starts(watch: Watch) -> None:
    """contracts/changes/FLEET-HUB-STARTS.md: `hub_starts` is what `agent_hub.health.restarts.STATE` serves at the hub
    clock, counted from memory; null until the process recorded its start."""
    reader = admin(watch)
    now = watch.hub.clock()
    try:
        restarts.STATE.reset()
        restarts.STATE.starts = ((now - timedelta(minutes=5), False), (now - timedelta(hours=3), True))
        restarts.STATE.events = {"max": 4, "oom": 2, "oom_kill": 1}
        restarts.STATE.started = True
        expected = restarts.STATE.served(now)
        assert expected == {
            "last_start": format_time(now - timedelta(minutes=5)),
            "starts_1h": 1,
            "starts_24h": 2,
            "unclean_24h": 1,
            "oom_kill": 1,
        }
        assert read(reader)["hub_starts"] == expected
        restarts.STATE.reset()
        assert read(reader)["hub_starts"] is None
    finally:
        restarts.STATE.reset()


def scene(watch: Watch) -> dict[str, str]:
    """VMs of every kind on both devices, their samples and a removed device; the IDs by name."""
    default = watch.mine.default_wg
    found = {
        "agent": watch.vm(watch.own, default),
        "pool": watch.vm(watch.shared, None, "pool"),
        "stopped": watch.vm(watch.own, watch.hidden, "stopped"),
        "broken": watch.vm(watch.own, default, "stopped"),
        "foreign": watch.vm(watch.shared, watch.other.default_wg),
        "gone": watch.vm(watch.own, default, "deleted"),
        "session": watch.session(watch.own, default)[1],
        "other_session": watch.session(watch.shared, watch.other.default_wg, watch.other)[1],
        "removed": watch.world.device().id,
    }
    watch.desk.execute("UPDATE hub.session SET vm_id = %s WHERE id = %s", found["agent"], found["session"])
    watch.sample("device", watch.own.id, watch.own, cpu_ratio=3.0, mem_used_bytes=6 * 2**30)
    watch.sample("device", watch.shared.id, watch.shared, age=600)
    watch.sample("vm", found["agent"], watch.own, mem_used_bytes=8_200_000_000, mem_limit_bytes=8 * 2**30)
    watch.sample("vm", found["broken"], watch.own, state="broken", cpu_ratio=None)
    watch.sample("vm", found["stopped"], watch.own, state="stopped", cpu_ratio=None)
    session = found["session"]
    watch.sample("workvm", WVM, watch.own, session=session, cpus=4, mem_limit_bytes=8 * 2**30)
    watch.sample("workvm", STOPPED_WVM, watch.own, session=session, state="stopped", cpus=2, uptime_seconds=None)
    watch.sample("workvm", OTHER_WVM, watch.shared, session=found["other_session"])
    watch.sample("workvm", OLD_WVM, watch.own, age=16 * 60, session=session)  # torn down long ago
    watch.desk.execute("UPDATE hub.device SET state = 'removed' WHERE id = %s", found["removed"])
    return found


def test_every_device_of_the_platform(watch: Watch) -> None:
    reader = admin(watch)
    ids = scene(watch)
    # the fixture enrols the org device under a random org; here it is the org it serves
    watch.desk.execute("UPDATE hub.device SET owner_org = %s WHERE id = %s", watch.mine.id, watch.own.id)
    found = read(reader)
    devices = {item["device_id"]: item for item in found["devices"]}
    assert ids["removed"] not in devices
    own, shared = devices[watch.own.id], devices[watch.shared.id]
    assert (own["kind"], own["org_ids"], own["owner_org"]) == ("org", [watch.mine.id], watch.mine.id)
    assert own["owner_org"] in {item["org_id"] for item in found["orgs"]}  # the org it enrolled in is named
    assert (own["online"], own["latest"]["cpu_ratio"], own["stale"]) == (True, 3.0, False)
    assert own["agent_version"]
    assert own["last_seen_at"] is not None
    assert isinstance(own["capacity_low"], bool)
    assert (shared["kind"], shared["owner_org"], shared["stale"]) == ("platform", None, True)
    assert shared["org_ids"] == sorted([watch.mine.id, watch.other.id])
    orgs = {item["org_id"]: item for item in found["orgs"]}
    assert orgs[watch.mine.id] == {"org_id": watch.mine.id, "private": True, "owner_id": watch.admin.id}
    assert orgs[watch.other.id]["owner_id"] == watch.other.founder.id
    assert "devices_truncated" not in found
    assert "vms_truncated" not in found


REPORTED = json.loads(
    (Path(__file__).resolve().parents[4] / "contracts/fixtures/ws/device/heartbeat/valid/memory-queue.json").read_text()
)["capacity"]
M6 = {key: value for key, value in REPORTED.items() if key not in LOAD_KEYS}
"""The M6's capacity as its runner reports it (CAPACITY-STATE) and the hub stores it: RAM really free, two VMs waiting
in its queue. The load measurement of that heartbeat is no part of the stored capacity (ADR-819 section 3)."""


def test_the_fleet_names_what_is_short(watch: Watch) -> None:
    """CAPACITY-STATE: the fleet carries the hub's reasons next to `capacity_low`, as every device list does."""
    reader = admin(watch)
    watch.desk.set_capacity(watch.own, M6)
    watch.desk.set_capacity(watch.shared, {**M6, "memory_queued_mib": 0, "vms_queued": 0})
    devices = {item["device_id"]: item for item in read(reader)["devices"]}
    own, shared = devices[watch.own.id], devices[watch.shared.id]
    assert (own["capacity_low"], own["capacity_reasons"], own["capacity"]) == (True, ["queued"], M6)
    assert (shared["capacity_low"], shared["capacity_reasons"]) == (False, [])


def test_every_vm_of_every_device(watch: Watch) -> None:
    reader = admin(watch)
    ids = scene(watch)
    default, session = watch.mine.default_wg, ids["session"]
    agent, pool, stopped, broken = ids["agent"], ids["pool"], ids["stopped"], ids["broken"]
    found = read(reader)
    vms = {item["vm_id"]: item for item in found["vms"]}
    assert ids["gone"] not in vms
    assert OLD_WVM not in vms
    assert vms[agent] | {"latest": None} == {
        "vm_id": agent,
        "device_id": watch.own.id,
        "kind": "agent",
        "state": "running",
        "broken": False,
        "size": {"cpus": 4, "memory_bytes": 8192 * 2**20, "disk_bytes": 20 * 2**30},
        "org_id": watch.mine.id,
        "wg_id": default,
        "sessions": 1,
        "session_id": None,
        "latest": None,
        "stale": False,
        # the footprint as a share of the VM's configured RAM (8 GiB)
        "memory_share": 8_200_000_000 / (8 * 2**30),
        "group": "agent",
        "task_id": None,
        "assignment": None,
    }
    assert vms[agent]["latest"]["mem_used_bytes"] == 8_200_000_000
    assert vms[pool]["memory_share"] is None  # no sample: no share
    assert (vms[pool]["kind"], vms[pool]["org_id"], vms[pool]["wg_id"], vms[pool]["sessions"]) == (
        "pool",
        None,
        None,
        0,
    )
    assert vms[pool]["latest"] is None
    assert vms[pool]["stale"] is True
    assert (vms[broken]["state"], vms[broken]["broken"]) == ("stopped", True)
    assert (vms[stopped]["state"], vms[stopped]["broken"], vms[stopped]["wg_id"]) == ("stopped", False, watch.hidden)
    assert vms[ids["foreign"]]["org_id"] == watch.other.id
    work = vms[WVM]
    assert (work["kind"], work["state"], work["session_id"], work["sessions"]) == ("work", "running", session, None)
    assert (work["org_id"], work["wg_id"], work["broken"]) == (watch.mine.id, default, False)
    assert work["size"] == {"cpus": 4, "memory_bytes": 8 * 2**30, "disk_bytes": 8000}
    assert work["latest"]["cpus"] == 4  # the newest sample names the vCPUs it was sent with
    assert "cpus" not in vms[OTHER_WVM]["latest"]  # a sample without them names none
    assert (vms[STOPPED_WVM]["state"], vms[STOPPED_WVM]["size"]["cpus"]) == ("stopped", 2)
    assert vms[OTHER_WVM]["org_id"] == watch.other.id
    # device order (newest enrolment first), then agent, pool, work, ci, then ID
    order = [devices_index(found, item["device_id"]) for item in found["vms"]]
    assert order == sorted(order)
    own_kinds = [item["kind"] for item in found["vms"] if item["device_id"] == watch.own.id]
    assert own_kinds == sorted(own_kinds, key=fleet.KIND_ORDER.__getitem__)


def devices_index(found: dict[str, Any], device: str) -> int:
    return [item["device_id"] for item in found["devices"]].index(device)


def test_no_names_and_only_the_task_id_of_a_work_vm(watch: Watch) -> None:
    """Operational data only: no field that could hold a name or a text; a work VM names the ID of its session's task
    (FLEET-ASSIGNMENT), and nothing else names a task."""
    reader = admin(watch)
    task, session = watch.session(watch.own, watch.mine.default_wg)
    watch.sample("workvm", WVM, watch.own, session=session)
    text = read(reader, extensions={"contract": True})
    assert [item["task_id"] for item in text["vms"] if task in str(item)] == [task]
    assert task not in str({key: value for key, value in text.items() if key != "vms"})
    assert {key for item in text["vms"] for key in item} == {
        "task_id",
        "assignment",
        "vm_id",
        "device_id",
        "kind",
        "state",
        "broken",
        "size",
        "org_id",
        "wg_id",
        "sessions",
        "session_id",
        "latest",
        "stale",
        "memory_share",
        "group",
    }


def assert_disk(found: dict[str, Any], own: dict[str, Any], fixture: dict[str, Any]) -> None:
    """The free disk of the own device as the shared fixture shows it, and the disk sums of `hardware_total` over the
    online listed devices with a fresh free space (contracts/changes/FLEET-HARDWARE.md)."""
    # the free space of the device's volume: its sample's limit less its used bytes (8000 - 2000)
    assert own["disk_free_bytes"] == fixture["devices"][0]["disk_free_bytes"] == 6000
    disks = [
        (item["latest"]["disk_limit_bytes"], item["disk_free_bytes"])
        for item in found["devices"]
        if item["disk_free_bytes"] is not None and item["online"] and not item["stale"]
    ]
    # the own device is online with a fresh sample, so it counts
    assert (own["online"], own["stale"]) == (True, False)
    assert (8000, 6000) in disks
    disk = {key: found["hardware_total"][key] for key in ("disk_total_bytes", "disk_free_bytes", "disk_devices")}
    assert disk == {
        "disk_total_bytes": sum(total for total, _ in disks),
        "disk_free_bytes": sum(free for _, free in disks),
        "disk_devices": len(disks),
    }


def test_the_fleet_serves_the_figures_of_the_shared_fixture(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """M6 (`contracts/fixtures/api/platform-fleet.response/valid/figures.json`, which the web client renders and the
    agent tool prints as well): the group of every VM (broken, stopped, else its kind), the VMs of a device per group,
    its CPU in use as a share of its CPUs (9 of 36), a VM's footprint as a share of its RAM and the shares of its sample
    (4 of 8 GiB), and the summary counted over the whole platform before any cap."""
    fixture = json.loads(FIGURES.read_text())
    reader = admin(watch)
    ids = scene(watch)
    watch.desk.set_capacity(watch.own, fixture["devices"][0]["capacity"])
    measured = fixture["devices"][0]["load"]
    watch.desk.measure(watch.own, measured["cpu_pct"], measured["memory_pct"])
    watch.sample("device", watch.own.id, watch.own, age=1, cpu_ratio=9.0)
    shown = fixture["vms"][0]
    values = {key: shown["latest"][key] for key in ("mem_used_bytes", "mem_limit_bytes", "disk_used_bytes")}
    calm = {**MEMORY, "mem_state": "ok", "mem_alarms": []}  # no alarm yet: the summary below counts none
    watch.sample("vm", ids["agent"], watch.own, age=2, **values, disk_limit_bytes=8000, memory=calm)
    found = read(reader)
    devices = {item["device_id"]: item for item in found["devices"]}
    own = devices[watch.own.id]
    assert own["cpu_share"] == fixture["devices"][0]["cpu_share"] == 0.25
    agent = next(item for item in found["vms"] if item["vm_id"] == ids["agent"])
    assert agent["memory_share"] == shown["memory_share"] == 0.5
    figures = ("mem_share", "disk_share", "guest_mem_available_share")
    assert [agent["latest"][key] for key in figures] == [shown["latest"][key] for key in figures] == [0.5, 0.25, 0.125]
    # the device's load (ADR-819): the score and its two figures as the hub stored the measurement, fresh at its clock
    for key in ("score_pct", "cpu_pct", "memory_pct", "fresh"):
        assert own["load"][key] == fixture["devices"][0]["load"][key], key
    assert "cpu_use" not in own
    for key in ("capacity_low", "capacity_reasons", "memory_use", "session_limit"):
        assert own[key] == fixture["devices"][0][key], key
    assert devices[watch.shared.id]["cpu_share"] is None  # its sample is gone from the raw retention: none
    groups = {item["vm_id"]: item["group"] for item in found["vms"]}
    assert (groups[ids["agent"]], groups[ids["stopped"]], groups[ids["broken"]]) == ("agent", "stopped", "broken")
    assert (groups[ids["pool"]], groups[WVM], groups[STOPPED_WVM]) == ("pool", "work", "stopped")
    assert [item["group"] for item in fixture["vms"]] == ["agent", "pool", "stopped", "broken", "work"]
    assert own["group_counts"] == {
        "agent": 1,
        "pool": 0,
        "work": 1,
        "ci": 0,
        "test_run": 0,
        "stopped": 2,
        "broken": 1,
    }
    # no central work start waits in this scene (WORK-DISK.md; the counts: `test_work_start_disk`)
    assert own["work_starts"] is None
    assert set(fixture["devices"][0]["work_starts"]) == {"waiting", "oldest_since", "oldest_seconds", "reasons"}
    assert devices[watch.shared.id]["group_counts"] == {
        "agent": 1,
        "pool": 1,
        "work": 1,
        "ci": 0,
        "test_run": 0,
        "stopped": 0,
        "broken": 0,
    }
    # the summary counts what the uncut lists show (the removed device and the deleted VM are not counted)
    summary = {
        "devices": len(found["devices"]),
        "online": sum(1 for item in found["devices"] if item["online"]),
        "paused": 0,
        "vms": len(found["vms"]),
        "memory_alarms": 0,
        # the active work of the uncut lists: what the devices' `active` add up to
        "active_vms": sum(item["active"]["vms"] for item in found["devices"]),
        "active_sessions": sum(item["active"]["sessions"] for item in found["devices"]),
        # ADR-1836: no test VM in this scene
        "test_vms": {"ci": 0, "test_run": 0},
        "active_test_vms": {"ci": 0, "test_run": 0},
        # the VMs per group of the uncut lists: what the devices' `group_counts` add up to
        "groups": {group: sum(item["group_counts"][group] for item in found["devices"]) for group in fleet.GROUPS},
    }
    assert (summary["active_vms"], summary["active_sessions"]) == (3, 1)
    assert found["summary"] == summary
    # the hardware of the listed devices: sums of what each reported, never a share
    reported = [item["capacity"]["cpus"] for item in found["devices"] if item["capacity"].get("cpus", 0) > 0]
    assert found["hardware_total"]["devices"] == len(found["devices"])
    assert (found["hardware_total"]["cpus"], found["hardware_total"]["cpus_devices"]) == (
        sum(reported) or None,
        len(reported),
    )
    assert set(fixture["hardware_total"]) == set(found["hardware_total"])
    assert_disk(found, own, fixture)
    assert ids["removed"] not in devices
    # the agent VM's fresh memory sample raised an alarm; the foreign VM's is stale and counts no more
    watch.sample("vm", ids["agent"], watch.own, age=1, memory=MEMORY)
    watch.sample("vm", ids["foreign"], watch.shared, age=90, memory=MEMORY)
    monkeypatch.setattr(fleet, "DEVICES_MAX", 1)
    monkeypatch.setattr(fleet, "VMS_MAX", 1)
    cut = read(reader)
    assert (len(cut["devices"]), len(cut["vms"])) == (1, 1)
    assert cut["summary"] == {**summary, "memory_alarms": 1}
    assert cut["hardware_total"]["devices"] == 1  # the listed devices after the cap, unlike the summary
    assert fixture["summary"]["memory_alarms"] == 1


def test_the_hardware_total_sums_the_cores_and_ram_of_the_listed_devices() -> None:
    """`hardware_total`: the logical CPUs and the installed RAM of the listed devices, each summed over the devices that
    reported it above zero; a device without a figure (or a malformed one, which `Capacity.of` makes 0) adds nothing
    and is not counted, and a sum is null while no device reported it. The owner's nine devices: 212 logical cores and
    1376 GiB."""
    pairs = [(28, 96), (28, 96), (18, 64), (18, 64), (18, 128), (18, 128), (12, 32), (36, 256), (36, 512)]
    nine = [{"capacity": {"cpus": cpus, "memory_total_mib": gib * 1024}} for cpus, gib in pairs]
    no_disk = {"disk_total_bytes": None, "disk_free_bytes": None, "disk_devices": 0}
    assert fleet.hardware_total(nine) == {
        "devices": 9,
        "cpus": 212,
        "cpus_devices": 9,
        "memory_total_mib": 1376 * 1024,
        "memory_devices": 9,
        "pool_ready": 0,  # no device reported a ready pool VM
        **no_disk,
    }
    unknown: list[dict[str, Any]] = [{"capacity": {}}, {"capacity": {"cpus": 0, "memory_total_mib": 0}}]
    assert fleet.hardware_total([*nine[:2], *unknown]) == {
        "devices": 4,
        "cpus": 56,
        "cpus_devices": 2,
        "memory_total_mib": 192 * 1024,
        "memory_devices": 2,
        "pool_ready": 0,
        **no_disk,
    }
    assert fleet.hardware_total(unknown) == {
        "devices": 2,
        "cpus": None,
        "cpus_devices": 0,
        "memory_total_mib": None,
        "memory_devices": 0,
        "pool_ready": 0,
        **no_disk,
    }
    assert fleet.hardware_total([]) == {
        "devices": 0,
        "cpus": None,
        "cpus_devices": 0,
        "memory_total_mib": None,
        "memory_devices": 0,
        "pool_ready": 0,
        **no_disk,
    }
    # the warm reserve: the ready pool VMs the online devices with a fresh newest sample report; a device without the
    # figure, an offline one and one whose newest sample is stale add nothing (their capacity is an old heartbeat's)
    fresh = {"capacity": {"pool_ready": 2}, "online": True, "stale": False}
    offline = {"capacity": {"pool_ready": 3}, "online": False, "stale": False}
    stale = {"capacity": {"pool_ready": 5}, "online": True, "stale": True}
    assert fleet.hardware_total([fresh, {"capacity": {}}, offline, stale])["pool_ready"] == 2
    assert fleet.hardware_total([offline, stale])["pool_ready"] == 0


def disk_sample(used: int | None, total: int | None) -> dict[str, Any]:
    return {"disk_used_bytes": used, "disk_limit_bytes": total}


def disk_device(sample: dict[str, Any], *, online: bool = True, stale: bool = False) -> dict[str, Any]:
    """A listed device of the overview as `hardware_total` reads it: its newest sample, its free space, its presence."""
    return {
        "capacity": {},
        "latest": sample,
        "disk_free_bytes": fleet.disk_free(sample),
        "online": online,
        "stale": stale,
    }


def test_the_free_disk_of_a_device_is_its_limit_less_its_used_bytes() -> None:
    """`disk_free`: the newest sample's `disk_limit_bytes` less its `disk_used_bytes`; null without a sample, without
    either value, without a positive limit or when the used value exceeds the limit - never a full disk it did not
    measure, and exactly where the sample's `disk_share` is null."""
    tib = 2**40
    assert fleet.disk_free(disk_sample(3 * tib // 4, tib)) == tib // 4
    assert fleet.disk_free(disk_sample(tib, tib)) == 0  # really full
    assert fleet.disk_free(disk_sample(0, tib)) == tib
    assert fleet.disk_free(None) is None
    for used, total in ((None, tib), (1, None), (0, 0), (5, 4)):
        assert fleet.disk_free(disk_sample(used, total)) is None, (used, total)


def test_the_hardware_total_sums_the_disk_of_the_devices_that_reported_it() -> None:
    """`hardware_total`: the size and the free space of the volume of every listed device with `disk_free_bytes`, each
    summed, with their number; a device without it (no sample, no limit) adds nothing and is not counted."""
    gib = 2**30

    def device(used: int | None, total: int | None) -> dict[str, Any]:
        sample = disk_sample(used, total)
        return disk_device(sample)

    listed = [
        device(400 * gib, 1000 * gib),
        device(100 * gib, 500 * gib),
        device(None, None),
        device(0, 0),
        {"capacity": {}, "latest": None, "disk_free_bytes": None, "online": True, "stale": True},
    ]
    found = fleet.hardware_total(listed)
    assert (found["devices"], found["disk_total_bytes"], found["disk_free_bytes"], found["disk_devices"]) == (
        5,
        1500 * gib,
        1000 * gib,
        2,
    )
    assert fleet.hardware_total(listed[2:])["disk_total_bytes"] is None
    # a full disk has a free space of zero: it counts, with its size, and its zero is a sum, not a missing one
    full = fleet.hardware_total([device(500 * gib, 500 * gib), *listed[2:]])
    assert (full["disk_total_bytes"], full["disk_free_bytes"], full["disk_devices"]) == (500 * gib, 0, 1)


def test_the_hardware_total_leaves_out_the_disk_of_an_offline_device_or_an_old_sample() -> None:
    """`hardware_total`: an old report is never summed as current - the disk of a device that is offline or whose newest
    sample is stale adds nothing and is not counted, so "reported by N of M devices" shows it; the device keeps its
    own `disk_free_bytes`, which the page greys as the last report."""
    gib = 2**30
    fresh = disk_device(disk_sample(400 * gib, 1000 * gib))
    offline = disk_device(disk_sample(100 * gib, 500 * gib), online=False)
    stale = disk_device(disk_sample(50 * gib, 250 * gib), stale=True)
    both = disk_device(disk_sample(10 * gib, 100 * gib), online=False, stale=True)
    found = fleet.hardware_total([fresh, offline, stale, both])
    assert (found["devices"], found["disk_total_bytes"], found["disk_free_bytes"], found["disk_devices"]) == (
        4,
        1000 * gib,
        600 * gib,
        1,
    )
    assert (offline["disk_free_bytes"], stale["disk_free_bytes"]) == (400 * gib, 200 * gib)
    none = fleet.hardware_total([offline, stale, both])
    assert (none["disk_total_bytes"], none["disk_free_bytes"], none["disk_devices"]) == (None, None, 0)


def test_the_free_disk_of_a_sample_of_an_older_runner_counts_dfs_used_column() -> None:
    """contracts/changes/FLEET-HARDWARE.md: a runner not yet updated reports df's column `Used` as `disk_used_bytes`,
    which on APFS counts the one volume only; the hub cannot tell such a sample apart, so its `disk_free_bytes` and the
    disk sums overstate the free space until that runner is updated (no runner version raise). With the df answer of
    tests/platform/runner/metrics/fixtures/df.txt: about 126.8 GiB free by the old formula, 102.3 GiB by the new."""
    kib = 1024
    total, used_column, available = 971298980 * kib, 838309272 * kib, 107305944 * kib
    old = disk_device(disk_sample(used_column, total))
    new = disk_device(disk_sample(total - available, total))
    assert old["disk_free_bytes"] == total - used_column == 132989708 * kib  # about 126.8 GiB
    assert new["disk_free_bytes"] == available  # about 102.3 GiB, what really limits the device
    assert round(old["disk_free_bytes"] / 2**30, 1) == 126.8
    assert round(new["disk_free_bytes"] / 2**30, 1) == 102.3
    found = fleet.hardware_total([old, new])
    assert (found["disk_total_bytes"], found["disk_free_bytes"], found["disk_devices"]) == (
        2 * total,
        total - used_column + available,
        2,
    )


def test_active_work_is_apart_from_the_inventory(watch: Watch) -> None:
    """A device's `active` and the summary's active work count only VMs that carry work now: the agent VM with an
    occupying session and a fresh sample, the running work VMs with a fresh sample; never the pool VM, the stopped or
    the broken VM, the stopped work VM, an agent VM without a session, or a VM whose sample is stale. The inventory
    (`group_counts`, `summary.vms`) keeps every VM."""
    reader = admin(watch)
    ids = scene(watch)
    watch.sample("vm", ids["agent"], watch.own, age=2)
    found = read(reader, extensions={"contract": True})
    devices = {item["device_id"]: item for item in found["devices"]}
    own, shared = devices[watch.own.id], devices[watch.shared.id]
    assert own["active"] == {"sessions": 1, "vms": 2, "tests": 0}  # the agent VM with its session, the running work VM
    # the other org's running work VM; not the idle agent VM
    assert shared["active"] == {"sessions": 0, "vms": 1, "tests": 0}
    # the inventory keeps the stopped, the broken VM and the stopped work VM, the pool VM of the other device as well
    assert sum(own["group_counts"].values()) == 5
    assert shared["group_counts"]["pool"] == 1
    summary = found["summary"]
    assert (summary["vms"], summary["active_vms"], summary["active_sessions"]) == (len(found["vms"]), 3, 1)
    # a second session on the agent VM counts; one that ended does not
    second = watch.session(watch.own, watch.mine.default_wg)[1]
    ended = watch.session(watch.own, watch.mine.default_wg, state="stopped")[1]
    watch.desk.execute("UPDATE hub.session SET vm_id = %s WHERE id = ANY(%s)", ids["agent"], [second, ended])
    found = read(reader)
    assert {item["device_id"]: item for item in found["devices"]}[watch.own.id]["active"] == {
        "sessions": 2,
        "vms": 2,
        "tests": 0,
    }
    assert (found["summary"]["active_vms"], found["summary"]["active_sessions"]) == (3, 2)
    # stale samples: the device stopped reporting, so its VMs carry no work the page may show as active
    for table in ("metric_sample", "metric_latest"):  # the samples and the newest of each, as the hub keeps it
        watch.desk.execute(
            f"UPDATE hub.{table} SET ts = ts - make_interval(secs => %s) WHERE device_id = %s"
            " AND entity_kind IN ('vm', 'workvm')",
            STALE_SECONDS + 5,
            watch.own.id,
        )
    found = read(reader)
    assert WVM in {item["vm_id"] for item in found["vms"]}  # still listed: within the grace of a work VM
    assert {item["device_id"]: item for item in found["devices"]}[watch.own.id]["active"] == {
        "sessions": 0,
        "vms": 0,
        "tests": 0,
    }
    assert (found["summary"]["active_vms"], found["summary"]["active_sessions"]) == (1, 0)
    # set aside after a failed restart: never active, also with a session and a fresh sample
    watch.sample("vm", ids["agent"], watch.own, age=1, state="broken")
    found = read(reader)
    agent = next(item for item in found["vms"] if item["vm_id"] == ids["agent"])
    assert (agent["group"], agent["sessions"]) == ("broken", 2)
    assert {item["device_id"]: item for item in found["devices"]}[watch.own.id]["active"] == {
        "sessions": 0,
        "vms": 0,
        "tests": 0,
    }
    assert found["summary"]["active_sessions"] == 0


def test_a_stopped_agent_vm_with_a_session_is_no_active_work(watch: Watch) -> None:
    """The VM's state decides before its sessions: a stopping or stopped agent VM is inventory."""
    reader = admin(watch)
    vm = watch.vm(watch.own, watch.mine.default_wg, "stopping")
    session = watch.session(watch.own, watch.mine.default_wg)[1]
    watch.desk.execute("UPDATE hub.session SET vm_id = %s WHERE id = %s", vm, session)
    watch.sample("vm", vm, watch.own, age=1)
    found = read(reader)
    assert {item["device_id"]: item for item in found["devices"]}[watch.own.id]["active"] == {
        "sessions": 0,
        "vms": 0,
        "tests": 0,
    }
    assert (found["summary"]["active_vms"], found["summary"]["active_sessions"]) == (0, 0)


CI_WVM = "wvm-c1c1c1c1"
COUNTED_WVM = "wvm-c2c2c2c2"
STOPPED_CI_WVM = "wvm-c3c3c3c3"


def counted_as_ci(watch: Watch, vm: str, session: str) -> None:
    """A `runtime` item of `vm_kind` `ci` arrived for the VM (the handler adds it up in `hub.reservation_counter`), and
    the rollup pass has not recorded it in `hub.ci_vm` yet."""
    watch.desk.execute(
        "INSERT INTO hub.reservation_counter (session_id, vm_id, vm_kind, resource, price_id, quantity)"
        " VALUES (%s, %s, 'ci', 'held', 0, 5000)",
        session,
        vm,
    )


def test_a_ci_vm_is_listed_and_counted_as_ci_never_as_work(watch: Watch) -> None:
    """16-ci-runners.md section 17: the runner samples a CI VM as a work VM; the hub lists a work VM as `ci` once it
    knows it as a CI VM - recorded in `hub.ci_vm` or named by a `runtime` item before the next rollup pass - and never
    lists or counts it as `work` as well. A work VM that drew the random ID of a CI VM of another session stays work. A
    running CI VM with a fresh sample carries work; a stopped one is inventory in the group `stopped`."""
    reader = admin(watch)
    ids = scene(watch)
    session = ids["session"]
    watch.sample("workvm", CI_WVM, watch.own, age=1, session=session, cpus=4)
    watch.sample("workvm", COUNTED_WVM, watch.own, age=1, session=session, cpus=4)
    watch.sample("workvm", STOPPED_CI_WVM, watch.own, session=session, state="stopped", uptime_seconds=None)
    before = read(reader)
    watch.desk.execute("INSERT INTO hub.ci_vm (vm_id, session_id) VALUES (%s, %s)", CI_WVM, session)
    watch.desk.execute("INSERT INTO hub.ci_vm (vm_id, session_id) VALUES (%s, %s)", STOPPED_CI_WVM, session)
    counted_as_ci(watch, COUNTED_WVM, session)
    # the ID of a CI VM of another session: the work VM of this one stays work
    watch.desk.execute("INSERT INTO hub.ci_vm (vm_id, session_id) VALUES (%s, %s)", OTHER_WVM, session)
    counted_as_ci(watch, OTHER_WVM, session)
    found = read(reader, extensions={"contract": True})
    vms = {item["vm_id"]: item for item in found["vms"]}
    assert len(found["vms"]) == len(before["vms"])  # the same VMs, each listed once
    assert [item["vm_id"] for item in found["vms"]].count(CI_WVM) == 1
    assert (vms[CI_WVM]["kind"], vms[CI_WVM]["group"], vms[COUNTED_WVM]["kind"]) == ("ci", "ci", "ci")
    assert (vms[CI_WVM]["session_id"], vms[CI_WVM]["size"]["cpus"], vms[CI_WVM]["latest"]["cpus"]) == (session, 4, 4)
    assert (vms[STOPPED_CI_WVM]["kind"], vms[STOPPED_CI_WVM]["group"]) == ("ci", "stopped")
    assert (vms[WVM]["kind"], vms[OTHER_WVM]["kind"]) == ("work", "work")
    # the answer's order: within a device, work VMs before CI VMs
    own_kinds = [item["kind"] for item in found["vms"] if item["device_id"] == watch.own.id]
    assert own_kinds == sorted(own_kinds, key=fleet.KIND_ORDER.__getitem__)
    devices = {item["device_id"]: item for item in found["devices"]}
    own, earlier = devices[watch.own.id], {item["device_id"]: item for item in before["devices"]}[watch.own.id]
    assert earlier["group_counts"]["work"] == own["group_counts"]["work"] + 2
    assert (earlier["group_counts"]["ci"], own["group_counts"]["ci"]) == (0, 2)
    assert own["group_counts"]["stopped"] == earlier["group_counts"]["stopped"]
    # the two running CI VMs carry work, as they did while listed as work: moved, not counted twice - since ADR-1836
    # an active CI VM counts apart from the agent and ordinary work VMs, as a test (`active_of`: `tests`)
    assert own["active"] == {**earlier["active"], "vms": earlier["active"]["vms"] - 2, "tests": 2}
    assert (found["summary"]["active_vms"], found["summary"]["vms"]) == (
        before["summary"]["active_vms"] - 2,
        before["summary"]["vms"],
    )
    assert found["summary"]["active_test_vms"]["ci"] == before["summary"]["active_test_vms"]["ci"] + 2
    assert found["summary"]["active_test_vms"] == {"ci": 2, "test_run": 0}
    groups = found["summary"]["groups"]
    assert (groups["ci"], groups["work"]) == (2, before["summary"]["groups"]["work"] - 2)
    assert sum(groups.values()) == found["summary"]["vms"]
    assert groups == {group: sum(item["group_counts"][group] for item in found["devices"]) for group in fleet.GROUPS}


def test_the_summary_of_the_lists_is_the_count_of_the_database(watch: Watch) -> None:
    """An answer that cuts no list counts its summary from the lists (`summary_of`); an answer that cuts one has the
    database count it (`_summary`). Both give the same figures for the same platform: agent, pool, stopped, broken,
    work and CI VMs, a fresh memory alarm and a stale one, a paused device."""
    reader = admin(watch)
    ids = scene(watch)
    session = ids["session"]
    watch.sample("workvm", CI_WVM, watch.own, age=1, session=session)
    watch.desk.execute("INSERT INTO hub.ci_vm (vm_id, session_id) VALUES (%s, %s)", CI_WVM, session)
    watch.sample("vm", ids["agent"], watch.own, age=1, memory=MEMORY)
    watch.sample("vm", ids["foreign"], watch.shared, age=90, memory=MEMORY)
    watch.desk.execute(
        "UPDATE hub.device SET placement_paused_at = now(), placement_paused_by = %s,"
        " placement_pause_reason = 'maintenance' WHERE id = %s",
        reader.id,
        watch.own.id,
    )
    found = read(reader)
    assert {"devices_truncated", "vms_truncated"}.isdisjoint(found)
    with watch.hub.pool.connection() as connection:
        counted = fleet._summary(connection, watch.now(), watch.hub.config.device_online_seconds)
    assert found["summary"] == counted == fleet.summary_of(found["devices"], found["vms"])
    assert (counted["memory_alarms"], counted["paused"], counted["groups"]["ci"]) == (1, 1, 1)


class HeldOverview:
    """The beat's read of the answer (`routes._fleet_overview`) held open until `released`: counts its calls, signals
    each start and raises `fail` once (`install` puts it in place)."""

    def __init__(self) -> None:
        self.calls = 0
        self.started = threading.Event()
        self.released = threading.Event()
        self.fail: Exception | None = None
        self.real = routes._fleet_overview

    def hold(self) -> None:
        self.calls += 1
        self.started.set()
        assert self.released.wait(30), "the held overview was never released"
        if self.fail is not None:
            failure, self.fail = self.fail, None
            raise failure

    async def __call__(self, context: Any, now: Any, online: int, cap: int | None = None) -> routes.FleetAnswer:
        await asyncio.to_thread(self.hold)
        return await self.real(context, now, online, cap)

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(routes, "_fleet_overview", self)


def in_thread(call: Any) -> tuple[threading.Thread, list[Any]]:
    found: list[Any] = []
    thread = threading.Thread(target=lambda: found.append(call()))
    thread.start()
    return thread, found


def paused(watch: Watch, by: Actor) -> int:
    """Close the own device for new sessions (a committed change the fleet shows) and name the paused devices then."""
    watch.desk.execute(
        "UPDATE hub.device SET placement_paused_at = now(), placement_paused_by = %s,"
        " placement_pause_reason = 'maintenance' WHERE id = %s",
        by.id,
        watch.own.id,
    )
    with watch.hub.pool.connection() as connection:
        return int(fleet._summary(connection, watch.now(), watch.hub.config.device_online_seconds)["paused"])


def beat(watch: Watch) -> routes._FleetState:
    return routes._FLEET[watch.hub.pool]


def test_the_answer_is_built_at_the_start_before_anyone_asks(watch: Watch) -> None:
    """The lifespan builds the fleet's first answer before the hub serves and begins the beat (`routes.start_fleet`):
    a finished answer is there before the first request."""
    state = beat(watch)
    assert state.kept is not None
    assert state.ticks is not None
    assert not state.ticks.done()


def test_every_reader_gets_the_newest_answer_at_once_and_never_waits_for_a_build(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191 section 7: while a build of the beat runs, every platform admin gets the newest finished answer at once
    with the time it was built for (`built_at`); a caller without the right is refused, before and after."""
    first, second = admin(watch), admin(watch, "inviter")
    scene(watch)
    refused(watch.member)  # no right: refused before anything of the answer is read
    before = read(first)
    held = HeldOverview()
    held.install(monkeypatch)
    assert held.started.wait(30)  # the next build of the beat runs and is held
    began = time.monotonic()
    answers = [at_once(user) for user in (first, second, first, second)]
    assert time.monotonic() - began < 5  # no reader waited for the held build
    assert {answer["built_at"] for answer in answers} == {before["built_at"]}
    assert {answer["outdated"] for answer in answers} == {False}
    refused(watch.member)
    held.released.set()
    assert read(first)["devices"]
    assert held.calls >= 1


def test_the_beat_builds_at_most_once_a_second_on_its_own_connection_and_never_two_at_once(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The builds read on the fleet's own connection (`routes._on_line`, `agent_hub.db.pool.FLEET_CONNECTIONS`), never
    on a connection of the pool that lends to the requests, one at a time and each at least `FLEET_TICK_SECONDS` after
    the one before began, while readers read and an operator changes something."""
    first, second = admin(watch), admin(watch, "inviter")
    scene(watch)
    built()  # the readers below read at once: the newest answer holds the scene
    seen: list[Any] = []
    starts: list[float] = []
    active, most = [0], [0]
    real = routes._on_line

    def counted(context: Any, work: Any) -> Any:
        def inner(connection: Any) -> Any:
            active[0] += 1
            most[0] = max(most[0], active[0])
            seen.append(connection)
            try:
                return work(connection)
            finally:
                active[0] -= 1

        starts.append(time.monotonic())
        return real(context, inner)

    monkeypatch.setattr(routes, "_on_line", counted)
    readers = [in_thread(lambda user=user: [at_once(user) for _ in range(20)]) for user in (first, second, first)]
    closed = first.browser.put(f"/v1/platform/devices/{watch.own.id}/pause", json={"paused": True, "reason": "test"})
    assert closed.status_code == 200, closed.text
    for thread, _found in readers:
        thread.join(30)
    while len(starts) < 4:
        built()
    assert all(found and all(answer["devices"] for answer in found[0]) for _thread, found in readers)
    assert most[0] == 1
    gaps = [later - earlier for earlier, later in itertools.pairwise(starts)]
    assert min(gaps) >= routes.FLEET_TICK_SECONDS * 0.99, gaps
    assert {id(connection) for connection in seen} == {id(routes._LINES[watch.hub.pool].connection)}
    assert getattr(seen[0], "_pool", None) is None  # no pooled connection


def test_an_own_change_is_seen_at_once(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """Whoever closes a device or sets its class through the hub sees it in the very next read, while no build of the
    beat has finished since: the request reads the device's pause and class with the right and lays them over the
    answer (`fleet.marked`); the other readers see it as well, and the answer keeps its `built_at`."""
    operator, other = admin(watch), admin(watch, "inviter")
    scene(watch)
    before = read(operator)
    device = next(item for item in before["devices"] if item["device_id"] == str(watch.own.id))
    assert device["pause"] is None
    held = HeldOverview()
    held.install(monkeypatch)
    assert held.started.wait(30)  # no build finishes from here on
    closed = operator.browser.put(f"/v1/platform/devices/{watch.own.id}/pause", json={"paused": True, "reason": "test"})
    assert closed.status_code == 200, closed.text
    target = "M5" if device["vm_class"] != "M5" else "M6"
    classed = operator.browser.put(f"/v1/platform/devices/{watch.own.id}/vm-class", json={"vm_class": target})
    assert classed.status_code == 200, classed.text
    for user in (operator, other):
        found = at_once(user, extensions={"contract": True})
        shown = next(item for item in found["devices"] if item["device_id"] == str(watch.own.id))
        assert (shown["pause"]["reason"], shown["pause"]["by"], shown["vm_class"]) == ("test", str(operator.id), target)
        assert found["summary"]["paused"] == before["summary"]["paused"] + 1
        assert found["built_at"] == before["built_at"]
    assert held.calls == 1
    opened = operator.browser.put(f"/v1/platform/devices/{watch.own.id}/pause", json={"paused": False})
    assert opened.status_code == 200, opened.text
    shown = next(item for item in at_once(operator)["devices"] if item["device_id"] == str(watch.own.id))
    assert shown["pause"] is None
    held.released.set()


def test_a_retired_device_leaves_the_answer_with_its_vms_at_once(watch: Watch) -> None:
    """A device that has no row any more as listed, or is `removed` (retired), leaves `devices` with its VMs, and the
    counts follow (`fleet.marked`): from the lists of an answer that cuts none, else the build's count less what the
    lists drop - the same figures."""
    reader = admin(watch)
    ids = scene(watch)
    built()
    kept = beat(watch).kept
    assert kept is not None
    devices = [device["device_id"] for device in kept.body["devices"]]
    _orgs, marks = fleet.admitted(watch.hub.pool, uuid.UUID(reader.id), devices)
    assert fleet.marked(kept.body, marks) is None  # nothing changed since the build
    own = str(watch.own.id)
    gone = {**marks, own: ("removed", None, None)}
    found = fleet.marked(kept.body, gone)
    assert found is not None
    assert own not in {device["device_id"] for device in found["devices"]}
    assert own not in {vm["device_id"] for vm in found["vms"]}
    assert ids["agent"] in {vm["vm_id"] for vm in kept.body["vms"]} - {vm["vm_id"] for vm in found["vms"]}
    assert found["summary"] == fleet.summary_of(found["devices"], found["vms"])
    assert found["hardware_total"] == fleet.hardware_total(found["devices"])
    cut = fleet.marked({**kept.body, "devices_truncated": True}, gone)
    assert cut is not None
    assert cut["summary"] == found["summary"]
    without = {key: value for key, value in marks.items() if key != own}
    assert fleet.marked(kept.body, without) == found  # no row: as retired


def test_an_outdated_answer_says_so_and_is_logged_once(
    watch: Watch, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """An answer whose build began more than `FLEET_OUTDATED_SECONDS` ago is `outdated` in the answer, and the hub logs
    it once per answer, never silently."""
    reader = admin(watch)
    held = HeldOverview()
    held.install(monkeypatch)
    assert held.started.wait(30)
    monkeypatch.setattr(routes, "FLEET_OUTDATED_SECONDS", 0.0)
    with caplog.at_level(logging.WARNING, logger="agent_hub.platform"):
        answers = [at_once(reader, extensions={"contract": True}) for _ in range(3)]
    assert {answer["outdated"] for answer in answers} == {True}
    assert sum("the newest answer is outdated" in record.getMessage() for record in caplog.records) == 1
    held.released.set()


def test_a_failed_build_is_logged_and_the_answer_built_before_stays(
    watch: Watch, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A build of the beat that fails is logged with its cause; readers keep getting the answer built before (its age
    shows in `built_at` and `outdated`), and the next build of the beat takes its place."""
    reader = admin(watch)
    before = read(reader)
    held = HeldOverview()
    held.fail = HubError("unavailable")
    held.install(monkeypatch)
    with caplog.at_level(logging.ERROR, logger="agent_hub.platform"):
        assert held.started.wait(30)
        held.released.set()
        deadline = time.monotonic() + 30
        while not any("a build of the answer failed" in record.getMessage() for record in caplog.records):
            assert time.monotonic() < deadline, "the failed build was not logged"
            time.sleep(0.01)
    after = HeldOverview()  # the next build is held: the answer served now is the one built before the failure
    after.install(monkeypatch)
    assert at_once(reader)["built_at"] == before["built_at"]
    after.released.set()
    assert read(reader)["devices"]  # the next build of the beat took its place


def test_the_hub_is_not_ready_while_its_first_answer_cannot_be_built(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The start waits for the first answer (`routes.start_fleet`): when it cannot be built, the start fails with the
    cause logged, and no beat begins."""

    class Pool:
        """A pool key of the fleet's state (weakly referenced)."""

    context = type("Context", (), {"pool": Pool()})()

    async def failing(_context: Any) -> routes.KeptFleet:
        raise RuntimeError("no database")

    monkeypatch.setattr(routes, "_fleet_build", failing)
    with caplog.at_level(logging.ERROR, logger="agent_hub.platform"), pytest.raises(RuntimeError, match="no database"):
        asyncio.run(routes.start_fleet(context))
    assert "the first answer could not be built" in caplog.text
    state = routes._FLEET.pop(context.pool)
    assert (state.kept, state.ticks) == (None, None)


MIGRATIONS = Path(__file__).parents[4] / "src/agent_hub/db/migrations"


def test_the_index_of_the_occupying_sessions_names_the_states_the_reads_write() -> None:
    """The partial index `session_vm_occupying` serves the counts of `fleet.SESSIONS_SQL` only while its predicate
    names exactly the states of `OCCUPYING`, as literals."""
    text = (MIGRATIONS / "20261219172651_session_vm_occupying.sql").read_text()
    predicate = text.split("WHERE vm_id IS NOT NULL AND state IN (", 1)[1].split(")", 1)[0]
    states = [part.strip().strip("'") for part in predicate.replace("\n", " ").split(",")]
    assert states == list(OCCUPYING)
    assert f"s.state IN ({fleet.OCCUPYING_SQL})" in fleet.SESSIONS_SQL


def test_the_paused_devices_are_counted(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """`summary.paused` counts every device closed for new sessions, online or not, before any cap; the device keeps
    its presence (`online`) and names its `pause`."""
    reader = admin(watch)
    assert read(reader)["summary"]["paused"] == 0
    watch.desk.execute(
        "UPDATE hub.device SET placement_paused_at = now(), placement_paused_by = %s,"
        " placement_pause_reason = 'maintenance' WHERE id = ANY(%s::uuid[])",
        reader.id,
        [watch.own.id, watch.shared.id],
    )
    monkeypatch.setattr(fleet, "DEVICES_MAX", 1)
    found = read(reader, extensions={"contract": True})
    assert found["summary"]["paused"] == 2
    device = found["devices"][0]
    assert device["pause"]["reason"] == "maintenance"
    assert device["online"] is True


def test_is_active_reads_the_group_the_state_and_the_freshness() -> None:
    def vm(**values: Any) -> dict[str, Any]:
        return {"kind": "agent", "group": "agent", "state": "running", "sessions": 1, "stale": False, **values}

    assert fleet.is_active(vm())
    assert not fleet.is_active(vm(sessions=0))
    assert not fleet.is_active(vm(stale=True))
    assert not fleet.is_active(vm(group="broken"))
    assert not fleet.is_active(vm(group="stopped"))
    assert not fleet.is_active(vm(kind="pool", group="pool", sessions=0))
    assert fleet.is_active(vm(kind="work", group="work", sessions=None))
    assert not fleet.is_active(vm(kind="work", group="work", sessions=None, state="starting"))
    assert fleet.is_active(vm(kind="ci", group="ci", sessions=None))
    assert not fleet.is_active(vm(kind="ci", group="ci", sessions=None, state="starting"))
    assert not fleet.is_active(vm(kind="ci", group="stopped", sessions=None, state="stopped"))
    assert not fleet.is_active(vm(kind="ci", group="ci", sessions=None, stale=True))
    # ADR-1836: a running test VM carries work too, counted apart from the agent and ordinary work VMs
    assert fleet.is_active(vm(kind="test_run", group="test_run", sessions=None))
    assert not fleet.is_active(vm(kind="test_run", group="stopped", sessions=None, state="stopped"))
    work = vm(kind="work", group="work", sessions=None)
    tests = [vm(kind="ci", group="ci", sessions=None), vm(kind="test_run", group="test_run", sessions=None)]
    assert fleet.active_of([vm(sessions=3), work, vm(stale=True, sessions=5), *tests]) == {
        "sessions": 3,
        "vms": 2,
        "tests": 2,
    }
    assert fleet.active_of([]) == {"sessions": 0, "vms": 0, "tests": 0}


def test_test_vms_are_named_by_their_recorded_purpose_and_counted_apart(watch: Watch) -> None:
    """ADR-1836: a work VM `hub.test_vm` names with its session is of the kind `ci` or `test_run` whatever its state,
    with its actual vCPUs; a work VM without that row stays `work` (no kind from a size or a name), one of another
    session with the same ID too; a test VM whose newest sample says it ended is listed no more. The summary counts
    every VM once and the test VMs apart from the active ordinary work."""
    reader = admin(watch)
    ids = scene(watch)
    session = ids["session"]
    test, check, ended, borrowed = "wvm-44444444", "wvm-55555555", "wvm-66666666", "wvm-77777777"
    watch.sample("workvm", test, watch.own, session=session, cpus=8)
    watch.sample("workvm", check, watch.own, session=session, state="stopped", cpus=4)
    watch.sample("workvm", ended, watch.own, session=session, state="deleted", cpus=2)
    watch.sample("workvm", borrowed, watch.own, session=session, cpus=16)  # large, but no test VM
    other = watch.session(watch.own, watch.mine.default_wg)[1]
    for vm_id, owner, purpose in (
        (test, session, "test_run"),
        (check, session, "ci"),
        (ended, session, "test_run"),
        (borrowed, other, "ci"),
    ):
        watch.desk.execute(
            "INSERT INTO hub.test_vm (vm_id, session_id, purpose, device_id, cpus, first_seen_at)"
            " VALUES (%s, %s, %s, %s, 1, now())",
            vm_id,
            owner,
            purpose,
            watch.own.id,
        )
    found = read(reader, extensions={"contract": True})
    vms = {item["vm_id"]: item for item in found["vms"]}
    assert (vms[test]["kind"], vms[test]["group"], vms[test]["size"]["cpus"]) == ("test_run", "test_run", 8)
    assert (vms[check]["kind"], vms[check]["group"], vms[check]["size"]["cpus"]) == ("ci", "stopped", 4)
    assert (vms[borrowed]["kind"], vms[borrowed]["group"]) == ("work", "work")
    assert vms[WVM]["kind"] == "work"
    assert ended not in vms
    own = {item["device_id"]: item for item in found["devices"]}[watch.own.id]
    assert (own["group_counts"]["test_run"], own["group_counts"]["ci"]) == (1, 0)
    # the agent VM with its session and the two running ordinary work VMs; the running test VM apart
    assert own["active"] == {"sessions": 1, "vms": 3, "tests": 1}
    summary = found["summary"]
    assert summary["vms"] == len(found["vms"])
    assert summary["test_vms"] == {"ci": 1, "test_run": 1}
    assert summary["active_test_vms"] == {"ci": 0, "test_run": 1}
    assert summary["active_vms"] == sum(item["active"]["vms"] for item in found["devices"])
    assert summary["groups"]["test_run"] == 1
    assert sum(summary["groups"].values()) == summary["vms"]
    # the cut answer counts in the database by the same rules
    with watch.hub.pool.connection() as connection:
        counted = fleet._summary(connection, watch.now(), 60)
    assert {key: counted[key] for key in ("test_vms", "active_test_vms", "groups", "active_vms")} == {
        key: summary[key] for key in ("test_vms", "active_test_vms", "groups", "active_vms")
    }


def test_a_confirmed_deletion_retires_a_work_vm_at_once_and_nothing_else_does(watch: Watch) -> None:
    """Task 01a297b9: an ordinary work VM whose runner confirmed its deletion (its newest sample is `deleted`) is
    listed and counted no more at once, not 15 minutes later - also when an older `running` sample arrives after it,
    and when the `deleted` sample comes twice (a runner restart). A running, a stopped (paused) and a silent work VM
    (its runner offline: unreachable or unknown) stay listed; the silent one stale and not active. Each listed VM
    counts once, in the lists and in the database's count alike."""
    reader = admin(watch)
    session = scene(watch)["session"]
    gone, late, twice, silent = "wvm-d0000001", "wvm-d0000002", "wvm-d0000003", "wvm-d0000004"
    watch.sample("workvm", gone, watch.own, age=30, session=session, cpus=1)
    watch.sample("workvm", gone, watch.own, age=10, session=session, state="deleted", cpus=1)
    watch.sample("workvm", late, watch.own, age=10, session=session, state="deleted", cpus=1)
    watch.sample("workvm", late, watch.own, age=40, session=session, cpus=1)  # delivered after the deletion
    watch.sample("workvm", twice, watch.own, age=30, session=session, cpus=1)
    watch.sample("workvm", twice, watch.own, age=20, session=session, state="deleted", cpus=1)
    watch.sample("workvm", twice, watch.own, age=5, session=session, state="deleted", cpus=1)  # repeated
    watch.sample("workvm", silent, watch.own, age=300, session=session, cpus=1)
    found = read(reader, extensions={"contract": True})
    vms = {item["vm_id"]: item for item in found["vms"]}
    assert not {gone, late, twice} & set(vms)
    assert (vms[silent]["state"], vms[silent]["stale"], vms[silent]["group"]) == ("running", True, "work")
    assert (vms[WVM]["state"], vms[WVM]["stale"]) == ("running", False)
    assert vms[STOPPED_WVM]["group"] == "stopped"
    assert len(found["vms"]) == len(vms)  # no VM twice
    own = {item["device_id"]: item for item in found["devices"]}[watch.own.id]
    assert own["active"]["vms"] == 2  # the agent VM with its session and the running work VM; not the silent one
    summary = found["summary"]
    assert summary["vms"] == len(found["vms"])
    assert sum(summary["groups"].values()) == summary["vms"]
    with watch.hub.pool.connection() as connection:
        counted = fleet._summary(connection, watch.now(), 60)
    assert {key: counted[key] for key in ("vms", "groups", "active_vms")} == {
        key: summary[key] for key in ("vms", "groups", "active_vms")
    }


def test_an_org_that_is_not_private_has_no_owner(watch: Watch) -> None:
    reader = admin(watch)
    watch.desk.execute("UPDATE hub.org SET private = false WHERE id = %s", watch.other.id)
    orgs = {item["org_id"]: item for item in read(reader)["orgs"]}
    assert orgs[watch.other.id] == {"org_id": watch.other.id, "private": False, "owner_id": None}


def test_the_lists_are_cut_at_their_caps(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    reader = admin(watch)
    for device in (watch.own, watch.shared):  # whichever device is the newest enrolment, it has two VMs
        watch.vm(device, watch.mine.default_wg)
        watch.vm(device, watch.mine.default_wg)
    monkeypatch.setattr(fleet, "DEVICES_MAX", 1)
    monkeypatch.setattr(fleet, "VMS_MAX", 1)
    monkeypatch.setattr(fleet, "ORGS_MAX", 1)
    found = read(reader)
    assert (len(found["devices"]), found["devices_truncated"]) == (1, True)
    assert (len(found["vms"]), found["vms_truncated"]) == (1, True)
    assert (len(found["orgs"]), found["orgs_truncated"]) == (1, True)
    # the cut keeps the orgs in the answer's order: the one left is named by the device listed first
    first = found["devices"][0]
    named = [vm["org_id"] for vm in found["vms"] if vm["device_id"] == first["device_id"]]
    assert found["orgs"][0]["org_id"] in [first["owner_org"], *first["org_ids"], *named]


def test_the_orgs_of_a_device_are_cut_with_a_flag(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-086 section 2: a platform device that serves more orgs than `ORG_IDS_MAX` lists the first ones, ascending,
    and says it was cut; a device within the cap has no flag."""
    reader = admin(watch)
    monkeypatch.setattr(fleet, "ORG_IDS_MAX", 1)
    devices = {item["device_id"]: item for item in read(reader)["devices"]}
    shared, own = devices[watch.shared.id], devices[watch.own.id]
    assert (shared["org_ids"], shared["org_ids_truncated"]) == ([min(watch.mine.id, watch.other.id)], True)
    assert own["org_ids"] == [watch.mine.id]
    assert "org_ids_truncated" not in own


def test_each_vm_read_is_bounded(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-086 section 2: both VM reads stop after `VMS_MAX + 1` rows; a cut of either one, or of both lists
    together, says so."""
    _, session = watch.session(watch.own, watch.mine.default_wg)
    devices = [watch.own.id, watch.shared.id]
    monkeypatch.setattr(fleet, "VMS_MAX", 1)
    with watch.hub.pool.connection() as connection:
        watch.vm(watch.own, watch.mine.default_wg)
        assert fleet._vms(connection, devices, watch.now())[1] is False
        watch.sample("workvm", WVM, watch.own, session=session)
        found, cut = fleet._vms(connection, devices, watch.now())
        assert (len(found), cut) == (2, False)  # each read within its cap; the answer cuts the two together
        watch.sample("workvm", STOPPED_WVM, watch.own, session=session)
        assert fleet._vms(connection, devices, watch.now())[1] is True  # the work VM read was cut
        watch.vm(watch.own, watch.mine.default_wg)
        found, cut = fleet._vms(connection, devices, watch.now())
        assert (len([vm for vm in found if vm["kind"] == "agent"]), cut) == (1, True)
    reader = admin(watch)
    assert read(reader)["vms_truncated"] is True


def test_the_vm_read_is_cut_in_the_order_of_the_answer(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """A cut inside one device keeps its agent VMs before its pool VMs, as the answer orders them, also when a pool
    VM has the smaller ID."""
    agent, pool = "vm-ffffff01", "vm-00000001"
    watch.desk.execute("UPDATE hub.vm SET id = %s WHERE id = %s", agent, watch.vm(watch.own, watch.mine.default_wg))
    watch.desk.execute("UPDATE hub.vm SET id = %s WHERE id = %s", pool, watch.vm(watch.own, None, "pool"))
    monkeypatch.setattr(fleet, "VMS_MAX", 1)
    with watch.hub.pool.connection() as connection:
        found, cut = fleet._vms(connection, [watch.own.id], watch.now())
    assert ([vm["vm_id"] for vm in found], cut) == ([agent], True)
    assert pool not in {vm["vm_id"] for vm in found}


def test_the_combined_vms_are_cut(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    reader = admin(watch)
    _, session = watch.session(watch.own, watch.mine.default_wg)
    watch.vm(watch.own, watch.mine.default_wg)
    watch.sample("workvm", WVM, watch.own, session=session)
    monkeypatch.setattr(fleet, "VMS_MAX", 1)
    found = read(reader)
    assert (len(found["vms"]), found["vms_truncated"]) == (1, True)


@pytest.mark.parametrize("cut", [False, True])
def test_the_central_executor_is_no_device_of_the_list(
    watch: Watch, monkeypatch: pytest.MonkeyPatch, cut: bool
) -> None:
    """The owner's words of 2026-12-21, "in der geräteliste hat eine vm nichts verloren": the central executor's host (a
    VM on the hub host) is in no list and no total of the answer - neither one whose runner announced
    `host.central_executor` (paused as in production, with a VM row and a work VM sample) nor one a stored central
    certificate names. The same when the database counts the summary of an answer that cut a list (`cut`)."""
    assert CENTRAL_HOST == "host.central_executor"  # the runner's token (`agent_runner.sync.ws.CENTRAL_HOST`)
    reader = admin(watch)
    before = read(reader)
    executor = watch.world.device("platform")
    named = watch.world.device("platform")
    watch.desk.execute(
        "UPDATE hub.device SET features = array_append(features, %s), placement_paused_at = now(),"
        " placement_paused_by = %s, placement_pause_reason = 'Hub central executor only',"
        " name_hint = 'Apple Inc. Apple Virtualization Generic Platform' WHERE id = %s",
        CENTRAL_HOST,
        reader.id,
        executor.id,
    )
    watch.desk.set_capacity(executor, {**M6, "cpus": 8, "memory_total_mib": 16384})  # counts in no hardware total
    watch.desk.execute(
        "INSERT INTO hub.central_certificate (device_id, seq, sig, created_at) VALUES (%s, 0, %s, now())",
        named.id,
        bytes(64),
    )
    session = watch.session(watch.own, watch.mine.default_wg)[1]
    for device in (executor, named):
        watch.vm(device, None, "pool")
        watch.sample("device", device.id, device)
    watch.sample("workvm", "wvm-44444444", executor, session=session)
    if cut:
        monkeypatch.setattr(fleet, "DEVICES_MAX", 1)
    found = read(reader)
    assert {executor.id, named.id}.isdisjoint(item["device_id"] for item in found["devices"])
    assert {executor.id, named.id}.isdisjoint(item["device_id"] for item in found["vms"])
    assert ("devices_truncated" in found) == cut
    summary, earlier = found["summary"], before["summary"]
    assert (summary["devices"], summary["paused"]) == (earlier["devices"], earlier["paused"])
    assert summary["vms"] == earlier["vms"]
    assert found["hardware_total"]["devices"] == len(found["devices"])
    if not cut:
        assert found["hardware_total"] == before["hardware_total"]
    with watch.hub.pool.connection() as connection:
        assert fleet._summary(connection, watch.now(), watch.hub.config.device_online_seconds) == summary
        # the route's VM reads pick their devices themselves (`fleet.of_devices` with None): they leave the hosts out
        # as the device read does, also when the list is cut, so they read the VMs of exactly the listed devices
        hidden = fleet.central_hosts(connection)
        assert set(hidden) == {executor.id, named.id}
        listed = [item["device_id"] for item in found["devices"]]
        now = watch.now()
        for by_ids, by_query in (
            (fleet.agent_vms(connection, listed), fleet.agent_vms(connection, None, hidden)),
            (fleet.work_vms(connection, listed, now), fleet.work_vms(connection, None, now, hidden)),
        ):
            assert [vm["vm_id"] for vm in by_query[0]] == [vm["vm_id"] for vm in by_ids[0]]


def test_a_device_named_after_its_hardware(watch: Watch) -> None:
    reader = admin(watch)
    watch.desk.execute("UPDATE hub.device SET name_hint = 'Mac Studio M5 Ultra' WHERE id = %s", watch.own.id)
    devices = {item["device_id"]: item for item in read(reader)["devices"]}
    assert devices[watch.own.id]["name_hint"] == "Mac Studio M5 Ultra"
    assert "name_hint" not in devices[watch.shared.id]


def test_an_empty_platform(hub: Any) -> None:
    """Without any device every list is empty (the queries need no device)."""
    with hub.pool.connection() as connection:
        assert fleet._vms(connection, [], hub.clock()) == ([], False)
        assert fleet._orgs(connection, [None]) == ([], False)
