"""The agents between a person and an agent that another agent of the person confirmed (ADR-5003).

`hub.agent.confirmed_by` names the agent that confirmed a pairing, null where the person did. Following it up to an
agent the person confirmed gives the chain that proves such an agent's certificate
(`agent_hub.crypto.agent.chained_access`):
each agent's certificate is the signature of the one before it, the first one's the person's. The hub reads the chain
from its rows, never from a request.

Rows are never deleted once they have a generation, so the chain of a revoked agent stays readable: what it wrote stays
verifiable, while `active` lets no agent act once one of its chain is revoked. A revocation ends every agent below in
the same transaction (`agent_hub.agents.store.revoke_tree`), so `active` is the second barrier.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto import agent as agent_format
from agent_hub.crypto.encoding import b64u_encode
from agent_hub.crypto.errors import CryptoError
from agent_hub.db.arrays import uuid_array

Connection = psycopg.Connection[Any]
Chain = list[dict[str, Any]]

_DEPTH = agent_format.MAX_CHAIN + 1
"""The most agents read above one agent: one more than a chain may have, so a longer one is seen and refused."""
_CHAINS = (
    "WITH RECURSIVE up (leaf, id, depth) AS ("
    "SELECT a.id, a.confirmed_by, 1 FROM hub.agent a WHERE a.id = ANY(%s::uuid[]) AND a.confirmed_by IS NOT NULL"
    " UNION ALL SELECT up.leaf, a.confirmed_by, up.depth + 1 FROM up JOIN hub.agent a ON a.id = up.id"
    " WHERE a.confirmed_by IS NOT NULL AND up.depth < %s)"
    " SELECT up.leaf, a.id, a.kem_pub, a.sig_pub, a.gen, a.cert FROM up JOIN hub.agent a ON a.id = up.id"
    " ORDER BY up.leaf, up.depth DESC"
)
_ENDED = (
    "WITH RECURSIVE up (id, depth) AS (SELECT %s::uuid, 1"
    " UNION ALL SELECT a.confirmed_by, up.depth + 1 FROM up JOIN hub.agent a ON a.id = up.id"
    " WHERE a.confirmed_by IS NOT NULL AND up.depth <= %s)"
    " SELECT 1 FROM up JOIN hub.agent a ON a.id = up.id WHERE a.state <> 'active' LIMIT 1"
)
BELOW = (
    "WITH RECURSIVE down (id) AS (SELECT %(agent)s::uuid"
    " UNION SELECT a.id FROM hub.agent a JOIN down ON a.confirmed_by = down.id)"
    " SELECT id FROM down"
)
"""The agent `agent` and every agent it confirmed, and those confirmed, and so on."""
BELOW_EACH = (
    "WITH RECURSIVE down (id, user_id) AS ("
    "SELECT a.id, a.user_id FROM hub.agent a WHERE a.id = ANY(%(agents)s::uuid[])"
    " UNION SELECT a.id, a.user_id FROM hub.agent a JOIN down ON a.confirmed_by = down.id"
    " AND a.user_id = down.user_id)"
    " SELECT id FROM down"
)
"""`BELOW` for each of the agents `agents` at once, among the agents of the same user (ADR-1191)."""


def public(kem_pub: bytes, sig_pub: bytes) -> dict[str, str]:
    """An agent's public keys as a certificate names them."""
    return {"kem": b64u_encode(bytes(kem_pub)), "sig": b64u_encode(bytes(sig_pub))}


def chains(connection: Connection, agents: Iterable[UUID]) -> dict[UUID, Chain]:
    """The chain of each of `agents` that another agent confirmed, in the form a log entry carries
    (`agent_hub.crypto.agent.check_chain`); an agent the person confirmed is not in the answer."""
    wanted = sorted(set(agents))
    if not wanted:
        return {}
    found: dict[UUID, Chain] = {}
    for leaf, agent_id, kem_pub, sig_pub, gen, cert in connection.execute(_CHAINS, (uuid_array(wanted), _DEPTH)):
        link = {
            "cert": None if cert is None else b64u_encode(bytes(cert)),
            "gen": gen,
            "id": str(agent_id),
            "pub": public(kem_pub, sig_pub),
        }
        found.setdefault(leaf, []).append(link)
    return found


def chain_from(connection: Connection, confirming: UUID) -> Chain:
    """The chain of an agent `confirming` confirms: its own chain and itself last."""
    row = connection.execute(
        "SELECT kem_pub, sig_pub, gen, cert FROM hub.agent WHERE id = %s", (confirming,)
    ).fetchone()
    if row is None or row[3] is None:
        raise CryptoError("signature_invalid")
    itself = {
        "cert": b64u_encode(bytes(row[3])),
        "gen": row[2],
        "id": str(confirming),
        "pub": public(row[0], row[1]),
    }
    return [*chains(connection, [confirming]).get(confirming, []), itself]


def active(connection: Connection, agent_id: UUID) -> bool:
    """Whether the agent and every agent of its chain are active."""
    return connection.execute(_ENDED, (agent_id, _DEPTH)).fetchone() is None
