"""The hub's continuations after a refusal of the model provider as the hub hands them (ADR-4686).

They travel as notices of the kind `supervision`, the hub's wakes of a session that stands still: every runner that
hands such a wake hands these, an older one as well, and no new kind is needed. The texts are the hub's own.

- `listed`: the newest `planned` row of each resting main session of the device (`agent_hub.sessions.model_wake`) that
  is due and not delivered, while no turn of the session began after its stop, its task is open, it waits for no access,
  the urgency rule does not hold it and no person stopped or interrupted it. There is no window: a device that was away
  finds it when it is back. While a limit holds the session's access it is not listed, and of several sessions on one
  access only the oldest continuation is: its answer tells it for the others, which follow with the next listings.
- `outcome`: `delivered` appends the `delivered` row once with its audit row; a repeated report writes nothing. `held`
  and `refused` change nothing. A continuation that is not one of the session's on the device is `404 not_found`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.recorder import unchanged
from agent_hub.autofix.delivery import prompt_id
from agent_hub.errors import HubError, busy
from agent_hub.models import limits
from agent_hub.sessions.model_wake import DELIVERED, Stop, Wake, accesses, write
from agent_hub.sessions.taskstate import Actor, TaskRow, lock_task

LOCK_WAIT_MS = 50
"""How long the delivery waits for the task's row and the global audit lock (as `agent_hub.notices.supervision`)."""
LINE = "your last turn ended because the model provider refused a request, and the work continues."
"""The sender line after the platform's prefix."""
CAUSES = {
    "model_rate_limit": "a rate limit",
    "model_overloaded": "an overload",
    "model_server_error": "an error of its server",
    "model_authentication_failed": "a refused login, which is renewed or replaced now",
}
TEXT = (
    "The model provider refused the last request of your last turn ({cause}), so that turn ended early. Continue the"
    " interrupted work where you stopped. If nothing of it is left to do, say so in one sentence and end your turn."
)
_LISTED = (
    "SELECT w.id, s.id, w.reason FROM hub.session s"
    " CROSS JOIN LATERAL (SELECT e.id, e.reason, e.stop_seq, e.due_at FROM hub.model_wake e WHERE e.session_id = s.id"
    " AND e.event = 'planned' ORDER BY e.stop_seq DESC LIMIT 1) w"
    " WHERE s.device_id = %(device)s AND s.state NOT IN ('stopped', 'failed') AND s.state IN ('idle', 'suspended')"
    " AND s.depth = 0 AND w.due_at <= %(now)s"
    " AND NOT EXISTS (SELECT 1 FROM hub.model_wake d WHERE d.wake_id = w.id AND d.event = 'delivered')"
    " AND COALESCE((SELECT n.seq FROM hub.session_transition n WHERE n.session_id = s.id AND n.state = 'working'"
    " ORDER BY n.seq DESC LIMIT 1), 0) < w.stop_seq"
    " AND (SELECT t.state FROM hub.task t WHERE t.id = s.task_id) <> 'closed'"
    " AND s.id = (SELECT x.id FROM hub.session x WHERE x.task_id = s.task_id AND x.depth = 0"
    " ORDER BY x.created_at DESC, x.id DESC LIMIT 1)"
    " AND NOT EXISTS (SELECT 1 FROM hub.session_access q WHERE q.session_id = s.id AND q.wait IS NOT NULL)"
    " AND NOT EXISTS (SELECT 1 FROM hub.urgency_hold u WHERE u.session_id = s.id AND u.released_at IS NULL)"
    " AND NOT EXISTS (SELECT 1 FROM hub.audit a WHERE a.session_id = s.id AND a.action = 'session.control'"
    " AND (a.detail->>'action' = 'stop' OR (a.detail->>'action' = 'interrupt' AND a.at >= COALESCE("
    "(SELECT max(v.received_at) FROM hub.session_transition v WHERE v.session_id = s.id AND v.state = 'working'),"
    " '-infinity'::timestamptz))))"
    " ORDER BY w.due_at, w.id LIMIT %(limit)s"
)
"""Read from the device's live sessions (`session_device_live`) by lookups per session, as
`agent_hub.notices.early_stop._LISTED` reads its continuations (ADR-1191)."""
_ONE = (
    "SELECT w.task_id, w.session_id, w.stop_seq, w.reason, w.at, EXISTS (SELECT 1 FROM hub.model_wake d"
    " WHERE d.wake_id = w.id AND d.event = 'delivered') FROM hub.model_wake w JOIN hub.session s ON s.id = w.session_id"
    " WHERE w.id = %s AND w.event = 'planned' AND w.session_id = %s AND s.device_id = %s"
)
"""The continuation of the session on the device, whatever the session does now, and whether it was delivered."""


def listed(connection: Any, device: UUID, limit: int, now: datetime) -> list[dict[str, Any]]:
    """At most `limit` continuations the device is to hand now, the oldest first; none for a `limit` below one."""
    params = {"device": device, "now": now, "limit": max(limit, 0)}
    return [
        {
            "id": str(wake),
            "kind": "supervision",
            "session_id": str(session),
            "prompt_id": str(prompt_id(cast(UUID, wake), cast(UUID, session))),
            "text": TEXT.format(cause=CAUSES[reason]),
            "line": LINE,
            "covers": [str(wake)],
        }
        for wake, session, reason in _paced(connection, connection.execute(_LISTED, params).fetchall(), now)
    ]


def _paced(connection: Any, found: list[Any], now: datetime) -> list[Any]:
    """The continuations of `found` that may start now: none on an access a limit holds, one per access."""
    keys = accesses(connection, [row[1] for row in found]) if found else {}
    taken = set(limits.states(connection, keys.values(), now))
    chosen = []
    for row in found:
        key = keys.get(row[1])
        if key is None or key not in taken:
            chosen.append(row)
            taken |= set() if key is None else {key}
    return chosen


def outcome(connection: Any, device: UUID, key: UUID, outcome: str, *, session: UUID, now: datetime) -> dict[str, Any]:
    """The device's outcome of the continuation `key` handed to `session` (module docstring)."""
    row = connection.execute(_ONE, (key, session, device)).fetchone()
    if row is None:
        raise HubError("not_found")
    if outcome != DELIVERED:
        unchanged()
        return {"state": "open"}
    if row[5]:
        unchanged()  # a repeated report, answered from a read
        return {"state": DELIVERED}
    connection.execute(f"SET LOCAL lock_timeout = '{LOCK_WAIT_MS}ms'")
    try:
        task = cast(TaskRow, lock_task(connection, row[0]))
        wake = Wake(Stop(*row[:5]), DELIVERED, wake=key, device=device)
        if not write(connection, task, wake, now, actor=Actor("device", device)):
            unchanged()  # a report that raced another one
    except psycopg.errors.LockNotAvailable as held:
        raise busy() from held
    return {"state": DELIVERED}
