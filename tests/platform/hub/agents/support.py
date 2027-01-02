"""Test support of the agent area (11-agent-access.md, ADR-056): agents written to the database and their clients.

`agent_client(hub, ...)` stores an agent row in the requested state for a (new) user and returns a client signing
with the agent's key under `agent.<32 hex>`, resolved by the real resolver of `agent_hub.agents.keys`.
`AgentKeys` creates pairings through the API (proof of possession) for the life-cycle tests.
"""

from __future__ import annotations

import secrets
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest

from agent_hub import features
from agent_hub.agents.keys import key_id_of
from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK
from agent_hub.auth.keys import KeyContext, Principal
from agent_hub.crypto import agent as agent_format
from agent_hub.crypto.encoding import b64u_encode
from agent_hub.crypto.keys import Identity
from agent_hub.db.pool import transaction
from agent_hub.features import Switches
from agent_hub.http import pipeline
from tests.platform.hub.conftest import HubHarness, SignedClient, SigningKey, uuid7
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.seeding import storing

STEP_CONFIRMATION_OFF = pytest.mark.parametrize(
    "switches",
    [Switches(features.LOCAL, frozenset(features.FEATURES) - {features.STEP_CONFIRMATION})],
    ids=["step-confirmation-off"],
)
"""Every feature on but `step_confirmation` (ADR-1750 gap G1): for the tests of a step of the person as an agent takes
it without the person's confirmation, the built behaviour while the switch is off; with the switch on,
`hub/stepconfirm/test_step_confirmation.py` holds the confirmation of these steps."""


@dataclass
class TestAgent:
    """An agent's keys and IDs."""

    __test__ = False

    identity: Identity
    agent_id: uuid.UUID
    user_id: uuid.UUID | None

    @property
    def key_id(self) -> str:
        return key_id_of(self.agent_id)

    def signing_key(self) -> SigningKey:
        principal = Principal(
            kind="agent",
            key_id=self.key_id,
            principal_id=self.user_id,
            actor_kind="user",
            attributes={"agent_id": self.agent_id},
        )
        return SigningKey(key_id=self.key_id, sign=self.identity.sig.sign, principal=principal)

    def client(self, hub: HubHarness) -> SignedClient:
        return hub.client(self.signing_key())

    def pairing_body(self) -> dict[str, Any]:
        return {
            "pairing_id": str(self.agent_id),
            "pub": self.identity.public(),
            "pop": agent_format.sign_pop(self.identity, str(self.agent_id)),
        }


def new_agent(hub: HubHarness) -> TestAgent:
    return TestAgent(identity=agent_format.new_agent(), agent_id=uuid7(hub.clock()), user_id=None)


def ensure_user(hub: HubHarness, user_id: uuid.UUID) -> None:
    with storing(hub.pool) as connection:
        connection.execute(
            "INSERT INTO hub.principal (id, kind, created_at) VALUES (%s, 'user', %s) ON CONFLICT DO NOTHING",
            (user_id, hub.clock()),
        )


def stored_agent(
    hub: HubHarness,
    user_id: uuid.UUID | None = None,
    *,
    state: str = "active",
    claim: bytes | None = None,
    expires_in: timedelta = timedelta(minutes=10),
) -> TestAgent:
    """An agent row in `state` (`open`, `confirmed`, `active`, `revoked`) of a (new) user."""
    agent = new_agent(hub)
    now = hub.clock()
    user = None if state == "open" else (user_id or uuid7(now))
    if user is not None:
        ensure_user(hub, user)
    agent.user_id = user
    claim_hash = agent_format.claim_hash(claim or secrets.token_bytes(32))
    sealed = secrets.token_bytes(140) if state in ("confirmed", "active") else None
    with storing(hub.pool) as connection:
        connection.execute(
            "INSERT INTO hub.agent (id, user_id, kem_pub, sig_pub, state, bundle_ct, label_ct, claim_hash, created_at,"
            " expires_at, confirmed_at, claimed_at, revoked_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                agent.agent_id,
                user,
                agent.identity.kem_public(),
                agent.identity.sig_public(),
                state,
                sealed,
                None if state == "open" else secrets.token_bytes(80),
                None if state == "open" else claim_hash,
                now - timedelta(seconds=1),
                now + expires_in,
                None if state == "open" else now,
                now if state == "active" else None,
                now if state == "revoked" else None,
            ),
        )
    return agent


def agent_client(hub: HubHarness, user_id: uuid.UUID | None = None, *, state: str = "active") -> SignedClient:
    """A client of an agent in `state` (default `active`) of a (new) user."""
    return stored_agent(hub, user_id, state=state).client(hub)


def revoke_after_gate(monkeypatch: pytest.MonkeyPatch) -> list[uuid.UUID]:
    """Every agent is revoked between its admission and its act: the gate resolved and verified the request while the
    agent was active, and the row is revoked before the handler opens its transaction. The agents revoked so."""
    revoked: list[uuid.UUID] = []

    def touch(context: KeyContext, agent_id: uuid.UUID) -> None:
        revoked.append(agent_id)
        with storing(context.pool) as connection:
            connection.execute(
                "UPDATE hub.agent SET state = 'revoked', revoked_at = %s, bundle_ct = NULL,"
                " user_ct = NULL WHERE id = %s",
                (context.clock(), agent_id),
            )

    monkeypatch.setattr(pipeline, "touch", touch)
    return revoked


def b64(raw: bytes) -> str:
    return b64u_encode(raw)


# --- confirmation (the browser's part of 11-agent-access.md section 5.1) ----------------------------------------------


@dataclass
class Handover:
    """What the confirming browser computes: the handover secret `r`, the claim and the body of `POST /v1/me/agents`."""

    secret: bytes
    claim: bytes
    body: dict[str, Any]

    @property
    def claim_body(self) -> dict[str, str]:
        return {"claim": b64u_encode(self.claim)}


def handover(
    agent: TestAgent,
    user_id: uuid.UUID | str,
    identity: Identity,
    secret: bytes | None = None,
    *,
    gen: int = 1,
    old: bool = False,
    access: str | None = None,
    cert: str | None = None,
    batches: list[dict[str, Any]] | None = None,
    cred_wraps: list[dict[str, Any]] | None = None,
) -> Handover:
    """The browser's confirmation: the label sealed to the user and the claim hash, and - in the new form (ADR-082
    section 2) - the user's certificate of generation `gen`, the user's anchor sealed to the agent under `r`, the log
    `batches` and `cred_wraps` (none: a user without organizations); `cert` gives a certificate another agent signed
    (ADR-5003); `old`: the old form with the user's identity
    sealed to the agent."""
    r = secret or secrets.token_bytes(32)
    agent_text, user_text = str(agent.agent_id), str(user_id)
    claim = agent_format.claim(r, agent_text, user_text)
    body: dict[str, Any] = {
        "pairing_id": agent_text,
        "label_ct": agent_format.seal_label(
            identity.kem_public(), agent_text, user_text, {"host": "Büro-Mac", "name": "Claude Code"}
        ),
        "claim_hash": b64u_encode(agent_format.claim_hash(claim)),
    }
    if old:
        body["bundle_ct"] = agent_format.seal_identity(agent.identity.kem_public(), r, agent_text, user_text, identity)
    else:
        cert = cert or certificate(agent, user_text, identity, gen, access=access)
        body.update(
            gen=gen,
            cert=cert,
            user_ct=agent_format.seal_user(
                agent.identity.kem_public(), r, agent_text, user_text, user_pub=identity.public(), cert=cert
            ),
            batches=batches or [],
            cred_wraps=cred_wraps or [],
        )
    return Handover(secret=r, claim=claim, body=body)


def certificate(
    agent: TestAgent,
    user_id: uuid.UUID | str,
    identity: Identity,
    gen: int,
    version: int = agent_format.CERT_VERSION,
    *,
    access: str | None = None,
) -> str:
    """The user's delegation certificate of the agent (ADR-082 section 9.1; ADR-432: `v: 2` unless `version`; with
    `access` the form that names it, ADR-4880)."""
    pub = agent.identity.public()
    form = version if access is None else agent_format.CERT_VERSION_ACCESS
    return agent_format.sign_cert(
        identity.sig, str(agent.agent_id), pub, str(user_id), gen, version=form, access=access
    )


def user_with_identity(hub: HubHarness) -> tuple[uuid.UUID, Identity]:
    """A user with a passkey session and a registered identity."""
    user, identity = uuid7(hub.clock()), Identity.generate()
    hub.keys.session(user)
    with storing(hub.pool) as connection:
        connection.execute(
            "INSERT INTO hub.user_identity (user_id, kem_pub, sig_pub, recovery_id, created_at)"
            " VALUES (%s, %s, %s, %s, %s)",
            (user, identity.kem_public(), identity.sig_public(), b64u_encode(uuid.uuid4().bytes), hub.clock()),
        )
    return user, identity


def gesture_client(
    hub: HubHarness, user_id: uuid.UUID, pairing_id: uuid.UUID | None, *, age: float = 0.0
) -> SignedClient:
    """A browser session of `user_id` created `age` seconds ago by a login ceremony tagged with `pairing_id`."""
    key = hub.keys.session(user_id)
    with storing(hub.pool) as connection:
        connection.execute(
            "UPDATE hub.browser_session SET pairing_id = %s, created_at = %s WHERE key_id = %s",
            (pairing_id, hub.clock() - timedelta(seconds=age), key.key_id),
        )
    return hub.client(key)


def agent_row(hub: HubHarness, agent_id: uuid.UUID) -> dict[str, Any] | None:
    """The `hub.agent` row of an agent (None when there is none)."""
    with hub.pool.connection() as connection:
        cursor = connection.execute("SELECT * FROM hub.agent WHERE id = %s", (agent_id,))
        found = cursor.fetchone()
        names = [column.name for column in cursor.description or ()]
    return None if found is None else dict(zip(names, found, strict=True))


@contextmanager
def behind_the_audit_lock(hub: HubHarness, agent_id: uuid.UUID, writer: Callable[[], object]) -> Iterator[Any]:
    """`writer`, which locks or changes the agent's row, waits for the audit lock without that row (`agents.fullaccess`,
    **Locks**): a transaction that holds the lock locks the row at once. The other order would close a cycle. The
    body runs in that transaction; `writer` goes on after it and has ended when the block is left."""
    thread = threading.Thread(target=writer)
    with transaction(hub.pool) as holding:
        holding.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
        thread.start()
        until_waiting(hub.pool, what="the writer of the agent's row")
        found = holding.execute("SELECT 1 FROM hub.agent WHERE id = %s FOR SHARE NOWAIT", (agent_id,)).fetchone()
        assert found is not None
        yield holding
    thread.join(20)
    assert not thread.is_alive()


def rows(hub: HubHarness, query: str, *params: object) -> list[tuple[Any, ...]]:
    with hub.pool.connection() as connection:
        return list(connection.execute(query, params).fetchall())
