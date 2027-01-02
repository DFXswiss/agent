"""U-HUB-deploy (ADR-5312 sections 3, 5 and 6): the person's agent with full access registers a deploy device and
signs a deploy with its own key; both are bound to it, recorded as its act, told to the person and end with its
revocation. The person takes a device over with an explicit step, and it then outlives the agent.

Nobody else gains anything: the agent of a session, the agent of another person, a revoked agent, and an agent that
names a key that is not its own approval key."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_hub.agents import production
from agent_hub.crypto.encoding import format_time
from tests.platform.hub.agents import production_support as own
from tests.platform.hub.agents.route_parity_stage import session_agent
from tests.platform.hub.agents.support import stored_agent
from tests.platform.hub.deploy.support import Bench, Device
from tests.platform.hub.events.support import stored_org
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.subscriptions.test_org_kas import _member_agent

BOUND = "SELECT made_by_agent::text, made_by_gen, taken_over_by::text FROM hub.deploy_target WHERE id = %s"
ENTRIES = "SELECT kind, by_user::text, by_agent::text FROM hub.deploy_entry WHERE target_id = %s ORDER BY seq"


def _agent(bench: Bench) -> Actor:
    """The writer's own agent with full access: paired from a computer of the writer, with an identity of its own."""
    return _member_agent(bench.desk, bench.desk.scene.writer)


def _further(bench: Bench, user: str, *, state: str = "active") -> Actor:
    """A further agent of `user` in `state`, paired from a computer of the user."""
    agent = stored_agent(bench.hub, UUID(user), state=state)
    return Actor(str(agent.agent_id), "agent", agent.identity, agent.client(bench.hub))


def _gen(bench: Bench, agent: Actor) -> Any:
    return bench.rows("SELECT gen FROM hub.agent WHERE id = %s", agent.id)[0][0]


def _shown(bench: Bench, target: str) -> dict[str, Any]:
    answer = bench.desk.scene.writer.browser.get(f"/v1/deploy-targets/{target}")
    assert answer.status_code == 200, answer.text
    return dict(answer.json()["target"])


def _take_over(actor: Actor, target: str, version: int = 1) -> Any:
    body = {"ask": [], "expected_version": version, "take_over": True}
    return actor.browser.put(f"/v1/deploy-targets/{target}/ask", json=body)


def _proposed(bench: Bench, target: str, device: Device) -> str:
    """A proposal of the device in its mailbox; the request text an approver signs."""
    proposal, text = bench.proposal(target, device)
    assert bench.post_entry("proposal", device, target, proposal).status_code < 300
    return text


def _sign(
    bench: Bench, actor: Actor, target: str, device: Device, text: str, *, key: Ed25519PrivateKey | None = None
) -> Any:
    """The answer to a signature entry of `actor` over `text`, signed with `key` (None: a key made for it)."""
    entry = bench.signature(target, device, text, key=key)
    return actor.browser.post(f"/v1/deploy-targets/{target}/signatures", json=entry)


def _served(bench: Bench, device: Device, target: str) -> list[int]:
    """The seqs of the entries the hub hands to the device."""
    answer = bench.entries(device, target)
    assert answer.status_code == 200, answer.text
    return [int(entry["seq"]) for entry in answer.json()["entries"]]


def test_an_agent_with_full_access_registers_a_device_that_is_bound_to_it(bench: Bench) -> None:
    writer, agent = bench.desk.scene.writer, _agent(bench)
    target, _device = bench.created(agent)
    assert bench.rows(BOUND, target) == [(agent.id, _gen(bench, agent), None)]
    # the act of the agent for its person, with its own key, never a gesture of the person
    assert bench.rows(own.ACTED, production.TARGET_ADD) == [
        (
            "user",
            writer.id,
            agent.id,
            {"proof": "agent_key", "agent": agent.id, "act": production.TARGET_ADD, "step": "acted"},
        )
    ]
    assert bench.rows(own.TOLD, writer.id, f"agent_act:{agent.id}:{production.TARGET_ADD}:%") == [(1,)]
    # the answer of a target keeps the fields its clients check
    assert _shown(bench, target)["retired_at"] is None
    # a target of the person is bound to nobody and tells nobody
    mine, _ = bench.created(writer)
    assert bench.rows(BOUND, mine) == [(None, None, None)]
    assert len(bench.rows(own.ACTED, production.TARGET_ADD)) == 1


def test_the_device_of_an_agent_ends_with_the_revocation_of_the_agent(bench: Bench) -> None:
    writer, agent = bench.desk.scene.writer, _agent(bench)
    target, device = bench.created(agent)
    kept, other = bench.created(writer)
    text = _proposed(bench, target, device)
    own.revoke(bench.hub, writer.id, agent.id)
    # it reads as retired from the moment of the revocation, takes no entry and authenticates no device
    assert _shown(bench, target)["retired_at"] == format_time(bench.hub.clock())
    assert bench.entries(device, target).status_code != 200
    refused = _sign(bench, writer, target, device, text)
    assert (refused.status_code, refused.json()["error"]) == (404, "not_found")
    ended = _take_over(writer, target)  # an ended target is registered again, never taken over
    assert (ended.status_code, ended.json()["error"]) == (404, "not_found")
    # the person's own target goes on
    assert _shown(bench, kept)["retired_at"] is None
    assert bench.entries(other, kept).status_code == 200


def test_the_person_takes_a_device_over_and_it_outlives_the_agent(bench: Bench) -> None:
    scene = bench.desk.scene
    writer, agent = scene.writer, _agent(bench)
    target, device = bench.created(agent)
    # nobody without the right to write the workgroup takes it over, and nothing happens by the way
    for other in (scene.reader, scene.stranger):
        assert _take_over(other, target).status_code in (403, 404)
    plain = writer.browser.put(f"/v1/deploy-targets/{target}/ask", json={"ask": [], "expected_version": 1})
    assert (plain.status_code, plain.json()) == (200, {"version": 2})
    assert bench.rows(BOUND, target) == [(agent.id, _gen(bench, agent), None)]
    stale = _take_over(writer, target, 1)
    assert (stale.status_code, stale.json()["error"]) == (409, "version_conflict")
    taken = _take_over(writer, target, 2)
    assert (taken.status_code, taken.json()) == (200, {"version": 3})
    assert bench.rows(BOUND, target)[0][2] == writer.id
    audit = bench.rows("SELECT detail->>'action' FROM hub.audit WHERE action = 'deploy.target' ORDER BY seq")
    assert [row[0] for row in audit] == ["created", "people_changed", "taken_over"]
    # taken over once: again it changes nothing
    again = _take_over(writer, target, 3)
    assert (again.status_code, again.json()) == (200, {"version": 3})
    own.revoke(bench.hub, writer.id, agent.id)
    assert _shown(bench, target)["retired_at"] is None
    assert bench.entries(device, target).status_code == 200


def test_an_agent_that_takes_a_device_over_binds_it_to_itself(bench: Bench) -> None:
    writer, first = bench.desk.scene.writer, _agent(bench)
    second = _further(bench, writer.id)
    target, _device = bench.created(first)
    taken = _take_over(second, target)
    assert (taken.status_code, taken.json()) == (200, {"version": 2})
    assert bench.rows(BOUND, target) == [(second.id, _gen(bench, second), None)]
    assert bench.rows(own.TOLD, writer.id, f"agent_act:{second.id}:{production.TARGET_TAKE}:%") == [(1,)]
    own.revoke(bench.hub, writer.id, first.id)
    assert _shown(bench, target)["retired_at"] is None
    own.revoke(bench.hub, writer.id, second.id)
    assert _shown(bench, target)["retired_at"] is not None
    # a target of the person is never bound to an agent by a take-over
    mine, _ = bench.created(writer)
    kept = _take_over(_further(bench, writer.id), mine)
    assert (kept.status_code, kept.json()) == (200, {"version": 1})
    assert bench.rows(BOUND, mine) == [(None, None, None)]


def test_an_agent_signs_a_deploy_with_its_own_approval_key_alone(bench: Bench) -> None:
    writer, agent = bench.desk.scene.writer, _agent(bench)
    target, device = bench.created(writer)
    text = _proposed(bench, target, device)
    key = own.own_key(agent.identity)
    # no approval key yet: its own signing key is no approval key before it registered it
    early = _sign(bench, agent, target, device, text, key=key)
    assert (early.status_code, early.json()) == (403, {"error": "forbidden", "detail": {"reason": "key_not_own"}})
    own.register(agent.browser, agent.identity)
    # never an entry in the name of another key, of a passkey or of another agent
    foreign = _sign(bench, agent, target, device, text, key=Ed25519PrivateKey.generate())
    assert (foreign.status_code, foreign.json()["detail"]) == (403, {"reason": "key_not_own"})
    assert bench.rows(ENTRIES, target) == [("proposal", None, None)]
    stored = _sign(bench, agent, target, device, text, key=key)
    assert stored.status_code == 201, stored.text
    assert bench.rows(ENTRIES, target) == [("proposal", None, None), ("signature", writer.id, agent.id)]
    acted = {"proof": "agent_key", "agent": agent.id, "act": production.SIGN, "step": "acted"}
    assert bench.rows(own.ACTED, production.SIGN) == [("user", writer.id, agent.id, acted)]
    assert bench.rows(own.TOLD, writer.id, f"agent_act:{agent.id}:{production.SIGN}:%") == [(1,)]
    assert _served(bench, device, target) == [1, 2]
    # the person's own entry names no agent and is told to nobody
    mine = _sign(bench, writer, target, device, text)
    assert mine.status_code == 201, mine.text
    assert bench.rows(ENTRIES, target)[-1] == ("signature", writer.id, None)
    assert len(bench.rows(own.ACTED, production.SIGN)) == 1


def test_the_own_key_of_an_agent_signs_one_request_of_a_target_once(bench: Bench) -> None:
    writer, agent = bench.desk.scene.writer, _agent(bench)
    target, device = bench.created(writer)
    text = _proposed(bench, target, device)
    key = own.own_key(agent.identity)
    own.register(agent.browser, agent.identity)
    entry = bench.signature(target, device, text, key=key)
    path = f"/v1/deploy-targets/{target}/signatures"
    assert agent.browser.post(path, json=entry).status_code == 201
    # the same entry again is the repeat of a lost answer, a further entry of the key for the request is none
    again = agent.browser.post(path, json=entry)
    assert (again.status_code, again.json()) == (200, {"seq": 2})
    further = _sign(bench, agent, target, device, text, key=key)
    assert (further.status_code, further.json()) == (409, {"error": "conflict", "detail": {"reason": "key_signed"}})
    assert bench.rows(ENTRIES, target) == [("proposal", None, None), ("signature", writer.id, agent.id)]
    assert len(bench.rows(own.ACTED, production.SIGN)) == 1
    # the next request of the target takes its signature
    later = _proposed(bench, target, device)
    assert later != text
    assert _sign(bench, agent, target, device, later, key=key).status_code == 201


def test_the_signature_of_a_revoked_agent_is_handed_to_nobody(bench: Bench) -> None:
    writer, agent = bench.desk.scene.writer, _agent(bench)
    target, device = bench.created(writer)
    text = _proposed(bench, target, device)
    own.register(agent.browser, agent.identity)
    assert _sign(bench, agent, target, device, text, key=own.own_key(agent.identity)).status_code == 201
    assert _sign(bench, writer, target, device, text).status_code == 201
    assert _served(bench, device, target) == [1, 2, 3]
    own.revoke(bench.hub, writer.id, agent.id)
    assert _served(bench, device, target) == [1, 3]
    refused = _sign(bench, agent, target, device, text, key=own.own_key(agent.identity))
    assert (refused.status_code, refused.json()["error"]) == (401, "key_revoked")
    assert len(bench.rows(ENTRIES, target)) == 3


def test_a_retired_approval_key_signs_no_deploy(bench: Bench) -> None:
    agent = _agent(bench)
    target, device = bench.created(bench.desk.scene.writer)
    text = _proposed(bench, target, device)
    credential = own.register(agent.browser, agent.identity)
    assert agent.browser.delete(f"{own.KEYS}/{credential}").status_code == 200
    refused = _sign(bench, agent, target, device, text, key=own.own_key(agent.identity))
    assert (refused.status_code, refused.json()["detail"]) == (403, {"reason": "key_not_own"})


def test_nobody_but_the_agent_with_full_access_of_a_member_takes_these_steps(bench: Bench) -> None:
    desk, hub = bench.desk, bench.hub
    scene = desk.scene
    writer = scene.writer
    target, device = bench.created(writer)
    text = _proposed(bench, target, device)
    before = bench.rows("SELECT count(*) FROM hub.deploy_target"), bench.rows(ENTRIES, target)
    # the agent of an ordinary session of the person keeps the limits of a session
    private, platform = stored_org(desk.world, writer, private=True), desk.world.device("platform")
    paired = session_agent(hub, writer, private, platform)
    of_session = Actor(str(paired.agent_id), "agent", paired.identity, paired.client(hub))
    # a revoked agent of the person, and the agent of a person of another organization
    revoked, foreign = _further(bench, writer.id, state="revoked"), _further(bench, scene.stranger.id)
    for actor, refusals in (
        (of_session, {(403, "forbidden")}),
        (revoked, {(401, "key_revoked")}),
        (foreign, {(403, "forbidden"), (404, "not_found")}),
    ):
        created, _target, _device = bench.create(actor, checked=False)
        assert (created.status_code, created.json()["error"]) in refusals, created.text
        signed = _sign(bench, actor, target, device, text, key=own.own_key(actor.identity))
        assert (signed.status_code, signed.json()["error"]) in refusals, signed.text
    # the take-over is no step of production at the gate: the route itself asks for full access
    taken = _take_over(of_session, target)
    assert (taken.status_code, taken.json()["error"]) == (403, "forbidden")
    assert (bench.rows("SELECT count(*) FROM hub.deploy_target"), bench.rows(ENTRIES, target)) == before
    assert bench.rows(own.ACTED, production.TARGET_ADD) == []
    assert bench.rows(own.ACTED, production.SIGN) == []
