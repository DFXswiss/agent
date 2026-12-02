"""Slots for the work of an operation that walks a whole repository (HOT-43).

A workspace export, a tarball and its rewrite, a merge and a workspace import read every file of the repository in
the runner's one process. On 2026-12-01 about ten sessions ran `github.merge_base` and `github.commit` at once: a
merge base that took under two minutes alone took 20 to 31 minutes then, two never ended, and commits took 20
minutes. All of them shared the same process and slowed each other down until each was slow.

`slot(context)`: at most `PARALLEL` such parts run at once per daemon (one `asyncio.Semaphore` on the context); the
others wait in the order they came, so each runs at the speed of one and the total stays the same. Callers hold a slot
only around the walk itself (`github.checkout`, the export of `github.commit`'s and `github.merge_base`'s pre-checks,
the executor of `github.merge_base`), never two at once, so slots never wait for each other. A wait longer than
`WAIT_LOG_S` is logged with the time waited.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

PARALLEL = 3
WAIT_LOG_S = 1.0
ATTRIBUTE = "github_heavy_slots"


def _semaphore(context: Any) -> asyncio.Semaphore:
    found = getattr(context, ATTRIBUTE, None)
    if found is None:
        found = asyncio.Semaphore(PARALLEL)
        setattr(context, ATTRIBUTE, found)
    return found


def line_writer(context: Any) -> Callable[[str], None] | None:
    """A writer of one line into the daemon's log stream (`context.log`) for the pre-checks, which have no session
    environment; None without one (FIX-03: an export slot waited for in a pre-check is logged as well)."""
    stream = getattr(context, "log", None)
    if stream is None:
        return None

    def write(text: str) -> None:
        stream.write(f"{text}\n")
        stream.flush()

    return write


@asynccontextmanager
async def slot(context: Any, what: str, log: Any = None) -> AsyncIterator[None]:
    """Hold one slot while the block runs (module docstring); `log(text)` gets a line after a long wait."""
    semaphore = _semaphore(context)
    started = time.monotonic()
    async with semaphore:
        waited = time.monotonic() - started
        if log is not None and waited > WAIT_LOG_S:
            log(f"runner.github heavy_wait what={what} waited_ms={int(waited * 1000)}")
        yield
