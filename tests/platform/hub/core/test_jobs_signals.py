"""The job runner, the nonce purge job, internal signals and the live-publishing interface (ADR-027 section 4)."""

from __future__ import annotations

import asyncio
import itertools
import os
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub import signals
from agent_hub.http.jobs import JOBS as HTTP_JOBS
from agent_hub.http.jobs import purge_request_nonces
from agent_hub.http.nonces import insert_nonce
from agent_hub.jobs import Job, JobRunner, check_jobs
from agent_hub.jobs import runner as job_runner
from agent_hub.jobs.runner import (
    JOB_WORKERS_MAX,
    OFFSET_STEP_SECONDS,
    OFFSET_WINDOW_MIN_SECONDS,
    THREAD_PREFIX,
    job_workers,
    no_offsets,
    spread_offsets,
    start_window,
)
from agent_hub.registry import JOBS, SIGNAL_SUBSCRIBERS, RegistryError, concat_sequences, discover
from agent_hub.stream.publish import (
    Audience,
    MemoryPublisher,
    Published,
    current_publisher,
    publish,
    set_publisher,
)
from tests.platform.hub.conftest import FIXED_NOW, FixedClock, uuid7
from tests.platform.hub.kept import archived

# Jobs.


def test_job_rules() -> None:
    for name, interval, delay in (("Bad Name", 1, 0), ("ok", 0, 0), ("ok", 1, -1)):
        with pytest.raises(ValueError, match="job"):
            Job(name, interval, lambda _context: None, delay)
    for spacing, wakeable in ((-0.1, True), (0.1, False)):
        with pytest.raises(ValueError, match="spacing"):
            Job("ok", 1, lambda _context: None, wakeable=wakeable, spacing_seconds=spacing)
    job = Job("a.b", 1, lambda _context: None)
    assert check_jobs([job]) == [job]
    with pytest.raises(TypeError, match="Job values"):
        check_jobs([object()])
    with pytest.raises(ValueError, match="registered twice"):
        check_jobs([job, Job("a.b", 2, lambda _context: None)])


def test_runner_runs_periodically_and_survives_failures(caplog: pytest.LogCaptureFixture) -> None:
    runs: list[str] = []

    def flaky(context: Any) -> None:
        runs.append(context)
        if len(runs) == 1:
            raise RuntimeError("first pass fails")

    async def scenario() -> None:
        runner = JobRunner([Job("test.flaky", 0.01, flaky)], "context")
        runner.start()
        started = time.monotonic()
        while len(runs) < 3:  # three passes, each a thread hop: by condition, not by a fixed 0.2 s
            assert time.monotonic() - started < 30, "the job did not run three times"
            await asyncio.sleep(0.01)
        await runner.stop()
        await runner.stop()

    asyncio.run(scenario())
    assert len(runs) >= 3
    assert set(runs) == {"context"}
    assert "job test.flaky failed" in caplog.text


def test_initial_delay_and_stop_before_the_first_run() -> None:
    runs: list[int] = []

    async def scenario() -> None:
        runner = JobRunner([Job("test.late", 1, lambda _context: runs.append(1), initial_delay_seconds=60)], None)
        runner.start()
        await asyncio.sleep(0.05)
        await runner.stop()

    asyncio.run(scenario())
    assert runs == []


def test_a_burst_of_wakes_is_one_pass_after_the_spacing() -> None:
    """`Job.spacing_seconds`: the wakes that follow a pass closely are one pass, that long after its beginning; a wake
    after a quiet time begins its pass at once, and a stop ends the wait without a pass."""
    spacing = 0.3
    begins: list[float] = []

    async def until(count: int) -> None:
        async with asyncio.timeout(10):
            while len(begins) < count:
                await asyncio.sleep(0.005)

    async def scenario() -> float:
        job = Job(
            "test.burst",
            3600,
            lambda _context: begins.append(time.monotonic()),
            wakeable=True,
            spacing_seconds=spacing,
        )
        runner = JobRunner([job], None, workers=1, start_offsets=no_offsets)
        runner.start()
        await until(1)
        for _ in range(20):
            assert job_runner.wake("test.burst")
        await until(2)
        await asyncio.sleep(spacing + 0.1)
        assert len(begins) == 2
        woken = time.monotonic()
        job_runner.wake("test.burst")
        await until(3)
        job_runner.wake("test.burst")
        await asyncio.sleep(0.02)
        await runner.stop()
        return woken

    woken = asyncio.run(scenario())
    assert begins[1] - begins[0] >= spacing - 0.05
    assert begins[2] - woken < spacing
    assert len(begins) == 3


def test_the_spacing_bounds_a_pass_asked_for_with_next_pass() -> None:
    """A job with `spacing_seconds` whose pass asks for its next one (`next_pass`): asked for sooner than the spacing,
    the next pass begins the spacing after the beginning of the pass that asked; asked for later, it begins when asked.
    Wakes during the wait for the time asked and during the rest of the spacing are one pass after the spacing, and
    the time that pass had asked for brings no further one. The times are far apart, so a slow machine confuses none:
    the last wakes come about 0.9 s before the spacing ends."""
    spacing = 1.0
    asked = 3.0
    asks = [0.05, asked, asked]
    begins: list[float] = []

    def work(_context: Any) -> None:
        begins.append(time.monotonic())
        if len(begins) <= len(asks):
            job_runner.next_pass("test.both", asks[len(begins) - 1])

    async def until(count: int) -> None:
        async with asyncio.timeout(10):
            while len(begins) < count:
                await asyncio.sleep(0.005)

    async def scenario() -> None:
        job = Job("test.both", 3600, work, wakeable=True, spacing_seconds=spacing)
        runner = JobRunner([job], None, workers=1, start_offsets=no_offsets)
        runner.start()
        await until(3)
        await asyncio.sleep(0.05)  # the third pass waits for the time it asked for
        assert job_runner.wake("test.both")
        await asyncio.sleep(0.05)  # and now for the rest of its spacing
        assert job_runner.wake("test.both")
        assert job_runner.wake("test.both")
        await until(4)
        while time.monotonic() < begins[2] + asked + 0.2:  # past the time the third pass had asked for
            await asyncio.sleep(0.05)
        await runner.stop()

    asyncio.run(scenario())
    assert len(begins) == 4
    asked_sooner, asked_later, woken = (later - earlier for earlier, later in itertools.pairwise(begins))
    assert spacing - 0.05 <= asked_sooner < asked
    assert asked_later >= asked - 0.05
    assert spacing - 0.05 <= woken < asked


def alive(threads: list[threading.Thread]) -> list[str]:
    """The names of `threads` that still live."""
    return [thread.name for thread in threads if thread.is_alive()]


def wait_until_gone(threads: list[threading.Thread], seconds: float = 5.0) -> list[str]:
    """The names of `threads` that still live once they are gone, or after `seconds`."""
    deadline = time.monotonic() + seconds
    while alive(threads) and time.monotonic() < deadline:
        time.sleep(0.01)
    return alive(threads)


def test_stuck_job_is_cancelled_after_the_grace_period(caplog: pytest.LogCaptureFixture) -> None:
    """The stop does not wait past the grace period; the stuck pass's thread ends alone once its pass ended, and the
    pass ran once."""
    release = threading.Event()
    runs: list[threading.Thread] = []

    def stuck(_context: Any) -> None:
        runs.append(threading.current_thread())
        release.wait(5)

    async def scenario() -> bool:
        runner = JobRunner([Job("test.stuck", 1, stuck)], None)
        runner.start()
        await asyncio.sleep(0.05)
        started = time.monotonic()
        await runner.stop(grace_seconds=0.1)
        release.set()
        return time.monotonic() - started < 2

    assert asyncio.run(scenario())
    assert "did not stop in time" in caplog.text
    assert wait_until_gone(runs) == []
    assert len(runs) == 1


def test_the_stop_waits_for_the_running_pass_and_leaves_no_thread() -> None:
    """A pass that runs when the stop begins ends within the grace period, once; no pass begins after the stop, and
    the stop leaves no thread of the runner. A stopped runner starts again on new threads."""
    release = threading.Event()
    began: list[threading.Thread] = []
    ended: list[threading.Thread] = []

    def work(_context: Any) -> None:
        began.append(threading.current_thread())
        release.wait(5)
        ended.append(threading.current_thread())

    async def scenario() -> None:
        runner = JobRunner([Job("test.running", 0.01, work)], None)
        runner.start()
        deadline = time.monotonic() + 5
        while not began and time.monotonic() < deadline:
            await asyncio.sleep(0.005)
        asyncio.get_running_loop().call_later(0.05, release.set)
        await runner.stop(grace_seconds=5)
        assert (len(began), len(ended), alive(began)) == (1, 1, [])
        await asyncio.sleep(0.1)
        assert len(began) == 1  # nothing after the stop
        runner.start()
        while len(began) < 2 and time.monotonic() < deadline:
            await asyncio.sleep(0.005)
        await runner.stop(grace_seconds=5)

    asyncio.run(scenario())
    assert len(began) == len(ended) >= 2
    assert began[0] is not began[1]  # the new start runs on a new thread
    assert {thread.name.startswith(THREAD_PREFIX) for thread in began} == {True}
    assert alive(began) == []


def test_a_restart_beside_stuck_passes_runs_no_job_twice_and_keeps_the_bound() -> None:
    """A stop whose grace period expired leaves its passes running on threads of their own; a start before they end
    admits no second pass of a job that still runs and no more passes at once than the runner's workers, across both
    generations of threads (each pass stands for one connection of the general pool). The stop does not wait for the
    stuck passes, and once they end the new loops run every job again. Before, the new start launched a fresh pass of
    every job beside the stuck ones: two passes of one job at once and twice `JOB_WORKERS_MAX` passes."""
    release = threading.Event()
    lock = threading.Lock()
    now: dict[str, int] = {}
    most: dict[str, int] = {"total": 0}
    passes: dict[str, int] = {}
    began: list[threading.Thread] = []

    def blocked(name: str) -> Callable[[Any], None]:
        def run(_context: Any) -> None:
            with lock:
                began.append(threading.current_thread())
                now[name] = now.get(name, 0) + 1
                passes[name] = passes.get(name, 0) + 1
                most[name] = max(most.get(name, 0), now[name])
                most["total"] = max(most["total"], sum(now.values()))
            try:
                release.wait(10)
            finally:
                with lock:
                    now[name] -= 1

        return run

    names = [f"test.restart.n{number}" for number in range(JOB_WORKERS_MAX)]
    jobs = [Job(name, 0.01, blocked(name)) for name in names]
    runner = JobRunner(jobs, "context", workers=JOB_WORKERS_MAX, start_offsets=no_offsets)

    async def scenario() -> float:
        runner.start()
        deadline = time.monotonic() + 5
        while len(began) < JOB_WORKERS_MAX and time.monotonic() < deadline:
            await asyncio.sleep(0.005)
        assert len(began) == JOB_WORKERS_MAX, "the first passes never began"
        started = time.monotonic()
        await runner.stop(grace_seconds=0.1)  # expires: every pass is stuck
        took = time.monotonic() - started
        runner.start()  # before the stuck passes end
        await asyncio.sleep(0.3)  # a fresh pass of each job would have begun by now
        release.set()
        while min(passes.values()) < 2 and time.monotonic() < deadline + 5:
            await asyncio.sleep(0.005)
        await runner.stop(grace_seconds=5)
        return took

    took = asyncio.run(scenario())
    assert took < 1.0, f"the stop waited {took:.2f} s for the stuck passes"
    assert {name: most[name] for name in passes} == dict.fromkeys(passes, 1), "a job ran twice at once"
    assert most["total"] <= JOB_WORKERS_MAX
    assert min(passes.values()) >= 2, "the new loops did not run every job after the stuck passes ended"
    assert wait_until_gone(began) == []


def test_a_restart_keeps_a_stuck_job_out_and_runs_the_others() -> None:
    """With two workers a restart leaves a free worker beside a stuck pass, so only the rule that no job runs two
    passes at once keeps the stuck job's new loop out: it does not enter again until its stuck pass is released, while
    the other job runs again and again on the free worker; once released, the stuck job runs again."""
    release = threading.Event()
    lock = threading.Lock()
    stuck_entries: list[threading.Thread] = []
    quick_runs: list[threading.Thread] = []

    def stuck(_context: Any) -> None:
        with lock:
            stuck_entries.append(threading.current_thread())
        release.wait(10)

    def quick(_context: Any) -> None:
        with lock:
            quick_runs.append(threading.current_thread())

    jobs = [Job("test.keep.stuck", 0.01, stuck), Job("test.keep.quick", 0.01, quick)]
    runner = JobRunner(jobs, None, workers=2, start_offsets=no_offsets)

    async def scenario() -> tuple[int, int]:
        deadline = time.monotonic() + 10
        try:
            runner.start()
            while not (stuck_entries and quick_runs) and time.monotonic() < deadline:
                await asyncio.sleep(0.005)
            assert stuck_entries, "the stuck job's first pass never began"
            assert quick_runs, "the other job's first pass never began"
            await runner.stop(grace_seconds=0.1)  # expires: the stuck pass stays on its thread
            before = len(quick_runs)
            runner.start()  # one of the two workers is still taken by the stuck pass
            while len(quick_runs) < before + 3 and time.monotonic() < deadline:
                await asyncio.sleep(0.005)
            with lock:
                entered_while_stuck, progressed = len(stuck_entries), len(quick_runs) - before
        finally:
            release.set()
        while len(stuck_entries) < 2 and time.monotonic() < deadline:
            await asyncio.sleep(0.005)
        await runner.stop(grace_seconds=5)
        return entered_while_stuck, progressed

    entered_while_stuck, progressed = asyncio.run(scenario())
    assert entered_while_stuck == 1, "the stuck job entered twice before it was released"
    assert progressed >= 3, "the other job made no progress beside the stuck one"
    assert len(stuck_entries) >= 2, "the stuck job did not run again after its release"
    assert wait_until_gone(stuck_entries + quick_runs) == []


def test_a_loop_waiting_for_admission_ends_with_the_stop(caplog: pytest.LogCaptureFixture) -> None:
    """A loop whose pass waits to be admitted when the stop comes gives up at once (`_admit` returns False): it runs no
    pass and ends within the grace period, so the stop cancels only the loop whose pass is stuck; no waiter is left,
    and no thread once the stuck pass is released."""
    release = threading.Event()
    began: list[threading.Thread] = []
    quick_runs: list[int] = []

    def stuck(_context: Any) -> None:
        began.append(threading.current_thread())
        release.wait(10)

    jobs = [Job("a.stuck", 3600, stuck), Job("b.quick", 0.01, lambda _context: quick_runs.append(1))]
    runner = JobRunner(jobs, None, workers=1, start_offsets=lambda _jobs: {"a.stuck": 0.0, "b.quick": 0.05})

    async def scenario() -> tuple[float, bool, bool]:
        deadline = time.monotonic() + 5
        try:
            runner.start()
            loops = {task.get_name(): task for task in runner._tasks}
            while not (began and runner._waiters) and time.monotonic() < deadline:
                await asyncio.sleep(0.005)
            assert began, "a.stuck never began"
            assert len(runner._waiters) == 1, "b.quick never waited for admission beside a.stuck"
            started = time.monotonic()
            stopping = asyncio.create_task(runner.stop(grace_seconds=0.1))
            await asyncio.sleep(0.05)  # within the grace period
            waiting = loops["agent-hub-job-b.quick"]
            ended_in_grace = waiting.done()
            await stopping
            took = time.monotonic() - started
        finally:
            release.set()
        return took, ended_in_grace, waiting.cancelled()

    took, ended_in_grace, cancelled = asyncio.run(scenario())
    assert quick_runs == [], "the waiting loop ran a pass"
    assert ended_in_grace, "the waiting loop did not end within the grace period"
    assert not cancelled, "the stop had to cancel the waiting loop"
    assert took < 1.0
    assert "agent-hub-job-a.stuck did not stop in time" in caplog.text
    assert "agent-hub-job-b.quick did not stop in time" not in caplog.text
    assert runner._waiters == []
    assert wait_until_gone(began) == []
    assert {thread.name.startswith(THREAD_PREFIX) for thread in began} == {True}


def registered_jobs() -> list[Job]:
    return [job for job in concat_sequences(JOBS) if isinstance(job, Job)]


def assert_spread(found: list[Job]) -> dict[str, float]:
    """The offsets of `found`, which keep the rules of `test_no_two_jobs_start_together`."""
    offsets = spread_offsets(found)
    assert offsets == spread_offsets(list(reversed(found)))
    assert set(offsets) == {job.name for job in found}
    window = start_window(found)
    assert all(0 <= offsets[job.name] < min(job.interval_seconds, window) for job in found)
    firsts = sorted((job.initial_delay_seconds + offsets[job.name], job.name) for job in found)
    close = [(a, b) for a, b in itertools.pairwise(firsts) if b[0] - a[0] < 0.05]
    assert close == [], "first passes within 50 ms"
    starts = [start for start, _name in firsts]
    assert max(sum(1 for later in starts if start <= later < start + 0.15) for start in starts) <= 2
    for interval in {job.interval_seconds for job in found}:
        members = [job for job in found if job.interval_seconds == interval]
        phases = sorted((job.initial_delay_seconds + offsets[job.name]) % interval for job in members)
        gaps = [later - earlier for earlier, later in itertools.pairwise(phases)] + [phases[0] + interval - phases[-1]]
        assert len(phases) == 1 or min(gaps) >= 0.05, interval
    return offsets


def test_no_two_jobs_start_together() -> None:
    """The start offsets of the hub's jobs (`spread_offsets`), each below `min(interval, start_window(jobs))` and the
    same for the same jobs in any order: no two first passes (`initial_delay_seconds` plus offset) of all registered
    jobs begin within 50 ms of each other, never more than two within 150 ms, and the jobs of one interval keep their
    passes 50 ms apart or more after the first one too (their starts modulo the interval). Before, jobs of different
    intervals shared a start: `automation.rules` (every 5 s) and `ciplace.place` (every 2 s) both at 0.1818 s."""
    found = registered_jobs()
    offsets = assert_spread(found)
    assert JobRunner(found, None).offsets == offsets
    assert no_offsets(found) == dict.fromkeys(offsets, 0.0)


def equal_jobs(count: int, interval: float, delay: float = 0.0, name: str = "place") -> list[Job]:
    return [Job(f"test.{name}.n{number}", interval, lambda _context: None, delay) for number in range(count)]


@pytest.mark.parametrize(("count", "grown"), [(1, 0), (65, 0), (66, 1), (80, 15), (130, 65)])
def test_the_start_window_grows_with_the_jobs(count: int, grown: int) -> None:
    """The window is 5 s up to 65 jobs without a delay and one place longer for each further one, and the jobs use
    every place of it, `OFFSET_STEP_SECONDS` apart. In the fixed window of 5 s the 67th of equal jobs began 38 ms
    after another one."""
    found = equal_jobs(count, 60)
    assert start_window(found) == pytest.approx(OFFSET_WINDOW_MIN_SECONDS + grown * OFFSET_STEP_SECONDS)
    starts = sorted(assert_spread(found).values())
    if count >= 65:
        assert starts == pytest.approx([place * OFFSET_STEP_SECONDS for place in range(count)])


@pytest.mark.parametrize("undelayed", [66, 80, 130])
@pytest.mark.parametrize("intervals", [(60,), (10, 15, 30, 60, 300, 600, 3600)])
def test_more_jobs_without_a_delay_keep_the_hubs_jobs_apart(undelayed: int, intervals: tuple[int, ...]) -> None:
    """The hub's own jobs, delayed ones among them, with new jobs up to `undelayed` without a delay: nobody sets a
    delay by hand, and the rules of `test_no_two_jobs_start_together` hold."""
    found = registered_jobs()
    missing = undelayed - sum(1 for job in found if job.initial_delay_seconds == 0)
    found += [
        Job(f"test.new.n{number}", intervals[number % len(intervals)], lambda _context: None)
        for number in range(missing)
    ]
    assert start_window(found) > OFFSET_WINDOW_MIN_SECONDS
    assert_spread(found)


@pytest.mark.parametrize("new", [10, 11, 12, 13, 57, 60, 62, 117, 119, 121])
def test_the_window_makes_room_beside_the_delayed_jobs(new: int) -> None:
    """The counts at which the end of the window lies just before the end of the short windows of the hub's delayed
    jobs (6 s, 10 s): with the jobs without a delay placed first, such a job found no place."""
    assert_spread(registered_jobs() + equal_jobs(new, 60, name="new"))


def test_a_delayed_job_that_begins_in_the_start_window_takes_a_place() -> None:
    """Two jobs every second, 5 s delayed, begin before 6 s. 80 jobs without a delay need a window of 6.15 s, which
    holds both: it grows by two places more. A delayed job that finds a place after it adds none."""
    late = equal_jobs(2, 1, 5, "late")
    found = equal_jobs(80, 60) + late
    assert start_window(found) == pytest.approx(OFFSET_WINDOW_MIN_SECONDS + 17 * OFFSET_STEP_SECONDS)
    assert_spread(found)
    assert start_window(found + equal_jobs(20, 60, 5, "after")) == start_window(found)
    assert_spread(found + equal_jobs(20, 60, 5, "after"))
    assert start_window(equal_jobs(65, 60) + late) == OFFSET_WINDOW_MIN_SECONDS


def test_a_job_starts_within_its_own_interval_however_wide_the_window_is() -> None:
    """The limit that stays: a job that runs every 5 s or more often cannot start later than its own interval. 65 jobs
    every 5 s fill their places; with 67 two begin within 50 ms, and a wider window would not help them, so it stays."""
    assert_spread(equal_jobs(65, 5))
    found = equal_jobs(67, 5)
    assert start_window(found) == OFFSET_WINDOW_MIN_SECONDS
    starts = sorted(spread_offsets(found).values())
    assert starts[-1] < 5
    assert min(later - earlier for earlier, later in itertools.pairwise(starts)) < 0.05
    mixed = equal_jobs(65, 5) + equal_jobs(40, 60, name="slow")  # the slower ones take the places behind them
    offsets = assert_spread(mixed)
    assert all(offsets[job.name] >= 5 for job in mixed if job.interval_seconds == 60)


def test_the_first_pass_waits_its_offset() -> None:
    """The first pass waits `initial_delay_seconds` and the job's offset; the passes after it the interval alone."""
    starts: list[float] = []

    async def scenario() -> float:
        runner = JobRunner(
            [Job("test.offset", 0.05, lambda _context: starts.append(time.monotonic()), initial_delay_seconds=0.1)],
            None,
            start_offsets=lambda jobs: dict.fromkeys((job.name for job in jobs), 0.2),
        )
        begun = time.monotonic()
        runner.start()
        while len(starts) < 3 and time.monotonic() - begun < 10:
            await asyncio.sleep(0.01)
        await runner.stop()
        return begun

    begun = asyncio.run(scenario())
    assert starts[0] - begun >= 0.3
    assert all(later - earlier >= 0.05 for earlier, later in itertools.pairwise(starts))


def test_run_once() -> None:
    async def scenario() -> list[bool]:
        runner = JobRunner([], None)
        ok = await runner.run_once(Job("test.ok", 1, lambda _context: None))
        failed = await runner.run_once(Job("test.fail", 1, lambda _context: 1 / 0))
        await runner.stop()  # ends the runner's threads
        return [ok, failed]

    assert asyncio.run(scenario()) == [True, False]


def test_prepare_runs_the_at_start_jobs_once() -> None:
    ran: list[str] = []
    early = Job("test.early", 3600, lambda _context: ran.append("early"), at_start=True)
    late = Job("test.late", 3600, lambda _context: ran.append("late"))
    asyncio.run(JobRunner([early, late], None).prepare())
    assert ran == ["early"]


def test_a_failing_at_start_job_stops_the_start(caplog: pytest.LogCaptureFixture) -> None:
    broken = Job("test.broken", 3600, lambda _context: 1 / 0, at_start=True)
    with pytest.raises(RuntimeError, match=r"job test\.broken failed at start"):
        asyncio.run(JobRunner([broken], None).prepare())
    assert "job test.broken failed" in caplog.text


def test_a_cancelled_start_ends_at_once_and_its_thread_after_the_pass() -> None:
    """A start cancelled while an `at_start` pass runs ends at once: `prepare` does not wait for the pass it leaves,
    re-raises the cancellation and leaves the runner without threads; the pass's thread ends once its pass ended."""
    release = threading.Event()
    began: list[threading.Thread] = []

    def blocked(_context: Any) -> None:
        began.append(threading.current_thread())
        release.wait(10)

    runner = JobRunner([Job("test.start", 3600, blocked, at_start=True)], None)

    async def scenario() -> float:
        preparing = asyncio.create_task(runner.prepare())
        deadline = time.monotonic() + 5
        while not began and time.monotonic() < deadline:
            await asyncio.sleep(0.005)
        assert began, "the at-start pass never began"
        started = time.monotonic()
        preparing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await preparing
        return time.monotonic() - started

    try:
        took = asyncio.run(scenario())
        still_in_its_pass = alive(began)
    finally:
        release.set()
    assert took < 1.0, "the cancelled start waited for its pass"
    assert still_in_its_pass == [began[0].name]  # the start did not wait for it
    assert runner._executor is None  # the runner keeps no threads
    assert wait_until_gone(began) == []
    assert {thread.name.startswith(THREAD_PREFIX) for thread in began} == {True}


def test_a_runner_with_named_workers_runs_that_many_passes_at_once() -> None:
    """`workers` names the runner's threads instead of `job_workers()`: with two, two of three blocked passes run and
    the third waits for a thread."""
    release = threading.Event()
    began: list[threading.Thread] = []

    def blocked(_context: Any) -> None:
        began.append(threading.current_thread())
        release.wait(10)

    jobs = [Job(f"test.named.n{number}", 3600, blocked) for number in range(3)]
    runner = JobRunner(jobs, None, workers=2)
    assert runner.workers == 2
    assert JobRunner(jobs, None).workers == job_workers()

    async def scenario() -> tuple[int, list[bool]]:
        passes = [asyncio.create_task(runner.run_once(job)) for job in jobs]
        try:
            deadline = time.monotonic() + 5
            while len(began) < 2 and time.monotonic() < deadline:
                await asyncio.sleep(0.005)
            await asyncio.sleep(0.2)  # a third thread would have taken the third pass by now
            at_once = len(began)
        finally:
            release.set()
        done = list(await asyncio.gather(*passes))
        await runner.stop()
        return at_once, done

    at_once, done = asyncio.run(scenario())
    assert at_once == 2
    assert done == [True, True, True]
    assert len({thread.name for thread in began}) == 2
    assert wait_until_gone(began) == []


@pytest.mark.parametrize(("cpus", "workers"), [(1, 5), (4, JOB_WORKERS_MAX), (8, JOB_WORKERS_MAX), (None, 5)])
def test_the_job_threads_of_a_host(monkeypatch: pytest.MonkeyPatch, cpus: int | None, workers: int) -> None:
    """`job_workers()`: the threads of Python's default executor (`os.cpu_count() + 4`), at most `JOB_WORKERS_MAX`."""
    monkeypatch.setattr(os, "cpu_count", lambda: cpus)
    assert job_workers() == min(workers, JOB_WORKERS_MAX)


def test_a_stop_beside_a_direct_pass_does_not_block_the_loop() -> None:
    """`run_once` is called on its own too (tests, a caller of its own). A stop while such a pass is blocked returns
    within its grace period and never joins the pass's thread on the event loop; the pass ends alone and the awaiting
    caller gets its result. Before, `stop` found no loop and no pending task and joined the runner's threads on the
    loop's thread, which blocked the loop until the pass ended."""
    release = threading.Event()
    began: list[threading.Thread] = []

    def blocked(_context: Any) -> None:
        began.append(threading.current_thread())
        release.wait(10)

    runner = JobRunner([], None)

    async def scenario() -> tuple[float, bool]:
        direct = asyncio.create_task(runner.run_once(Job("test.direct", 3600, blocked)))
        deadline = time.monotonic() + 5
        while not began and time.monotonic() < deadline:
            await asyncio.sleep(0.005)
        assert began, "the direct pass never began"
        timer = threading.Timer(2.0, release.set)  # a joined stop would return only after this
        timer.start()
        try:
            started = time.monotonic()
            await runner.stop(grace_seconds=0.1)
            took = time.monotonic() - started
        finally:
            release.set()
            timer.cancel()
        return took, await direct

    took, done = asyncio.run(scenario())
    assert took < 1.0, f"the stop blocked the loop for {took:.2f} s"
    assert done is True
    assert wait_until_gone(began) == []


def test_a_direct_pass_admitted_after_the_stop_leaves_no_thread() -> None:
    """With one worker a direct `run_once(a)` blocks and `run_once(b)` waits for admission; the stop returns at once.
    Both callers get their pass: once `a` ends, `b` is admitted and runs on threads made after the stop, and the last
    direct pass after the stop ends those threads, so the stopped runner keeps none without a second stop. Before, the
    executor `b` made stayed with an idle thread."""
    release = threading.Event()
    began: list[threading.Thread] = []
    order: list[str] = []

    def blocked(_context: Any) -> None:
        began.append(threading.current_thread())
        order.append("a")
        release.wait(10)

    def quick(_context: Any) -> None:
        began.append(threading.current_thread())
        order.append("b")

    first, second = Job("test.after.a", 3600, blocked), Job("test.after.b", 3600, quick)
    runner = JobRunner([first, second], None, workers=1)

    async def scenario() -> tuple[float, list[bool]]:
        deadline = time.monotonic() + 5
        try:
            blocking = asyncio.create_task(runner.run_once(first))
            while not began and time.monotonic() < deadline:
                await asyncio.sleep(0.005)
            assert began, "the pass of a never began"
            waiting = asyncio.create_task(runner.run_once(second))
            while not runner._waiters and time.monotonic() < deadline:
                await asyncio.sleep(0.005)
            assert runner._waiters, "b never waited for admission"
            started = time.monotonic()
            await runner.stop(grace_seconds=0.1)
            took = time.monotonic() - started
        finally:
            release.set()
        return took, list(await asyncio.gather(blocking, waiting))

    took, outcomes = asyncio.run(scenario())
    assert took < 1.0, f"the stop waited {took:.2f} s for the direct passes"
    assert outcomes == [True, True]
    assert order == ["a", "b"]
    assert runner._executor is None, "the threads made for b after the stop were not ended"
    assert wait_until_gone(began) == []
    assert began[0] is not began[1]  # b ran on threads made after the stop


def test_a_direct_pass_queued_after_the_stop_is_never_cancelled(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same order, with the thread made for `b` held before it takes `b`'s pass until `a`'s caller has ended,
    cleanup included (as a slow thread start can hold it). Ending `a` wakes `b`, which hands its pass to threads made
    after the stop; the end of `a`'s caller must neither cancel that queued pass nor retire `b`'s threads: only the
    last direct pass retires them. Before, `a`'s caller shut `b`'s threads down with `cancel_futures=True`, and `b`
    never ran: its caller got a `CancelledError` nobody asked for."""
    release = threading.Event()
    a_done = threading.Event()
    stopped = threading.Event()
    began: list[threading.Thread] = []
    order: list[str] = []

    def entry() -> None:
        if stopped.is_set():  # only the threads made after the stop wait
            assert a_done.wait(10), "a's caller never ended"

    def threads(*args: Any, **kwargs: Any) -> ThreadPoolExecutor:
        return ThreadPoolExecutor(*args, initializer=entry, **kwargs)

    monkeypatch.setattr(job_runner, "ThreadPoolExecutor", threads)

    def blocked(_context: Any) -> None:
        began.append(threading.current_thread())
        order.append("a")
        release.wait(10)

    def quick(_context: Any) -> None:
        began.append(threading.current_thread())
        order.append("b")

    first, second = Job("test.queued.a", 3600, blocked), Job("test.queued.b", 3600, quick)
    runner = JobRunner([first, second], None, workers=1)

    async def scenario() -> list[object]:
        deadline = time.monotonic() + 5
        try:
            blocking = asyncio.create_task(runner.run_once(first))
            blocking.add_done_callback(lambda _task: a_done.set())
            while not began and time.monotonic() < deadline:
                await asyncio.sleep(0.005)
            assert began, "the pass of a never began"
            waiting = asyncio.create_task(runner.run_once(second))
            while not runner._waiters and time.monotonic() < deadline:
                await asyncio.sleep(0.005)
            assert runner._waiters, "b never waited for admission"
            await runner.stop(grace_seconds=0.1)
            stopped.set()
        finally:
            release.set()
        return list(await asyncio.gather(blocking, waiting, return_exceptions=True))

    outcomes = asyncio.run(scenario())
    assert outcomes == [True, True], "a direct pass was lost"
    assert order == ["a", "b"]
    assert runner._executor is None, "the threads made for b after the stop were not ended"
    assert wait_until_gone(began) == []


def test_three_direct_passes_beside_a_stop_all_run_once() -> None:
    """With one worker a direct `run_once(x)` blocks, `run_once(a)` and `run_once(b)` wait for admission, the stop
    returns and `x` is released: every call returns True, every pass ran once and no thread is left. Before, the end
    of `a`'s caller ended the threads `b` had just been handed to, and `run_once(b)` raised `CancelledError`."""
    release = threading.Event()
    began: list[threading.Thread] = []
    order: list[str] = []

    def run(name: str) -> Callable[[Any], None]:
        def pass_(_context: Any) -> None:
            began.append(threading.current_thread())
            order.append(name)
            if name == "x":
                release.wait(10)

        return pass_

    jobs = [Job(f"test.three.{name}", 3600, run(name)) for name in ("x", "a", "b")]
    runner = JobRunner([], None, workers=1)

    async def scenario() -> list[object]:
        deadline = time.monotonic() + 5
        try:
            calls = [asyncio.create_task(runner.run_once(jobs[0]))]
            while not began and time.monotonic() < deadline:
                await asyncio.sleep(0.005)
            assert began, "the pass of x never began"
            calls += [asyncio.create_task(runner.run_once(job)) for job in jobs[1:]]
            while len(runner._waiters) < 2 and time.monotonic() < deadline:
                await asyncio.sleep(0.005)
            assert len(runner._waiters) == 2, "a and b did not both wait for admission"
            await runner.stop(grace_seconds=0.05)
        finally:
            release.set()
        return list(await asyncio.gather(*calls, return_exceptions=True))

    assert asyncio.run(scenario()) == [True, True, True], "a direct pass was lost"
    assert sorted(order) == ["a", "b", "x"]
    assert order[0] == "x"
    assert runner._executor is None
    assert wait_until_gone(began) == []


def test_the_stop_never_cancels_a_direct_pass_still_queued(monkeypatch: pytest.MonkeyPatch) -> None:
    """A direct pass admitted before the stop may still wait in the threads' queue (a thread that has not taken it
    yet; here the runner's threads are one fewer than its admissions, so the second pass waits behind the first). The
    stop ends the threads without cancelling it: it runs once the first pass ended, and no thread is left. Before, the
    stop shut the threads down with `cancel_futures=True` and `run_once` raised `CancelledError`."""
    release = threading.Event()
    began: list[threading.Thread] = []
    order: list[str] = []

    def one_thread(*_args: Any, **kwargs: Any) -> ThreadPoolExecutor:
        return ThreadPoolExecutor(1, thread_name_prefix=kwargs["thread_name_prefix"])

    monkeypatch.setattr(job_runner, "ThreadPoolExecutor", one_thread)

    def blocked(_context: Any) -> None:
        began.append(threading.current_thread())
        order.append("x")
        release.wait(10)

    def quick(_context: Any) -> None:
        began.append(threading.current_thread())
        order.append("a")

    first, second = Job("test.queued.x", 3600, blocked), Job("test.queued.y", 3600, quick)
    runner = JobRunner([], None, workers=2)

    async def scenario() -> list[object]:
        deadline = time.monotonic() + 5
        try:
            blocking = asyncio.create_task(runner.run_once(first))
            while not began and time.monotonic() < deadline:
                await asyncio.sleep(0.005)
            assert began, "the pass of x never began"
            queued = asyncio.create_task(runner.run_once(second))
            while len(runner._passes) < 2 and time.monotonic() < deadline:
                await asyncio.sleep(0.005)
            assert len(runner._passes) == 2, "the second pass was not handed over"
            assert order == ["x"], "the second pass did not wait in the queue"
            await runner.stop(grace_seconds=0.05)
        finally:
            release.set()
        return list(await asyncio.gather(blocking, queued, return_exceptions=True))

    assert asyncio.run(scenario()) == [True, True], "the stop cancelled a queued direct pass"
    assert order == ["x", "a"]
    assert runner._executor is None
    assert wait_until_gone(began) == []


def test_a_hand_over_the_threads_refuse_frees_its_slot(caplog: pytest.LogCaptureFixture) -> None:
    """Threads that refuse a pass (as a shut down executor does) make the pass fail like a failing job (logged, False)
    and free the slot its admission reserved, so the next pass of the job is admitted."""

    class Refusing(ThreadPoolExecutor):
        def submit(self, *_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("cannot schedule new futures after shutdown")

    runs: list[int] = []
    job = Job("test.refused", 3600, lambda _context: runs.append(1))
    runner = JobRunner([job], None, workers=1)
    runner._executor = Refusing(max_workers=1)
    assert asyncio.run(runner.run_once(job)) is False
    assert "job test.refused failed" in caplog.text
    assert runner._passes == {}
    runner._end_threads(wait=True)
    assert asyncio.run(runner.run_once(job)) is True  # on threads of its own again
    asyncio.run(runner.stop())
    assert runs == [1]
    assert runner._executor is None


def test_the_admission_reserves_its_slot_before_the_hand_over() -> None:
    """Two event loops on two threads share one runner of one worker. The first caller is admitted and is held between
    its admission and its hand-over to the threads (as a thread switch can hold it); the second caller is not admitted
    meanwhile but waits until the first pass ended, because the admission reserves the first pass's slot under the
    lock. Before, the check and the hand-over were apart, so the second caller was admitted in that gap."""
    entered = threading.Event()
    proceed = threading.Event()
    lock = threading.Lock()
    order: list[str] = []
    began: list[threading.Thread] = []

    class Held(JobRunner):
        def _submit(self, slot: Any, job: Job, context: Any) -> Any:
            if threading.current_thread().name == "caller-a":
                entered.set()
                proceed.wait(10)
            return super()._submit(slot, job, context)

    def run(name: str) -> Callable[[Any], None]:
        def pass_(_context: Any) -> None:
            with lock:
                began.append(threading.current_thread())
                order.append(name)

        return pass_

    jobs = [Job("test.gap.a", 3600, run("a")), Job("test.gap.b", 3600, run("b"))]
    runner = Held(jobs, None, workers=1)
    outcomes: dict[str, bool] = {}

    def call(job: Job, key: str) -> None:
        outcomes[key] = asyncio.run(runner.run_once(job))

    caller_a = threading.Thread(target=call, args=(jobs[0], "a"), name="caller-a")
    caller_b = threading.Thread(target=call, args=(jobs[1], "b"), name="caller-b")
    try:
        caller_a.start()
        assert entered.wait(5), "a was never admitted"
        caller_b.start()
        deadline = time.monotonic() + 2
        while not runner._waiters and caller_b.is_alive() and time.monotonic() < deadline:
            time.sleep(0.005)
        b_waited = len(runner._waiters) == 1
        b_ran_first = order == ["b"]
    finally:
        proceed.set()
        caller_a.join(10)
        caller_b.join(10)
        asyncio.run(runner.stop())
    assert not b_ran_first, "b was admitted while a held its admission"
    assert b_waited, "b did not wait for the slot a was admitted to"
    assert outcomes == {"a": True, "b": True}
    assert order == ["a", "b"]
    assert wait_until_gone(began) == []


class PurgeContext:
    def __init__(self, pool: ConnectionPool[psycopg.Connection[Any]], clock: FixedClock) -> None:
        self.pool = pool
        self.clock = clock


def test_nonce_purge_job(hub_pool: ConnectionPool[psycopg.Connection[Any]], clock: FixedClock) -> None:
    assert [job.name for job in HTTP_JOBS] == ["request_nonce.purge"]
    assert insert_nonce(hub_pool, "platform-root", "n1", FIXED_NOW)
    assert insert_nonce(hub_pool, "platform-root", "n2", FIXED_NOW + timedelta(seconds=100))
    assert not insert_nonce(hub_pool, "platform-root", "n1", FIXED_NOW + timedelta(seconds=10))
    clock.advance(650)
    assert purge_request_nonces(PurgeContext(hub_pool, clock)) == 1
    assert purge_request_nonces(PurgeContext(hub_pool, clock)) == 0
    with hub_pool.connection() as connection:
        assert connection.execute("SELECT nonce FROM hub.request_nonce").fetchall() == [("n2",)]
    # the purged nonce leaves no copy (decision B, migration 20261214164822_narrow_archives)
    assert archived(hub_pool, "request_nonce") == []


# Signals.


@pytest.fixture
def restore_signals() -> Iterator[None]:
    yield
    signals.configure()


def test_emit_delivers_ids_after_commit_to_every_subscriber(
    restore_signals: None, caplog: pytest.LogCaptureFixture
) -> None:
    seen: list[tuple[str, dict[str, Any]]] = []

    def record(name: str, ids: Any) -> None:
        seen.append((name, dict(ids)))

    def broken(_name: str, _ids: Any) -> None:
        raise RuntimeError("subscriber bug")

    signals.configure({"task.state": [broken, record], "other.thing": [record]})
    task = uuid7()
    assert signals.emit("task.state", task_id=task, seq=3, state="working") == 1
    assert seen == [("task.state", {"task_id": task, "seq": 3, "state": "working"})]
    assert "subscriber" in caplog.text
    assert signals.emit("nobody.listens", x=1) == 0


@pytest.mark.parametrize(
    ("name", "ids"),
    [
        ("NoDots", {}),
        ("task.state", {"Bad": 1}),
        ("task.state", {"flag": True}),
        ("task.state", {"title": "a prompt with spaces"}),
        ("task.state", {"value": 1.5}),
    ],
)
def test_emit_refuses_content(name: str, ids: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="signal"):
        signals.emit(name, **ids)


def test_subscriber_collection_rules() -> None:
    def subscriber(_name: str, _ids: Any) -> None: ...

    merged = signals.collect([("a", {"x.y": [subscriber]}), ("b", {"x.y": (subscriber,), "z.w": []})])
    assert merged == {"x.y": (subscriber, subscriber), "z.w": ()}
    for found, message in (
        ([("a", [subscriber])], "must be a mapping"),
        ([("a", {"bad": [subscriber]})], "lower-case dotted"),
        ([("a", {"x.y": [1]})], "must be callable"),
    ):
        with pytest.raises(RegistryError, match=message):
            signals.collect(found)


def test_subscribers_are_discovered_on_first_use(restore_signals: None) -> None:
    signals._state.clear()
    found = signals.subscribers()
    discovered = [
        subscriber for _area, value in discover(SIGNAL_SUBSCRIBERS) for subscriber in value.get("log.appended", ())
    ]
    assert list(found["log.appended"]) == discovered != []
    assert signals.emit("signals.unused", event_id=UUID(int=1)) == 0


# Live publishing interface.


def test_memory_publisher() -> None:
    fake = MemoryPublisher()
    previous = set_publisher(fake)
    try:
        assert current_publisher() is fake
        org = uuid7()
        publish(Audience("org", org), "task", {"task_id": "t1"})
        assert fake.items() == [Published(Audience("org", org), "task", {"task_id": "t1"})]
        fake.clear()
        assert fake.items() == []
    finally:
        set_publisher(previous)
