"""U-GST-memory-bound (HOT-55): the memory of the guest services stays bounded over many sessions and requests.

Measured in a session VM on 2026-12-01: ``agent-guest-control`` and ``agent-guest-api`` held up to 1.87 GiB together
after a few hours with many sessions (a fresh VM: about 50 MB). The reproduction (docs/platform/measurements/
hot-55-guest-memory.md) found two causes, and each test here fails when one of them comes back:

* the workspace scanner kept up to 16 MiB of file contents per session without a total (235 of 258 MB of the control
  process's Python heap at 14 sessions): the scanners of many sessions stay within ``TEXT_CACHE_BUDGET`` and give
  everything back when their capture ends;
* memory the threads freed was never returned to the kernel: after a burst of large bodies parsed in many threads,
  ``memory``'s trim brings the resident size of a process with ``MALLOC_ARENA_MAX=2`` back near its start.

The request test sends many hook calls with large bodies through the real API server and control process (both in
this process, so ``tracemalloc`` sees both) and fails when the Python heap grows with the number of calls.
"""

from __future__ import annotations

import gc
import json
import os
import subprocess
import sys
import textwrap
import tracemalloc
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from agent_guest import scanner
from agent_guest.control import ControlContext
from agent_guest.scanner import TextBudget, WorkspaceScanner
from agent_guest.state import Session
from tests.platform.guest.hooks.conftest import HookClient, tool_body

MIB = 1024 * 1024
SESSIONS = 30
FILES = 120
FILE_BYTES = 12 * 1024
ROUNDS = 4


@pytest.fixture
def traced() -> Iterator[None]:
    started = not tracemalloc.is_tracing()
    if started:
        tracemalloc.start()
    try:
        yield
    finally:
        if started:
            tracemalloc.stop()


NOT_MEASURED = (tracemalloc.Filter(False, "*/coverage/*"), tracemalloc.Filter(False, tracemalloc.__file__))
"""Allocations of the measurement itself: coverage keeps objects per traced thread (every request has threads of its
own), tracemalloc its own bookkeeping. Neither belongs to the guest processes."""


def heap() -> int:
    """The live Python heap of this process without the measurement's own allocations (``NOT_MEASURED``)."""
    gc.collect()
    snapshot = tracemalloc.take_snapshot().filter_traces(NOT_MEASURED)
    return sum(stat.size for stat in snapshot.statistics("filename"))


def workspace(base: Path, index: int) -> Path:
    work = base / f"s{index}" / "work"
    for number in range(FILES):
        directory = work / f"d{number % 8}"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f"f{number}.py").write_text(f"# {index} {number}\n" + "x = 1\n" * (FILE_BYTES // 6))
    return work.parent


def test_the_scanners_of_many_sessions_stay_within_the_budget(
    context: ControlContext, tmp_path: Path, traced: None
) -> None:
    """30 sessions of 1.4 MiB of text each, four times over: the kept contents never pass the budget, and the heap after
    every round is where it was after the first (no growth with the number of sessions that came and went)."""
    budget = TextBudget(limit=8 * MIB)
    bases = [workspace(tmp_path, index) for index in range(SESSIONS)]
    after: list[int] = []
    for _ in range(ROUNDS):
        running = []
        for index, base in enumerate(bases):
            found = WorkspaceScanner(
                context.journal, f"01a1ee56-5e00-7003-8f1b-{index:012d}", str(base), os.getuid(), budget=budget
            )
            found.start()
            running.append(found)
            assert budget.used <= budget.limit
        assert budget.used == sum(found._text_bytes for found in running)
        held = heap()
        # the contents kept plus the known state of 3600 files; without the budget it was 30 x 1.4 MiB
        assert held < budget.limit + 6 * MIB, held
        for found in running:
            found.release()
        assert budget.used == 0
        del running, found
        after.append(heap())
    assert max(after) - after[0] < 1 * MIB, after


def test_the_default_limits_bound_fourteen_sessions_to_32_mib() -> None:
    """The figures behind the first test: 14 sessions at the old 16 MiB each held 224 MiB; now the process keeps at most
    the budget, and one session at most its share."""
    assert scanner.TEXT_CACHE_BUDGET == 32 * MIB
    assert scanner.TEXT_CACHE_TOTAL * 14 > scanner.TEXT_CACHE_BUDGET


def test_many_hook_calls_do_not_grow_the_processes(
    context: ControlContext, session: Session, api_port: int, tmp_path: Path, traced: None
) -> None:
    """600 hook calls (PreToolUse and PostToolUse with tool responses of 256 KiB and 1.5 MiB) through the API server
    and the control process: the heap after the last call is within 1 MiB of the heap after the warm-up (also under
    coverage, as CI runs it: ``heap`` leaves the measurement's own allocations out)."""
    work = tmp_path / "srv" / "work"
    work.mkdir(parents=True)
    context.state.save_session(replace(session, workspace=str(work)))
    client = HookClient(api_port)
    small, large = "y" * (256 * 1024), "z" * (3 * MIB // 2)

    def calls(count: int) -> None:
        for number in range(count):
            path = f"{work}/f{number % 50}.py"
            pre = tool_body("PreToolUse", "Read", {"file_path": path}, tool_use_id=f"toolu_{number}")
            assert client.post("PreToolUse", pre).status == 200
            response = {"type": "text", "file": {"filePath": path, "content": large if number % 10 == 0 else small}}
            post = tool_body("PostToolUse", "Read", {"file_path": path}, tool_response=response)
            assert client.post("PostToolUse", post).status == 200

    calls(50)
    context.journal.flush_summaries(every=True)
    before = heap()
    calls(300)
    context.journal.flush_summaries(every=True)
    grown = heap() - before
    assert grown < 1 * MIB, grown


TRIM_SCRIPT = textwrap.dedent(
    """
    import json, sys, threading
    sys.path.insert(0, sys.argv[1])
    from agent_guest import memory

    def rss():
        for line in open("/proc/self/status"):
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024

    body = json.dumps({"messages": [{"content": "w" * 4000, "n": n} for n in range(1000)]})
    start = rss()

    def work():
        for _ in range(6):
            value = json.loads(body)
            del value

    threads = [threading.Thread(target=work) for _ in range(16)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    burst = rss()
    memory._libc_trim()()
    print(json.dumps({"start": start, "burst": burst, "trimmed": rss()}))
    """
)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="glibc's arenas and malloc_trim")
def test_freed_memory_of_many_threads_goes_back_to_the_kernel(repo_root: Path) -> None:
    """16 threads parse 4 MiB bodies; with ``MALLOC_ARENA_MAX=2`` (the units) and the trim the process is back within
    40 MiB of its start, however high the burst went."""
    env = {**os.environ, "MALLOC_ARENA_MAX": "2"}
    done = subprocess.run(
        [sys.executable, "-c", TRIM_SCRIPT, str(repo_root / "src")],
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    found = json.loads(done.stdout)
    assert found["trimmed"] - found["start"] < 40 * MIB, found
