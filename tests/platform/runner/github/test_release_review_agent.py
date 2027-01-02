"""U-RUN-github: what the central executor checks of a `github.release_review` that the person's agent with full
access signed (ADR-5312 section 9, ADR-4880 section 7), without a database: the agent is proven by the verified log of
the executor's own organization alone, its statement and its approval verify with the key of that log over what the
executor builds itself, and the hub's answer before a write must name exactly this agent with the stored generation.
Nobody else gains anything: another person's agent, a session's agent, an agent without a proven kind, a revoked one, a
replayed and an altered request all end `review_invalid`."""

from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_hub.release import text as hub_text
from agent_runner.credentials import acting
from agent_runner.crypto import agent as agent_format
from agent_runner.crypto.deploysig import sshsig
from agent_runner.crypto.encoding import b64u_decode, b64u_encode, format_time
from agent_runner.crypto.log import verify, wraps
from agent_runner.crypto.log.state import OrgState
from agent_runner.crypto.log.vectors import ORG, LogBuilder, access_builder, identity, pid, sig_pk
from agent_runner.github import release_review, release_text
from agent_runner.github.release_review import Ended, Proven, Verdict, approved_by_agent

Json = dict[str, Any]
NOW = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
PULL, BASE, HEAD, TREE = 2274, "1" * 40, "2" * 40, "3" * 40
CHALLENGE = b"\x07" * 32


def release(**changes: Any) -> str:
    fields = {"pull": PULL, "base": BASE, "head": HEAD, "tree": TREE, "nonce": "0" * 32}
    times = {"issued": NOW - timedelta(minutes=5), "not_after": NOW + timedelta(hours=12)}
    return hub_text.render(**{**fields, **times, **changes})


def state_of(log: LogBuilder | None = None) -> OrgState:
    return verify.verify_log((log or access_builder()).entries, sig_pk("alice")).state


def body_of(
    text: str,
    signer: str = "bot",
    *,
    org: str = ORG,
    person: str = "alice",
    act: str = release_review.ACT,
    expires: datetime = NOW + timedelta(minutes=4),
    challenge: bytes = CHALLENGE,
    **changes: Any,
) -> Json:
    """The sealed body an agent hands in with its approval: its SSHSIG over the text, its key and its signed
    statement for the release in `org`."""
    keys, message = identity(signer), text.encode("ascii")
    stated = agent_format.act_text(
        act=act,
        agent_id=pid(signer),
        challenge=challenge,
        content=hashlib.sha256(message).digest(),
        expires=format_time(expires),
        person=pid(person),
        target=agent_format.act_target(org, hub_text.request_id(text)),
    )
    proof = {
        "challenge": b64u_encode(challenge),
        "expires": format_time(expires),
        "signature": agent_format.sign_text(keys.sig, stated),
    }
    signed = {
        "text": text,
        "signature": sshsig.sign_ed25519(keys.sig, message, sshsig.NS_PRD),
        "key": keys.public()["sig"],
        "agent_proof": proof,
    }
    return {**signed, **changes}


def check(body: Json, state: OrgState | None = None, **given: Any) -> tuple[Any, Proven]:
    facts: Json = {"person": pid("alice"), "agent": pid("bot"), "now": NOW}
    facts.update({"first_use": wraps.UsedChallenges().first_use, **given})
    return approved_by_agent(body, state_of() if state is None else state, facts.pop("org", ORG), **facts)


def refused(body: Json, state: OrgState | None = None, **given: Any) -> str:
    with pytest.raises(Ended) as ended:
        check(body, state, **given)
    return ended.value.outcome


def test_the_agent_of_the_person_is_taken_on_its_own_signature_and_the_log() -> None:
    """The executor asks for nothing of the person: the log of its organization proves the agent, and the release and
    the agent's generation follow from what the agent signed."""
    text = release()
    found, proven = check(body_of(text))
    assert (found.request_id, found.head, found.pull) == (hub_text.request_id(text), HEAD, PULL)
    assert proven == Proven(pid("bot"), state_of().member(pid("bot")).gen)  # type: ignore[union-attr]


@pytest.mark.parametrize(
    ("signer", "facts"),
    [
        pytest.param("bot2", {"agent": pid("bot2")}, id="the agent of another person"),
        pytest.param("bot", {"person": pid("bob")}, id="the agent for another person than its own"),
        pytest.param("bot9", {"agent": pid("bot9")}, id="an agent with the limits of a session"),
        pytest.param("bot8", {"agent": pid("bot8")}, id="an agent taken back to the limits of a session"),
        pytest.param("bot11", {"agent": pid("bot11")}, id="an agent the log does not know"),
        pytest.param("alice", {"agent": pid("alice")}, id="the person's own key in the agent's form"),
    ],
)
def test_nobody_but_the_persons_agent_with_full_access_is_taken(signer: str, facts: Json) -> None:
    person = "bob" if facts.get("person") == pid("bob") else "alice"
    assert refused(body_of(release(), signer, person=person), **facts) == "review_invalid"


def test_an_agent_without_a_proven_kind_and_a_revoked_one_are_refused() -> None:
    """A log that names no kind of access proves none, and a revocation ends the agent in every verified log."""
    body = body_of(release())
    log = verify.verify_log(access_builder().entries, sig_pk("alice"))
    assert refused(body, log.state_at(4)) == "review_invalid"  # before alice stated the kind of `bot`
    removed = access_builder()
    removed.add("remove", "alice", subject=pid("bot"))
    assert refused(body, state_of(removed)) == "review_invalid"
    other = LogBuilder(pid("org/b"))
    other.genesis(default_wg=pid("wg/b"), agent="bot")
    other.add("remove", "alice", subject=pid("bot"))
    assert refused(body, others=(state_of(other),)) == "review_invalid"


def test_only_the_log_of_the_executors_own_organization_counts() -> None:
    """A statement for another organization does not verify, and the log of another organization proves nobody."""
    other = LogBuilder(pid("org/b"))
    other.genesis(default_wg=pid("wg/b"), agent="bot")
    other.add("agent_access", "alice", subject=pid("bot"), access="full")
    elsewhere = state_of(other)
    assert refused(body_of(release(), org=pid("org/b"))) == "review_invalid"
    assert refused(body_of(release()), elsewhere) == "review_invalid"
    assert refused(body_of(release()), elsewhere, org=pid("org/b")) == "review_invalid"
    assert check(body_of(release(), org=pid("org/b")), elsewhere, org=pid("org/b"))[1].id == pid("bot")


def test_a_replayed_statement_is_taken_once_and_only_within_the_executors_own_time() -> None:
    used, body = wraps.UsedChallenges(), body_of(release())
    assert check(body, first_use=used.first_use)[1].id == pid("bot")
    assert refused(body, first_use=used.first_use) == "review_invalid"
    assert refused(body, now=NOW + timedelta(minutes=4)) == "review_invalid"  # its end has come
    late = body_of(release(), expires=NOW + timedelta(minutes=30))
    assert refused(late) == "review_invalid"  # an end the signer wrote beyond the executor's own maximum
    assert refused(body_of(release(not_after=NOW - timedelta(seconds=1)))) == "review_invalid"


def test_a_log_the_executor_does_not_hold_is_unreachable_and_never_a_fault_of_the_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without a verified log of its organization the executor writes nothing, and the outcome names what could not be
    reached (`review_unreachable`), not the request or the agent (`review_invalid`)."""
    lines: list[str] = []

    class Book:
        def log(self, org: str) -> None:
            return None

        def acting_orgs(self) -> list[str]:
            return [ORG]

    async def org_of(context: object, person: str, slug: str) -> str:
        return ORG

    monkeypatch.setattr(acting, "org_for_release", org_of)
    monkeypatch.setattr(release_review, "book_for", lambda context: Book())
    flow = SimpleNamespace(
        body=body_of(release()),
        context=object(),
        user=pid("alice"),
        requester=pid("bot"),
        id="request",
        service=SimpleNamespace(line=lines.append),
    )
    with pytest.raises(Ended) as ended:
        asyncio.run(release_review._agent_approved(cast(Any, flow), NOW))
    assert ended.value.outcome == "review_unreachable"
    assert lines == ["release_review request_id=request log=missing"]


def _with_proof(body: Json, **changes: Any) -> Json:
    return {**body, "agent_proof": {**body["agent_proof"], **changes}}


def test_an_altered_request_does_not_verify() -> None:
    """Every part is bound: the text, the statement's act, challenge and end, the key and the approval signature."""
    text, other = release(), release(head="4" * 40)
    body = body_of(text)
    cases = {
        "another text under the same statement": {**body, "text": other},
        "the approval of another text": {**body, "signature": body_of(other)["signature"]},
        "another act": body_of(text, act="deploy_sign"),
        "another challenge than the signed one": _with_proof(body, challenge=b64u_encode(b"\x08" * 32)),
        "another end than the signed one": _with_proof(body, expires=format_time(NOW + timedelta(minutes=3))),
        "the key of another agent": {**body, "key": sig_pk("bot2")},
        "the approval signed with another key": {
            **body,
            "signature": sshsig.sign_ed25519(identity("bot2").sig, text.encode("ascii"), sshsig.NS_PRD),
        },
        "the approval in another namespace": {
            **body,
            "signature": sshsig.sign_ed25519(identity("bot").sig, text.encode("ascii"), sshsig.NS_STATUS),
        },
        "a field more": {**body, "head": HEAD},
        "no statement": {name: value for name, value in body.items() if name != "agent_proof"},
        "a statement with a field more": _with_proof(body, act="release_approve"),
        "a passkey point as the key": {**body, "key": b64u_encode(b"\x04" + b"\x01" * 64)},
    }
    for name, changed in cases.items():
        assert refused(changed) == "review_invalid", name
    assert b64u_decode(body["key"]) == b64u_decode(sig_pk("bot"))


def verdict(agent: object = None, state: str = "write", reason: str | None = None, **lists: Any) -> Verdict:
    named = hub_text.request_id(release())
    return Verdict(state, reason, lists.pop("release", named), frozenset(lists.get("approved", ())), frozenset(), agent)


def test_the_hubs_answer_must_name_exactly_the_agent_the_log_proves() -> None:
    """Before a write the hub's answer names the agent and the generation the approval is stored with; another agent,
    another generation, none at all and the answer `unapproved` end the request without a write."""
    found = release_text.parse(release())
    assert found is not None
    proven = Proven(pid("bot"), 1)
    stands = {"id": pid("bot"), "gen": 1}
    assert release_review._settled(verdict(stands), found, 101, proven, wrote=False) is False  # the write may follow
    assert release_review._settled(verdict(stands, approved=[101]), found, 101, proven, wrote=False) is True
    for named in (None, {"id": pid("bot"), "gen": 2}, {"id": pid("bot8"), "gen": 1}, {"id": pid("bot")}, "bot"):
        with pytest.raises(Ended) as ended:
            release_review._settled(verdict(named), found, 101, proven, wrote=False)
        assert ended.value.outcome == "review_invalid", named
    with pytest.raises(Ended) as ended:
        release_review._settled(verdict(None, "ended", "unapproved"), found, 101, proven, wrote=False)
    assert ended.value.outcome == "review_invalid"
    # a request the person signed stands for no agent: an answer that names one is not its own
    assert release_review._settled(verdict(None), found, 101, None, wrote=False) is False
    with pytest.raises(Ended):
        release_review._settled(verdict(stands), found, 101, None, wrote=False)
