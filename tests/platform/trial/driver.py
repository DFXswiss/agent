"""The driver of a trial: one heap of events in virtual time and the hub's jobs at their own intervals.

`Driver.run` takes the earliest event, moves the clock to it and runs it, so nothing waits in real time. A job begins as
in the hub's runner (`agent_hub.jobs.runner`): after its initial delay and its start offset, then its interval after
each pass; a wakeable job also at once after `agent_hub.jobs.wake`, and a wake while it runs brings the next pass right
after it. A pass takes no virtual time (`actors.SIMPLIFIED`); its real duration is measured and judged against the job's
interval (`invariants`).

With more than one worker the passes due within `TOGETHER` run at once on so many threads, as the hub's runner runs
them, never two of one job; the devices' calls due in that span run beside them. The actors' own events still run one
after another. With one worker everything does, and one seed gives exactly one order.

`die` ends the hub's process inside a pass: the pass stops where it stands and `on_death` starts the hub again.
"""

from __future__ import annotations

import contextvars
import functools
import heapq
import itertools
import threading
import time
import traceback
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from agent_hub.jobs import Job
from agent_hub.jobs import runner as job_runner
from tests.platform.trial.clock import VirtualClock

WOKEN_AGAIN = 0.05
"""The virtual seconds between a pass and the one a wake during it brings, so that the clock moves on."""
TOGETHER = 1.0
"""The virtual seconds within which the passes due run at once: passes of the hub take up to about that long."""
JOB = "job "
BESIDE = frozenset({"poll", "hinted"})
"""The events of the devices that run beside the passes (module docstring)."""
KEPT_ERRORS = 20
IN_PASS: contextvars.ContextVar[bool] = contextvars.ContextVar("trial_in_pass", default=False)


class Died(BaseException):
    """The hub's process ended here; no handler of `Exception` in the hub sees it, as none sees the end of a process."""


@dataclass
class Passes:
    """What was measured of one job: the real seconds of each pass and its failures."""

    seconds: list[float] = field(default_factory=list)
    failed: int = 0
    woken: int = 0
    interval: float = 0.0
    """The seconds between two passes the job asks for."""


@dataclass
class _Loop:
    job: Job
    token: int = 0
    running: bool = False
    again: bool = False


class _Event:
    """The event a wake sets (`agent_hub.jobs.runner._LOOPS`). It belongs to one loop, as in the hub: a delayed wake of
    a hub that ended wakes nothing in the one after it."""

    def __init__(self, driver: Driver, loop: _Loop) -> None:
        self._driver = driver
        self._loop = loop

    def set(self) -> None:
        self._driver.woken(self._loop)


class _EventLoop:
    """The part of an event loop `agent_hub.jobs.wake` uses, in virtual time."""

    def __init__(self, driver: Driver) -> None:
        self._driver = driver

    def call_soon_threadsafe(self, work: Callable[..., object], *args: Any) -> None:
        work(*args)

    def call_later(self, after: float, work: Callable[[], object]) -> None:
        self._driver.after(after, "wake", work)


class Driver:
    """The heap and the jobs (module docstring)."""

    def __init__(self, clock: VirtualClock, workers: int = 1) -> None:
        self.clock = clock
        self.workers = workers
        self.passes: dict[str, Passes] = {}
        self.errors: list[str] = []
        self.failures: Counter[str] = Counter()
        self.failed_at: list[tuple[float, str]] = []
        """The first failure of each label with its time."""
        self.events = 0
        self.most_at_once = 0
        """The most passes that really ran at one moment."""
        self._active = 0
        self.deaths = 0
        self.on_death: Callable[[], object] = lambda: None
        self.on_events: Callable[[Collection[str]], object] = lambda _labels: None
        """Told the labels of the events that just ran, before the clock moves on."""
        self.on_pass: Callable[[str, float], object] = lambda _job, _seconds: None
        """Told the job and the real seconds of each pass that ended, as `passes` keeps them."""
        self._dead = False
        self._heap: list[tuple[float, int, str, Callable[[], object]]] = []
        self._order = itertools.count()
        self._loops: dict[str, _Loop] = {}
        self._run: Callable[[Job], object] = lambda job: job.run(None)
        self._lock = threading.RLock()
        self._pool = ThreadPoolExecutor(workers, thread_name_prefix="trial-job") if workers > 1 else None

    # --- events ---

    def at(self, elapsed: float, label: str, work: Callable[[], object]) -> None:
        """Run `work` at `elapsed` virtual seconds after the start, never before now; on any thread."""
        with self._lock:
            heapq.heappush(self._heap, (max(elapsed, self.clock.elapsed()), next(self._order), label, work))

    def after(self, seconds: float, label: str, work: Callable[[], object]) -> None:
        """Run `work` in `seconds`, never before the hub's own clock has reached that time (`VirtualClock.due`)."""
        self.at(self.clock.due(seconds), label, work)

    def every(self, seconds: float, label: str, work: Callable[[], object], first: float = 0.0) -> None:
        """Run `work` every `seconds`, the first time after `first`."""

        def again() -> None:
            try:
                work()
            finally:
                self.after(seconds, label, again)

        self.after(first, label, again)

    def run(self, until: float, done: Callable[[], bool]) -> bool:
        """Run events until `done` or the virtual time `until`; whether `done` held."""
        while self._heap and self._heap[0][0] <= until:
            found = self._next(until)
            self.clock.move_to(found[-1][0])
            self.events += len(found)
            waiting: list[Future[None]] = []
            for _when, _place, label, work in found:
                if self._pool is not None and label.startswith(JOB):
                    waiting.append(self._pool.submit(self._one, label, work))
            for _when, _place, label, work in found:
                if self._pool is None or not label.startswith(JOB):
                    self._one(label, work)
            for one in waiting:
                one.result()
            if self._dead:
                self._dead = False
                self.deaths += 1
                self._one("death", self.on_death)
            self._one("look", functools.partial(self.on_events, {one[2] for one in found}))
            if done():
                return True
        return done()

    def observe(self, seconds: float, cut: Callable[[], bool]) -> tuple[float, int]:
        """Go on for `seconds` more; how many of them were not observed, because `cut` ended it before, and how many
        events that were due in them did not run. Once nothing is due in them any more, all were observed. The clock
        already stands at the end while other events of that very moment still wait, so only their number says it."""
        until = self.clock.elapsed() + seconds
        self.run(until, cut)
        with self._lock:
            pending = sum(one[0] <= until for one in self._heap)
        return (max(0.0, until - self.clock.elapsed()) if pending else 0.0), pending

    def _next(self, until: float) -> list[tuple[float, int, str, Callable[[], object]]]:
        """The earliest event, and with it - when it is a pass and there are threads - those that run beside it."""
        with self._lock:
            found = [heapq.heappop(self._heap)]
            if self._pool is None or not found[0][2].startswith(JOB):
                return found
            end = min(until, found[0][0] + TOGETHER)
            while self._heap and self._heap[0][0] <= end:
                label = self._heap[0][2]
                if not label.startswith(JOB) and label not in BESIDE:
                    break
                found.append(heapq.heappop(self._heap))
            return found

    def _one(self, label: str, work: Callable[[], object]) -> None:
        try:
            work()
        except Exception:  # an actor's or a job's failure is a finding of the trial, and the trial goes on
            self.failed(label)

    def failed(self, label: str) -> None:
        """Keep the exception that is handled now under `label`."""
        with self._lock:
            if label not in self.failures:
                self.failed_at.append((self.clock.elapsed(), label))
            self.failures[label] += 1
            if len(self.errors) < KEPT_ERRORS:
                self.errors.append(f"{self.clock.elapsed():.0f}s {label}: {traceback.format_exc(limit=-6)}")

    def die(self) -> None:
        """End the hub's process here, inside a pass (`IN_PASS`); outside of one nothing happens."""
        if IN_PASS.get():
            self._dead = True
            raise Died

    # --- jobs ---

    def start_jobs(
        self, jobs: Iterable[Job], run: Callable[[Job], object], offsets: Mapping[str, float] | None = None
    ) -> None:
        """Start a loop per job, as the hub's start does; the loops of a hub before it are ended (`stop_jobs`)."""
        self.stop_jobs()
        found = list(jobs)
        places = job_runner.spread_offsets(found) if offsets is None else offsets
        self._run = run
        loop = _EventLoop(self)
        for job in found:
            self._loops[job.name] = _Loop(job)
            self.passes.setdefault(job.name, Passes()).interval = job.interval_seconds
            self._due(job.name, job.initial_delay_seconds + places.get(job.name, 0.0))
            if job.wakeable:
                with job_runner._LOOPS_LOCK:
                    event = _Event(self, self._loops[job.name])
                    job_runner._LOOPS[job.name] = (loop, event)  # type: ignore[assignment]

    def stop_jobs(self) -> None:
        with job_runner._LOOPS_LOCK:
            for name in self._loops:
                job_runner._LOOPS.pop(name, None)
        self._loops = {}

    def close(self) -> None:
        """End the loops and the threads."""
        self.stop_jobs()
        if self._pool is not None:
            self._pool.shutdown()

    def woken(self, loop: _Loop) -> None:
        """A wake of the job of `loop`: its next pass begins now, or right after the one that runs; nothing happens once
        the loop ended (`stop_jobs`)."""
        name = loop.job.name
        with self._lock:
            if self._loops.get(name) is not loop:
                return
            self.passes[name].woken += 1
            if loop.running:
                loop.again = True
            else:
                self._due(name, 0.0)

    def _due(self, name: str, seconds: float) -> None:
        """The next pass of the job is due in `seconds`; an earlier appointment of it no longer counts."""
        with self._lock:
            loop = self._loops[name]
            loop.token += 1
            token = loop.token
            self.after(seconds, f"{JOB}{name}", lambda: self._pass(loop, token))

    def _pass(self, loop: _Loop, token: int) -> None:
        name = loop.job.name
        with self._lock:
            if loop.token != token or loop.running or self._loops.get(name) is not loop:
                return
            loop.running, loop.again = True, False
            self._active += 1
            self.most_at_once = max(self.most_at_once, self._active)
        mark = IN_PASS.set(True)
        began = time.perf_counter()
        try:
            self._run(loop.job)
        except Died:
            pass  # `run` starts the hub again
        except Exception:
            self.passes[name].failed += 1
            self.failed(f"{JOB}{name}")
        finally:
            IN_PASS.reset(mark)
            seconds = time.perf_counter() - began
            self.passes[name].seconds.append(seconds)
            self.on_pass(name, seconds)
            with self._lock:
                self._active -= 1
                loop.running = False
                if self._loops.get(name) is loop:  # a restart inside the pass ended this loop
                    self._due(name, WOKEN_AGAIN if loop.again else loop.job.interval_seconds)
