"""U-RUN-selfcheck (05-runner.md section 1.1): the daemon checks every 15 s that it can still start a thread, open a
file and start a process, and ends itself for a restart after a minute in which the limits of its own process refused
it (incident of 2026-12-02: the thread limit of the process, 27 minutes of failed work VM steps)."""

from __future__ import annotations

import asyncio
import errno
import fcntl
import io
import os
import subprocess
import sys
import textwrap
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner import procmem, spawner, threads
from agent_runner.selfcheck import check, tasks
from agent_runner.sessions.gate import StartGate
from agent_runner.sessions.service import ATTRIBUTE as SERVICE_ATTRIBUTE
from agent_runner.sessions.service import SessionService
from agent_runner.store.migrate import migrate
from agent_runner.store.pool import open_pool
from agent_runner.vm import building

SRC = str(Path(check.__file__).parents[2])


def test_refused_names_what_the_system_refused() -> None:
    assert check.refused(RuntimeError("can't start new thread")) == "threads"
    assert check.refused(RuntimeError("can't create new thread at interpreter shutdown")) is None
    assert check.refused(RuntimeError("something else")) is None
    assert check.refused(OSError(errno.EMFILE, "Too many open files")) == "open_files"
    assert check.refused(OSError(errno.ENFILE, "Too many open files in system")) == "open_files_in_system"
    assert check.refused(BlockingIOError(errno.EAGAIN, "Resource temporarily unavailable")) == "processes"
    assert check.refused(OSError(errno.ENOENT, "missing")) is None
    assert check.refused(ValueError("x")) is None
    assert set(check.RESTART_REASONS) < set(check.REASONS)


def test_refused_follows_the_cause_and_the_context_a_bounded_way() -> None:
    wrapped = ValueError("outer")
    wrapped.__cause__ = RuntimeError("can't start new thread")
    assert check.refused(wrapped) == "threads"
    during = ValueError("outer")
    during.__context__ = OSError(errno.EMFILE, "x")
    assert check.refused(during) == "open_files"
    # a refusal deeper than eight links is not looked for (a cycle of causes never loops)
    deepest: BaseException = RuntimeError("can't start new thread")
    for _ in range(8):
        outer = ValueError("link")
        outer.__cause__ = deepest
        deepest = outer
    assert check.refused(deepest) is None
    cycle = ValueError("a")
    other = ValueError("b")
    cycle.__cause__, other.__cause__ = other, cycle
    assert check.refused(cycle) is None


def test_every_probe_passes_on_a_healthy_process() -> None:
    assert check.probe() is None
    assert [name for name, _step in check.PROBES] == ["threads", "open_files", "processes"]


def test_a_probe_names_the_first_refusal_and_lets_other_failures_through() -> None:
    order: list[str] = []

    def passes() -> None:
        order.append("pass")

    def no_thread() -> None:
        order.append("threads")
        raise RuntimeError("can't start new thread")

    def never() -> None:
        order.append("never")

    assert check.probe((("a", passes), ("b", no_thread), ("c", never))) == "threads"
    assert order == ["pass", "threads"]

    def broken() -> None:
        raise FileNotFoundError(errno.ENOENT, "no /usr/bin/true")

    with pytest.raises(FileNotFoundError):  # no verdict on the process: the task fails and is restarted
        check.probe((("x", broken),))


def run_isolated(code: str) -> str:
    """`code` in a fresh interpreter (its limits never reach the test process); its standard output."""
    done = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env={"PYTHONPATH": SRC},
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="RLIMIT_AS is enforced on Linux only")
def test_a_process_out_of_threads_is_recognized() -> None:
    """Real refusal: the address space is limited so no thread stack fits any more - `pthread_create` fails, Python
    raises `RuntimeError: can't start new thread`, as on the night of the finding at the per-process limit."""
    out = run_isolated(
        """
        import resource, threading
        from agent_runner.selfcheck import check
        size = int(open("/proc/self/status").read().split("VmSize:")[1].split()[0]) * 1024
        threading.stack_size(512 * 1024 * 1024)
        resource.setrlimit(resource.RLIMIT_AS, (size + 64 * 1024 * 1024, resource.RLIM_INFINITY))
        try:
            threading.Thread(target=lambda: None).start()
        except RuntimeError as error:
            print(check.refused(error), check.probe())
        """
    )
    assert out == "threads threads"


def test_a_process_out_of_descriptors_is_recognized() -> None:
    """Real refusal: every descriptor below the limit is taken; a thread still starts, the pipe is refused."""
    out = run_isolated(
        """
        import os, resource
        from agent_runner.selfcheck import check
        resource.setrlimit(resource.RLIMIT_NOFILE, (64, resource.getrlimit(resource.RLIMIT_NOFILE)[1]))
        held = []
        try:
            while True:
                held.append(os.open(os.devnull, os.O_RDONLY))
        except OSError:
            pass
        print(check.probe())
        """
    )
    assert out == "open_files"


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def rounds(found: check.SelfCheck, clock: Clock, times: list[int]) -> tuple[list[str | None], list[str | None]]:
    """`look()` at each time; the answers and `due` after each round."""
    seen, due = [], []
    for at in times:
        clock.now = float(at)
        seen.append(found.look())
        due.append(found.due)
    return seen, due


def test_a_minute_of_refusals_decides_one_restart() -> None:
    answers: list[str | None] = [None, "threads", "threads", None, "threads", "threads", "threads", None, None, None]
    clock = Clock()
    log = io.StringIO()
    found = check.SelfCheck(
        log, clock, lambda: 10000.0, look_once=lambda: answers.pop(0), restarts={"threads": 2, "other": 9}
    )
    assert found.restarts == {**dict.fromkeys(check.COUNTED_REASONS, 0), "threads": 2}
    assert found.state() == {"restarts": found.restarts, "recent": []}  # nothing decided: the store keeps what it has
    seen, due = rounds(found, clock, [0, 15, 30, 45, 60, 75, 90, 105, 120, 135])
    # one passing round within the series (at 45 s, a thread that ended freed a place) does not end it
    assert seen == [None, "threads", "threads", None, "threads", "threads", "threads", None, None, None]
    assert due == [None, None, None, None, None, "threads", "threads", "threads", "threads", "threads"]
    # the restart counts once it is stored, and only once
    assert (found.restarts["threads"], found.recent) == (2, [])
    assert found.state()["restarts"]["threads"] == 3
    found.recorded()
    found.recorded()
    assert (found.restarts["threads"], found.recent) == (3, [10000.0])
    assert found.failures == {**dict.fromkeys(check.REASONS, 0), "threads": 5}
    assert log.getvalue().splitlines() == [
        "runner.alert pass_failing area=selfcheck pass=probe reason=threads",
        "runner.alert self_restart reason=threads failed_s=60",
        "runner.alert pass_recovered area=selfcheck pass=probe",  # after three passing rounds in a row
    ]


def test_a_minute_above_the_memory_bound_decides_one_restart() -> None:
    """2026-12-04: a daemon of 5.8 GiB stalled its event loop on every fork and full collection until a person
    restarted it (the new process held 382 MiB). Every round first reads the memory the process costs now; above
    `RESTART_MEMORY_BYTES` it counts as `memory` (the probes do not run), a limit of the process itself: a minute of it
    restarts the daemon, within the same bound of three restarts an hour as the other reasons."""
    gib = 1024**3
    held: list[int | None] = [int(0.4 * gib), 5 * gib, 5 * gib, None, 5 * gib, 5 * gib, 5 * gib, 3 * gib]
    clock = Clock()
    log = io.StringIO()
    found = check.SelfCheck(log, clock, lambda: 7000.0, look_once=lambda: None, memory_bytes=lambda: held.pop(0))
    assert (found.memory_limit, check.RESTART_MEMORY_BYTES) == (4 * gib, 4 * gib)
    assert "memory" in check.RESTART_REASONS
    seen, due = rounds(found, clock, [0, 15, 30, 45, 60, 75, 90, 105])
    # an unread memory (at 45 s) is no verdict: it passes like a round below the bound
    assert seen == [None, "memory", "memory", None, "memory", "memory", "memory", None]
    assert due == [None, None, None, None, None, "memory", "memory", "memory"]
    assert found.failures == {**dict.fromkeys(check.REASONS, 0), "memory": 5}
    found.recorded()
    assert (found.restarts["memory"], found.recent) == (1, [7000.0])
    assert log.getvalue().splitlines() == [
        "runner.alert pass_failing area=selfcheck pass=probe reason=memory",
        "runner.alert self_restart reason=memory failed_s=60",
    ]


def test_the_memory_is_read_before_the_probes_and_the_default_reader_is_the_process() -> None:
    """A process above the bound counts as `memory` without running the probes: a process that large may fail them in
    a way that is no verdict (`ENOMEM` of a fork, a timeout), which would end the round before its memory counted
    (review 2 of this change). Below the bound the probes decide."""
    probed: list[int] = []

    def probe_fails_without_a_verdict() -> str | None:
        probed.append(1)
        raise OSError(errno.ENOMEM, "Cannot allocate memory")

    held = [8 * 1024**3, 1024**3]
    found = check.SelfCheck(
        io.StringIO(), Clock(), lambda: 0.0, look_once=probe_fails_without_a_verdict, memory_bytes=lambda: held.pop(0)
    )
    assert found.look() == "memory"
    assert probed == []
    with pytest.raises(OSError, match="Cannot allocate"):  # below the bound the probes run; their failure ends it
        found.look()
    assert probed == [1]
    refused = check.SelfCheck(
        io.StringIO(), Clock(), lambda: 0.0, look_once=lambda: "processes", memory_bytes=lambda: 0
    )
    assert refused.look() == "processes"
    plain = check.SelfCheck(io.StringIO(), Clock(), lambda: 0.0, look_once=lambda: None)
    assert plain.memory_bytes is procmem.memory_bytes
    assert plain.look() is None  # this test process holds far less than 4 GiB


def test_three_passing_rounds_end_the_series_before_the_minute() -> None:
    answers: list[str | None] = ["threads", None, None, None, "threads", "threads"]
    clock = Clock()
    found = check.SelfCheck(io.StringIO(), clock, lambda: 0.0, look_once=lambda: answers.pop(0))
    rounds(found, clock, [0, 15, 30, 45, 60, 105])
    assert found.due is None  # 45 s of the new series only
    assert found.own_since == 60.0
    assert found.alarm.failing == {check.PASS: "reason=threads"}  # raised again by the new series
    assert found.restarts == dict.fromkeys(check.COUNTED_REASONS, 0)


@pytest.mark.parametrize("reason", ["open_files_in_system", "processes"])
def test_a_limit_outside_the_process_raises_the_alarm_but_never_restarts(reason: str) -> None:
    """HOT-59: other processes hold the system's file table and the account's processes; a restart frees nothing."""
    clock = Clock()
    log = io.StringIO()
    found = check.SelfCheck(log, clock, lambda: 0.0, look_once=lambda: reason)
    seen, due = rounds(found, clock, [0, 60, 600])
    assert seen == [reason, reason, reason]
    assert due == [None, None, None]
    assert log.getvalue().splitlines() == [f"runner.alert pass_failing area=selfcheck pass=probe reason={reason}"]
    assert found.failures[reason] == 3


def test_a_full_process_bound_neither_blocks_the_loop_nor_ends_the_round(monkeypatch: pytest.MonkeyPatch) -> None:
    """The self-check probes on the event loop's thread. With the spawner's device-wide bound (VM-58) held by a process
    `start` began on that loop, `start_process` must not wait for a place: only the blocked loop could free it (red
    before: `spawner.run` waited `RUNNING_WAIT_S` on the loop's thread, every round). It is refused at once and named
    `processes`, a limit outside the process: the alarm, never a restart."""
    waits: list[float] = []

    class Recorded(spawner.Running):
        def hold(self, wait: float) -> bool:
            waits.append(wait)
            return super().hold(wait)

    monkeypatch.setattr(spawner, "RUNNING", Recorded(1))
    monkeypatch.setattr(spawner, "RUNNING_WAIT_S", 30.0)
    lines: list[str] = []
    monkeypatch.setattr(spawner, "log", lines.append)
    assert check.refused(spawner.SpawnRefused("process_limit")) == "processes"
    assert check.refused(spawner.SpawnRefused("stdio_closed")) is None
    clock = Clock()
    log = io.StringIO()
    found = check.SelfCheck(log, clock, lambda: 0.0, memory_bytes=lambda: None)

    async def scenario() -> str | None:
        held = await spawner.start(["/bin/sh", "-c", "exec sleep 30"], stdin=asyncio.subprocess.DEVNULL)
        try:
            return found.look()  # on the loop's own thread, as the task `self-check` calls it
        finally:
            held.kill()
            await held.wait()

    assert asyncio.run(scenario()) == "processes"
    assert waits == [0.0]  # no wait on the loop's thread (a thread without a loop waits `RUNNING_WAIT_S`)
    assert found.due is None
    assert log.getvalue().splitlines() == ["runner.alert pass_failing area=selfcheck pass=probe reason=processes"]
    assert [line.split(" program=")[1] for line in lines] == ["true"]
    assert spawner.RUNNING.count() == 0


def test_refusals_outside_the_process_never_count_towards_the_minute_of_a_restart() -> None:
    """A series of `processes` refusals that runs on (alarm only) must not turn a single later `threads` refusal into a
    restart: the minute counts from the first refusal of a limit of the process itself."""
    out = "processes"
    answers: list[str | None] = [out, out, out, out, out, out, "threads", out, "threads", "threads"]
    clock = Clock()
    log = io.StringIO()
    found = check.SelfCheck(log, clock, lambda: 0.0, look_once=lambda: answers.pop(0))
    _seen, due = rounds(found, clock, [0, 15, 30, 45, 60, 75, 90, 105, 120, 150])
    assert due[:9] == [None] * 9  # one threads refusal at 90 s, 30 s of them at 120 s
    assert due[9] == "threads"  # 60 s after the first threads refusal
    assert log.getvalue().splitlines() == [
        "runner.alert pass_failing area=selfcheck pass=probe reason=processes",
        "runner.alert self_restart reason=threads failed_s=60",
    ]


def test_two_lone_refusals_of_the_process_far_apart_never_restart_it() -> None:
    """An endless series outside the process keeps the alarm, but three rounds in a row without a refusal of the
    process's own limits end the restart's series: two transient `threads` refusals an hour apart restart nothing."""
    clock = Clock()
    answers: list[str | None] = ["threads", *(["processes"] * 240), "threads"]
    found = check.SelfCheck(io.StringIO(), clock, lambda: 0.0, look_once=lambda: answers.pop(0))
    _seen, due = rounds(found, clock, [15 * index for index in range(242)])
    assert due[-1] is None
    assert found.own_since == 3615.0  # the second refusal begins a new series of its own
    assert found.alarm.failing == {check.PASS: "reason=threads"}  # the alarm's series goes on


def test_at_most_three_restarts_an_hour() -> None:
    """A cause that comes back at once never restarts the daemon in a loop: the fourth restart within an hour is held
    back (logged once per series); an hour after the oldest one a restart is possible again."""
    clock = Clock()
    log = io.StringIO()
    wall = {"now": 5000.0}
    recent = [1000.0, 3000.0, 4000.0]  # the oldest one is more than an hour ago: it no longer counts
    found = check.SelfCheck(log, clock, lambda: wall["now"], look_once=lambda: "open_files", recent=recent)
    rounds(found, clock, [0, 60])
    assert found.due == "open_files"  # two within the hour
    found.recorded()
    assert found.recent == [3000.0, 4000.0, 5000.0]
    held = check.SelfCheck(log, clock, lambda: wall["now"], look_once=lambda: "threads", recent=found.recent)
    rounds(held, clock, [100, 160, 175])
    assert held.due is None
    assert log.getvalue().splitlines()[-1] == "runner.alert self_restart_held reason=threads restarts_1h=3"
    assert log.getvalue().count("self_restart_held") == 1
    wall["now"] = 6700.0  # the restart at 3000 left the hour
    rounds(held, clock, [190])
    assert held.due == "threads"


def host(clock: Callable[[], float] = lambda: 0.0) -> SimpleNamespace:
    async def sleep(_seconds: float) -> None:
        await asyncio.sleep(0)

    return SimpleNamespace(clock=clock, sleep=sleep)


class Context:
    def __init__(self, pool: Any = None, clock: Callable[[], float] = lambda: 0.0) -> None:
        self.log = io.StringIO()
        self.stopping = asyncio.Event()
        self.restart: Callable[[str], None] | None = None
        self.pool = pool
        self.host = host(clock)


def no_limit(_log: Any) -> int | None:
    """No known limit of threads per process (as on Linux): a thread refusal is the process's own, on every system
    the tests run on."""
    return None


def stop_after(context: Context, rounds: int, answer: str | None) -> Callable[[], str | None]:
    seen: list[int] = []

    def look() -> str | None:
        seen.append(1)
        if len(seen) >= rounds:
            context.stopping.set()
        return answer

    return look


def test_the_task_looks_with_the_hosts_clock_until_the_daemon_stops_and_keeps_its_check() -> None:
    context = Context()
    asyncio.run(tasks.watch(context, look_once=stop_after(context, 2, "threads"), thread_limit=no_limit))
    kept = check.failures(context, "threads")
    assert kept == 2
    # a restart of the task keeps the check of the daemon: its counters go on
    context.stopping.clear()
    asyncio.run(tasks.watch(context, look_once=lambda: None))  # not used: the daemon's check stays
    assert check.failures(context, "threads") > kept
    assert check.failures(Context(), "threads") == 0
    assert check.restarts(Context(), "threads") is None  # not read from the store yet: left out of the metrics
    assert check.restarts(context, "threads") == 0
    assert ("self-check", tasks.run) in [(spec.name, spec.run) for spec in tasks.TASKS]
    stopped = Context()
    stopped.stopping.set()
    asyncio.run(tasks.run(stopped))  # stops at once
    assert check.failures(stopped, "processes") == 0


def ticking(step: int = 30) -> Callable[[], float]:
    ticks = iter(range(0, 100000, step))
    return lambda: float(next(ticks))


def test_the_task_stores_the_restart_and_asks_the_supervisor(runner_dsn: str) -> None:
    """The restart is stored before the daemon is asked to end: the next daemon exports it
    (`agent_runner_device_self_restarts_total`) and keeps the bound of restarts within an hour, also when the exhausted
    one could no longer write its metrics."""
    assert migrate(runner_dsn).status == "applied"
    walls = iter([1000.0, 2000.0])

    async def body() -> tuple[list[str], tuple[dict[str, int], list[float]], tuple[Any, ...], int | None]:
        pool = await open_pool(runner_dsn)
        try:
            restarts: list[str] = []
            assert await tasks.load(pool) == ({}, [])
            for _ in range(2):  # two daemons one after the other
                context = Context(pool, ticking())
                context.restart = restarts.append
                await tasks.watch(context, wall=lambda: next(walls), look_once=lambda: "threads", thread_limit=no_limit)
            stored = await tasks.load(pool)
            broken = []
            for value in ("x", "[]", '{"restarts": {"threads": "many"}, "recent": []}', '{"recent": []}'):
                async with pool.connection() as conn:  # an unreadable value counts as none
                    await conn.execute(
                        "UPDATE runner.sync_state SET value = %s WHERE key = %s", (value, check.STATE_KEY)
                    )
                broken.append(await tasks.load(pool))
            return restarts, stored, tuple(broken), check.restarts(context, "threads")
        finally:
            await pool.close()

    restarts, stored, broken, exported = asyncio.run(body())
    assert restarts == ["threads", "threads"]
    assert stored == ({**dict.fromkeys(check.COUNTED_REASONS, 0), "threads": 2}, [1000.0, 2000.0])
    assert broken == (({}, []),) * 4
    assert exported == 2


def test_a_failed_record_never_keeps_the_daemon_from_its_restart(runner_dsn: str) -> None:
    assert migrate(runner_dsn).status == "applied"

    async def body() -> tuple[list[str], str]:
        pool = await open_pool(runner_dsn)
        await pool.close()  # the store is gone: the record fails, the restart still comes
        context = Context(pool)
        restarts: list[str] = []
        context.restart = restarts.append
        found = check.SelfCheck(context.log, ticking(), lambda: 0.0, look_once=lambda: "open_files")
        setattr(context, check.ATTRIBUTE, found)
        await tasks.watch(context)
        return restarts, context.log.getvalue()

    restarts, text = asyncio.run(body())
    assert restarts == ["open_files"]
    assert "runner.selfcheck save_failed error=PoolClosed" in text


def test_a_restart_the_metrics_watchdog_asks_for_is_stored_counted_and_bound(runner_dsn: str) -> None:
    """2026-12-11: the watchdog of the `metrics` task restarts the daemon through the check, so its restarts are
    logged, stored, exported and bound by three an hour like the check's own; one restart is asked for once."""
    assert migrate(runner_dsn).status == "applied"

    async def body() -> tuple[list[str], list[bool], tuple[dict[str, int], list[float]], str, bool]:
        pool = await open_pool(runner_dsn)
        try:
            restarts: list[str] = []
            context = Context(pool)
            context.restart = restarts.append
            asked = [await tasks.ask(context, "metrics_stalled", 180.0)]
            asked.append(await tasks.ask(context, "metrics_stuck", 70.0))
            stored = await tasks.load(pool)
            # a fourth restart within the hour is held: the daemon goes on
            full = Context(pool)
            full.restart = restarts.append
            busy = check.SelfCheck(full.log, lambda: 0.0, lambda: 500.0, recent=[1.0, 2.0, 3.0])
            setattr(full, check.ATTRIBUTE, busy)
            held = await tasks.ask(full, "metrics_stuck", 70.0)
            return restarts, asked, stored, context.log.getvalue() + full.log.getvalue(), held
        finally:
            await pool.close()

    restarts, asked, stored, text, held = asyncio.run(body())
    assert restarts == ["metrics_stalled"]  # the second ask finds the restart on its way
    assert asked == [True, True]
    assert stored[0]["metrics_stalled"] == 1
    assert "runner.alert self_restart reason=metrics_stalled failed_s=180" in text
    assert held is False
    assert "runner.alert self_restart_held reason=metrics_stuck restarts_1h=3" in text
    # `vm.device_class` and the reconcile step `decisions` (ADR-820) ask as well
    assert check.ASKED_REASONS == ("metrics_stalled", "metrics_stuck", "vm_class", "decisions")
    assert set(check.COUNTED_REASONS) == {*check.REASONS, *check.ASKED_REASONS}


def test_a_held_asked_restart_is_logged_once_per_reason_and_comes_when_the_hour_frees() -> None:
    log = io.StringIO()
    wall = [500.0]
    found = check.SelfCheck(log, lambda: 0.0, lambda: wall[0], recent=[1.0, 2.0, 3.0])
    assert [found.ask("metrics_stalled", 180.0) for _ in range(3)] == [False, False, False]
    assert found.ask("metrics_stuck", 70.0) is False
    lines = log.getvalue().splitlines()
    assert lines == [
        "runner.alert self_restart_held reason=metrics_stalled restarts_1h=3",
        "runner.alert self_restart_held reason=metrics_stuck restarts_1h=3",
    ]
    wall[0] = 3601.5  # the first restart of the hour is an hour old: room again
    assert found.ask("metrics_stalled", 240.0) is True
    assert found.due == "metrics_stalled"
    assert log.getvalue().splitlines()[-1] == "runner.alert self_restart reason=metrics_stalled failed_s=240"


@pytest.mark.parametrize("reason", check.PLANNED_REASONS)
def test_a_planned_restart_waits_for_work_a_new_daemon_cannot_take_up(reason: str) -> None:
    """2026-12-31: restarts for new decisions ended starting sessions and broke an image build in its last step."""
    log, clock = io.StringIO(), Clock()
    found = check.SelfCheck(log, clock, lambda: 0.0)
    assert found.ask(reason, 0.0, [check.SESSION_START, check.IMAGE_BUILD]) is False
    clock.now += 15
    assert found.ask(reason, 0.0, [check.IMAGE_BUILD]) is False  # the start ended, the build goes on
    assert found.due is None
    assert found.ask(reason, 0.0, []) is True
    assert log.getvalue().splitlines() == [
        f"runner.selfcheck restart_waits reason={reason} for=session_start",
        f"runner.selfcheck restart_waits reason={reason} for=image_build",
        f"runner.alert self_restart reason={reason} failed_s=0",
    ]


@pytest.mark.parametrize("work", sorted(check.PLANNED_WAIT_S))
def test_a_planned_restart_comes_all_the_same_once_the_wait_is_over(work: str) -> None:
    log, clock = io.StringIO(), Clock()
    found = check.SelfCheck(log, clock, lambda: 0.0)
    assert until_it_comes(found, clock, lambda _at: [work]) == check.PLANNED_WAIT_S[work]
    assert f"runner.selfcheck restart_wait_over reason=decisions for={work}" in log.getvalue()


def until_it_comes(found: check.SelfCheck, clock: Clock, work: Callable[[int], list[str]]) -> float:
    """Ask every 15 s as the daemon's tasks do, `work` naming what runs at each time; the seconds until the restart."""
    began = clock.now
    for at in range(2000):
        if found.ask("decisions", 0.0, work(at)):
            return clock.now - began
        clock.now += 15
    raise AssertionError("the restart never came")


def test_work_that_takes_turns_stretches_no_wait() -> None:
    """A start and a build seen in turns: each kind keeps the time the restart first met it, so the restart comes within
    the longer of the two limits."""
    kinds = [check.SESSION_START, check.IMAGE_BUILD]
    clock = Clock()
    found = check.SelfCheck(io.StringIO(), clock, lambda: 0.0)
    assert until_it_comes(found, clock, lambda at: [kinds[at % 2]]) <= max(check.PLANNED_WAIT_S.values())


def test_a_wait_nobody_asks_for_any_more_uses_up_nothing_of_a_later_one() -> None:
    """The class of the device went back while the restart for it waited, so the task `vm-class` stopped asking: a later
    restart waits its own time, also while another reason goes on asking."""
    clock = Clock()
    found = check.SelfCheck(io.StringIO(), clock, lambda: 0.0)
    assert found.ask("vm_class", 0.0, [check.SESSION_START]) is False
    clock.now += check.PLANNED_WAIT_S[check.SESSION_START]
    assert found.ask("decisions", 0.0, [check.SESSION_START]) is False
    assert found.ask("vm_class", 0.0, [check.SESSION_START]) is False


def test_the_wait_of_a_planned_restart_begins_once_the_bound_allows_it() -> None:
    """A restart held back for the hour is not given a wait that ran out meanwhile."""
    wall, clock = [500.0], Clock()
    found = check.SelfCheck(io.StringIO(), clock, lambda: wall[0], recent=[1.0, 2.0, 3.0])
    assert found.ask("decisions", 0.0, [check.SESSION_START]) is False
    wall[0], clock.now = 3601.5, clock.now + 3101.5
    assert found.ask("decisions", 0.0, [check.SESSION_START]) is False
    assert found.ask("decisions", 0.0) is True


def test_a_restart_for_a_fault_waits_for_nothing() -> None:
    found = check.SelfCheck(io.StringIO(), Clock(), lambda: 0.0)
    assert found.ask("metrics_stuck", 70.0, [check.SESSION_START, check.IMAGE_BUILD]) is True


def test_the_daemon_asks_what_a_planned_restart_waits_for(tmp_path: Path) -> None:
    """A start in the daemon's queue and an image build beside the daemon hold the restart back; without them it comes.
    From then on the daemon ends, and no session is started any more."""

    async def body() -> tuple[list[bool], list[str], list[bool]]:
        context = Context()
        restarts: list[str] = []
        asked: list[bool] = []
        context.restart = restarts.append
        assert tasks.starts(context) is False  # no session service yet
        gate = StartGate()
        service = object.__new__(SessionService)
        service.env = cast(Any, SimpleNamespace(gate=gate))
        service.starting = set()
        setattr(context, SERVICE_ATTRIBUTE, service)
        cast(Any, context).config = SimpleNamespace(home=tmp_path)
        async with gate.turn("start", "s1"):
            asked.append(await tasks.ask(context, "decisions", 0.0))
        service.starting.add("s2")  # scheduled, before it takes its turn
        asked.append(await tasks.ask(context, "decisions", 0.0))
        service.starting.clear()
        with building.building(tmp_path):
            asked.append(await tasks.ask(context, "vm_class", 0.0))
        ends = [check.ending(context), building.running(tmp_path)]
        asked.append(await tasks.ask(context, "decisions", 0.0))
        ends += [check.ending(context), building.running(tmp_path)]
        asked.append(await tasks.ask(context, "vm_class", 0.0))  # the same restart
        # no build begins until the process ends: the lock is held beyond the decision
        os.close(getattr(context, tasks.BUILD_LOCK))
        assert building.running(tmp_path) is False
        text = context.log.getvalue()
        assert "restart_waits reason=decisions for=session_start" in text
        assert "restart_waits reason=vm_class for=image_build" in text
        return asked, restarts, ends

    asked, restarts, ends = asyncio.run(body())
    assert asked == [False, False, False, True, True]
    assert restarts == ["decisions"]
    assert ends == [False, False, True, True]


def test_a_restart_that_comes_while_a_build_still_runs_lets_no_other_begin(tmp_path: Path) -> None:
    """The two hours of the running build are over; the gate stays closed until the process ends. While another build
    passes the gate at that moment, the restart is not decided yet: the daemon could not close it."""

    async def body() -> None:
        context = Context()
        context.restart = lambda _reason: None
        cast(Any, context).config = SimpleNamespace(home=tmp_path)
        found = await tasks.check_for(context)
        clock = Clock()
        found.clock = clock
        with building.building(tmp_path):
            assert await tasks.ask(context, "decisions", 0.0) is False
            for _ in range(int(check.PLANNED_WAIT_S[check.IMAGE_BUILD] / 15) - 1):
                clock.now += 15
                assert await tasks.ask(context, "decisions", 0.0) is False
            clock.now += 15
            with (tmp_path / building.GATE_NAME).open() as passing:
                fcntl.flock(passing, fcntl.LOCK_SH)
                assert await tasks.ask(context, "decisions", 0.0) is False
            assert await tasks.ask(context, "decisions", 0.0) is True
        assert building.running(tmp_path) is True  # the build ended, the gate is still closed
        os.close(getattr(context, tasks.BUILD_LOCK))
        assert building.running(tmp_path) is False

    asyncio.run(body())


def test_a_restart_nobody_carries_out_holds_no_build_back(tmp_path: Path) -> None:
    context = Context()  # no supervisor
    cast(Any, context).config = SimpleNamespace(home=tmp_path)
    assert asyncio.run(tasks.ask(context, "decisions", 0.0)) is True
    assert building.running(tmp_path) is False


def test_a_stopping_daemon_ends() -> None:
    context = Context()
    assert check.ending(context) is False
    assert check.ending(None) is False
    context.stopping.set()
    assert check.ending(context) is True


def test_the_check_is_built_once_also_when_another_task_built_it_meanwhile(monkeypatch: pytest.MonkeyPatch) -> None:
    context = Context()
    other = check.SelfCheck(context.log, lambda: 0.0, lambda: 0.0)

    async def load(_pool: Any) -> tuple[dict[str, int], list[float]]:
        setattr(context, check.ATTRIBUTE, other)  # the other task finished building while this one read the store
        return {}, []

    monkeypatch.setattr(tasks, "load", load)
    assert asyncio.run(tasks.check_for(context, thread_limit=no_limit)) is other
    assert asyncio.run(tasks.check_for(context)) is other


def test_without_a_store_or_a_supervisor_the_restart_is_only_logged() -> None:
    context = Context(clock=ticking())
    asyncio.run(tasks.watch(context, look_once=lambda: "threads", thread_limit=no_limit))
    assert "runner.alert self_restart reason=threads failed_s=60" in context.log.getvalue()
    assert check.restarts(context, "threads") == 0  # not stored, so not counted
    found = check.SelfCheck(context.log, ticking(), lambda: 0.0)
    assert asyncio.run(tasks.save(None, found)) is False  # nothing to write to


def test_a_thread_refusal_counts_as_the_process_own_only_at_its_own_limit() -> None:
    """CPython says `can't start new thread` for the process's limit, the system's and a stack that does not fit. Only
    a process that holds at least 90 % of its own limit restarts; below that it is the system (alarm only)."""
    clock = Clock()
    own = check.SelfCheck(io.StringIO(), clock, lambda: 0.0, look_once=lambda: "threads", thread_limit=100,
                          count_threads=lambda: 90)  # fmt: skip
    system = check.SelfCheck(io.StringIO(), clock, lambda: 0.0, look_once=lambda: "threads", thread_limit=100,
                             count_threads=lambda: 89)  # fmt: skip
    assert rounds(own, clock, [0, 60]) == (["threads", "threads"], [None, "threads"])
    assert rounds(system, clock, [120, 180]) == (["threads_in_system", "threads_in_system"], [None, None])
    unknown = check.SelfCheck(io.StringIO(), clock, lambda: 0.0, look_once=lambda: "threads", count_threads=lambda: 1)
    assert unknown.look() == "threads"  # no known limit (not macOS): the process's own


def test_the_limit_of_threads_per_process_is_read_on_macos(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def tool(name: str, body: str) -> str:
        path = tmp_path / name
        path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        path.chmod(0o755)
        return str(path)

    log = io.StringIO()
    assert check.LIMIT_COMMAND == ("/usr/sbin/sysctl", "-n", "kern.num_taskthreads")  # never through the PATH
    assert check.task_thread_limit(log, "linux") is None
    assert check.task_thread_limit(log, "darwin", [tool("ok", "echo 16384")]) == 16384
    assert log.getvalue() == ""  # no known limit elsewhere is no news; a limit read is none either
    assert check.task_thread_limit(log, "darwin", [tool("junk", "echo unknown")]) is None
    assert check.task_thread_limit(log, "darwin", [tool("fails", "exit 1")]) is None
    assert check.task_thread_limit(log, "darwin", [str(tmp_path / "missing")]) is None
    monkeypatch.setattr(check, "JOIN_S", 0.05)
    assert check.task_thread_limit(log, "darwin", [tool("slow", "sleep 2")]) is None
    assert log.getvalue().splitlines() == ["runner.selfcheck thread_limit=unknown"] * 4


def test_the_task_classifies_thread_refusals_with_the_limit_it_read() -> None:
    """Through the task: the limit read at its start decides whether a thread refusal restarts the daemon. The thread
    count is the system's (`threads.count`): a limit of 1 is always reached, one of a billion never."""
    assert threads.count() >= 1
    own = Context(clock=ticking())
    asyncio.run(tasks.watch(own, look_once=lambda: "threads", thread_limit=lambda _log: 1))
    assert "runner.alert self_restart reason=threads failed_s=60" in own.log.getvalue()
    system = Context(clock=ticking())
    far_below = stop_after(system, 5, "threads")
    asyncio.run(tasks.watch(system, look_once=far_below, thread_limit=lambda _log: 10**9))
    assert "reason=threads_in_system" in system.log.getvalue()
    assert "self_restart" not in system.log.getvalue()
