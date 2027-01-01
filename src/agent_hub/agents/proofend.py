"""The end of what a revoked agent left open: its own proofs (ADR-4880, `agent_hub.agents.proof`) and the key bundles it
staged for a passkey of the person (ADR-5003, `agent_hub.me.bundle_stage`).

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
_CLOSE_STAGES = (
    "UPDATE hub.bundle_stage SET closed_at = %s, outcome = 'revoked' WHERE agent_id = %s AND closed_at IS NULL"
)


def void(connection: psycopg.Connection[Any], agent_id: UUID, now: datetime) -> int:
    """End every challenge and every proven act of the agent nobody acted on yet, and every key bundle it staged, in the
    transaction of its revocation, which holds the agent's row; the number of proofs ended."""
    connection.execute(_CLOSE_STAGES, (now, agent_id))
    return len(connection.execute(_VOID, (now, agent_id)).fetchall())
