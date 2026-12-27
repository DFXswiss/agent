"""Re-scheduling on presence, capacity and assignment signals (03-api.md section 4.6.2, ADR-027 section 4).

Subscribers of `device.presence` (`device_id`, `online`) and `device.capacity` (`device_id`) from the stream area
(HUB-07) and of `wraps.stored` (`device_id`, a key reached a device: ADR-075 `keys_pending`) re-run the scheduler
for the waiting sessions of the device's workgroups, and so does `device.pause` (`device_id`: a platform operator
opened a closed device again, `agent_hub.platform.pause`). `device.retired` (`device_id`: a platform operator retired
the device, `agent_hub.platform.retire`, ADR-1006) first runs one pass of the device-failure sweep
(`agent_hub.failover.sweep.sweep`: the sessions of a retired device move or end at once) and then the same
re-scheduling, both on the one background thread. `log.appended` (`org_id`, `seq`) from the orgs area does it
for the org's workgroups (a `device_assign` makes a device a candidate), and so does `credit.changed` (`org_id`) from
the billing area (credit used up or added, KOR-31, ADR-062). `sessions.waiting` (`wg_id`) is the signal of a request
that left the placement of waiting sessions of that workgroup for right after its answer (`core.after_answer`,
ADR-2431): `PUT /v1/tasks/{task}/placement` (whether the hub switch `child_anywhere` is on or off, so that request
never runs the pass itself; with the switch on rule E-92 asks the same, Review 2 of #2046 at 0420519e, finding 4), the
attempts after a stored model credential, the starts of `POST /v1/device/pr-watch`, and the next main session that a
device's report (`POST /v1/device/outbox`) or a chosen model (`PUT /v1/tasks/{task}/model`) creates (decision 10);
those routes bind the context themselves, as the tasks routes do. Its subscriber `on_waiting` queues the workgroup with
`on_workgroup`, the one entry per workgroup below, so a request and the signals of the same workgroup share one pending pass. `sessions.model_retry`
(`owner_id`) is the signal of a credential write that left attempts of the owner's tasks beyond the ones it created
itself (`sessions.model_retry.IN_REQUEST`) and marked (`hub.model_retry_due`): the worker creates them
(`continue_later`, one pending entry per owner, at most `RETRY_BATCH` tasks per entry; the owner is signalled again
while more remain), then places them. Signals carry
identifiers only and no app context: like the reconcile hints of the device area, the subscribers read with the pool
of a bound hub context (bound by the tasks routes and by the job `scheduler.reschedule`, `agent_hub.scheduler.jobs`)
and send nothing before one is bound - the job's sweep places those sessions at its next run. A subscriber only queues
the work on one background thread (the emitter may run on the event loop or in a request); failures there are logged.
`wait` drains the queue (tests, shutdown).

The queue is bounded by what it names, not by how often it is named (Review 2 of #2046 at eb162196, finding 3): the
emitter adds one entry `(work, restriction, parameters)` to `_pending` under `_lock` - an entry already pending is not
added again - and schedules the one drain on the worker when none is scheduled, so a request's part is constant
whatever the backlog. The drain takes the oldest entry off before it runs it, so a signal that comes while the pass for
the same entry runs is pending again and gives one more pass; the drain ends, under the lock, only when nothing is
pending.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any
from uuid import UUID

from agent_hub import signals
from agent_hub.db.pool import transaction
from agent_hub.failover.sweep import sweep as failover_sweep
from agent_hub.http import timing
from agent_hub.scheduler.core import RETRY_SIGNAL, WAITING_SIGNAL
from agent_hub.scheduler.reschedule import BY_DEVICE, BY_ORG, BY_WG, reschedule, waiting_wgs

type Work = Callable[[str, tuple[Any, ...]], None]
type Entry = tuple[Work, str, tuple[Any, ...]]

LOG = logging.getLogger("agent_hub.scheduler")
_context: dict[str, Any] = {}
_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="scheduler")
_lock = threading.Lock()
_pending: OrderedDict[Entry, None] = OrderedDict()  # the work not started yet, each entry once, oldest first
_drain: dict[str, Future[None]] = {}  # "drain": the one drain scheduled or running on the worker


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


def _queue(work: Work, where: str, params: tuple[Any, ...]) -> None:
    """`work(where, params)` pending once on the worker: one entry and at most one submit under the lock."""
    if _context.get("hub") is None:
        return
    with _lock:
        _pending[(work, where, params)] = None
        if "drain" not in _drain:
            # the worker thread carries no context: its statements count as `signal scheduler` (agent_hub.http.timing)
            _drain["drain"] = _worker.submit(timing.owned("signal", "scheduler", _drained))


def _drained() -> None:
    """On the worker: the pending work, oldest first, each taken off before it runs, until nothing is pending."""
    while True:
        with _lock:
            if not _pending:
                del _drain["drain"]
                return
            (work, where, params), _ = _pending.popitem(last=False)
        try:
            work(where, params)
        except Exception:
            LOG.error("scheduler.signal_failed work=%s", getattr(work, "__name__", work), exc_info=True)


def on_device(_name: str, ids: Mapping[str, Any]) -> None:
    """`device.presence` / `device.capacity`: the device's workgroups."""
    _queue(run, BY_DEVICE, (ids["device_id"],))


def retired(where: str, params: tuple[Any, ...]) -> None:
    """After a retirement: one pass of the device-failure sweep, then the waiting sessions of the device's workgroups
    (each logged on failure; the 15 s job `failover.sweep` is the fallback)."""
    context = _context.get("hub")
    if context is None or context.pool.closed:
        return
    try:
        failover_sweep(context)
    except Exception:
        LOG.error("the sessions of a retired device could not be swept", exc_info=True)
    run(where, params)


def on_retired(_name: str, ids: Mapping[str, Any]) -> None:
    """`device.retired` (ADR-1006): the device-failure sweep at once (a retired device has failed), then the
    device's workgroups, on the one background thread in this order."""
    _queue(retired, BY_DEVICE, (ids["device_id"],))


def on_log(_name: str, ids: Mapping[str, Any]) -> None:
    """`log.appended`: the org's workgroups."""
    _queue(run, BY_ORG, (ids["org_id"],))


def on_workgroup(wg_id: UUID) -> None:
    """One workgroup's waiting sessions, for a request that must not re-run the scheduler itself (ADR-2431; rule E-92
    while the hub switch `child_anywhere` is on): only queued on the one background thread, like a signal, one pending
    entry per workgroup; nothing before a hub context is bound (the job's sweep places them at its next run). The
    request does not wait for the pass. Called by `on_waiting`, the subscriber of `sessions.waiting`, which such a
    request records (`core.after_answer`: `PUT /v1/tasks/{task}/placement`, the attempts after a model credential, the
    starts of `POST /v1/device/pr-watch`), so the pass runs after the request's commit."""
    _queue(run, BY_WG, (wg_id,))


def on_waiting(_name: str, ids: Mapping[str, Any]) -> None:
    """`sessions.waiting` (`core.after_answer`, ADR-2431): a request left waiting sessions of the workgroup for this
    worker, which places them right after its answer (`on_workgroup`)."""
    on_workgroup(UUID(str(ids["wg_id"])))


def model_retry(_where: str, params: tuple[Any, ...]) -> None:
    """The attempts a credential write left for after its answer for the owner `params[0]`
    (`sessions.model_retry.continue_later`), logged on failure; their placements follow on this thread (their
    `sessions.waiting`). `_where` is unused: an entry of the queue names its work, a restriction and its parameters."""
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
    _queue(model_retry, "", (UUID(str(ids["owner_id"])),))


def wait() -> None:
    """Wait until every queued re-scheduling has run, also what was queued meanwhile."""
    while (drain := _drain.get("drain")) is not None:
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
