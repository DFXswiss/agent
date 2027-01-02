"""Re-scheduling on presence, capacity and assignment signals (03-api.md section 4.6.2, ADR-027 section 4).

Subscribers of `device.presence` (`device_id`, `online`) and `device.capacity` (`device_id`) from the stream area
(HUB-07) and of `wraps.stored` (`device_id`, a key reached a device: ADR-075 `keys_pending`) re-run the scheduler
for the waiting sessions of the device's workgroups, and so does `device.pause` (`device_id`: a platform operator
opened a closed device again, `agent_hub.platform.pause`). `device.retired` (`device_id`: a platform operator retired
the device, `agent_hub.platform.retire`, ADR-1006) first runs one pass of the device-failure sweep
(`agent_hub.failover.sweep.sweep`: the sessions of a retired device move or end at once) and then queues the same
re-scheduling. `log.appended` (`org_id`, `seq`) from the orgs area does it
for the org's workgroups (a `device_assign` makes a device a candidate), and so does `credit.changed` (`org_id`) from
the billing area (credit used up or added, KOR-31, ADR-062). `sessions.waiting` (`wg_id`) is the signal of a request
that left the placement of waiting sessions of that workgroup for right after its answer (`core.after_answer`,
ADR-2431): `PUT /v1/tasks/{task}/placement` (whether the hub switch `child_anywhere` is on or off, so that request
never runs the pass itself; with the switch on rule E-92 asks the same, Review 2 of #2046 at 0420519e, finding 4), the
attempts after a stored model credential and the starts of `POST /v1/device/pr-watch`; those routes bind the context
themselves, as the tasks routes do. Its subscriber `on_waiting` queues the workgroup with `on_workgroup`, the one entry
per workgroup below, so a request and the signals of the same workgroup share one pending pass. `sessions.model_retry`
(`owner_id`) is the signal of a credential write that left attempts of the owner's tasks beyond the ones it created
itself (`sessions.model_retry.IN_REQUEST`) and marked (`hub.model_retry_due`): the worker creates them
(`continue_later`, one pending entry per owner, at most `RETRY_BATCH` tasks per entry; the owner is signalled again
while more remain), then places them. Signals carry
identifiers only and no app context: like the reconcile hints of the device area, the subscribers read with the pool
of a bound hub context (bound by the tasks routes and by the job `scheduler.reschedule`, `agent_hub.scheduler.jobs`)
and send nothing before one is bound - the job's sweep places those sessions at its next run. A subscriber only queues
the work on a background thread (the emitter may run on the event loop or in a request); failures there are logged.
`wait` drains the queues (tests, shutdown).

There are four such threads, each with its own queue (`_Lane`, ADR-2964). `_STARTING` and `_PLACING` run only
`started` and `run`, the placement of waiting sessions, which waits for no audit lock (`agent_hub.scheduler.reschedule`, "Locks"):
`_STARTING` for the workgroups a request left a session for (`on_workgroup`), `_PLACING` for the signals of devices and
logs. Every device of the platform signals its capacity again and again, and each of those passes goes through all
waiting sessions of the device's workgroups, so a start somebody asked for just now does not stand behind them (#4724).
Two passes may meet at one session, as the job's pass always could: each takes the placement lock first and reads the
session under its row lock, and whoever comes second finds it placed. The other two run the work that appends audit rows
and waits for the audit lock, so a busy audit lock holds up no placement; what that work leaves waiting it queues on one
of the first two. `_WRITING` creates the attempts after a stored model credential (`model_retry`, `catch_up`),
`_RETIRING` runs the device-failure sweep of `retired`: it goes through every failed device of the platform, and those
attempts do not stand behind it (#4724).

Each queue is bounded by what it names, not by how often it is named (Review 2 of #2046 at eb162196, finding 3): the
emitter adds one entry `(work, restriction, parameters)` to the lane's `pending` under `_lock` - an entry already
pending is not added again - and schedules the one drain on the worker when none is scheduled, so a request's part is
constant whatever the backlog. The drain takes the oldest entry off before it runs it, so a signal that comes while the
pass for the same entry runs is pending again and gives one more pass; the drain ends, under the lock, only when nothing
is pending and no pass is left.

On `_STARTING` the workgroups take turns (#5918): a pass (`started`) gives the thread back after every session, and the
drain goes round the workgroups whose passes are under way, a new one behind them. So a start waits for at most one
session of each other workgroup, never for a whole queue. The pause of a pass before its next round holds up no other.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import partial
from typing import Any
from uuid import UUID

from agent_hub import signals
from agent_hub.db.pool import transaction
from agent_hub.failover.sweep import sweep as failover_sweep
from agent_hub.http import timing
from agent_hub.scheduler.core import RETRY_SIGNAL, WAITING_SIGNAL
from agent_hub.scheduler.reschedule import BY_DEVICE, BY_ORG, BY_WG, reschedule, steps, waiting_wgs

type Work = Callable[[str, tuple[Any, ...]], Iterator[float] | None]
"""The work of an entry: done when it returns, or a pass in steps, each naming the seconds to wait before the next."""
type Entry = tuple[Work, str, tuple[Any, ...]]

LOG = logging.getLogger("agent_hub.scheduler")
_context: dict[str, Any] = {}
_lock = threading.Lock()


@dataclass(frozen=True)
class _Lane:
    """One background thread and its queue (module docstring)."""

    worker: ThreadPoolExecutor
    pending: OrderedDict[Entry, None] = field(default_factory=OrderedDict)
    """The work not started yet, each entry once, oldest first."""
    drain: dict[str, Future[None]] = field(default_factory=dict)
    """"drain": the one drain scheduled or running on the worker."""


_placer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="scheduler")
_writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="scheduler-writes")
_starter = ThreadPoolExecutor(max_workers=1, thread_name_prefix="scheduler-starts")
_sweeper = ThreadPoolExecutor(max_workers=1, thread_name_prefix="scheduler-retired")
_PLACING = _Lane(_placer)
_WRITING = _Lane(_writer)
_STARTING = _Lane(_starter)
_RETIRING = _Lane(_sweeper)
LANES = (_RETIRING, _WRITING, _PLACING, _STARTING)
"""All of them, those first whose work queues more on the others."""


def bind(context: Any) -> None:
    """Remember the hub context whose pool the subscribers use."""
    _context["hub"] = context


def run(where: str, params: tuple[Any, ...]) -> None:
    """Re-schedule the waiting sessions of the restricted workgroups (logged on failure)."""
    context = _context.get("hub")
    if context is None or context.pool.closed:
        return
    try:
        with transaction(context.pool) as connection:
            wgs = waiting_wgs(connection, context.clock(), where, params)
        reschedule(context, wgs)
    except Exception:
        LOG.error("waiting sessions could not be re-scheduled", exc_info=True)


def _queue(work: Work, where: str, params: tuple[Any, ...], *, lane: _Lane = _PLACING) -> None:
    """`work(where, params)` pending once on the lane: one entry and at most one submit under the lock."""
    if _context.get("hub") is None:
        return
    with _lock:
        lane.pending[(work, where, params)] = None
        if "drain" not in lane.drain:
            # the worker thread carries no context: its statements count as `signal scheduler` (agent_hub.http.timing)
            lane.drain["drain"] = lane.worker.submit(timing.owned("signal", "scheduler", partial(_drained, lane)))


def started(where: str, params: tuple[Any, ...]) -> Iterator[float]:
    """`run` in steps, one waiting session each (`reschedule.steps`), so the drain can give another workgroup its turn
    in between."""
    context = _context.get("hub")
    if context is None or context.pool.closed:
        return
    try:
        with transaction(context.pool) as connection:
            wgs = waiting_wgs(connection, context.clock(), where, params)
        yield from steps(context, wgs)
    except Exception:
        LOG.error("waiting sessions could not be re-scheduled", exc_info=True)


@dataclass(frozen=True)
class _Pass:
    """A pass under way: its further steps, and when the next one is due (`time.monotonic`)."""

    steps: Iterator[float]
    due: float


def _next(passes: Mapping[Entry, _Pass | None], now: float) -> tuple[Entry, float]:
    """The first entry of the round that is due (None: not begun, due at once), else the one due soonest; with the
    seconds until then."""
    waits = {entry: 0.0 if found is None else max(found.due - now, 0.0) for entry, found in passes.items()}
    entry = min(waits, key=waits.__getitem__)
    return entry, waits[entry]


def _drained(lane: _Lane) -> None:
    """On the lane's worker: the pending work, oldest first, each taken off before it runs, until nothing is pending.
    Work in steps goes behind the others after each step (module docstring)."""
    passes: dict[Entry, _Pass | None] = {}
    while True:
        with _lock:
            for entry in lane.pending:
                passes.setdefault(entry, None)
            if not passes:
                del lane.drain["drain"]
                return
            entry, pause = _next(passes, time.monotonic())
            if not pause:
                found = passes.pop(entry)
                if found is None:
                    del lane.pending[entry]
        if pause:
            time.sleep(pause)  # only pauses are left; a new entry waits for this one at most (`ROUND_PAUSE_SECONDS`)
            continue
        work, where, params = entry
        try:
            further = work(where, params) if found is None else found.steps
            wait = None if further is None else next(further, None)
            if further is not None and wait is not None:
                passes[entry] = _Pass(further, time.monotonic() + wait)
        except Exception:
            LOG.error("scheduler.signal_failed work=%s", getattr(work, "__name__", work), exc_info=True)


def on_device(_name: str, ids: Mapping[str, Any]) -> None:
    """`device.presence` / `device.capacity`: the device's workgroups."""
    _queue(run, BY_DEVICE, (ids["device_id"],))


def retired(where: str, params: tuple[Any, ...]) -> None:
    """After a retirement: one pass of the device-failure sweep, then the waiting sessions of the device's workgroups,
    queued on the placements' thread (each logged on failure; the 15 s job `failover.sweep` is the fallback)."""
    context = _context.get("hub")
    if context is None or context.pool.closed:
        return
    try:
        failover_sweep(context)
    except Exception:
        LOG.error("the sessions of a retired device could not be swept", exc_info=True)
    _queue(run, where, params)


def on_retired(_name: str, ids: Mapping[str, Any]) -> None:
    """`device.retired` (ADR-1006): the device-failure sweep at once (a retired device has failed), then the
    device's workgroups, in this order."""
    _queue(retired, BY_DEVICE, (ids["device_id"],), lane=_RETIRING)


def on_log(_name: str, ids: Mapping[str, Any]) -> None:
    """`log.appended`: the org's workgroups."""
    _queue(run, BY_ORG, (ids["org_id"],))


def on_workgroup(wg_id: UUID) -> None:
    """One workgroup's waiting sessions, for a request that must not re-run the scheduler itself (ADR-2431; rule E-92
    while the hub switch `child_anywhere` is on): only queued, like a signal, on the thread of the starts requests ask
    for (`_STARTING`), one pending entry per workgroup; nothing before a hub context is bound (the job's sweep places
    them at its next run). The request does not wait for the pass. Called by `on_waiting`, the subscriber of
    `sessions.waiting`, which such a request records (`core.after_answer`: `PUT /v1/tasks/{task}/placement`, the
    attempts after a model credential, the starts of `POST /v1/device/pr-watch`), as does an automatic attempt whose
    time is now (`agent_hub.sessions.recovery`), so the pass runs after the commit."""
    _queue(started, BY_WG, (wg_id,), lane=_STARTING)


def on_waiting(_name: str, ids: Mapping[str, Any]) -> None:
    """`sessions.waiting` (`core.after_answer`, ADR-2431): a request left waiting sessions of the workgroup for this
    worker, which places them right after its answer (`on_workgroup`)."""
    on_workgroup(UUID(str(ids["wg_id"])))


def model_retry(_where: str, params: tuple[Any, ...]) -> None:
    """The attempts a credential write left for after its answer for the owner `params[0]`
    (`sessions.model_retry.continue_later`), logged on failure; their placements follow on the thread of the starts
    requests ask for (`_STARTING`, by their `sessions.waiting`). `_where` is unused: an entry of the queue names its
    work, a restriction and its parameters."""
    from agent_hub.sessions import model_retry as retry  # noqa: PLC0415 - the sessions area imports the scheduler

    context = _context.get("hub")
    if context is None or context.pool.closed:
        return
    try:
        retry.continue_later(context, params[0])
    except Exception:
        LOG.error("the attempts after a model credential could not be created", exc_info=True)


def on_model_retry(_name: str, ids: Mapping[str, Any]) -> None:
    """`sessions.model_retry` (`core.RETRY_SIGNAL`, ADR-2431): a credential write left attempts of the owner's tasks
    for this worker, which creates them right after its answer; one pending entry per owner (`_queue`)."""
    _queue(model_retry, "", (UUID(str(ids["owner_id"])),), lane=_WRITING)


def catch_up(_where: str = "", _params: tuple[Any, ...] = ()) -> None:
    """The attempts after a stored model credential that no path created (`sessions.model_retry.catch_up`), logged on
    failure; their placements follow on the thread of the starts requests ask for (`_STARTING`, by their
    `sessions.waiting`)."""
    from agent_hub.sessions import model_retry as retry  # noqa: PLC0415 - the sessions area imports the scheduler

    context = _context.get("hub")
    if context is None or context.pool.closed:
        return
    try:
        retry.catch_up(context)
    except Exception:
        LOG.error("the attempts after a model credential could not be caught up", exc_info=True)


def catch_up_later() -> None:
    """`catch_up` queued for the job `scheduler.reschedule`, one pending entry: the attempts append audit rows, and the
    job's next sweep must not wait for them (ADR-2964)."""
    _queue(catch_up, "", (), lane=_WRITING)


def wait() -> None:
    """Wait until every queued work has run, also what was queued meanwhile, on every thread."""
    while (drain := next((found for lane in LANES if (found := lane.drain.get("drain"))), None)) is not None:
        drain.result()


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {
    "device.presence": [on_device],
    "device.capacity": [on_device],
    "wraps.stored": [on_device],
    "device.pause": [on_device],
    "device.retired": [on_retired],
    "log.appended": [on_log],
    "credit.changed": [on_log],
    WAITING_SIGNAL: [on_waiting],
    RETRY_SIGNAL: [on_model_retry],
}
