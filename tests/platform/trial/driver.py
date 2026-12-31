"""The driver of a trial: one heap of events in virtual time and the hub's jobs at their own intervals.

`Driver.run` takes the earliest event, moves the clock to it and runs it, so nothing waits in real time and one seed
gives one order. A job begins as in the hub's runner (`agent_hub.jobs.runner`): after its initial delay and its start
offset, then its interval after each pass; a wakeable job also at once after `agent_hub.jobs.wake`, and a wake while it
runs brings the next pass right after it. A pass takes no virtual time; its real duration is measured.

This version runs one event after another. What only two passes at once can show it does not show.
"""

from __future__ import annotations

import heapq
import itertools
import time
import traceback
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from agent_hub.jobs import Job
from agent_hub.jobs import runner as job_runner
from tests.platform.trial.clock import VirtualClock

WOKEN_AGAIN = 0.05
"""The virtual seconds between a pass and the one a wake during it brings, so that the clock moves on."""
KEPT_ERRORS = 20


@dataclass
class Passes:
    """What was measured of one job: the real seconds of each pass and its failures."""

    seconds: list[float] = field(default_factory=list)
    failed: int = 0
    woken: int = 0


@dataclass
class _Loop:
    job: Job
    token: int = 0
    running: bool = False
    again: bool = False


class _Event:
    """The event a wake sets (`agent_hub.jobs.runner._LOOPS`)."""

    def __init__(self, driver: Driver, name: str) -> None:
        self._driver = driver
        self._name = name

    def set(self) -> None:
        self._driver.woken(self._name)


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

    def __init__(self, clock: VirtualClock) -> None:
        self.clock = clock
        self.passes: dict[str, Passes] = {}
        self.errors: list[str] = []
        self.failures: Counter[str] = Counter()
        self.events = 0
        self._heap: list[tuple[float, int, str, Callable[[], object]]] = []
        self._order = itertools.count()
        self._loops: dict[str, _Loop] = {}
        self._run: Callable[[Job], object] = lambda job: job.run(None)

    # --- events ---

    def at(self, elapsed: float, label: str, work: Callable[[], object]) -> None:
        """Run `work` at `elapsed` virtual seconds after the start, never before now."""
        heapq.heappush(self._heap, (max(elapsed, self.clock.elapsed()), next(self._order), label, work))

    def after(self, seconds: float, label: str, work: Callable[[], object]) -> None:
        self.at(self.clock.elapsed() + seconds, label, work)

    def every(self, seconds: float, label: str, work: Callable[[], object], first: float = 0.0) -> None:
        """Run `work` every `seconds`, the first time after `first`."""

        def again() -> None:
            work()
            self.after(seconds, label, again)

        self.after(first, label, again)

    def run(self, until: float, done: Callable[[], bool]) -> bool:
        """Run events until `done` or the virtual time `until`; whether `done` held."""
        while self._heap and self._heap[0][0] <= until:
            when, _, label, work = heapq.heappop(self._heap)
            self.clock.move_to(when)
            self.events += 1
            try:
                work()
            except Exception:  # an actor's or a job's failure is a finding of the trial, and the trial goes on
                self.failed(label)
            if done():
                return True
        return done()

    def failed(self, label: str) -> None:
        """Keep the exception that is handled now under `label`."""
        self.failures[label] += 1
        if len(self.errors) < KEPT_ERRORS:
            self.errors.append(f"{self.clock.elapsed():.0f}s {label}: {traceback.format_exc(limit=-6)}")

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
            self.passes.setdefault(job.name, Passes())
            self._due(job.name, job.initial_delay_seconds + places.get(job.name, 0.0))
            if job.wakeable:
                with job_runner._LOOPS_LOCK:
                    job_runner._LOOPS[job.name] = (loop, _Event(self, job.name))  # type: ignore[assignment]

    def stop_jobs(self) -> None:
        with job_runner._LOOPS_LOCK:
            for name in self._loops:
                job_runner._LOOPS.pop(name, None)
        self._loops = {}

    def woken(self, name: str) -> None:
        """A wake of the job `name`: its next pass begins now, or right after the one that runs."""
        loop = self._loops.get(name)
        if loop is None:
            return
        self.passes[name].woken += 1
        if loop.running:
            loop.again = True
        else:
            self._due(name, 0.0)

    def _due(self, name: str, seconds: float) -> None:
        """The next pass of the job is due in `seconds`; an earlier appointment of it no longer counts."""
        loop = self._loops[name]
        loop.token += 1
        token = loop.token
        self.after(seconds, f"job {name}", lambda: self._pass(loop, token))

    def _pass(self, loop: _Loop, token: int) -> None:
        name = loop.job.name
        if loop.token != token or self._loops.get(name) is not loop:
            return
        loop.running, loop.again = True, False
        began = time.perf_counter()
        try:
            self._run(loop.job)
        except Exception:
            self.passes[name].failed += 1
            self.failed(f"job {name}")
        finally:
            self.passes[name].seconds.append(time.perf_counter() - began)
            loop.running = False
            if self._loops.get(name) is loop:  # a restart inside the pass ended this loop
                self._due(name, WOKEN_AGAIN if loop.again else loop.job.interval_seconds)
