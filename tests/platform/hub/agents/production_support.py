"""Test support of the steps on the approval of production that an agent with full access takes (ADR-5312).

The agent makes no gesture: `proof_of` signs the statement of a challenge of the hub with the agent's own key
(`agent_hub.agents.proof`), `register` makes that key the agent's approval key through the routes of the approval
passkeys, `ssh_signed` signs a text as the SSHSIG a device verifies with its list of keys, and `list_key` is the
operator who lists the key on the receiving device (the trust in memory)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_hub.agents import revocation
from agent_hub.crypto import agent as agent_format
from agent_hub.crypto.encoding import b64u_decode
from agent_hub.deploy import sshsig
from agent_hub.release import trust
from tests.platform.hub.conftest import HubHarness, SignedClient

KEYS = "/v1/me/approval-passkeys"
PROOF = "agent.proof"
ACTED = (
    "SELECT actor_kind, actor_id::text, agent_id::text, detail FROM hub.audit WHERE action = 'agent.proof'"
    " AND detail->>'act' = %s AND detail->>'step' = 'acted' ORDER BY seq"
)
"""The audit rows of the acts of agents on one kind of step."""
TOLD = "SELECT count(*) FROM hub.notification WHERE recipient_id = %s AND ref LIKE %s"
"""How often a person was told of an act of one of their agents (a reference `agent_act:<agent>:<act>:<target>`)."""


def own_key(identity: Any) -> Ed25519PrivateKey:
    """The agent's own signing key."""
    key = identity.sig
    assert isinstance(key, Ed25519PrivateKey)
    return key


def statement(said: dict[str, Any], **changes: str) -> bytes:
    """The statement of the challenge `said` as the agent signs it, with `changes` to it."""
    named = {**said, **changes}
    return agent_format.act_text(
        act=named["act"],
        agent_id=named["agent"],
        challenge=b64u_decode(named["challenge"]),
        content=b64u_decode(named["content"]),
        expires=named["expires"],
        person=named["person"],
        target=named["target"],
    )


def proof_of(identity: Any, said: dict[str, Any], **changes: str) -> dict[str, str]:
    """`{proof_id, signature}` of the agent's key over the challenge `said`."""
    signature = agent_format.sign_text(own_key(identity), statement(said, **changes))
    return {"proof_id": said["proof_id"], "signature": signature}


def register(client: SignedClient, identity: Any) -> str:
    """The agent's own key registered as its approval key; its credential ID."""
    begun = client.post(f"{KEYS}/register/begin", json={"own_key": True})
    assert begun.status_code == 200, begun.text
    done = client.post(f"{KEYS}/register/finish", json=proof_of(identity, begun.json()["proof"]))
    assert done.status_code == 200, done.text
    return str(done.json()["credential_id"])


def ssh_signed(identity: Any, message: str) -> tuple[str, str]:
    """The armored SSHSIG of the agent's own key over `message` in `dfx-deploy-prd`, and the key's fingerprint."""
    armored = sshsig.sign_ed25519(own_key(identity), message.encode("ascii"), sshsig.NS_PRD)
    return armored, sshsig.key_fingerprint_of(armored)


def list_key(fingerprint: str) -> None:
    """An operator lists the agent's key on the receiving device: the trust in memory names it."""
    found = trust.current()
    assert found is not None
    trust.install(replace(found, agent_fingerprints=found.agent_fingerprints | {fingerprint}))


def unlist_key(fingerprint: str) -> None:
    """The operator removes the line of the agent's key."""
    found = trust.current()
    assert found is not None
    trust.install(replace(found, agent_fingerprints=found.agent_fingerprints - {fingerprint}))


def revoke(hub: HubHarness, person: object, agent: object) -> None:
    """The person revokes the agent, as the route of the account does."""
    assert revocation.revoke_agents(hub.app.state.hub, UUID(str(person)), UUID(str(agent))) == [UUID(str(agent))]
