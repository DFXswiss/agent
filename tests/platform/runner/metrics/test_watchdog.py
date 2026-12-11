"""U-RUN-metrics watchdog (2026-12-11): a sampling round that hangs is named in the log, cancelled and followed by the
next round; a round that cannot be cancelled restarts the daemon. Both sinks of the round (textfile and device report)
never stop silently again."""

from __future__ import annotations

import asyncio
import io
import threading
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.metrics import tasks
from agent_runner.selfcheck.check import ATTRIBUTE as CHECK
from agent_runner.selfcheck.check import SelfCheck


class Rounds:
    """A sampler double: each round does what the scenario lists for it (`hang`, `stubborn`, `fail`, `cancel` or
    `ok`), then the daemon stops after the last one."""

    def __init__(self, context: Any, plan: list[str]) -> None:
        self.context = context
        self.plan = plan
        self.rounds = 0
        self.lines: list[str] = []
        self.cancelled = 0
        self.release = asyncio.Event()
        self.thread_release = threading.Event()

    async def tick(self) -> None:
        step = self.plan[self.rounds]
        self.rounds += 1
        if self.rounds == len(self.plan):
            self.context.stopping.set()
        if step == "hang":
            try:
                await hanging_probe(self.release)
            except asyncio.CancelledError:
                self.cancelled += 1
                raise
        elif step == "stubborn":
            await stubborn_probe()
        elif step == "thread":
            await asyncio.to_thread(self.thread_release.wait)
        elif step == "swallow":
            try:
                await hanging_probe(self.release)
            except asyncio.CancelledError:
                return  # ends without an error after its cancel
        elif step == "dirty":
            try:
                await hanging_probe(self.release)
            except asyncio.CancelledError:
                raise RuntimeError("cleanup failed") from None
        elif step == "fail":
            raise RuntimeError("secret detail")
        elif step == "cancel":
            raise asyncio.CancelledError

    def line(self, text: str) -> None:
        self.runner_line(f"metrics {text}")

    def runner_line(self, text: str) -> None:
        self.lines.append(f"runner.{text}")


async def hanging_probe(release: asyncio.Event) -> None:
    await release.wait()


async def stubborn_probe() -> None:
    """A wait that swallows its cancellation, like an await that never returns."""
    for _ in range(3):
        try:
            await asyncio.sleep(0.2)
        except asyncio.CancelledError:
            continue


def context_with(plan: list[str], *, restart: bool = True) -> tuple[Any, Rounds]:
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    context = SimpleNamespace(
        stopping=asyncio.Event(),
        host=SimpleNamespace(clock=lambda: 0.0, sleep=sleep),
        sleeps=sleeps,
        restarts=[],
        log=io.StringIO(),  # the daemon's check of itself, through which the watchdog restarts, writes here
    )
    if restart:
        context.restart = context.restarts.append
    rounds = Rounds(context, plan)
    vars(context)[tasks.SAMPLER_KEY] = rounds
    return context, rounds


@pytest.fixture
def short(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tasks, "ROUND_LIMIT_S", 0.05)
    monkeypatch.setattr(tasks, "CANCEL_GRACE_S", 0.05)


def test_the_limits_stay_inside_the_textfile_alert() -> None:
    # the alert `agent-runner-textfile-stale` fires on a textfile older than 120 s: a stall is cut well before
    assert tasks.ROUND_LIMIT_S == 60.0
    assert tasks.ROUND_LIMIT_S + tasks.CANCEL_GRACE_S < 120.0


def test_a_hung_round_is_logged_cancelled_and_the_next_round_runs(short: None) -> None:
    async def scenario() -> tuple[Any, Rounds]:
        context, rounds = context_with(["hang", "ok", "ok"])
        await tasks.run(context)
        return context, rounds

    context, rounds = asyncio.run(scenario())
    assert rounds.rounds == 3
    assert rounds.cancelled == 1
    stalled, recovered = rounds.lines
    assert stalled.startswith("runner.alert metrics_stalled after_s=0.05 at=")
    # the place the round waits at, innermost first: the probe, then the round that awaited it
    assert "test_watchdog.py:" in stalled
    assert stalled.index("hanging_probe") < stalled.index(" tick")
    assert "/home/" not in stalled
    assert recovered == "runner.alert metrics_recovered stalled=1"
    assert context.sleeps == [15.0, 15.0]  # no wait after the stalled round
    assert context.restarts == []


def test_a_round_that_ignores_its_cancellation_restarts_the_daemon(short: None) -> None:
    async def scenario() -> tuple[Any, Rounds]:
        context, rounds = context_with(["stubborn"])
        await tasks.run(context)
        return context, rounds

    context, rounds = asyncio.run(scenario())
    assert [line.split(" at=")[0] for line in rounds.lines] == [
        "runner.alert metrics_stalled after_s=0.05",
        "runner.alert metrics_stuck after_s=0.05",
    ]
    assert "stubborn_probe" in rounds.lines[1]
    assert context.restarts == ["metrics_stuck"]
    # through the daemon's check of itself: logged, stored and bound like its own restarts
    assert "runner.alert self_restart reason=metrics_stuck failed_s=0" in context.log.getvalue()


def test_after_asking_for_the_restart_the_task_ends(short: None) -> None:
    """Also without a supervisor (the restart is then only logged): the task takes no further round."""

    async def scenario() -> tuple[Any, Rounds]:
        context, rounds = context_with(["stubborn", "ok"], restart=False)
        await tasks.run(context)
        await asyncio.sleep(0.7)  # the abandoned round ends by itself
        return context, rounds

    context, rounds = asyncio.run(scenario())
    assert rounds.rounds == 1
    assert [line.split(" at=")[0] for line in rounds.lines] == [
        "runner.alert metrics_stalled after_s=0.05",
        "runner.alert metrics_stuck after_s=0.05",
    ]
    assert "runner.alert self_restart reason=metrics_stuck" in context.log.getvalue()
    assert context.sleeps == []


def held_by_the_bound(context: Any) -> list[float]:
    """The daemon restarted three times within the hour already; every sleep of the task moves the wall 20 minutes."""
    wall = [500.0]
    setattr(context, CHECK, SelfCheck(context.log, lambda: 0.0, lambda: wall[0], recent=[1.0, 2.0, 3.0]))
    sleeps: list[float] = context.sleeps

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        wall[0] += 1200.0

    context.host.sleep = sleep
    return wall


def test_while_the_bound_holds_the_restart_no_new_round_starts(short: None) -> None:
    """Review of 2026-12-11: each new round could leave one more hung thread in the shared executor; while the hourly
    bound holds the restart back the watchdog pauses, asks again every interval and restarts once the hour frees."""

    async def scenario() -> tuple[Any, Rounds]:
        context, rounds = context_with(["thread", "thread", "thread", "ok"])
        held_by_the_bound(context)
        try:
            await tasks.run(context)
        finally:
            rounds.thread_release.set()
        return context, rounds

    context, rounds = asyncio.run(scenario())
    assert rounds.rounds == 3  # no round while paused: at most three abandoned threads
    assert [line.split(" at=")[0] for line in rounds.lines] == [
        "runner.alert metrics_stalled after_s=0.05",
        "runner.alert metrics_stalled after_s=0.05",
        "runner.alert metrics_stalled after_s=0.05",
        "runner.alert metrics_restart stalled=3",
        "runner.alert metrics_paused reason=metrics_stalled",
    ]
    assert context.sleeps == [15.0, 15.0, 15.0]  # the hour frees after the third interval (wall 500 -> 4100)
    log = context.log.getvalue()
    assert log.count("runner.alert self_restart_held reason=metrics_stalled restarts_1h=3") == 1
    assert "runner.alert self_restart reason=metrics_stalled" in log
    assert context.restarts == ["metrics_stalled"]


def test_a_paused_watchdog_ends_with_the_daemon(short: None) -> None:
    async def scenario() -> tuple[Any, Rounds]:
        context, rounds = context_with(["stubborn", "ok"])
        held_by_the_bound(context)

        async def sleep(seconds: float) -> None:
            context.sleeps.append(seconds)
            context.stopping.set()  # the daemon stops while the watchdog pauses

        context.host.sleep = sleep
        await tasks.run(context)
        await asyncio.sleep(0.7)
        return context, rounds

    context, rounds = asyncio.run(scenario())
    assert rounds.lines[-1] == "runner.alert metrics_paused reason=metrics_stuck"
    assert context.sleeps == [15.0]
    assert context.restarts == []


def test_rounds_that_stall_in_worker_threads_again_and_again_restart_the_daemon(short: None) -> None:
    """A cancel ends the wait for a worker thread at once, but not the thread: three stalls in a row restart the
    daemon before the threads of the abandoned rounds fill the shared executor."""

    async def scenario() -> tuple[Any, Rounds]:
        context, rounds = context_with(["thread", "thread", "thread", "ok"])
        try:
            await tasks.run(context)
        finally:
            rounds.thread_release.set()
        return context, rounds

    context, rounds = asyncio.run(scenario())
    assert tasks.STALL_THRESHOLD == 3
    assert rounds.rounds == 3  # the task ends with the restart: no fourth round
    assert [line.split(" at=")[0] for line in rounds.lines] == [
        "runner.alert metrics_stalled after_s=0.05",
        "runner.alert metrics_stalled after_s=0.05",
        "runner.alert metrics_stalled after_s=0.05",
        "runner.alert metrics_restart stalled=3",
    ]
    assert rounds.lines[0].split(" at=")[1].startswith("Future <- ")  # the round waited for a worker thread
    assert context.restarts == ["metrics_stalled"]
    assert "runner.alert self_restart reason=metrics_stalled failed_s=0" in context.log.getvalue()


def test_a_cancelled_round_that_fails_in_its_cleanup_logs_the_error(short: None) -> None:
    async def scenario() -> Rounds:
        context, rounds = context_with(["dirty", "ok"])
        await tasks.run(context)
        return rounds

    rounds = asyncio.run(scenario())
    assert [line.split(" at=")[0] for line in rounds.lines] == [
        "runner.alert metrics_stalled after_s=0.05",
        "runner.metrics sample_failed error=RuntimeError after=stalled",
        "runner.alert metrics_recovered stalled=1",
    ]


def test_a_cancelled_round_that_ends_well_logs_no_failure(short: None) -> None:
    async def scenario() -> tuple[str, Rounds]:
        context, rounds = context_with(["swallow", "ok"])
        sampler: Any = rounds
        return await tasks.one_round(context, sampler, limit_s=0.05, grace_s=0.5), rounds

    outcome, rounds = asyncio.run(scenario())
    assert outcome == tasks.STALLED
    assert [line.split(" at=")[0] for line in rounds.lines] == ["runner.alert metrics_stalled after_s=0.05"]


def test_one_round_answers_its_outcome() -> None:
    async def scenario() -> list[str]:
        context, rounds = context_with(["ok", "fail", "hang", "stubborn", "ok"])
        sampler: Any = rounds  # the double stands for the `Sampler`
        found = [await tasks.one_round(context, sampler, limit_s=0.05, grace_s=0.05) for _ in range(4)]
        await asyncio.sleep(0.7)
        return found

    assert asyncio.run(scenario()) == [tasks.OK, tasks.FAILED, tasks.STALLED, tasks.STUCK]


def test_failed_and_self_cancelled_rounds_are_logged_and_the_loop_goes_on() -> None:
    async def scenario() -> Rounds:
        context, rounds = context_with(["fail", "cancel", "ok"])
        await tasks.run(context)
        return rounds

    rounds = asyncio.run(scenario())
    assert rounds.rounds == 3
    assert rounds.lines == [
        "runner.metrics sample_failed error=RuntimeError",
        "runner.metrics sample_failed error=CancelledError",
    ]


def test_a_cancelled_task_cancels_its_round() -> None:
    async def scenario() -> Rounds:
        context, rounds = context_with(["hang", "ok"])
        running = asyncio.ensure_future(tasks.run(context))
        await asyncio.sleep(0.05)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        await asyncio.sleep(0.01)
        return rounds

    rounds = asyncio.run(scenario())
    assert rounds.cancelled == 1
    assert rounds.lines == []


async def nested(release: asyncio.Event) -> None:
    await asyncio.gather(asyncio.sleep(0), release.wait())


async def in_thread(event: threading.Event) -> None:
    await asyncio.to_thread(event.wait)


def test_waiting_at_follows_gathers_and_ends_at_a_worker_thread() -> None:
    async def scenario() -> tuple[str, str, str, str]:
        release = asyncio.Event()
        gathered = asyncio.ensure_future(nested(release))
        await asyncio.sleep(0.01)
        through_gather = tasks.waiting_at(gathered)
        release.set()
        await gathered
        finished = tasks.waiting_at(gathered)
        event = threading.Event()
        threaded = asyncio.ensure_future(in_thread(event))
        await asyncio.sleep(0.01)
        at_thread = tasks.waiting_at(threaded)
        limited = tasks.waiting_at(threaded, limit=1)
        event.set()
        await threaded
        return through_gather, finished, at_thread, limited

    through_gather, finished, at_thread, limited = asyncio.run(scenario())
    parts = through_gather.split(" <- ")
    assert parts[0] == "Future"  # what `asyncio.Event.wait` waits for, inside the gather's running child
    assert parts[1].endswith(" wait")
    assert parts[-1].endswith(" nested")
    assert finished == "-"
    assert at_thread.split(" <- ")[0] == "Future"
    assert " to_thread" in at_thread
    assert at_thread.endswith(" in_thread")
    assert limited == "Future"


def test_waiting_at_stops_at_a_gather_without_a_running_child_and_at_its_depth() -> None:
    done = SimpleNamespace(done=lambda: True)
    waiting = SimpleNamespace(get_coro=lambda: None, _fut_waiter=SimpleNamespace(_children=[done]))
    assert tasks.waiting_at(waiting) == "-"  # type: ignore[arg-type]
    assert tasks._children(SimpleNamespace(_children="no list")) is None

    async def scenario() -> list[str]:
        release = asyncio.Event()
        gathered = asyncio.ensure_future(nested(release))
        await asyncio.sleep(0.01)
        places: list[str] = []
        tasks._places(gathered, places, 0)  # the depth is used up: the gather's children are not followed
        release.set()
        await gathered
        return places

    places = asyncio.run(scenario())
    assert len(places) == 1
    assert places[0].endswith(" nested")
