"""Controls the hub accepted for a session and whether they arrived (`POST /v1/sessions/{session}/control`).

The hint `session.control` is a content-free WebSocket frame: the hub never queues it for a device that is not
connected, and a device whose socket does not read its frames in time loses it - the socket's buffer is replaced by one
`reconcile` (`agent_hub.stream.ws`). On 2026-12-03 seven stops of three sessions were answered `ok` and only one
reached the runner. A control the hub accepted therefore never depends on that hint alone:

- **Stop**: the hub moves a session with a device to `stopping` itself (`agent_hub.tasks.service.control`), like the
  stop of a closing task. The device state lists the session `stopping`, and every reconcile of the device stops it
  (`agent_runner.sessions.service`); the hint only makes that immediate. A stop that does not end is ended by the
  watchdog (`agent_hub.failover.watchdog`, `stalled`).
- **Interrupt**: the device state names the newest interrupt of a `working` session that has not taken effect yet
  (`pending_interrupts`, the field `interrupt_at` of the session in `GET /v1/device/state`): no transition of the
  session reached the hub at or after the interrupt (an interrupt ends the turn: the guest reports `idle`). The
  runner carries out each such interrupt once (`agent_runner.prompts.deliver.Deliverer.interrupts`).

`undelivered(connection, session, now, window)` tells `GET /v1/sessions/{session}` (`session show`) about a control
that has not taken effect `UNDELIVERED_AFTER` after the hub accepted it: `{action, at, since, reason}` with the reason
`device_offline` (the session's device is not online, or it has none) or `not_carried_out` (the device is online and
has not carried it out). A stop counts from the session's transition into `stopping`, an interrupt from its audit row
`session.control`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.sessions.derive import STOPPING, WORKING
from agent_hub.stream import presence

Connection = psycopg.Connection[Any]
UNDELIVERED_AFTER = timedelta(seconds=60)
"""How long a control may take before `session show` names it as not arrived: two reconcile periods of the runner
(every 30 s) and the time a guest needs to carry it out."""
_INTERRUPTS = (
    "SELECT s.id, max(a.at) FROM hub.session s JOIN hub.audit a ON a.session_id = s.id"
    " AND a.action = 'session.control' AND a.detail->>'action' = 'interrupt'"
    " WHERE s.id = ANY(%s::uuid[]) AND s.state = %s"
    " AND a.at >= COALESCE((SELECT max(t.received_at) FROM hub.session_transition t WHERE t.session_id = s.id),"
    " '-infinity'::timestamptz)"
    " GROUP BY s.id"
)


def pending_interrupts(connection: Connection, session_ids: Sequence[str]) -> dict[str, datetime]:
    """The newest interrupt of each `working` session among `session_ids` that has not taken effect yet (module
    docstring), by session ID."""
    if not session_ids:
        return {}
    rows = connection.execute(_INTERRUPTS, (sorted(set(session_ids)), WORKING)).fetchall()
    return {str(row[0]): row[1] for row in rows}


def _stopping_since(connection: Connection, session_id: UUID | str) -> datetime | None:
    found = connection.execute(
        "SELECT received_at FROM hub.session_transition WHERE session_id = %s AND state = %s ORDER BY seq DESC LIMIT 1",
        (session_id, STOPPING),
    ).fetchone()
    return None if found is None else found[0]


def undelivered(
    connection: Connection, session: Mapping[str, Any], now: datetime, window: int
) -> dict[str, str] | None:
    """The control of `session` (its API row) that has not taken effect `UNDELIVERED_AFTER` after the hub accepted
    it, with its reason (module docstring); None when there is none."""
    session_id, state = session.get("session_id"), session.get("state")
    if session_id is None or session.get("local_session"):
        return None
    if state == STOPPING:
        action, at = "stop", _stopping_since(connection, session_id)
    elif state == WORKING:
        action, at = "interrupt", pending_interrupts(connection, [str(session_id)]).get(str(session_id))
    else:
        return None
    if at is None or now - at < UNDELIVERED_AFTER:
        return None
    device = session.get("device_id")
    online = device is not None and presence.is_online(connection, device, now, window)
    return {
        "action": action,
        "at": format_time(at),
        "since": format_time(at + UNDELIVERED_AFTER),
        "reason": "not_carried_out" if online else "device_offline",
    }
