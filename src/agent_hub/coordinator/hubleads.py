"""Whether the hub leads the pull requests of a workgroup: a setting of the workgroup (`hub.wg_hub_leads`, hub migration
`20261228084800_wg_hub_leads`; the owner's order of 2026-12-28, which replaces the feature switch of the addendum).

On, the addendum "The hub leads every pull request" of ADR-1417 holds for the workgroup's tasks and pull requests: the
hub switches the working mode `coordinator` on for the tasks whose open pull requests nobody leads (`enrol`), and the
coordinator (`store`), the flow of a pull request (`agent_hub.prflow`) and auto-fix (`agent_hub.autofix.store`) decide
as a hub that leads. Off - the default, without a row - every decision is the one of before the addendum; a mode the hub
switched on already stays on until a person switches it off.

- `answer`, `GET /v1/workgroups/{wg}/hub-leads` (`wg:read`): `{enabled, set_by, set_at}`, without a row false, null
  and null.
- `put`, `PUT /v1/workgroups/{wg}/hub-leads` (an admin of the organization, never on an archived workgroup, never an
  agent that acts as a session: `403 mode_needs_instruction`, `agent_hub.coordinator.routes`): a new value is written
  and audited `workgroup.hub_leads {enabled}` with the workgroup as its target; the same value again writes nothing
  (`unchanged`), and off without a row is the same value. Switching off keeps the row (rule E-66), and its history
  keeps every earlier value (`hub.keep_row`).
- `on`: the SQL condition that the setting of a workgroup is on, which every reader puts into a statement it runs
  anyway, so the setting costs none of its own (`store.STEP_ROW`, `enrol._WANTED`, `store._LEADING`,
  `agent_hub.prflow.store._PULL`).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.orgs import logs, rights

Connection = psycopg.Connection[Any]
AUDIT = "workgroup.hub_leads"
"""The audit action of a changed setting."""


def on(wg: str) -> str:
    """The SQL condition that the hub leads the pull requests of the workgroup `wg` (an SQL expression of the outer
    query): its row says `enabled`; without one it is off. Not a format string."""
    return f"EXISTS (SELECT 1 FROM hub.wg_hub_leads hl WHERE hl.wg_id = {wg} AND hl.enabled)"


ANY_ON = "EXISTS (SELECT 1 FROM hub.wg_hub_leads WHERE enabled)"
"""Some workgroup has the setting on: no outer column, so PostgreSQL checks it once before it reads anything else of the
statement (`enrol._WANTED`), through the partial index `wg_hub_leads_on`."""
_ROW = "SELECT enabled, set_by, set_at FROM hub.wg_hub_leads WHERE wg_id = %s"
_WRITE = (
    "INSERT INTO hub.wg_hub_leads AS hl (wg_id, org_id, enabled, set_by, set_at) VALUES (%s, %s, %s, %s, %s)"
    " ON CONFLICT (wg_id) DO UPDATE SET enabled = EXCLUDED.enabled, set_by = EXCLUDED.set_by, set_at = EXCLUDED.set_at"
    " WHERE hl.enabled IS DISTINCT FROM EXCLUDED.enabled RETURNING hl.wg_id"
)
"""The new value, written only where the stored one differs: a row that another change wrote with the same value since
the read is left as it is, and the statement returns no row (`put`). The conflicting row is locked either way, so a
change that waited for it reads the value that won."""


def _answer(row: tuple[Any, ...] | None) -> dict[str, Any]:
    """The answer of both routes from the workgroup's row (`_ROW`); without one the default, off."""
    if row is None:
        return {"enabled": False, "set_by": None, "set_at": None}
    return {"enabled": bool(row[0]), "set_by": str(row[1]), "set_at": format_time(row[2])}


def answer(connection: Connection, user: UUID, wg: UUID) -> dict[str, Any]:
    """`GET /v1/workgroups/{wg}/hub-leads`: the setting as it is (module docstring)."""
    rights.require(connection, user, rights.WG_READ, wg_id=wg)
    return _answer(connection.execute(_ROW, (wg,)).fetchone())


def put(
    connection: Connection, user: UUID, wg: UUID, *, enabled: bool, now: datetime, session: bool = False
) -> dict[str, Any]:
    """`PUT /v1/workgroups/{wg}/hub-leads` in the caller's transaction (module docstring). The organization's row is
    held `FOR SHARE` before the admin right and the archived state are read (`orgs.logs.org_row`, the lock of a writer
    of data that depends on the organization's log): a demotion or an archiving is an append to that log, so one that
    commits while this change runs waits for it, and one that committed before is seen by the checks. The lock comes
    before the audit lock that `append_audit` takes, the order of every append to the log. The write is conditional
    (`_WRITE`): of two changes at once only one writes and is audited, and the other finds the value it wanted already
    stored, writes nothing and answers the stored row (`unchanged`). `session`: the caller is an agent that acts as a
    session (`modes.choice.session_agent`), refused once the right is checked, as `PUT /v1/orgs/{org}/merge-rules`
    does."""
    org = rights.wg_org(connection, wg)
    if org is None:
        raise HubError("not_found")
    logs.org_row(connection, org, share=True)
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
    if session:
        raise HubError("mode_needs_instruction")  # a session reads the setting and never changes it
    if rights.wg_archived(connection, wg):
        raise HubError("forbidden")
    current = connection.execute(_ROW, (wg,)).fetchone()
    if (current is not None and bool(current[0])) == enabled:  # without a row: off
        unchanged()
        return _answer(current)
    if connection.execute(_WRITE, (wg, org, enabled, user, now)).fetchone() is None:
        # another change of the same value committed since the read: it is the one written and audited
        unchanged()
        return _answer(connection.execute(_ROW, (wg,)).fetchone())
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=AUDIT,
            result="ok",
            org_id=org,
            wg_id=wg,
            target_kind="workgroup",
            target_id=str(wg),
            detail={"enabled": enabled},
        ),
    )
    return _answer((enabled, user, now))
