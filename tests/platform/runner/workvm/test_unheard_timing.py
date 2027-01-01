"""The first read of the failures no session got (`records.unheard_read`) stays within 100 ms per statement at a long
history of deleted work VMs of this device (Review 2 of #4944).

Volume: `DELETED` deleted VMs, and before each of the `ROUNDS` + 1 reads a current failure of both kinds of a living VM
and of a deleted one. No plan reads `runner.workvm` by a `Seq Scan`: only the VMs with a failure are looked up, by the
primary key. The test marked `timing` holds the bound, in a measuring run of the response times
(`-p response_times_recorder`). The test of every run (ADR-3753) judges the same answers and plans on the smaller volume
`PLANNED`, no time."""

from __future__ import annotations

import re
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_runner.workvm import records
from agent_runner.workvm.manager import WorkVms

from .kit import World, session
from .test_task_volume import world

__all__ = ["world"]

DELETED = 100_000
PLANNED = 5_000
"""The volume of the test of every run, whose plans must meet the same conditions."""
ROUNDS = 20
BOUND_MS = 100.0
SEEDED = (
    "INSERT INTO runner.workvm SELECT old.* FROM runner.workvm vm, generate_series(1, %s) AS i,"
    " LATERAL jsonb_populate_record(vm, jsonb_build_object('id', 'wvm-' || lpad(to_hex(i), 8, '0'),"
    " 'lima_name', 'old-' || i, 'state', 'deleted', 'deleted_at', vm.created_at)) AS old WHERE vm.id = %s"
    " ON CONFLICT (id) DO NOTHING"
)
"""The deleted VMs, each like the living one, whose random ID may be one of theirs."""
ENDED = "wvm-00000001"
"""A deleted VM whose failures are still stored."""


class Timed:
    """A store that keeps the plan of every statement where asked, and the ms each took."""

    def __init__(self, db: Any, *, explain: bool = False) -> None:
        self.db = db
        self.explain = explain
        self.plans: list[str] = []
        self.took: list[float] = []
        self.conn: Any = None

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[Timed]:
        async with self.db.connection() as self.conn:
            yield self

    async def execute(self, query: str, params: Any = None) -> Any:
        if self.explain:
            plan = await (await self.conn.execute("EXPLAIN " + query, params)).fetchall()
            self.plans.append("\n".join(str(row[0]) for row in plan))
        began = time.perf_counter()
        cursor = await self.conn.execute(query, params)
        self.took.append((time.perf_counter() - began) * 1000)
        return cursor


def _measured(world: World, deleted: int) -> list[float]:
    """The ms of every statement; the answers and the plans are judged here."""
    took: list[float] = []

    async def body(vms: WorkVms) -> None:
        db = vms.deps.db
        await vms.request(session(), {"cpus": 4})
        [vm] = await records.live(db)
        async with db.connection() as conn:
            await conn.execute(SEEDED, (deleted, vm.id))
            await conn.execute("ANALYZE runner.workvm")
        now = datetime.now(UTC)
        times = {"since": now - timedelta(seconds=120), "until": now}
        living = {(vm.id, kind): ("late", now) for kind in ("volume", "resume")}
        ended = {(ENDED, kind): ("late", now) for kind in ("volume", "resume")}
        for explain in [*[False] * (ROUNDS + 1), True]:
            await records.unheard_write(db, [], living | ended)
            timed = Timed(db, explain=explain)
            assert await records.unheard_read(timed, **times) == living
            if not explain:
                took.extend(timed.took)
        plans = "\n\n".join(timed.plans)
        assert re.search(r"Seq Scan on workvm\b", plans) is None, plans
        assert "workvm_pkey" in plans, plans

    world.run(body)
    return took


def test_the_failures_of_deleted_vms_are_found_by_their_key(world: World) -> None:
    _measured(world, PLANNED)


@pytest.mark.timing
def test_the_first_read_of_the_failures_stays_within_its_bound(world: World) -> None:
    took = _measured(world, DELETED)
    print(f"unheard_read: {len(took)} statements, first {took[0]:.1f} ms, slowest {max(took):.1f} ms")
    assert max(took) <= BOUND_MS, took
