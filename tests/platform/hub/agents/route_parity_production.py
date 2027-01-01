"""The parity cases of the steps on the approval of production (ADR-5312, `agent_hub.agents.scope.PRODUCTION_STEPS`).

A person takes these steps with a passkey. The person's agent with full access takes them through the same routes with
its own key and makes no gesture: it proves the step with the proof of ADR-4880 (`signed`), and where a device verifies
an approval itself it signs the text with its own key as an SSHSIG (`ssh_signed`). What each side gets and leaves is
compared like every case; the tables a case names `apart` hold the passkey of the person on one side and nothing of it
on the other, and the audit rows of an agent's approval say `proof: agent_key`.

What the agent needs before its step - its approval key, the line an operator lists for it, the challenge of a proof -
it gets with a client that records nothing (`unrecorded`), as the person's side prepares its passkey.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_core.signing import b64url_decode
from agent_hub.crypto import agent as agent_format
from agent_hub.crypto.ids import uuid7
from agent_hub.deploy import sshsig
from agent_hub.release import gate, text, trust
from tests.platform.hub.agents.route_parity_cases import case
from tests.platform.hub.agents.route_parity_stage import Stage
from tests.platform.hub.conftest import SignedClient
from tests.platform.hub.deploy.support import Bench
from tests.platform.hub.merging.support import VERSION, grant
from tests.platform.hub.release import support as release_suite
from tests.platform.hub.release.canary_support import Release
from tests.platform.hub.stepconfirm.test_step_confirmation import Person

KEYS = "/v1/me/approval-passkeys"
BEGIN = f"POST {KEYS}/register/begin"
PASSKEY_TABLES = frozenset({"approval_passkey", "audit", "ceremony", "row_history"})
"""What the registration of a passkey leaves and the registration of an agent's own key does not: the passkey, its
ceremonies and their audit rows. The agent's key stands in the agent's own row."""


def unrecorded(stage: Stage) -> SignedClient:
    """The one who acts, with a client that records nothing: for what a side prepares."""
    return SignedClient(stage.client.base, stage.client.auth)


def own_key(stage: Stage) -> Ed25519PrivateKey:
    """The agent's own signing key, with which it signs a proof and an approval."""
    key = stage.actor.identity.sig
    assert isinstance(key, Ed25519PrivateKey)
    return key


def signed(stage: Stage, said: dict[str, Any]) -> dict[str, str]:
    """The agent's signature over the statement of the challenge `said` (`agent_hub.agents.proof.issue`)."""
    statement = agent_format.act_text(
        act=said["act"],
        agent_id=said["agent"],
        challenge=b64url_decode(said["challenge"]) or b"",
        content=b64url_decode(said["content"]) or b"",
        expires=said["expires"],
        person=said["person"],
        target=said["target"],
    )
    return {"proof_id": said["proof_id"], "signature": agent_format.sign_text(own_key(stage), statement)}


def ssh_signed(stage: Stage, message: str) -> tuple[str, str]:
    """The armored SSHSIG of the agent's own key over `message` in `dfx-deploy-prd`, and the key's fingerprint."""
    armored = sshsig.sign_ed25519(own_key(stage), message.encode("ascii"), sshsig.NS_PRD)
    return armored, sshsig.key_fingerprint_of(armored)


def registered(stage: Stage) -> str:
    """The agent's own key registered as its approval key; its credential ID."""
    client = unrecorded(stage)
    begun = client.post(f"{KEYS}/register/begin", json={})
    assert begun.status_code == 200, begun.text
    done = client.post(f"{KEYS}/register/finish", json=signed(stage, begun.json()["proof"]))
    assert done.status_code == 200, done.text
    return str(done.json()["credential_id"])


def listed(fingerprint: str) -> None:
    """An operator lists the agent's key on the receiving device: the trust in memory names it."""
    found = trust.current()
    assert found is not None
    trust.install(replace(found, agent_fingerprints=found.agent_fingerprints | {fingerprint}))


@case("writer", session_refused=True, apart=PASSKEY_TABLES, challenge=frozenset({BEGIN}))
def approval_passkey(stage: Stage) -> None:
    """An approval key added and removed: the person's new passkey, the agent's own key."""
    client = stage.actor.browser
    if stage.as_agent:
        begun = client.post(f"{KEYS}/register/begin", json={}).json()
        made = client.post(f"{KEYS}/register/finish", json=signed(stage, begun["proof"])).json()["credential_id"]
    else:
        key = Person(stage.hub, stage.person.id, stage.person.browser)
        begun = client.post(f"{KEYS}/register/begin", json={"assertion": key.assertion()}).json()
        credential = key.authenticator.create(begun["options"])
        client.post(f"{KEYS}/register/finish", json={"ceremony_id": begun["ceremony_id"], "credential": credential})
        made = credential["id"]
    client.delete(f"{KEYS}/{made}")


@case("writer", session_refused=True)
def deploy_target(stage: Stage) -> None:
    """A deploy device registered, and taken over by the one who registered it, which changes nothing."""
    response, target, _device = Bench(stage.desk).create(stage.actor)
    assert response.status_code == 200, response.text
    stage.actor.browser.post(f"/v1/deploy-targets/{target}/take-over", json={})


@case("writer", session_refused=True)
def deploy_sign(stage: Stage) -> None:
    """The signature of a proposed deploy, sealed for the device: the agent's is the one of its own approval key."""
    bench = Bench(stage.desk)
    target, device = bench.created(stage.person)
    proposal, asked = bench.proposal(target, device)
    assert bench.post_entry("proposal", device, target, proposal).status_code < 300
    approver = None
    if stage.as_agent:
        registered(stage)
        approver = own_key(stage)
    entry = bench.signature(target, device, asked, approver)
    stage.actor.browser.post(f"/v1/deploy-targets/{target}/signatures", json=entry)


def _approve_own(stage: Stage, device: release_suite.Device, release: str, seq: int, proposal: str) -> None:
    """The agent's approval of `release`: its key registered and listed, its signature entry in the device's mailbox
    first, then the proof of its own key for exactly this text."""
    registered(stage)
    armored, fingerprint = ssh_signed(stage, release)
    listed(fingerprint)
    device.seq += 1
    device.desk.execute(
        "INSERT INTO hub.deploy_entry (target_id, seq, id, org_id, wg_id, kind, request, fingerprint, by_user,"
        " by_agent, entry, received_at) VALUES (%s, %s, %s, %s, %s, 'signature', %s, %s, %s, %s, '{}', now())",
        device.target,
        device.seq,
        uuid7(),
        device.desk.org,
        device.wg,
        text.parse(release).request_id,
        fingerprint,
        stage.person.id,
        stage.actor.id,
    )
    path = release_suite.path(stage.checkpoints, None)
    body = {"target": str(device.target), "seq": seq, "text": release, "proposal_sig": proposal}
    asked = unrecorded(stage).post(path, json=body)
    assert asked.status_code == 200, asked.text
    proof = signed(stage, asked.json()["proof"])
    stage.actor.browser.post(path, json={**body, "signature": armored, "agent_proof": proof})


@case("writer", session_refused=True, apart=frozenset({"audit"}))
def release_approve(stage: Stage) -> None:
    """The approval of a release (as `Release.approved` prepares it), then its canary task, which needs it. Two keys
    have to approve and the admin's did already, so the hub knows the release on every side, and the canary waits for
    nothing but the approval of the one who acts. The audit rows of the agent's approval name its own proof."""
    suite, checkpoints, person, admin = release_suite, stage.checkpoints, stage.person, stage.scene.admin
    suite.scene_release(checkpoints)
    stage.desk.fleet.execute("UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE kind = 'org'")
    for approver in (admin, person):
        assert grant(checkpoints, approver.id, base="main", release=True)[0] == 200
    _mailbox, device = suite.configure_mailbox(checkpoints)
    release = suite.release_text(stage.hub.clock())
    seq, proposal = device.propose(release)
    first, key = (suite.enroll(checkpoints, approver.id) for approver in (admin, person))
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(gate, "REQUIRED", 2)
        status, kept = suite.approve(checkpoints, admin, device, first, release, seq=seq, proposal_sig=proposal)
        assert (status, kept["state"]) == (200, "open"), kept
        if stage.as_agent:
            _approve_own(stage, device, release, seq, proposal)
        else:
            device.deliver(release, suite.fingerprint_of(key), person.id)
            suite.approve(checkpoints, stage.actor, device, key, release, seq=seq, proposal_sig=proposal, deliver=False)
    stage.desk.fleet.execute("UPDATE hub.merge_request SET policy_version = %s", VERSION)
    canary = Release(checkpoints, text.request_id(release))
    stage.actor.browser.post("/v1/tasks", json=canary.body(stage.actor))
