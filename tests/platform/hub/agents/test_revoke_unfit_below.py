"""U-HUB-agents (ADR-5003, ADR-1191): an orchestrator whose session no longer fits ends with the agents confirmed
below it (`orchestrator.revoke_unfit`, `store.revoke_trees`, `lineage.BELOW_EACH`).

The agents below are written as test data: rows with an identity of their own whose `confirmed_by` names the agent
above them, as a confirmation by an agent stores them (`store.confirm`). Here: who ends and who stays, and that the
statements do not grow with the orchestrators.
"""

from __future__ import annotations

from typing import Any, cast
from uuid import UUID

import psycopg
import pytest

from agent_hub.agents import orchestrator
from agent_hub.db.pool import transaction
from tests.platform.hub.agents.support import TestAgent, agent_row, stored_agent
from tests.platform.hub.agents.test_orchestrator import Scene, build, confirm, execute, register
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import World

_BELOW = (
    "UPDATE hub.agent SET own_identity = true, gen = %s, cert = (SELECT cert FROM hub.agent WHERE id = %s),"
    " user_ct = bundle_ct, bundle_ct = NULL, confirmed_by = %s WHERE id = %s"
)


@pytest.fixture
def world(hub: HubHarness) -> World:
    return World(hub)


@pytest.fixture
def fleet(world: World) -> Fleet:
    return Fleet(world)


class Counting:
    """A connection that counts the statements sent through it (`execute`); everything else is the connection's."""

    def __init__(self, connection: psycopg.Connection[Any]) -> None:
        self.connection = connection
        self.statements: list[str] = []

    def execute(self, query: Any, params: Any = None, **options: Any) -> Any:
        self.statements.append(str(query)[:60])
        return self.connection.execute(query, params, **options)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.connection, name)


def below(
    hub: HubHarness, top: TestAgent, above: TestAgent, gen: int, *, user: UUID | None = None, state: str = "active"
) -> TestAgent:
    """An agent in `state` of `user` (a new person without one) that `above` confirmed, with the certificate's place
    filled from the orchestrator `top`."""
    agent = stored_agent(hub, user, state=state)
    execute(hub, _BELOW, gen, top.agent_id, above.agent_id, agent.agent_id)
    return agent


def orchestrator_with_agents(world: World, fleet: Fleet) -> tuple[Scene, TestAgent, list[TestAgent]]:
    """A person's confirmed session orchestrator, an agent it confirmed and one that agent confirmed."""
    scene = build(world, fleet)
    top = register(scene)
    confirm(scene, top)
    first = below(scene.hub, top, top, 11, user=scene.user_id)
    second = below(scene.hub, top, first, 12, user=scene.user_id)
    return scene, top, [first, second]


def shown(hub: HubHarness, agent: TestAgent) -> tuple[Any, Any]:
    row = agent_row(hub, agent.agent_id)
    assert row is not None
    return row["state"], row["revoked_reason"]


def end(hub: HubHarness, scenes: list[Scene]) -> tuple[list[tuple[UUID, UUID]], list[str]]:
    """The end of the certification of the scenes' devices: the pairs revoked and the statements sent."""
    devices = [UUID(scene.device.id) for scene in scenes]
    with transaction(hub.pool) as connection:
        counting = Counting(connection)
        revoked = orchestrator.revoke_unfit(cast(Any, counting), hub.clock(), decertified=devices)
    return revoked, counting.statements


def test_an_unfit_orchestrator_ends_with_the_agents_confirmed_below_it(world: World, fleet: Fleet) -> None:
    """The agents below of the same person end as `revoked`, the orchestrator as `session_ended`; an agent revoked
    before keeps its row, and another person's agent and an agent the person confirmed stay active."""
    hub = world.hub
    scene, top, agents = orchestrator_with_agents(world, fleet)
    gone = below(hub, top, top, 13, user=scene.user_id, state="revoked")
    foreign = below(hub, top, top, 11)
    beside = stored_agent(hub, scene.user_id)
    before = agent_row(hub, gone.agent_id)
    revoked, _statements = end(hub, [scene])
    assert revoked[0] == (scene.user_id, top.agent_id)
    assert sorted(revoked[1:]) == sorted((scene.user_id, agent.agent_id) for agent in agents)
    assert shown(hub, top) == ("revoked", "session_ended")
    assert [shown(hub, agent) for agent in agents] == [("revoked", "revoked")] * 2
    assert agent_row(hub, gone.agent_id) == before
    assert shown(hub, foreign) == shown(hub, beside) == ("active", None)
    # nothing is left to end: a second end revokes nobody
    assert end(hub, [scene])[0] == []


def test_the_statements_do_not_grow_with_the_orchestrators(world: World, fleet: Fleet) -> None:
    """One orchestrator with agents below it and three of them take the same statements (ADR-1191): one locks the
    agents below all of them."""
    hub = world.hub
    one = orchestrator_with_agents(world, fleet)
    revoked, single = end(hub, [one[0]])
    assert len(revoked) == 3
    three = [orchestrator_with_agents(world, fleet) for _ in range(3)]
    revoked, several = end(hub, [scene for scene, _top, _agents in three])
    assert len(revoked) == 9
    assert set(revoked[:3]) == {(scene.user_id, top.agent_id) for scene, top, _agents in three}
    assert several == single, (single, several)
    for _scene, top, agents in three:
        assert shown(hub, top) == ("revoked", "session_ended")
        assert [shown(hub, agent) for agent in agents] == [("revoked", "revoked")] * 2
