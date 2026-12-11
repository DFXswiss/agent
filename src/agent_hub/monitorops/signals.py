"""The end of a turn of a monitor's main session (ADR-940 section 7, P3): the subscriber of `task.state` (`task_id`,
`state`) with `idle` - a turn ended - orders the notice `turn_end` when a monitor wake or the owner's hosted
orchestrator started that turn (`notices.turn_ended`), and tells the device of the owner's orchestrator
(`reconcile {}`) after the commit.

Like `agent_hub.modes.signals` it reads with the pool of the bound hub context and queues the work on one background
thread (`wait` drains it); without a bound context it does nothing. A failure is logged and never affects the emitter.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any
from uuid import UUID

from agent_hub import signals
from agent_hub.db.pool import transaction
from agent_hub.device import signals as device_signals
from agent_hub.monitorops import notices
from agent_hub.sessions.effects import Effects

LOG = logging.getLogger("agent_hub.monitorops")
IDLE = "idle"
_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="monitor-notices")
_pending: list[Future[None]] = []


def run(context: Any, task_id: UUID) -> None:
    """One look at the ended turn (module docstring)."""
    if context.pool.closed:
        return
    try:
        effects = Effects()
        with transaction(context.pool) as connection:
            ordered = notices.turn_ended(connection, task_id, context.clock())
            if ordered is not None:
                for device in notices.devices_of(connection, ordered):
                    effects.hint(device, "reconcile", {})
        effects.flush()
    except Exception:
        LOG.error("the notice of a monitor's ended turn could not be ordered", exc_info=True)


def on_task_state(_name: str, ids: Mapping[str, Any]) -> None:
    """Queue a look at an ended turn (never blocks the emitter)."""
    context = device_signals.bound()
    if context is None or ids["state"] != IDLE:
        return
    _pending[:] = [future for future in _pending if not future.done()]
    _pending.append(_worker.submit(run, context, ids["task_id"]))


def wait() -> None:
    """Wait until every queued look has run."""
    while _pending:
        _pending.pop(0).result()


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {"task.state": [on_task_state]}
