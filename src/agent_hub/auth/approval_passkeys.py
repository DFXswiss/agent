"""Approval passkeys of deploy approvals (ADR-849 section 5, 03-api.md section 4.1b).

A person approves a release with a passkey they sign in with (`approval_keys`, the definition of an active approval
key); nothing is registered for that. A dedicated approval passkey, which this module registers, is a further choice and
never demanded: an ES256 credential on the platform's RP ID whose WebAuthn assertion a deploy device verifies as an
OpenSSH `webauthn-sk-ecdsa-sha2-nistp256@openssh.com` signature, as it does that of a sign-in passkey. It has its own
table `hub.approval_passkey` and is never in `hub.passkey`, so the sign-in (`login/finish`), the proof of a fresh
assertion and the identity bundle never know it (`credential_invalid` for the first two, `403 forbidden` for a bundle
slot `passkey:<credential>`). A person may hold several.

- `GET /v1/me/approval-passkeys?limit=&after=&first=`: a page of the caller's active approval keys with their 65-byte
  public point and the RP ID, from which the browser builds the allowed-signers line and the fingerprint
  (`web/src/core/deploy/sshsig.ts`). One order over both kinds: the sign-in passkeys (`sign_in_passkeys`), most recently
  used first, then the dedicated ones (`approval_passkeys`), oldest first. `limit` (1 to `PAGE_MAX`) bounds both lists
  together, `after` is the `next_after` of the page before (null at the end), so every active key is reached. `first`
  names a key to put at the front: when it is an active usable key of the caller it is on the first page and on no later
  one that names it too; any other credential ID changes nothing and is not told apart. A key that is not usable
  (`approval_keys.usable`) is on no page; `sign_in_unusable` is the number of sign-in passkeys this page left out for
  that reason, which a client adds up over the pages it reads. A page reads and checks its own rows and one more, so its
  work is bounded by `limit`; the answer names no number of all keys, because only the point of each key tells whether
  it counts, and that work would grow with the keys of the person (KONZEPT E-87). With the query `agent_keys=true`
  the first page also names `agent_keys`: the approval keys of the person's active agents with full access
  (`auth.approval_agent`, ADR-5312), each with its agent, its `ssh-ed25519` line and its fingerprint; a later page names
  none, and without the query the answer has exactly the fields above.
- `POST /v1/me/approval-passkeys/register/begin {assertion}`: like a further sign-in passkey, a session alone may not
  add one (04-crypto.md section 5.6): `assertion` is a fresh assertion of an active sign-in passkey of the caller over
  the challenge of `POST /v1/me/recovery/begin`, checked by `agent_hub.me.recovery_code` and audited as
  `auth.recovery {step: "passkey_add"}`. The ceremony `add_approval_passkey` answers creation options with ES256 only,
  user verification and a resident key required, a user handle of its own for each credential (never the account's),
  the purpose as name, no extension and the caller's approval passkeys excluded (never the sign-in passkeys: a browser
  refuses `create()` on an authenticator holding an excluded credential, so the synced provider or hardware key that
  holds the sign-in passkey could never hold an approval passkey). With `PER_USER` active ones it is `413
  quota_exceeded`, before the person makes a passkey the hub would not take; `register/finish` checks again.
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

import json
import secrets
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast

import psycopg
from pydantic import model_validator

from agent_core.passkey.errors import PasskeyRefusal
from agent_core.passkey.webauthn import FLAG_ED, verify_registration
from agent_core.signing import b64url_decode, b64url_encode
from agent_hub.agents import production
from agent_hub.agents.fullaccess import require_active_full
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.auth import approval_agent, approval_keys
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
from agent_hub.auth.fields import B64u64, Strict, Uuid7, decode
from agent_hub.auth.keys import Principal
from agent_hub.auth.register import AttestationCredential
from agent_hub.crypto.encoding import canonical, format_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.http.context import HubContext
from agent_hub.me import recovery_code
from agent_hub.me.recovery_code import RecoveryAssertion
from agent_hub.notifications.rules import publish_rows

KIND = "add_approval_passkey"
PURPOSE = "approval"
USER_NAME = "agent.dfx.swiss deploy approval"
USER_HANDLE_BYTES = 16
PER_USER = 20
"""The most active approval passkeys of one user; a further registration is `413 quota_exceeded`."""
PAGE_MAX = 100
"""The most keys of one page of the listing, both kinds together, and its default."""
CREDENTIAL_MAX = 1023
"""The longest credential ID in bytes (the CHECK of both tables)."""
CURSOR_MAX = 2048
"""The longest text taken as a cursor: one of the longest credential ID is about 1900 characters."""
SIGN_IN, DEDICATED = "sign_in", "dedicated"
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_LISTED = {
    SIGN_IN: (
        "SELECT credential_id, public_key, created_at, last_used_at FROM hub.passkey WHERE user_id = %(user)s"
        " AND removed_at IS NULL AND credential_id <> %(first)s"
        " AND last_used_at <= %(at)s AND (last_used_at < %(at)s OR credential_id > %(id)s)"
        " ORDER BY last_used_at DESC, credential_id LIMIT %(rows)s"
    ),
    DEDICATED: (
        "SELECT credential_id, public_key, created_at, created_at FROM hub.approval_passkey WHERE user_id = %(user)s"
        " AND retired_at IS NULL AND credential_id <> %(first)s"
        " AND created_at >= %(at)s AND (created_at > %(at)s OR credential_id > %(id)s)"
        " ORDER BY created_at, credential_id LIMIT %(rows)s"
    ),
}
"""The rows of one kind after a place, in the order of the list. The first condition on the time is a range of the index
(`passkey_user_used`, `approval_passkey_user`), so a later page begins at its place and reads no row before it."""
_FIRST = {
    SIGN_IN: (
        "SELECT credential_id, public_key, created_at FROM hub.passkey"
        " WHERE credential_id = %s AND user_id = %s AND removed_at IS NULL"
    ),
    DEDICATED: (
        "SELECT credential_id, public_key, created_at FROM hub.approval_passkey"
        " WHERE credential_id = %s AND user_id = %s AND retired_at IS NULL"
    ),
}
type Position = tuple[str, datetime, bytes]
"""A place in the order of the listing: the kind, the time that orders it and the credential ID; the page after it."""
_START: dict[str, Position] = {
    SIGN_IN: (SIGN_IN, datetime(2200, 1, 1, tzinfo=UTC), b""),
    DEDICATED: (DEDICATED, _EPOCH, b""),
}
"""The place before the first key of each kind (2200: its microseconds are still an integer of canonical JSON)."""


class ApprovalBegin(Strict):
    """`{assertion}`: a fresh assertion of an active sign-in passkey of the caller (KOR-01). An agent with full access
    sends `{own_key: true}` and gets the challenge of its own proof (`auth.approval_agent`)."""

    assertion: RecoveryAssertion | None = None
    own_key: Literal[True] | None = None

    @model_validator(mode="after")
    def _one_way(self) -> ApprovalBegin:
        if (self.assertion is None) == (self.own_key is None):
            raise ValueError("assertion")
        return self


class ApprovalFinish(Strict):
    """`{ceremony_id, credential}` of an `add_approval_passkey` ceremony, or `{proof_id, signature}` of an agent with
    full access: the signature of its own key over the challenge of `begin` (`auth.approval_agent`)."""

    ceremony_id: Uuid7 | None = None
    credential: AttestationCredential | None = None
    proof_id: Uuid7 | None = None
    signature: B64u64 | None = None

    @model_validator(mode="after")
    def _one_way(self) -> ApprovalFinish:
        passkey = (self.ceremony_id is not None, self.credential is not None)
        own = (self.proof_id is not None, self.signature is not None)
        if passkey not in ((True, True), (False, False)) or own != (not passkey[0], not passkey[0]):
            raise ValueError("ceremony_id")
        return self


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


def encode_cursor(position: Position) -> str:
    """The opaque list cursor of a place (its time in microseconds since the epoch)."""
    kind, at, credential_id = position
    micros = (at - _EPOCH) // timedelta(microseconds=1)
    return b64url_encode(canonical({"at": micros, "id": b64url_encode(credential_id), "kind": kind}))


def decode_cursor(text: str) -> Position:
    """The place of a cursor; anything `encode_cursor` does not write is `400 request_invalid` at `/after`."""
    try:
        raw = b64url_decode(text) if len(text) <= CURSOR_MAX else None
        data = None if raw is None else json.loads(raw)
        if not isinstance(data, dict) or set(data) != {"at", "id", "kind"} or data["kind"] not in (SIGN_IN, DEDICATED):
            raise ValueError("not a cursor")
        micros, credential_id = data["at"], b64url_decode(data["id"]) if isinstance(data["id"], str) else None
        if type(micros) is not int or credential_id is None or len(credential_id) > CREDENTIAL_MAX:
            raise ValueError("not a cursor")
        position = (data["kind"], _EPOCH + timedelta(microseconds=micros), credential_id)
        if encode_cursor(position) != text:
            raise ValueError("not a cursor")
    except (CryptoError, ValueError, OverflowError, RecursionError):
        raise HubError("request_invalid", detail={"pointers": ["/after"]}) from None
    return position


def decode_agent_keys(text: str | None) -> bool:
    """Whether the query asks for the approval keys of the person's agents: absent or `true`; anything else is `400
    request_invalid` at `/agent_keys`."""
    if text not in (None, "true"):
        raise HubError("request_invalid", detail={"pointers": ["/agent_keys"]})
    return text is not None


def decode_agent_acts(text: str | None) -> bool:
    """Whether the query asks for what the person's agents made for production: absent or `true`; anything else is
    `400 request_invalid` at `/agent_acts`."""
    if text not in (None, "true"):
        raise HubError("request_invalid", detail={"pointers": ["/agent_acts"]})
    return text is not None


def decode_first(text: str) -> bytes:
    """The credential ID of `first`; what is none is `400 request_invalid` at `/first`."""
    credential_id = b64url_decode(text)
    if not credential_id or len(credential_id) > CREDENTIAL_MAX or b64url_encode(credential_id) != text:
        raise HubError("request_invalid", detail={"pointers": ["/first"]})
    return credential_id


def _named(connection: psycopg.Connection[Any], user_id: uuid.UUID, first: bytes) -> tuple[str, Any] | None:
    """The key `first` with its kind while it is an active usable key of the caller."""
    for kind, query in _FIRST.items():
        row = connection.execute(query, (first, user_id)).fetchone()
        if row is not None:
            return (kind, row) if approval_keys.usable(bytes(row[1])) else None
    return None


def listing(
    context: HubContext,
    principal: Principal,
    *,
    limit: int = PAGE_MAX,
    after: Position | None = None,
    first: bytes | None = None,
    agent_keys: bool = False,
    agent_acts: bool = False,
) -> dict[str, Any]:
    """`GET /v1/me/approval-passkeys` (module docstring). Each read takes one row more than the page has room for, which
    says whether a further page follows. `agent_keys` (the query `agent_keys=true`): the first page also names the
    approval keys of the person's active agents; `agent_acts` (the query `agent_acts=true`): the first page also names
    what those agents made with their own keys (`approval_agent.acted`), a later page names it empty; an agent that asks
    for it is active with full access (`require_active_full`), any other agent is `403 forbidden`. Without them the
    answer has the fields a client of ADR-849 knows."""
    user_id = _user(principal)
    place = after or _START[SIGN_IN]
    reads = (SIGN_IN, DEDICATED) if place[0] == SIGN_IN else (DEDICATED,)
    with transaction(context.pool) as connection:
        if agent_acts and principal.kind == "agent":
            # what the agents made is shown to the person and to their agent with full access, to no other agent
            require_active_full(connection, principal)
        named = None if first is None else _named(connection, user_id, first)
        front = [named] if named is not None and after is None else []
        room = limit - len(front)
        found: list[tuple[str, Any]] = []
        for read in reads:
            if len(found) <= room:
                _, at, credential_id = place if read == place[0] else _START[read]
                values = {"user": user_id, "first": first if named is not None else b"", "at": at, "id": credential_id}
                rows = connection.execute(_LISTED[read], values | {"rows": room + 1 - len(found)}).fetchall()
                found += [(read, row) for row in rows]
        # the keys of the person's active agents stand on the first page, beside its limit: one per agent
        of_agents = (
            approval_agent.listed(connection, user_id, production.KEYS_MOST) if agent_keys and after is None else []
        )
        # what those agents made stands on the first page as well, in three bounded reads
        made: dict[str, Any] | None = None
        if agent_acts:
            made = approval_agent.acted(connection, user_id) if after is None else approval_agent.nothing()
    kept, more = found[:room], len(found) > room
    if kept:
        place = (kept[-1][0], kept[-1][1][3], bytes(kept[-1][1][0]))
    usable = [(read, row) for read, row in kept if approval_keys.usable(bytes(row[1]))]
    signs_in = [sum(read == SIGN_IN for read, _ in keys) for keys in (kept, usable)]
    page = [*front, *usable]
    return {
        "rp_id": context.config.public.rp_id,
        "approval_passkeys": [_key(row) for read, row in page if read == DEDICATED],
        "sign_in_passkeys": [_key(row) for read, row in page if read == SIGN_IN],
        "sign_in_unusable": signs_in[0] - signs_in[1],
        **({"agent_keys": of_agents} if agent_keys else {}),
        **({} if made is None else {"agent_acts": made}),
        "next_after": encode_cursor(place) if more else None,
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
    savepoint is rolled back and the consumption alone is committed.

    An agent with full access has no authenticator and gives no assertion: it gets the challenge of its own proof
    (`approval_agent.begin`, ADR-5312). A request with an assertion is judged by the assertion, whoever sends it."""
    user_id = _user(principal)
    now = context.clock()
    if body.own_key:
        if principal.kind != "agent":  # the own key is the agent's signing key: a browser session has none
            raise HubError("request_invalid", detail={"pointers": ["/own_key"]})
        with transaction(context.pool) as connection:
            return approval_agent.begin(connection, principal, now)
    if body.assertion is None:
        raise HubError("request_invalid", detail={"pointers": ["/assertion"]})
    proof_id, owned = body.assertion.ceremony_id, recovery_code.owned_by(user_id)
    with consumed(context.pool, proof_id, (recovery_code.ROTATE,), now, owned, user_id=user_id) as consumption:
        connection = consumption.connection
        proven_by = recovery_code.verify_assertion(
            connection, context, user_id=user_id, assertion=body.assertion, ceremony=consumption.ceremony, now=now
        )
        # only the approval passkeys: excluding a sign-in passkey would refuse the authenticator that holds it
        exclude = _approval_ids(connection, user_id)
        if len(exclude) >= PER_USER:  # said before the person makes a passkey that `finish` would refuse
            raise HubError("quota_exceeded")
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
    refused registration still consumes the ceremony (one attempt per challenge) and stores nothing else.

    An agent with full access registers its own key on its signed proof (`approval_agent.finish`, ADR-5312); the
    person is told after the commit."""
    user_id = _user(principal)
    now = context.clock()
    if body.proof_id is not None and body.signature is not None:
        if principal.kind != "agent":  # a proof is the agent's own signature: a browser session has none
            raise HubError("request_invalid", detail={"pointers": ["/proof_id"]})
        with transaction(context.pool) as connection:
            answer, notices = approval_agent.finish(
                connection, principal, uuid.UUID(body.proof_id), body.signature, now
            )
        publish_rows(notices, context.pool)
        return answer
    if body.ceremony_id is None or body.credential is None:
        raise HubError("request_invalid", detail={"pointers": ["/ceremony_id"]})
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
    """`DELETE /v1/me/approval-passkeys/{credential_id}`: sets `retired_at`, deletes nothing (E-66). The credential ID
    of the approval key of an agent (`agents.production.key_id`) retires that key in the agent's row. An agent with full
    access takes the step like its person (`agents.production.taken`), and the person is told after the commit."""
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
        _bound, notices = production.taken(connection, principal, production.KEY_REMOVE, reference, now)
        if row is None and production.retire_key(connection, user_id, credential_id, now) is None:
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
    publish_rows(notices, context.pool)
    return {}
