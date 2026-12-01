"""Daemon task `local-sessions` (ADR-308 section 7): every `PUMP_S` the text logs of the adopted local sessions are read
and their new records become `session.output` and `session.tool` events (`LocalSessions.pump`) until the daemon stops;
at the end each log is sent to its end. The task ends at once on a device that is not enrolled."""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

from agent_runner.localsessions.adopt import manager_for
from agent_runner.registry import TaskSpec

PUMP_S = 0.5


async def run_local(context: Any) -> None:
    manager = manager_for(context)
    if manager is None:
        return
    while not context.stopping.is_set():
        await manager.pump()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(context.stopping.wait(), PUMP_S)
    for session_id in list(manager.adopted):
        await manager.release(session_id)


TASKS = [TaskSpec("local-sessions", run_local)]
