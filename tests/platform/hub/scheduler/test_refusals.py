"""U-HUB-scheduler (ADR-5880 sections 2 and 4, `agent_hub.scheduler.refusals`): the hub stores what a device refused,
sends it no such start while its figures are the ones of the refusal, and places there again once they changed. A runner
of the release before reports no refusal: its session is placed again as before, and nothing is stored."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.scheduler import diskroom, jobs, refusals
from agent_hub.scheduler.core import NoPlacement, Placement
from agent_hub.scheduler.refusals import Refused
from agent_hub.stream import presence
from agent_hub.stream.publish import Audience, MemoryPublisher
from tests.platform.hub.conftest import contracts_registry, uuid7
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.scheduler.test_capacity_refusal import decide, mains, online_candidates
from tests.platform.hub.tasks.support import CAPACITY, Desk

NEED = 8192 + diskroom.VM_HOST_MIB
"""The RAM of the workgroup's session VM of 4 cores with its host share."""
START = diskroom.START_MIB
FREE = 20_000
"""The free RAM the device reports: room for two such VMs."""
DISK = 300_000
REPORT = {
    **CAPACITY,
    "memory_measured_free_mib": FREE,
    "memory_free_mib": FREE,
    "disk_container_free_mib": DISK,
    "disk_container_starting_mib": 0,
}
SHORT = Refused("memory", NEED, 900)
"""The device had 900 MiB when the start came: it changed after its report."""


def beat(desk: Desk, device: Actor, capacity: dict[str, int]) -> presence.Heartbeat:
    """A heartbeat as the live channel stores it, one second later."""
    now = desk.hub.clock.advance(1)
    with desk.hub.pool.connection() as connection, connection.transaction():
        [(instance, connected)] = connection.execute(
            "SELECT hub_instance, connected_at FROM hub.device_presence WHERE device_id = %s", (device.id,)
        ).fetchall()
        found = presence.heartbeat(
            connection, UUID(device.id), instance=instance, connected_at=connected, now=now, capacity=capacity
        )
    assert found.current
    return found


def refuse(desk: Desk, session: str, refused: Refused | None, device: Actor | None = None) -> None:
    desk.walk(session, "vm_assigning", device=device)
    desk.transition(session, "failed", refusals.REASON, device=device, refusal=refused)


def stored(desk: Desk) -> list[tuple[Any, ...]]:
    return desk.rows(
        "SELECT session_id::text, device_id::text, resource, need_mib, free_mib, reported_mib, refused_at, changed_at"
        " FROM hub.vm_refusal ORDER BY refused_at, session_id"
    )


def ended(desk: Desk) -> list[datetime | None]:
    return [row[7] for row in stored(desk)]


@pytest.fixture
def alone(desk: Desk) -> Desk:
    """One device online, which reports its figures."""
    # a heartbeat counts only for a device bound to its organization, as an enrollment stores it
    desk.execute("UPDATE hub.device SET owner_org = %s WHERE id = %s", desk.org, desk.scene.device.id)
    desk.offline(desk.scene.other_device)
    desk.online(desk.scene.device, REPORT)
    return desk


def test_a_refused_start_is_not_ordered_again_until_the_figures_change(alone: Desk) -> None:
    device = alone.scene.device
    task, first = alone.started()
    refuse(alone, first, SHORT)
    at = alone.hub.clock()
    assert stored(alone) == [(first, device.id, "memory", NEED, 900, FREE, at, None)]
    waiting = mains(alone, task)[1]
    assert waiting[1:] == ("requested", None, refusals.REASON)
    # the device goes on reporting room for it: the same order is not sent into the refusal again, however often
    for _ in range(5):
        beat(alone, device, {**REPORT, "pool_ready": 1})
        beat(alone, device, REPORT)
        assert online_candidates(alone) == [(device.id, False)]
        assert jobs.sweep(alone.hub.app.state.hub) == 0
    found = decide(alone)
    assert isinstance(found, NoPlacement)
    assert found.detail == (
        f"not_eligible={device.id}:full(memory need_mib={NEED} free_mib=900 refused=unchanged),"
        f"{alone.scene.other_device.id}:offline"
    )
    assert ended(alone) == [None]
    # less than the host share of one VM is the noise of a measurement
    beat(alone, device, {**REPORT, "memory_measured_free_mib": FREE - refusals.CHANGE_MIB + 1})
    assert ended(alone) == [None]
    beat(alone, device, {**REPORT, "memory_measured_free_mib": FREE - refusals.CHANGE_MIB})
    changed = alone.hub.clock()
    assert ended(alone) == [changed]
    # it ended for good: the old figure again holds nothing back
    beat(alone, device, REPORT)
    assert ended(alone) == [changed]
    assert jobs.sweep(alone.hub.app.state.hub) == 1
    assert alone.session(waiting[0])["device_id"] == device.id


def test_a_refused_start_goes_to_another_device_at_once(desk: Desk) -> None:
    device, other = desk.scene.device, desk.scene.other_device
    desk.offline(other)
    desk.online(device, REPORT)
    task, first = desk.started()
    desk.online(other, REPORT)
    refuse(desk, first, SHORT)
    assert mains(desk, task)[1][1:] == ("requested", other.id, refusals.REASON)


def test_a_refused_disk_waits_for_the_disk(alone: Desk) -> None:
    device = alone.scene.device
    _task, first = alone.started()
    refuse(alone, first, Refused("disk", START, START - 10))
    assert stored(alone)[0][2:6] == ("disk", START, START - 10, DISK)
    # the RAM says nothing about it; of the disk the 10 MiB that were missing are enough
    beat(alone, device, {**REPORT, "memory_measured_free_mib": 2 * FREE})
    assert ended(alone) == [None]
    found = decide(alone)
    assert isinstance(found, NoPlacement)
    assert f"full(disk need_mib={START} free_mib={START - 10} refused=unchanged)" in found.detail
    beat(alone, device, {**REPORT, "disk_container_free_mib": DISK + 9})
    assert ended(alone) == [None]
    beat(alone, device, {**REPORT, "disk_container_starting_mib": 10})
    assert ended(alone) == [alone.hub.clock()]
    assert isinstance(decide(alone), Placement)


def test_a_running_vm_still_takes_the_session(alone: Desk) -> None:
    """The refusal is about a new VM alone: a session that joins a running one needs none."""
    device = alone.scene.device
    _task, first = alone.started()
    refuse(alone, first, SHORT)
    beat(alone, device, {**REPORT, "pool_ready": 1})
    assert isinstance(decide(alone), NoPlacement)
    alone.vm(device, "running")
    assert decide(alone) == Placement(device.id, 2500)


def test_a_runner_of_the_release_before_reports_no_refusal(alone: Desk) -> None:
    """A refused start without figures: one next attempt, nothing stored, and the next report decides as before."""
    device = alone.scene.device
    older = {key: value for key, value in REPORT.items() if key != diskroom.CONTAINER_STARTING}
    beat(alone, device, older)
    task, first = alone.started()
    refuse(alone, first, None)
    assert stored(alone) == []
    assert len(mains(alone, task)) == 2
    assert online_candidates(alone) == [(device.id, True)]
    beat(alone, device, {**older, "pool_ready": 1})
    assert jobs.sweep(alone.hub.app.state.hub) == 1
    assert [row[1] for row in mains(alone, task)] == ["failed", "requested"]
    assert mains(alone, task)[1][2] == device.id


def test_a_repeated_report_stores_one_refusal_and_starts_one_attempt(alone: Desk) -> None:
    task, first = alone.started()
    refuse(alone, first, SHORT)
    alone.hub.clock.advance(1)
    assert not alone.transition(first, "failed", refusals.REASON, refusal=Refused("memory", NEED, 0)).changed
    assert [row[4] for row in stored(alone)] == [900]
    assert len(mains(alone, task)) == 2
    with alone.hub.pool.connection() as connection, connection.transaction():
        assert not refusals.record(connection, first, SHORT, alone.hub.clock())
        assert not refusals.record(connection, uuid7(), SHORT, alone.hub.clock())  # no such session


def test_only_a_refusal_for_capacity_is_stored(alone: Desk) -> None:
    _task, first = alone.started()
    alone.walk(first, "vm_assigning")
    alone.transition(first, "failed", "vm_start_failed", refusal=SHORT)
    assert stored(alone) == []


def test_a_refusal_no_reported_figure_can_end_holds_nothing_back(alone: Desk) -> None:
    """A device that does not report the figure could never show that it changed: the refusal is stored as ended."""
    device = alone.scene.device
    alone.set_capacity(device, CAPACITY)
    _task, first = alone.started()
    refuse(alone, first, SHORT)
    assert stored(alone)[0][5] is None
    assert ended(alone) == [alone.hub.clock()]


def test_a_figure_the_device_no_longer_reports_ends_the_refusal(alone: Desk) -> None:
    _task, first = alone.started()
    refuse(alone, first, SHORT)
    beat(alone, alone.scene.device, dict(CAPACITY))
    assert ended(alone) == [alone.hub.clock()]


def test_the_figure_of_each_resource() -> None:
    assert refusals.reported_mib("memory", {}) is None
    assert refusals.reported_mib("disk", {}) is None
    assert refusals.reported_mib("memory", {"memory_free_mib": 500, "memory_queued_mib": 200}) == 300
    both = {"memory_free_mib": 500, "memory_measured_free_mib": 900, "memory_queued_mib": 1000}
    assert refusals.reported_mib("memory", both) == 0
    assert refusals.reported_mib("disk", {"disk_free_mib": 700}) == 700
    container = {"disk_free_mib": 700, "disk_container_free_mib": 600, "disk_container_starting_mib": 100}
    assert refusals.reported_mib("disk", container) == 500


def test_a_refusal_holds_back_a_vm_of_its_size_or_a_larger_one() -> None:
    found = refusals.standing(["memory:8400:100", "disk:15360:50"])
    assert found == (Refused("disk", 15360, 50), Refused("memory", 8400, 100))
    assert refusals.standing(None) == ()
    assert refusals.holds((), NEED, START) == ""
    assert refusals.holds(found, 8399, 15359) == ""
    assert refusals.holds(found, 8400, 15359) == "memory need_mib=8400 free_mib=100 refused=unchanged"
    assert refusals.holds(found, 8399, START) == f"disk need_mib={START} free_mib=50 refused=unchanged"


def test_the_device_list_names_the_newest_refusal(alone: Desk) -> None:
    device, org = alone.scene.device, alone.scene.org

    def listed() -> dict[str, Any]:
        response = alone.scene.writer.browser.get(f"/v1/orgs/{org}/devices")
        assert response.status_code == 200, response.text
        return {item["device_id"]: item.get("vm_refusal") for item in response.json()["devices"]}

    assert listed()[device.id] is None
    _task, first = alone.started()
    refuse(alone, first, SHORT)
    at = alone.hub.clock()
    shown = {"resource": "memory", "need_mib": NEED, "free_mib": 900, "refused_at": format_time(at), "changed_at": None}
    assert listed()[device.id] == shown
    assert listed()[alone.scene.other_device.id] is None
    beat(alone, device, {**REPORT, "memory_measured_free_mib": 0})
    assert listed()[device.id] == {**shown, "changed_at": format_time(alone.hub.clock())}
    with alone.hub.pool.connection() as connection:
        assert refusals.newest(connection, []) == {}


def test_a_refusal_reaches_the_open_pages_at_once(alone: Desk, published: MemoryPublisher) -> None:
    """The frame with the value of the device list, to the organization that lists the device, when the refusal is
    stored; its end comes with the heartbeat that ended it, and nothing is sent for a heartbeat that ended none."""
    device = alone.scene.device
    _task, first = alone.started()
    published.clear()
    refuse(alone, first, SHORT)
    at = alone.hub.clock()
    shown = {"resource": "memory", "need_mib": NEED, "free_mib": 900, "refused_at": format_time(at), "changed_at": None}
    sent = [item for item in published.items() if item.frame == refusals.FRAME]
    org = UUID(alone.scene.org)
    assert [(item.audience, item.data, item.wg_id) for item in sent] == [
        (Audience("org", org), {"device_id": device.id, "vm_refusal": shown}, None)
    ]
    contracts_registry().validate("ws/sse/device_refusal.json", sent[0].data)
    assert beat(alone, device, {**REPORT, "pool_ready": 1}).refused == ()
    found = beat(alone, device, {**REPORT, "memory_measured_free_mib": 0}).refused
    ended_now = {**shown, "changed_at": format_time(alone.hub.clock())}
    assert found == ((org, {"device_id": device.id, "vm_refusal": ended_now}),)
    published.clear()
    refusals.announce(found)
    assert [(item.audience, item.frame, item.data) for item in published.items()] == [
        (Audience("org", org), refusals.FRAME, found[0][1])
    ]
