"""Claims of a start outside the permitted model access (ADR-775 section 3, LOKI-02; 03-api.md section 6.1
`POST /v1/device/loki/claim`).

A device learns that a task read production logs (`logs_read` of the desired state) only with its next desired state,
so a session of the task on another device than the one that ran the query could start or resume on an access outside
the permitted one meanwhile. The hub places sessions of one task on several devices (ADR-631, always since ADR-1284);
while it holds a login at the log store, it says so in the desired state (`outside_claims`, `device_state`), and a
device then claims every start or resume of a session on such an access here before it makes it:

- under the lock of the log query's admission (`service.LOCK`), so a claim and an admission never interleave;
- refused (`granted` false) when a log query of the task answered or is still open (`hub.log_query` outcome `ok` or
  none yet: the same rule as `logs_read`, `agent_hub.sessions.device_state.LOGS_READ_OUTCOME`) - the device keeps the
  session on the permitted access;
- granted otherwise, and recorded in `hub.session.outside_claimed_at` with the position of the device's outbox at the
  claim (`outside_claim_position`, sent by the device); the admission counts such a session as outside while the claim
  is open (`service.CLAIM_OPEN`) and from then on by its reported state and access. The claim closes when the hub
  applies a transition of the session that changes its state (a resync report of the current state stores no access),
  other than `resuming`, that the device wrote after the claim - a higher outbox
  position (`answered`, called by `agent_hub.outbox.handlers_session`): the hub applies a device's items in their
  order, so a report written before the claim that arrives late never closes it, and a transition written after it
  names the session's new access (the device stores the access before it creates the guest session).

Every decided claim is audited `loki.claim` (`ACTION`). A session that is not the device's, is unknown or has ended is
`404 not_found` (an unknown and a foreign session look alike).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.agents import session_actor
from agent_hub.audit.chain import AUDIT_LOCK, AuditRow, append_audit
from agent_hub.errors import HubError
from agent_hub.loki import service

Connection = psycopg.Connection[Any]
ACTION = "loki.claim"
"""The audit of every decided claim: result `ok` (granted) or `denied` (the task read production logs), detail
`{granted}`, the session as target and actor."""
READ = "SELECT 1 FROM hub.log_query WHERE task_id = %s AND (outcome = 'ok' OR outcome IS NULL) LIMIT 1"
"""The task read production logs: an attempt that answered or has not finished (`device_state.LOGS_READ_OUTCOME`)."""


def claim(connection: Connection, device: UUID, session_id: UUID, position: int, now: datetime) -> bool:
    """Grant (True, recorded with the device's outbox `position`) or refuse (False: the task read production logs) the
    claim of a start or resume of the device's session outside the permitted access (module docstring), inside the
    caller's transaction."""
    row = connection.execute(
        "SELECT task_id, org_id, wg_id FROM hub.session WHERE id = %s AND device_id = %s AND state <> ALL(%s)",
        (session_id, device, list(service.ENDED)),
    ).fetchone()
    if row is None:
        raise HubError("not_found")
    task_id, org_id, wg_id = row
    # the one order of the two locks (`service.admit`): the global audit lock, which the audit row below takes
    # anyway, before the lock of the log queries, so a claim and an admission never wait for each other in a cycle
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
    connection.execute(service.LOCK)
    granted = connection.execute(READ, (task_id,)).fetchone() is None
    if granted:
        connection.execute(
            "UPDATE hub.session SET outside_claimed_at = %s, outside_claim_position = %s WHERE id = %s",
            (now, position, session_id),
        )
    actor = session_actor(connection, session_id)
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind=actor.kind,
            actor_id=actor.id,
            on_behalf_of=actor.on_behalf_of,
            action=ACTION,
            result="ok" if granted else "denied",
            org_id=org_id,
            wg_id=wg_id,
            task_id=task_id,
            session_id=session_id,
            target_kind="session",
            target_id=str(session_id),
            detail={"granted": granted},
        ),
    )
    return granted


def answered(connection: Connection, device: UUID, session_id: UUID | str, state: str, origin_seq: int) -> None:
    """Close the open claim of the device's session when the transition to `state` at outbox position `origin_seq`
    answers it: any state but `resuming`, written after the claim (module docstring)."""
    if state == service.RESUMING:
        return
    connection.execute(
        "UPDATE hub.session SET outside_claim_position = NULL"
        " WHERE id = %s AND device_id = %s AND outside_claim_position < %s",
        (session_id, device, origin_seq),
    )
