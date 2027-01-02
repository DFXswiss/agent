"""The key bundle an agent made for a passkey of the person, next to the stored one (ADR-5003 section 8, step A7).

The bundle of a passkey opens the person's identity with that passkey alone, so nobody but the person's own client can
tell a good one from a broken one: the hub sees a ciphertext. An agent that replaced it at once could lock the person
out of their own passkey, by mistake or with a stolen key. So the agent's bundle is staged:

1. `propose`: the agent with full access stores its bundle in `hub.bundle_stage`. The stored bundle stays what it is and
   opens the identity as before. The person is told (`agent_act`, `bundle_replace`).
2. The person's next sign-in with that passkey gets both (`offered`, `staged` of `login/finish`). Their client opens the
   staged one with the passkey and compares the identity in it with the one it knows.
3. The client writes the one that holds with its own session (`PUT /v1/me/bundles/{slot}`): the staged ciphertext, which
   is now proven (`proven`), or the stored one again, which is the way back (`kept`). Every other bundle the person
   writes ends the stage as well (`replaced`), and so does the revocation of the agent (`agents.proofend`).

Nothing waits for it: until the client decided, the stored bundle stays in force. Lock order: the passkey's row, then
the audit lock, then the row of this table, as a revocation takes the last two (`agents.fullaccess`, **Locks**).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_core.signing import b64url_encode
from agent_hub.agents import fullaccess, steps
from agent_hub.auth.ceremonies import credential_reference, new_id
from agent_hub.auth.keys import Principal
from agent_hub.errors import HubError
from agent_hub.notifications.rules import Notification

Connection = psycopg.Connection[Any]
ACT = "bundle_replace"
"""The act of `PUT /v1/me/bundles/{slot}` (`agents.scope.FULL_ACCESS_STEPS`)."""

_OPEN = "SELECT id, ct FROM hub.bundle_stage WHERE user_id = %s AND slot = %s AND closed_at IS NULL"
_CLOSE = "UPDATE hub.bundle_stage SET closed_at = %s, outcome = %s WHERE id = %s"


def propose(  # noqa: PLR0917 - whose, which passkey and its slot, the bundle and the time
    connection: Connection, principal: Principal, credential_id: bytes, slot: str, ct: bytes, now: datetime
) -> list[Notification]:
    """Stage `ct` for the person's active passkey `credential_id` (`403 forbidden` for any other); a bundle staged
    before gives way to it. The notification of the person, to publish after the commit."""
    user, agent = principal.principal_id, principal.attributes.get("agent_id")
    if user is None or not isinstance(agent, UUID):
        raise HubError("forbidden")
    # the passkey's row first: it serialises the stages of one slot and holds off its removal
    owned = connection.execute(
        "SELECT 1 FROM hub.passkey WHERE credential_id = %s AND user_id = %s AND removed_at IS NULL FOR UPDATE",
        (credential_id, user),
    ).fetchone()
    if owned is None:
        raise HubError("forbidden")
    notices = steps.taken(connection, principal, ACT, credential_reference(credential_id), now)
    before = connection.execute(_OPEN, (user, slot)).fetchone()
    if before is not None:
        connection.execute(_CLOSE, (now, "replaced", before[0]))
    connection.execute(
        "INSERT INTO hub.bundle_stage (id, user_id, slot, ct, agent_id, created_at) VALUES (%s, %s, %s, %s, %s, %s)",
        (new_id(now), user, slot, ct, agent, now),
    )
    return notices


def offered(connection: Connection, user: UUID, slot: str) -> str | None:
    """The bundle staged for the slot, for the person's client to open and prove."""
    row = connection.execute(_OPEN, (user, slot)).fetchone()
    return None if row is None else b64url_encode(bytes(row[1]))


def _locked(connection: Connection, user: UUID, slot: str) -> tuple[Any, ...] | None:
    """The open stage of the slot, locked behind the audit lock; most slots have none and take neither."""
    if connection.execute(_OPEN, (user, slot)).fetchone() is None:
        return None
    fullaccess.lock_audit(connection)
    row = connection.execute(_OPEN + " FOR UPDATE", (user, slot)).fetchone()
    return None if row is None else tuple(row)


def drop(connection: Connection, user: UUID, slot: str, now: datetime) -> None:
    """The passkey of the slot is removed: a bundle staged for it ends with it."""
    row = _locked(connection, user, slot)
    if row is not None:
        connection.execute(_CLOSE, (now, "replaced", row[0]))


def settle(connection: Connection, user: UUID, slot: str, ct: bytes, now: datetime) -> None:
    """The person's own client writes `ct` into the slot: the stage ends as `proven` when it is the staged bundle, as
    `kept` when it is the stored one, else as `replaced`. Called with the passkey's row locked, before the slot's row
    changes."""
    row = _locked(connection, user, slot)
    if row is None:
        return
    outcome = "proven" if bytes(row[1]) == ct else "replaced"
    if outcome == "replaced":
        stored = connection.execute(
            "SELECT 1 FROM hub.identity_bundle WHERE user_id = %s AND slot = %s AND ct = %s", (user, slot, ct)
        ).fetchone()
        outcome = "replaced" if stored is None else "kept"
    connection.execute(_CLOSE, (now, outcome, row[0]))
