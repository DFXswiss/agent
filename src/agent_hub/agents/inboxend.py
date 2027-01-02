"""The end of the Telegram messages the hub holds for a revoked agent (ADR-5556, `agent_hub.telegram.inbox`).

A module of its own, as `agents.proofend`: `agents.store` calls it in the revocation, while `telegram.inbox` reaches
`agents.store` again through the notifications of the person.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit

_REMOVE = "DELETE FROM hub.telegram_inbox WHERE agent_id = %s RETURNING seq"


def remove(connection: psycopg.Connection[Any], user: UUID, agent_id: UUID, now: datetime) -> int:
    """Remove every sealed message the hub holds for the agent, in the transaction of its revocation, which holds the
    audit lock and the agent's row: no message is stored for it after that (`telegram.inbox.store` decides under the
    same row), and none is answered to it. Audited `telegram.inbox` with the count; the number removed."""
    removed = len(connection.execute(_REMOVE, (agent_id,)).fetchall())
    if removed:
        append_audit(
            connection,
            AuditRow(
                at=now,
                actor_kind="user",
                actor_id=user,
                action="telegram.inbox",
                result="ok",
                target_kind="agent",
                target_id=str(agent_id),
                detail={"event": "revoked", "messages": removed},
            ),
        )
    return removed
