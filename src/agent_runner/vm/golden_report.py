"""The report of the golden images on this device (outbox item `goldens`, contracts/changes/VM-STAND.md, ADR-093 addendum
VM-STAND).

The task `vm-goldens` sends the whole set - version, state, when each was built, the written blocks of its instance
directory - when the set, a state or a size in whole GiB changed since the last report. Every write of `runner.golden`
wakes it (`NOTIFY runner_golden`, sent by the table's own trigger, so also for `agent-runner image build`, a process of
its own); `PERIOD_S` only notices a size that grew and a notification lost with the connection. A golden that is being
built has no size: its disk still grows.

It reports only while the hub's newest device state says `report_goldens`: an older hub refuses a push with a kind it
does not know. Until then it looks every `WAIT_S`. A device that is not enrolled and the central executor's Linux host
(`vm.tasks.vm_free`) report nothing. The device measures and reports; it decides nothing from it (rule E-76).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg

from agent_runner.vm import records
from agent_runner.vm.capacity import GIB, allocated_bytes
from agent_runner.vm.pool import format_time

CHANNEL = "runner_golden"
PERIOD_S = 60.0
WAIT_S = 5.0
RETRY_S = 1.0
MAX_GOLDENS = 32
"""The most goldens one report names (`outbox/goldens.json`), the newest first."""


def wanted(desired: Mapping[str, Any] | None) -> bool:
    """Whether the hub of this device state takes the item."""
    return desired is not None and desired.get("report_goldens") is True


async def measure(db: Any, lima_home: str) -> list[dict[str, Any]]:
    """Every golden of the store as the item names it."""
    found = []
    for row in (await records.goldens(db))[:MAX_GOLDENS]:
        building = row["state"] == "building"
        size = None if building else await asyncio.to_thread(allocated_bytes, Path(lima_home) / row["lima_name"])
        found.append(
            {
                "version": row["version"],
                "state": row["state"],
                "built_at": None if row["built_at"] is None else format_time(row["built_at"]),
                "allocated_bytes": size,
            }
        )
    return found


def shape(goldens: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    """What a new report is worth sending for: the set, the states and the sizes in whole GiB."""
    return [
        (
            golden["version"],
            golden["state"],
            golden["built_at"],
            None if golden["allocated_bytes"] is None else golden["allocated_bytes"] // GIB,
        )
        for golden in goldens
    ]


class Report:
    """The reports of one daemon; `last` is the shape of the newest one it enqueued."""

    def __init__(
        self,
        db: Any,
        lima_home: str,
        sync: Any,
        desired: Callable[[], Mapping[str, Any] | None],
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.db = db
        self.lima_home = lima_home
        self.sync = sync
        self.desired = desired
        self.now = now
        self.last: list[tuple[Any, ...]] | None = None

    async def step(self) -> float:
        """Report the goldens when they changed; how long to wait for the next change at most."""
        if not wanted(self.desired()):
            self.last = None
            return WAIT_S
        at = self.now()
        goldens = await measure(self.db, self.lima_home)
        found = shape(goldens)
        if found != self.last:
            async with self.db.connection() as conn, conn.transaction():
                await self.sync.enqueue(conn, "goldens", {"at": format_time(at), "goldens": goldens})
            self.last = found
            self.sync.pusher.notify()
        return PERIOD_S


async def run(context: Any, report: Report) -> None:
    """The loop of the task `vm-goldens` (module docstring)."""
    while not context.stopping.is_set():
        try:
            async with await psycopg.AsyncConnection.connect(context.dsn, autocommit=True) as conn:
                await conn.execute(f"LISTEN {CHANNEL}")
                while not context.stopping.is_set():
                    wait = await report.step()
                    async for _ in conn.notifies(timeout=wait, stop_after=1):
                        pass
        except psycopg.Error as exc:
            context.log.write(f"runner.vm_goldens listen_failed error={type(exc).__name__}\n")
            context.log.flush()
            await context.host.sleep(RETRY_S)
