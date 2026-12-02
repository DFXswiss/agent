"""Daemon task of the self-check area: `self-check` - the daemon ends itself for a restart when the system has refused
it threads, open files or processes for a minute (`selfcheck.check`)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any

from agent_runner.registry import TaskSpec
from agent_runner.selfcheck.check import ATTRIBUTE, PROBE_S, SelfCheck, probe


async def watch(
    context: Any,
    *,
    probe_s: float = PROBE_S,
    clock: Callable[[], float] = time.monotonic,
    look_once: Callable[[], str | None] = probe,
) -> None:
    """Look every `probe_s` until the daemon stops; the check lives on the context for the metrics. A restart of the
    task keeps the check of the daemon (its counters and its series)."""
    check = vars(context).get(ATTRIBUTE)
    if check is None:
        check = SelfCheck(context.log, getattr(context, "restart", None), clock, look_once=look_once)
        setattr(context, ATTRIBUTE, check)
    while not context.stopping.is_set():
        check.look()
        await asyncio.sleep(probe_s)


async def run(context: Any) -> None:
    await watch(context)


TASKS = [TaskSpec("self-check", run)]
