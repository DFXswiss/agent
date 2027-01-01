"""Controls the hub accepted for a session and whether they arrived (`POST /v1/sessions/{session}/control`).

The hint `session.control` is a content-free WebSocket frame: the hub never queues it for a device that is not
connected, and a device whose socket does not read its frames in time loses it - the socket's buffer is replaced by one
`reconcile` (`agent_hub.stream.ws`). On 2026-12-03 seven stops of three sessions were answered `ok` and only one
reached the runner. A control the hub accepted therefore never depends on that hint alone:

- **Stop**: the hub moves a session with a device to `stopping` itself (`agent_hub.tasks.service.control`), like the
  stop of a closing task. The device state lists the session `stopping`, and every reconcile of the device stops it
  (`agent_runner.sessions.service`); the hint only makes that immediate. A stop that does not end is ended by the
  watchdog (`agent_hub.failover.watchdog`, `stalled`).
- **Interrupt**: the device state names the newest interrupt the hub accepted during the current turn of a `working`
  session while that turn lasts (`pending_interrupts`, the field `interrupt_at` of the session in
  `GET /v1/device/state`). An interrupt ends the turn - the guest reports `idle` -, so a turn that goes on has not
  taken it yet; an interrupt sent while there was no turn (the session waited for input or still started: the guest's
  `Escape` ends nothing then) is nothing to carry out. The runner carries out each such interrupt once
  (`agent_runner.prompts.deliver.Deliverer.interrupts`). Limit: the hub knows a turn from the device's `working`
  report; an interrupt sent after the turn began on the device but before that report reached the hub (the outbox lag,
  seconds when the device's store is busy) counts as sent without a turn - with a lost hint it is neither carried out
  nor named.

`undelivered(connection, session, now, window)` tells `GET /v1/sessions/{session}` (`session show`) about a control
that has not taken effect two online windows of a device after the hub accepted it (`window`, the hub's
`device_online_seconds`: within one the device reconciles and carries out what it reads, the second is its margin):
`{action, at, since, reason}` with the reason `device_offline` (the session's device is not online, or it has none) or
`not_carried_out` (the device is online and the control has not taken effect: the interrupted turn still runs, the
stopped session has not ended - the hub cannot tell a stop that never arrived from one still on its way, since the
device's own `stopping` repeats the hub's). A stop counts from the `stopping` the hub made
itself - a stop of a person or of a closing task; a `stopping` the device reported is its own stop, which it carries
out -, an interrupt from its audit row `session.control`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.db import kept
from agent_hub.db.arrays import uuid_array
from agent_hub.sessions.derive import STOPPING, WORKING
from agent_hub.stream import presence

Connection = psycopg.Connection[Any]
INTERRUPTIBLE = (WORKING,)
"""The state in which an interrupt ends something: a turn. In a start state the guest's `Escape` ends nothing (the
first prompt is typed after it), and a session that waits for input has no turn to end."""
_RUN_START = (
    "(SELECT t.received_at FROM hub.session_transition t WHERE t.session_id = s.id AND t.seq > COALESCE(("
    "SELECT max(o.seq) FROM hub.session_transition o WHERE o.session_id = s.id AND o.state <> ALL(%s)), 0)"
    " ORDER BY t.seq LIMIT 1)"
)
"""SQL over `hub.session s`: when its current run began - its first transition after the last one into a state that is
not `INTERRUPTIBLE` (by order, so transitions of one moment keep theirs)."""
INTERRUPTS_SQL = (
    "SELECT s.id, i.at FROM hub.session s CROSS JOIN LATERAL (SELECT max(a.at) AS at FROM hub.audit a"
    " WHERE a.session_id = s.id AND a.action = 'session.control' AND a.detail->>'action' = 'interrupt'"
    f" AND a.at >= {_RUN_START}) i"
    " WHERE s.id = ANY(%s::uuid[]) AND s.state = ANY(%s) AND i.at IS NOT NULL"
)
"""The statement of `pending_interrupts`: for each asked session in an `INTERRUPTIBLE` state the newest interrupt
since its run began. The sub-select per session reads only that session's `session.control` rows through
`audit_session_action` (migration `20261214164819_routing_indexes`), with the action a literal so a generic plan
chooses the partial index too; a join of the sessions with hub.audit was planned generically as one read of every
`session.control` row of the hub, a cost that grows with each control row ever written. Its parameters: the
`INTERRUPTIBLE` states of `_RUN_START`, the session IDs, the `INTERRUPTIBLE` states of the session."""


def pending_interrupts(connection: Connection, session_ids: Sequence[str]) -> dict[str, datetime]:
    """The newest interrupt of the current run of each session among `session_ids` whose agent runs (module
    docstring), by session ID."""
    if not session_ids:
        return {}
    return {str(row[0]): row[1] for row in kept.rows(connection, pending_interrupts_read(session_ids))}


def pending_interrupts_read(session_ids: Sequence[str]) -> kept.Read:
    """The read of `pending_interrupts`."""
    interruptible = list(INTERRUPTIBLE)
    return kept.Read(INTERRUPTS_SQL, (interruptible, uuid_array(sorted(set(session_ids))), interruptible))


def _stopped_by_hub(connection: Connection, session_id: UUID | str) -> datetime | None:
    """When the hub itself made the session `stopping` (a stop of a person or of a closing task); None otherwise."""
    found = connection.execute(
        "SELECT received_at, reported_by IS NULL FROM hub.session_transition WHERE session_id = %s AND state = %s"
        " ORDER BY seq DESC LIMIT 1",
        (session_id, STOPPING),
    ).fetchone()
    return None if found is None or not found[1] else found[0]


def undelivered(
    connection: Connection, session: Mapping[str, Any], now: datetime, window: int
) -> dict[str, str] | None:
    """The control of `session` (its API row) that has not taken effect two online windows after the hub accepted
    it, with its reason (module docstring); None when there is none."""
    session_id, state = session.get("session_id"), session.get("state")
    if session_id is None:
        return None
    if state == STOPPING:
        action, at = "stop", _stopped_by_hub(connection, session_id)
    elif state in INTERRUPTIBLE:
        action, at = "interrupt", pending_interrupts(connection, [str(session_id)]).get(str(session_id))
    else:
        return None
    after = timedelta(seconds=2 * window)
    if at is None or now - at < after:
        return None
    device = session.get("device_id")
    online = device is not None and presence.is_online(connection, device, now, window)
    return {
        "action": action,
        "at": format_time(at),
        "since": format_time(at + after),
        "reason": "not_carried_out" if online else "device_offline",
    }
