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

from agent_hub.audit.chain import AuditRow, append_audit, wait_audit_lock
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.orgs import rights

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
    "INSERT INTO hub.wg_hub_leads (wg_id, org_id, enabled, set_by, set_at) VALUES (%s, %s, %s, %s, %s)"
    " ON CONFLICT (wg_id) DO UPDATE SET enabled = EXCLUDED.enabled, set_by = EXCLUDED.set_by, set_at = EXCLUDED.set_at"
)
"""The new value. `put` writes it only under the audit lock, after it read the stored value again there, so of two
changes at once the second reads the first one's value and writes nothing."""


def _answer(row: tuple[Any, ...] | None) -> dict[str, Any]:
    """The answer of both routes from the workgroup's row (`_ROW`); without one the default, off."""
    if row is None:
        return {"enabled": False, "set_by": None, "set_at": None}
    return {"enabled": bool(row[0]), "set_by": str(row[1]), "set_at": format_time(row[2])}


def answer(connection: Connection, user: UUID, wg: UUID) -> dict[str, Any]:
    """`GET /v1/workgroups/{wg}/hub-leads`: the setting as it is (module docstring). The stored row is read before the
    right is checked and answered only after it passed: each statement reads the newest committed state, so the answer
    holds only what was committed before the reader's right was checked, never a value written after a removal. Both
    reads lock nothing, and the read audit of the route waits for no holder of the audit lock
    (`agent_hub.audit.readwait`), so the `GET` waits for neither the organization's row nor the audit lock."""
    row = connection.execute(_ROW, (wg,)).fetchone()
    rights.require(connection, user, rights.WG_READ, wg_id=wg)
    return _answer(row)


def _checked(connection: Connection, user: UUID, wg: UUID, org: UUID, *, session: bool) -> tuple[Any, ...] | None:
    """The stored row (`_ROW`), read first, and then the checks of a change - the admin right, no session, the
    workgroup not archived - each a plain read of the newest committed state. Read in this order, the row returned was
    committed before the right and the archived state were checked, so a change never answers a value another admin
    wrote after the caller lost the right or the workgroup was archived; a refusal keeps its code and the order of the
    checks. Under the audit lock (the second call of `put`) nothing of the three can commit: a change of the setting
    writes only under that lock, and an append to the organization's log that removes, demotes or archives holds it
    at its commit."""
    row = connection.execute(_ROW, (wg,)).fetchone()
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
    if session:
        raise HubError("mode_needs_instruction")  # a session reads the setting and never changes it
    if rights.wg_archived(connection, wg):
        raise HubError("forbidden")
    return row


def put(
    connection: Connection, user: UUID, wg: UUID, *, enabled: bool, now: datetime, session: bool = False
) -> dict[str, Any]:
    """`PUT /v1/workgroups/{wg}/hub-leads` in the caller's transaction (module docstring), which runs in READ COMMITTED
    as every append to the audit chain does. It never waits for the organization's row, which an append to the
    organization's log holds from its first check to its commit: it locks no row. A refusal or the same value found by
    the first `_checked` takes no lock and answers from its plain reads. A new value takes the global audit lock, which
    such an append also holds for its audit rows, so it may wait for that append; a refusal or `unchanged` answer of the
    second `_checked` comes after that wait. The write log of the request (`agent_hub.http.writelog.settle`) waits for
    the same lock.

    A change takes the global audit lock (`agent_hub.audit.chain.wait_audit_lock`, the lock `append_audit` takes in this
    transaction anyway, so it is taken once) and reads the admin right, the archived state and the stored value again
    under it (`_checked`). An append to the log writes its projection - a demotion, a removal, an archiving
    (`agent_hub.orgs.projection.project_entry`) - and appends its audit rows in the same transaction
    (`agent_hub.orgs.append.persist_range`), so it holds the audit lock at its commit: one that committed before is seen
    by the second read, and one still running commits after this change and stands after it in the audit chain. Of two
    changes at once the second reads the first one's value under the lock, writes nothing and answers it. No row is
    locked before the audit lock, so the lock order of the audit chain holds. `session`: the caller is an agent that
    acts as a session (`modes.choice.session_agent`), refused once the right is checked, as
    `PUT /v1/orgs/{org}/merge-rules` does."""
    org = rights.wg_org(connection, wg)
    if org is None:
        raise HubError("not_found")
    current = _checked(connection, user, wg, org, session=session)
    if (current is not None and bool(current[0])) == enabled:  # without a row: off
        unchanged()
        return _answer(current)
    wait_audit_lock(connection)
    current = _checked(connection, user, wg, org, session=session)
    if (current is not None and bool(current[0])) == enabled:
        # another change to the same value committed before this one got the lock: it is the one written and audited
        unchanged()
        return _answer(current)
    connection.execute(_WRITE, (wg, org, enabled, user, now))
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
