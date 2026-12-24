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
ADR-2431): `PUT /v1/tasks/{task}/placement`, the attempts after a stored model credential and the starts of `POST
/v1/device/pr-watch`; those routes bind the context themselves, as the tasks routes do. `sessions.model_retry`
(`owner_id`) is the signal of a credential write that left attempts of the owner's tasks beyond the ones it created
itself (`sessions.model_retry.IN_REQUEST`) and marked (`hub.model_retry_due`): the worker creates them
(`continue_later`), then places them. Signals carry
identifiers only and no app context: like the reconcile hints of the device area, the subscribers read with the pool
of a bound hub context (bound by the tasks routes and by the job `scheduler.reschedule`, `agent_hub.scheduler.jobs`)
and send nothing before one is bound - the job's sweep places those sessions at its next run. A subscriber only queues
the work on one background thread (the emitter may run on the event loop); failures there are logged. `wait` drains
the queue (tests, shutdown).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any
from uuid import UUID

from agent_hub import signals
from agent_hub.db.pool import transaction
from agent_hub.failover.sweep import sweep as failover_sweep
from agent_hub.http import timing
from agent_hub.scheduler.core import RETRY_SIGNAL, WAITING_SIGNAL
from agent_hub.scheduler.reschedule import BY_DEVICE, BY_ORG, BY_WG, reschedule, waiting_wgs

LOG = logging.getLogger("agent_hub.scheduler")
_context: dict[str, Any] = {}
_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="scheduler")
_pending: list[Future[None]] = []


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


def _queue(where: str, params: tuple[Any, ...]) -> None:
    if _context.get("hub") is not None:
        _pending[:] = [future for future in _pending if not future.done()]
        # the worker thread carries no context: its statements count under `signal scheduler` (agent_hub.http.timing)
        _pending.append(_worker.submit(timing.owned("signal", "scheduler", run), where, params))


def on_device(_name: str, ids: Mapping[str, Any]) -> None:
    """`device.presence` / `device.capacity`: the device's workgroups."""
    _queue(BY_DEVICE, (ids["device_id"],))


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
    if _context.get("hub") is not None:
        _pending[:] = [future for future in _pending if not future.done()]
        _pending.append(_worker.submit(timing.owned("signal", "scheduler", retired), BY_DEVICE, (ids["device_id"],)))


def on_log(_name: str, ids: Mapping[str, Any]) -> None:
    """`log.appended`: the org's workgroups."""
    _queue(BY_ORG, (ids["org_id"],))


def on_waiting(_name: str, ids: Mapping[str, Any]) -> None:
    """`sessions.waiting` (`core.after_answer`, ADR-2431): a request left waiting sessions of the workgroup for this
    worker, which places them right after its answer."""
    _queue(BY_WG, (ids["wg_id"],))


def model_retry(owner: UUID) -> None:
    """The attempts a credential write left for after its answer (`sessions.model_retry.continue_later`), logged on
    failure; their placements follow on this thread (their `sessions.waiting`)."""
    from agent_hub.sessions import model_retry as retry  # noqa: PLC0415 - the sessions area imports the scheduler

    context = _context.get("hub")
    if context is None or context.pool.closed:
        return
    try:
        retry.continue_later(context, owner)
    except Exception:
        LOG.error("the attempts after a model credential could not be created", exc_info=True)


def on_model_retry(_name: str, ids: Mapping[str, Any]) -> None:
    """`sessions.model_retry` (`core.RETRY_SIGNAL`, ADR-2431): a credential write left attempts of the owner's tasks
    for this worker, which creates them right after its answer."""
    if _context.get("hub") is not None:
        _pending[:] = [future for future in _pending if not future.done()]
        _pending.append(_worker.submit(timing.owned("signal", "scheduler", model_retry), UUID(str(ids["owner_id"]))))


def wait() -> None:
    """Wait until every queued re-scheduling has run."""
    while _pending:
        _pending.pop(0).result()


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
