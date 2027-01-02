"""Nothing a revoked agent left open takes effect (ADR-4749 section 7: a revocation ends what is still open).

The revocation itself ends the agent's own proofs and staged key bundles (`agents.proofend`) and the device requests it
signed (`requests.store.fail_agents`), and the hub judges the agent again before an act of its person on GitHub is
written (`personacts.store.ask`, `stands`). What the agent asked the hub to do later stands in the tables of other
areas, and each of them asks here when the item would take effect:

- a queued start or re-run of a workflow names its agent (`hub.workflow_run_request.agent_id`): the job that sends it
  asks `revoked`, at its claim and once more right before the write (`workflowruns.jobs`);
- the release of a pull request that changes rules documents names its agent (`hub.rules_release.agent_id`): every
  statement that counts a release holds `not_of_revoked` (`automerge.rulesrelease`);
- a merge request of a person names the agent that asked in its audit rows (`pr.merge_request`): the merge executor
  asks `asked_by_revoked` with the request's authority, right before the write (`merging.executor`);
- a merge order names the agent that set it in its audit row (`workgroup.merge_order`): `end_orders` ends the open
  orders of the agents in the transaction of their revocation (`agents.store.revoke_locked`), so no reader of an open
  order has a rule of its own.

The row of an agent is read here and never locked: a revocation that commits after the read came after the act. The
module imports nothing of the hub's areas, so each of them can ask it.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audits
from agent_hub.crypto.encoding import format_time
from agent_hub.db.arrays import uuid_array

Connection = psycopg.Connection[Any]
ORDER_END = "workgroup.merge_order_end"
"""The audit action of an ended merge order (`automerge.orders.AUDIT_END`)."""
_REVOKED = "SELECT 1 FROM hub.agent WHERE id = %s AND state = 'revoked'"
_ASKED = (
    "SELECT 1 FROM hub.audit u JOIN hub.agent a ON a.id = u.agent_id WHERE u.org_id = %s AND u.target_id = %s"
    " AND u.action = 'pr.merge_request' AND u.seq > 0 AND a.state = 'revoked' LIMIT 1"
)
"""The audit rows of one merge request by their partial index (`org_id, target_id` of `pr.merge_request`), each agent
by its primary key."""
_END_ORDERS = (
    "UPDATE hub.auto_merge_order o SET ended_by = o.set_by, ended_at = %(now)s WHERE o.id IN (SELECT m.id"
    " FROM hub.auto_merge_order m WHERE m.ended_at IS NULL AND EXISTS (SELECT 1 FROM hub.audit u"
    " WHERE u.org_id = m.org_id AND u.target_id = m.id::text AND u.wg_id = m.wg_id"
    " AND u.action = 'workgroup.merge_order' AND u.agent_id = ANY(%(agents)s::uuid[]))"
    " ORDER BY m.id FOR UPDATE OF m SKIP LOCKED)"
    " RETURNING o.id, o.org_id, o.wg_id, o.person_id, o.until, o.set_by"
)
"""The open orders the agents set, each by the audit row of its setting (the index of a target of a workgroup). An
order another transaction holds is being ended by it (`automerge.orders.end`, the only lock of an order's row) and is
left to it: that transaction takes the audit lock after the row, a revocation before."""


def revoked(connection: Connection, agent: UUID | None) -> bool:
    """Whether `agent` is revoked; an item that names no agent is its person's own."""
    return agent is not None and connection.execute(_REVOKED, (agent,)).fetchone() is not None


def not_of_revoked(column: LiteralString) -> LiteralString:
    """The SQL condition that the agent `column` names is not revoked, true for a row that names none. `OFFSET 0` keeps
    the read of the agent by its primary key per row."""
    return "NOT EXISTS (SELECT 1 FROM hub.agent ea WHERE ea.id = " + column + " AND ea.state = 'revoked' OFFSET 0)"


def asked_by_revoked(connection: Connection, org: UUID, request: UUID | str) -> bool:
    """Whether an agent that is revoked by now asked for the merge request `request` of `org`, or for its end."""
    return connection.execute(_ASKED, (org, str(request))).fetchone() is not None


def end_orders(connection: Connection, agents: Sequence[UUID], now: datetime) -> list[UUID]:
    """End every open merge order one of `agents` set, in the transaction of their revocation, which holds the audit
    lock; one statement and one append however many they are (ADR-1191). Each end is audited as the end of an order by
    the person it was set for (`ORDER_END`). The orders ended."""
    if not agents:
        return []
    rows = connection.execute(_END_ORDERS, {"now": now, "agents": uuid_array(agents)}).fetchall()
    if not rows:
        return []
    append_audits(
        connection,
        [
            AuditRow(
                at=now,
                actor_kind="user",
                actor_id=set_by,
                action=ORDER_END,
                result="ok",
                org_id=org,
                wg_id=wg,
                target_kind="merge_order",
                target_id=str(order),
                detail={"person_id": str(person), "until": None if until is None else format_time(until)},
            )
            for order, org, wg, person, until, set_by in rows
        ],
    )
    return [row[0] for row in rows]
