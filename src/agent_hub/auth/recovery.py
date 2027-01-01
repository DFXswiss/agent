"""Recovery with the recovery code (03-api.md section 4.1, 04-crypto.md section 5.5).

1. `POST /v1/recovery/begin {recovery_id}` (anonymous): the hub finds the active user whose `user_identity.recovery_id`
   it is (`404 not_found` otherwise) and answers `{user_id, bundle_ct, challenge}` - the recovery slot of the identity
   bundle and a fresh 32-byte challenge. The challenge is stored as a `recovery` ceremony that carries the challenge
   also as `hub_value` (the mark of a proof ceremony; 300 s like every ceremony). Rate limits: 5 begins per hour and
   source (an IPv4 address or an IPv6 /64 network, `http.pipeline.limit_source`; every attempt counts, also unknown
   IDs; per hub process, like the limits of
   `agent_hub.http.limits`) and 20 per day and recovery ID (counted from the proof ceremonies of the user in the
   database, which ceremonies keep for one day); beyond, `429 rate_limited` with `Retry-After`. Audit
   `auth.recovery {step: "begin"}`.
2. `POST /v1/recovery/finish {user_id, challenge, proof}` (anonymous): the proof ceremony of that user and challenge
   (unused, not expired; `400 ceremony_invalid` otherwise) gets one attempt: the proof
   `Ed25519_identity(P || "recovery-proof\\0" || user_id || "\\0" || challenge)` must verify with the registered
   identity (`agent_hub.crypto.recovery.verify_proof`). Afterwards the challenge of the proof ceremony is replaced by
   random bytes, so it can never be presented again; a valid proof stores the registration ceremony below in the same
   commit, so the request waits for one flush of the write-ahead log (ADR-1191 section 4). A wrong proof is
   `401 signature_invalid` (audited
   `auth.recovery {step: "finish"}`, result `denied`). A valid proof opens the registration of a new passkey: a
   `recovery` ceremony without `hub_value` and the creation options (excluding the user's active passkeys), finished by
   `POST /v1/passkeys/register/finish` (`agent_hub.auth.register`, audited there as `auth.recovery {step: "finish"}`).

An account without an active passkey (an account of an agent alone, rule E-27, KOR-62) recovers without WebAuthn:
`recovery/finish` then carries `agent` - a new agent with the identity and label it sealed itself, the proof method
(`method`, today only `agent-signature-v1`) and the agent key's signature `agent_sig` - and `proof` is the identity's
signature over `crypto.agent.recover_text` (challenge, user, the new agent and its keys) instead of the recovery
proof; `agent_sig` covers the same text. A valid proof makes the new agent the user's active main orchestrator in the
same transaction (`agents.store.install`, the previous one revoked), marks the proof ceremony used, audits
`auth.recovery {step: finish}` and `agent.register {agent, method}`, notifies the user (`recovery_finished`, target
the new agent) and answers `{user_id, agent_id}`. The agent then replaces the recovery code with its signed request
(`PUT /v1/me/bundles/recovery`).

An account with an active passkey recovers to a new agent in the same form (ADR-5003): whoever proves the identity
there could register a passkey and be the person, so an agent is less than what the same proof already gives. Nothing of
the person is touched: the new agent comes beside the others (no agent revoked), and every passkey and the recovery
code stay. The agent converts itself to an identity of its own before its first command (ADR-082 section 5).

The used registration ceremony is what then allows the browser session signed in with the passkey it registered to
replace the recovery slot with a new recovery code once (`PUT /v1/me/bundles/recovery {bundle_ct, new_recovery_id}`,
`agent_hub.me.routes`); other sessions of the user need a passkey assertion. Proof ceremonies are never marked used, so
a refused proof never allows that replacement.
"""

from __future__ import annotations

import math
import secrets
import threading
import uuid
from collections import OrderedDict, deque
from datetime import datetime, timedelta
from typing import Annotated, Any, cast

from pydantic import StringConstraints

from agent_core.signing import b64url_encode
from agent_hub.agents import store as agents
from agent_hub.agents.accounts import Method, NewAgent, audit_register, installed
from agent_hub.agents.keys import key_id_of
from agent_hub.agents.notify import recovery_notice
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.auth.ceremonies import (
    CEREMONY_SECONDS,
    CHALLENGE_BYTES,
    Ceremony,
    creation_options,
    insert_ceremony,
    new_id,
)
from agent_hub.auth.fields import B64u16Id, B64u32, B64u64, Strict, decode
from agent_hub.crypto import agent as agent_format
from agent_hub.crypto.errors import CryptoError
from agent_hub.crypto.recovery import verify_proof
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.http.context import HubContext
from agent_hub.notifications.rules import publish_rows
from agent_hub.stream.publish import close_keys

PER_SOURCE = 5
SOURCE_WINDOW_SECONDS = 3600.0
PER_RECOVERY_ID = 20
RECOVERY_ID_WINDOW_SECONDS = 24 * 3600
MAX_SOURCES = 100_000

Uuid = Annotated[
    str, StringConstraints(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
]


class RecoveryBegin(Strict):
    recovery_id: B64u16Id


class RecoveryAgent(NewAgent):
    """The new main orchestrator of a recovery without a passkey (KOR-62)."""

    method: Method
    agent_sig: B64u64


class RecoveryFinish(Strict):
    user_id: Uuid
    challenge: B64u32
    proof: B64u64
    agent: RecoveryAgent | None = None


class SourceLimit:
    """At most `limit` begins per `window` seconds and source (`http.pipeline.limit_source`; sliding window, per hub
    process; the least recently used sources are dropped beyond `max_sources`)."""

    def __init__(
        self, limit: int = PER_SOURCE, window: float = SOURCE_WINDOW_SECONDS, max_sources: int = MAX_SOURCES
    ) -> None:
        self.limit = limit
        self.window = window
        self.max_sources = max_sources
        self._lock = threading.Lock()
        self._seen: OrderedDict[str, deque[float]] = OrderedDict()

    def hit(self, source: str, now: datetime) -> int | None:
        """Count one attempt; None when allowed, else the `Retry-After` seconds."""
        moment = now.timestamp()
        with self._lock:
            times = self._seen.pop(source, None) or deque()
            while times and times[0] <= moment - self.window:
                times.popleft()
            self._seen[source] = times
            while len(self._seen) > self.max_sources:
                self._seen.popitem(last=False)
            if len(times) >= self.limit:
                return max(1, math.ceil(times[0] + self.window - moment))
            times.append(moment)
            return None


def _limited(seconds: int) -> HubError:
    return HubError("rate_limited", headers={"Retry-After": str(seconds)})


def begin(context: HubContext, body: RecoveryBegin, source: str, limit: SourceLimit) -> dict[str, Any]:
    """`POST /v1/recovery/begin`."""
    now = context.clock()
    retry = limit.hit(source, now)
    if retry is not None:
        raise _limited(retry)
    challenge = secrets.token_bytes(CHALLENGE_BYTES)
    with transaction(context.pool) as connection:
        found = connection.execute(
            "SELECT i.user_id, b.ct FROM hub.user_identity i JOIN hub.principal p ON p.id = i.user_id"
            " AND p.disabled_at IS NULL JOIN hub.identity_bundle b ON b.user_id = i.user_id AND b.slot = 'recovery'"
            " WHERE i.recovery_id = %s FOR UPDATE OF i",
            (body.recovery_id,),
        ).fetchone()
        if found is None:
            raise HubError("not_found")
        user_id, bundle = cast(uuid.UUID, found[0]), bytes(found[1])
        since = now - timedelta(seconds=RECOVERY_ID_WINDOW_SECONDS)
        count, oldest = cast(
            tuple[int, datetime | None],
            connection.execute(
                "SELECT count(*), min(created_at) FROM hub.ceremony WHERE kind = 'recovery' AND user_id = %s"
                " AND hub_value IS NOT NULL AND created_at > %s",
                (user_id, since),
            ).fetchone(),
        )
        if count >= PER_RECOVERY_ID:
            waited = (cast(datetime, oldest) - since).total_seconds()
            raise _limited(max(1, math.ceil(waited)))
        connection.execute(
            "INSERT INTO hub.ceremony (id, kind, challenge, user_id, hub_value, created_at, expires_at)"
            " VALUES (%s, 'recovery', %s, %s, %s, %s, %s)",
            (new_id(now), challenge, user_id, challenge, now, now + timedelta(seconds=CEREMONY_SECONDS)),
        )
        _audit(connection, user_id, "begin", "ok", now)
    return {"user_id": str(user_id), "bundle_ct": b64url_encode(bundle), "challenge": b64url_encode(challenge)}


def _audit(connection: Any, user_id: uuid.UUID, step: str, result: str, now: datetime) -> None:
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="anonymous",
            action="auth.recovery",
            result=result,
            target_kind="user",
            target_id=str(user_id),
            detail={"step": step},
        ),
    )


def _agent_proof_valid(body: RecoveryFinish, agent: agents.Installed, sig_pub: bytes, challenge: bytes) -> bool:
    """The identity's `proof` and the agent's `agent_sig` over the recover text (module docstring)."""
    request = cast(RecoveryAgent, body.agent)
    text = agent_format.recover_text(
        agent_id=str(agent.agent_id),
        agent_kem=agent.kem_pub,
        agent_sig=agent.sig_pub,
        challenge=challenge,
        method=request.method,
        user_id=body.user_id,
    )
    try:
        agent_format.verify_text(sig_pub, body.proof, text)
        agent_format.verify_text(agent.sig_pub, request.agent_sig, text)
    except CryptoError:
        return False
    return True


def finish(context: HubContext, body: RecoveryFinish) -> dict[str, Any]:
    """`POST /v1/recovery/finish`."""
    now = context.clock()
    user_id = uuid.UUID(body.user_id)
    challenge = decode(body.challenge)
    agent = None if body.agent is None else installed(body.agent, "/agent")
    replaced: tuple[uuid.UUID, ...] = ()
    notices: list[Any] = []
    with transaction(context.pool) as connection:
        found = connection.execute(
            "SELECT c.id, i.sig_pub FROM hub.ceremony c JOIN hub.user_identity i ON i.user_id = c.user_id"
            " JOIN hub.principal p ON p.id = c.user_id AND p.disabled_at IS NULL"
            " WHERE c.kind = 'recovery' AND c.user_id = %s AND c.challenge = %s AND c.hub_value IS NOT NULL"
            " AND c.used_at IS NULL AND c.expires_at > %s FOR UPDATE OF c",
            (user_id, challenge, now),
        ).fetchone()
        if found is None:
            raise HubError("ceremony_invalid")
        ceremony_id, sig_pub = found
        if agent is None:
            try:
                verify_proof(bytes(sig_pub), body.user_id, challenge, body.proof)
                valid = True
            except CryptoError:
                valid = False
        else:
            valid = _agent_proof_valid(body, agent, bytes(sig_pub), challenge)
        connection.execute(
            "UPDATE hub.ceremony SET challenge = %s WHERE id = %s", (secrets.token_bytes(CHALLENGE_BYTES), ceremony_id)
        )
        if not valid:
            _audit(connection, user_id, "finish", "denied", now)
        elif agent is not None:
            connection.execute("UPDATE hub.ceremony SET used_at = %s WHERE id = %s", (now, ceremony_id))
            agents.lock_user(connection, user_id)
            alone = not agents.has_passkey(connection, user_id)  # the person's other agents stay (module docstring)
            replaced = agents.install(connection, user_id, agent, now, replace=alone)
            _audit(connection, user_id, "finish", "ok", now)
            audit_register(connection, user_id, agent.agent_id, now, {"method": cast(RecoveryAgent, body.agent).method})
            notices = recovery_notice(connection, user_id, now, str(agent.agent_id))
        exclude = [
            bytes(row[0])
            for row in connection.execute(
                "SELECT credential_id FROM hub.passkey WHERE user_id = %s AND removed_at IS NULL"
                " ORDER BY created_at, credential_id",
                (user_id,),
            )
        ]
        ceremony: Ceremony | None = None
        if valid and agent is None:  # stored with the rotated challenge, in one commit (ADR-1191 section 4)
            ceremony = insert_ceremony(connection, kind="recovery", now=now, user_id=user_id)
    if not valid:
        raise HubError("signature_invalid")
    if agent is not None:
        publish_rows(notices, context.pool)
        close_keys(user_id, [key_id_of(old) for old in replaced])
        return {"user_id": body.user_id, "agent_id": str(agent.agent_id)}
    ceremony = cast(Ceremony, ceremony)
    return {
        "ceremony_id": str(ceremony.id),
        "options": creation_options(context.config, user_id, ceremony.challenge, exclude),
    }
