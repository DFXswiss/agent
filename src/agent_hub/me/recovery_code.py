"""Replacing the recovery code (06-web.md section 3.2 "generate a new recovery code", 04-crypto.md section 5.5; KOR-01,
AUD-01 B-06).

The browser draws a new recovery code, seals the unlocked identity for the recovery slot with its `KEK_rec`, shows the
code and lets the user confirm it (re-typing the last group, as at onboarding); only then it replaces the slot. The
hub sees `new_recovery_id` and the sealed slot, never the code.

A session alone may not replace the slot: a stolen session key could otherwise plant a recovery code of the thief and
take the identity over. The replacement needs one of:

1. **A fresh passkey assertion** (any time): `POST /v1/me/recovery/begin` (signed) opens a `recovery_rotate` ceremony
   of the caller with a 32-byte challenge and answers `{ceremony_id, challenge, options}` (the request options of a
   login: discoverable credentials, UV required, PRF). The browser runs `get()` with that challenge and sends the
   assertion with the slot: `PUT /v1/me/bundles/recovery {bundle_ct, new_recovery_id, assertion:{ceremony_id,
   credential_id, authenticator_data, client_data_json, signature}}`. The ceremony must be the caller's, open and
   unexpired (it is consumed by this one attempt; else `400 ceremony_invalid`); the credential an active passkey of the
   caller (`credential_invalid`); the assertion is checked like a sign-in (`agent_core.passkey.webauthn`: type
   `webauthn.get`, challenge, origin, RP ID, UP and UV, signature, counter), each refusal with its code.
2. **A finished recovery** (as before, 04-crypto.md section 5.5): a `recovery` registration ceremony of the caller
   (never the proof ceremony with `hub_value`) that added a passkey after the slot was last written, and the caller's
   browser session signed in with that passkey. Once per recovery; every other session of the user (one opened
   before the recovery included) needs the assertion of way 1.

Both replace `user_identity.recovery_id` (`409 id_conflict` when another user has it) and the slot, and are audited
as `auth.recovery {step: "rotate"}`.

The same fresh passkey assertion (`take`, `verify_assertion`) is what `POST /v1/passkeys/register/begin {add: true,
assertion}` requires before a further passkey is added (`agent_hub.auth.passkeys_manage.begin_add`, 04-crypto.md
section 5.6; audited `auth.recovery {step: "passkey_add"}`), and what `POST /v1/me/approval-passkeys/register/begin`
requires before an approval passkey is registered (`agent_hub.auth.approval_passkeys.begin`, 03-api.md section 4.1b,
same audit step). The `rotate_begin` row of `begin` is therefore the challenge of a proof for any of these uses.

**The agent with full access** draws a recovery code of its own, which opens a standby agent and needs nothing of this
module (`agent_platform.standby`, ADR-5003 section 8, step A6). Beside it, it orders a new code for the person: its
`POST /v1/me/recovery/begin` tells them (`agent_act`, `recovery_new`), and their own client makes the code as above.
The code in force stays valid until the client has sealed the identity with the new one, opened it again with the code
the person typed back and written the slot; doing nothing is the way back. The agent never makes the
code of an account with a passkey: it would know it, and a code opens the account for whoever knows it, also after the
agent is revoked. The ceremony it gets is
bound to it and serves no assertion, so it is no challenge somebody could have signed.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any, cast

import psycopg
import psycopg.errors

from agent_core.passkey.encoding import verify_passkey_signature
from agent_core.passkey.errors import PasskeyRefusal
from agent_core.passkey.webauthn import TYPE_GET, check_client_data, check_counter, check_sign_in_authenticator_data
from agent_core.signing import b64url_encode
from agent_hub.agents import steps
from agent_hub.agents.passkeys import acting
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.auth.ceremonies import (
    Ceremony,
    credential_reference,
    insert_ceremony,
    relying_party,
    request_options,
    take_ceremony,
)
from agent_hub.auth.fields import CredentialId, Strict, Uuid7, b64u_text, decode
from agent_hub.auth.keys import Principal
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.http.context import HubContext
from agent_hub.notifications.rules import publish_rows

ROTATE = "recovery_rotate"
ORDER = "recovery_new"
"""The act of an agent that orders a new code (`agents.scope.FULL_ACCESS_STEPS`)."""


class RecoveryAssertion(Strict):
    """A passkey assertion over the challenge of a `recovery_rotate` ceremony (field names as in the login
    certificate)."""

    ceremony_id: Uuid7
    credential_id: CredentialId
    authenticator_data: Annotated[str, b64u_text(8192)]
    client_data_json: Annotated[str, b64u_text(8192)]
    signature: Annotated[str, b64u_text(256)]


def begin(context: HubContext, principal: Principal) -> dict[str, Any]:
    """`POST /v1/me/recovery/begin`: a `recovery_rotate` ceremony of the caller; of an agent with full access the order
    of a new code, which tells the person (module docstring)."""
    now = context.clock()
    user_id = cast(uuid.UUID, principal.principal_id)
    with transaction(context.pool) as connection:
        ceremony = insert_ceremony(connection, kind=ROTATE, now=now, user_id=user_id, agent_id=acting(principal))
        notices = steps.taken(connection, principal, ORDER, ceremony.id, now)
        append_audit(
            connection,
            AuditRow(
                at=now,
                actor_kind="user",
                actor_id=user_id,
                action="auth.recovery",
                result="ok",
                target_kind="ceremony",
                target_id=str(ceremony.id),
                detail={"step": "rotate_begin"},
            ),
        )
    publish_rows(notices, context.pool)
    return {
        "ceremony_id": str(ceremony.id),
        "challenge": b64url_encode(ceremony.challenge),
        "options": request_options(context.config),
    }


def owned_by(user_id: uuid.UUID) -> Callable[[Ceremony], None]:
    """The check of a proof ceremony before it is consumed: it is the caller's (`ceremony_invalid` for any other one,
    which stays untouched, and for one an agent opened)."""

    def own(ceremony: Ceremony) -> None:
        if ceremony.user_id != user_id or ceremony.agent_id is not None:
            raise HubError("ceremony_invalid")

    return own


def take(context: HubContext, user_id: uuid.UUID, assertion: RecoveryAssertion, now: datetime) -> Ceremony:
    """Consume the caller's open `recovery_rotate` ceremony (one attempt per challenge; `ceremony_invalid` for any
    other ceremony, which stays untouched)."""
    return take_ceremony(context.pool, assertion.ceremony_id, (ROTATE,), now, owned_by(user_id))


def verify_assertion(
    connection: psycopg.Connection[Any],
    context: HubContext,
    *,
    user_id: uuid.UUID,
    assertion: RecoveryAssertion,
    ceremony: Ceremony,
    now: datetime,
) -> str:
    """Check the assertion like a sign-in against an active passkey of the caller (locked) and keep its counter; the
    audit reference of the passkey."""
    credential_id = decode(assertion.credential_id)
    passkey = connection.execute(
        "SELECT public_key, sign_count FROM hub.passkey WHERE credential_id = %s AND user_id = %s"
        " AND removed_at IS NULL FOR UPDATE",
        (credential_id, user_id),
    ).fetchone()
    if passkey is None:
        raise HubError("credential_invalid")
    party = relying_party(context.config)
    client_data = decode(assertion.client_data_json)
    authenticator_data = decode(assertion.authenticator_data)
    try:
        check_client_data(client_data, expected_type=TYPE_GET, challenge=ceremony.challenge, origin=party.origin)
        head = check_sign_in_authenticator_data(authenticator_data, party.rp_id)
        if not verify_passkey_signature(
            bytes(passkey[0]), decode(assertion.signature), authenticator_data, client_data
        ):
            raise PasskeyRefusal("signature_invalid")
        sign_count = check_counter(int(passkey[1]), head.sign_count)
    except PasskeyRefusal as refusal:
        raise HubError(refusal.error) from None
    connection.execute(
        "UPDATE hub.passkey SET sign_count = %s, last_used_at = %s WHERE credential_id = %s",
        (sign_count, now, credential_id),
    )
    return credential_reference(credential_id)


def allowed_after_recovery(connection: psycopg.Connection[Any], user_id: uuid.UUID, session_key: str | None) -> bool:
    """A finished recovery since the slot was last written: a used `recovery` registration ceremony of the user (not
    the proof ceremony, which carries `hub_value`) whose finish added a passkey (`created_at` = the ceremony's
    `used_at`, both the hub clock of that request), and the browser session `session_key` of the caller signed in
    with that passkey (no session key: never). The slot row is locked."""
    row = connection.execute(
        "SELECT 1 FROM hub.identity_bundle b WHERE b.user_id = %(user)s AND b.slot = 'recovery'"
        " AND EXISTS (SELECT 1 FROM hub.ceremony c JOIN hub.passkey p ON p.user_id = c.user_id"
        " AND p.created_at = c.used_at JOIN hub.browser_session s ON s.credential_id = p.credential_id"
        " AND s.user_id = c.user_id AND s.key_id = %(key)s"
        " WHERE c.user_id = %(user)s AND c.kind = 'recovery' AND c.hub_value IS NULL"
        " AND c.used_at IS NOT NULL AND c.used_at > b.updated_at) FOR UPDATE OF b",
        {"user": user_id, "key": session_key},
    ).fetchone()
    return row is not None


def rotate(
    connection: psycopg.Connection[Any],
    user_id: uuid.UUID,
    new_recovery_id: str,
    proven_by: str | None,
    now: datetime,
    *,
    agent_id: uuid.UUID | None = None,
    session_key: str | None = None,
) -> None:
    """Replace the recovery ID (the caller writes the slot afterwards in the same transaction) and audit it;
    `proven_by` is the passkey of a verified assertion, None for the replacement after a recovery or by an agent
    (`agent_id`: the agent's signed request is its proof, as the assertion is the browser's; ADR-056 §4).
    `session_key`: the key ID of the caller's browser session, which the replacement after a recovery is bound to."""
    if proven_by is None and agent_id is None and not allowed_after_recovery(connection, user_id, session_key):
        raise HubError("forbidden")
    try:
        with connection.transaction():
            connection.execute(
                "UPDATE hub.user_identity SET recovery_id = %s WHERE user_id = %s", (new_recovery_id, user_id)
            )
    except psycopg.errors.UniqueViolation:
        raise HubError("id_conflict") from None
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user_id,
            action="auth.recovery",
            result="ok",
            target_kind=("agent" if agent_id is not None else "user") if proven_by is None else "passkey",
            target_id=(str(agent_id or user_id)) if proven_by is None else proven_by,
            detail={"step": "rotate"},
        ),
    )
