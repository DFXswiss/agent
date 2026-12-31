"""After-commit work of the attention area on internal signals (ADR-027 section 4; ADR-4783).

What a task's record says of its work also depends on rows no writer of the task touches: the ticket and the attempt of
a placed test, the presence and the assignment of a device, and the clock. Each of them announces its change, and the
record follows by that event, not by an interval (KONZEPT E-105):

- `run.moved` (`session_id`; `agent_hub.runplace.store.MOVED`): the placed test of a session began to queue, began on
  its computer or ended (`follow_run`). Emitted after the commit by the source's poll that opened its ticket, the
  target's report, the source's cancel, the source's poll or close that found or made the attempt ended, and the job
  that ends every attempt while the switch is off.
- `device.presence` and `device.retired`: `agent_hub.sessions.signals` settles the tasks whose state depends on the
  device and then calls `follow_device`, for the records that depend on it while the task's state does not: a session
  with a turn, a start or a wait of its own on the device, a record that says that the hub goes on by itself or that
  nobody knows (a waiting prompt, a test that waits, a silence before), and a test that runs on the device for a session
  elsewhere (`DEVICE_RECORDS`).
- `log.appended` (`org_id`) and `device.retired`: the devices of an organization or of its workgroups changed, on which
  the record of a task that waits for a place depends (`follow_waiting`, `Inputs.device_assigned`).
- `attention.timed`: a record began to wait until a time (`store.TIMED`). The subscriber wakes the job `attention.waits`
  (`follow_times`), which derives the records whose time has passed and begins again at the next such time.

`follow` looks at the tasks without a lock (`store.moved`) and refreshes only those whose record would change, each in a
short transaction of its own. The attempt's writer holds the ticket's row and never the audit lock, so this work runs
after its commit, on the notification worker, and takes the audit lock first like every writer of a record. Its wait for
a lock is bounded (`agent_hub.jobs.turns`, ADR-4716 section 7): a lock held longer ends the work, and
`attention.recheck` is woken to finish it, whose search finds the same tasks. That job stays the safety net for a signal
that was lost with its process, and logs what it still had to correct.

The queue is bounded by the sessions, organizations and devices it names, not by how often they are named (as
`agent_hub.sessions.signals`).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from typing import Any
from uuid import UUID

from agent_hub import signals
from agent_hub.attention import store
from agent_hub.attention.derive import GITHUB_WAIT, HUB_CONTINUES, HUB_UNKNOWN, MODEL_RETRY
from agent_hub.jobs.runner import wake
from agent_hub.jobs.turns import AGAIN_S, REFUSED, WAITS_MS, bound
from agent_hub.notifications import signals as worker
from agent_hub.runplace.store import MOVED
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
    f" AND (s.state IN ({store.ON_ITS_WAY}) OR s.github_wait_until > %(now)s OR s.retry_wait_until > %(now)s"
    f" OR a.hub_next IN ('{HUB_CONTINUES}', '{HUB_UNKNOWN}'))"
    " UNION SELECT p.task_id FROM hub.run_placement p WHERE p.target = %(device)s"
    " AND p.state IN ('placed', 'accepted', 'running') AND p.state = 'running'"
    " ORDER BY 1"
)
"""The tasks whose record depends on the device (module docstring), from its sessions that have not ended (the partial
index `session_device_open`) and the attempts that live on it (`run_placement_target`), never from its history."""
WAITING_OF_ORG = "SELECT id FROM hub.task WHERE state = 'scheduling' AND org_id = %(id)s ORDER BY id"
"""The tasks of an organization that wait for a place."""
WAITING_OF_DEVICE = (
    "SELECT id FROM hub.task WHERE state = 'scheduling'"
    " AND org_id IN (SELECT m.org_id FROM hub.org_member m WHERE m.principal_id = %(id)s) ORDER BY id"
)
"""The same of every organization the device is or was a member of: a retirement may end its memberships first."""
TIMED_REASONS = [GITHUB_WAIT[1], MODEL_RETRY[1]]
TIMES_PASSED = "SELECT task_id FROM hub.task_attention WHERE reason = ANY(%(timed)s) AND wait_until <= %(now)s"
"""The waits whose time has passed."""
NEXT_TIME = "SELECT min(wait_until) FROM hub.task_attention WHERE reason = ANY(%(timed)s) AND wait_until > %(now)s"
_lock = threading.Lock()
_pending: set[tuple[str, UUID]] = set()
"""What a queued piece of work has yet to read: the signal's kind and the session, organization or device it names."""


def follow(context: Any, task_ids: Sequence[UUID]) -> int:
    """Refresh the records of `task_ids` that no longer say what is (module docstring); how many changed."""
    changed = 0
    with context.pool.connection() as connection:
        due: list[UUID] = []
        for start in range(0, len(task_ids), BATCH):
            with connection.transaction():
                due += store.moved(connection, task_ids[start : start + BATCH], context.clock())
        for task_id in due:
            effects = Effects()
            try:
                with connection.transaction():
                    bound(connection, WAITS_MS[0])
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


def follow_run(context: Any, session_id: UUID) -> int:
    """The record of the session's task follows its placed test; how many changed."""
    return follow(context, _found(context, "SELECT task_id FROM hub.session WHERE id = %(id)s", {"id": session_id}))


def follow_waiting(context: Any, query: str, ident: UUID) -> int:
    """The records of the tasks that wait for a place follow the devices of their organization (`WAITING_OF_ORG`,
    `WAITING_OF_DEVICE`); how many changed."""
    return follow(context, _found(context, query, {"id": ident}))


def follow_times(context: Any) -> int:
    """The job `attention.waits`: derive the records whose time has passed, and begin again when the next one passes
    (module docstring); how many changed."""
    now = context.clock()
    params = {"timed": TIMED_REASONS, "now": now}
    changed = follow(context, _found(context, TIMES_PASSED, params))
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


def on_run_moved(_name: str, ids: Mapping[str, Any]) -> None:
    """`run.moved`: the record of the session's task."""
    session = UUID(str(ids["session_id"]))
    _once("run", session, lambda context: follow_run(context, session))


def on_log(_name: str, ids: Mapping[str, Any]) -> None:
    """`log.appended`: the tasks of the organization that wait for a place."""
    org = UUID(str(ids["org_id"]))
    _once("org", org, lambda context: follow_waiting(context, WAITING_OF_ORG, org))


def on_retired(_name: str, ids: Mapping[str, Any]) -> None:
    """`device.retired`: the tasks of the device's organizations that wait for a place."""
    device = UUID(str(ids["device_id"]))
    _once("device", device, lambda context: follow_waiting(context, WAITING_OF_DEVICE, device))


def on_timed(_name: str, _ids: Mapping[str, Any]) -> None:
    """`attention.timed`: the job of the times looks when the next one passes."""
    wake(WAITS)


SUBSCRIBERS: Mapping[str, Sequence[signals.Subscriber]] = {
    MOVED: [on_run_moved],
    "log.appended": [on_log],
    "device.retired": [on_retired],
    store.TIMED: [on_timed],
}
