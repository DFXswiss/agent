"""Daemon task `mac` (17-dedicated-mac.md sections 5 to 7): the reconciliation after a restart, then every `INTERVAL`
seconds the release of expired, idle, lost and credit-less Macs and the advance of every erase (a done erase waits in
`setup` for the operator's confirmation of the new host key; once verified the box is free and a waiting request takes
it at its next poll)."""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

from agent_runner.mac.service import macs_for
from agent_runner.registry import TaskSpec

INTERVAL = 30.0


async def run_mac(context: Any) -> None:
    macs = macs_for(context)
    if macs is None:
        return
    await macs.reconcile()
    while not context.stopping.is_set():
        await macs.idle_pass()
        await macs.erase_pass()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(context.stopping.wait(), INTERVAL)


TASKS = [TaskSpec("mac", run_mac)]
