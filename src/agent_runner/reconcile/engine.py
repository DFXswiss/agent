"""Reconcile engine of the runner (05-runner.md section 2.2, 03-api.md section 6.2, ADR-013, ADR-028).

Triggers: every 30 s (the `reconcile` daemon task), every WebSocket hint that asks for it (`session.start`,
`reconcile`, `log`, `wraps`, `decertified`; `request()` wakes the task) and after every (re)connect (the `reconcile`
connect hook runs `run_once()` directly, before the outbox push and the pull, ADR-028).

One run executes the discovered steps (`<area>/reconcile.py:STEPS`, `registry.reconcile_steps`: order number, then
name) in order on one `Run`. Every step is idempotent: running the same desired state again changes nothing. A step
may halt the run (`Run.halt`), for example while the device is `pending_certification` or not certified by the
verified platform log: the later steps then do nothing, because nothing is acted upon before it is verified. A step
that raises halts the run as well; the failure is logged by exception type (and closed code) only, and the next
trigger starts again from step 1.

A run has two parts, so a session's start never waits for work that has nothing to do with it (ADR-2928; on 2026-12-26
a start hint waited for the transfers, provider calls and guest calls of the run before it):

- **the start part** (`starts`): the steps up to the sessions (`START_ORDER`), the subagents and the steps of `PLACED`,
  without the steps of `LATER`, whose work may wait for a VM. It fetches the state, verifies the logs, starts and stops
  the sessions and follows the runs and work VMs the hub placed here. Two start parts never overlap (`starting`), so a
  state asked for earlier never acts on them after a newer one;
- **the rest** (`later`): every other step in order, on the same `Run`. Two rests never overlap (`lock`). A rest whose
  run is older than one that ended already is left out: the newer one did its work with a newer state.

While a rest runs, a hint that may announce a start (`request_start`: `session.start`, and `reconcile`, which stands
for lost hints) begins the next run's start part at once, and without a hint it begins after `PERIOD_S`; its rest
follows the running one (only the newest is kept). Every other hint waits for the rest, as before. `exclusive` keeps
both parts out (the teardown of a revoked device).

Step order numbers are `10 * n` for steps 1 to 7 of section 2.2 (state 10, logs 20, wraps 30, assignments 40,
sessions 50, prompts 60, requests/pings/credentials 70), leaving room in between; step 8 (`telegram`, ADR-706) is 75 and
step 9 (catch-up) 80. Steps of one order number run by name, so at 75 `model` (`agent_runner.model.reconcile`) runs
first and `telegram` after it.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from agent_runner import registry
from agent_runner.crypto.log.entries import Head
from agent_runner.orgs.book import OrgBook, book_for
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import SyncRuntime, runtime

PERIOD_S = 30.0
ATTRIBUTE = "reconcile_engine"
REST_S = 1.0
"""How long `loop` watches the rest of a run before it counts `PERIOD_S` beside it; most rests end sooner."""
START_ORDER = 50
"""The order number of the sessions step: the steps up to it belong to the start part (module docstring)."""
SUBAGENTS = "subagents"
"""The step of the child sessions (order 55), which belongs to the start part as well."""
PLACED = frozenset({"run_placements", "work_placements"})
"""The steps that follow what the hub placed on this device (orders 76 and 77), in the start part as well: they only
begin or end tasks and wait for nothing, and the hub gives a placement up after a lease of about 90 s. On 2026-12-31 the
rest was busy for minutes with calls to a slow hub, one after the other (the subscriptions of step 70), and devices
heard of their placements only after the lease had run out."""
LATER = frozenset({"mac", "workvm"})
"""Steps before the sessions whose work may wait for a VM (a closed task's VMs are stopped and deleted) and that no
start builds on: they run with the rest."""


@dataclass
class Run:
    """The state of one reconcile run, passed to every step."""

    context: Any
    sync: SyncRuntime
    book: OrgBook
    number: int = 0
    """Which run of the engine this is, counted when its start part begins."""
    desired: dict[str, Any] | None = None
    """The answer of `GET /v1/device/state` (step 1) of an `active` device."""
    device_state: str | None = None
    """`active` or `pending_certification` as answered by the hub."""
    halted: str | None = None
    asked_heads: dict[str, Head] | None = None
    """The verified org heads when step 1 requested the state (None without that step). Step 2 judges an offered head
    against them: the inbox may verify newer entries in between (L10), and an offer below only those is older than
    the copy, not a rollback."""
    wraps_unsure: set[tuple[str, str, int]] = field(default_factory=set)
    """The slots `(scope, scope_id, epoch)` of the wraps `reconcile.wraps.sync_wraps` left for later on this run because
    the logs they depend on could not be refreshed: the hub may hold their key (the inbox keeps them open)."""

    def halt(self, reason: str) -> None:
        if self.halted is None:
            self.halted = reason

    @property
    def pool(self) -> Any:
        return self.context.pool


def describe(exc: BaseException) -> str:
    """Exception type and, for hub answers, the closed code or reason (never a message)."""
    if isinstance(exc, HubRefusal):
        return f"HubRefusal code={exc.code}"
    if isinstance(exc, HubTransportError):
        return f"HubTransportError reason={exc.reason}"
    return type(exc).__name__


class Engine:
    def __init__(self, context: Any, steps: Sequence[registry.ReconcileStep]) -> None:
        self.context = context
        self.steps = list(steps)
        self.starts = [step for step in self.steps if _starts(step)]
        self.later = [step for step in self.steps if not _starts(step)]
        self.trigger = asyncio.Event()
        self.start = asyncio.Event()
        """Set by a hint that may announce a start; `loop` looks at it while a rest runs."""
        self.starting = asyncio.Lock()
        self.lock = asyncio.Lock()
        self.begun = 0
        self.ended = 0
        """The number of the newest run whose rest ended."""
        self.last: Run | None = None
        self.runs = 0
        self._reported: str | None = None

    def line(self, text: str) -> None:
        self.context.log.write(f"runner.reconcile {text}\n")
        self.context.log.flush()

    def request(self) -> None:
        """Ask for a run as soon as possible (hint handlers)."""
        self.trigger.set()

    def request_start(self) -> None:
        """Ask for a run a session may wait for: its start part does not wait for the rest of the run before it either
        (module docstring)."""
        self.start.set()
        self.request()

    @contextlib.asynccontextmanager
    async def exclusive(self) -> AsyncIterator[None]:
        """No part of any run while it is held. The rest is waited for first, so starts go on until it ended."""
        async with self.lock, self.starting:
            yield

    def _report(self, run: Run) -> None:
        """Log the device's situation when it changes (`pending_certification`, `active`, `uncertified`, ...)."""
        situation = run.halted if run.halted not in (None, "failed") else run.device_state
        if situation is not None and situation != self._reported:
            self._reported = situation
            self.line(f"state={situation}")

    async def _steps(self, run: Run, steps: Iterable[registry.ReconcileStep]) -> None:
        for step in steps:
            if run.halted is not None:
                break
            try:
                await step.run(run)
            except Exception as exc:
                self.line(f"step_failed step={step.name} error={describe(exc)}")
                run.halt("failed")

    async def begin(self) -> Run | None:
        """The start part of a new run (module docstring); None when the device is not enrolled."""
        sync = runtime(self.context)
        if sync is None:
            return None
        async with self.starting:
            self.begun += 1
            run = Run(context=self.context, sync=sync, book=book_for(self.context), number=self.begun)
            await self._steps(run, self.starts)
            return run

    async def finish(self, run: Run) -> None:
        """The rest of `run`, and what follows a run; nothing when a newer run ended already."""
        async with self.lock:
            if run.number < self.ended:
                return
            await self._steps(run, self.later)
            self.ended = run.number
            self.runs += 1
            self.last = run
            self._report(run)
            from agent_runner.inbox.pull import scopes_added  # noqa: PLC0415 - the inbox imports the reconcile steps

            scopes_added(self.context, run.book)  # a scope the verified logs gave the device is pulled at once

    async def run_once(self) -> Run | None:
        """One run of every step; None when the device is not enrolled."""
        run = await self.begin()
        if run is not None:
            await self.finish(run)
        return run

    async def wait(self, seconds: float, stopping: asyncio.Event) -> None:
        """Until `request()`, `stopping` or `seconds` on the host clock."""
        waiters = {
            asyncio.ensure_future(self.trigger.wait()),
            asyncio.ensure_future(stopping.wait()),
            asyncio.ensure_future(self.context.host.sleep(seconds)),
        }
        try:
            await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
        finally:
            await _cancel(waiters)

    async def _beside(self, rest: asyncio.Task[None], stopping: asyncio.Event) -> bool:
        """Until `rest` ended (True), a start was asked for, `stopping`, or `PERIOD_S` passed (False). The period only
        counts for a rest that takes longer than `REST_S`."""
        waiters: set[asyncio.Future[Any]] = {
            asyncio.ensure_future(self.start.wait()),
            asyncio.ensure_future(stopping.wait()),
        }
        try:
            done, _ = await asyncio.wait({rest, *waiters}, timeout=REST_S, return_when=asyncio.FIRST_COMPLETED)
            if not done:
                waiters.add(asyncio.ensure_future(self.context.host.sleep(PERIOD_S)))
                await asyncio.wait({rest, *waiters}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            await _cancel(waiters)
        return rest.done()

    async def loop(self, stopping: asyncio.Event) -> None:
        """Run every `PERIOD_S` and on request until `stopping`; the rest of a run goes on beside the start part of the
        next one (module docstring)."""
        rest: asyncio.Task[None] | None = None
        waiting: Run | None = None
        try:
            while not stopping.is_set():
                # cleared before the run, so a hint arriving during the run starts the next one at once
                self.trigger.clear()
                self.start.clear()
                waiting = await self.begin() or waiting
                while rest is not None or waiting is not None:
                    if rest is None and waiting is not None:
                        rest, waiting = asyncio.ensure_future(self.finish(waiting)), None
                    assert rest is not None
                    if not await self._beside(rest, stopping):
                        break
                    await rest
                    rest = None
                else:
                    await self.wait(PERIOD_S, stopping)
            if rest is not None:
                await rest
        finally:
            if rest is not None:
                await _cancel({rest})


async def _cancel(waiters: set[asyncio.Future[Any]] | set[asyncio.Task[None]]) -> None:
    for waiter in waiters:
        waiter.cancel()
    await asyncio.gather(*waiters, return_exceptions=True)


def _starts(step: registry.ReconcileStep) -> bool:
    """Whether the step belongs to the start part of a run (module docstring)."""
    return step.name == SUBAGENTS or step.name in PLACED or (step.order <= START_ORDER and step.name not in LATER)


def engine_for(context: Any) -> Engine | None:
    """The engine of this daemon with the discovered steps; None while the device is not enrolled."""
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, Engine):
        return found
    if context.identity is None:
        return None
    engine = Engine(context, registry.reconcile_steps(context.host.package))
    setattr(context, ATTRIBUTE, engine)
    return engine
