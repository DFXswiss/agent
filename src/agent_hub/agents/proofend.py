"""The end of what a revoked agent left open of its own proofs (ADR-4880, `agent_hub.agents.proof`).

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


def void(connection: psycopg.Connection[Any], agents: Sequence[UUID], now: datetime) -> int:
    """End every challenge and every proven act of the agents nobody acted on yet, in the transaction of their
    revocation, which holds the agents' rows; one statement however many they are (ADR-1191). The number ended."""
    return len(connection.execute(_VOID, (now, uuid_array(agents))).fetchall())
