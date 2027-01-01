"""What an agent with full access registers or approves for production (ADR-5312, group B of ADR-4749).

A person registers an approval key and a deploy device, signs a deploy and approves a release. Their own agent with full
access takes each of these steps through the same route, with a proof of its own key (ADR-4880), and three things hold
for all of them:

- **One check inside the step.** `taken` runs in the transaction of the step, after the step locked its own rows. It
  asks `agents.fullaccess.require_active_full`, which takes the audit lock and then holds the agent's row until the
  commit (the one order of the locks, ADR-4880 section 2): a revocation comes before the step, which is then refused, or
  after it. It writes the audit row `agent.proof` with `proof: agent_key`, the person as the actor and the agent beside
  them, and returns the notification `agent_act`, which the caller publishes after its commit. For a browser session it
  does nothing.
- **Bound to the agent.** The row of what the agent made stores the agent's ID and generation (`Bound`).
- **Ends with the agent.** A bound row counts only while its agent is active with that generation. Every reader asks for
  the agent's row in its own statement (`alive`), so the revocation of the agent ends all of it in its own transaction,
  on every way an agent is revoked, with no second statement and no further lock. `ended` counts what a revocation ends,
  for its audit row and its notification.

The approval key of an agent is its own signing key, marked in its own row (`register_key`, `own_key`); its public form
is an `ssh-ed25519` line (`key_line`), its fingerprint the one of that line, and its credential ID the SHA-256 of its key
blob (`key_id`).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents.fullaccess import FullAgent, lock_audit, require_active_full
from agent_hub.agents.notify import agent_act
from agent_hub.agents.proof import AUDIT, DETAIL
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.auth.keys import Principal
from agent_hub.deploy import sshsig
from agent_hub.errors import HubError
from agent_hub.notifications.rules import Notification

Connection = psycopg.Connection[Any]
TARGET_KIND = "agent_step"
TARGET_LENGTH = 128
"""The longest target an audit row names (`agent_hub.audit.chain`)."""
KEY_ADD = "approval_key_add"
KEY_REMOVE = "approval_key_remove"
TARGET_ADD = "deploy_target_add"
TARGET_TAKE = "deploy_target_take_over"
SIGN = "deploy_sign"
APPROVE = "release_approve"
ACTS = frozenset({KEY_ADD, KEY_REMOVE, TARGET_ADD, TARGET_TAKE, SIGN, APPROVE})
"""The acts of this group, as the audit rows and the notifications name them."""
KEY_NOT_OWN = {"reason": "key_not_own"}
"""The detail of the refusal of a signature entry whose fingerprint is not the one of the agent's own approval key."""


@dataclass(frozen=True)
class Bound:
    """The agent a row is bound to: its ID and generation, as the row stores them."""

    agent_id: UUID
    gen: int | None
    user_id: UUID
    sig_pub: bytes

    @property
    def fingerprint(self) -> str:
        """The fingerprint of the agent's key as an approval key."""
        return fingerprint(self.sig_pub)


def alive(agent: str, gen: str) -> str:
    """The SQL condition that a row bound to the agent in the column `agent` (generation in `gen`) still counts: it is
    bound to no agent, or that agent is active with that generation. Both are column names of this code, never a value.
    One probe of the primary key of `hub.agent`."""
    return (
        f"({agent} IS NULL OR EXISTS (SELECT 1 FROM hub.agent live WHERE live.id = {agent}"
        f" AND live.state = 'active' AND live.gen IS NOT DISTINCT FROM {gen}))"
    )


def key_line(sig_pub: bytes) -> str:
    """The agent's approval key as the `ssh-ed25519` line an operator lists."""
    return sshsig.ed25519_key_line(sig_pub)


def fingerprint(sig_pub: bytes) -> str:
    """The fingerprint of the agent's approval key: `SHA256:` of its OpenSSH key blob."""
    return sshsig.fingerprint(sshsig.ed25519_key_blob(sig_pub))


def key_id(sig_pub: bytes) -> bytes:
    """The credential ID of the agent's approval key: the SHA-256 of its OpenSSH key blob, 32 bytes."""
    return hashlib.sha256(sshsig.ed25519_key_blob(sig_pub)).digest()


def _bound(connection: Connection, agent: FullAgent) -> Bound:
    row = connection.execute("SELECT gen FROM hub.agent WHERE id = %s", (agent.agent_id,)).fetchone()
    gen = None if row is None else row[0]
    return Bound(agent_id=agent.agent_id, gen=gen, user_id=agent.user_id, sig_pub=agent.sig_pub)


def bound_of(connection: Connection, agent: FullAgent) -> Bound:
    """The binding of an agent the caller already holds (`require_active_full`, `agents.proof`)."""
    return _bound(connection, agent)


def taken(
    connection: Connection, principal: Principal, act: str, target: object, now: datetime, *, told: bool = False
) -> tuple[Bound | None, list[Notification]]:
    """The caller `principal` takes the step `act` on `target` in this transaction (module docstring): `401
    key_revoked` for an agent revoked since the request came in, `403 forbidden` for one without full access. The
    binding of what the step makes (None for a browser session) and the notifications to publish after the commit;
    `told` for a step whose proof (`agents.proof.act_on`) already tells the person."""
    if principal.kind != "agent":
        return None, []
    if act not in ACTS:
        raise ValueError("unknown act")
    agent = require_active_full(connection, principal)
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=agent.user_id,
            action=AUDIT,
            result="ok",
            target_kind=TARGET_KIND,
            target_id=str(target)[:TARGET_LENGTH],
            detail={**DETAIL, "agent": str(agent.agent_id), "act": act, "step": "acted"},
            agent_id=agent.agent_id,
        ),
    )
    notices = [] if told else agent_act(connection, agent.user_id, agent.agent_id, act, str(target), now)
    return _bound(connection, agent), notices


_OWN_KEY = (
    "SELECT a.sig_pub, a.gen FROM hub.agent a WHERE a.id = %s AND a.user_id = %s AND a.state = 'active'"
    " AND a.approval_key_at IS NOT NULL AND a.approval_key_retired_at IS NULL"
)


def own_key(connection: Connection, agent_id: UUID, person: UUID) -> bytes | None:
    """The active approval key of the active agent `agent_id` of `person`, None without one."""
    row = connection.execute(_OWN_KEY, (agent_id, person)).fetchone()
    return None if row is None else bytes(row[0])


def own_bound(connection: Connection, agent_id: UUID, person: UUID) -> Bound | None:
    """The active agent `agent_id` of `person` with its active approval key, as a row of it is bound; None without
    one. A plain read: the step that stores a row of it asks again once it holds the agent's row."""
    row = connection.execute(_OWN_KEY, (agent_id, person)).fetchone()
    return None if row is None else Bound(agent_id=agent_id, gen=row[1], user_id=person, sig_pub=bytes(row[0]))


def require_own(connection: Connection, bound: Bound, named: object) -> None:
    """The fingerprint `named` is the one of the agent's own active approval key, else `403 forbidden` with
    `key_not_own`: an agent stores no signature entry in the name of another key."""
    key = own_key(connection, bound.agent_id, bound.user_id)
    if key is None or fingerprint(key) != named:
        raise HubError("forbidden", detail=dict(KEY_NOT_OWN))


def register_key(connection: Connection, bound: Bound, proof_id: UUID, now: datetime) -> None:
    """Mark the agent's own key as its approval key, registered on the proof `proof_id`; the caller holds the agent's
    row (`agents.proof.act_on`)."""
    connection.execute(
        "UPDATE hub.agent SET approval_key_at = %s, approval_key_proof = %s, approval_key_retired_at = NULL"
        " WHERE id = %s AND user_id = %s",
        (now, proof_id, bound.agent_id, bound.user_id),
    )


KEYS_MOST = 100
"""The most approval keys of agents one person is read (`keys_of`): as many as a page of approval keys holds."""


def retire_key(connection: Connection, person: UUID, credential_id: bytes, now: datetime) -> UUID | None:
    """Retire the approval key with the credential ID `credential_id` (`key_id`) of an active agent of `person`; the
    agent, None for an unknown one. The audit lock comes before the agent's row (`agents.fullaccess`, **Locks**)."""
    lock_audit(connection)
    for agent_id, sig_pub, _at in keys_of(connection, person, KEYS_MOST):
        if key_id(sig_pub) == credential_id:
            done = connection.execute(
                "UPDATE hub.agent SET approval_key_retired_at = %s WHERE id = %s AND user_id = %s"
                " AND state = 'active' AND approval_key_at IS NOT NULL AND approval_key_retired_at IS NULL"
                " RETURNING id",
                (now, agent_id, person),
            ).fetchone()
            return None if done is None else agent_id
    return None


_KEYS = (
    "SELECT a.id, a.sig_pub, a.approval_key_at FROM hub.agent a WHERE a.user_id = %s AND a.state = 'active'"
    " AND a.approval_key_at IS NOT NULL AND a.approval_key_retired_at IS NULL ORDER BY a.approval_key_at, a.id LIMIT %s"
)


def keys_of(connection: Connection, person: UUID, limit: int) -> list[tuple[UUID, bytes, datetime]]:
    """The active approval keys of the active agents of `person`, oldest first, at most `limit`."""
    return [(row[0], bytes(row[1]), row[2]) for row in connection.execute(_KEYS, (person, limit)).fetchall()]


_ENDED = (
    "SELECT (SELECT count(*) FROM (SELECT 1 FROM hub.deploy_target t WHERE t.made_by_agent = %(agent)s"
    " AND t.taken_over_at IS NULL AND t.retired_at IS NULL LIMIT %(most)s) targets),"
    " (SELECT count(*) FROM (SELECT 1 FROM hub.release_approval p JOIN hub.release_request q ON q.id = p.release_id"
    " LEFT JOIN hub.merge_request m ON m.id = q.merge_request_id"
    " WHERE p.agent_id = %(agent)s AND q.state <> 'void' AND m.state IS DISTINCT FROM 'merged' LIMIT %(most)s)"
    " approvals)"
)
ENDED_MOST = 100
"""The most rows of each kind `ended` counts; one more says that there are more."""


def ended(connection: Connection, agent_id: UUID) -> dict[str, int]:
    """How many deploy devices and how many release approvals without a merge end with the agent `agent_id`, each up to
    `ENDED_MOST`: the partial indexes `deploy_target_made_by_agent` and `release_approval_agent`."""
    row = connection.execute(_ENDED, {"agent": agent_id, "most": ENDED_MOST}).fetchone()
    return {"deploy_targets": int(row[0]) if row else 0, "release_approvals": int(row[1]) if row else 0}
