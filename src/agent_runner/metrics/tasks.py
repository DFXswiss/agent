"""Daemon task `metrics` (05-runner.md sections 1.1 and 14, 08-monitoring.md section 2, ADR-027 section 4).

Every `INTERVAL_S` (15 s, the scrape interval of the existing stack) one `Sampler.tick()`; the next round starts 15 s
after the previous one started (a slow round shortens the wait, never below 0). A round that fails is logged
(`runner.metrics sample_failed error=<type>`, never a value) and the loop goes on: sampling never stops because one
probe, the store or a sink failed, and it runs independently of the hub connection.

A round that hangs is no failure: on 2026-12-11 both sinks of the round - the Prometheus textfile and the device
report to the hub - stopped for 79 minutes on a loaded device without a single log line, because one await of the
round never returned while the rest of the daemon went on. So every round runs under a watchdog (`one_round`): a round
that has not ended after `ROUND_LIMIT_S` (four intervals, well inside the 120 s of the alert
`agent-runner-textfile-stale`) is logged loudly with the place it waits at, `runner.alert metrics_stalled after_s=60
at=<frames>`, cancelled, and the next round starts at once; the first round that ends again logs `runner.alert
metrics_recovered stalled=<rounds>`. A round that does not even end within `CANCEL_GRACE_S` after its cancellation
cannot be recovered inside the process: `runner.alert metrics_stuck after_s=10 at=<frames>`, and the watchdog asks for
a restart of the daemon (reason `metrics_stuck`). A cancelled round whose wait was a worker thread ends at once, but
its thread runs on in the default executor the whole daemon shares; rounds that stall again and again would fill it.
So `STALL_THRESHOLD` (3) stalled rounds in a row ask for one as well (`runner.alert metrics_restart stalled=3`,
reason `metrics_stalled`). Both go through the daemon's check of itself (`selfcheck.tasks.ask`): logged `runner.alert
self_restart`, stored and counted in `agent_runner_device_self_restarts_total{reason}`, at most
`selfcheck.check.RESTARTS_PER_HOUR` an hour, then `Supervisor.restart` ends the daemon with exit 75 and launchd starts
a new process; the task ends. When the bound holds the restart back (`runner.alert self_restart_held`, once per
reason), the watchdog pauses (`runner.alert metrics_paused reason=<reason>`, once): it starts no new round - each
could leave one more hung thread in the shared executor, so at most `STALL_THRESHOLD` are left - and asks again every
`INTERVAL_S` until the bound lets the restart through. Meanwhile the textfile and the device report stay stale and
the alert `agent-runner-textfile-stale` fires, which is what they should say then. A cancelled round
that ends with an error of its own (in its cleanup) logs it: `runner.metrics sample_failed error=<type>
after=stalled`. The watchdog bounds the daemon's own loop; its thresholds stay on the device (ADR-820 section 3.1,
item MI-42 of the runner logic inventory).

The task `loop-watch` (`loopwatch.py`, HOT-40) logs the frames of code that keeps the daemon's event loop from
running for more than two seconds; the task `files-watch` (`agent_runner.files`, HOT-61) warns when the open
descriptors pass 70 % of the limit; the task `threads-watch` (`agent_runner.threads`) warns when the process holds
more than `threads.ALERT_THREADS` threads.

The sampler is built once per daemon context (`sampler_for`); tests set `metrics_options` (`MetricsOptions`) on the
context to inject the probe tools and the wall clock.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, cast

from agent_runner import files, threads
from agent_runner.metrics import loopwatch
from agent_runner.metrics.probes import Tools
from agent_runner.metrics.sampler import Sampler
from agent_runner.registry import TaskSpec
from agent_runner.selfcheck import tasks as selfcheck_tasks

INTERVAL_S = 15.0
ROUND_LIMIT_S = 4 * INTERVAL_S
"""A round that has not ended after this long is stalled (module docstring)."""
CANCEL_GRACE_S = 10.0
"""How long a cancelled round may take to end before the daemon restarts itself (module docstring)."""
STALL_THRESHOLD = 3
"""Stalled rounds in a row after which the daemon restarts itself (module docstring)."""
FRAMES = 6
SAMPLER_KEY = "_metrics_sampler"

OK = "ok"
FAILED = "failed"
STALLED = "stalled"
STUCK = "stuck"


@dataclass
class MetricsOptions:
    tools: Tools = field(default_factory=Tools)
    wall: Callable[[], float] = time.time


def sampler_for(context: Any) -> Sampler:
    state = vars(context)
    existing = state.get(SAMPLER_KEY)
    if existing is None:
        options = state.get("metrics_options")
        chosen = options if isinstance(options, MetricsOptions) else MetricsOptions()
        existing = Sampler(context, chosen.tools, chosen.wall)
        state[SAMPLER_KEY] = existing
    return cast(Sampler, existing)


def _children(item: Any) -> list[Any] | None:
    """The children of an `asyncio.gather` (its private `_children`), None for anything else."""
    found = getattr(item, "_children", None)
    return found if isinstance(found, list) else None


def _places(task: asyncio.Task[Any], places: list[str], depth: int) -> None:
    """Append where `task` waits, outermost first: the frames of its chain of coroutines, then what the task's step
    waits for (its private `_fut_waiter`): the first child of a gather that still runs, followed the same way, or the
    type of the future (the one of a worker thread, for example)."""
    item: Any = task.get_coro()
    while (frame := getattr(item, "cr_frame", None)) is not None:
        places.append(f"{loopwatch._short(frame.f_code.co_filename)}:{frame.f_lineno} {frame.f_code.co_name}")
        item = getattr(item, "cr_await", None)
    waiter = getattr(task, "_fut_waiter", None)
    children = _children(waiter)
    if children is None:
        if waiter is not None:
            places.append(type(waiter).__name__)
        return
    running = next((child for child in children if not child.done()), None)
    if isinstance(running, asyncio.Task) and depth > 0:
        _places(running, places, depth - 1)


def waiting_at(task: asyncio.Task[Any], limit: int = FRAMES) -> str:
    """Where a waiting task waits: the innermost `limit` places of its chain of awaits, innermost first
    (`file:line function <- ...`, file paths as `loopwatch` shortens them), ending with the type of the future it waits
    for (the `Future` of a worker thread, for example); `-` when nothing is known (a task that ended). Reading the chain
    changes nothing: it only reads the suspended frames."""
    places: list[str] = []
    _places(task, places, 16)  # bounded: gathers are never nested that deep
    return " <- ".join(reversed(places[-limit:])) or "-"


def _settle(work: asyncio.Future[Any]) -> str | None:
    """The outcome of an ended round: None when it ended well, else the type of its failure (retrieved, so asyncio
    never reports it as unretrieved)."""
    if work.cancelled():
        return "CancelledError"
    failure = work.exception()
    return None if failure is None else type(failure).__name__


async def one_round(
    context: Any, sampler: Sampler, *, limit_s: float = ROUND_LIMIT_S, grace_s: float = CANCEL_GRACE_S
) -> str:
    """One `Sampler.tick()` under the watchdog of the module docstring: `OK`, `FAILED` (logged `sample_failed`),
    `STALLED` (not ended within `limit_s`, cancelled) or `STUCK` (not ended within `grace_s` after its cancellation;
    `run` asks for the restart). A cancellation of the caller cancels the round as well."""
    work = asyncio.ensure_future(sampler.tick())
    try:
        done, _ = await asyncio.wait({work}, timeout=limit_s)
    except asyncio.CancelledError:
        work.cancel()
        raise
    if done:
        failure = _settle(work)
        if failure is None:
            return OK
        sampler.line(f"sample_failed error={failure}")
        return FAILED
    sampler.runner_line(f"alert metrics_stalled after_s={limit_s:g} at={waiting_at(work)}")
    work.cancel()
    ended, _ = await asyncio.wait({work}, timeout=grace_s)
    if ended:
        failure = _settle(work)
        if failure not in (None, "CancelledError"):  # it failed in its cleanup: its error is part of the story
            sampler.line(f"sample_failed error={failure} after=stalled")
        return STALLED
    sampler.runner_line(f"alert metrics_stuck after_s={grace_s:g} at={waiting_at(work)}")
    return STUCK


async def run(context: Any) -> None:
    sampler = sampler_for(context)
    clock, sleep = context.host.clock, context.host.sleep
    stalled = 0
    while not context.stopping.is_set():
        started = clock()
        outcome = await one_round(context, sampler, limit_s=ROUND_LIMIT_S, grace_s=CANCEL_GRACE_S)
        if outcome in (OK, FAILED):
            if stalled:
                sampler.runner_line(f"alert metrics_recovered stalled={stalled}")
                stalled = 0
            await sleep(max(INTERVAL_S - (clock() - started), 0.0))
            continue
        stalled += 1
        if outcome == STALLED and stalled < STALL_THRESHOLD:
            continue  # the next round at once: the sinks are behind already
        reason = "metrics_stuck" if outcome == STUCK else "metrics_stalled"
        if outcome == STALLED:  # the threads of the cancelled rounds may still run in the shared executor
            sampler.runner_line(f"alert metrics_restart stalled={stalled}")
        if not await selfcheck_tasks.ask(context, reason, stalled * ROUND_LIMIT_S):
            await _paused(context, sampler, reason, stalled * ROUND_LIMIT_S)
        return  # the daemon restarts (module docstring)


async def _paused(context: Any, sampler: Sampler, reason: str, failed: float) -> None:
    """The hourly bound holds the restart back: no new round - each could leave one more hung thread in the shared
    executor -, the restart is asked for again every interval until the bound lets it through or the daemon stops."""
    sampler.runner_line(f"alert metrics_paused reason={reason}")
    while not context.stopping.is_set():
        await context.host.sleep(INTERVAL_S)
        failed += INTERVAL_S
        if await selfcheck_tasks.ask(context, reason, failed):
            return


TASKS = [
    TaskSpec("metrics", run),
    TaskSpec("loop-watch", loopwatch.run),
    TaskSpec("files-watch", files.run),
    TaskSpec("threads-watch", threads.run),
]
