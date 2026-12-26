"""Approval passkeys of deploy approvals (ADR-849 section 5, 03-api.md section 4.1b).

A person approves a release with a passkey they sign in with (`approval_keys`, the definition of an active approval
key); nothing is registered for that. A dedicated approval passkey, which this module registers, is a further choice and
never demanded: an ES256 credential on the platform's RP ID whose WebAuthn assertion a deploy device verifies as an
OpenSSH `webauthn-sk-ecdsa-sha2-nistp256@openssh.com` signature, as it does that of a sign-in passkey. It has its own
table `hub.approval_passkey` and is never in `hub.passkey`, so the sign-in (`login/finish`), the proof of a fresh
assertion and the identity bundle never know it (`credential_invalid` for the first two, `403 forbidden` for a bundle
slot `passkey:<credential>`). A person may hold several.

- `GET /v1/me/approval-passkeys`: the caller's active approval keys with their 65-byte public point and the RP ID, from
  which the browser builds the allowed-signers line and the fingerprint (`web/src/core/deploy/sshsig.ts`): the dedicated
  ones (`approval_passkeys`, at most `PER_USER`, oldest first) and the sign-in passkeys (`sign_in_passkeys`, of the
  `PER_USER` most recently used ones those that are usable, `approval_keys.usable`; `sign_in_unusable` counts the
  others). A further registration beyond `PER_USER` active ones is `413 quota_exceeded`.
- `POST /v1/me/approval-passkeys/register/begin {assertion}`: like a further sign-in passkey, a session alone may not
  add one (04-crypto.md section 5.6): `assertion` is a fresh assertion of an active sign-in passkey of the caller over
  the challenge of `POST /v1/me/recovery/begin`, checked by `agent_hub.me.recovery_code` and audited as
  `auth.recovery {step: "passkey_add"}`. The ceremony `add_approval_passkey` answers creation options with ES256 only,
  user verification and a resident key required, a user handle of its own for each credential (never the account's),
  the purpose as name, no extension and the caller's approval passkeys excluded (never the sign-in passkeys: a browser
  refuses `create()` on an authenticator holding an excluded credential, so the synced provider or hardware key that
  holds the sign-in passkey could never hold an approval passkey).
- `POST /v1/me/approval-passkeys/register/finish {ceremony_id, credential}`: the attestation is verified as for a
  sign-in passkey (`verify_registration`: type, challenge, origin, RP ID, UP, UV, ES256 on P-256); an extension output
  (flag ED) is `credential_invalid`. Audit `auth.passkey_add {passkey_id, purpose: "approval"}`.
- `DELETE /v1/me/approval-passkeys/{credential_id}`: retires an active approval passkey of the caller (`retired_at`,
  E-66: nothing is deleted); an unknown, foreign or retired one is `404 not_found`. Audit
  `auth.passkey_remove {passkey_id, purpose: "approval"}`. Its line must be removed from every device by hand: the
  platform never writes an allowed-signers list.

The hub stores no name for a key: the authenticator keeps the name the browser gives it at creation.
"""

from __future__ import annotations

import secrets
import uuid
from collections.abc import Callable
from typing import Any, cast

import psycopg

from agent_core.passkey.errors import PasskeyRefusal
from agent_core.passkey.webauthn import FLAG_ED, verify_registration
from agent_core.signing import b64url_decode, b64url_encode
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.auth import approval_keys
from agent_hub.auth.ceremonies import (
    ES256,
    RP_NAME,
    TIMEOUT_MS,
    USER_UPDATE,
    Ceremony,
    consumed,
    credential_reference,
    insert_ceremony,
    lock_credential_id,
    relying_party,
)
from agent_hub.auth.fields import Strict, Uuid7, decode
from agent_hub.auth.keys import Principal
from agent_hub.auth.register import AttestationCredential
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.http.context import HubContext
from agent_hub.me import recovery_code
from agent_hub.me.recovery_code import RecoveryAssertion

KIND = "add_approval_passkey"
PURPOSE = "approval"
USER_NAME = "agent.dfx.swiss deploy approval"
USER_HANDLE_BYTES = 16
PER_USER = 20
"""The most active approval passkeys of one user; a further registration is `413 quota_exceeded`. Also the most sign-in
passkeys the listing reads."""
_DEDICATED = (
    "SELECT credential_id, public_key, created_at FROM hub.approval_passkey WHERE user_id = %s"
    " AND retired_at IS NULL ORDER BY created_at, credential_id LIMIT %s"
)
_SIGN_IN = (
    "SELECT credential_id, public_key, created_at FROM hub.passkey WHERE user_id = %s"
    " AND removed_at IS NULL ORDER BY last_used_at DESC, credential_id LIMIT %s"
)


class ApprovalBegin(Strict):
    """`{assertion}`: a fresh assertion of an active sign-in passkey of the caller (KOR-01)."""

    assertion: RecoveryAssertion


class ApprovalFinish(Strict):
    """`{ceremony_id, credential}` of an `add_approval_passkey` ceremony."""

    ceremony_id: Uuid7
    credential: AttestationCredential


def _user(principal: Principal) -> uuid.UUID:
    return cast(uuid.UUID, principal.principal_id)


def _approval_ids(connection: psycopg.Connection[Any], user_id: uuid.UUID) -> list[bytes]:
    rows = connection.execute(
        "SELECT credential_id FROM hub.approval_passkey WHERE user_id = %s AND retired_at IS NULL"
        " ORDER BY created_at, credential_id",
        (user_id,),
    ).fetchall()
    return [bytes(row[0]) for row in rows]


def creation_options(context: HubContext, challenge: bytes, exclude: list[bytes]) -> dict[str, Any]:
    """`PublicKeyCredentialCreationOptions` JSON of an approval passkey (ADR-849 section 5): no PRF, no extension."""
    return {
        "rp": {"id": context.config.public.rp_id, "name": RP_NAME},
        "user": {
            "id": b64url_encode(secrets.token_bytes(USER_HANDLE_BYTES)),
            "name": USER_NAME,
            "displayName": USER_NAME,
        },
        "challenge": b64url_encode(challenge),
        "pubKeyCredParams": [{"type": "public-key", "alg": ES256}],
        "authenticatorSelection": {
            "residentKey": "required",
            "userVerification": "required",
            "requireResidentKey": True,
        },
        "timeout": TIMEOUT_MS,
        "attestation": "none",
        "excludeCredentials": [{"type": "public-key", "id": b64url_encode(raw)} for raw in exclude],
    }


def listing(context: HubContext, principal: Principal) -> dict[str, Any]:
    """`GET /v1/me/approval-passkeys`."""
    params = (_user(principal), PER_USER)
    with transaction(context.pool) as connection:
        dedicated = connection.execute(_DEDICATED, params).fetchall()
        sign_in = connection.execute(_SIGN_IN, params).fetchall()
    offered = [row for row in sign_in if approval_keys.usable(bytes(row[1]))]
    return {
        "rp_id": context.config.public.rp_id,
        "approval_passkeys": [_key(row) for row in dedicated],
        "sign_in_passkeys": [_key(row) for row in offered],
        "sign_in_unusable": len(sign_in) - len(offered),
    }


def _key(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "credential_id": b64url_encode(bytes(row[0])),
        "public_key": b64url_encode(bytes(row[1])),
        "created_at": format_time(row[2]),
    }


def begin(context: HubContext, principal: Principal, body: ApprovalBegin) -> dict[str, Any]:
    """`POST /v1/me/approval-passkeys/register/begin`: the ceremony opens only after the fresh assertion verified.

    One commit (ADR-1191 section 4, V38 of `docs/platform/hub-call-inventory.md`): the consumed proof ceremony, the
    passkey's counter, the audit row and the new ceremony share it (`consumed`), so the request waits for one flush of
    the write-ahead log. A failed assertion still consumes the proof ceremony (one attempt per challenge): its
    savepoint is rolled back and the consumption alone is committed."""
    user_id = _user(principal)
    now = context.clock()
    proof_id, owned = body.assertion.ceremony_id, recovery_code.owned_by(user_id)
    with consumed(context.pool, proof_id, (recovery_code.ROTATE,), now, owned, user_id=user_id) as consumption:
        connection = consumption.connection
        proven_by = recovery_code.verify_assertion(
            connection, context, user_id=user_id, assertion=body.assertion, ceremony=consumption.ceremony, now=now
        )
        # only the approval passkeys: excluding a sign-in passkey would refuse the authenticator that holds it
        exclude = _approval_ids(connection, user_id)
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
        ceremony = insert_ceremony(connection, kind=KIND, now=now, user_id=user_id)
    return {"ceremony_id": str(ceremony.id), "options": creation_options(context, ceremony.challenge, exclude)}


def _caller_check(principal: Principal) -> Callable[[Ceremony], None]:
    """The ceremony belongs to the caller (checked before it is consumed)."""

    def check(ceremony: Ceremony) -> None:
        if ceremony.user_id != principal.principal_id:
            raise HubError("forbidden")

    return check


def finish(context: HubContext, principal: Principal, body: ApprovalFinish) -> dict[str, Any]:
    """`POST /v1/me/approval-passkeys/register/finish`.

    One commit (ADR-1191 section 4, V38 of `docs/platform/hub-call-inventory.md`): the consumed ceremony, the stored
    passkey and its audit row share it (`consumed`), so the request waits for one flush of the write-ahead log. A
    refused registration still consumes the ceremony (one attempt per challenge) and stores nothing else."""
    user_id = _user(principal)
    now = context.clock()
    credential = body.credential
    check = _caller_check(principal)
    with consumed(context.pool, body.ceremony_id, (KIND,), now, check, user_id=user_id, user_lock=USER_UPDATE) as found:
        connection = found.connection
        try:
            registration = verify_registration(
                credential_id=decode(credential.id),
                client_data_json=decode(credential.clientDataJSON),
                attestation_object=decode(credential.attestationObject),
                challenge=found.ceremony.challenge,
                relying_party=relying_party(context.config),
            )
        except PasskeyRefusal as refusal:
            raise HubError(refusal.error) from None
        if registration.flags & FLAG_ED:
            raise HubError("credential_invalid")
        reference = credential_reference(registration.credential_id)
        # the caller may have been released or disabled since the request was authenticated (jobs._release
        # deletes the principal under the lock `consumed` took first, USER_UPDATE): nothing is stored then, as in
        # register._store_further
        if not found.active:
            raise HubError("ceremony_invalid")
        if len(_approval_ids(connection, user_id)) >= PER_USER:
            raise HubError("quota_exceeded")
        # a credential ID that is a sign-in passkey is never also an approval passkey (locked against a parallel
        # sign-in registration of the same ID, agent_hub.auth.register._insert_passkey)
        lock_credential_id(connection, registration.credential_id)
        sign_in = connection.execute(
            "SELECT 1 FROM hub.passkey WHERE credential_id = %s", (registration.credential_id,)
        ).fetchone()
        values = (registration.credential_id, user_id, registration.public_key, registration.sign_count, now)
        stored = connection.execute(
            "INSERT INTO hub.approval_passkey (credential_id, user_id, public_key, sign_count, created_at)"
            " SELECT %s, %s, %s, %s, %s WHERE %s ON CONFLICT (credential_id) DO NOTHING RETURNING credential_id",
            (*values, sign_in is None),
        ).fetchone()
        if stored is None:
            raise HubError("credential_invalid")
        append_audit(
            connection,
            AuditRow(
                at=now,
                actor_kind="user",
                actor_id=user_id,
                action="auth.passkey_add",
                result="ok",
                target_kind="passkey",
                target_id=reference,
                detail={"passkey_id": reference, "purpose": PURPOSE},
            ),
        )
    return {"credential_id": b64url_encode(registration.credential_id)}


def retire(context: HubContext, principal: Principal, credential_text: str) -> dict[str, Any]:
    """`DELETE /v1/me/approval-passkeys/{credential_id}`: sets `retired_at`, deletes nothing (E-66)."""
    user_id = _user(principal)
    credential_id = b64url_decode(credential_text)
    if credential_id is None or b64url_encode(credential_id) != credential_text:
        raise HubError("not_found")
    now = context.clock()
    reference = credential_reference(credential_id)
    with transaction(context.pool) as connection:
        row = connection.execute(
            "UPDATE hub.approval_passkey SET retired_at = %s WHERE credential_id = %s AND user_id = %s"
            " AND retired_at IS NULL RETURNING credential_id",
            (now, credential_id, user_id),
        ).fetchone()
        if row is None:
            raise HubError("not_found")
        append_audit(
            connection,
            AuditRow(
                at=now,
                actor_kind="user",
                actor_id=user_id,
                action="auth.passkey_remove",
                result="ok",
                target_kind="passkey",
                target_id=reference,
                detail={"passkey_id": reference, "purpose": PURPOSE},
            ),
        )
    return {}
