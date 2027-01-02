"""The passkey of an agent itself (ADR-5003 section 8, step A4).

The person's agent with full access adds a passkey with its own signed request. It never becomes a passkey of the
person: a thief of an agent's key would otherwise plant a credential that signs in as the person and stays after the
person revoked the agent. The credential belongs to the agent instead:

- **Its own table** (`hub.agent_passkey`). Every check of the person's gesture, the count of the person's passkeys, the
  approval keys and the identity bundles read `hub.passkey`, so none of them ever takes this credential for the
  person's.
- **It signs in the agent**, not the person. A sign-in with it opens a browser session whose requests resolve to the
  agent (`resolve`, kind `agent`): every rule, refusal and audit row of the agent holds, and nothing of a session of the
  person does.
- **It ends with the agent.** Each request asks the agent's row, so a revocation ends every credential and session of
  the agent at its commit. The session's principal carries the agent's own key ID, by which every revocation closes the
  open streams.
- **It claims no touch.** A program has no person to verify, so the hub needs neither presence nor verification in its
  data and reads none into it (`gesture=False`); it is no proof for any step.

The person sees it with the agent (`GET /v1/me/agents`, `passkeys`), is told when it is added (`agent_act`), and removes
it alone (`DELETE /v1/passkeys/{credential_id}`) or with the agent.
"""

from __future__ import annotations

import hmac
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_core.passkey.certificate import Certificate, verify_certificate
from agent_core.passkey.encoding import SESSION_KEY_ISSUE_SECONDS, SESSION_KEY_MAX_SECONDS
from agent_core.passkey.errors import PasskeyRefusal
from agent_core.passkey.webauthn import Registration, check_counter
from agent_core.signing import b64url_encode
from agent_hub.agents import steps
from agent_hub.agents.keys import SESSION_ATTRIBUTE, agent_of, key_id_of
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.auth.ceremonies import (
    Ceremony,
    creation_options,
    credential_reference,
    insert_ceremony,
    lock_credential_id,
    relying_party,
)
from agent_hub.auth.keys import KeyContext, Principal, ResolvedKey, session_verifier
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.http.context import HubContext
from agent_hub.notifications.rules import publish_rows

Connection = psycopg.Connection[Any]
OFFER, ADD = "passkey_offer", "passkey_add"
"""The acts of `register/begin` and `register/finish` (`agents.scope.FULL_ACCESS_STEPS`)."""
PURPOSE = "agent"
"""The purpose of an agent's own credential in the audit rows, beside `approval` and none for a person's sign-in."""

_EXCLUDED = (
    "SELECT credential_id, created_at FROM hub.passkey WHERE user_id = %(user)s AND removed_at IS NULL"
    " UNION ALL SELECT credential_id, created_at FROM hub.agent_passkey WHERE agent_id = %(agent)s"
    " AND removed_at IS NULL ORDER BY 2, 1"
)
"""The credentials a registration must not meet again: those of the person, as for the person, and the agent's own."""
_LISTED = (
    "SELECT agent_id, credential_id, created_at, last_used_at FROM hub.agent_passkey"
    " WHERE agent_id = ANY(%s) AND removed_at IS NULL ORDER BY created_at, credential_id"
)
_SIGNING_IN = (
    "SELECT p.agent_id, p.user_id, p.public_key, p.sign_count FROM hub.agent_passkey p"
    " JOIN hub.agent a ON a.id = p.agent_id AND a.user_id = p.user_id AND a.state = 'active'"
    " JOIN hub.principal u ON u.id = p.user_id AND u.disabled_at IS NULL"
    " WHERE p.credential_id = %s AND p.removed_at IS NULL FOR UPDATE OF p"
)
_SESSION = (
    "SELECT s.agent_id, s.public_key, s.expires_at, s.ended_at IS NOT NULL OR p.removed_at IS NOT NULL"
    " FROM hub.agent_passkey_session s JOIN hub.agent_passkey p ON p.credential_id = s.credential_id"
    " WHERE s.key_id = %s"
)


def acting(principal: Principal) -> UUID | None:
    """The agent behind a request, None for everybody else."""
    found = principal.attributes.get("agent_id") if principal.kind == "agent" else None
    return found if isinstance(found, UUID) else None


def begin(context: HubContext, principal: Principal) -> dict[str, Any]:
    """`register/begin {add: true}` of an agent with full access: a registration only this agent can finish."""
    now = context.clock()
    agent, user = acting(principal), principal.principal_id
    if agent is None or user is None:
        raise HubError("forbidden")
    with transaction(context.pool) as connection:
        ceremony = insert_ceremony(connection, kind="add_passkey", now=now, user_id=user, agent_id=agent)
        # nothing changed yet: `finish` tells the person
        steps.taken(connection, principal, OFFER, ceremony.id, now, told=True)
        exclude = [bytes(row[0]) for row in connection.execute(_EXCLUDED, {"user": user, "agent": agent})]
    return {
        "ceremony_id": str(ceremony.id),
        "user_id": str(user),
        "options": creation_options(context.config, user, ceremony.challenge, exclude),
    }


def store(
    context: HubContext, principal: Principal, ceremony: Ceremony, registration: Registration, now: datetime
) -> None:
    """`register/finish` of the agent's own ceremony: its credential, told to the person."""
    agent, user = acting(principal), principal.principal_id
    if agent is None or user is None or ceremony.agent_id != agent or ceremony.user_id != user:
        raise HubError("forbidden")
    reference = credential_reference(registration.credential_id)
    with transaction(context.pool) as connection:
        lock_credential_id(connection, registration.credential_id)
        notices = steps.taken(connection, principal, ADD, reference, now)
        row = connection.execute(
            "INSERT INTO hub.agent_passkey (credential_id, agent_id, user_id, public_key, sign_count, created_at)"
            " SELECT %(id)s, %(agent)s, %(user)s, %(key)s, %(count)s, %(now)s"
            " WHERE NOT EXISTS (SELECT 1 FROM hub.passkey WHERE credential_id = %(id)s)"
            " AND NOT EXISTS (SELECT 1 FROM hub.approval_passkey WHERE credential_id = %(id)s)"
            " ON CONFLICT (credential_id) DO NOTHING RETURNING credential_id",
            {
                "id": registration.credential_id,
                "agent": agent,
                "user": user,
                "key": registration.public_key,
                "count": registration.sign_count,
                "now": now,
            },
        ).fetchone()
        if row is None:
            raise HubError("credential_invalid")
        _audit(connection, "auth.passkey_add", user, agent, "passkey", reference, now)
    publish_rows(notices, context.pool)


def _audit(  # noqa: PLR0917 - the parts of one audit row
    connection: Connection, action: str, user: UUID, agent: UUID, kind: str, target: str, now: datetime
) -> None:
    """One audit row about a credential or session of an agent: the person as actor, the agent beside them, and for a
    credential the purpose `agent`, so nobody reads a passkey of the person into it."""
    detail = {"passkey_id": target, "purpose": PURPOSE} if kind == "passkey" else {"key_id": target}
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=action,
            result="ok",
            target_kind=kind,
            target_id=target,
            detail=detail,
            agent_id=agent,
        ),
    )


def sign_in(
    connection: Connection, context: HubContext, certificate: Certificate, ceremony: Ceremony, now: datetime
) -> dict[str, Any]:
    """`login/finish` with the credential of an active agent: a browser session of that agent. `credential_invalid` for
    an unknown or removed credential, one of a revoked agent, and for a sign-in that is to confirm a pairing, which
    needs the person's gesture."""
    row = connection.execute(_SIGNING_IN, (certificate.credential_id,)).fetchone()
    if row is None or ceremony.pairing_id is not None:
        raise HubError("credential_invalid")
    agent, user, public_key, stored_count = row
    try:
        certified = verify_certificate(
            certificate,
            passkey_public_key=bytes(public_key),
            relying_party=relying_party(context.config),
            now=int(now.timestamp()),
            max_lifetime=SESSION_KEY_MAX_SECONDS,
            gesture=False,
        )
        if not hmac.compare_digest(certified.statement.hub_value, ceremony.challenge):
            raise PasskeyRefusal("challenge_mismatch")
        sign_count = check_counter(int(stored_count), certified.sign_count)
    except PasskeyRefusal as refusal:
        raise HubError(refusal.error) from None
    expires = min(
        datetime.fromtimestamp(certified.statement.expires, UTC), now + timedelta(seconds=SESSION_KEY_ISSUE_SECONDS)
    )
    connection.execute(
        "UPDATE hub.agent_passkey SET sign_count = %s, last_used_at = %s WHERE credential_id = %s",
        (sign_count, now, certificate.credential_id),
    )
    connection.execute(
        "INSERT INTO hub.agent_passkey_session (key_id, agent_id, user_id, credential_id, public_key, statement,"
        " created_at, expires_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (
            certified.session_key_id,
            agent,
            user,
            certificate.credential_id,
            certified.statement.session_public_key,
            certificate.statement.decode("ascii"),
            now,
            expires,
        ),
    )
    _audit(connection, "auth.login", user, agent, "passkey", credential_reference(certificate.credential_id), now)
    return {
        "user_id": str(user),
        "key_id": certified.session_key_id,
        "expires_at": format_time(expires),
        "prf_expected": False,
    }


def resolve(context: KeyContext, connection: Connection, key_id: str) -> ResolvedKey | None:
    """The agent behind a browser session its own passkey signed in, None for an unknown session key: the principal of
    the agent's own key (`agents.keys`), with the session key beside it. `key_revoked` once the session ended, the
    credential was removed or the agent is not active any more; `session_expired` past the session's end."""
    row = connection.execute(_SESSION, (key_id,)).fetchone()
    if row is None:
        return None
    agent_id, public_key, expires_at, ended = row
    now = context.clock()
    found = None if ended else agent_of(connection, agent_id, key_id_of(agent_id), now, session_key=key_id)
    if found is None or found.revoked or found.principal.attributes["state"] != "active":
        raise HubError("key_revoked")
    if expires_at <= now:
        raise HubError("session_expired")
    return ResolvedKey(principal=found.principal, verify=session_verifier(bytes(public_key)))


def session_of(principal: Principal) -> str | None:
    """The key ID of the browser session an agent signed this request with, None for its own key."""
    found = principal.attributes.get(SESSION_ATTRIBUTE) if principal.kind == "agent" else None
    return found if isinstance(found, str) else None


def end_session(connection: Connection, principal: Principal, key_id: str, now: datetime) -> None:
    """End one browser session of the agent; the agent, its key and its credential stay."""
    agent, user = acting(principal), principal.principal_id
    if agent is None or user is None:
        raise HubError("forbidden")
    connection.execute(
        "UPDATE hub.agent_passkey_session SET ended_at = %s WHERE key_id = %s AND agent_id = %s AND ended_at IS NULL",
        (now, key_id, agent),
    )
    _audit(connection, "auth.session_end", user, agent, "browser_session", key_id, now)


def renew_session(
    connection: Connection, principal: Principal, key_id: str, until: datetime, now: datetime
) -> datetime:
    """Move the end of one browser session of the agent to `until`, never earlier than it was."""
    agent, user = acting(principal), principal.principal_id
    if agent is None or user is None:
        raise HubError("forbidden")
    row = connection.execute(
        "UPDATE hub.agent_passkey_session SET expires_at = GREATEST(expires_at, %s)"
        " WHERE key_id = %s AND agent_id = %s AND ended_at IS NULL RETURNING expires_at",
        (until, key_id, agent),
    ).fetchone()
    if row is None:
        raise HubError("key_revoked")
    _audit(connection, "auth.session_renew", user, agent, "browser_session", key_id, now)
    renewed: datetime = row[0]
    return renewed


def remove(connection: Connection, user: UUID, credential_id: bytes, now: datetime) -> UUID | None:
    """Remove the credential of an agent of `user` with its open sessions; the agent, None when it is none of them. The
    caller audits the step and closes the agent's streams."""
    row = connection.execute(
        "UPDATE hub.agent_passkey SET removed_at = %s WHERE credential_id = %s AND user_id = %s AND removed_at IS NULL"
        " RETURNING agent_id",
        (now, credential_id, user),
    ).fetchone()
    if row is None:
        return None
    connection.execute(
        "UPDATE hub.agent_passkey_session SET ended_at = %s WHERE credential_id = %s AND ended_at IS NULL",
        (now, credential_id),
    )
    agent: UUID = row[0]
    return agent


def listed(connection: Connection, agents: Sequence[UUID]) -> dict[UUID, list[dict[str, Any]]]:
    """The passkeys of each of `agents` that has one, oldest first, as the list of the agents shows them."""
    found: dict[UUID, list[dict[str, Any]]] = {}
    if not agents:
        return found
    for agent, credential_id, created, used in connection.execute(_LISTED, (list(agents),)).fetchall():
        found.setdefault(agent, []).append(
            {
                "credential_id": b64url_encode(bytes(credential_id)),
                "created_at": format_time(created),
                "last_used_at": None if used is None else format_time(used),
            }
        )
    return found
