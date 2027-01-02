"""The steps of a job that waits for no lock longer than a moment (ADR-4716 section 7).

Nearly every writer of the hub takes the global audit lock (`agent_hub.audit.chain.AUDIT_LOCK`) and holds it to its
commit. A job whose steps waited for it without a bound held a thread of the job runner and a connection of the general
pool all that time, so a few such jobs left no thread for the others. A job that uses `Turns` keeps these rules:

- Every step runs in a transaction of its own that first bounds each of its lock waits (`bound`, PostgreSQL's
  `lock_timeout` for that transaction alone). A step that finds a lock held longer is rolled back whole.
- A pass ends after `REFUSALS` such steps, or once `PASS_WAIT_MS` went into steps that were refused or needed a longer
  wait than the first (`Round.over`), so the long waits of one round hold its thread and connection for less than
  `PASS_WAIT_MS` and one longest wait. A step of several transactions asks between two of them (`Round.pause`). The job
  then runs again after `AGAIN_S` to `AGAIN_MAX_S` (`agent_hub.jobs.wake`), not only after its interval.
- The steps left over come first in the next pass, in the order they were refused, and each refusal lengthens the wait
  of that step's next try (`WAITS_MS`). PostgreSQL grants a lock in the order of the waits, and a refused wait loses its
  place, so a step gets its turn once its wait outlasts the holds of the writers that queue before it: up to the longest
  of `WAITS_MS` together.
- Only the global audit lock is waited for longer than `HOLDING_MS`, and only as the first lock of the transaction
  (`bound`), so a step that waits long holds no row another transaction, and with it a request, could wait for.

What is left over is kept in the process only and decides nothing but the order: each pass reads from the database what
is due, so a restart loses the order and no work.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Collection, Hashable, Iterable, Iterator
from contextlib import contextmanager
from time import monotonic
from typing import Any

import psycopg

from agent_hub.audit.chain import BRIEF_WAIT, AuditHeld, wait_audit_lock
from agent_hub.jobs.runner import wake

WAITS_MS = (80, 80, 160, 320, 640, 1280, 2560)
"""The longest wait of a step for a lock by how often it was refused before, the last one for every further try. They
double, so a step soon outlasts a queue of several writers, and end where one step would hold a thread too long."""
HOLDING_MS = 320
"""The longest wait for a lock of a step that may hold another one already (`bound`)."""
REFUSALS = 3
"""The refused steps that end a pass."""
PASS_WAIT_MS = 1000
"""The time of a pass's steps with waits (`Round.waited_ms`) that ends it before `REFUSALS`."""
AGAIN_S = 1.0
"""The pause before the job runs again when a pass left steps over; it doubles with each such pass in a row that
finished no step."""
AGAIN_MAX_S = 8.0
"""The longest such pause: a pass looks at everything that is due, so passes in a row must not become a load."""
REFUSED = (psycopg.errors.LockNotAvailable, AuditHeld)
"""What a step raises when a lock was held longer than its bound."""
KEPT_MAX = 10_000
"""The most steps whose place is kept; one beyond it only loses its place in front."""


class PassOver(Exception):
    """A step of several transactions stops between two of them because its pass is over (`Round.pause`): what it did
    stays, and the rest is left over without counting as refused."""


def bound(connection: psycopg.Connection[Any], wait_ms: int) -> None:
    """Bound every wait for a lock of the open transaction, as its first statement: a longer one raises
    `psycopg.errors.LockNotAvailable`. A bound above `HOLDING_MS` belongs to a step that was refused several times: it
    waits that long for the global audit lock, taken here before every other lock, and `HOLDING_MS` for the later
    ones."""
    if wait_ms > HOLDING_MS:
        connection.execute(BRIEF_WAIT, (f"{wait_ms}ms",))
        wait_audit_lock(connection)
    connection.execute(BRIEF_WAIT, (f"{min(wait_ms, HOLDING_MS)}ms",))


class Turns[K: Hashable]:
    """The left-over steps of the job `job` (module docstring), by the key of each step."""

    def __init__(self, job: str) -> None:
        self.job = job
        self._lock = threading.Lock()
        self._left: OrderedDict[K, int] = OrderedDict()
        self._cuts = 0
        """The passes in a row that left a step over and finished none (one job has one pass at a time), and at least 1
        after a pass that left one over."""

    def left(self) -> dict[K, int]:
        """The steps left over, in their order, each with how often it was refused."""
        with self._lock:
            return dict(self._left)

    def clear(self) -> None:
        with self._lock:
            self._left.clear()
        self._cuts = 0

    @contextmanager
    def round(self) -> Iterator[Round[K]]:
        """One pass of the job; at its end the job is woken again when a step was left over."""
        found = Round(self)
        try:
            yield found
        finally:  # also when a step failed for another reason
            self._cuts = 0 if not found.cut else 1 if found.finished else self._cuts + 1
            if found.cut:
                # the exponent is bounded as well: a thousand such passes in a row would leave the range of a float
                wake(self.job, after=min(AGAIN_S * 2 ** min(self._cuts - 1, 10), AGAIN_MAX_S))

    def _refused(self, key: K) -> None:
        with self._lock:
            count = self._left.pop(key, 0)
            if len(self._left) < KEPT_MAX:
                self._left[key] = count + 1

    def _passed_over(self, keys: Iterable[K]) -> None:
        """Keep the steps a pass did not reach, behind those refused before."""
        with self._lock:
            for key in keys:
                if len(self._left) >= KEPT_MAX:
                    return
                self._left.setdefault(key, 0)

    def _done(self, key: K) -> None:
        with self._lock:
            self._left.pop(key, None)


class Round[K: Hashable]:
    """The steps of one pass (`Turns.round`)."""

    def __init__(self, turns: Turns[K]) -> None:
        self._turns = turns
        self.refusals = 0
        self.waited_ms = 0.0
        """The time of the refused steps, each at least the bound of its wait, and of those that got their locks with a
        longer wait than the first, added up. A step at the first wait does not count, so a pass no lock holds up runs
        to its end; nor does one that `repeats`, whose job bounds its pass itself."""
        self.cut = False
        """Whether a step was refused, stopped or not reached."""
        self.finished = 0
        """The steps that ran to their end or got on before they stopped (`pause`)."""
        self._began: float | None = None
        """When the running step began, if its time counts (`waited_ms`)."""

    @property
    def over(self) -> bool:
        """Whether the pass begins no further step (`REFUSALS`, `PASS_WAIT_MS`)."""
        return self.refusals >= REFUSALS or self.waited_ms >= PASS_WAIT_MS

    def turns(self, keys: Iterable[K], *, whole: bool = True, last: Collection[K] = ()) -> Iterator[K]:
        """`keys` with the left-over ones first, until the pass is `over`. With `whole` they are everything that is due
        now, so the place of any other step is forgotten: it is no longer due. Those of `last` come behind all others,
        also when they are left over: nobody waits for them, so they never use up a pass before one somebody waits
        for."""
        due = list(dict.fromkeys(keys))
        left = self._turns.left()
        known = set(due)
        if whole:
            for key in left:
                if key not in known:
                    self._turns._done(key)
        ordered = [*(key for key in left if key in known), *(key for key in due if key not in left)]
        ordered.sort(key=lambda key: key in last)  # stable: the order within both parts stays
        for index, key in enumerate(ordered):
            if self.over:
                self.cut = True
                self._turns._passed_over(ordered[index:])
                return
            yield key

    @contextmanager
    def step(self, key: K, *, repeats: bool = False, most_ms: int = WAITS_MS[-1]) -> Iterator[int]:
        """One step: yields the bound of its lock waits in milliseconds, which the step's transaction sets first
        (`bound`). A lock held longer ends the step here, after its transaction was rolled back, and it is left over;
        every other failure is raised, and the step is not left over: the job's next pass finds what is due.
        A step that `repeats` under one key while there is work (the fold's) keeps its longer wait after a success,
        until `done`: a lock that was busy for one step is busy for the next.
        `most_ms` bounds the wait of a step that need not outlast a queue, because its work is not urgent: refused again
        and again, it is tried between two such waits until the lock is free."""
        tries = self._turns.left().get(key, 0)
        wait_ms = min(WAITS_MS[min(tries, len(WAITS_MS) - 1)], most_ms)
        began = monotonic()
        counts = wait_ms > WAITS_MS[0] and not repeats
        self._began = began if counts else None
        try:
            yield wait_ms
        except REFUSED:
            self.refusals += 1
            self.waited_ms += max(wait_ms, (monotonic() - began) * 1000)
            self.cut = True
            self._turns._refused(key)
        except PassOver:
            self.finished += 1
            self.waited_ms += (monotonic() - began) * 1000
            self.cut = True
            self._turns._passed_over([key])
        else:
            self.finished += 1
            if counts:
                self.waited_ms += (monotonic() - began) * 1000
            if not repeats:
                self.done(key)
        finally:
            self._began = None

    def pause(self) -> None:
        """Between two transactions of the running step, once the first is committed: raises `PassOver` when the step's
        time ends the pass, so many short parts of one step do not add up to a long pass."""
        if self._began is not None and self.waited_ms + (monotonic() - self._began) * 1000 >= PASS_WAIT_MS:
            raise PassOver

    def done(self, key: K) -> None:
        """No work is left under `key`: its next step waits briefly again."""
        self._turns._done(key)
