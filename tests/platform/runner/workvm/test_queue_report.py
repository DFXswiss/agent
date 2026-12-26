"""The work VM requests in the device's VM start queue (VM-QUEUE, `agent_runner.admission.Admission.report`): each
waiting request names its task and size, and the reason it waits is one of the admission's reasons - `turn` behind an
earlier request, `disk` for the disk room - never "no slot": a request that waits only for a slot names no reason."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Callable
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_runner.github import snapshot
from agent_runner.sessions.records import LocalSession
from agent_runner.store.migrate import migrate
from agent_runner.workvm import manager, records
from agent_runner.workvm.manager import SIZES, WorkVms

from .kit import ORG, START, TASK, TASK_B, WG, World, session

TASK_C = "0193000a-0000-7000-8000-0000000000c1"
TASK_D = "0193000a-0000-7000-8000-0000000000d1"


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    assert migrate(runner_dsn).status == "applied"
    created = World(dsn=runner_dsn, tmp=tmp_path)
    with psycopg.connect(runner_dsn, autocommit=True) as conn:  # every VM in use: none gives its slot away
        for task_id in (TASK, TASK_B, TASK_C, TASK_D):
            conn.execute(
                "INSERT INTO runner.session (id, task_id, org_id, wg_id, state, depth, created_at)"
                " VALUES (%s, %s, %s, %s, 'working', 0, %s)",
                ("0193000b" + task_id[8:], task_id, ORG, WG, START),
            )

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


def of(task_id: str) -> LocalSession:
    return session("0193000b" + task_id[8:], task_id=task_id)


def hold_polls(vms: WorkVms) -> None:
    """The queue's poll never ends: only a slot that becomes free wakes a waiting request."""

    async def hold(_seconds: float) -> None:
        await asyncio.Event().wait()

    vms.deps.sleep = hold


async def until(check: Callable[[], bool], what: str) -> None:
    for _ in range(500):
        if check():
            return
        await asyncio.sleep(0.01)
    pytest.fail(f"not reached: {what}")


def entries(vms: WorkVms) -> list[dict[str, Any]]:
    found = vms.deps.admission.report()["entries"]
    assert isinstance(found, list)
    return found


def test_a_request_behind_another_waits_for_its_turn_and_one_without_a_slot_names_no_reason(world: World) -> None:
    async def body(vms: WorkVms) -> list[dict[str, Any]]:
        await vms.request(of(TASK), {"cpus": 4})
        await vms.request(of(TASK_B), {"cpus": 4})  # both slots are held
        hold_polls(vms)
        first = asyncio.ensure_future(vms.request(of(TASK_C), {"cpus": 4}))
        await until(lambda: len(vms.queue) == 1, "C waits")
        second = asyncio.ensure_future(vms.request(of(TASK_D), {"cpus": 4}))
        await until(lambda: len(vms.queue) == 2 and len(entries(vms)) == 2, "D waits")
        await until(lambda: entries(vms)[1]["reason"] == "turn", "D looked")
        found = entries(vms)
        await vms.close_task(TASK)
        await asyncio.wait_for(first, 5)
        await vms.close_task(TASK_B)
        await asyncio.wait_for(second, 5)
        assert entries(vms) == []
        return found

    waiting = world.run(body)
    cpus, memory_mib, _disk = SIZES[4]
    assert [(entry["kind"], entry["task_id"], entry["memory_mib"], entry["cpus"]) for entry in waiting] == [
        ("work", TASK_C, memory_mib, cpus),
        ("work", TASK_D, memory_mib, cpus),
    ]
    # C waits only for a slot - RAM and CPU are free, so it names no reason (never "no slot"); D waits behind C
    assert [entry["reason"] for entry in waiting] == [None, "turn"]


def test_a_request_the_disk_quota_holds_back_names_disk(world: World) -> None:
    world.settings = dataclasses.replace(world.settings, slots=3)
    world.disk_free_gib, world.disk_written_gib = 120, 45  # measured free disk (#1855)

    async def body(vms: WorkVms) -> list[dict[str, Any]]:
        await vms.request(of(TASK), {"cpus": 4})
        await vms.request(of(TASK_B), {"cpus": 4})  # 30 GiB are left: less than the reserve and a start, none to delete
        hold_polls(vms)
        waiting = asyncio.ensure_future(vms.request(of(TASK_C), {"cpus": 4}))
        await until(lambda: bool(entries(vms)) and entries(vms)[0]["reason"] == "disk", "C waits for disk")
        found = entries(vms)
        await vms.close_task(TASK)
        await asyncio.wait_for(waiting, 5)
        return found

    [entry] = world.run(body)
    assert (entry["task_id"], entry["reason"]) == (TASK_C, "disk")


def test_a_stopped_vm_that_waits_names_its_task_and_size(world: World) -> None:
    async def body(vms: WorkVms) -> list[dict[str, Any]]:
        await vms.request(of(TASK), {"cpus": 4})
        found = await records.for_scope(vms.deps.db, task_id=TASK, session_id=None)
        assert found is not None
        await vms.stop(found, reason="idle")
        await vms.request(of(TASK_B), {"cpus": 4})
        await vms.request(of(TASK_C), {"cpus": 4})  # takes the stopped VM's slot 0
        hold_polls(vms)
        resumed = asyncio.ensure_future(vms.request(of(TASK), {"cpus": 4}))
        await until(lambda: len(entries(vms)) == 1, "the stopped VM waits")
        queued = entries(vms)
        await vms.close_task(TASK_C)
        await asyncio.wait_for(resumed, 5)
        return queued

    [entry] = world.run(body)
    cpus, memory_mib, _disk = SIZES[4]
    assert (entry["task_id"], entry["memory_mib"], entry["cpus"], entry["reason"]) == (TASK, memory_mib, cpus, None)


def test_the_login_vm_names_no_task() -> None:
    assert manager._task_of(manager.NO_ID) is None
    assert manager._task_of(TASK) == TASK
