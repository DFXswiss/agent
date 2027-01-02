"""U-HUB-vmstand: what keeps a workgroup VM on its device and what it costs there (`agent_hub.vmswitch.stand`), the
golden images of a device (`agent_hub.vmswitch.goldens`, outbox item `goldens`) and how a report reaches an open
overview (contracts/changes/VM-STAND.md, ADR-093 addendum VM-STAND)."""

from __future__ import annotations

import threading
import time
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.device.features import LOG_POLICY
from agent_hub.platform import fleet_store
from agent_hub.stream.publish import MemoryPublisher
from agent_hub.vmswitch import goldens, stand
from tests.platform.hub.fleet_beat import built, idle
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.outbox.support import Outbox, item, new_vm, sample

ROUTE = "/v1/platform/fleet"
GIB = 2**30


def golden(version: str, state: str = "ready", size: int | None = GIB) -> dict[str, Any]:
    built_at = None if state == "building" else "2027-01-02T04:00:00.000Z"
    return {"version": version, "state": state, "built_at": built_at, "allocated_bytes": size}


def report(outbox: Outbox, seq: int, *found: dict[str, Any], age: float = 1) -> dict[str, Any]:
    return item(seq, "goldens", {"at": outbox.now(-age), "goldens": list(found)})


def operator(outbox: Outbox) -> Actor:
    """A platform admin who reads the overview."""
    outbox.desk.execute("UPDATE hub.device SET features = array_append(features, %s)", LOG_POLICY)
    user = outbox.fleet.world.user()
    outbox.fleet.platform.ensure_root()
    outbox.fleet.platform.post({"type": "role_grant", "subject": user.id, "role": "operator"})
    return user


def overview(user: Actor) -> dict[str, Any]:
    built(user.browser)
    response = user.browser.get(ROUTE, extensions={"contract": True})
    assert response.status_code == 200, response.text
    return dict(response.json())


def bound(outbox: Outbox, vm: str, *states: str) -> None:
    for state in states:
        _task, session = outbox.session()
        outbox.desk.execute("UPDATE hub.session SET vm_id = %s, state = %s WHERE id = %s", vm, state, session)


def stopped_at(outbox: Outbox, vm: str) -> Any:
    [(found,)] = outbox.desk.rows("SELECT stopped_at FROM hub.vm WHERE id = %s", vm)
    return found


def test_a_stopped_vm_shows_its_suspended_sessions_in_every_answer(outbox: Outbox) -> None:
    """The defect: `sessions` counts the sessions that take a place and reads 0 here; `stand` names every bound one."""
    reader, vm = operator(outbox), new_vm()
    since = outbox.now(-3600)
    hold = {"reason": "subagent", "since": since}
    status = {
        "golden_version": "golden-2",
        "golden_built_at": None,
        "state": "waiting",
        "holds": [hold, {**hold, "since": outbox.now(-60)}],
        "sessions": [],
    }
    stop = outbox.vm(1, vm, state="stopped", upgrade=status)
    outbox.ok(stop, item(2, "metrics", {"samples": [sample("vm", vm, outbox.now(-1), disk_used_bytes=7 * GIB)]}))
    bound(outbox, vm, "suspended", "suspended", "stopped")
    expected = {
        "golden_version": "golden-1",
        "outdated": True,
        "sessions": {"suspended": 2},
        "stopped_at": stop["body"]["at"],
        "disk_used_bytes": 7 * GIB,
        "holds": [{"reason": "subagent", "count": 2, "since": since}],
    }
    [shown] = [row for row in overview(reader)["vms"] if row["vm_id"] == vm]
    assert (shown["sessions"], shown["stand"]) == (0, expected)
    member = outbox.scene.reader.browser.get(f"/v1/workgroups/{outbox.desk.wg}")
    [own] = [row for device in member.json()["devices"] for row in device["vms"]]
    assert own["stand"] == expected
    devices = outbox.scene.admin.browser.get(f"/v1/orgs/{outbox.desk.org}/devices").json()["devices"]
    [listed] = [row for device in devices for row in device["vms"] if row["vm_id"] == vm]
    assert (listed["sessions"], listed["stand"]) == (0, expected)


def test_the_states_of_the_sessions_are_counted_apart(outbox: Outbox) -> None:
    reader, vm = operator(outbox), new_vm()
    outbox.ok(outbox.vm(1, vm))
    bound(outbox, vm, "working", "idle", "idle", "suspended", "failed")
    [shown] = [row for row in overview(reader)["vms"] if row["vm_id"] == vm]
    assert shown["stand"]["sessions"] == {"idle": 2, "suspended": 1, "working": 1}
    assert shown["sessions"] == 3
    assert (shown["stand"]["stopped_at"], shown["stand"]["outdated"], shown["stand"]["holds"]) == (None, False, [])


def test_the_time_of_the_stop_is_that_of_the_first_report(outbox: Outbox) -> None:
    vm = new_vm()
    outbox.ok(outbox.vm(1, vm))
    assert stopped_at(outbox, vm) is None
    outbox.ok(outbox.vm(2, vm, state="stopped"))
    first = stopped_at(outbox, vm)
    assert first is not None
    outbox.hub.clock.advance(60)
    outbox.ok(outbox.vm(3, vm, state="stopped"))  # a repeated report, as every change of the switch status sends one
    assert stopped_at(outbox, vm) == first
    outbox.ok(outbox.vm(4, vm))
    assert stopped_at(outbox, vm) is None
    outbox.ok(outbox.vm(5, vm, state="stopped"))
    assert stopped_at(outbox, vm) > first


def test_the_holds_are_named_per_cause_without_a_session() -> None:
    at = ["2027-01-02T10:00:00.000Z", "2027-01-02T09:00:00.000Z", "2027-01-02T09:30:00.000Z"]
    holds = [{"reason": "capacity", "since": at[2]}, *({"reason": "subagent", "since": since} for since in at[:2])]
    assert stand.causes(holds) == [
        {"reason": "subagent", "count": 2, "since": at[1]},
        {"reason": "capacity", "count": 1, "since": at[2]},
    ]
    assert stand.causes(None) == []


def test_the_newest_report_of_the_goldens_is_shown_with_what_keeps_each(outbox: Outbox) -> None:
    reader = operator(outbox)
    old, current = new_vm(), new_vm()
    outbox.ok(outbox.vm(1, old, state="stopped"), outbox.vm(2, current, golden_version="golden-2"))
    before = {row["device_id"]: row["goldens"] for row in overview(reader)["devices"]}
    assert before[outbox.device.id] is None  # it reported none yet
    found = (golden("golden-3", "building", None), golden("golden-2", size=3 * GIB), golden("golden-1", "retired"))
    newest = report(outbox, 3, *found)
    outbox.ok(newest)
    outbox.ok(report(outbox, 4, golden("golden-0"), age=600))  # an older one that came late changes nothing
    shown = {row["device_id"]: row["goldens"] for row in overview(reader)["devices"]}
    assert shown[outbox.device.id] == {
        "reported_at": newest["body"]["at"],
        "items": [
            {**found[0], "kept_by": [], "kept_by_total": 0, "set_aside_total": 0},
            {**found[1], "kept_by": [current], "kept_by_total": 1, "set_aside_total": 0},
            {**found[2], "kept_by": [old], "kept_by_total": 1, "set_aside_total": 0},
        ],
    }
    assert shown[outbox.scene.other_device.id] is None
    # the last VM of the retired golden is gone: nothing keeps it any more
    outbox.ok(outbox.vm(5, old, state="deleted"))
    shown = {row["device_id"]: row["goldens"] for row in overview(reader)["devices"]}
    [_, _, retired] = shown[outbox.device.id]["items"]
    assert (retired["state"], retired["kept_by"], retired["kept_by_total"]) == ("retired", [], 0)


def test_a_vm_set_aside_is_named_among_what_keeps_a_retired_golden(outbox: Outbox) -> None:
    """HOT-34: a runner from before PR-5895 reports no `upgrade` and no hold for it. It is outdated all the same, in
    every answer, and the golden says how many of its VMs are set aside."""
    reader = operator(outbox)
    aside, current = new_vm(), new_vm()
    broken = sample("vm", aside, outbox.now(-1), state="broken", disk_used_bytes=5 * GIB)
    outbox.ok(
        outbox.vm(1, aside, state="stopped"),
        outbox.vm(2, current, golden_version="golden-2"),
        item(3, "metrics", {"samples": [broken]}),
        report(outbox, 4, golden("golden-2"), golden("golden-1", "retired")),
    )
    bound(outbox, aside, "suspended")
    found = overview(reader)
    vms = {row["vm_id"]: row for row in found["vms"]}
    assert (vms[aside]["group"], vms[aside]["broken"]) == ("broken", True)
    shown = vms[aside]["stand"]
    assert (shown["outdated"], shown["holds"], shown["disk_used_bytes"]) == (True, [], 5 * GIB)
    assert shown["sessions"] == {"suspended": 1}
    assert vms[current]["stand"]["outdated"] is False
    items = {row["device_id"]: row["goldens"] for row in found["devices"]}[outbox.device.id]["items"]
    assert [(row["kept_by"], row["set_aside_total"]) for row in items] == [([current], 0), ([aside], 1)]
    member = outbox.scene.reader.browser.get(f"/v1/workgroups/{outbox.desk.wg}").json()
    own = {row["vm_id"]: row["stand"] for device in member["devices"] for row in device["vms"]}
    assert (own[aside], own[current]["outdated"]) == (shown, False)


def test_a_golden_names_at_most_so_many_vms() -> None:
    clones = [
        {"vm_id": f"vm-{number:08x}", "broken": number < 2, "stand": {"golden_version": "g"}}
        for number in range(goldens.KEPT_BY_MAX + 5)
    ]
    found = goldens.goldens_json({"at": "2027-01-02T10:00:00.000Z", "goldens": [golden("g")]}, reversed(clones))
    assert found is not None
    [shown] = found["items"]
    assert shown["kept_by"] == [vm["vm_id"] for vm in clones[: goldens.KEPT_BY_MAX]]
    assert (shown["kept_by_total"], shown["set_aside_total"]) == (len(clones), 2)


@pytest.mark.parametrize("body", [{"goldens": []}, {"at": "2027-01-02T10:00:00.000Z", "goldens": [{"version": "g"}]}])
def test_a_malformed_report_is_refused_alone(outbox: Outbox, body: dict[str, Any]) -> None:
    vm = new_vm()
    response = outbox.push(item(1, "goldens", body), outbox.vm(2, vm), extensions={"contract": False})
    assert [row["status"] for row in response.json()["results"]] == ["rejected", "ok"]


def test_a_report_reaches_an_open_overview_without_a_poll(
    outbox: Outbox, published: MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rule E-105: the device's push is stored, the answer is built and the readers are told without any poll; without
    a reader nobody is told."""
    reader, vm = operator(outbox), new_vm()
    outbox.ok(outbox.vm(1, vm))

    def told() -> list[Any]:
        return [found for found in published.items() if found.frame == fleet_store.FRAME]

    overview(reader)
    outbox.ok(outbox.vm(2, vm, state="stopping"))
    time.sleep(0.3)
    assert told() == []  # the span of the last read is over (a test hub keeps none)
    monkeypatch.setattr(fleet_store, "KEEP_SECONDS", 120.0)
    monkeypatch.setattr(fleet_store, "REFRESH_SECONDS", 60.0)  # no renewal explains the build
    try:
        overview(reader)
        deadline = time.monotonic() + 20
        outbox.ok(outbox.vm(3, vm, state="stopped"))
        while not told():
            assert time.monotonic() < deadline, "the readers were not told"
            time.sleep(0.01)
        # the answer the frame asks to read holds the change already
        [shown] = [row for row in reader.browser.get(ROUTE).json()["vms"] if row["vm_id"] == vm]
        assert shown["state"] == "stopped"
        frames = told()
        assert {str(found.audience.id) for found in frames} >= {reader.id}
        assert {str(found.data) for found in frames} == {"{}"}
    finally:
        idle(reader.browser)


def test_a_burst_of_reports_is_no_burst_of_builds(monkeypatch: pytest.MonkeyPatch) -> None:
    """`Builds.hurry` from many threads only marks that a build is due: the builds stay a tick apart."""
    woken: list[int] = []

    class Hurried:
        def hurry(self) -> None:
            woken.append(threading.get_ident())

    monkeypatch.setattr(fleet_store, "_BUILDERS", {Hurried()})
    fleet_store.changed()
    assert len(woken) == 1
    assert timedelta(seconds=fleet_store.CHANGE_TICK_SECONDS) < timedelta(seconds=fleet_store.TICK_SECONDS)
