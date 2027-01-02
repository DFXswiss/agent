"""U-HUB-agents (ADR-4880): the one check of an agent with full access inside an act (`agent_hub.agents.fullaccess`),
the agent's own proof for an act (`agent_hub.agents.proof`) and what a revocation ends.

Attacks: another user, a browser session, an agent of an ordinary session, an orchestrator made from a session, an agent
whose certificate names the limits of a session, a revoked agent, a disabled account, a replayed proof, a proof for
another act, target, content or agent, one signed with another key, one signed too late, one acted on twice or after the
revocation."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.agents import fullaccess, orchestrator, proof, revocation, store
from agent_hub.agents import jobs as agent_jobs
from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK
from agent_hub.auth import jobs as auth_jobs
from agent_hub.auth.keys import Principal
from agent_hub.crypto import agent as agent_format
from agent_hub.crypto.encoding import b64u_decode, b64u_encode
from agent_hub.crypto.errors import CryptoError
from agent_hub.crypto.keys import Identity
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.notifications.rules import Notification
from tests.platform.hub.agents.support import TestAgent, agent_row, stored_agent, user_with_identity
from tests.platform.hub.auth.authenticator import FakeBrowser, seed_invite
from tests.platform.hub.conftest import HubHarness, uuid7
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.merging.support import hosted_client, session_client

ASK = proof.Ask.of("example_act", "example_target:1", b'{"exact":"content"}')
STATE = "SELECT signed_at, acted_at, voided_at FROM hub.agent_proof WHERE id = %s"


def principal_of(client: Any) -> Principal:
    key = client.key
    assert key is not None
    found: Principal = key.principal
    return found


def acting(agent: TestAgent) -> Principal:
    return agent.signing_key().principal


def rows(hub: HubHarness, query: str, *params: object) -> list[tuple[Any, ...]]:
    with hub.pool.connection() as connection:
        return list(connection.execute(query, params).fetchall())


def checked(hub: HubHarness, principal: Principal) -> fullaccess.FullAgent:
    with transaction(hub.pool) as connection:
        return fullaccess.require_active_full(connection, principal)


def refusal(hub: HubHarness, principal: Principal) -> tuple[int, str]:
    with pytest.raises(HubError) as refused:
        checked(hub, principal)
    return refused.value.status, refused.value.code


def certified(hub: HubHarness, access: str | None, *, signer: Identity | None = None) -> TestAgent:
    """An active own-identity agent of a user, with a certificate that names `access` (None: the form of ADR-432)."""
    user, identity = user_with_identity(hub)
    agent = stored_agent(hub, user)
    version = agent_format.CERT_VERSION if access is None else agent_format.CERT_VERSION_ACCESS
    cert = agent_format.sign_cert(
        (signer or identity).sig,
        str(agent.agent_id),
        agent.identity.public(),
        str(user),
        1,
        version=version,
        access=access,
    )
    with hub.pool.connection() as connection:
        connection.execute(
            "UPDATE hub.agent SET own_identity = true, gen = 1, cert = %s, user_ct = %s, bundle_ct = NULL"
            " WHERE id = %s",
            (b64u_decode(cert), bytes(64), agent.agent_id),
        )
    return agent


# --- the check --------------------------------------------------------------------------------------------------------


def test_a_local_agent_and_the_hosted_orchestrator_pass(checkpoints: Checkpoints) -> None:
    hub, user = checkpoints.outbox.hub, checkpoints.scene.writer.id
    local = stored_agent(hub, UUID(user))
    found = checked(hub, acting(local))
    assert (found.agent_id, found.user_id, found.sig_pub) == (
        local.agent_id,
        UUID(user),
        local.identity.sig_public(),
    )
    hosted = principal_of(hosted_client(checkpoints, user))
    assert checked(hub, hosted).agent_id == hosted.attributes["agent_id"]


def test_an_agent_of_a_session_never_passes(checkpoints: Checkpoints) -> None:
    """An ordinary session's agent and an orchestrator made from a session keep the limits of a session, whatever their
    request says about itself."""
    hub, user = checkpoints.outbox.hub, checkpoints.scene.writer.id
    of_session = principal_of(session_client(checkpoints, user))
    assert refusal(hub, of_session) == (403, "forbidden")
    claimed = replace(of_session, attributes={**of_session.attributes, "session_id": None, "access": "full"})
    assert refusal(hub, claimed) == (403, "forbidden")


def test_nobody_but_the_agent_of_the_person_passes(hub: HubHarness) -> None:
    agent = stored_agent(hub)
    assert agent.user_id is not None
    session = principal_of(hub.browser(agent.user_id))
    assert refusal(hub, session) == (403, "forbidden")
    other = stored_agent(hub)
    foreign = replace(acting(agent), principal_id=other.user_id)
    assert refusal(hub, foreign) == (403, "forbidden")
    unknown = replace(acting(agent), attributes={"agent_id": uuid7(hub.clock())})
    assert refusal(hub, unknown) == (403, "forbidden")
    assert refusal(hub, replace(acting(agent), attributes={})) == (403, "forbidden")
    unclaimed = stored_agent(hub, state="confirmed")
    assert refusal(hub, acting(unclaimed)) == (403, "forbidden")


def test_a_revoked_agent_and_a_disabled_account_are_refused_as_today(hub: HubHarness) -> None:
    assert refusal(hub, acting(stored_agent(hub, state="revoked"))) == (401, "key_revoked")
    agent = stored_agent(hub)
    with hub.pool.connection() as connection:
        connection.execute("UPDATE hub.principal SET disabled_at = %s WHERE id = %s", (hub.clock(), agent.user_id))
    assert refusal(hub, acting(agent)) == (401, "key_revoked")


def test_the_certificate_limits_what_the_row_says(hub: HubHarness) -> None:
    """A certificate that names the limits of a session never passes and one the person did not sign neither; one of an
    older form names no kind, so the row decides."""
    for access in ("full", None):
        agent = certified(hub, access)
        assert checked(hub, acting(agent)).agent_id == agent.agent_id
    assert refusal(hub, acting(certified(hub, "session"))) == (403, "forbidden")
    assert refusal(hub, acting(certified(hub, "full", signer=Identity.generate()))) == (403, "forbidden")


def test_a_revocation_waits_for_an_act_that_runs_and_stops_the_next(hub: HubHarness) -> None:
    agent = stored_agent(hub)
    user = agent.user_id
    assert user is not None
    order: list[str] = []

    def revoke() -> None:
        with transaction(hub.pool) as connection:
            store.revoke(connection, user, agent.agent_id, hub.clock())
        order.append("revoked")

    with transaction(hub.pool) as connection:
        fullaccess.require_active_full(connection, acting(agent))
        other = threading.Thread(target=revoke)
        other.start()
        deadline = time.monotonic() + 10
        waiting = (
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
        )
        while rows(hub, waiting) == [(0,)]:
            assert time.monotonic() < deadline, "the revocation never waited for the act"
            time.sleep(0.005)
        order.append("acted")
    other.join(10)
    assert order == ["acted", "revoked"]
    assert refusal(hub, acting(agent)) == (401, "key_revoked")


# --- the agent's own proof --------------------------------------------------------------------------------------------


def issued(hub: HubHarness, agent: TestAgent, ask: proof.Ask = ASK) -> dict[str, Any]:
    with transaction(hub.pool) as connection:
        return proof.issue(connection, acting(agent), ask, hub.clock())


def signature(signer: TestAgent, asked: dict[str, Any], **changes: str) -> str:
    """The signature of `signer` over the statement the hub's answer names, with `changes` to it."""
    said = {**asked, **changes}
    text = agent_format.act_text(
        act=said["act"],
        agent_id=said["agent"],
        challenge=b64u_decode(said["challenge"]),
        content=b64u_decode(said["content"]),
        expires=said["expires"],
        person=said["person"],
        target=said["target"],
    )
    return agent_format.sign_text(signer.identity.sig, text)


def prove(
    hub: HubHarness, agent: TestAgent, asked: dict[str, Any], signed: str | None = None, ask: proof.Ask = ASK
) -> None:
    with transaction(hub.pool) as connection:
        proof.prove(
            connection, acting(agent), UUID(asked["proof_id"]), ask, signed or signature(agent, asked), hub.clock()
        )


def act(hub: HubHarness, agent: TestAgent, asked: dict[str, Any], ask: proof.Ask = ASK) -> list[Notification]:
    assert agent.user_id is not None
    with transaction(hub.pool) as connection:
        return proof.act_on(connection, agent.agent_id, agent.user_id, UUID(asked["proof_id"]), ask, hub.clock())


def code(call: Any) -> str:
    with pytest.raises(HubError) as refused:
        call()
    return refused.value.code


def test_an_agent_proves_an_act_and_the_person_is_told(hub: HubHarness) -> None:
    agent = stored_agent(hub)
    asked = issued(hub, agent)
    assert (asked["agent"], asked["person"], asked["act"], asked["target"]) == (
        str(agent.agent_id),
        str(agent.user_id),
        ASK.act,
        ASK.target,
    )
    assert b64u_decode(asked["content"]) == ASK.content
    prove(hub, agent, asked)
    notices = act(hub, agent, asked)
    assert len(notices) == 1
    assert rows(hub, "SELECT recipient_id, kind, ref FROM hub.notification") == [
        (agent.user_id, "agent.account_change", f"agent_act:{agent.agent_id}:{ASK.act}:{ASK.target}")
    ]
    audit = rows(
        hub, "SELECT actor_kind, actor_id, agent_id, detail FROM hub.audit WHERE action = %s ORDER BY seq", proof.AUDIT
    )
    # the act of the agent for its person, never a gesture of the person
    assert [row[:3] for row in audit] == [("user", agent.user_id, agent.agent_id)] * 3
    assert [row[3] for row in audit] == [
        {"proof": "agent_key", "agent": str(agent.agent_id), "act": ASK.act, "step": step}
        for step in ("issued", "signed", "acted")
    ]
    # a target the reference of a notification cannot hold is left out: informing the person never stops the act
    path = proof.Ask.of(ASK.act, "owner/name#1", b"")
    asked = issued(hub, agent, path)
    prove(hub, agent, asked, ask=path)
    act(hub, agent, asked, path)
    assert rows(
        hub, "SELECT count(*) FROM hub.notification WHERE ref = %s", f"agent_act:{agent.agent_id}:{ASK.act}:"
    ) == [(1,)]


def test_a_proof_holds_for_exactly_what_was_asked(hub: HubHarness) -> None:
    agent = stored_agent(hub)
    asked = issued(hub, agent)
    changed = {
        "act": "another_act",
        "target": "example_target:2",
        "content": b64u_encode(bytes(32)),
        "challenge": b64u_encode(bytes(32)),
        "person": str(uuid7(hub.clock())),
        "agent": str(uuid7(hub.clock())),
        "expires": "2099-01-01T00:00:00.000Z",
    }
    for name, value in changed.items():
        wrong = signature(agent, asked, **{name: value})
        assert code(lambda wrong=wrong: prove(hub, agent, asked, wrong)) == "signature_invalid", name
    stranger = signature(stored_agent(hub), asked)
    assert code(lambda: prove(hub, agent, asked, stranger)) == "signature_invalid"
    for other in (
        proof.Ask.of("another_act", ASK.target, b'{"exact":"content"}'),
        proof.Ask.of(ASK.act, "example_target:2", b'{"exact":"content"}'),
        proof.Ask.of(ASK.act, ASK.target, b'{"exact":"changed"}'),
    ):
        assert code(lambda other=other: prove(hub, agent, asked, ask=other)) == "challenge_mismatch"
    prove(hub, agent, asked)
    for other in (
        proof.Ask.of(ASK.act, "example_target:2", b'{"exact":"content"}'),
        proof.Ask.of(ASK.act, ASK.target, b'{"exact":"changed"}'),
    ):
        assert code(lambda other=other: act(hub, agent, asked, other)) == "challenge_mismatch"


def test_a_proof_is_used_once(hub: HubHarness) -> None:
    agent = stored_agent(hub)
    asked = issued(hub, agent)
    assert code(lambda: act(hub, agent, asked)) == "challenge_mismatch"  # nothing was signed yet
    signed = signature(agent, asked)
    prove(hub, agent, asked, signed)
    assert code(lambda: prove(hub, agent, asked, signed)) == "challenge_mismatch"
    act(hub, agent, asked)
    assert code(lambda: act(hub, agent, asked)) == "challenge_mismatch"
    assert code(lambda: prove(hub, agent, asked, signed)) == "challenge_mismatch"
    # the signature of one challenge proves nothing for the next one of the same act
    again = issued(hub, agent)
    assert code(lambda: prove(hub, agent, again, signed)) == "signature_invalid"


def test_another_agent_takes_no_proof_over(hub: HubHarness) -> None:
    """Neither an agent of another person nor another agent of the same person uses a challenge or a proven act."""
    agent = stored_agent(hub)
    asked = issued(hub, agent)
    prove(hub, agent, asked)
    for other in (stored_agent(hub), stored_agent(hub, agent.user_id)):
        assert code(lambda other=other: prove(hub, other, asked)) == "not_found"
        assert code(lambda other=other: act(hub, other, asked)) == "not_found"


def test_a_challenge_and_a_proof_end(hub: HubHarness) -> None:
    agent = stored_agent(hub)
    late = issued(hub, agent)
    hub.clock.advance(proof.TTL.total_seconds())
    assert code(lambda: prove(hub, agent, late)) == "challenge_mismatch"
    first, second = issued(hub, agent), issued(hub, agent)
    assert code(lambda: prove(hub, agent, first)) == "challenge_mismatch"  # replaced by the second
    prove(hub, agent, second)
    hub.clock.advance((proof.VALID - timedelta(seconds=1)).total_seconds())
    waiting = issued(hub, agent)  # a new challenge leaves the proven act alone
    assert rows(hub, STATE, UUID(second["proof_id"]))[0][2] is None
    act(hub, agent, second)
    prove(hub, agent, waiting)
    hub.clock.advance(proof.VALID.total_seconds())
    assert code(lambda: act(hub, agent, waiting)) == "challenge_mismatch"


def test_an_ask_out_of_form_is_refused() -> None:
    for name, target in (("Example", "t"), ("", "t"), ("a" * 65, "t"), ("a", ""), ("a", "a b"), ("a", "t" * 257)):
        assert code(lambda name=name, target=target: proof.Ask.of(name, target, b"")) == "request_invalid"
    org = uuid7()
    for name in ("", "a b", "t" * 220):
        assert code(lambda name=name: proof.Ask.in_org("a", org, name, b"")) == "request_invalid"


def test_the_proof_of_an_act_in_an_organization_holds_in_that_organization_alone(hub: HubHarness) -> None:
    """The statement has no field for the organization: a caller asks with `Ask.in_org`, which puts it into the target,
    so what the agent signs names the organization and proves nothing in another one."""
    agent = stored_agent(hub)
    here, there = uuid7(hub.clock()), uuid7(hub.clock())
    content = b'{"exact":"content"}'
    ask, other = (proof.Ask.in_org("example_act", org, "example_target:1", content) for org in (here, there))
    assert ask.target == f"{here}/example_target:1" == agent_format.act_target(str(here), "example_target:1")
    asked = issued(hub, agent, ask)
    assert asked["target"] == ask.target
    elsewhere = signature(agent, asked, target=other.target)
    assert code(lambda: prove(hub, agent, asked, elsewhere, ask)) == "signature_invalid"
    assert code(lambda: prove(hub, agent, asked, ask=other)) == "challenge_mismatch"
    signed = signature(agent, asked)
    prove(hub, agent, asked, signed, ask)
    assert code(lambda: act(hub, agent, asked, other)) == "challenge_mismatch"
    # whoever verifies it builds the statement from its own organization: the same signature says nothing of another

    def statement(org: UUID) -> bytes:
        return agent_format.act_text(
            act=asked["act"],
            agent_id=asked["agent"],
            challenge=b64u_decode(asked["challenge"]),
            content=b64u_decode(asked["content"]),
            expires=asked["expires"],
            person=asked["person"],
            target=agent_format.act_target(str(org), "example_target:1"),
        )

    agent_format.verify_text(agent.identity.sig_public(), signed, statement(here))
    with pytest.raises(CryptoError):
        agent_format.verify_text(agent.identity.sig_public(), signed, statement(there))
    act(hub, agent, asked, ask)


@pytest.mark.parametrize("proven", [False, True], ids=["challenge", "proven act"])
def test_the_revocation_voids_what_is_open_in_its_own_transaction(hub: HubHarness, proven: bool) -> None:
    agent = stored_agent(hub)
    user = agent.user_id
    assert user is not None
    other = stored_agent(hub, user)
    done, kept = issued(hub, agent), issued(hub, other)
    prove(hub, agent, done)
    act(hub, agent, done)
    asked = issued(hub, agent)
    if proven:
        prove(hub, agent, asked)
    with transaction(hub.pool) as connection:
        store.revoke(connection, user, agent.agent_id, hub.clock())
        voided = connection.execute(STATE, (UUID(asked["proof_id"]),)).fetchone()
        assert voided is not None
        assert voided[1:] == (None, hub.clock())
    assert code(lambda: prove(hub, agent, asked)) == "key_revoked"
    assert code(lambda: act(hub, agent, asked)) == "key_revoked"
    # what happened stays what it was, and another agent of the person keeps its own
    assert rows(hub, STATE, UUID(done["proof_id"]))[0][2] is None
    prove(hub, other, kept)


def test_every_way_an_agent_is_revoked_voids_its_proofs(hub: HubHarness) -> None:
    agent = stored_agent(hub)
    assert agent.user_id is not None
    asked = issued(hub, agent)
    assert hub.browser(agent.user_id).delete("/v1/me/agents").json() == {"revoked": 1}
    assert rows(hub, STATE, UUID(asked["proof_id"])) == [(None, None, hub.clock())]


def test_the_revocation_of_many_agents_at_once_voids_the_proofs_of_each(hub: HubHarness) -> None:
    """`store.revoke_locked` revokes the agents of several persons with one statement (ADR-1191); what each of them left
    open ends with it, and an agent that is not among them keeps its own."""
    first, second, other = (stored_agent(hub) for _ in range(3))
    asked = [issued(hub, agent) for agent in (first, second, other)]
    prove(hub, second, asked[1])
    pairs = [(agent.user_id, agent.agent_id) for agent in (first, second) if agent.user_id is not None]
    with transaction(hub.pool) as connection:
        store.revoke_locked(connection, pairs, hub.clock(), reason="session_ended")
    ended = [rows(hub, STATE, UUID(each["proof_id"]))[0][2] for each in asked]
    assert ended == [hub.clock(), hub.clock(), None]
    assert code(lambda: act(hub, second, asked[1])) == "key_revoked"
    prove(hub, other, asked[2])


def test_the_end_of_a_devices_certification_voids_the_proofs_of_its_orchestrator(checkpoints: Checkpoints) -> None:
    """`orchestrator.revoke_unfit` revokes without `store.revoke`: the hosted orchestrator has full access, so what it
    left open ends there as well."""
    hub, user = checkpoints.outbox.hub, checkpoints.scene.writer.id
    hosted = principal_of(hosted_client(checkpoints, user))
    agent_id = hosted.attributes["agent_id"]
    with transaction(hub.pool) as connection:
        asked = proof.issue(connection, hosted, ASK, hub.clock())
    ((device,),) = rows(
        hub, "SELECT s.device_id FROM hub.session s JOIN hub.agent a ON a.session_id = s.id WHERE a.id = %s", agent_id
    )
    with transaction(hub.pool) as connection:
        revoked = orchestrator.revoke_unfit(connection, hub.clock(), decertified=[device])
    assert revoked == [(UUID(user), agent_id)]
    assert rows(hub, STATE, UUID(asked["proof_id"])) == [(None, None, hub.clock())]


def ends_behind_the_audit_lock(hub: HubHarness, agent_id: UUID, end: Callable[[], object]) -> None:
    """`end` waits for the audit lock without the agent's row (`agents.fullaccess`, **Locks**): an act that holds the
    lock reads the row at once. The other order would close a cycle."""
    thread = threading.Thread(target=end)
    with transaction(hub.pool) as holding:
        holding.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
        thread.start()
        until_waiting(hub.pool, what="the end of the agent")
        found = holding.execute("SELECT state FROM hub.agent WHERE id = %s FOR SHARE NOWAIT", (agent_id,)).fetchone()
        assert found is not None
        assert found[0] in ("confirmed", "active")
    thread.join(20)
    row = agent_row(hub, agent_id)
    assert row is None or row["state"] == "revoked"


def test_the_end_of_a_certification_takes_the_audit_lock_before_the_agent(checkpoints: Checkpoints) -> None:
    hub = checkpoints.outbox.hub
    agent_id = principal_of(hosted_client(checkpoints, checkpoints.scene.writer.id)).attributes["agent_id"]
    ((device,),) = rows(
        hub, "SELECT s.device_id FROM hub.session s JOIN hub.agent a ON a.session_id = s.id WHERE a.id = %s", agent_id
    )

    def end() -> None:
        with transaction(hub.pool) as connection:
            orchestrator.revoke_unfit(connection, hub.clock(), decertified=[device])

    ends_behind_the_audit_lock(hub, agent_id, end)


@pytest.mark.parametrize("way", ["fifth wrong claim", "missed deadline"])
def test_a_missed_claim_takes_the_audit_lock_before_the_agent(hub: HubHarness, way: str) -> None:
    agent = stored_agent(hub, state="confirmed")
    with hub.pool.connection() as connection:
        connection.execute(
            "UPDATE hub.agent SET own_identity = true, gen = 1, cert = %s, user_ct = %s, bundle_ct = NULL,"
            " claim_misses = %s WHERE id = %s",
            (bytes(64), bytes(64), store.MAX_CLAIM_MISSES - 1, agent.agent_id),
        )

    def claim() -> None:
        with transaction(hub.pool) as connection:
            store.claim(connection, agent.agent_id, bytes(32), hub.clock())

    if way == "missed deadline":
        hub.clock.advance(store.PAIRING_SECONDS)
        ends_behind_the_audit_lock(hub, agent.agent_id, lambda: agent_jobs.purge(hub.app.state.hub))
    else:
        ends_behind_the_audit_lock(hub, agent.agent_id, claim)


def test_the_release_of_a_registration_ends_its_agents_like_a_revocation(hub: HubHarness) -> None:
    """The agents of an unfinished registration are deleted, not revoked: in the same order of the locks, and what they
    left open is void."""
    agent = stored_agent(hub, UUID(FakeBrowser(hub).register(seed_invite(hub)).user_id))
    hub.clock.advance(auth_jobs.ORPHAN_SECONDS)
    asked = issued(hub, agent)
    ends_behind_the_audit_lock(hub, agent.agent_id, lambda: auth_jobs.release_orphan_registrations(hub.app.state.hub))
    assert agent_row(hub, agent.agent_id) is None
    assert rows(hub, STATE, UUID(asked["proof_id"])) == [(None, None, hub.clock())]


def test_no_agent_of_a_session_asks_for_a_challenge(checkpoints: Checkpoints) -> None:
    hub, user = checkpoints.outbox.hub, checkpoints.scene.writer.id
    of_session = principal_of(session_client(checkpoints, user))
    with pytest.raises(HubError) as refused, transaction(hub.pool) as connection:
        proof.issue(connection, of_session, ASK, hub.clock())
    assert refused.value.code == "forbidden"
    assert rows(hub, "SELECT count(*) FROM hub.agent_proof") == [(0,)]


def test_the_table_keeps_its_rows_and_holds_no_act_without_a_signature(hub: HubHarness) -> None:
    agent = stored_agent(hub)
    asked = issued(hub, agent)
    with pytest.raises(psycopg.errors.CheckViolation), hub.pool.connection() as connection:
        connection.execute("UPDATE hub.agent_proof SET acted_at = now() WHERE id = %s", (UUID(asked["proof_id"]),))
    with pytest.raises(psycopg.errors.InsufficientPrivilege), hub.pool.connection() as connection:
        connection.execute("DELETE FROM hub.agent_proof")


def test_the_agents_revoked_through_the_route_lose_their_state_once(hub: HubHarness) -> None:
    agent = stored_agent(hub)
    assert agent.user_id is not None
    context = hub.app.state.hub
    assert revocation.revoke_agents(context, agent.user_id, agent.agent_id) == [agent.agent_id]
    assert revocation.revoke_agents(context, agent.user_id, agent.agent_id) == []
    row = agent_row(hub, agent.agent_id)
    assert row is not None
    assert row["state"] == "revoked"
