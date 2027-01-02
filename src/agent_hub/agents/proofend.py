"""The end of what a revoked agent left open: its own proofs (ADR-4880, `agent_hub.agents.proof`) and the key bundles it
staged for a passkey of the person (ADR-5003, `agent_hub.me.bundle_stage`).

A module of its own, because `agents.store` calls it in the revocation, while `agents.proof` reaches `agents.store`
again through the notifications of the person.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.db.arrays import uuid_array

_VOID = (
    "UPDATE hub.agent_proof SET voided_at = %s WHERE agent_id = ANY(%s::uuid[]) AND acted_at IS NULL"
    " AND voided_at IS NULL RETURNING id"
)
_CLOSE_STAGES = (
    "UPDATE hub.bundle_stage SET closed_at = %s, outcome = 'revoked' WHERE agent_id = ANY(%s::uuid[])"
    " AND closed_at IS NULL"
)


def void(connection: psycopg.Connection[Any], agents: Sequence[UUID], now: datetime) -> int:
    """End every challenge and every proven act of the agents nobody acted on yet, and every key bundle they staged, in
    the transaction of their revocation, which holds the agents' rows; two statements however many they are (ADR-1191).
    The number of proofs ended."""
    wanted = uuid_array(agents)
    connection.execute(_CLOSE_STAGES, (now, wanted))
    return len(connection.execute(_VOID, (now, wanted)).fetchall())
