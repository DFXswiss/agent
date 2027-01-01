"""Daemon task of the hub's notices (ADR-027 section 4 `<area>/tasks.py:TASKS`): `notices` fetches and hands them
(`delivery.run`, ADR-1316 P4) and listens for `NOTIFY runner_notices` on its own connection, sent by the journal's
observer when the guest accepted or refused a prompt that holds jobs (`session_state`) and delivered after the commit;
a missed notification costs at most the tick of `delivery.run`."""

from __future__ import annotations

import asyncio
from typing import Any

import psycopg

from agent_runner.github import events
from agent_runner.notices import delivery
from agent_runner.registry import TaskSpec

LISTEN_RETRY_S = 1.0


async def listen(context: Any) -> None:
    """Wake the fetch on every `NOTIFY runner_notices`; reconnects after a database failure."""
    while True:
        try:
            async with await psycopg.AsyncConnection.connect(context.dsn, autocommit=True) as conn:
                await conn.execute(f"LISTEN {delivery.CHANNEL}")
                delivery.wake(context)
                while True:
                    async for _ in conn.notifies(timeout=events.TICK_S, stop_after=1):
                        delivery.wake(context)
        except psycopg.Error as exc:
            context.log.write(f"runner.notices listen_failed error={type(exc).__name__}\n")
            context.log.flush()
        await context.host.sleep(LISTEN_RETRY_S)


async def run_notices(context: Any) -> None:
    listener = asyncio.ensure_future(listen(context))
    try:
        await delivery.run(context)
    finally:
        listener.cancel()
        await asyncio.gather(listener, return_exceptions=True)


TASKS = [TaskSpec("notices", run_notices)]
