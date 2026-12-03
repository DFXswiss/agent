"""U-RUN supervisor (05-runner.md section 1.1): restart backoff and limits with a fake clock, SIGTERM stop."""

from __future__ import annotations

import asyncio
import errno
import io
import os
import resource
import signal
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import pytest

from agent_runner.errors import RunnerError
from agent_runner.registry import ShutdownHook, TaskSpec
from agent_runner.supervisor import (
    BACKOFF_BASE_S,
    BACKOFF_CAP_S,
    EXIT_RESTART,
    RESTART_LIMIT,
    RESTART_WINDOW_S,
    STOP_TIMEOUT_S,
    Supervisor,
    SupervisorPolicy,
)


class Boom(Exception):
    """A task failure whose message must never be logged."""


@dataclass
class Ctx:
    stopping: asyncio.Event = field(default_factory=asyncio.Event)
    events: list[str] = field(default_factory=list)


@dataclass
class Clock:
    now: float = 0.0
    sleeps: list[float] = field(default_factory=list)
    on_sleep: Callable[[], None] | None = None

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds
        if self.on_sleep is not None:
            self.on_sleep()
        await asyncio.sleep(0)


def make(
    specs: list[TaskSpec], clock: Clock, *, hooks: list[ShutdownHook] | None = None, **policy: float
) -> tuple[Supervisor, io.StringIO]:
    log = io.StringIO()
    sup = Supervisor(
        specs,
        hooks=hooks or [],
        policy=SupervisorPolicy(**policy),  # type: ignore[arg-type]
        clock=clock,
        sleep=clock.sleep,
        log=log,
        install_signals=False,
    )
    return sup, log


def test_defaults() -> None:
    assert (BACKOFF_BASE_S, BACKOFF_CAP_S, RESTART_LIMIT, RESTART_WINDOW_S, STOP_TIMEOUT_S) == (
        1.0,
        30.0,
        10,
        60.0,
        10.0,
    )
    policy = SupervisorPolicy()
    assert [policy.backoff(n) for n in range(1, 8)] == [1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0]


def test_default_policy_and_log() -> None:
    sup = Supervisor([], clock=time.monotonic, sleep=asyncio.sleep)
    assert sup.policy == SupervisorPolicy()
    assert sup.running == []


def test_duplicate_specs_refused() -> None:
    async def run(_ctx: object) -> None:
        return None

    with pytest.raises(RunnerError) as caught:
        Supervisor([TaskSpec("a", run), TaskSpec("a", run)], clock=time.monotonic, sleep=asyncio.sleep)
    assert (caught.value.code, caught.value.name) == ("registry_duplicate", "a")


def failing_until(clock: Clock, failures: int, stop: list[Callable[[], None]], ran: float = 0.0) -> TaskSpec:
    """A task that fails `failures` times (after `ran` seconds of work each), then stops the supervisor."""
    calls = {"n": 0}

    async def task(_ctx: object) -> None:
        calls["n"] += 1
        if calls["n"] <= failures:
            clock.now += ran
            raise Boom("secret detail")
        stop[0]()
        await asyncio.Event().wait()

    return TaskSpec("sync", task)


def test_a_task_that_keeps_failing_raises_the_alarm_and_stays_in_its_restart() -> None:
    """HOT-59. Default policy, a task failing immediately: backoff 1, 2, 4, 8, 16, 30 ...; the 11th failure within
    60 s of task run time raises the alarm once (`runner.alert task_failing`); the task is restarted further with the
    30 s backoff and the daemon goes on (before, it ended the daemon with exit 1)."""
    clock = Clock()
    stop: list[Callable[[], None]] = []
    sup, log = make([TaskSpec("sync", failing_until(clock, 14, stop).run)], clock)
    stop.append(sup.request_stop)
    seen: list[list[str]] = []
    clock.on_sleep = lambda: seen.append(sup.failing)
    assert asyncio.run(sup.run(Ctx())) == 0
    assert clock.sleeps == [1.0, 2.0, 4.0, 8.0, 16.0] + [30.0] * 9
    text = log.getvalue()
    assert "task_failed name=sync error=Boom at=" in text
    assert "test_supervisor.py:" in text  # the place of the failure (HOT-59)
    assert text.count("runner.alert task_failing name=sync restarts=11") == 1
    assert seen[9] == []
    assert seen[10] == ["sync"]
    assert "restart_limit" not in text
    assert "secret detail" not in text


def test_a_task_out_of_descriptors_is_named_and_raises_the_alarm() -> None:
    """HOT-61: `EMFILE` (as the cause of another error, then directly) is no silent restart loop: the errno in
    `task_failed` exactly once and one `runner.alert open_files_exhausted` per failure, with the count and the limit."""
    clock = Clock()
    calls = {"n": 0}
    stop: list[Callable[[], None]] = []

    async def starved(_ctx: object) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            try:
                raise OSError(errno.EMFILE, "Too many open files")
            except OSError as exc:
                raise Boom("secret detail") from exc
        if calls["n"] == 2:
            raise OSError(errno.EMFILE, "Too many open files in /secret/path")
        stop[0]()
        await asyncio.Event().wait()

    sup, log = make([TaskSpec("workvm_health", starved)], clock)
    stop.append(sup.request_stop)
    assert asyncio.run(sup.run(Ctx())) == 0
    lines = log.getvalue().splitlines()
    failed = [line for line in lines if line.startswith("runner.supervisor task_failed name=workvm_health")]
    assert len(failed) == 2
    assert failed[0].startswith("runner.supervisor task_failed name=workvm_health error=Boom at=")
    assert failed[0].endswith(" restarts=1 errno=EMFILE")
    assert failed[1].startswith("runner.supervisor task_failed name=workvm_health error=OSError errno=EMFILE at=")
    assert all(line.count("errno=EMFILE") == 1 for line in failed)
    alerts = [line for line in lines if line.startswith("runner.alert open_files_exhausted")]
    assert len(alerts) == 2
    assert alerts[0].startswith(
        "runner.alert open_files_exhausted task=workvm_health errno=EMFILE reason=too_many_open_files open="
    )
    assert f"limit={resource.getrlimit(resource.RLIMIT_NOFILE)[0]}" in alerts[0]
    assert "secret" not in log.getvalue()


def test_a_task_that_cannot_start_a_thread_is_named_and_raises_the_alarm() -> None:
    """2026-12-02: at the system's limit of threads every subprocess failed with `can't start new thread`. A task that
    fails so (as the cause of another error, then directly) names it in `task_failed` and writes one `runner.alert
    threads_exhausted` per failure with the process's thread count; another failure writes none."""
    clock = Clock()
    calls = {"n": 0}
    stop: list[Callable[[], None]] = []

    async def starved(_ctx: object) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            try:
                raise RuntimeError("can't start new thread")
            except RuntimeError as exc:
                raise Boom("secret detail") from exc
        if calls["n"] == 2:
            raise RuntimeError("can't start new thread")
        if calls["n"] == 3:
            raise RuntimeError("secret other failure")
        stop[0]()
        await asyncio.Event().wait()

    sup, log = make([TaskSpec("workvm_health", starved)], clock)
    stop.append(sup.request_stop)
    assert asyncio.run(sup.run(Ctx())) == 0
    lines = log.getvalue().splitlines()
    failed = [line for line in lines if line.startswith("runner.supervisor task_failed name=workvm_health")]
    assert len(failed) == 3
    assert failed[0].startswith(
        "runner.supervisor task_failed name=workvm_health error=Boom reason=threads_exhausted at="
    )
    assert failed[1].startswith(
        "runner.supervisor task_failed name=workvm_health error=RuntimeError reason=threads_exhausted at="
    )
    assert "reason=" not in failed[2]
    alerts = [line for line in lines if line.startswith("runner.alert threads_exhausted")]
    assert len(alerts) == 2
    assert all(line.startswith("runner.alert threads_exhausted task=workvm_health threads=") for line in alerts)
    assert all(int(line.rsplit("=", 1)[1]) >= 1 for line in alerts)
    assert "secret" not in log.getvalue()


def test_the_alarm_ends_when_the_task_runs_a_window_without_failing() -> None:
    clock = Clock()
    state = {"n": 0}
    stop: list[Callable[[], None]] = []

    async def task(_ctx: object) -> None:
        state["n"] += 1
        if state["n"] <= 11:
            raise Boom
        if state["n"] == 12:
            clock.now += 60.0  # one window of work, then a failure again: a new series
            raise Boom
        stop[0]()
        await asyncio.Event().wait()

    sup, log = make([TaskSpec("t", task)], clock)
    stop.append(sup.request_stop)
    assert asyncio.run(sup.run(Ctx())) == 0
    text = log.getvalue()
    assert "runner.alert task_failing name=t restarts=11" in text
    assert "runner.alert task_recovered name=t" in text
    assert sup.failing == []


def test_no_recovery_is_reported_while_a_failed_task_waits_for_its_restart() -> None:
    """Review of HOT-59: the recovery watch fired during the backoff of a run that had just failed."""

    async def scenario() -> str:
        state = {"n": 0}
        log = io.StringIO()

        async def task(_ctx: object) -> None:
            state["n"] += 1
            if state["n"] <= 2:
                raise Boom
            if state["n"] == 3:
                await asyncio.sleep(0.12)  # shorter than the window, then a failure
                raise Boom
            await asyncio.Event().wait()

        async def backoff(_s: float) -> None:
            await asyncio.sleep(0.15)  # the watch would fire here (0.12 + 0.15 > 0.2)

        sup = Supervisor(
            [TaskSpec("t", task)],
            policy=SupervisorPolicy(restart_limit=1, restart_window=0.2),
            clock=time.monotonic,
            sleep=backoff,
            log=log,
            install_signals=False,
        )
        run = asyncio.ensure_future(sup.run(Ctx()))
        while state["n"] < 4:
            await asyncio.sleep(0.01)
        sup.request_stop()
        await run
        return log.getvalue()

    text = asyncio.run(scenario())
    assert "runner.alert task_failing name=t" in text
    assert "task_recovered" not in text


def test_a_task_that_fails_after_more_than_a_window_each_time_raises_the_alarm_too() -> None:
    """HOT-59 review: each run of 70 s resets the quick count, so only the hour's count can see the series; the alarm
    comes once, no recovery is reported while it goes on, and an hour without failure ends it."""
    clock = Clock()
    state = {"n": 0}
    stop: list[Callable[[], None]] = []

    async def task(_ctx: object) -> None:
        state["n"] += 1
        if state["n"] <= 25:
            clock.now += 70.0
            raise Boom
        if state["n"] == 26:
            clock.now += 3600.0  # an hour of work, then one more failure: the hour's count starts again
            raise Boom
        stop[0]()
        await asyncio.Event().wait()

    sup, log = make([TaskSpec("t", task)], clock)
    stop.append(sup.request_stop)
    assert asyncio.run(sup.run(Ctx())) == 0
    text = log.getvalue()
    assert text.count("runner.alert task_failing name=t failures=21 window_s=3600") == 1
    assert "task_failing name=t restarts=" not in text
    assert text.count("runner.alert task_recovered name=t") == 1
    assert text.index("task_recovered") > text.index("task_failed name=t error=Boom", text.index("task_failing"))


def test_an_hourly_alarm_does_not_recover_while_the_task_keeps_failing_now_and_then() -> None:
    """Review of HOT-59: after the hour's alarm a failure every 5 minutes reported a recovery and the alarm flapped."""
    clock = Clock()
    state = {"n": 0}
    stop: list[Callable[[], None]] = []

    async def task(_ctx: object) -> None:
        state["n"] += 1
        if state["n"] <= 21:
            clock.now += 70.0
            raise Boom
        if state["n"] <= 40:
            clock.now += 300.0  # fewer than 21 an hour now, but never an hour without failure
            raise Boom
        stop[0]()
        await asyncio.Event().wait()

    sup, log = make([TaskSpec("t", task)], clock)
    stop.append(sup.request_stop)
    assert asyncio.run(sup.run(Ctx())) == 0
    text = log.getvalue()
    assert text.count("runner.alert task_failing name=t") == 1
    assert "task_recovered" not in text
    assert sup.failing == ["t"]


def test_a_quick_alarm_waits_for_the_hour_while_the_hours_count_holds() -> None:
    from agent_runner.supervisor import _TaskState  # noqa: PLC0415

    clock = Clock()
    sup, log = make([], clock)
    state = _TaskState(TaskSpec("t", failing_until(clock, 0, []).run), recent=[0.0] * 21, alerted=True)

    async def scenario() -> tuple[bool, float, bool]:
        sup._settled(state)
        deferred = (state.alerted, state.alert_window, state.watch is not None)
        sup._unwatch(state)
        return deferred

    assert asyncio.run(scenario()) == (True, 3600.0, True)
    clock.now = 3600.0
    sup._settled(state)
    assert state.alerted is False
    assert "runner.alert task_recovered name=t" in log.getvalue()


def test_a_deferred_quick_alarm_ends_when_the_task_then_runs_without_failing() -> None:
    """Final review of HOT-59: the quick alarm deferred for the hour's count was never checked again, so a task that
    then ran for good kept its alarm for ever."""

    async def scenario() -> tuple[list[str], list[str], str]:
        state = {"n": 0}
        log = io.StringIO()

        async def task(_ctx: object) -> None:
            state["n"] += 1
            if state["n"] <= 3:
                raise Boom
            await asyncio.Event().wait()

        async def no_wait(_s: float) -> None:
            await asyncio.sleep(0)

        sup = Supervisor(
            [TaskSpec("t", task)],
            policy=SupervisorPolicy(restart_limit=1, restart_window=0.05, long_limit=2, long_window=0.2),
            clock=time.monotonic,
            sleep=no_wait,
            log=log,
            install_signals=False,
        )
        run = asyncio.ensure_future(sup.run(Ctx()))
        while state["n"] < 4:
            await asyncio.sleep(0.01)
        during = sup.failing
        await asyncio.sleep(0.6)
        after = sup.failing
        sup.request_stop()
        await run
        return during, after, log.getvalue()

    during, after, text = asyncio.run(scenario())
    assert during == ["t"]
    assert after == [], text
    assert text.count("runner.alert task_recovered name=t") == 1


def test_the_restarts_kept_stay_bounded_while_a_task_keeps_failing() -> None:
    clock = Clock()
    stop: list[Callable[[], None]] = []
    sup, log = make([failing_until(clock, 40, stop)], clock)
    stop.append(sup.request_stop)
    assert asyncio.run(sup.run(Ctx())) == 0
    counts = [int(line.rsplit("=", 1)[1]) for line in log.getvalue().splitlines() if "task_failed" in line]
    assert max(counts) == RESTART_LIMIT + 1
    assert len(counts) == 40


def test_the_alarm_ends_while_a_recovered_task_keeps_running() -> None:
    """A task in alarm that now runs without failing: after one window on the loop's clock the alarm ends."""

    async def scenario() -> tuple[list[str], str]:
        state = {"n": 0}
        log = io.StringIO()

        async def task(_ctx: object) -> None:
            state["n"] += 1
            if state["n"] <= 2:
                raise Boom
            await asyncio.Event().wait()

        async def no_wait(_s: float) -> None:
            await asyncio.sleep(0)

        sup = Supervisor(
            [TaskSpec("t", task)],
            policy=SupervisorPolicy(restart_limit=1, restart_window=0.05),
            clock=lambda: 0.0,
            sleep=no_wait,
            log=log,
            install_signals=False,
        )
        run = asyncio.ensure_future(sup.run(Ctx()))
        for _ in range(20):
            await asyncio.sleep(0)
        during = sup.failing
        await asyncio.sleep(0.2)
        sup.request_stop()
        assert await run == 0
        return during + sup.failing, log.getvalue()

    failing, text = asyncio.run(scenario())
    assert failing == ["t"]
    assert "runner.alert task_recovered name=t" in text


def test_ten_restarts_in_sixty_seconds_are_tolerated() -> None:
    """Default policy: failures every 6.5 s of run time keep at most 10 restarts in the window; never fatal."""
    clock = Clock()
    state = {"n": 0}
    stop: list[Callable[[], None]] = []

    async def task(_ctx: object) -> None:
        state["n"] += 1
        if state["n"] <= 15:
            clock.now += 6.5
            raise Boom
        stop[0]()
        await asyncio.Event().wait()

    sup, log = make([TaskSpec("t", task)], clock)
    stop.append(sup.request_stop)
    assert asyncio.run(sup.run(Ctx())) == 0
    text = log.getvalue()
    counts = [int(line.rsplit("=", 1)[1]) for line in text.splitlines() if "task_failed" in line]
    assert counts == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 10, 10, 10, 10, 10]
    assert "task_failing" not in text
    assert sup.failing == []


def test_backoff_resets_after_a_stable_run() -> None:
    clock = Clock()
    runs = {"n": 0}
    stop: list[Callable[[], None]] = []

    async def task(_ctx: object) -> None:
        runs["n"] += 1
        if runs["n"] <= 3:
            raise Boom
        if runs["n"] == 4:
            clock.now += 120.0
            raise Boom
        stop[0]()
        await asyncio.Event().wait()

    sup, _ = make([TaskSpec("t", task)], clock)
    stop.append(sup.request_stop)
    assert asyncio.run(sup.run(Ctx())) == 0
    assert clock.sleeps == [1.0, 2.0, 4.0, 1.0]


def test_finished_task_is_not_restarted() -> None:
    clock = Clock()
    ctx = Ctx()

    async def once(c: Ctx) -> None:
        c.events.append("ran")

    async def stopper(_c: Ctx) -> None:
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        sup.request_stop()
        await asyncio.Event().wait()

    sup, log = make([TaskSpec("once", once), TaskSpec("stopper", stopper)], clock)
    assert asyncio.run(sup.run(ctx)) == 0
    assert ctx.events == ["ran"]
    assert "task_finished name=once" in log.getvalue()


def test_graceful_stop_runs_hooks_then_cancels() -> None:
    clock = Clock()
    ctx = Ctx()
    order: list[str] = []

    async def worker(c: Ctx) -> None:
        try:
            while not c.stopping.is_set():
                await asyncio.sleep(0)
            order.append("worker saw stopping")
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            order.append("worker cancelled")
            raise

    async def flush(c: Ctx) -> None:
        await asyncio.sleep(0.01)
        order.append(f"flush stopping={c.stopping.is_set()}")

    async def broken(_c: Ctx) -> None:
        raise Boom("hook secret")

    async def requester(_c: Ctx) -> None:
        await asyncio.sleep(0.01)
        sup.request_stop()
        sup.request_stop()
        await asyncio.Event().wait()

    sup, log = make(
        [TaskSpec("worker", worker), TaskSpec("requester", requester)],
        clock,
        hooks=[ShutdownHook("outbox-flush", flush), ShutdownHook("broken", broken)],
    )
    started = time.monotonic()
    assert asyncio.run(sup.run(ctx)) == 0
    assert time.monotonic() - started < STOP_TIMEOUT_S
    assert order == ["worker saw stopping", "flush stopping=True", "worker cancelled"]
    text = log.getvalue()
    assert text.count("stop_requested") == 1
    assert "hook_failed name=broken error=Boom" in text
    assert "hook secret" not in text
    assert text.rstrip().endswith("runner.supervisor stopped")


def test_hanging_hook_and_stubborn_task_respect_the_stop_budget() -> None:
    clock = Clock()

    async def hang(_c: Ctx) -> None:
        await asyncio.Event().wait()

    async def stubborn(_c: Ctx) -> None:
        while True:
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                await asyncio.sleep(0.3)
                return

    async def requester(_c: Ctx) -> None:
        sup.request_stop()
        await asyncio.Event().wait()

    sup, log = make(
        [TaskSpec("stubborn", stubborn), TaskSpec("requester", requester)],
        clock,
        hooks=[ShutdownHook("hang", hang), ShutdownHook("late", hang)],
        stop_timeout=0.2,
    )
    started = time.monotonic()
    assert asyncio.run(sup.run(Ctx())) == 0
    assert time.monotonic() - started < 5  # the hooks hang for ever: the 0.2 s budget ends them, with room for load
    text = log.getvalue()
    assert "hook_timeout name=hang" in text
    assert "hook_timeout name=late" in text
    assert "task_unresponsive name=stubborn" in text


def test_failure_during_stop_is_not_restarted() -> None:
    clock = Clock()

    async def fails_when_stopping(c: Ctx) -> None:
        await c.stopping.wait()
        raise Boom

    async def slow_hook(_c: Ctx) -> None:
        await asyncio.sleep(0.02)

    async def requester(_c: Ctx) -> None:
        sup.request_stop()
        await asyncio.Event().wait()

    sup, log = make(
        [TaskSpec("f", fails_when_stopping), TaskSpec("requester", requester)],
        clock,
        hooks=[ShutdownHook("slow", slow_hook)],
    )
    assert asyncio.run(sup.run(Ctx())) == 0
    assert "task_failed" not in log.getvalue()


def test_stop_during_backoff_ends_the_restart_loop() -> None:
    clock = Clock()
    runs: list[int] = []

    async def failing(_c: Ctx) -> None:
        runs.append(1)
        raise Boom

    async def slow_hook(_c: Ctx) -> None:
        # Gives the sleeping task the chance to wake up and see the stop flag before it is cancelled.
        await asyncio.sleep(0.01)

    sup, _ = make([TaskSpec("f", failing)], clock, hooks=[ShutdownHook("slow", slow_hook)])
    clock.on_sleep = sup.request_stop
    assert asyncio.run(sup.run(Ctx())) == 0
    assert len(runs) == 1


def test_context_without_stopping_event() -> None:
    clock = Clock()
    seen: list[bool] = []

    async def task(ctx: object) -> None:
        seen.append(hasattr(ctx, "stopping"))
        sup.request_stop()
        await asyncio.Event().wait()

    sup, _ = make([TaskSpec("t", task)], clock)
    assert asyncio.run(sup.run(object())) == 0
    assert seen == [False]


def test_spawn_and_cancel_dynamic_tasks() -> None:
    clock = Clock()
    ctx = Ctx()

    async def guestlink(c: Ctx) -> None:
        c.events.append("guestlink")
        await asyncio.Event().wait()

    async def controller(c: Ctx) -> None:
        sup.spawn(TaskSpec("guestlink-vm-1", guestlink))
        await asyncio.sleep(0)
        assert sup.running == ["controller", "guestlink-vm-1"]
        with pytest.raises(RunnerError) as caught:
            sup.spawn(TaskSpec("guestlink-vm-1", guestlink))
        assert caught.value.code == "registry_duplicate"
        await sup.cancel("guestlink-vm-1")
        await sup.cancel("guestlink-vm-1")
        assert sup.running == ["controller"]
        sup.spawn(TaskSpec("guestlink-vm-1", guestlink))
        await asyncio.sleep(0)
        c.events.append("done")
        sup.request_stop()
        await asyncio.Event().wait()

    sup, _ = make([TaskSpec("controller", controller)], clock)
    assert asyncio.run(sup.run(ctx)) == 0
    assert ctx.events == ["guestlink", "guestlink", "done"]


def test_spawn_outside_run_is_refused() -> None:
    async def run(_c: object) -> None:
        return None

    sup, _ = make([], Clock())
    with pytest.raises(RunnerError) as caught:
        sup.spawn(TaskSpec("x", run))
    assert caught.value.code == "supervisor_not_running"
    sup.request_stop()


def test_spawn_after_finish_reuses_the_name() -> None:
    clock = Clock()
    ctx = Ctx()

    async def once(c: Ctx) -> None:
        c.events.append("once")

    async def controller(c: Ctx) -> None:
        sup.spawn(TaskSpec("once", once))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        sup.spawn(TaskSpec("once", once))
        await asyncio.sleep(0)
        sup.request_stop()
        await asyncio.Event().wait()

    sup, _ = make([TaskSpec("controller", controller)], clock)
    assert asyncio.run(sup.run(ctx)) == 0
    assert ctx.events == ["once", "once"]


def test_a_failing_task_leaves_the_other_tasks_running() -> None:
    """HOT-59: on 2026-12-01 the work VM task ended sessions, GitHub operations and the hub link with the daemon."""
    clock = Clock()
    progress: list[int] = []

    async def failing(_c: Ctx) -> None:
        raise Boom

    async def other(_c: Ctx) -> None:
        while True:
            progress.append(1)
            await asyncio.sleep(0)

    sup, _ = make([TaskSpec("failing", failing), TaskSpec("other", other)], clock, restart_limit=0)
    clock.on_sleep = lambda: sup.request_stop() if len(clock.sleeps) == 5 else None
    ctx = Ctx()
    assert asyncio.run(sup.run(ctx)) == 0
    assert sup.failing == ["failing"]
    assert len(progress) >= 5  # the other task ran beside every restart of the failing one


def test_sigterm_stops_with_exit_zero() -> None:
    """Real signal delivery: the installed handler starts the graceful stop."""

    async def sender(_c: Ctx) -> None:
        await asyncio.sleep(0.01)
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.Event().wait()

    async def scenario() -> tuple[int, bool]:
        log = io.StringIO()
        sup = Supervisor([TaskSpec("sender", sender)], clock=time.monotonic, sleep=asyncio.sleep, log=log)
        code = await sup.run(Ctx())
        loop = asyncio.get_running_loop()
        # The handler is removed again after the run.
        removed = not loop.remove_signal_handler(signal.SIGTERM)
        return code, removed and "stop_requested" in log.getvalue()

    previous = signal.getsignal(signal.SIGTERM)
    try:
        assert asyncio.run(scenario()) == (0, True)
    finally:
        signal.signal(signal.SIGTERM, previous)


def test_sigint_also_stops() -> None:
    async def sender(_c: Ctx) -> None:
        await asyncio.sleep(0.01)
        os.kill(os.getpid(), signal.SIGINT)
        await asyncio.Event().wait()

    async def scenario() -> int:
        sup = Supervisor([TaskSpec("sender", sender)], clock=time.monotonic, sleep=asyncio.sleep, log=io.StringIO())
        return await sup.run(Ctx())

    assert asyncio.run(scenario()) == 0


def test_default_log_is_stderr(capsys: pytest.CaptureFixture[str]) -> None:
    async def task(_c: Ctx) -> None:
        sup.request_stop()
        await asyncio.Event().wait()

    sup = Supervisor([TaskSpec("t", task)], clock=time.monotonic, sleep=asyncio.sleep, install_signals=False)
    assert asyncio.run(sup.run(Ctx())) == 0
    assert "runner.supervisor started tasks=1" in capsys.readouterr().err


def test_restart_stops_gracefully_and_returns_75() -> None:
    """The daemon's check of itself found that the process can no longer start threads: the stop runs its hooks and
    cancels the tasks like SIGTERM, and the exit code asks the service manager for a new process. A second request,
    or one before the run, changes nothing."""
    assert EXIT_RESTART == 75
    clock = Clock()
    ctx = Ctx()

    async def hook(c: Ctx) -> None:
        c.events.append("hook")

    async def task(_c: Ctx) -> None:
        sup.restart("threads")
        sup.restart("open_files")
        await asyncio.Event().wait()

    sup, log = make([TaskSpec("self-check", task)], clock, hooks=[ShutdownHook("flush", hook)])
    sup.restart("threads")  # not running yet: ignored
    assert asyncio.run(sup.run(ctx)) == EXIT_RESTART
    assert ctx.events == ["hook"]
    lines = log.getvalue().splitlines()
    assert lines[1:4] == [
        "runner.supervisor restart_requested reason=threads",
        "runner.supervisor stop_requested",
        "runner.supervisor stopped",
    ]
    assert "open_files" not in log.getvalue()


def test_sigterm_after_a_restart_request_keeps_its_code() -> None:
    """A stop that began with SIGTERM is not turned into a restart; one that began as a restart stays one."""
    clock = Clock()

    async def task(_c: Ctx) -> None:
        sup.request_stop()
        sup.restart("threads")
        await asyncio.Event().wait()

    sup, log = make([TaskSpec("t", task)], clock)
    assert asyncio.run(sup.run(Ctx())) == 0
    assert "restart_requested" not in log.getvalue()
