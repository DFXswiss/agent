"""U-HUB-scheduler (CPU, ADR-626): the hub places a new session by the CPU load its devices report, counted with the
sessions it placed there that do not work yet, and logs why (03-api.md section 4.6.2, `agent_hub.scheduler.load`)."""

from __future__ import annotations

import logging

import pytest

from agent_hub.scheduler import load
from tests.platform.hub.device.support import org_device_scene
from tests.platform.hub.orgs.support import World, new_id
from tests.platform.hub.tasks.support import CAPACITY, Desk


def cpu(load_pct: int) -> dict[str, int]:
    return {**CAPACITY, "cpus": 36, "cpu_load_pct": load_pct, "cpu_load_max_pct": 94}


def starting(desk: Desk) -> dict[str, int]:
    with desk.hub.pool.connection() as connection:
        found = load.candidates(connection, desk.wg, desk.hub.clock(), 30)
    return {item.device_id: item.starting for item in found}


def test_a_device_over_its_cpu_bound_is_passed_over(world: World, caplog: pytest.LogCaptureFixture) -> None:
    desk = Desk(org_device_scene(world))
    device, other = desk.scene.device, desk.scene.other_device
    desk.online(device, cpu(97))  # more free slots and a warm pool, but over its bound
    desk.online(other, {**cpu(60), "vm_slots_free": 1, "pool_ready": 0})
    assert starting(desk) == {device.id: 0, other.id: 0}
    caplog.set_level(logging.INFO, logger="agent_hub.scheduler")
    _task, session = desk.started()
    assert desk.session(session)["device_id"] == other.id
    # the placed session is a start in flight there until it works
    assert starting(desk) == {device.id: 0, other.id: 1}
    placed = [record.getMessage() for record in caplog.records if "scheduler.placed" in record.getMessage()]
    assert placed == [
        f"scheduler.placed session={session} device={other.id} level=3 new_vm=yes cpu=60+0/94 starting=0"
        f" memory_free_mib=0 passed_over={device.id}:cpu_over"
    ]
    # under its bound and within one step of the other device's headroom (44 against 31 with the start in flight),
    # the ordinary order decides again: the device with more free slots
    desk.online(device, cpu(50))
    _task, second = desk.started()
    assert desk.session(second)["device_id"] == device.id
    assert starting(desk) == {device.id: 1, other.id: 1}


def test_a_session_waiting_at_its_terminal_is_no_start_in_flight(world: World) -> None:
    """A main session started without a first prompt (KONZEPT E-56, `start`) counts while it starts, not while it waits
    in `prompt_delivering` for the person (the watchdog's `at_terminal`), and again once a prompt waits for delivery."""
    desk = Desk(org_device_scene(world))
    device, other = desk.scene.device, desk.scene.other_device
    desk.online(device, cpu(50))
    desk.online(other, {**cpu(90), "vm_slots_free": 1, "pool_ready": 0})
    writer = desk.scene.writer
    task = new_id()
    meta = desk.scene.wg_event(writer, "task.meta", task=task, scope_id=desk.wg, wg=desk.wg)
    body = {"task_id": task, "wg_id": desk.wg, "events": [meta], "start": True}
    response = writer.browser.post("/v1/tasks", json=body)
    assert response.status_code == 200, response.text
    session = response.json()["session"]["session_id"]
    assert desk.session(session)["device_id"] == device.id
    assert starting(desk) == {device.id: 1, other.id: 0}
    desk.walk(
        session, "vm_assigning", "vm_ready", "sandbox_ready", "agent_starting", "prompt_delivering", device=device
    )
    assert starting(desk) == {device.id: 0, other.id: 0}  # its start is done: it waits for the person
    assert desk.prompt(writer, task).json()["session_id"] == session
    assert starting(desk) == {device.id: 1, other.id: 0}  # a prompt waits for delivery: a start in flight again
