"""Daemon task of the self-check area: `self-check` - the daemon ends itself for a restart when the system has refused
it threads or open files of its own for a minute (`selfcheck.check`).

The task looks with the daemon's clock and sleep (`Host.clock`, `Host.sleep`). The restarts are kept in
`runner.sync_state` (`check.STATE_KEY`: the restarts per reason and the wall times of the recent ones): read once when
the task first starts, written before the daemon is asked to end. The write uses a connection of the open pool and
needs no new thread; it is bounded by `SAVE_TIMEOUT_S`, and a failed write is logged and does not keep the daemon from
its restart."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import Awaitable, Callable
from typing import Any

from agent_runner.failplace import describe
from agent_runner.registry import TaskSpec
from agent_runner.selfcheck.check import ATTRIBUTE, PROBE_S, REASONS, STATE_KEY, SelfCheck, probe

SAVE_TIMEOUT_S = 2.0


async def load(pool: Any) -> tuple[dict[str, int], list[float]]:
    """The stored restarts per reason and the wall times of the recent ones (none without a pool or a stored value;
    an unreadable value counts as none)."""
    if pool is None:
        return {}, []
    async with pool.connection() as conn:
        cursor = await conn.execute("SELECT value FROM runner.sync_state WHERE key = %s", (STATE_KEY,))
        row = await cursor.fetchone()
    with contextlib.suppress(ValueError, TypeError, AttributeError, KeyError):
        stored = json.loads(row[0]) if row is not None else {"restarts": {}, "recent": []}
        counts = stored["restarts"]
        restarts = {reason: int(counts[reason]) for reason in REASONS if reason in counts}
        return restarts, [float(at) for at in stored["recent"]]
    return {}, []


async def save(pool: Any, check: SelfCheck) -> None:
    if pool is None:
        return
    value = json.dumps({"restarts": check.restarts, "recent": check.recent}, sort_keys=True)
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.sync_state (key, value) VALUES (%s, %s)"
            " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
            (STATE_KEY, value),
        )


async def _restart(context: Any, check: SelfCheck, reason: str) -> None:
    """Store the restart (best effort, bounded), then ask the supervisor to end the daemon."""
    try:
        await asyncio.wait_for(save(getattr(context, "pool", None), check), SAVE_TIMEOUT_S)
    except Exception as error:  # the restart matters more than its record
        context.log.write(f"runner.selfcheck save_failed {describe(error)}\n")
        context.log.flush()
    restart: Callable[[str], None] | None = getattr(context, "restart", None)
    if restart is not None:
        restart(reason)


async def watch(
    context: Any,
    *,
    probe_s: float = PROBE_S,
    clock: Callable[[], float] | None = None,
    sleep: Callable[[float], Awaitable[None]] | None = None,
    wall: Callable[[], float] = time.time,
    look_once: Callable[[], str | None] = probe,
) -> None:
    """Look every `probe_s` until the daemon stops or its restart is asked for; the check lives on the context for the
    metrics. A restart of the task keeps the check of the daemon (its counters and its series)."""
    pause = sleep or context.host.sleep
    check: SelfCheck | None = vars(context).get(ATTRIBUTE)
    if check is None:
        restarts, recent = await load(getattr(context, "pool", None))
        check = SelfCheck(
            context.log, clock or context.host.clock, wall, look_once=look_once, restarts=restarts, recent=recent
        )
        setattr(context, ATTRIBUTE, check)
    while not context.stopping.is_set():
        check.look()
        if check.due is not None:
            await _restart(context, check, check.due)
            return
        await pause(probe_s)


async def run(context: Any) -> None:
    await watch(context)


TASKS = [TaskSpec("self-check", run)]
