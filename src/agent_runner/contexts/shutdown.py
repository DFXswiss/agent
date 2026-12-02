"""Shutdown hook of the context area (HOT-40): the worker processes of the archive check (`offload`) and the threads of
the bulk file work (`bulkio`, HOT-49) end with the daemon."""

from __future__ import annotations

import asyncio
from typing import Any

from agent_runner import bulkio
from agent_runner.contexts import offload
from agent_runner.registry import ShutdownHook


async def stop_workers(_context: Any) -> None:
    await asyncio.to_thread(offload.shutdown)
    await asyncio.to_thread(bulkio.shutdown)


HOOKS = [ShutdownHook("archive-workers", stop_workers)]
