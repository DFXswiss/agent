"""Work VMs in the device capacity (ADR-075 section 2, `workvm/capacity.py:USAGE` and `RECLAIM`; ADR-059 addendum 4:
the task and session VMs and the pool yield to workgroup VMs)."""

from __future__ import annotations

import asyncio
import dataclasses
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner import registry
from agent_runner.vm.capacity import Usage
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
        await records.pool_add(db, records.Pooled("wp-t-wvm-0000000b", 1, "img", 4096, "ready", START))
        return [empty, await capacity.usage(context)]

    assert run(dsn, body) == [
        Usage(0, 0),
        # running work keeps its RAM and vCPUs (the task and the run VM, ROW.cpus each); the pool entry (a standard VM
        # of 4 vCPUs) yields to a workgroup VM; the stopped VM reserves nothing (ADR-364 addendum 1)
        Usage(
            vms=3,
            memory_mib=2 * 8192 + 4096,
            yielding_vms=1,
            yielding_mib=4096,
            cpus=2 * ROW.cpus + 4,
            yielding_cpus=4,
        ),
    ]


def test_idle_task_and_session_vms_yield(dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """HOT-50 (ADR-364): an idle work VM holds no room another VM needs. 18 of 20 work VMs had not run a command for
    more than ten minutes and still held the host; now the idle ones count as yielding (asked without a guest call)."""
    asked: list[bool] = []

    class Fake:
        async def idle(self, *, jobs: bool = True) -> list[Any]:
            asked.append(jobs)
            return [ROW]

    async def body(db: Any) -> Usage:
        await records.insert(db, ROW)
        return await capacity.usage(SimpleNamespace(pool=db))

    monkeypatch.setattr(capacity, "existing", lambda context: Fake())
    assert run(dsn, body) == Usage(
        vms=1, memory_mib=8192, yielding_vms=1, yielding_mib=8192, cpus=ROW.cpus, yielding_cpus=ROW.cpus
    )
    assert asked == [False]


def test_reclaim_asks_the_work_vms_to_give_way(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[int, int]] = []

    class Fake:
        async def give_way(self, need_mib: int, *, need_cpus: int = 0) -> int:
            asked.append((need_mib, need_cpus))
            return need_mib - 1

    assert asyncio.run(capacity.reclaim(SimpleNamespace(), 8192)) == 0  # no work VMs on this device
    monkeypatch.setattr(capacity, "existing", lambda context: Fake())
    assert asyncio.run(capacity.reclaim(SimpleNamespace(), 8192)) == 8191
    assert asyncio.run(capacity.reclaim(SimpleNamespace(), 8192, 4)) == 8191  # the vCPUs it lacks too
    assert asked == [(8192, 0), (8192, 4)]


def test_the_provider_is_registered() -> None:
    assert capacity.USAGE in registry.capacity_usages()
    assert capacity.RECLAIM in registry.capacity_reclaimers()
