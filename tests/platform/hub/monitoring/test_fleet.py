"""U-HUB-fleet: the platform overview of every device and VM for platform admins (`GET /v1/platform/fleet`, 03-api.md
section 4.11, 08-monitoring.md section 6.2): only holders of the platform role `operator` or `inviter` read it (the
switch `open_platform_invites` grants nothing), every read is in the audit, it lists the devices of every org with
presence, version, capacity and the newest sample, their workgroup, pool, work, stopped and broken VMs with size,
org, workgroup and sessions, and the orgs they name - IDs and operational values only, never a name or a task."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import logging
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.device.features import CENTRAL_HOST, LOG_POLICY
from agent_hub.health import restarts
from agent_hub.images.store import DEVICE_FEATURE
from agent_hub.monitoring.read import STALE_SECONDS
from agent_hub.platform import fleet, fleet_pages, fleet_state, fleet_steps, fleet_store, routes
from agent_hub.scheduler import health, occupancy
from agent_hub.scheduler.core import LOAD_KEYS
from agent_hub.scheduler.load import OCCUPYING
from agent_hub.vmswitch import held
from agent_runner.sync import ws as runner_ws
from tests.platform.hub.conftest import HubDatabase, start_hub
from tests.platform.hub.fleet_beat import builds, built, idle, laid
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_overview import ROOMY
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
    """The answer once a build that began after the test's changes is stored (`fleet_beat.built`)."""
    built(user.browser)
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
    # HOST-CPU-SPLIT: its sample is ten minutes old: it stays in `latest` with its time, and no figure comes from it
    assert shared["latest"]["cpu_ratio"] == 0.5
    assert (shared["cpu_share"], shared["cpu_split"], shared["disk_free_bytes"]) == (None, None, None)
    assert shared["free_shares"] == {"cpu": None, "memory": None, "disk": None}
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
    # HOST-CPU-SPLIT: the sums of the one device that is online, fresh and measured the parts
    for key in ("cpu_vms_cores", "cpu_platform_cores", "cpu_rest_cores", "cpu_split_devices"):
        assert found["hardware_total"][key] == fixture["hardware_total"][key], key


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
    watch.sample("device", watch.own.id, watch.own, age=1, cpu_ratio=9.0, cpu_vm_ratio=4.5, cpu_platform_ratio=2.0)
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
    # `free_shares`: what the shares of the sample leave free, 0.75 each (FLEET-FREE-CAPACITY)
    for key in ("capacity_low", "capacity_reasons", "memory_use", "free_shares", "cpu_split"):
        assert own[key] == fixture["devices"][0][key], key
    assert devices[watch.shared.id]["cpu_share"] is None  # its sample is stale: none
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
        "test_vms_total": 0,
        "active_test_vms": {"ci": 0, "test_run": 0},
        # the VMs per group of the uncut lists: what the devices' `group_counts` add up to
        "groups": {group: sum(item["group_counts"][group] for item in found["devices"]) for group in fleet.GROUPS},
        # ADR-3035: the devices per state of the uncut lists
        "states": fleet_state.counts_of(found["devices"]),
        # FLEET-SUMMARY-TOTALS: the listed devices the hub flags as low on capacity
        "capacity_low": sum(1 for item in found["devices"] if item["capacity_low"]),
        # FLEET-FREE-CAPACITY: the listed devices usable by their state
        "usable": fleet_state.usable_of(found["devices"]),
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


NO_SPLIT = {"cpu_vms_cores": None, "cpu_platform_cores": None, "cpu_rest_cores": None, "cpu_split_devices": 0}
"""The sums of `cpu_split` while no device counts in them."""


def test_the_split_of_a_device_names_what_used_its_cores() -> None:
    """HOST-CPU-SPLIT: `rest` is the whole less the two parts and never below 0; without the whole or one part there is
    no split, never a part shown as 0."""
    sample = {"cpu_ratio": 4.65}
    assert fleet.cpu_split(sample, 3.0, 1.25) == {"vms": 3.0, "platform": 1.25, "rest": 0.4}
    assert fleet.cpu_split(sample, 3.9, 1.25) == {"vms": 3.9, "platform": 1.25, "rest": 0.0}
    assert fleet.cpu_split(sample, 0.0, 0.0) == {"vms": 0.0, "platform": 0.0, "rest": 4.65}
    assert fleet.cpu_split(sample, None, 1.25) is None
    assert fleet.cpu_split(sample, 3.0, None) is None
    assert fleet.cpu_split({"cpu_ratio": None}, 3.0, 1.25) is None
    assert fleet.cpu_split(None) is None


def test_the_sums_of_the_split_count_the_fresh_devices_that_measured_it() -> None:
    """HOST-CPU-SPLIT: an offline device, one with a stale sample and one without a split add nothing and are not
    counted; what is left after a retirement is the sum of the others, without the noise of a subtraction."""

    def device(split: dict[str, float] | None, *, online: bool = True, stale: bool = False) -> dict[str, Any]:
        return {"capacity": {}, "cpu_split": split, "online": online, "stale": stale}

    one, two = {"vms": 0.3, "platform": 0.1, "rest": 0.2}, {"vms": 0.1, "platform": 0.2, "rest": 0.1}
    listed = [device(one), device(two), device(None), device(one, online=False), device(one, stale=True)]
    total = fleet.hardware_total(listed)
    assert {name: total[name] for name in NO_SPLIT} == {
        "cpu_vms_cores": 0.4,
        "cpu_platform_cores": 0.3,
        "cpu_rest_cores": 0.3,
        "cpu_split_devices": 2,
    }
    assert NO_SPLIT.items() <= fleet.hardware_total(listed[2:]).items()
    assert fleet._less(total, fleet.hardware_total(listed[:1])) == fleet.hardware_total(listed[1:])


def test_a_sum_in_cores_less_a_part_is_never_below_zero() -> None:
    """HOST-CPU-SPLIT: the noise of a subtraction is 0, never `-0.0`, which an answer would show; a whole number stays
    one and may fall below 0, as the change of a count does (`figures_after`)."""
    noise = 0.3 - (0.1 + 0.2)
    assert noise < 0
    assert str(round(noise, fleet.CORE_DECIMALS)) == "-0.0"  # what the sum was before
    left = fleet._less({"a": 0.3, "b": 1.0, "c": 1, "d": None}, {"a": 0.1 + 0.2, "b": 1.5, "c": 2, "d": None})
    assert str(left) == "{'a': 0.0, 'b': 0.0, 'c': -1, 'd': None}"


@pytest.mark.parametrize("cut", [False, True])
def test_an_older_runner_and_a_stale_sample_give_no_split(
    watch: Watch, monkeypatch: pytest.MonkeyPatch, cut: bool
) -> None:
    """HOST-CPU-SPLIT: a stale sample gives null although it measured the parts, a fresh one without them null, and a
    fresh one with them the split; the sums and the `summary` leave the stale one out alike, whether the lists are whole
    (`summary_of`) or the database counts (`_summary`). Each step is a newer sample than the one before."""
    reader = admin(watch)
    if cut:
        monkeypatch.setattr(fleet, "VMS_MAX", 1)
    agent = watch.vm(watch.own, watch.mine.default_wg)
    watch.vm(watch.own, watch.mine.default_wg)

    def own(age: float, **values: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        watch.sample("device", watch.own.id, watch.own, age=age, cpu_ratio=4.0, **values)
        watch.sample("vm", agent, watch.own, age=age, memory=MEMORY)
        found = read(reader)
        assert found.get("vms_truncated", False) is cut
        return next(item for item in found["devices"] if item["device_id"] == watch.own.id), found

    parts = {"cpu_vm_ratio": 2.5, "cpu_platform_ratio": 1.0}
    device, found = own(STALE_SECONDS + 30, **parts)
    assert (device["stale"], device["latest"]["cpu_ratio"]) == (True, 4.0)
    assert (device["cpu_split"], device["cpu_share"], device["disk_free_bytes"]) == (None, None, None)
    assert NO_SPLIT.items() <= found["hardware_total"].items()
    assert (found["hardware_total"]["disk_devices"], found["summary"]["memory_alarms"]) == (0, 0)
    device, found = own(5)
    assert (device["cpu_split"], found["hardware_total"]["cpu_split_devices"]) == (None, 0)
    assert found["summary"]["memory_alarms"] == 1
    device, found = own(1, **parts)
    assert device["cpu_split"] == {"vms": 2.5, "platform": 1.0, "rest": 0.5}
    assert (found["hardware_total"]["cpu_split_devices"], found["hardware_total"]["disk_devices"]) == (1, 1)
    assert not {"cpu_vm_ratio", "cpu_platform_ratio"} & set(device["latest"])


def test_the_hardware_total_sums_the_cores_and_ram_of_the_listed_devices() -> None:
    """`hardware_total`: the logical CPUs and the installed RAM of the listed devices, each summed over the devices that
    reported it above zero; a device without a figure (or a malformed one, which `Capacity.of` makes 0) adds nothing
    and is not counted, and a sum is null while no device reported it. The owner's nine devices: 212 logical cores and
    1376 GiB."""
    pairs = [(28, 96), (28, 96), (18, 64), (18, 64), (18, 128), (18, 128), (12, 32), (36, 256), (36, 512)]
    nine = [{"capacity": {"cpus": cpus, "memory_total_mib": gib * 1024}} for cpus, gib in pairs]
    no_disk = {"disk_total_bytes": None, "disk_free_bytes": None, "disk_devices": 0, **NO_SPLIT}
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
    sample is stale adds nothing and is not counted, so "reported by N of M devices" shows it. An offline device keeps
    its own `disk_free_bytes` while its newest sample is fresh; the row of a stale one has none (HOST-CPU-SPLIT), and
    the sum leaves it out even where a row names one."""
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
        counted = fleet._summary(
            connection, watch.now(), watch.hub.config.device_online_seconds, listed=found["devices"]
        )
    assert found["summary"] == counted == fleet.summary_of(found["devices"], found["vms"])
    assert (counted["memory_alarms"], counted["paused"], counted["groups"]["ci"]) == (1, 1, 1)
    # ADR-3035: one state per device, the states adding up to the devices
    assert counted["states"]["paused"] == 1
    assert sum(counted["states"].values()) == counted["devices"] == len(found["devices"])


ROUTE = "/v1/platform/fleet"


class HeldBuild:
    """The build of the answer (`routes._fleet_build`, which the builder calls by its name) held until `released`:
    counts its calls, signals each start and raises `fail` once (`install` puts it in place)."""

    def __init__(self) -> None:
        self.calls = 0
        self.started = threading.Event()
        self.released = threading.Event()
        self.fail: Exception | None = None
        self.real = routes._fleet_build

    def __call__(self, context: Any, connection: Any, now: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        self.calls += 1
        self.started.set()
        assert self.released.wait(30), "the held build was never released"
        if self.fail is not None:
            failure, self.fail = self.fail, None
            raise failure
        return self.real(context, connection, now)

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(routes, "_fleet_build", self)


def stored_row(watch: Watch) -> tuple[Any, ...] | None:
    """The row of the stored answer: when the newest build began, whether a reader asked since, when it was built."""
    with watch.hub.pool.connection() as connection:
        row = connection.execute("SELECT began_at, wanted, built_at FROM hub.fleet_answer").fetchone()
    return None if row is None else tuple(row)


def settled(user: Actor, timeout: float = 30.0, *, end: bool = True) -> fleet_store.Builds:
    """The app's builder once its task ended: no reader asks any more, and no build runs. With `end` the span of the
    last read ends now (`fleet_beat.idle`), else the builder ends by itself when the span is over."""
    if end:
        idle(user.browser)
    deadline = time.monotonic() + timeout
    while True:
        found = builds(user.browser)
        assert found is not None, "nobody read the fleet yet"
        if found._task is None or found._task.done():
            return found
        assert time.monotonic() < deadline, "the builder did not end"
        time.sleep(0.01)


def test_nothing_is_built_without_a_reader_and_the_first_read_asks_for_it(watch: Watch) -> None:
    """ADR-1191 sections 4 and 7 (`agent_hub.platform.fleet_store`): a hub nobody reads the fleet from builds nothing;
    the first read of a database finds no answer, gets `503 unavailable` with `Retry-After: 1` and has asked for the
    first build; once readers stop, the builder ends and builds nothing more."""
    reader = admin(watch)
    scene(watch)
    time.sleep(fleet_store.TICK_SECONDS + 0.2)
    assert (stored_row(watch), builds(reader.browser)) == (None, None)
    refused(watch.member)  # a caller without the right asks for nothing
    assert (stored_row(watch), builds(reader.browser)) == (None, None)
    first = reader.browser.get(ROUTE)
    assert (first.status_code, first.json()["error"], first.headers["retry-after"]) == (503, "unavailable", "1")
    time.sleep(1.0)  # the reader's `Retry-After`: its read asked for the first build, which is stored by then
    assert reader.browser.get(ROUTE).status_code == 200
    found = read(reader)
    assert found["devices"]
    assert found["outdated"] is False
    assert found["built_at"] == format_time(watch.hub.clock())
    builder = settled(reader)
    row, stored = stored_row(watch), builder.stored
    assert row is not None
    assert row[1] is False  # no reader asked since the newest build began
    time.sleep(fleet_store.TICK_SECONDS + 0.5)
    assert (stored_row(watch), builder.stored) == (row, stored)  # no reader, no build


def test_readers_get_the_stored_answer_at_once_while_a_build_runs(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read never waits for a build: while one runs, every platform admin gets the answer stored last at once, and a
    caller without the right is refused at once; the read during the build asked for the next one."""
    first, second = admin(watch), admin(watch, "inviter")
    scene(watch)
    before = read(first)
    settled(first)
    held = HeldBuild()
    held.install(monkeypatch)
    try:
        assert first.browser.get(ROUTE).status_code == 200  # asks: the next build begins and is held
        assert held.started.wait(30)
        during = second.browser.get(ROUTE)
        assert during.status_code == 200
        assert during.json()["devices"] == before["devices"]
        refused(watch.member)
    finally:
        held.released.set()
    settled(first)
    assert held.calls >= 1
    assert read(second)["devices"] == before["devices"]


def test_one_build_at_a_time_and_at_most_one_a_second_across_builders(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The builders of every hub process on one database build one at a time (the session advisory lock
    `fleet_store.LOCK_KEY`) and begin at most once a second by the database's clock: a second builder - another
    process's - finds the lock taken while a build runs, waits for the second to pass after it, and then builds."""
    reader = admin(watch)
    read(reader)
    settled(reader)
    context = watch.hub.app.state.hub
    other = fleet_store.Builds(
        watch.hub.pool, watch.hub.clock, lambda connection, now: routes._fleet_build(context, connection, now)
    )
    held = HeldBuild()
    held.install(monkeypatch)
    try:
        assert reader.browser.get(ROUTE).status_code == 200
        assert held.started.wait(30)
        assert other._step("read") == ("busy", fleet_store.TICK_SECONDS)  # the sign stands, the build is the other's
    finally:
        held.released.set()
    settled(reader)
    row = stored_row(watch)
    assert row is not None
    outcome, wait = other._step("read")
    if outcome == "wait":
        assert 0 < wait <= fleet_store.TICK_SECONDS
        time.sleep(wait)
        outcome, wait = other._step("none")
    assert (outcome, wait) == ("built", 0.0)
    after = stored_row(watch)
    assert after is not None
    assert after[0] - row[0] >= timedelta(seconds=fleet_store.TICK_SECONDS)


def test_a_failed_build_is_logged_and_readers_keep_the_answer_stored_before(
    watch: Watch, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    reader = admin(watch)
    before = read(reader)
    settled(reader)
    held = HeldBuild()
    held.fail = RuntimeError("the held build failed")
    held.released.set()
    held.install(monkeypatch)
    with caplog.at_level(logging.ERROR, logger="agent_hub.platform"):
        assert reader.browser.get(ROUTE).status_code == 200
        settled(reader)
        assert held.calls == 1
        assert "a build of the answer failed" in caplog.text
        kept = reader.browser.get(ROUTE)
    assert (kept.status_code, kept.json()["devices"]) == (200, before["devices"])
    assert read(reader)["devices"] == before["devices"]  # the next reader's build builds again
    assert held.calls >= 2


def test_an_outdated_answer_says_so_and_is_logged_once(
    watch: Watch, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    reader = admin(watch)
    before = read(reader)
    settled(reader)
    held = HeldBuild()
    held.install(monkeypatch)
    try:
        watch.hub.clock.advance(fleet_store.OUTDATED_SECONDS + 1)
        with caplog.at_level(logging.WARNING, logger="agent_hub.platform"):
            answers = [reader.browser.get(ROUTE).json() for _ in range(3)]
        assert [(found["outdated"], found["built_at"]) for found in answers] == [(True, before["built_at"])] * 3
        assert caplog.text.count("the stored answer is outdated") == 1
    finally:
        held.released.set()
    assert read(reader)["outdated"] is False


class CountedBuild:
    """The real build of the answer (`routes._fleet_build`, which the builders call by its name), each call's start
    (`time.monotonic`) and duration noted; with `fail` each call raises before it builds (`install` puts it in
    place)."""

    def __init__(self) -> None:
        self.starts: list[float] = []
        self.durations: list[float] = []
        self.fail = False
        self.real = routes._fleet_build

    def __call__(self, context: Any, connection: Any, now: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        begun = time.monotonic()
        self.starts.append(begun)
        if self.fail:
            raise RuntimeError("the counted build failed")
        try:
            return self.real(context, connection, now)
        finally:
            self.durations.append(time.monotonic() - begun)

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(routes, "_fleet_build", self)


def kept_for(monkeypatch: pytest.MonkeyPatch, keep: float, refresh: float, tick: float | None = None) -> None:
    """The span of a read, the age of the newest build at which a renewal builds, and the tick, in real seconds."""
    monkeypatch.setattr(fleet_store, "KEEP_SECONDS", keep)
    monkeypatch.setattr(fleet_store, "REFRESH_SECONDS", refresh)
    if tick is not None:
        monkeypatch.setattr(fleet_store, "TICK_SECONDS", tick)


def other_builder(watch: Watch) -> fleet_store.Builds:
    """A builder on the same database as the app's, as another hub process has one."""
    context = watch.hub.app.state.hub
    return fleet_store.Builds(
        watch.hub.pool, watch.hub.clock, lambda connection, now: routes._fleet_build(context, connection, now)
    )


def test_a_starting_hub_stores_an_answer_before_the_first_reader(watch: Watch) -> None:
    """`agent_hub.platform.fleet_store`, "Built at the start": a hub that runs its jobs builds the answer once when it
    starts serving, without any reader, and keeps nothing current after it; the first reader then gets `200` at once.
    A test hub runs no jobs (the other tests of this file: its first reader gets `503`)."""
    reader = admin(watch)
    scene(watch)
    assert stored_row(watch) is None
    hub = watch.hub
    with contextlib.contextmanager(start_hub)(hub.config, hub.pool, hub.clock, jobs=[], run_jobs=True) as started:
        builder: fleet_store.Builds = started.app.state.fleet_builds
        deadline = time.monotonic() + 30
        while builder._task is None or not builder._task.done():
            assert time.monotonic() < deadline, "the start build did not end"
            time.sleep(0.01)
        assert builder.stored > 0
        assert not builder.keeping()  # the start keeps nothing current: one build
        row = stored_row(watch)
        assert row is not None
        assert (row[1], row[2]) == (False, hub.clock())  # built for the hub's time, no sign left
        first = reader.browser.get(ROUTE)
        assert first.status_code == 200, first.text
        assert (first.json()["built_at"], first.json()["outdated"]) == (format_time(hub.clock()), False)


SERVED_KEEP = fleet_store.KEEP_SECONDS
"""The span of the served hub, read when this module is imported (a test hub keeps none, the fixture
`fleet_read_once`)."""
SERVED_REFRESH = fleet_store.REFRESH_SECONDS
SERVED_TICK = fleet_store.TICK_SECONDS
SCALE = 5.0
"""The poll test's hub clock runs this many times faster than real time, and the builder's spans and tick are this
many times shorter: in the hub's time everything is as in production, a poll every 15 s included."""
POLL_SECONDS = 15.0
"""How often the web page reads the platform overview (06-web.md section 7.6)."""
BUILD_MARGIN = 1.0
"""Seconds of the hub's time beside the build itself for the step that begins it (thread, renewal, lock, claim)."""


def test_the_span_outlasts_a_poll_and_a_renewal_comes_before_an_answer_is_outdated() -> None:
    """The served hub's figures: a read keeps the answer current until after the next poll of the web page, and an
    answer `REFRESH_SECONDS` and one step old is no `outdated` one; the tick never holds a renewal back."""
    assert SERVED_KEEP > POLL_SECONDS
    assert SERVED_TICK <= SERVED_REFRESH < fleet_store.OUTDATED_SECONDS - BUILD_MARGIN


def test_a_reader_who_polls_every_15_seconds_gets_a_current_answer_and_no_warning(
    watch: Watch, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """`agent_hub.platform.fleet_store`, "Kept current for readers": while a platform admin polls every 15 s, each
    answer was built at most `REFRESH_SECONDS` and one build before the request, is never `outdated`, and nothing is
    logged; after the span of the last read the builder ends by itself and builds nothing more. The real builder,
    renewals, claims and clocks, with the hub clock and the builder's seconds scaled by `SCALE`."""
    reader = admin(watch)
    scene(watch)
    read(reader)
    settled(reader)
    counted = CountedBuild()
    counted.install(monkeypatch)
    kept_for(monkeypatch, SERVED_KEEP / SCALE, SERVED_REFRESH / SCALE, SERVED_TICK / SCALE)
    clock = watch.hub.clock
    base: datetime = clock()
    begun = time.monotonic()

    def running(_clock: Any) -> datetime:
        return base + timedelta(seconds=(time.monotonic() - begun) * SCALE)

    monkeypatch.setattr(type(clock), "__call__", running)
    bound = 0.0
    with caplog.at_level(logging.WARNING, logger="agent_hub.platform"):
        for poll in range(4):
            if poll:
                time.sleep(POLL_SECONDS / SCALE)
            response = reader.browser.get(ROUTE)
            seen = clock()
            assert response.status_code == 200, response.text
            answer = response.json()
            age = (seen - datetime.fromisoformat(answer["built_at"])).total_seconds()
            bound = SERVED_REFRESH + max(counted.durations, default=0.0) * SCALE + BUILD_MARGIN
            assert answer["outdated"] is False, (poll, age)
            assert age <= bound, (poll, age, bound)
            slowest = max(counted.durations, default=0.0)
            print(
                f"fleet poll {poll}: answer {age:.2f} s old in the hub's time (bound {bound:.2f} s),"
                f" {len(counted.durations)} builds so far, the slowest {slowest * 1000:.1f} ms"
            )
    assert "the stored answer is outdated" not in caplog.text
    builder = settled(reader, timeout=fleet_store.KEEP_SECONDS + 5, end=False)  # the span ends by itself
    builds_then, row = len(counted.starts), stored_row(watch)
    time.sleep(3 * fleet_store.REFRESH_SECONDS)
    assert (len(counted.starts), stored_row(watch), builder._task is not None and builder._task.done()) == (
        builds_then,
        row,
        True,
    )


def test_the_first_read_after_a_pause_says_outdated_and_the_next_read_is_current(watch: Watch) -> None:
    """After a pause in reading the first read gets the answer stored last with its old `built_at` and `outdated`
    true, and has asked for a build at once: a read a second later gets the current answer."""
    reader = admin(watch)
    before = read(reader)
    builder = settled(reader)
    watch.hub.clock.advance(SERVED_KEEP + 60)
    time.sleep(fleet_store.TICK_SECONDS)  # the pause: the claim of the next build waits for no tick
    since = time.monotonic()
    late = reader.browser.get(ROUTE)
    assert late.status_code == 200
    assert (late.json()["outdated"], late.json()["built_at"]) == (True, before["built_at"])
    while builder.stored <= since:
        assert time.monotonic() < since + 1.0, "the read after a pause did not get a build within a second"
        time.sleep(0.01)
    fresh = reader.browser.get(ROUTE).json()
    assert (fresh["outdated"], fresh["built_at"]) == (False, format_time(watch.hub.clock()))


def test_the_first_read_after_a_build_takes_the_answer_its_builder_kept(watch: Watch) -> None:
    """`fleet_store.Builds._built`: the builder keeps the answer it stored as the copy of its process, so no request
    reads the bytes of that build from the database; the kept answer is the stored one."""
    reader = admin(watch)
    read(reader)
    settled(reader)
    app: Any = reader.browser.base.app
    copies = fleet_store.copies_of(app.state)
    held = copies.copy
    assert held is not None
    with watch.hub.pool.connection() as connection:
        found = connection.execute("SELECT seq, built_at, overview, pages FROM hub.fleet_answer").fetchone()
    assert found is not None
    assert (held.seq, held.built_at, held.answer, held.pages) == (found[0], found[1], bytes(found[2]), bytes(found[3]))
    stored = fleet_store.read(watch.hub.pool, UUID(reader.id), copies)
    assert stored is not None
    assert stored.copy is held


def test_a_row_written_anew_with_the_copys_number_is_served_anew(watch: Watch, migrated_db: HubDatabase) -> None:
    """`fleet_store.Copies`: a process's copy names its answer by `seq` and `built_at` together. When the row of
    `hub.fleet_answer` is deleted and written anew, `seq` starts again; once it reaches the number of the copy with
    another answer, the next read gets that answer, never the copy (matched by the number alone, it was served)."""
    reader = admin(watch)
    before = read(reader)
    settled(reader)
    app: Any = reader.browser.base.app
    held = fleet_store.copies_of(app.state).copy
    assert held is not None
    assert before["devices"]
    built_at = held.built_at + timedelta(seconds=1)
    with migrated_db.admin() as connection, connection.transaction():
        found = connection.execute("SELECT overview, checks::text, marks::text FROM hub.fleet_answer").fetchone()
        assert found is not None
        other = json.loads(bytes(found[0]))
        other["devices"] = []
        connection.execute("DELETE FROM hub.fleet_answer")
        # the row as the builders write it anew, once its number has counted up again to the one of the copy
        connection.execute(
            "INSERT INTO hub.fleet_answer (id, seq, began_at, wanted, built_at, overview, checks, marks, form)"
            " VALUES (1, %s, now(), false, %s, %s, %s::jsonb, %s::jsonb, %s)",
            (held.seq, built_at, fleet.encode(other), found[1], found[2], fleet_store.FORM),
        )
    response = reader.browser.get(ROUTE)
    assert response.status_code == 200, response.text
    assert (response.json()["devices"], response.json()["built_at"]) == ([], format_time(built_at))
    copy = fleet_store.copies_of(app.state).copy
    assert copy is not None
    assert (copy.seq, copy.built_at) == (held.seq, built_at)


@pytest.mark.parametrize("form", [0, fleet_store.FORM - 1])
def test_an_answer_of_another_form_is_never_served(watch: Watch, monkeypatch: pytest.MonkeyPatch, form: int) -> None:
    """After a release that changed the fields, the row still holds the answer of the release before (its form is
    another one). While the start build is pending or failed, a reader gets `503 unavailable` with `Retry-After: 1`,
    never that answer, also when the process holds a copy of it; the first build of this release replaces it."""
    reader = admin(watch)
    assert read(reader)["devices"]
    settled(reader)
    with monkeypatch.context() as patch:
        patch.setattr(fleet_store.Builds, "ask", lambda _self: None)  # no build comes
        assert reader.browser.get(ROUTE).status_code == 200
        watch.desk.execute("UPDATE hub.fleet_answer SET form = %s", form)
        response = reader.browser.get(ROUTE)
        assert (response.status_code, response.headers["retry-after"]) == (503, "1"), response.text
    assert read(reader)["devices"]
    settled(reader)
    with watch.hub.pool.connection() as connection:
        assert connection.execute("SELECT form FROM hub.fleet_answer").fetchone() == (fleet_store.FORM,)


def closed(watch: Watch, reader: Actor, device: str) -> None:
    """`device` closed for new sessions by an operator, after the build of the stored answer."""
    watch.desk.execute(
        "UPDATE hub.device SET placement_paused_at = now(), placement_paused_by = %s,"
        " placement_pause_reason = 'maintenance' WHERE id = %s",
        reader.id,
        device,
    )
    laid(reader.browser)


def test_the_release_before_never_reads_an_answer_with_the_usable_devices(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #3811, point 2: the hub of the release before reads the form 2 alone and fails on a summary with
    `usable` once a device changed, so it must find no answer of this release: `503 unavailable`, not a failure."""
    reader = admin(watch)
    assert "usable" in read(reader)["summary"]
    settled(reader)
    monkeypatch.setattr(fleet_store.Builds, "ask", lambda _self: None)
    own = f"f.form = {fleet_store.FORM}"
    assert fleet_store.READ_SQL.count(own) == 1
    monkeypatch.setattr(fleet_store, "READ_SQL", fleet_store.READ_SQL.replace(own, "f.form = 2"))
    closed(watch, reader, watch.own.id)
    assert reader.browser.get(ROUTE).status_code == 503


def test_no_request_counts_what_an_operator_changed(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """KONZEPT E-101: the hub counts the figures and the totals an operator's change moves once, when it lays the change
    over the stored answer (`fleet_store.lay`); no request counts one, not even to drop it (Review 2 of #3854). The next
    build stores the same numbers."""
    reader = admin(watch)
    before = read(reader)["summary"]
    settled(reader)
    counted: list[str] = []

    def counting(name: str, real: Callable[..., Any]) -> Callable[..., Any]:
        def count(*given: Any, **named: Any) -> Any:
            counted.append(name)
            return real(*given, **named)

        return count

    with monkeypatch.context() as patch:
        patch.setattr(fleet_store.Builds, "ask", lambda _self: None)  # no build comes
        for module, name in ((fleet_state, "usable_of"), (fleet, "figures_after"), (fleet_pages, "_totals")):
            patch.setattr(module, name, counting(name, getattr(module, name)))
        assert reader.browser.get(ROUTE).json()["summary"] == before
        assert counted == []
        closed(watch, reader, watch.own.id)
        assert set(counted) == {"usable_of", "figures_after", "_totals"}
        counted.clear()
        paths = ("", "?part=summary", "?limit=1", "?part=overview&limit=1", f"?part=devices&device={watch.own.id}")
        for path in paths:
            found = reader.browser.get(ROUTE + path).json()
            if "summary" in found:
                figures = found["summary"]["paused"], found["summary"]["usable"]
                assert figures == (before["paused"] + 1, before["usable"] - 1), path
            else:
                assert found["total"] == 1, path
        assert counted == []
    after = read(reader)["summary"]
    assert (after["paused"], after["usable"]) == (before["paused"] + 1, before["usable"] - 1)


def test_a_change_during_a_build_is_laid_over_its_answer(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """The build's snapshot is from before the change and the change is laid over the answer before it: the store of
    the build finds the change itself (`fleet_store.store`). Once the change is taken back, nothing is laid over."""
    reader = admin(watch)
    read(reader)
    settled(reader)
    marks = fleet.raw_marks

    def late(connection: Any, devices: Any) -> str:
        found = marks(connection, devices)
        closed(watch, reader, watch.own.id)  # committed after the snapshot, before the store
        return found

    moved = "SELECT moved IS NOT NULL FROM hub.fleet_answer"
    with monkeypatch.context() as patch:
        patch.setattr(fleet, "raw_marks", late)
        built(reader.browser)
        settled(reader)
    with watch.hub.pool.connection() as connection:
        assert connection.execute(moved).fetchone() == (True,)
    monkeypatch.setattr(fleet_store.Builds, "ask", lambda _self: None)
    own = next(item for item in reader.browser.get(ROUTE).json()["devices"] if item["device_id"] == watch.own.id)
    assert own["pause"]["reason"] == "maintenance"
    watch.desk.execute(
        "UPDATE hub.device SET placement_paused_at = NULL, placement_paused_by = NULL, placement_pause_reason = NULL"
        " WHERE id = %s",
        watch.own.id,
    )
    laid(reader.browser)
    with watch.hub.pool.connection() as connection:
        assert connection.execute(moved).fetchone() == (False,)


def test_another_process_lays_a_change_over_the_answer_it_never_read(watch: Watch) -> None:
    """`fleet_store.lay` without a copy of the stored answer reads it before it takes the row's lock and keeps it;
    without a stored answer of this release's form it does nothing."""
    reader = admin(watch)
    empty = fleet_store.Copies()
    fleet_store.lay(watch.hub.pool, empty)  # nothing is stored yet
    assert empty.copy is None
    read(reader)
    settled(reader)
    closed(watch, reader, watch.own.id)
    copies = fleet_store.Copies()
    fleet_store.lay(watch.hub.pool, copies)
    app: Any = reader.browser.base.app
    held = fleet_store.copies_of(app.state).copy
    assert held is not None
    assert copies.copy is not None
    assert (copies.copy.seq, copies.copy.answer, copies.copy.pages) == (held.seq, held.answer, held.pages)


def test_a_failed_lay_keeps_the_change(
    watch: Watch, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The operator's change is committed when the hub lays it over the stored answer: a failure there is logged and the
    change stands. No read shows the figures from before it, whole or in parts: each gets `503 unavailable` with
    `Retry-After: 1` until the next build, which shows the change (Review 2 of #4444)."""
    reader = admin(watch)
    before = read(reader)["summary"]["paused"]
    settled(reader)

    def broken(_pool: Any, _copies: Any) -> None:
        raise RuntimeError("no database")

    path = f"/v1/platform/devices/{watch.own.id}/pause"
    with monkeypatch.context() as patch:
        patch.setattr(fleet_store, "lay", broken)
        patch.setattr(fleet_store.Builds, "ask", lambda _self: None)  # no build comes
        assert reader.browser.get(ROUTE).status_code == 200
        response = reader.browser.put(path, json={"paused": True, "reason": "maintenance"})
        assert (response.status_code, response.json()["changed"]) == (200, True), response.text
        assert "a device's change could not be laid over the stored answer" in caplog.text
        for part in ("", "?part=summary", "?limit=1", f"?part=device&device={watch.own.id}"):
            refusal = reader.browser.get(ROUTE + part)
            assert (refusal.status_code, refusal.headers.get("retry-after")) == (503, "1"), part
    found = read(reader)
    own = next(item for item in found["devices"] if item["device_id"] == watch.own.id)
    assert (own["pause"]["reason"], found["summary"]["paused"]) == ("maintenance", before + 1)


def test_a_change_after_a_laid_one_is_never_hidden_by_it(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """The reads compare the devices with what was laid last, not with the build: a laid change is served, a further one
    nothing laid is not, of the same device or of another one, and the next `lay` makes both served."""
    reader = admin(watch)
    read(reader)
    settled(reader)
    monkeypatch.setattr(fleet_store.Builds, "ask", lambda _self: None)  # no build comes

    def status() -> int:
        return int(reader.browser.get(ROUTE).status_code)

    closed(watch, reader, watch.own.id)
    assert status() == 200
    change = "UPDATE hub.device SET placement_pause_reason = %s WHERE id = %s"
    watch.desk.execute(change, "another reason", watch.own.id)
    assert status() == 503
    watch.desk.execute(change, "maintenance", watch.own.id)  # as laid
    assert status() == 200
    watch.desk.execute("UPDATE hub.device SET state = 'removed' WHERE id = %s", watch.shared.id)
    assert status() == 503
    laid(reader.browser)
    devices = {item["device_id"]: item for item in reader.browser.get(ROUTE).json()["devices"]}
    assert (devices[watch.own.id]["pause"]["reason"], watch.shared.id in devices) == ("maintenance", False)


def test_a_change_nothing_laid_holds_back_only_its_device(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #4444: while a change of one device is not laid over the answer, the lists of the VMs and the
    organizations of every device still answer; those of a device that left do not, those of another one do."""
    reader = admin(watch)
    read(reader)
    settled(reader)
    monkeypatch.setattr(fleet_store.Builds, "ask", lambda _self: None)  # no build comes
    mine, other = watch.own.id, watch.shared.id

    def refused_parts() -> set[str]:
        asked = ("", "?part=overview", *(f"?part={part}&device={d}" for part in ("orgs", "vms") for d in (mine, other)))
        found = {part: reader.browser.get(ROUTE + part).status_code for part in asked}
        assert set(found.values()) <= {200, 503}
        return {part for part, status in found.items() if status == 503}

    assert refused_parts() == set()
    watch.desk.execute("UPDATE hub.device SET state = 'decertified' WHERE id = %s", mine)
    assert refused_parts() == {"", "?part=overview"}
    watch.desk.execute("UPDATE hub.device SET state = 'removed' WHERE id = %s", mine)
    assert refused_parts() == {"", "?part=overview", f"?part=orgs&device={mine}", f"?part=vms&device={mine}"}
    laid(reader.browser)
    assert refused_parts() == set()


def test_a_certification_in_the_platform_log_is_laid_over_the_answer(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4444: the route of the platform log lays a decertification over the stored answer after its commit;
    the very next read shows it, with the figures it moves."""
    device, _seq = watch.fleet.platform_device()
    reader = admin(watch)
    before = read(reader)["summary"]["devices"]
    settled(reader)
    monkeypatch.setattr(fleet_store.Builds, "ask", lambda _self: None)  # no build comes
    watch.fleet.platform.post({"type": "device_decertify", "device": device.id})
    response = reader.browser.get(ROUTE)
    assert response.status_code == 200, response.text
    found = response.json()
    states = {item["device_id"]: item["state"] for item in found["devices"]}
    assert (states[device.id], found["summary"]["devices"]) == ("decertified", before)


async def kept(builder: fleet_store.Builds, seconds: float) -> None:
    """A read on `builder`'s own event loop, then `seconds` of its span, then its stop."""
    builder.ask()
    await asyncio.sleep(seconds)
    await builder.stop()


def test_the_renewals_of_two_builders_on_one_database_do_not_add_up(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two hub processes whose readers read at once: each keeps the answer current, but a renewal builds only when the
    newest build of either is `REFRESH_SECONDS` old by the database's clock, so after the two reads' builds the builds
    come no more often than one builder's."""
    reader = admin(watch)
    read(reader)
    settled(reader)
    refresh = 0.3
    kept_for(monkeypatch, 2.0, refresh, 0.05)
    counted = CountedBuild()
    counted.install(monkeypatch)
    other = other_builder(watch)
    elsewhere = threading.Thread(target=asyncio.run, args=(kept(other, 2.5),))
    elsewhere.start()
    assert reader.browser.get(ROUTE).status_code == 200  # this app's builder keeps the answer current too
    elsewhere.join(30)
    assert not elsewhere.is_alive()
    settled(reader, end=False)
    starts = sorted(counted.starts)
    renewed = starts[2:]  # the builds of the two reads come first
    assert len(renewed) >= 3, starts
    gaps = [later - earlier for earlier, later in itertools.pairwise(renewed)]
    assert min(gaps) >= refresh * 0.8, gaps
    assert len(starts) <= 2.5 / refresh + 3, starts


def test_a_renewal_builds_only_once_the_newest_build_is_refresh_seconds_old(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A step of renewal (`fleet_store.RENEW_SQL`): on a database without the row it signs and builds; right after a
    build it builds nothing and names the seconds until the newest build is `REFRESH_SECONDS` old, then it builds; a
    sign that stands is taken at once."""
    reader = admin(watch)
    kept_for(monkeypatch, 0.0, 1.0, 0.1)
    other = other_builder(watch)
    assert stored_row(watch) is None
    assert other._step("renew") == ("built", 0.0)  # nobody signed yet: the renewal signs
    outcome, wait = other._step("renew")
    assert outcome == "fresh"
    assert 0 < wait <= fleet_store.REFRESH_SECONDS
    time.sleep(wait)
    assert other._step("renew") == ("built", 0.0)
    row = stored_row(watch)
    assert row is not None
    assert row[1] is False
    assert reader.browser.get(ROUTE).status_code == 200  # a read signs; its builder takes the sign
    settled(reader)
    time.sleep(fleet_store.TICK_SECONDS)
    watch.desk.execute("UPDATE hub.fleet_answer SET wanted = true")  # a sign of another process stands
    assert other._step("renew") == ("built", 0.0)


def test_no_sign_and_no_claim_of_the_builder_waits_for_the_disk(watch: Watch) -> None:
    """Every statement that writes a sign or a claim has `synchronous_commit` off for its own transaction, also where
    the row stands already, and it is on again after it."""

    def setting(connection: Any) -> str:
        return str(connection.execute("SHOW synchronous_commit").fetchone()[0])

    writes: list[tuple[str, dict[str, float]]] = [
        (fleet_store.SIGN_SQL, {}),  # inserts the row
        (fleet_store.CLAIM_SQL, {"tick": 0.0}),
        (fleet_store.SIGN_SQL, {}),  # updates it
        (fleet_store.CLAIM_SQL, {"tick": 0.0}),
        (fleet_store.RENEW_SQL, {"refresh": 0.0}),
    ]
    with watch.hub.pool.connection() as connection:
        for statement, params in writes:
            with connection.transaction():
                assert setting(connection) == "on"
                cursor = connection.execute(statement, params or None)
                assert cursor.rowcount == 1
                assert setting(connection) == "off"
        assert setting(connection) == "on"
    row = stored_row(watch)
    assert row is not None
    assert row[1] is True


def test_a_failing_build_in_the_span_waits_a_tick_between_tries_and_ends_with_the_span(
    watch: Watch, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A build that fails while the span lasts is logged each time and tried again no sooner than `TICK_SECONDS`
    after the one before (also when renewals are due sooner), and the builder ends with the span."""
    reader = admin(watch)
    before = read(reader)
    settled(reader)
    tick = 0.25
    kept_for(monkeypatch, 1.5, 0.1, tick)
    counted = CountedBuild()
    counted.fail = True
    counted.install(monkeypatch)
    time.sleep(tick)
    with caplog.at_level(logging.ERROR, logger="agent_hub.platform"):
        kept = reader.browser.get(ROUTE)
        settled(reader, timeout=10, end=False)
    assert (kept.status_code, kept.json()["devices"]) == (200, before["devices"])
    assert len(counted.starts) >= 2, counted.starts
    gaps = [later - earlier for earlier, later in itertools.pairwise(counted.starts)]
    assert min(gaps) >= tick * 0.8, gaps
    assert caplog.text.count("a build of the answer failed") == len(counted.starts)
    tries = len(counted.starts)
    time.sleep(2 * tick)
    assert len(counted.starts) == tries  # ended with the span


def test_the_stop_ends_a_builder_that_waits_for_its_next_renewal_at_once(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The app's stop (`fleet_store.stop`) ends a builder that waits between two renewals at once, not after the wait,
    and its worker thread ends."""
    admin(watch)
    kept_for(monkeypatch, 60.0, 30.0)
    other = other_builder(watch)

    async def scenario() -> float:
        other.ask()
        deadline = time.monotonic() + 30
        while other.stored == 0.0 or other._stepping:
            assert time.monotonic() < deadline, "the builder did not build"
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.2)  # the renewal after the build found it fresh: the builder waits 30 s
        assert not other._stepping
        begun = time.monotonic()
        await other.stop()
        return time.monotonic() - begun

    took = asyncio.run(scenario())
    assert took < 1.0, took
    assert other._task is not None
    assert other._task.done()
    assert other._worker._shutdown
    other.idle()  # its event loop is closed: nothing to wake


@pytest.mark.parametrize("outcome", ["fresh", "wait"])
def test_a_stop_during_a_step_ends_the_builder_without_its_next_wait(
    monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    """A stop that comes while a step runs waits for that step alone, not for the wait the step asked for."""
    kept_for(monkeypatch, 60.0, 30.0)
    builder = fleet_store.Builds(None, datetime.now, lambda connection, now: ({}, []))
    entered, release = threading.Event(), threading.Event()

    def step(kind: fleet_store.Sign) -> tuple[str, float]:
        entered.set()
        release.wait(5.0)
        return outcome, 30.0

    monkeypatch.setattr(builder, "_owned_step", step)

    async def scenario() -> float:
        builder.ask()
        assert await asyncio.to_thread(entered.wait, 5.0)
        begun = time.monotonic()
        stopping = asyncio.ensure_future(builder.stop())
        await asyncio.sleep(0)  # the stop waits for the running step now
        release.set()
        await asyncio.wait_for(stopping, 5.0)
        return time.monotonic() - begun

    took = asyncio.run(scenario())
    assert took < 1.0, took
    assert builder._task is not None
    assert builder._task.done()
    assert builder._worker._shutdown


def test_the_builder_without_a_task_and_its_waits_for_nothing() -> None:
    """Edges of `fleet_store.Builds`: `idle` before any task wakes nothing; a stop without a task only ends the
    worker; the wait for a renewal returns at once when a read came or the span is over."""
    builder = fleet_store.Builds(None, datetime.now, lambda connection, now: ({}, []))
    builder.idle()
    assert not builder.keeping()

    async def waits() -> None:
        begun = time.monotonic()
        await builder._pause(30.0)  # the span is over
        builder._kept_until = time.monotonic() + 60
        builder._asked = True
        await builder._pause(30.0)  # a read came
        assert time.monotonic() - begun < 1.0
        await builder.stop()

    asyncio.run(waits())
    assert builder._worker._shutdown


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
    # FLEET-SUMMARY-TOTALS: both kinds together, from the hub
    assert summary["test_vms_total"] == 2
    assert summary["active_test_vms"] == {"ci": 0, "test_run": 1}
    assert summary["active_vms"] == sum(item["active"]["vms"] for item in found["devices"])
    assert summary["groups"]["test_run"] == 1
    assert sum(summary["groups"].values()) == summary["vms"]
    # the cut answer counts in the database by the same rules
    with watch.hub.pool.connection() as connection:
        counted = fleet._summary(connection, watch.now(), 60)
    keys = ("test_vms", "test_vms_total", "active_test_vms", "groups", "active_vms")
    assert {key: counted[key] for key in keys} == {key: summary[key] for key in keys}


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
        online_seconds = watch.hub.config.device_online_seconds
        assert fleet._summary(connection, watch.now(), online_seconds, listed=found["devices"]) == summary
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


@pytest.mark.parametrize("cut", [False, True])
def test_one_state_per_device_and_the_states_add_up(watch: Watch, monkeypatch: pytest.MonkeyPatch, cut: bool) -> None:
    """ADR-3035: every device has one state with every reason that applies, and `summary.states` adds up to
    `summary.devices`, also when the answer cuts the device list (`cut`): every device by the same classification,
    whether the answer lists it or not, so cutting the list keeps the state totals of the whole answer."""
    reader = admin(watch)
    watch.sample("device", watch.own.id, watch.own)
    watch.desk.execute(
        "UPDATE hub.device SET placement_paused_at = now(), placement_paused_by = %s,"
        " placement_pause_reason = 'maintenance' WHERE id = %s",
        reader.id,
        watch.own.id,
    )
    watch.desk.execute("UPDATE hub.device SET state = 'decertified' WHERE id = %s", watch.shared.id)
    whole = read(reader)
    devices = {item["device_id"]: item for item in whole["devices"]}
    own, shared = devices[watch.own.id], devices[watch.shared.id]
    assert own["status"]["state"] == ("paused" if own["online"] else "offline")
    assert {"code": "paused", "since": own["pause"]["at"]} in own["status"]["reasons"]
    assert "not_active" in [item["code"] for item in shared["status"]["reasons"]]
    assert shared["status"]["state"] in ("restricted", "offline")
    for item in whole["devices"]:
        assert item["status"] == fleet_state.status_of(item)
    states = whole["summary"]["states"]
    assert states == fleet_state.counts_of(whole["devices"])
    assert sum(states.values()) == whole["summary"]["devices"] == len(whole["devices"])
    if not cut:
        return
    monkeypatch.setattr(fleet, "DEVICES_MAX", 1)
    found = read(reader)
    assert found["devices_truncated"] is True
    assert found["summary"]["states"] == states
    assert sum(found["summary"]["states"].values()) == found["summary"]["devices"] == whole["summary"]["devices"]


@pytest.mark.parametrize("limit", [1, 2])
def test_a_cut_list_keeps_the_state_totals_of_restricted_devices(
    watch: Watch, monkeypatch: pytest.MonkeyPatch, limit: int
) -> None:
    """Review 2 of #3035: a device the cut answer does not list is classified exactly as a listed one - by its capacity
    and its newest sample too, never only by the reasons of its device row -, so a restricted device beyond the bound
    never counts as online, and the totals of a cut answer are those of the whole one. `limit` 1 also reads the unlisted
    devices page by page (`fleet.unlisted_states`). A device whose starts fail is online and counts as online there as
    well: failed starts are no reason of a state (08-monitoring.md section 1.2), only its `start_failures`."""
    reader = admin(watch)
    low, failing, unreachable = (watch.world.device("platform") for _ in range(3))
    watch.desk.online(low, M6)  # two VMs waiting in its queue: `capacity_low`
    watch.desk.online(failing, ROOMY)  # its free RAM reported: no `unreported`, only its starts could restrict
    watch.desk.online(unreachable)
    watch.sample("device", unreachable.id, unreachable, reachable=False)
    stored = health.failures
    # the start failures the hub counted in the window (`health.failures`): the threshold on the failing device
    monkeypatch.setattr(
        health,
        "failures",
        lambda connection, now, devices=None: {
            **stored(connection, now, devices),
            **({failing.id: health.FAILING_THRESHOLD} if devices is None or failing.id in devices else {}),
        },
    )
    whole = read(reader)
    devices = {item["device_id"]: item for item in whole["devices"]}
    for key, code in ((low.id, "capacity_low"), (unreachable.id, "not_reachable")):
        assert code in [item["code"] for item in devices[key]["status"]["reasons"]]
        assert devices[key]["status"]["state"] == "restricted"
    assert devices[failing.id]["start_failures"]["failing"] is True
    assert devices[failing.id]["status"] == {"state": "online", "reasons": []}
    monkeypatch.setattr(fleet, "DEVICES_MAX", limit)
    found = read(reader)
    assert found["devices_truncated"] is True
    assert len(found["devices"]) == limit
    assert found["summary"]["states"] == whole["summary"]["states"] == fleet_state.counts_of(whole["devices"])
    assert sum(found["summary"]["states"].values()) == found["summary"]["devices"]
    # FLEET-SUMMARY-TOTALS: the devices low on capacity are counted beyond the bound as well, never only the listed
    assert found["summary"]["capacity_low"] == whole["summary"]["capacity_low"]
    assert whole["summary"]["capacity_low"] == fleet_state.capacity_low_of(whole["devices"]) >= 1
    # FLEET-FREE-CAPACITY: so are the devices usable by their state: the one low on capacity alone and the one whose
    # starts keep failing are, the one its newest sample calls unreachable is not
    assert found["summary"]["usable"] == whole["summary"]["usable"] == fleet_state.usable_of(whole["devices"])
    assert fleet_state.usable(devices[low.id]["status"]) is True
    assert fleet_state.usable(devices[failing.id]["status"]) is True
    assert fleet_state.usable(devices[unreachable.id]["status"]) is False


def test_the_free_shares_of_a_device_are_what_its_use_leaves() -> None:
    """FLEET-FREE-CAPACITY: `free_shares` is 1 less the use of the newest sample per resource; the CPU of the load
    measurement stands in where the sample has none; a resource without a figure is null, never 0 or 1. A stale sample
    gives none at all, and the load measurement does not stand in for it (HOST-CPU-SPLIT)."""
    sample = {"mem_used_bytes": 3, "mem_limit_bytes": 4, "disk_used_bytes": 1, "disk_limit_bytes": 8, "cpu_ratio": 2.0}
    device: dict[str, Any] = {"cpu_share": 0.25, "latest": sample, "load": {"cpu_pct": 17}, "stale": False}
    assert fleet.free_shares(device) == {"cpu": 0.75, "memory": 0.25, "disk": 0.875}
    unmeasured = {**device, "cpu_share": None, "latest": {**sample, "cpu_ratio": None}}
    assert fleet.free_shares(unmeasured)["cpu"] == 0.83
    assert fleet.free_shares({**unmeasured, "load": None})["cpu"] is None
    unknown = {"cpu": None, "memory": None, "disk": None}
    assert fleet.free_shares({"cpu_share": None, "latest": None, "load": None, "stale": True}) == unknown
    assert fleet.free_shares({**unmeasured, "stale": True}) == unknown
    # more in use than there is: values that do not fit together give no share (`agent_hub.monitoring.read.share`)
    assert fleet.free_shares({**device, "latest": {**sample, "mem_used_bytes": 5}})["memory"] is None


def test_the_answer_carries_the_platforms_free_capacity(watch: Watch) -> None:
    """FLEET-FREE-CAPACITY: `free` is the newest computed point of the platform's series, null before the first pass."""
    reader = admin(watch)
    assert read(reader)["free"] is None
    with watch.hub.pool.connection() as connection:
        fleet_steps.run(connection, watch.now())
    free = read(reader)["free"]
    points = reader.browser.get("/v1/platform/fleet/series", params={"range": "1h"}).json()["points"]
    newest = [point for point in points if point["computed"]][-1]
    assert free == {
        "pct": newest["free_pct"],
        **{name: newest[name] for name in ("ts", "devices", "measured", "cores")},
    }


def test_every_device_carries_its_load_figure(watch: Watch) -> None:
    """ADR-3035: `load_use` is 100 less the stored free figure of the newest measurement, null without one."""
    reader = admin(watch)
    now = watch.now() - timedelta(seconds=1)  # the scene's heartbeat stored a measurement at the hub's time itself
    watch.desk.execute(
        "INSERT INTO hub.device_load (device_id, measured_at, cpu_use_pct, memory_use_pct, score, free_milli,"
        " free_binding, free_cpu_milli, free_memory_milli, free_disk_milli) VALUES (%s, %s, 30, 80, 80, 150,"
        " 'memory', 700, 150, 600)",
        watch.own.id,
        now,
    )
    watch.desk.execute(
        "UPDATE hub.device SET load_score = 80, load_measured_at = %s, free_milli = 150, free_binding = 'memory'"
        " WHERE id = %s",
        now,
        watch.own.id,
    )
    devices = {item["device_id"]: item for item in read(reader)["devices"]}
    assert devices[watch.own.id]["load_use"] == {
        "pct": 85,
        "free_pct": 15,
        "binding": "memory",
        "measured_at": format_time(now),
        "fresh": True,
    }
    assert devices[watch.own.id]["load"]["free"] == 0.15  # the same stored figure as the device lists
    assert devices[watch.shared.id]["load_use"] is None  # never measured


def test_a_device_named_after_its_hardware(watch: Watch) -> None:
    reader = admin(watch)
    watch.desk.execute("UPDATE hub.device SET name_hint = 'Mac Studio M5 Ultra' WHERE id = %s", watch.own.id)
    devices = {item["device_id"]: item for item in read(reader)["devices"]}
    assert devices[watch.own.id]["name_hint"] == "Mac Studio M5 Ultra"
    assert "name_hint" not in devices[watch.shared.id]


def test_a_platform_device_named_by_its_host_name(watch: Watch) -> None:
    """ADR-3033: `host_name` of a platform device beside its hardware name; absent while none is known and for an
    organization's own device, for which `hub.device.host_name` stays empty."""
    reader = admin(watch)
    watch.desk.execute("UPDATE hub.device SET host_name = 'runner-07' WHERE id = %s", watch.shared.id)
    devices = {item["device_id"]: item for item in read(reader)["devices"]}
    assert devices[watch.shared.id]["host_name"] == "runner-07"
    assert "host_name" not in devices[watch.own.id]


def test_the_fleet_names_the_device_that_announces_other_features(watch: Watch) -> None:
    """Rule E-78 (contracts/changes/FEATURE-DIFFERENCE.md): one platform device announces a feature beside others
    that do not, one lacks a common feature; an organization's device and one that never connected are not compared."""
    common = (*runner_ws.FEATURES, *runner_ws.CENTRAL_FEATURES)
    reader = admin(watch)
    pool = [watch.world.device("platform").id for _ in range(3)]
    silent = watch.world.device("platform").id

    def announce(device: str, *features: str) -> None:
        watch.desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", list(features), device)

    def shown() -> dict[str, Any]:
        return {item["device_id"]: item["feature_difference"] for item in read(reader)["devices"]}

    watch.desk.execute("UPDATE hub.device SET features = %s WHERE kind = 'platform'", list(common))
    watch.desk.execute("UPDATE hub.device SET state = 'active' WHERE kind = 'platform'")
    announce(silent)
    announce(watch.own.id, "vnc")
    assert set(shown().values()) == {None}
    announce(pool[0], *common, runner_ws.OPERATOR_GITHUB)
    announce(pool[1], *common[1:])
    found = shown()
    assert found.pop(pool[0]) == {"extra": [runner_ws.OPERATOR_GITHUB], "missing": []}
    assert found.pop(pool[1]) == {"extra": [], "missing": [common[0]]}
    assert {pool[2], silent, watch.own.id} <= set(found)
    assert set(found.values()) == {None}


def test_the_fleet_names_what_fills_a_disk(watch: Watch) -> None:
    """contracts/changes/STORAGE-NOTICE.md, the acceptance state: stopped outdated VMs held for days by a
    child session or by unsaved work, and a disk that takes no further VM start. A young hold, a running VM and a
    deleted one do not count, and the notice is no reason of the device's state."""
    reader = admin(watch)
    now = watch.hub.clock()
    default = watch.mine.default_wg

    def outdated(state: str, size: int | None, *holds: tuple[str, timedelta]) -> str:
        vm = watch.vm(watch.own, default, state)
        found = [{"reason": reason, "since": format_time(now - age)} for reason, age in holds]
        upgrade = {"golden_version": "g2", "golden_built_at": None, "state": "waiting", "holds": found, "sessions": []}
        watch.desk.execute("UPDATE hub.vm SET upgrade = %s::jsonb WHERE id = %s", json.dumps(upgrade), vm)
        if size is not None:
            watch.sample("vm", vm, watch.own, state=state, cpu_ratio=None, disk_used_bytes=size, disk_limit_bytes=9000)
        return vm

    def shown() -> dict[str, Any]:
        found = read(reader, extensions={"contract": True})
        assert not [vm for vm in found["vms"] if fleet.HOLDS in vm]
        return {item["device_id"]: item for item in found["devices"]}

    outdated("stopped", 1000, ("subagent", timedelta(hours=2)))
    outdated("running", 1000, ("session_active", timedelta(days=5)))
    outdated("deleted", 1000, ("subagent", timedelta(days=5)))
    before = shown()
    assert {item["storage_notice"] is None for item in before.values()} == {True}
    outdated("stopped", 2000, ("subagent", timedelta(days=4)), ("capacity", timedelta(minutes=5)))
    outdated("stopped", None, ("subagent", timedelta(days=3)), ("subagent", timedelta(days=2)))
    outdated("stopped", 4000, ("workspace_incomplete", timedelta(days=7)))
    watch.desk.set_capacity(watch.own, {**M6, "disk_container_free_mib": 30_720, "disk_container_size_mib": 204_800})
    devices = shown()
    assert devices[watch.own.id]["storage_notice"] == {
        "held_vms": {
            "count": 3,
            "bytes": 6000,
            "after_seconds": held.HELD_SECONDS,
            "reasons": [
                {"reason": "subagent", "count": 2, "since": format_time(now - timedelta(days=4))},
                {"reason": "workspace_incomplete", "count": 1, "since": format_time(now - timedelta(days=7))},
            ],
        },
        "low_disk": {"need": "start", "free_bytes": 30_720 * 2**20, "needed_bytes": (20_480 + 16_384) * 2**20},
    }
    assert devices[watch.shared.id]["storage_notice"] is None


def test_the_notice_follows_the_volume_that_binds() -> None:
    """The room is the one every placement reads (`diskroom.volume_rooms`): a work volume with a limit of its own binds
    where it holds less, and a device without measured figures is never named."""
    figures = {"disk_container_free_mib": 102_400, "disk_container_size_mib": 409_600}
    now = datetime(2026, 12, 31, tzinfo=UTC)
    assert held.low_disk({}, "M6", builds=True) is None
    assert held.low_disk(figures, "M6", builds=True) is None
    assert held.low_disk({**figures, "disk_container_free_mib": 40_960 + 16_384}, "M6", builds=True) is None
    assert held.low_disk({**figures, "disk_work_free_mib": 30_720}, "M6", builds=True) == {
        "need": "start",
        "free_bytes": 30_720 * 2**20,
        "needed_bytes": (20_480 + 16_384) * 2**20,
    }
    hold = {"reason": "subagent", "since": "2026-12-30T00:00:00.000Z"}
    assert held.notice(figures, "M6", [([hold], None)], now, builds=True) == {
        "held_vms": {
            "count": 1,
            "bytes": None,
            "after_seconds": 86_400,
            "reasons": [{"reason": "subagent", "count": 1, "since": "2026-12-30T00:00:00.000Z"}],
        },
        "low_disk": None,
    }


def test_a_disk_that_takes_a_start_but_no_image_build_is_low() -> None:
    """The larger need decides. A build counts with the whole disk of its VM, at least the clone base the device
    reports: with a base of 30 GiB a room of 20 GiB takes a start and no build. No build is placed on a device without
    a class or on one that takes no builds, so there a start alone decides."""
    figures = {"disk_container_free_mib": 61_440, "disk_container_size_mib": 409_600, "workvm_disk_base_mib": 30_720}
    assert held.build_mib({}, "M6") == 15_360
    assert held.build_mib(figures, "M6") == 30_720
    assert held.low_disk(figures, "M6", builds=True) == {
        "need": "build",
        "free_bytes": 61_440 * 2**20,
        "needed_bytes": (40_960 + 30_720) * 2**20,
    }
    assert held.low_disk({**figures, "disk_container_free_mib": 40_960 + 30_720}, "M6", builds=True) is None
    assert held.low_disk(figures, None, builds=True) is None
    assert held.low_disk(figures, "M6", builds=False) is None
    # a room that takes neither names the start: no VM starts there at all
    for taken in (True, False):
        short = held.low_disk({**figures, "disk_container_free_mib": 51_200}, "M6", builds=taken)
        assert short == {"need": "start", "free_bytes": 51_200 * 2**20, "needed_bytes": (40_960 + 16_384) * 2**20}


def test_only_a_device_that_takes_image_builds_is_named_for_one(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """The fleet names the need `build` only where the hub places image builds: on a platform device that announced the
    feature, while the switch `central_images` is on. The fact never enters the answer."""
    reader = admin(watch)
    figures = {"disk_container_free_mib": 61_440, "disk_container_size_mib": 409_600, "workvm_disk_base_mib": 30_720}
    for device in (watch.own, watch.shared):
        watch.desk.set_capacity(device, {**M6, **figures})
        watch.desk.execute("UPDATE hub.device SET vm_class = 'M6' WHERE id = %s", device.id)

    def needs() -> dict[str, str | None]:
        found = {item["device_id"]: item for item in read(reader, extensions={"contract": True})["devices"]}
        assert not [item for item in found.values() if fleet.BUILDS in item]
        notices = {device.id: found[device.id]["storage_notice"] for device in (watch.own, watch.shared)}
        return {name: notice and notice["low_disk"]["need"] for name, notice in notices.items()}

    monkeypatch.setitem(occupancy._bound, "central_images", True)
    assert needs() == {watch.own.id: None, watch.shared.id: None}
    watch.desk.execute("UPDATE hub.device SET features = array_append(features, %s)", DEVICE_FEATURE)
    assert needs() == {watch.own.id: None, watch.shared.id: "build"}
    monkeypatch.setitem(occupancy._bound, "central_images", False)
    assert needs() == {watch.own.id: None, watch.shared.id: None}
    assert not held.takes_builds("platform", None)


def test_an_empty_platform(hub: Any) -> None:
    """Without any device every list is empty (the queries need no device)."""
    with hub.pool.connection() as connection:
        assert fleet._vms(connection, [], hub.clock()) == ([], False)
        assert fleet._orgs(connection, [None]) == ([], False)
