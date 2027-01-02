"""U-HUB-release (ADR-5312 sections 3, 4 and 7): the person's agent with full access registers its own key as its
approval key and approves a release with it - an SSHSIG of that key over the release text, as every device verifies it
with its list of keys, and the proof of ADR-4880 over the same text in the place of a passkey's gesture. The approval
is bound to the agent, recorded as its act, told to the person and ends with the agent's revocation before a merge.

Nobody else gains anything: a browser session with the form of an agent, the agent of a session, the agent of another
person, another agent of the same person, a revoked agent, a key the operator does not list, an entry the agent did
not deliver itself, a proof for another text, an altered statement and a proof used before."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents import production
from agent_hub.crypto.ids import uuid7
from agent_hub.merging import requests
from agent_hub.release import approvals, gate, text
from tests.platform.hub.agents import production_support as own
from tests.platform.hub.agents.support import TestAgent, stored_agent
from tests.platform.hub.conftest import SignedClient
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.merging.support import grant, session_client
from tests.platform.hub.release.support import (
    HEAD,
    Device,
    approve,
    configure_mailbox,
    enroll,
    fingerprint_of,
    path,
    release_text,
    scene_release,
)
from tests.platform.hub.tasks.support import audit_rows

STORED = "SELECT person_id::text, agent_id::text, agent_gen, proof_id::text, fingerprint FROM hub.release_approval"
NOT_FOR_AGENTS = {"contract": False}
"""A body the contract of the route does not know: sent without the contract check of the test client."""


def _ready(checkpoints: Checkpoints) -> tuple[Any, Device, str, dict[str, Any]]:
    """The release of the scene, which the writer may approve: the writer, the device, the release text and the body
    of an approval without a key."""
    scene_release(checkpoints)
    writer = checkpoints.scene.writer
    status, made = grant(checkpoints, writer.id, base="main", release=True)
    assert status == 200, made
    _mailbox, device = configure_mailbox(checkpoints)
    release = release_text(checkpoints.outbox.hub.clock())
    return writer, device, release, _body(device, release)


def _body(device: Device, release: str) -> dict[str, Any]:
    """The device proposes `release`; the body of an approval of it without a key."""
    seq, proposal = device.propose(release)
    return {"target": str(device.target), "seq": seq, "text": release, "proposal_sig": proposal}


def _agent(checkpoints: Checkpoints, user: str) -> tuple[TestAgent, SignedClient]:
    """A local agent of `user`, paired from a computer of the user: an agent with full access."""
    hub = checkpoints.outbox.hub
    agent = stored_agent(hub, UUID(user))
    return agent, agent.client(hub)


def _delivered(device: Device, release: str, fingerprint: str, person: str, agent: object) -> None:
    """The sealed signature entry of the key `fingerprint` in the device's mailbox, stored by `agent` of `person`."""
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
        person,
        agent,
    )


def _prepared(agent: TestAgent, client: SignedClient, device: Device, release: str) -> tuple[str, str]:
    """What an agent needs before it approves: its key registered, listed by the operator, and its own signature
    entry in the device's mailbox. Its SSHSIG over the release text and its fingerprint."""
    own.register(client, agent.identity)
    armored, fingerprint = own.ssh_signed(agent.identity, release)
    own.list_key(fingerprint)
    _delivered(device, release, fingerprint, str(agent.user_id), agent.agent_id)
    return armored, fingerprint


def _challenge(checkpoints: Checkpoints, client: SignedClient, body: dict[str, Any]) -> dict[str, Any]:
    asked = client.post(path(checkpoints), json=body)
    assert asked.status_code == 200, asked.text
    return dict(asked.json()["proof"])


def _given(checkpoints: Checkpoints, client: SignedClient, body: dict[str, Any], **extra: Any) -> tuple[int, Any]:
    return error(client.post(path(checkpoints), json={**body, **extra}, extensions=NOT_FOR_AGENTS))


def _send(
    checkpoints: Checkpoints, client: SignedClient, body: dict[str, Any], signature: str, proof: dict[str, str]
) -> tuple[int, Any]:
    """The second request of an agent: its SSHSIG over the text and its proof."""
    return error(client.post(path(checkpoints), json={**body, "signature": signature, "agent_proof": proof}))


def _approved(
    checkpoints: Checkpoints, agent: TestAgent, client: SignedClient, device: Device, body: dict[str, Any]
) -> tuple[int, Any, str]:
    """The whole approval of an agent; the answer and the fingerprint of its key."""
    armored, fingerprint = _prepared(agent, client, device, body["text"])
    proof = own.proof_of(agent.identity, _challenge(checkpoints, client, body))
    status, answer = _send(checkpoints, client, body, armored, proof)
    return status, answer, fingerprint


def _merges(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    return checkpoints.outbox.desk.rows("SELECT origin, base, head_sha, actor_id::text, state FROM hub.merge_request")


def _refusal(checkpoints: Checkpoints) -> str | None:
    """The executor's check of the ordered request right before its write."""
    hub = checkpoints.outbox.hub
    gate.relying(hub.config)
    with hub.pool.connection() as connection:
        [row] = connection.execute(
            f"SELECT {requests.COLUMNS} FROM hub.merge_request WHERE origin = 'release' AND state = 'queued'"
        ).fetchall()
        return gate.check_merge(connection, row, hub.clock())


def _rows(checkpoints: Checkpoints, query: str, *params: object) -> list[tuple[Any, ...]]:
    return list(checkpoints.outbox.desk.rows(query, *params))


# --- the approval key (section 4) -------------------------------------------------------------------------------------


def test_an_agent_registers_its_own_key_as_its_approval_key(checkpoints: Checkpoints) -> None:
    writer = checkpoints.scene.writer
    agent, client = _agent(checkpoints, writer.id)
    assert agent.user_id is not None
    begun = client.post(f"{own.KEYS}/register/begin", json={"own_key": True})
    assert begun.status_code == 200, begun.text
    said = begun.json()["proof"]
    assert (said["act"], said["agent"], said["person"], said["target"]) == (
        production.KEY_ADD,
        str(agent.agent_id),
        writer.id,
        str(agent.agent_id),
    )
    # nothing is an approval key before the agent signed
    assert client.get(f"{own.KEYS}?agent_keys=true").json()["agent_keys"] == []
    done = client.post(f"{own.KEYS}/register/finish", json=own.proof_of(agent.identity, said))
    assert done.status_code == 200, done.text
    credential = done.json()["credential_id"]
    fingerprint = production.fingerprint(agent.identity.sig_public())
    listed = writer.browser.get(f"{own.KEYS}?agent_keys=true").json()["agent_keys"]
    assert [(key["agent_id"], key["credential_id"], key["fingerprint"]) for key in listed] == [
        (str(agent.agent_id), credential, fingerprint)
    ]
    assert listed[0]["key"] == production.key_line(agent.identity.sig_public())
    # without the query the answer keeps exactly the fields its clients check
    assert set(writer.browser.get(own.KEYS).json()) == {
        "rp_id",
        "approval_passkeys",
        "sign_in_passkeys",
        "sign_in_unusable",
        "next_after",
    }
    # the key stands in the agent's own row, and no passkey was made
    assert _rows(checkpoints, "SELECT count(*) FROM hub.approval_passkey") == [(0,)]
    assert _rows(checkpoints, own.ACTED, production.KEY_ADD) == [
        (
            "user",
            writer.id,
            str(agent.agent_id),
            {"proof": "agent_key", "agent": str(agent.agent_id), "act": production.KEY_ADD, "step": "acted"},
        )
    ]
    assert _rows(checkpoints, own.TOLD, writer.id, f"agent_act:{agent.agent_id}:{production.KEY_ADD}:%") == [(1,)]
    # the proof is used once
    again = client.post(f"{own.KEYS}/register/finish", json=own.proof_of(agent.identity, said))
    assert (again.status_code, again.json()["error"]) == (400, "challenge_mismatch")
    # the agent retires its key like the person; the person is told
    assert client.delete(f"{own.KEYS}/{credential}").status_code == 200
    assert writer.browser.get(f"{own.KEYS}?agent_keys=true").json()["agent_keys"] == []
    assert _rows(checkpoints, own.TOLD, writer.id, f"agent_act:{agent.agent_id}:{production.KEY_REMOVE}:%") == [(1,)]
    assert client.delete(f"{own.KEYS}/{credential}").status_code == 404


def test_the_key_of_a_revoked_agent_is_no_approval_key(checkpoints: Checkpoints) -> None:
    writer = checkpoints.scene.writer
    agent, client = _agent(checkpoints, writer.id)
    other, further = _agent(checkpoints, writer.id)
    own.register(client, agent.identity)
    kept = own.register(further, other.identity)
    own.revoke(checkpoints.outbox.hub, writer.id, agent.agent_id)
    listed = writer.browser.get(f"{own.KEYS}?agent_keys=true").json()["agent_keys"]
    assert [key["credential_id"] for key in listed] == [kept]  # the other agent of the person keeps its own


def test_the_list_of_agent_keys_has_the_same_access_rule_as_every_list_of_agents(checkpoints: Checkpoints) -> None:
    """ADR-5312 section 4, the same access rule for both lists: the person reads the keys of their agents in the
    browser, and an agent that asks for them passes only through `fullaccess.require_active_full`. The agent of a
    session is refused the query and reads the person's own keys as every agent does."""
    writer = checkpoints.scene.writer
    agent, client = _agent(checkpoints, writer.id)
    credential = own.register(client, agent.identity)
    asked = f"{own.KEYS}?agent_keys=true"
    for reader in (writer.browser, client):  # the person, and the person's agent with full access
        assert [key["credential_id"] for key in reader.get(asked).json()["agent_keys"]] == [credential]
    of_session = session_client(checkpoints, writer.id)
    refused = of_session.get(asked)
    assert (refused.status_code, refused.json()["error"]) == (403, "forbidden")
    plain = of_session.get(own.KEYS)
    assert (plain.status_code, "agent_keys" in plain.json()) == (200, False)
    # a revoked agent reads nothing any more
    own.revoke(checkpoints.outbox.hub, writer.id, agent.agent_id)
    gone = client.get(asked)
    assert (gone.status_code, gone.json()["error"]) == (401, "key_revoked")


def test_nobody_but_the_agent_registers_its_key(checkpoints: Checkpoints) -> None:
    scene = checkpoints.scene
    writer = scene.writer
    agent, client = _agent(checkpoints, writer.id)
    said = client.post(f"{own.KEYS}/register/begin", json={"own_key": True}).json()["proof"]
    signed = own.proof_of(agent.identity, said)
    # a browser session has no key of its own: the person registers a passkey
    for sent in ({"own_key": True}, signed):
        step = "begin" if "own_key" in sent else "finish"
        refused = writer.browser.post(f"{own.KEYS}/register/{step}", json=sent)
        assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")
    # the agent of a session keeps the limits of a session
    of_session = session_client(checkpoints, writer.id)
    refused = of_session.post(f"{own.KEYS}/register/begin", json={"own_key": True})
    assert (refused.status_code, refused.json()["error"]) == (403, "forbidden")
    # another agent of the person and the agent of another person use neither the challenge nor the signature
    for user in (writer.id, scene.stranger.id):
        _other, stranger = _agent(checkpoints, user)
        refused = stranger.post(f"{own.KEYS}/register/finish", json=signed)
        assert (refused.status_code, refused.json()["error"]) == (404, "not_found")
    # a statement changed in any part does not verify
    for name, value in (("target", str(uuid7())), ("person", scene.stranger.id), ("act", production.APPROVE)):
        altered = own.proof_of(agent.identity, said, **{name: value})
        refused = client.post(f"{own.KEYS}/register/finish", json=altered)
        assert (refused.status_code, refused.json()["error"]) == (401, "signature_invalid"), name
    # a revoked agent registers nothing, and its open challenge is void
    own.revoke(checkpoints.outbox.hub, writer.id, agent.agent_id)
    refused = client.post(f"{own.KEYS}/register/finish", json=signed)
    assert (refused.status_code, refused.json()["error"]) == (401, "key_revoked")
    assert _rows(checkpoints, "SELECT count(*) FROM hub.agent WHERE approval_key_at IS NOT NULL") == [(0,)]


# --- the release approval (section 7) ---------------------------------------------------------------------------------


def test_the_agent_of_the_person_approves_a_release_with_its_own_key(checkpoints: Checkpoints) -> None:
    assert gate.REQUIRED == 1
    writer, device, release, body = _ready(checkpoints)
    agent, client = _agent(checkpoints, writer.id)
    armored, fingerprint = _prepared(agent, client, device, release)
    said = _challenge(checkpoints, client, body)
    assert (said["act"], said["agent"], said["person"]) == (production.APPROVE, str(agent.agent_id), writer.id)
    assert said["target"] == f"{checkpoints.outbox.desk.org}/{text.parse(release).request_id}"
    assert _rows(checkpoints, "SELECT count(*) FROM hub.release_request") == [(0,)]  # the challenge stores no release
    sent = {**body, "signature": armored, "agent_proof": own.proof_of(agent.identity, said)}
    status, answer = error(client.post(path(checkpoints), json=sent))
    assert (status, answer["state"], answer["count"]) == (200, "ordered", 1)
    # the approval names the key of the agent, and the answer keeps the fields its clients check
    assert [(given["fingerprint"], given["person_id"]) for given in answer["approvals"]] == [(fingerprint, writer.id)]
    assert set(answer["approvals"][0]) == {"fingerprint", "person_id", "at"}
    assert (answer["merge_request"]["origin"], answer["merge_request"]["head_sha"]) == ("release", HEAD)
    assert _merges(checkpoints) == [("release", "main", HEAD, writer.id, "queued")]
    # bound to the agent, with the proof it was given on
    assert _rows(checkpoints, STORED) == [(writer.id, str(agent.agent_id), None, said["proof_id"], fingerprint)]
    # recorded as the act of the agent for its person, never as a gesture of the person
    audit = audit_rows(checkpoints.outbox.desk, approvals.AUDIT)
    assert [row[3]["event"] for row in audit] == ["approved", "ordered"]
    for row in audit:
        found = (row[3]["proof"], row[3]["agent"], row[3]["fingerprint"])
        assert found == ("agent_key", str(agent.agent_id), fingerprint)
    steps = _rows(
        checkpoints,
        "SELECT detail->>'step', actor_id::text, agent_id::text FROM hub.audit WHERE action = 'agent.proof'"
        " AND detail->>'act' = %s ORDER BY seq",
        production.APPROVE,
    )
    assert steps == [(step, writer.id, str(agent.agent_id)) for step in ("issued", "signed", "acted")]
    assert _rows(checkpoints, own.TOLD, writer.id, f"agent_act:{agent.agent_id}:{production.APPROVE}:%") == [(1,)]
    # the executor verifies the stored signature again with the agent's own key
    assert _refusal(checkpoints) is None
    # a retry after a lost reply answers the same order and writes nothing
    assert error(client.post(path(checkpoints), json=sent)) == (200, answer)
    assert len(_merges(checkpoints)) == 1
    assert len(_rows(checkpoints, STORED)) == 1


def test_the_approval_of_an_agent_ends_with_its_revocation_before_the_merge(checkpoints: Checkpoints) -> None:
    writer, device, _release, body = _ready(checkpoints)
    agent, client = _agent(checkpoints, writer.id)
    status, answer, _fingerprint = _approved(checkpoints, agent, client, device, body)
    assert (status, answer["state"]) == (200, "ordered")
    assert _refusal(checkpoints) is None
    own.revoke(checkpoints.outbox.hub, writer.id, agent.agent_id)
    assert _refusal(checkpoints) == "release_unapproved"
    hub = checkpoints.outbox.hub
    with hub.pool.connection() as connection:
        [(release_id,)] = connection.execute("SELECT id FROM hub.release_request").fetchall()
        assert approvals.counting(connection, [release_id]) == {release_id: 0}


def test_the_approval_of_an_agent_counts_only_with_the_operators_line(checkpoints: Checkpoints) -> None:
    writer, device, _release, body = _ready(checkpoints)
    agent, client = _agent(checkpoints, writer.id)
    status, answer, fingerprint = _approved(checkpoints, agent, client, device, body)
    assert (status, answer["state"]) == (200, "ordered")
    own.unlist_key(fingerprint)
    assert _refusal(checkpoints) == "release_unapproved"
    own.list_key(fingerprint)
    assert _refusal(checkpoints) is None
    # a key that is retired counts no longer either
    credential = client.get(f"{own.KEYS}?agent_keys=true").json()["agent_keys"][0]["credential_id"]
    assert client.delete(f"{own.KEYS}/{credential}").status_code == 200
    assert _refusal(checkpoints) == "release_unapproved"


@pytest.mark.parametrize(
    ("missing", "refused"),
    [
        ("key", (400, "credential_invalid", None)),
        ("line", (403, "forbidden", {"reason": "key_not_allowlisted"})),
        ("entry", (409, "conflict", {"reason": "signature_undelivered"})),
        ("own_entry", (409, "conflict", {"reason": "signature_undelivered"})),
    ],
)
def test_an_approval_of_an_agent_that_does_not_hold_orders_nothing(
    checkpoints: Checkpoints, missing: str, refused: tuple[int, str, dict[str, str] | None]
) -> None:
    writer, device, release, body = _ready(checkpoints)
    agent, client = _agent(checkpoints, writer.id)
    armored, fingerprint = own.ssh_signed(agent.identity, release)
    if missing == "key":  # its signing key is no approval key before it registered it
        status, answer = error(client.post(path(checkpoints), json=body))
        assert (status, answer["error"], answer.get("detail")) == refused
        return
    own.register(client, agent.identity)
    if missing != "line":
        own.list_key(fingerprint)
    if missing == "own_entry":  # the entry of the same key that the person stored is not the agent's
        _delivered(device, release, fingerprint, writer.id, None)
    elif missing != "entry":
        _delivered(device, release, fingerprint, writer.id, agent.agent_id)
    proof = own.proof_of(agent.identity, _challenge(checkpoints, client, body))
    status, answer = _send(checkpoints, client, body, armored, proof)
    assert (status, answer["error"], answer.get("detail")) == refused
    assert _merges(checkpoints) == []
    assert _rows(checkpoints, STORED) == []
    assert _rows(checkpoints, own.ACTED, production.APPROVE) == []


def test_a_proof_approves_exactly_the_text_it_was_asked_for(checkpoints: Checkpoints) -> None:
    writer, device, release, body = _ready(checkpoints)
    agent, client = _agent(checkpoints, writer.id)
    armored, _fingerprint = _prepared(agent, client, device, release)
    said = _challenge(checkpoints, client, body)
    proof = own.proof_of(agent.identity, said)
    # another release text of the same device: the proof of the first proves nothing for it
    other = release_text(checkpoints.outbox.hub.clock(), hours=3)
    second = _body(device, other)
    signed, fingerprint = own.ssh_signed(agent.identity, other)
    _delivered(device, other, fingerprint, writer.id, agent.agent_id)
    status, answer = _send(checkpoints, client, second, signed, proof)
    assert (status, answer["error"]) == (400, "challenge_mismatch")
    # the signature of the first text does not verify over the second, and a changed statement neither
    status, answer = _send(checkpoints, client, second, armored, proof)
    assert (status, answer["error"]) == (401, "signature_invalid")
    for name, value in (("target", f"{uuid7()}/{text.parse(release).request_id}"), ("act", production.KEY_ADD)):
        altered = own.proof_of(agent.identity, said, **{name: value})
        status, answer = _send(checkpoints, client, body, armored, altered)
        assert (status, answer["error"]) == (401, "signature_invalid"), name
    assert _merges(checkpoints) == []
    assert _rows(checkpoints, STORED) == []
    # the proof itself still holds for its own text, once
    status, answer = _send(checkpoints, client, body, armored, proof)
    assert (status, answer["state"]) == (200, "ordered")


def test_nobody_but_the_agent_of_the_person_approves_with_its_proof(checkpoints: Checkpoints) -> None:
    scene = checkpoints.scene
    writer, device, release, body = _ready(checkpoints)
    agent, client = _agent(checkpoints, writer.id)
    armored, fingerprint = _prepared(agent, client, device, release)
    proof = own.proof_of(agent.identity, _challenge(checkpoints, client, body))
    sent = {**body, "signature": armored, "agent_proof": proof}
    # a browser session of the person makes a gesture: the form of an agent is none
    status, answer = _given(checkpoints, writer.browser, sent)
    assert (status, answer["error"]) == (400, "request_invalid")
    status, answer = _given(checkpoints, writer.browser, body)
    assert (status, answer["error"]) == (400, "request_invalid")
    # the agent of a session keeps the limits of a session
    status, answer = _given(checkpoints, session_client(checkpoints, writer.id), sent)
    assert status == 403, answer
    # the agent of another person, and the agent of a member without the grant
    _far, stranger = _agent(checkpoints, scene.stranger.id)
    status, answer = _given(checkpoints, stranger, sent)
    assert status in (403, 404), answer
    _near, reader = _agent(checkpoints, scene.reader.id)
    status, answer = _given(checkpoints, reader, sent)
    assert (status, answer["error"]) == (403, "forbidden")
    # another agent of the same person, with a key of its own, its line and its entry: the proof is not its own
    second, further = _agent(checkpoints, writer.id)
    signed, _print = _prepared(second, further, device, release)
    status, answer = _given(checkpoints, further, {**body, "signature": signed, "agent_proof": proof})
    assert (status, answer["error"]) == (404, "not_found")
    # and with its own proof, the signature of the first agent's key is not its own
    mine = own.proof_of(second.identity, _challenge(checkpoints, further, body))
    status, answer = _given(checkpoints, further, {**body, "signature": armored, "agent_proof": mine})
    assert (status, answer["error"]) == (401, "signature_invalid")
    # an agent never approves in the name of a passkey of its person
    passkey = enroll(checkpoints, writer.id)
    device.deliver(release, fingerprint_of(passkey), writer.id)
    gesture = {"credential_id": passkey.credential_id, "signature": passkey.approve(release)}
    status, answer = _given(checkpoints, client, body, **gesture)
    assert (status, answer["error"]) == (400, "request_invalid")
    assert gate.agent_allowlisted(fingerprint)  # the line of the agent's key stands, and still nothing was approved
    assert _merges(checkpoints) == []
    assert _rows(checkpoints, STORED) == []
    # a revoked agent approves nothing, also with a proof it signed while it was active
    own.revoke(checkpoints.outbox.hub, writer.id, agent.agent_id)
    status, answer = _given(checkpoints, client, sent)
    assert (status, answer["error"]) == (401, "key_revoked")
    assert _rows(checkpoints, STORED) == []


def test_a_person_and_their_agent_are_one_approver(checkpoints: Checkpoints, two_keys: None) -> None:
    writer, device, release, body = _ready(checkpoints)
    admin = checkpoints.scene.admin
    assert grant(checkpoints, admin.id, base="main", release=True)[0] == 200
    passkey, second = enroll(checkpoints, writer.id), enroll(checkpoints, admin.id)
    agent, client = _agent(checkpoints, writer.id)
    status, answer, _fingerprint = _approved(checkpoints, agent, client, device, body)
    assert (status, answer["state"], answer["count"]) == (200, "open", 1)
    # the person's own approval beside their agent's adds none
    shared = {"seq": body["seq"], "proposal_sig": body["proposal_sig"]}
    status, answer = approve(checkpoints, writer, device, passkey, release, **shared)
    assert (status, answer["state"], answer["count"], len(answer["approvals"])) == (200, "open", 1, 2)
    assert _merges(checkpoints) == []
    # a second person completes the count
    status, answer = approve(checkpoints, admin, device, second, release, **shared)
    assert (status, answer["state"], answer["count"]) == (200, "ordered", 2)
