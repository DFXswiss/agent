"""U-HUB-deploy (ADR-5312 section 12): `GET /v1/me/approval-passkeys?agent_acts=true` names what the agents with
full access of the caller made for production with their own keys - the deploy devices bound to them and the deploy
signatures they stored -, each row with its agent, so that the person sees it, takes a device over or revokes the
agent.

Nobody else gains anything: another person sees none of it, the agent of an ordinary session and a revoked agent are
refused, a revoked agent has no row, a device a person took over is none of an agent, and a value of the query other
than `true` is no query."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from agent_hub.agents import production
from agent_hub.auth import approval_agent
from tests.platform.hub.agents import production_support as own
from tests.platform.hub.agents.route_parity_stage import session_agent
from tests.platform.hub.deploy.support import Bench
from tests.platform.hub.deploy.test_agent_steps import _agent, _further, _proposed, _sign, _take_over
from tests.platform.hub.events.support import stored_org
from tests.platform.hub.orgs.support import Actor

ACTS = f"{own.KEYS}?agent_acts=true"


def _acts(actor: Actor) -> dict[str, Any]:
    answer = actor.browser.get(ACTS)
    assert answer.status_code == 200, answer.text
    return dict(answer.json()["agent_acts"])


def _made(bench: Bench) -> tuple[Actor, str, str]:
    """The writer's agent with a device bound to it and its signature on a device of the writer: the agent, the
    bound target and the target it signed for."""
    writer, agent = bench.desk.scene.writer, _agent(bench)
    bound, _device = bench.created(agent)
    mine, device = bench.created(writer)
    text = _proposed(bench, mine, device)
    own.register(agent.browser, agent.identity)
    assert _sign(bench, agent, mine, device, text, key=own.own_key(agent.identity)).status_code == 201
    # the person's own signature names no agent and is none of these rows
    assert _sign(bench, writer, mine, device, text).status_code == 201
    return agent, bound, mine


def test_the_person_sees_the_devices_and_the_signatures_of_their_agent(bench: Bench) -> None:
    writer = bench.desk.scene.writer
    agent, bound, mine = _made(bench)
    seen = _acts(writer)
    assert [(row["agent_id"], row["target_id"], row["version"]) for row in seen["devices"]] == [(agent.id, bound, 1)]
    fingerprint = production.fingerprint(agent.identity.sig_public())
    assert [(row["agent_id"], row["target_id"], row["seq"], row["fingerprint"]) for row in seen["signatures"]] == [
        (agent.id, mine, 2, fingerprint)
    ]
    assert seen["approvals"] == []
    assert (seen["devices_more"], seen["approvals_more"], seen["signatures_more"]) == (False, False, False)
    # the agent with full access of the person reads the same rows
    assert _acts(agent) == seen
    # without the query the answer keeps exactly the fields its clients check; another value of it is no query
    assert "agent_acts" not in writer.browser.get(own.KEYS).json()
    refused = writer.browser.get(f"{own.KEYS}?agent_acts=1")
    assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")


def test_nobody_but_the_person_and_their_agent_with_full_access_sees_it(bench: Bench) -> None:
    desk, hub = bench.desk, bench.hub
    scene = desk.scene
    writer = scene.writer
    _made(bench)
    # another person sees their own agents alone
    for other in (scene.reader, scene.stranger):
        assert _acts(other) == approval_agent.nothing()
    foreign = _further(bench, scene.stranger.id)
    assert _acts(foreign) == approval_agent.nothing()
    # the agent of an ordinary session of the person keeps the limits of a session
    private, platform = stored_org(desk.world, writer, private=True), desk.world.device("platform")
    paired = session_agent(hub, writer, private, platform)
    of_session = Actor(str(paired.agent_id), "agent", paired.identity, paired.client(hub))
    refused = of_session.browser.get(ACTS)
    assert (refused.status_code, refused.json()["error"]) == (403, "forbidden")
    # a revoked agent of the person reads nothing
    revoked = _further(bench, writer.id, state="revoked")
    refused = revoked.browser.get(ACTS)
    assert (refused.status_code, refused.json()["error"]) == (401, "key_revoked")


def test_a_revoked_agent_has_no_row_and_a_device_taken_over_is_none_of_an_agent(bench: Bench) -> None:
    writer = bench.desk.scene.writer
    agent, bound, _mine = _made(bench)
    further, _device = bench.created(agent)
    assert [row["target_id"] for row in _acts(writer)["devices"]] == [further, bound]
    # the person takes one device over: it is theirs and leaves the rows of the agent
    taken = _take_over(writer, further)
    assert (taken.status_code, taken.json()) == (200, {"version": 2})
    assert [row["target_id"] for row in _acts(writer)["devices"]] == [bound]
    # the revocation ends everything the agent made
    own.revoke(bench.hub, writer.id, agent.id)
    assert _acts(writer) == approval_agent.nothing()


def test_each_kind_names_its_newest_rows_and_says_that_there_are_more(bench: Bench) -> None:
    writer = bench.desk.scene.writer
    agent, bound, _mine = _made(bench)
    further, _device = bench.created(agent)
    with bench.hub.pool.connection() as connection:
        few = approval_agent.acted(connection, UUID(writer.id), limit=1)
        assert ([row["target_id"] for row in few["devices"]], few["devices_more"]) == ([further], True)
        assert (len(few["signatures"]), few["signatures_more"]) == (1, False)
        every = approval_agent.acted(connection, UUID(writer.id))
        assert ([row["target_id"] for row in every["devices"]], every["devices_more"]) == ([further, bound], False)
