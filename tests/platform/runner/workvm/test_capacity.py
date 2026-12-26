"""Work VMs in the device capacity (ADR-075 section 2, `workvm/capacity.py:USAGE` and `RECLAIM`; ADR-059 addendum 4:
the task and session VMs and the pool yield to workgroup VMs)."""

from __future__ import annotations

import asyncio
import dataclasses
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from agent_runner import registry
from agent_runner.vm.capacity import Usage, vm_footprint_mib
from agent_runner.workvm import capacity, records

from .kit import START, TASK_B
from .test_records import ROW, dsn, run

__all__ = ["dsn"]


def test_live_work_vms_and_pool_entries_count_against_the_budget(dsn: str) -> None:
    async def body(db: Any) -> list[Usage]:
        context = SimpleNamespace(pool=db)
        empty = await capacity.usage(context)
        await records.insert(db, ROW)
        await records.insert(
            db,
            dataclasses.replace(
                ROW, id="wvm-0000000c", lima_name="wp-t-c", slot=2, task_id=TASK_B, requested_by=TASK_B, state="stopped"
            ),
        )
        await records.insert(
            db,
            dataclasses.replace(
                ROW, id="wvm-0000000d", lima_name="wp-t-d", slot=3, scope="run", session_id=ROW.task_id
            ),
        )
        await records.pool_add(db, records.Pooled("wp-t-wvm-0000000b", 1, "img", 4096, "starting", START))
        return [empty, await capacity.usage(context)]

    assert run(dsn, body) == [
        Usage(0, 0),
        # running work keeps its RAM (the task and the run VM); the pool entry yields to a workgroup VM; only
        # what is being started is charged a disk, 16 GiB as every start (ADR-2928): the free space shows the others;
        # the pool entry still boots, so it settles with its memory and host share (ADR-364 addendum of 2026-12-15),
        # and the keys name the VMs that hold memory - not the stopped one (`Admission.settling_mib`)
        Usage(
            vms=3,
            memory_mib=2 * 8192 + 4096,
            yielding_vms=1,
            yielding_mib=4096,
            disk_starting_gib=16,
            settling_mib=vm_footprint_mib(4096),
            keys=frozenset({ROW.id, "wvm-0000000d", "wp-t-wvm-0000000b"}),
        ),
    ]


def test_idle_task_and_session_vms_yield(dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """HOT-50 (ADR-364): an idle work VM holds no room another VM needs. 18 of 20 work VMs had not run a command for
    more than ten minutes and still held the host; now the idle ones count as yielding (asked without a guest call)."""
    asked: list[bool] = []

    class Fake:
        pool_gib = 60  # the disk of a pool clone (`WorkVms.pool_gib`); no pool entry here

        async def idle(self, *, jobs: bool = True) -> list[Any]:
            asked.append(jobs)
            return [ROW]

    async def body(db: Any) -> Usage:
        await records.insert(db, ROW)
        return await capacity.usage(SimpleNamespace(pool=db))

    monkeypatch.setattr(capacity, "existing", lambda context: Fake())
    assert run(dsn, body) == Usage(vms=1, memory_mib=8192, yielding_vms=1, yielding_mib=8192, keys=frozenset({ROW.id}))
    assert asked == [False]


def test_only_what_is_being_started_is_charged_a_disk(dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-2928: a start is charged 16 GiB at most, a smaller disk its own size; a pool entry made before its disk was
    recorded counts as a pool clone (`WorkVms.pool_gib`), and what runs, is ready or stopped is charged nothing."""

    class Fake:
        pool_gib = 12

        async def idle(self, *, jobs: bool = True) -> list[Any]:
            return []

    async def body(db: Any) -> Usage:
        await records.insert(db, ROW)  # running
        await records.insert(db, dataclasses.replace(ROW, id="wvm-0000000c", lima_name="wp-t-c", slot=1,
                                                     task_id=str(uuid4()), state="starting", disk_gib=60))  # fmt: skip
        await records.pool_add(db, records.Pooled("wp-t-wvm-0000000b", 2, "img", 8192, "ready", START, 60))
        await records.pool_add(db, records.Pooled("wp-t-wvm-0000000e", 3, "img", 8192, "starting", START))
        return await capacity.usage(SimpleNamespace(pool=db))

    monkeypatch.setattr(capacity, "existing", lambda context: Fake())
    assert run(dsn, body).disk_starting_gib == 16 + 12


def test_reclaim_asks_the_work_vms_to_give_way(monkeypatch: pytest.MonkeyPatch) -> None:
    class Fake:
        async def give_way(self, need_mib: int) -> int:
            return need_mib - 1

    assert asyncio.run(capacity.reclaim(SimpleNamespace(), 8192)) == 0  # no work VMs on this device
    monkeypatch.setattr(capacity, "existing", lambda context: Fake())
    assert asyncio.run(capacity.reclaim(SimpleNamespace(), 8192)) == 8191


def test_the_provider_is_registered() -> None:
    assert capacity.USAGE in registry.capacity_usages()
    assert capacity.RECLAIM in registry.capacity_reclaimers()
