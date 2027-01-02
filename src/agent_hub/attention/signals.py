"""After-commit work of the attention area on internal signals (ADR-027 section 4; ADR-4783).

What a task's record says of its work also depends on rows no writer of the task touches: the presence and the
assignment of a device, and the clock. Each of them announces its change, and the record follows by that event, not by
an interval (KONZEPT E-105). The attempt of a placed test is a part of the task, so its state and its record follow
`run.placement` together (`agent_hub.sessions.signals`, ADR-4759).

- `device.presence` and `device.retired`: `agent_hub.sessions.signals` settles the tasks with a part on the device, with
  their records, and then calls `follow_device`, for the records of the other tasks that depend on it: a resting session
  there with a wait for GitHub or a due continuation, or a record that says that the hub goes on by itself or that
  nobody knows (a waiting prompt, a silence before; `DEVICE_RECORDS`).
- `log.appended` (`org_id`) and `device.retired`: the devices of an organization or of its workgroups changed, on which
  the record of a task that waits for a place depends (`follow_waiting`, `Inputs.device_assigned`).
- `attention.timed`: a record began to wait until a time (`store.TIMED`). The subscriber wakes the job `attention.waits`
  (`follow_times`), which derives the records whose time has passed, each with the state of its task (`settle`), and
  begins again at the next such time.
- `attention.moved`: records came or changed their category or reason (`store.MOVED`). The subscriber wakes the job
  `attention.organizations`, which counts what the start page names of the other organizations
  (`agent_hub.attention.organizations`).
- `terminal.held` (`task_id`, `agent_hub.terminal.routes`): a person's terminal holds the task open from now on, which
  the join of its tunnel stores without a look at the record. The device's report of the rest ends the hold and derives
  the record itself (`agent_hub.contexts.outbox`).

`follow` looks at the tasks without a lock (`store.moved`) and refreshes only those whose record would change, each in a
short transaction of its own, after the commit of what changed, on the notification worker. A task whose look or
refresh fails is logged and holds back no other. It takes the audit lock
first like every writer of a record. Its wait for a lock is bounded (`agent_hub.jobs.turns`, ADR-4716 section 7): a lock
held longer ends the work, and `attention.recheck` is woken to finish it, whose search finds the same tasks. That job
stays the safety net for a signal that was lost with its process, and logs what it still had to correct, for either
cause.

The queue is bounded by the organizations, devices and tasks it names, not by how often they are named (as
`agent_hub.sessions.signals`).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub import signals
from agent_hub.attention import organizations, store
from agent_hub.attention.derive import HUB_CONTINUES, HUB_UNKNOWN, MODEL_RETRY
from agent_hub.audit.chain import wait_audit_lock
from agent_hub.jobs.runner import wake
from agent_hub.jobs.turns import AGAIN_S, REFUSED, WAITS_MS, bound
from agent_hub.notifications import signals as worker
from agent_hub.sessions import taskstate
from agent_hub.sessions.effects import Effects

LOG = logging.getLogger("agent_hub.attention")
RECHECK = "attention.recheck"
WAITS = "attention.waits"
WAITS_INTERVAL_S = 60.0
"""The interval of the job `attention.waits`: a pass begins the next one earlier only for a time before that."""
BATCH = 20
"""The tasks one unlocked look reads."""
DEVICE_RECORDS = (
    "SELECT s.task_id FROM hub.session s JOIN hub.task_attention a ON a.task_id = s.task_id"
    " WHERE s.device_id = %(device)s AND s.state NOT IN ('stopped', 'failed') AND a.reason <> 'closed'"
    " AND (s.github_wait_until > %(now)s OR s.retry_wait_until > %(now)s"
    f" OR a.hub_next IN ('{HUB_CONTINUES}', '{HUB_UNKNOWN}'))"
    " GROUP BY 1 ORDER BY 1"
)
"""The tasks whose record depends on the device (module docstring), from its sessions that have not ended (the partial
index `session_device_open`), never from its history."""
WAITING_OF_ORG = "SELECT id FROM hub.task WHERE state = 'scheduling' AND org_id = %(id)s ORDER BY id"
"""The tasks of an organization that wait for a place."""
WAITING_OF_DEVICE = (
    "SELECT id FROM hub.task WHERE state = 'scheduling'"
    " AND org_id IN (SELECT m.org_id FROM hub.org_member m WHERE m.principal_id = %(id)s) ORDER BY id"
)
"""The same of every organization the device is or was a member of: a retirement may end its memberships first."""
TIMED_REASONS = [MODEL_RETRY[1]]
"""The waits whose time is read when the record is derived, so no writer of the task runs when it passes: the job of
the times settles the task and its record then (`settle`). Every other wait with a time is a part of the task
(ADR-4759): its end moves the task's state (`agent_hub.operations.jobs.settle_lagging`)."""
TIMES_PASSED = "SELECT task_id FROM hub.task_attention WHERE reason = ANY(%(timed)s) AND wait_until <= %(now)s"
"""The waits whose time has passed."""
NEXT_TIME = "SELECT min(wait_until) FROM hub.task_attention WHERE reason = ANY(%(timed)s) AND wait_until > %(now)s"
_lock = threading.Lock()
_pending: set[tuple[str, UUID]] = set()
"""What a queued piece of work has yet to read: the signal's kind and the organization, device or task it names."""


def _moved(context: Any, connection: Any, task_ids: Sequence[UUID]) -> list[UUID]:
    """The tasks of one batch whose record would change (`store.moved`). A batch that fails is looked at task by task,
    so the one that fails holds back no other."""
    try:
        with connection.transaction():
            return store.moved(connection, task_ids, context.clock())
    except Exception:
        if connection.closed:
            raise
        if len(task_ids) == 1:
            LOG.exception("attention.follow look task=%s failed", task_ids[0])
            return []
        LOG.warning("attention.follow a batch of %d tasks failed", len(task_ids), exc_info=True)
    return [found for task_id in task_ids for found in _moved(context, connection, [task_id])]


def settle(
    connection: Any, task_id: UUID, now: datetime, effects: Effects, *, pull_known: Mapping[UUID, str] | None = None
) -> bool:
    """The task of a wait whose time has passed, in the caller's transaction: its state is derived first and its record
    with it, both at `now` (`taskstate.settle`), so the two never disagree until the comparison of the operations' job
    runs (`agent_hub.operations.jobs.settle_lagging`). At the last time of a continuation the task is `idle` with the
    class of its stop in the step that makes its record `needs_decision/model_refused`. Whether the record changed.
    `pull_known`: what the caller found of the task's pull requests (`store.refresh`); the one refresh of the record
    in that step takes it, so a task whose pull requests moved is settled like every other and its record is stored
    and sent once, never first without that knowledge.

    The audit lock comes first, as for every writer of a task row; the caller bounded the waits (`bound`). A task whose
    stored state holds costs the one statement that locks its row and reads its parts more than `store.refresh`."""
    wait_audit_lock(connection)
    taskstate.settle(connection, task_id, now, taskstate.HUB, effects, pull_known=pull_known)
    return any(frame == store.FRAME for _audience, frame, _data, _wg in effects.frames)


def follow(context: Any, task_ids: Sequence[UUID], *, timed: bool = False) -> int:
    """Refresh the records of `task_ids` that no longer say what is (module docstring); how many changed. `timed`: the
    time of their wait has passed, so the state of each task is settled with its record (`settle`)."""
    changed = 0
    with context.pool.connection() as connection:
        due: list[UUID] = []
        for start in range(0, len(task_ids), BATCH):
            due += _moved(context, connection, task_ids[start : start + BATCH])
        for task_id in due:
            effects = Effects()
            try:
                with connection.transaction():
                    bound(connection, WAITS_MS[0])
                    if timed:
                        changed += settle(connection, task_id, context.clock(), effects)
                    else:
                        changed += store.refresh(connection, task_id, context.clock(), effects)
            except REFUSED:
                wake(RECHECK, after=AGAIN_S)  # it finds this task and the ones after it
                break
            except Exception:
                if connection.closed:
                    raise
                LOG.exception("attention.follow task=%s failed", task_id)
                continue
            effects.flush()
    return changed


def _found(context: Any, query: str, params: Mapping[str, Any]) -> list[UUID]:
    with context.pool.connection() as connection:
        return [row[0] for row in connection.execute(query, params).fetchall()]


def follow_device(context: Any, device_id: UUID) -> int:
    """The records that depend on the device follow it (`DEVICE_RECORDS`); how many changed."""
    return follow(context, _found(context, DEVICE_RECORDS, {"device": device_id, "now": context.clock()}))


def follow_waiting(context: Any, query: str, ident: UUID) -> int:
    """The records of the tasks that wait for a place follow the devices of their organization (`WAITING_OF_ORG`,
    `WAITING_OF_DEVICE`); how many changed."""
    return follow(context, _found(context, query, {"id": ident}))


def follow_times(context: Any) -> int:
    """The job `attention.waits`: derive the records whose time has passed, each with the state of its task (`settle`),
    and begin again when the next one passes (module docstring); how many changed."""
    now = context.clock()
    params = {"timed": TIMED_REASONS, "now": now}
    changed = follow(context, _found(context, TIMES_PASSED, params), timed=True)
    with context.pool.connection() as connection:
        [(until,)] = connection.execute(NEXT_TIME, params).fetchall()
    if until is not None and (left := (until - now).total_seconds()) < WAITS_INTERVAL_S:
        wake(WAITS, after=left)
    return changed


def _once(kind: str, ident: UUID, run: Callable[[Any], object]) -> None:
    """Queue `run` on the notification worker, one pending piece of work per kind and ID (module docstring)."""
    key = (kind, ident)

    def work(context: Any) -> None:
        with _lock:
            _pending.discard(key)
        run(context)

    with _lock:
        if key in _pending:
            return
        _pending.add(key)
    if not worker.queue(work):
        with _lock:  # no context is bound: nothing was queued, and the next signal must queue again
            _pending.discard(key)


def on_log(_name: str, ids: Mapping[str, Any]) -> None:
    """`log.appended`: the tasks of the organization that wait for a place."""
    org = UUID(str(ids["org_id"]))
    _once("org", org, lambda context: follow_waiting(context, WAITING_OF_ORG, org))


def on_retired(_name: str, ids: Mapping[str, Any]) -> None:
    """`device.retired`: the tasks of the device's organizations that wait for a place."""
    device = UUID(str(ids["device_id"]))
    _once("device", device, lambda context: follow_waiting(context, WAITING_OF_DEVICE, device))


def on_terminal(_name: str, ids: Mapping[str, Any]) -> None:
    """`terminal.held`: the task whose device joined the tunnel of a person's terminal."""
    task = UUID(str(ids["task_id"]))
    _once("terminal", task, lambda context: follow(context, [task]))


def on_timed(_name: str, _ids: Mapping[str, Any]) -> None:
    """`attention.timed`: the job of the times looks when the next one passes."""
    wake(WAITS)


def on_moved(_name: str, _ids: Mapping[str, Any]) -> None:
    """`attention.moved`: the job of the organizations counts what moved."""
    wake(organizations.JOB)


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {
    "log.appended": [on_log],
    "device.retired": [on_retired],
    store.TIMED: [on_timed],
    store.MOVED: [on_moved],
    "terminal.held": [on_terminal],
}
