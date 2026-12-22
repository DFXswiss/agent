"""The time of one pass of `health.memory_release` (`agent_hub.health.memory`, task 01a28f8b), marked `timing`: each
single pass gives the freed memory of many threads back to the system within the hub's budget of 100 ms
(`agent_hub.http.timing.BUDGET_SECONDS`, ADR-1191), so a request thread that allocates from the arena being trimmed
never waits that long. It runs in the job `timing` of `platform-runner.yml`, one test at a time with its call untraced
(CONTRIBUTING, "Tests marked `timing`"), and measures in a fresh process, so no other test's allocations count. That
process may be traced by coverage's subprocess patch; the timed part is the one C call `malloc_trim`, which the tracer
does not slow."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap

import pytest

from agent_hub.http import timing
from tests.platform.hub.core.test_health_memory import glibc_process

ROUNDS = 10
"""Passes measured, each after its own burst of freed memory; every single one is judged, not their mean."""

PASSES = textwrap.dedent(
    """
    import gc, json, sys, threading, time
    from agent_hub.health import memory
    from agent_hub.pulls import github_app  # loaded in the served hub by its reader long before any pass

    allocator = memory.glibc()
    kept, lock = [], threading.Lock()

    def answer():
        # what a request that builds a large answer does: tens of MiB from its thread's arena, freed when it ends,
        # with a few objects that outlive it in between
        for _ in range(3):
            built = [bytes(1500) for _ in range(20000)]
            with lock:
                kept.extend(built[::200])
            del built

    passes = []
    for _ in range(int(sys.argv[1])):
        threads = [threading.Thread(target=answer) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        gc.collect()
        found = memory.release(allocator)
        begun = time.perf_counter()
        # the figures the line adds (task 01a29f27): the split of the resident memory, the threads, the ETag caches
        memory.anon_file_bytes(), memory.thread_count(), memory.kept_answers()
        figures = time.perf_counter() - begun
        passes.append({"seconds": found.seconds, "released": found.released, "figures": figures})
    print(json.dumps(passes))
    """
)


@pytest.mark.timing
@pytest.mark.skipif(not glibc_process(), reason="glibc's arenas exist only on Linux with glibc")
def test_every_single_pass_stays_within_the_budget() -> None:
    """Ten bursts of eight threads that each build and free about 90 MiB with survivors in between; after each burst
    one pass. Every single pass gives memory back (the scenario retains it, see `test_health_memory.py`) and takes
    less than `timing.BUDGET_SECONDS`; the slowest pass is named on a failure."""
    done = subprocess.run(
        [sys.executable, "-c", PASSES, str(ROUNDS)],
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
        env=dict(os.environ),
    )
    passes = json.loads(done.stdout.strip().splitlines()[-1])
    assert len(passes) == ROUNDS
    assert all(item["released"] is not None and item["released"] > 0 for item in passes), passes
    slowest = max(item["seconds"] + item["figures"] for item in passes)
    assert slowest < timing.BUDGET_SECONDS, f"slowest pass {slowest * 1000:.1f} ms of {passes}"
