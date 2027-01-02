"""The end of the Telegram messages the hub holds for a revoked agent (ADR-5556, `agent_hub.telegram.inbox`).

A module of its own, as `agents.proofend`: `agents.store` calls it in the revocation, while `telegram.inbox` reaches
`agents.store` again through the notifications of the person.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audits
from agent_hub.db.arrays import uuid_array

_REMOVE = "DELETE FROM hub.telegram_inbox WHERE agent_id = ANY(%s::uuid[]) RETURNING agent_id"


def remove(connection: psycopg.Connection[Any], agents: Sequence[tuple[UUID, UUID]], now: datetime) -> int:
    """Remove every sealed message the hub holds for the `(user, agent)` pairs, in the transaction of their revocation,
    which holds the audit lock and the agents' rows: no message is stored for them after that (`telegram.inbox.store`
    decides under the same row), and none is answered to them. One statement and one append however many they are
    (ADR-1191). Audited `telegram.inbox` with the count, one row per agent that had messages, in the order of the pairs;
    the number removed."""
    counts: dict[UUID, int] = {}
    for (agent_id,) in connection.execute(_REMOVE, (uuid_array(agent_id for _user, agent_id in agents),)).fetchall():
        counts[agent_id] = counts.get(agent_id, 0) + 1
    rows = [
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action="telegram.inbox",
            result="ok",
            target_kind="agent",
            target_id=str(agent_id),
            detail={"event": "revoked", "messages": counts[agent_id]},
        )
        for user, agent_id in agents
        if agent_id in counts
    ]
    if rows:
        append_audits(connection, rows)
    return sum(counts.values())
