"""The queue of session starts and resumes of one daemon (HOT-42).

A start (`sessions.start.Starter.start`) and a resume (`prompts.resume.Resumer.resume`) each take a VM, guest calls, the
model choice and a dozen store transactions; when many come at once (a release that continues a dozen tasks, several
reviews started together) they used to run all at the same time and starved the store pool and the Lima starts of the
device. Owner, 2026-12-01: "wir haben genug speicher und rechenkapazität, es gibt keine knappheit, wenn es irgendwo
zu überlastungen kommt dann ist es ein bug" - a start never waits for a turn while the host has reserves. The causes
are fixed where they were: the store's connections follow the host (`store.pool.session_connections`), a step never
holds one connection while it waits for another (`store.pool.Lent`), Lima starts follow the host's CPUs
(`vm.lima.starts_at_once`). So `StartGate` lets every start run at once (`at_once` None, the default) and only
counts them. A number for `at_once` is a brake for the time until a cause is fixed, never the rule: the others then
wait in arrival order (FIFO) and go as soon as one ends, however it ends; nothing is refused and nothing fails for
waiting.

The queue is visible:

- `runner.session start_queued kind=start|resume session_id=<id> position=<n> running=<n>` when one has to wait, and
  `runner.session start_admitted kind=... session_id=<id> waited_ms=<ms>` when its turn came;
- `waiting` and `running` (the gauges `agent_runner_device_session_starts{state="waiting"|"running"}`,
  `metrics.textfile`) and `longest_wait_s` (how long the oldest request still waiting has waited, 0 without one,
  `agent_runner_device_session_start_wait_seconds_max`). Any wait is a bug while the gate has no bound.

A waiter that is cancelled (its session was stopped meanwhile, the daemon stops) leaves the queue; a turn that was
already handed to it is passed on to the next one.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field


@dataclass(eq=False)
class _Waiter:
    since: float
    turn: asyncio.Future[None] = field(default_factory=lambda: asyncio.get_running_loop().create_future())


def _no_line(_text: str) -> None:
    return None


@dataclass(frozen=True)
class QueueState:
    """The queue now, for the metrics (module docstring)."""

    running: int
    waiting: int
    longest_wait_s: float


@dataclass
class StartGate:
    at_once: int | None = None
    """None: no bound (module docstring); a number only as a brake until a cause is fixed."""
    clock: Callable[[], float] = time.monotonic
    running: int = 0
    queue: list[_Waiter] = field(default_factory=list)

    @property
    def waiting(self) -> int:
        return len(self.queue)

    def state(self) -> QueueState:
        """The queue now; `longest_wait_s` is how long the oldest request that still waits has waited (0 without one),
        so the gauge clears once the queue is empty (review of HOT-42)."""
        now = self.clock()
        oldest = max((now - waiter.since for waiter in self.queue), default=0.0)
        return QueueState(self.running, self.waiting, round(oldest, 3))

    @asynccontextmanager
    async def turn(self, kind: str, session_id: str, line: Callable[[str], None] = _no_line) -> AsyncIterator[None]:
        """Run the block when it is the turn of this start or resume (module docstring)."""
        if (self.at_once is None or self.running < self.at_once) and not self.queue:
            self.running += 1
        else:
            waiter = _Waiter(self.clock())
            self.queue.append(waiter)
            line(f"start_queued kind={kind} session_id={session_id} position={len(self.queue)} running={self.running}")
            try:
                await waiter.turn
            except BaseException:
                if waiter.turn.done() and not waiter.turn.cancelled():
                    self._release()  # the turn was handed over already: it goes to the next one
                else:  # a release may have passed over it already
                    with contextlib.suppress(ValueError):
                        self.queue.remove(waiter)
                raise
            waited = self.clock() - waiter.since
            line(f"start_admitted kind={kind} session_id={session_id} waited_ms={int(waited * 1000)}")
        try:
            yield
        finally:
            self._release()

    def _release(self) -> None:
        """Hand the turn to the first waiter (it counts as running from now), else free it."""
        while self.queue:
            waiter = self.queue.pop(0)
            if not waiter.turn.done():
                waiter.turn.set_result(None)
                return
        self.running -= 1
