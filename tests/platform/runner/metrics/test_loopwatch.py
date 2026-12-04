"""U-RUN-loop-watch (HOT-40): code that keeps the daemon's event loop from running is named in the log."""

from __future__ import annotations

import asyncio
import io
import threading
import time
from types import SimpleNamespace

from agent_runner.metrics import counters, loopwatch, tasks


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


def test_memory_growth_raises_one_alert_per_episode() -> None:
    """HOT-63: the daemon grew by 10 to 14 MB/s to 4 GB before its loop stalled; the thread of `loop-watch` reads the
    peak resident memory every 5 s and alerts once when it grew by 256 MiB within 30 s."""
    log = io.StringIO()
    now, peak = [100.0], [200 * 2**20]
    watch = loopwatch.LoopWatch(log, threading.get_ident(), clock=lambda: now[0])
    memory = watch.memory
    memory.read = lambda: peak[0]
    assert (memory.every_s, memory.window_s, memory.growth_bytes) == (5.0, 30.0, 256 * 2**20)

    def step(seconds: float, grow_mib: int) -> None:
        now[0] += seconds
        peak[0] += grow_mib * 2**20
        memory.check()

    memory.check()  # the first sample at once
    step(1.0, 500)  # not due yet: nothing read
    assert len(memory.samples) == 1
    peak[0] -= 500 * 2**20
    for _ in range(12):  # a steady daemon: 8 MiB per 5 s never alerts
        step(5.0, 8)
    assert log.getvalue() == ""
    for _ in range(3):  # 14 MB/s: 70 MiB per 5 s, the window still holds the steady samples
        step(5.0, 70)
    assert log.getvalue() == ""
    step(5.0, 70)
    [alert] = log.getvalue().splitlines()
    assert alert.startswith("runner.alert memory_growing rss_bytes=")
    assert f"grown_bytes={296 * 2**20} " in alert
    assert alert.endswith(" seconds=30")
    step(5.0, 70)  # the same episode: no second alert
    for _ in range(6):  # growth stops: the window empties of it
        step(5.0, 0)
    lines = log.getvalue().splitlines()
    assert [line.split(" ", 2)[:2] for line in lines] == [
        ["runner.alert", "memory_growing"],
        ["runner.memory", "settled"],
    ]
    for _ in range(4):  # a new episode: a new alert
        step(5.0, 90)
    assert len([line for line in log.getvalue().splitlines() if line.startswith("runner.alert")]) == 2


def test_the_peak_resident_memory_is_read_in_bytes() -> None:
    assert loopwatch.peak_rss_bytes() > 1024 * 1024  # a Python process holds more than 1 MiB


def test_a_failing_memory_check_never_ends_the_stall_watch() -> None:
    log = io.StringIO()
    now = [10.0]
    watch = loopwatch.LoopWatch(log, threading.get_ident(), clock=lambda: now[0])

    def unreadable() -> int:
        raise OSError("usage unreadable")

    watch.memory.read = unreadable
    watch.check_memory()  # no exception
    now[0] = 16.0
    watch.memory.read = lambda: 1
    watch.check_memory()  # the next sample is read again
    assert [sample[1] for sample in watch.memory.samples] == [1]


def test_a_stall_above_one_second_raises_one_alert_per_stall() -> None:
    """HOT-49: a beat older than one tick plus one second is a stall above 1 s: one `runner.alert loop_stalled` line
    per stall, before and beside the `runner.loop stalled` line of `STALL_S`."""
    log = io.StringIO()
    now = [10.0]
    counted: list[float] = []
    watch = loopwatch.LoopWatch(
        log, threading.get_ident(), clock=lambda: now[0], on_stall=lambda: counted.append(now[0])
    )
    assert (watch.alert_s, watch.stall_s) == (loopwatch.TICK_S + 1.0, loopwatch.STALL_S)
    watch.beat = 10.0
    now[0] = 11.4  # one tick and 0.9 s: no alert
    watch.check()
    assert log.getvalue() == ""
    now[0] = 11.6
    watch.check()
    now[0] = 11.9  # the same stall
    watch.check()
    [alert] = log.getvalue().splitlines()
    assert alert.startswith("runner.alert loop_stalled seconds=1.6 at=")
    assert "test_loopwatch.py:" in alert
    now[0] = 12.5  # the stall goes on past STALL_S: the stall line, no second alert
    watch.check()
    now[0] = watch.beat = 12.6  # the loop beats again
    watch.check()
    now[0] = 14.2  # a new stall: a new alert
    watch.check()
    lines = log.getvalue().splitlines()
    assert [line.split(" ", 2)[:2] for line in lines] == [
        ["runner.alert", "loop_stalled"],
        ["runner.loop", "stalled"],
        ["runner.loop", "resumed"],
        ["runner.alert", "loop_stalled"],
    ]
    assert counted == [11.6, 14.2]  # one count per alert (`agent_runner_device_loop_stalls_total`)


def test_the_daemon_counts_its_stalls_over_every_run_of_the_task() -> None:
    """2026-12-04: the alert `agent-runner-loop-stalls` counts the `loop_stalled` alerts; the count lives on the
    daemon's context, so a restart of the task keeps it, and it is 0 before the task ran."""
    log = io.StringIO()
    context = SimpleNamespace(log=log, stopping=asyncio.Event())
    assert loopwatch.stalls(context) == 0
    found = [counter for counter in counters.DEVICE_COUNTERS if counter.name == "agent_runner_device_loop_stalls_total"]
    assert [(counter.read, counter.labels) for counter in found] == [(loopwatch.stalls, ())]

    async def one_run() -> None:
        context.stopping.clear()
        watching = asyncio.ensure_future(
            loopwatch.watch(context, tick_s=0.02, stall_s=5.0, alert_s=0.2, check_s=0.02)
        )
        await asyncio.sleep(0.1)
        time.sleep(0.5)  # the loop's thread blocks: one stall above the alert's bound
        await asyncio.sleep(0.1)
        context.stopping.set()
        await watching

    asyncio.run(one_run())
    assert loopwatch.stalls(context) == 1
    asyncio.run(one_run())  # the task runs again: its count adds to the daemon's
    assert loopwatch.stalls(context) == 2
    assert found[0].read(context, 0) == 2
    assert log.getvalue().count("runner.alert loop_stalled ") == 2
