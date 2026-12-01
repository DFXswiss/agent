"""Shutdown hook of the GitHub area (HOT-43): the worker processes of the repository walks (`workers`) end with the
daemon."""

from __future__ import annotations

import asyncio
from typing import Any

from agent_runner.github import workers
from agent_runner.registry import ShutdownHook


async def stop_workers(_context: Any) -> None:
    await asyncio.to_thread(workers.shutdown)


HOOKS = [ShutdownHook("github-workers", stop_workers)]
