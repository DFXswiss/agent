"""The bases of one pass of the merge executor beside each other (ADR-1660 section 4, `executor.run_pass`).

Before, a pass carried one base after the other, so a request waited for the writes of every base before it: a merge
into one repository that GitHub answered slowly held up a finished pull request of another one. Now up to `WORKERS`
bases of a pass are carried at the same time, each on a thread of its own. Nothing else of a request changes: each base
is claimed under its own advisory lock, never while a request of it is running (`executor._claim`), and every check
before the write is the same. Merges into one base stay strictly one after the other: a pass never carries a base on two
threads, and two processes never could.

**What comes while a pass runs**: the job runs one pass at a time, so a request queued meanwhile would wait for the
slowest base of the pass. While a base is still being carried, a wake of the job (`agent_hub.jobs.wake`) has the pass
read the due bases once more, and the new ones take the free threads. So does the end of a base that was being carried
at such a read, which left it out. After `PASS_SECONDS` a pass takes no more, so the steps before the claims (leases
that ran out, requests that wait for facts) get their turn; the wake then begins the next pass."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextvars import copy_context
from uuid import UUID

from agent_hub.jobs import wakes
from agent_hub.merging.basewait import EXECUTE_JOB

Base = tuple[UUID, str, str]
"""An organization, a repository and a base of it."""
WORKERS = 3
"""The most bases carried at the same time. Each uses at most one connection at a time and none while GitHub is asked;
the pass itself uses none meanwhile. So the executor takes at most two connections more than one pass of a job, and with
the jobs beside it (`agent_hub.jobs.runner.JOB_WORKERS_MAX`, five) at most seven of the ten of the general pool: the
requests keep theirs."""
PASS_SECONDS = 30.0
"""How long after its begin a pass still takes bases that became due meanwhile."""
LOOK_SECONDS = 0.5
"""How often a pass that waits for its threads looks whether the job was woken, a comparison in memory."""
_monotonic = time.monotonic


def carry(due: Callable[[], Sequence[Base]], one: Callable[[Base], int]) -> int:
    """Carry every base `due` names with `one`, which answers how many requests it moved, in the order of `due` and at
    most `WORKERS` at once; the sum. `due` reads the database and leaves out a base with a running request. After an
    error of `one` no further base begins; it is raised once the others ended."""
    began, seen = _monotonic(), wakes(EXECUTE_JOB)  # before the read: a wake after it is never lost
    waiting = deque(due())
    if not waiting:
        return 0
    moved = 0
    error: Exception | None = None
    running: dict[Future[int], Base] = {}
    left_out: set[Base] = set()  # carried at the last read, which may have left out a further request of theirs
    with ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="agent-hub-merge") as workers:
        while running or (waiting and error is None):
            while waiting and error is None and len(running) < WORKERS:
                base = waiting.popleft()
                # in a copy of the context: the statements and calls stay the job's (`timing.attributed`)
                running[workers.submit(copy_context().run, one, base)] = base
            ended, _ = wait(running, timeout=LOOK_SECONDS, return_when=FIRST_COMPLETED)
            look = wakes(EXECUTE_JOB) != seen
            for future in ended:
                base = running.pop(future)
                look = look or base in left_out
                left_out.discard(base)
                try:
                    moved += future.result()
                except Exception as failed:
                    error = error or failed
            # without a base still being carried the pass ends, and the wake begins the next one
            if look and running and error is None and _monotonic() - began < PASS_SECONDS:
                seen = wakes(EXECUTE_JOB)
                left_out = set(running.values())
                held = left_out.union(waiting)
                waiting.extend(base for base in due() if base not in held)
    if error is not None:
        raise error
    return moved
