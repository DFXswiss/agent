"""The end of what a revoked agent left open of its own proofs (ADR-4880, `agent_hub.agents.proof`).

A module of its own, because `agents.store` calls it in the revocation, while `agents.proof` reaches `agents.store`
again through the notifications of the person.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

_VOID = (
    "UPDATE hub.agent_proof SET voided_at = %s WHERE agent_id = %s AND acted_at IS NULL AND voided_at IS NULL"
    " RETURNING id"
)


def void(connection: psycopg.Connection[Any], agent_id: UUID, now: datetime) -> int:
    """End every challenge and every proven act of the agent nobody acted on yet, in the transaction of its revocation,
    which holds the agent's row; the number ended."""
    return len(connection.execute(_VOID, (now, agent_id)).fetchall())
