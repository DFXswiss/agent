"""U-RUN-loop-watch (HOT-40): code that keeps the daemon's event loop from running is named in the log."""

from __future__ import annotations

import asyncio
import io
import threading
import time
from types import SimpleNamespace

from agent_runner.metrics import loopwatch, tasks


def blocking_call() -> None:
    time.sleep(0.6)


def test_a_stalled_loop_is_logged_with_the_blocking_frames_once_and_its_end() -> None:
    log = io.StringIO()
    context = SimpleNamespace(log=log, stopping=asyncio.Event())

    async def scenario() -> None:
        watching = asyncio.ensure_future(loopwatch.watch(context, tick_s=0.02, stall_s=0.2, check_s=0.02))
        await asyncio.sleep(0.1)
        blocking_call()  # the loop's thread blocks: nothing awaits
        await asyncio.sleep(0.2)
        context.stopping.set()
        await watching

    asyncio.run(scenario())
    lines = log.getvalue().splitlines()
    stalled = [line for line in lines if line.startswith("runner.loop stalled ")]
    assert len(stalled) == 1
    assert "test_loopwatch.py:" in stalled[0]
    assert " blocking_call" in stalled[0]
    assert "/home/" not in stalled[0]
    assert any(line.startswith("runner.loop resumed seconds=") for line in lines)


def test_frames_name_package_and_library_paths_short() -> None:
    assert loopwatch._short("/x/y/src/agent_runner/sync/outbox.py") == "sync/outbox.py"
    assert loopwatch._short("/x/lib/python3.12/site-packages/psycopg/waiting.py") == "psycopg/waiting.py"
    assert loopwatch._short("/usr/lib/python3.12/selectors.py") == "selectors.py"
    assert loopwatch.frames_of(-1) == "-"
    assert "test_frames_name" in loopwatch.frames_of(threading.get_ident())


def test_a_healthy_loop_logs_nothing_and_the_task_is_registered() -> None:
    log = io.StringIO()
    watch = loopwatch.LoopWatch(log, threading.get_ident(), stall_s=1.0, clock=lambda: 10.0)
    watch.beat = 9.5
    watch.check()
    assert log.getvalue() == ""
    assert ("loop-watch", loopwatch.run) in [(spec.name, spec.run) for spec in tasks.TASKS]

    context = SimpleNamespace(log=log, stopping=asyncio.Event())
    context.stopping.set()
    asyncio.run(loopwatch.run(context))  # stops at once
    assert log.getvalue() == ""
