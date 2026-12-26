"""The pool for work over a whole repository (CONTRIBUTING.md): two threads, so it never takes every core."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

WORKERS = 2
_POOL = ThreadPoolExecutor(WORKERS, thread_name_prefix="bulkio")


async def run(work: Callable[..., Any], *args: Any) -> Any:
    """`work(*args)` in the pool; its exception reaches the caller."""
    return await asyncio.get_running_loop().run_in_executor(_POOL, work, *args)
