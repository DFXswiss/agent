"""Adding and removing passkeys of the signed-in user (03-api.md section 4.1, 04-crypto.md section 5.6).

- `POST /v1/passkeys/register/begin {add: true, assertion}` (signed): `agent_hub.auth.register.begin` hands the
  request to `begin_add`. A session alone may not add a passkey: `assertion` is a fresh assertion of an active passkey
  of the caller over the challenge of a `POST /v1/me/recovery/begin` ceremony, checked exactly as for the replacement
  of the recovery code (`agent_hub.me.recovery_code`, KOR-01: the caller's open, unexpired ceremony, consumed by this
  one attempt, else `400 ceremony_invalid`; an active own passkey, else `credential_invalid`; the assertion like a
  sign-in, counter included); without it `403 forbidden`. The consumed proof is audited as `auth.recovery {step:
  "passkey_add"}` with the confirming passkey as target. Only then `begin_add` opens an `add_passkey` ceremony for
  the caller and answers `{ceremony_id, user_id, options}` (the creation options exclude the user's active passkeys).
  `register/finish` adds the passkey (HUB-03, audited `auth.passkey_add`, notification `passkey_added`); the browser
  then uploads the new passkey slot (`PUT /v1/me/bundles/passkey:<id>`).
- `DELETE /v1/passkeys/{credential_id}` (signed): removes an active passkey of the caller (`removed_at`), deletes its
  identity-bundle slot and ends the browser sessions certified by it together with their open streams (`close_keys`
  after the commit, as `POST /v1/session/end` does); the caller's last active passkey is refused
  (`403 last_passkey`), an unknown, foreign or removed passkey is `404 not_found`. The user's active passkeys are
  locked first, so two parallel removals can never remove the last one. Audit `auth.passkey_remove` (the passkey is
  named in `target_id`, as HUB-03 does for `auth.passkey_add`). The same route removes the credential of an agent
  (`agent_hub.agents.passkeys`, ADR-5003) with its sessions; the rule of the last passkey is about the person's alone.
"""

from __future__ import annotations

import uuid
from typing import Any, cast

from agent_core.signing import b64url_decode, b64url_encode
from agent_hub.agents import passkeys as agent_passkeys
from agent_hub.agents import steps
from agent_hub.agents.keys import key_id_of
from agent_hub.agents.notify import account_change
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.auth.ceremonies import creation_options, credential_reference, insert_ceremony
from agent_hub.auth.keys import Principal
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.http.context import HubContext
from agent_hub.me import bundle_stage, recovery_code
from agent_hub.me.recovery_code import RecoveryAssertion
from agent_hub.notifications.rules import publish_rows
from agent_hub.stream.publish import close_keys


def _user(principal: Principal) -> uuid.UUID:
    return cast(uuid.UUID, principal.principal_id)


def active_passkeys(connection: Any, user_id: uuid.UUID, *, lock: bool = False) -> list[bytes]:
    """The credential IDs of the user's active passkeys, oldest first (locked with `lock`)."""
    suffix = " FOR UPDATE" if lock else ""
    rows = connection.execute(
        "SELECT credential_id FROM hub.passkey WHERE user_id = %s AND removed_at IS NULL"
        f" ORDER BY created_at, credential_id{suffix}",
        (user_id,),
    ).fetchall()
    return [bytes(row[0]) for row in rows]


def begin_add(context: HubContext, principal: Principal, assertion: RecoveryAssertion | None) -> dict[str, Any]:
    """`register/begin {add: true, assertion}` of a signed-in user: the ceremony opens only after the assertion of an
    active passkey of the caller verified (`403 forbidden` without one). The consumed proof ceremony stays a commit of
    its own (one attempt per challenge, also when the assertion fails); the passkey's counter, the audit row and the new
    ceremony share one, so the request waits for two flushes of the write-ahead log, not three (ADR-1191 section 4)."""
    user_id = _user(principal)
    if assertion is None:
        raise HubError("forbidden")
    now = context.clock()
    proof = recovery_code.take(context, user_id, assertion, now)
    with transaction(context.pool) as connection:
        proven_by = recovery_code.verify_assertion(
            connection, context, user_id=user_id, assertion=assertion, ceremony=proof, now=now
        )
        exclude = active_passkeys(connection, user_id)
        # the proof is audited like the one of a recovery-code replacement (`step: rotate`), naming its passkey
        append_audit(
            connection,
            AuditRow(
                at=now,
                actor_kind="user",
                actor_id=user_id,
                action="auth.recovery",
                result="ok",
                target_kind="passkey",
                target_id=proven_by,
                detail={"step": "passkey_add"},
            ),
        )
        ceremony = insert_ceremony(connection, kind="add_passkey", now=now, user_id=user_id)
    return {
        "ceremony_id": str(ceremony.id),
        "user_id": str(user_id),
        "options": creation_options(context.config, user_id, ceremony.challenge, exclude),
    }


def remove(context: HubContext, principal: Principal, credential_text: str) -> dict[str, Any]:
    """`DELETE /v1/passkeys/{credential_id}`."""
    user_id = _user(principal)
    credential_id = b64url_decode(credential_text)
    if credential_id is None or b64url_encode(credential_id) != credential_text:
        raise HubError("not_found")
    now = context.clock()
    with transaction(context.pool) as connection:
        active = active_passkeys(connection, user_id, lock=True)
        owner = None
        if credential_id not in active:
            owner = agent_passkeys.remove(connection, user_id, credential_id, now)
            if owner is None:
                raise HubError("not_found")
        elif len(active) == 1:
            raise HubError("last_passkey")
        # the person's agent with full access takes the step with its own proof (ADR-5003); `passkey_removed` tells
        steps.taken(connection, principal, "passkey_remove", credential_reference(credential_id), now, told=True)
        connection.execute("UPDATE hub.passkey SET removed_at = %s WHERE credential_id = %s", (now, credential_id))
        notices = account_change(
            connection, user_id, "passkey_removed", now, target=credential_reference(credential_id)
        )
        connection.execute(
            "DELETE FROM hub.identity_bundle WHERE user_id = %s AND slot = %s",
            (user_id, "passkey:" + credential_text),
        )
        bundle_stage.drop(connection, user_id, "passkey:" + credential_text, now)
        ended = connection.execute(
            "UPDATE hub.browser_session SET ended_at = %s WHERE credential_id = %s AND ended_at IS NULL"
            " RETURNING key_id",
            (now, credential_id),
        ).fetchall()
        append_audit(
            connection,
            AuditRow(
                at=now,
                actor_kind="user",
                actor_id=user_id,
                action="auth.passkey_remove",
                result="ok",
                target_kind="passkey",
                target_id=credential_reference(credential_id),
                detail={
                    "passkey_id": credential_reference(credential_id),
                    **({} if owner is None else {"purpose": agent_passkeys.PURPOSE}),
                },
            ),
        )
    publish_rows(notices, context.pool)
    close_keys(user_id, [str(row[0]) for row in ended] if owner is None else [key_id_of(owner)])
    return {}
