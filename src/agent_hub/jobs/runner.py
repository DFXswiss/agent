"""Periodic background jobs of the hub (ADR-027 section 4: `<area>/jobs.py:JOBS`).

A `Job` names a function that takes the `HubContext` and runs in a worker thread every `interval_seconds` (first run
after `initial_delay_seconds`). A job marked `at_start` also runs once in `JobRunner.prepare`, which the app awaits
before it serves the first request (also when the periodic jobs are off); its failure stops the start (KOR-06: the
configuration binding of the budget hook must never be missing while requests are served). A failing periodic run
is logged (no exception text that could carry values is returned anywhere) and the job continues with its next
interval. `JobRunner.stop` ends the loops and waits for running jobs
up to the grace period, so the process shuts down cleanly.

**Threads of their own** (inventory F-PR2196, ADR-1191 section 3): every pass runs on the runner's own pool of
`job_workers()` threads (`agent-hub-job`), never on the event loop's default executor, whose threads serve the
requests (`agent_hub.http.timing.TimedExecutor`). Measured before: while 35 passes of 5 ms or more began within
150 ms of each other, a request of 13 ms in the database waited 155.6 ms for a thread. The pass runs
in a copy of the caller's context, as `asyncio.to_thread` runs it, so `timing.attributed` still names the job as the
owner of its statements. The jobs share the general pool of connections with the requests
(`agent_hub.db.pool.GENERAL_POOL_MAX`), so the runner has at most `JOB_WORKERS_MAX` threads, half of that pool: with
one connection per pass the jobs never hold every connection, as the 12 threads of a host of 8 cores did. The bound
counts every pass that still runs, also one a stop left behind after its grace period, and no job runs two passes at
once (`JobRunner._admit`, which reserves the pass's slot in the same hold of the lock, also for callers on several
event loops). A stopped runner keeps no thread, also after a direct `run_once` that a stop left waiting, and ending
threads never cancels a pass they accepted (`JobRunner._end_threads`). A pass that
holds two connections at once can take more; the bound does not count that, and whether a job does it is not measured.

**Start offset**: the first pass of each loop waits its `initial_delay_seconds` plus an offset of the job's own
(`start_offsets`, by default `spread_offsets`: each job at the free place below the smaller of its interval and the
start window farthest from the passes of the jobs placed before it, the places `OFFSET_STEP_SECONDS` apart), so no two
loops begin together, whatever their intervals. The window (`start_window`) is `OFFSET_WINDOW_MIN_SECONDS` and grows
with the jobs, so a new job needs no delay to find a place. No job starts later than its own interval after its delay,
so a window wider than that does not help it: 65 undelayed jobs that run every 5 s fill the first 5 s. With the 102
registered jobs no two first passes, and no two passes of one interval in phase, are within 76 ms, and never more than
two first passes within 150 ms (halving the widest gap instead cut gaps to 62 ms while wider ones stood elsewhere: three
within 150 ms from the 90th job on). The cadence after the first pass is the one before, the interval after each pass,
so a one-second job starts within its first second and then runs about every second; passes of different durations move
the loops against each other over time as before. Tests that need the first pass at once pass
`start_offsets=no_offsets`.

**Woken by an event** (`Job.wakeable`, `wake`): a wakeable job also begins its next pass at once when the code that
wrote what it works on calls `wake` with its name after the commit, instead of waiting out its interval; its interval
stays as the safety net. A wake while its pass runs is kept: the next pass follows right after it, since the pass may
have read before the write. A wake also ends the delay before the job's first pass. It is memory only and never waits;
without a running loop of the job it does nothing. A job whose wakes can come in a burst names `spacing_seconds`: a
woken pass then begins no earlier than that after the beginning of the pass before it, and every wake until then is that
one pass. The first wake after a quiet time still begins its pass at once.

**An earlier next pass** (`next_pass`): the pass of a wakeable job that knows when its work falls due says so before it
ends, and its loop then waits that long instead of its interval, once. There is no timer beside the loop's own wait, so
however often a job asks, one wait runs; a pass that asks for nothing is followed after its interval. The job's
`spacing_seconds` is the lower bound of such a pass too: one asked for sooner begins that long after the beginning of
the pass that asked.
"""

from __future__ import annotations

import asyncio
import bisect
import contextlib
import contextvars
import itertools
import logging
import math
import re
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from agent_hub.db.pool import GENERAL_POOL_MAX
from agent_hub.http import timing

LOG = logging.getLogger("agent_hub.jobs")
STOP_GRACE_SECONDS = 10.0
OFFSET_WINDOW_MIN_SECONDS = 5.0
"""The smallest start window (`start_window`): it holds 65 places of `OFFSET_STEP_SECONDS` and grows beyond them."""
THREAD_PREFIX = "agent-hub-job"
JOB_WORKERS_MAX = GENERAL_POOL_MAX // 2
"""The most threads of the job runner (`job_workers`): half of the general pool's connections, so that the passes,
one connection each, never hold more than half of them and the other half stays for the requests and the threads of
the process (ADR-1191 section 3)."""


def job_workers() -> int:
    """The threads of the job runner: as many as Python's default executor would have (`timing.default_workers`), at
    most `JOB_WORKERS_MAX`."""
    return max(1, min(timing.default_workers(), JOB_WORKERS_MAX))


_NAME_RE = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*")


@dataclass(frozen=True)
class Job:
    """One periodic job; `run(context)` does one pass."""

    name: str
    interval_seconds: float
    run: Callable[[Any], object]
    initial_delay_seconds: float = 0.0
    at_start: bool = False
    wakeable: bool = False
    """Whether `wake` begins its next pass before its interval ends (module docstring, "Woken by an event")."""
    spacing_seconds: float = 0.0
    """The least time between the beginnings of two passes of a wakeable job, so a burst of wakes is one pass."""
    on_duty: Callable[[], object] | None = None
    """Called each time a lane takes the job, before its next pass (`agent_hub.mirror.lane.Lane.begin`), on another
    thread than the passes, one of which may still run: it only notes that, and neither waits nor fails. This runner
    never calls it."""
    on_halt: Callable[[], object] | None = None
    """What a lane does once no further pass of the job begins there (`agent_hub.mirror.lane`), on the thread of the
    passes: give back what the job keeps between them. This runner never calls it."""

    def __post_init__(self) -> None:
        if _NAME_RE.fullmatch(self.name) is None:
            raise ValueError("a job name is lower-case dotted words")
        if self.interval_seconds <= 0 or self.initial_delay_seconds < 0:
            raise ValueError(f"job {self.name}: the interval must be positive and the delay not negative")
        if self.spacing_seconds < 0 or (self.spacing_seconds > 0 and not self.wakeable):
            raise ValueError(f"job {self.name}: the spacing is not negative and belongs to a wakeable job")


_LOOPS: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Event]] = {}
"""The running loops of the wakeable jobs of this process by the job's name, each with the event that ends its wait."""
_NEXT: dict[str, float] = {}
"""The seconds the running pass of a wakeable job asked its loop to wait at most (`next_pass`), by the job's name."""
_LOOPS_LOCK = threading.Lock()
_WAKES: dict[str, int] = {}
"""How often `wake` was called for each job in this process (`wakes`), under `_LOOPS_LOCK`."""


def wakes(name: str) -> int:
    """How often `wake` was called for the job `name` in this process, with or without a running loop of it. A pass
    cannot see whether a wake or its interval began it; a job whose timed pass is only the safety net of its events
    compares this number from pass to pass to tell what the events brought from what its timer found
    (`agent_hub.webhooks.relay.run_job`)."""
    with _LOOPS_LOCK:
        return _WAKES.get(name, 0)


def wake(name: str, after: float = 0.0) -> bool:
    """Begin the next pass of the wakeable job `name` now, or `after` so many seconds (module docstring, "Woken by an
    event"); on any thread, after the commit of what the pass is to read. Whether a loop of the job runs in this
    process."""
    with _LOOPS_LOCK:
        _WAKES[name] = _WAKES.get(name, 0) + 1
        found = _LOOPS.get(name)
    if found is None:
        return False
    loop, woken = found
    try:
        if after > 0:
            loop.call_soon_threadsafe(loop.call_later, after, woken.set)
        else:
            loop.call_soon_threadsafe(woken.set)
    except RuntimeError:  # the loop closed meanwhile: the process ends
        return False
    return True


def next_pass(name: str, seconds: float) -> None:
    """From within a pass of the wakeable job `name`: its next pass begins `seconds` after this one ends, a negative
    number as 0, but never later than its interval after that end and never earlier than its `spacing_seconds` after
    the beginning of this pass (module docstring, "An earlier next pass"). A wake meanwhile begins it sooner, within the
    same spacing. The last call of the pass counts, for that one wait. Without a running loop of the job it does
    nothing."""
    with _LOOPS_LOCK:
        if name in _LOOPS:
            _NEXT[name] = max(0.0, seconds)


def check_jobs(jobs: Iterable[object]) -> list[Job]:
    """The discovered jobs; refuses a non-job item and a name used twice."""
    found: list[Job] = []
    for job in jobs:
        if not isinstance(job, Job):
            raise TypeError("JOBS must contain Job values")
        if any(other.name == job.name for other in found):
            raise ValueError(f"job {job.name} is registered twice")
        found.append(job)
    return found


OFFSET_STEP_SECONDS = 1 / 13
"""The distance of the places of `spread_offsets`, 76.9 ms: more than half of 150 ms, so never three first passes
begin within 150 ms while a place is free."""


def _distance(points: Sequence[float], place: float) -> float:
    """The distance from `place` to the nearest of the sorted `points`; infinite without a point."""
    at = bisect.bisect_left(points, place)
    return min((abs(place - point) for point in points[max(at - 1, 0) : at + 1]), default=math.inf)


def _place(jobs: Sequence[Job], window: float) -> tuple[dict[str, float], int]:
    """The offsets of the jobs in this start window (`spread_offsets`), and how many found no free place although
    their interval is longer than the window: a wider one has a place for them."""
    placed: list[tuple[float, float]] = []  # (interval, first pass) of the jobs placed so far
    offsets: dict[str, float] = {}
    left = 0

    def order(job: Job) -> tuple[float, float, float, str]:
        return (min(job.interval_seconds, window), job.initial_delay_seconds, job.interval_seconds, job.name)

    for job in sorted(jobs, key=order):
        interval, delay = job.interval_seconds, job.initial_delay_seconds
        points: list[float] = []  # the passes of the placed jobs, relative to this job's delay
        for other, first in placed:
            if other == interval:
                phase = (first - delay) % interval
                points += [phase - interval, phase, phase + interval]
            points.append(first - delay)
        points.sort()
        edge = min(interval, window) * (1 - 1 / 4096)  # the last point of the job's window
        places = [number * OFFSET_STEP_SECONDS for number in range(int(edge / OFFSET_STEP_SECONDS) + 1)]
        candidates = [c for c in places if _distance(points, c) > OFFSET_STEP_SECONDS - 1e-9]
        if not candidates and interval > window:
            left += 1
            continue
        if not candidates:  # every place within its interval is taken: halve the widest gap
            inside = [point for point in points if 0 <= point <= edge]
            candidates = [0.0, edge, *((a + b) / 2 for a, b in itertools.pairwise([0.0, *inside, edge]))]
        offset = max(candidates, key=lambda c: (round(_distance(points, c), 9), -c))
        placed.append((interval, delay + offset))
        offsets[job.name] = offset
    return offsets, left


def _spread(jobs: Sequence[Job]) -> tuple[float, dict[str, float]]:
    """The start window of the jobs and their offsets in it (`start_window`, `spread_offsets`)."""
    more = 0
    while True:
        window = OFFSET_WINDOW_MIN_SECONDS + more * OFFSET_STEP_SECONDS
        offsets, left = _place(jobs, window)
        if not left:
            return window, offsets
        more += left


def start_window(jobs: Sequence[Job]) -> float:
    """The start window of these jobs in seconds: `OFFSET_WINDOW_MIN_SECONDS`, and one place of `OFFSET_STEP_SECONDS`
    more for each job that finds none in it. So it grows by one place for each job without a delay beyond 65; a delayed
    job that begins inside it takes a place there too."""
    return _spread(jobs)[0]


def spread_offsets(jobs: Sequence[Job]) -> dict[str, float]:
    """The start offset of each job (module docstring), below the smaller of its interval and `start_window`.
    The jobs are placed one after the other, those with the shortest interval first and, among those the whole window
    is open to, the ones with the shortest delay first; each takes the place of its window, a multiple of
    `OFFSET_STEP_SECONDS`, farthest from the jobs placed before it: from their first passes (`initial_delay_seconds`
    plus offset) and, for a job of the same interval, also from their later passes (the first pass plus whole
    intervals). A place nearer than one step to such a pass is taken; when every place is taken the window grows, and
    only a job whose own interval ends before the window goes to the middle of the widest gap. So no two jobs share a
    first pass, whatever their intervals, and the jobs of one interval keep apart after it. The same jobs get the same
    offsets in every process."""
    return _spread(jobs)[1]


def no_offsets(jobs: Sequence[Job]) -> dict[str, float]:
    """No start offset: each first pass after `initial_delay_seconds` alone (tests)."""
    return dict.fromkeys((job.name for job in jobs), 0.0)


class JobRunner:
    """Runs every job in its own loop on the running event loop, each pass on the runner's own threads."""

    def __init__(
        self,
        jobs: Iterable[Job],
        context: Any,
        *,
        workers: int | None = None,
        start_offsets: Callable[[Sequence[Job]], Mapping[str, float]] = spread_offsets,
    ) -> None:
        self.jobs = list(jobs)
        self._context = context
        self._stop = asyncio.Event()
        self._tasks: list[asyncio.Task[None]] = []
        self.workers = job_workers() if workers is None else workers
        self.offsets = dict(start_offsets(self.jobs))
        self._executor: ThreadPoolExecutor | None = None
        self._passes: dict[Future[object], str] = {}
        """Every pass handed to the threads that has not ended, of a loop or of a direct `run_once`, with its job's
        name; it outlives the threads that run it (`_end_threads`), so `_admits` counts it across generations."""
        self._waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []
        """The passes that wait to be admitted (`_admit`), woken when a pass ends or the runner stops."""
        self._passes_lock = threading.Lock()  # a pass leaves the set on its own thread
        self._stopped = False
        """True from the end of a `stop` until the next `start` (under `_passes_lock`): threads made meanwhile (for a
        direct `run_once`) are ended by the last direct pass (`_direct_ended`)."""
        self._direct = 0
        """The direct passes (`run_once`) from their call to their end, waiting for admission included (under
        `_passes_lock`)."""

    @property
    def executor(self) -> ThreadPoolExecutor:
        """The runner's threads, made at the first pass (and again after a stop)."""
        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix=THREAD_PREFIX)
        return self._executor

    async def run_once(self, job: Job) -> bool:
        """One pass of `job` on the runner's threads, in a copy of this context with the job as the owner of its
        statements (`agent_hub.http.timing.attributed`), once `_admit` lets it in; False when it failed (logged)."""
        return await self._pass(job, stoppable=False)

    async def _pass(self, job: Job, *, stoppable: bool) -> bool:
        """`run_once`; a loop's pass (`stoppable`) that waits to be admitted gives up when the runner stops (False).
        The last direct pass that ends after a stop, with no start since, ends the threads made after the stop
        (`_direct_ended`), so a stopped runner keeps no thread."""
        if not stoppable:
            with self._passes_lock:
                self._direct += 1
        try:
            slot = await self._admit(job, stoppable=stoppable)
            if slot is None:
                return False
            with timing.attributed(job.name):
                context = contextvars.copy_context()
                future = self._submit(slot, job, context)
                future.add_done_callback(self._ended)
                await asyncio.wrap_future(future)
        except Exception:
            LOG.error("job %s failed", job.name, exc_info=True)
            return False
        finally:
            if not stoppable:
                self._direct_ended()
        return True

    def _direct_ended(self) -> None:
        """A direct pass ended: the last one after a stop ends the runner's threads. An earlier one never does, since
        a direct pass it woke may have handed its pass to those threads already (`_ended` wakes it first)."""
        with self._passes_lock:
            self._direct -= 1
            last = self._direct == 0 and self._stopped
        if last:
            self._end_threads(wait=True)  # joins only when no pass runs, so never behind a running pass

    def _submit(self, slot: Future[object], job: Job, context: contextvars.Context) -> Future[object]:
        """Hand the admitted pass to the threads; under the lock its pass's future takes the place of the slot
        `_admit` reserved, so no other caller is admitted in between, also not one of another event loop's thread,
        and the threads it is handed to are the runner's current ones, never ones `_end_threads` took meanwhile. A
        hand-over the threads refuse frees the slot and wakes the waiters."""
        try:
            with self._passes_lock:
                future: Future[object] = self.executor.submit(context.run, job.run, self._context)
                del self._passes[slot]
                self._passes[future] = job.name
        except BaseException:
            self._ended(slot)
            raise
        return future

    def _admits(self, name: str) -> bool:
        """True when a pass of job `name` may begin (under `_passes_lock`): fewer passes run than the runner has
        workers, and no pass of that job runs, counted over every generation of threads. A stop whose grace period
        expired leaves its passes running beside the threads of the next start; without this count the next start
        would run a second pass of a stuck job and more passes at once than `workers`, each with its connection."""
        running = [job for future, job in self._passes.items() if not future.done()]
        return len(running) < self.workers and name not in running

    async def _admit(self, job: Job, *, stoppable: bool) -> Future[object] | None:
        """Wait, without blocking the event loop, until `_admits` lets a pass of `job` in, and reserve its slot in
        `_passes` in the same hold of the lock (a future that is not done until `_submit` replaces it); None when
        `stoppable` and the runner stopped meanwhile. A pass that ends on its thread wakes the waiters (`_ended`)."""
        loop = asyncio.get_running_loop()
        while True:
            if stoppable and self._stop.is_set():
                return None
            woken = asyncio.Event()
            with self._passes_lock:
                if self._admits(job.name):
                    slot: Future[object] = Future()
                    self._passes[slot] = job.name
                    return slot
                waiter = (loop, woken)
                self._waiters.append(waiter)
            try:
                await woken.wait()
            finally:
                with self._passes_lock, contextlib.suppress(ValueError):
                    self._waiters.remove(waiter)

    def _wake(self) -> None:
        """Wake every waiting pass (`_admit`) on its own event loop; called on any thread."""
        with self._passes_lock:
            waiters = list(self._waiters)
        for loop, woken in waiters:
            with contextlib.suppress(RuntimeError):  # a closed loop has no waiter left to wake
                loop.call_soon_threadsafe(woken.set)

    def _ended(self, future: Future[object]) -> None:
        with self._passes_lock:
            self._passes.pop(future, None)
        self._wake()

    async def _wait(self, seconds: float) -> bool:
        """Sleep up to `seconds`; True when the runner was stopped meanwhile."""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._stop.wait(), timeout=seconds)
        return self._stop.is_set()

    async def _wait_or_woken(self, seconds: float, woken: asyncio.Event) -> bool:
        """`_wait` that `wake` also ends."""
        ends = [asyncio.ensure_future(self._stop.wait()), asyncio.ensure_future(woken.wait())]
        try:
            await asyncio.wait(ends, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for end in ends:
                end.cancel()
        return self._stop.is_set()

    async def _loop(self, job: Job) -> None:
        delay = job.initial_delay_seconds + self.offsets.get(job.name, 0.0)
        if job.wakeable:
            await self._woken_loop(job, delay)
            return
        if await self._wait(delay):
            return
        while True:
            await self._pass(job, stoppable=True)
            if await self._wait(job.interval_seconds):
                return

    async def _woken_loop(self, job: Job, delay: float) -> None:
        """The loop of a wakeable job, its first pass after `delay` or a wake: a wake before a pass begins is that
        pass, one during it is the next, `spacing_seconds` after the beginning of the pass before at the earliest.
        After a pass it waits the job's interval, or less when the pass asked for it (`next_pass`), and then what is
        left of the spacing; a wake during either wait is the one next pass."""
        woken = asyncio.Event()
        loop = asyncio.get_running_loop()
        mine = (loop, woken)
        with _LOOPS_LOCK:
            _LOOPS[job.name] = mine
        try:
            if await self._wait_or_woken(delay, woken):
                return
            while True:
                woken.clear()
                began = loop.time()
                await self._pass(job, stoppable=True)
                with _LOOPS_LOCK:
                    asked = _NEXT.pop(job.name, job.interval_seconds)
                if await self._wait_or_woken(min(asked, job.interval_seconds), woken):
                    return
                left = began + job.spacing_seconds - loop.time()
                if left > 0 and await self._wait(left):
                    return
        finally:
            with _LOOPS_LOCK:
                if _LOOPS.get(job.name) is mine:
                    del _LOOPS[job.name]
                    _NEXT.pop(job.name, None)

    async def prepare(self) -> None:
        """Run every `at_start` job once, before the process serves requests; a failed one stops the start. Its threads
        end with it (`start` makes new ones), so a start that fails or serves without the periodic jobs leaves none."""
        try:
            for job in self.jobs:
                if job.at_start and not await self.run_once(job):
                    raise RuntimeError(f"job {job.name} failed at start")
        except asyncio.CancelledError:
            self._end_threads(wait=False)  # a cancelled start does not wait for the pass it left
            raise
        finally:
            self._end_threads(wait=True)  # every pass of `prepare` has ended here

    def _end_threads(self, *, wait: bool) -> None:
        """End the runner's threads: `wait` until they ended, but only when no pass is handed over and not ended, so
        the event loop is never blocked by a join (a pass of a cancelled loop or of a direct `run_once` still runs, or
        waits in the threads' queue until a thread takes it); else each thread ends after the passes handed to it.
        Never cancels a pass it accepted (`cancel_futures` stays off): admitted up to `workers` does not mean taken by
        a thread. A loop the stop cancelled cancels its own pass that no thread took (`asyncio.wrap_future`). The
        threads are taken under the lock, so no pass is handed to them afterwards (`_submit`). The passes that still
        run stay counted in `_passes`, so the threads of a later `start` admit no pass beside them beyond `workers` or
        of the same job."""
        with self._passes_lock:
            executor, self._executor = self._executor, None
            running = any(not future.done() for future in self._passes)
        if executor is not None:
            executor.shutdown(wait=wait and not running)

    def start(self) -> None:
        """Start one loop per job (on the running loop). The hub starts its runner once per process (`app` lifespan:
        `prepare`, `start`, `stop` at shutdown); a start after a stop whose grace period expired is allowed and safe:
        each new pass waits (`_admit`) until the stuck pass of its job ended and a worker of the bound is free."""
        with self._passes_lock:
            self._stopped = False
        self._stop.clear()
        self._tasks = [asyncio.create_task(self._loop(job), name=f"agent-hub-job-{job.name}") for job in self.jobs]

    async def stop(self, grace_seconds: float = STOP_GRACE_SECONDS) -> None:
        """Stop the loops: a loop that waits to be admitted ends at once, and a loop still running after the grace
        period is cancelled (a pass it handed over and no thread took is cancelled with it, one already on its thread
        finishes alone). Then the runner's threads end (`_end_threads`): joined at once when no handed-over pass is
        left, else each after the passes handed to it, without a wait here; no pass they accepted is cancelled, so a
        direct `run_once` handed over before the stop and still in their queue runs. A direct `run_once` that still
        waits for admission is not cancelled either: its caller gets its pass once a worker is free, on threads that
        the last outstanding direct pass after the stop ends again (`_direct_ended`; `_stopped` is set before the
        threads end, so a direct pass that ends meanwhile ends any threads made after them itself)."""
        self._stop.set()
        self._wake()  # a loop that waits to be admitted ends at once
        tasks, self._tasks = self._tasks, []
        pending: set[asyncio.Task[None]] = set()
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=grace_seconds)
            for task in pending:
                LOG.error("job loop %s did not stop in time", task.get_name())
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        with self._passes_lock:
            self._stopped = True
        self._end_threads(wait=not pending)
