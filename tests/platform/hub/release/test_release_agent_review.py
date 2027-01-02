"""U-HUB-release (ADR-5312 section 9, ADR-1821 section 7): the GitHub approval of a release that the person's agent with
full access approved, from end to end in the hub. The agent hands the request of the review in with its approval,
signed by itself; the central executor's question names the agent and the generation its approval is stored with, and
is answered for a write only while that approval counts.

**Approve, then revoke before the merge, and nothing happens**: the approval ends in the transaction of the revocation,
the executor's question is refused, so no review is written, and the merge executor refuses the ordered merge.

Nobody but the agent's person's own agent with full access gains anything: a request another agent or the person signed
in the agent's place is refused with the whole approval."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

from agent_hub.release import approvals, gate, review
from tests.platform.hub.agents import production_support as own
from tests.platform.hub.agents.support import TestAgent
from tests.platform.hub.conftest import SignedClient
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.release.support import path
from tests.platform.hub.release.test_release_agent_approval import _agent, _challenge, _merges, _prepared, _refusal
from tests.platform.hub.release.test_release_review import KIND, Release

Answer = tuple[int, dict[str, Any]]
WRITE: Answer = (200, {"state": "write", "reason": None, "approved": [], "no_access": []})
UNAPPROVED: Answer = (200, {"state": "ended", "reason": review.UNAPPROVED, "approved": [], "no_access": []})


def _sealed(release: Release, agent: TestAgent, signed_by: TestAgent | None = None) -> Any:
    """The request of the review as the agent seals it for the central executor: its header names the agent as the
    sender, and the agent signs it (`signed_by`: another signer than the named sender)."""
    sender = SimpleNamespace(id=str(agent.agent_id), identity=(signed_by or agent).identity)
    return release.sealer.request(cast(Actor, sender), release.device, KIND)


def _body(release: Release) -> dict[str, Any]:
    return {
        "target": str(release.target.target),
        "seq": release.seq,
        "text": release.text,
        "proposal_sig": release.signed,
    }


def _ordered(checkpoints: Checkpoints) -> tuple[Release, TestAgent, SignedClient, Any, str]:
    """A release the agent of the writer approved with its own key and ordered, with the review it signed: the
    release, the agent, its client, the request of the review and the fingerprint of the agent's key."""
    assert gate.REQUIRED == 1
    release = Release(checkpoints)
    agent, client = _agent(checkpoints, release.writer.id)
    armored, fingerprint = _prepared(agent, client, release.target, release.text)
    body = _body(release)
    proof = own.proof_of(agent.identity, _challenge(checkpoints, client, body))
    envelope = _sealed(release, agent)
    sent = {**body, "signature": armored, "agent_proof": proof, "review": envelope}
    status, answer = error(client.post(path(checkpoints), json=sent))
    assert (status, answer["state"]) == (200, "ordered"), answer
    assert answer["github_approval"] == {"state": "waiting", "reason": None, "at": None}
    gate.relying(release.hub.config)
    return release, agent, client, envelope, fingerprint


def test_the_agents_approval_orders_the_review_it_signed_itself(checkpoints: Checkpoints) -> None:
    release, agent, _client, envelope, _fingerprint = _ordered(checkpoints)
    ident = envelope["header"]["id"]
    # one request, of the person, for the central executor, signed by the agent
    assert release.requests() == [(ident, KIND, "pending", release.writer.id, release.device.id)]
    assert release.desk.rows("SELECT person_id::text FROM hub.release_review") == [(release.writer.id,)]
    assert release.ask(envelope) == WRITE
    # the answer names the agent and the generation its approval is stored with
    [(stored,)] = release.desk.rows("SELECT agent_gen FROM hub.release_approval")
    assert release.named == {"id": str(agent.agent_id), "gen": stored}
    assert _refusal(checkpoints) is None


def test_the_review_and_the_merge_end_with_the_revocation_of_the_agent(checkpoints: Checkpoints) -> None:
    """Approve, then revoke before the merge: no review is written and no merge happens."""
    release, agent, _client, envelope, _fingerprint = _ordered(checkpoints)
    assert _refusal(checkpoints) is None
    own.revoke(release.hub, release.writer.id, agent.agent_id)
    # the approval ended in the transaction of the revocation
    with release.hub.pool.connection() as connection:
        [(release_id,)] = connection.execute("SELECT id FROM hub.release_request").fetchall()
        assert approvals.counting(connection, [release_id]) == {release_id: 0}
    # the executor's question before its write is refused: it writes nothing
    status, _answer = release.ask(envelope)
    assert status == 404
    assert release.desk.rows("SELECT writes, written_at FROM hub.release_review") == [(0, None)]
    # and the merge executor refuses the ordered merge
    assert _refusal(checkpoints) == "release_unapproved"
    assert [row[4] for row in _merges(checkpoints)] == ["queued"]


def test_no_review_is_written_once_the_agents_approval_counts_no_longer(checkpoints: Checkpoints) -> None:
    release, agent, _client, envelope, fingerprint = _ordered(checkpoints)
    own.unlist_key(fingerprint)  # the operator removed the line of the agent's key
    assert release.ask(envelope) == UNAPPROVED
    assert release.named is None
    own.list_key(fingerprint)
    assert release.ask(envelope) == WRITE
    # the agent's key is its approval key no more
    release.desk.execute("UPDATE hub.agent SET approval_key_retired_at = now() WHERE id = %s", agent.agent_id)
    assert release.ask(envelope) == UNAPPROVED
    assert release.desk.rows("SELECT writes FROM hub.release_review") == [(1,)]


def test_a_review_somebody_else_signed_refuses_the_whole_approval(checkpoints: Checkpoints) -> None:
    """The request of the review is the agent's own: one the person, another agent of the person or an agent of
    another user signed, or one that names another sender than its signer, stores nothing."""
    release = Release(checkpoints)
    agent, client = _agent(checkpoints, release.writer.id)
    other, _ = _agent(checkpoints, release.writer.id)
    foreign, _ = _agent(checkpoints, checkpoints.scene.stranger.id)
    armored, _fingerprint = _prepared(agent, client, release.target, release.text)
    body = _body(release)
    cases = [
        release.sealed(),  # the person's own
        _sealed(release, other),
        _sealed(release, foreign),
        _sealed(release, agent, signed_by=other),
    ]
    for envelope in cases:
        proof = own.proof_of(agent.identity, _challenge(checkpoints, client, body))
        sent = {**body, "signature": armored, "agent_proof": proof, "review": envelope}
        status, _answer = error(client.post(path(checkpoints), json=sent))
        assert status in (400, 401, 403), status
        assert release.requests() == []
        assert release.desk.rows("SELECT count(*) FROM hub.release_approval") == [(0,)]
        assert _merges(checkpoints) == []
