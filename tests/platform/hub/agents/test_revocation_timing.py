"""U-HUB-agents (revocation at volume, ADR-1191 section 6): the calls that revoke many agents at once answer within the
maximum, on a real PostgreSQL, and their statements do not grow with the agents.

- `DELETE /v1/me/agents`, asked by one of `AGENTS` active agents of the user, each with an open device request: each of
  them is revoked, with an audit row and a notification to the user, and its request ends, audited too;
- `DELETE /v1/me/agents/{agent_id}` revokes one of as many, and `POST /v1/session/end` the one that signs it;
- `POST /v1/orgs/{org}/log` with the `accept` of a second user in a private organization in which `AGENTS` main sessions
  each have an orchestrator: each of them is revoked, since the organization is no longer the owner's alone.

Each call is measured by the hub itself, from the request to the last byte of its answer: its line `hub.request`
(`agent_hub.http.timing`)."""

from __future__ import annotations

import logging
import re
import time
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.http import maximum, timing
from tests.platform.hub.agents.support import TestAgent, rows, stored_agent
from tests.platform.hub.conftest import HubDatabase, HubHarness, uuid7
from tests.platform.hub.orgs.support import OrgDraft, World
from tests.platform.hub.platform.conftest import orchestrators
from tests.platform.hub.quiet import quiet
from tests.platform.hub.seeding import storing

AGENTS = 1000
SEEDED = ("hub.agent", "hub.device_request", "hub.session", "hub.task", "hub.notification", "hub.audit")


def figures(caplog: pytest.LogCaptureFixture, method: str, route: str) -> tuple[float, int]:
    """The seconds and the statements of the one call of the route since the last figures, as the hub wrote them: its
    line may come a moment after the answer. The lines read are forgotten, so none is taken for a later call."""
    call = rf"hub\.request method={method} route={re.escape(route)} "
    line = re.compile(call + r".*status=200 ms=([0-9.]+) .*statements=(\d+)")
    until = time.monotonic() + 10
    while not (lines := [found.groups() for message in caplog.messages if (found := line.match(message))]):
        assert time.monotonic() < until, "the hub wrote no line of the call"
        time.sleep(0.01)
    ((ms, statements),) = lines
    caplog.clear()
    print(f"\nE-87 {method} {route}: {ms} ms, {statements} statements")
    return float(ms) / 1000, int(statements)


def agents_of(world: World, count: int) -> list[TestAgent]:
    """`count` active agents of a new user, each with a device request it signed that is still open."""
    hub, device = world.hub, world.device("platform").id
    user = uuid7(hub.clock())
    agents = [stored_agent(hub, user) for _ in range(count)]
    with storing(hub.pool) as connection:
        connection.execute(
            "INSERT INTO hub.device_request"
            " (id, user_id, device_id, kind, state, envelope, created_at, expires_at, slot)"
            " SELECT k.id, %s, %s, 'github.connect', 'pending', jsonb_build_object('header',"
            " jsonb_build_object('user', k.agent, 'follows', ''))::text, %s, %s, k.id"
            " FROM unnest(%s::uuid[], %s::uuid[]) AS k(id, agent)",
            (
                user,
                device,
                hub.clock(),
                hub.clock() + timedelta(minutes=10),
                [uuid7(hub.clock()) for _ in agents],
                [agent.agent_id for agent in agents],
            ),
        )
    return agents


def revoke_all(world: World, count: int) -> None:
    """One of `count` agents of a new user revokes all of them, which ends the device request each has open."""
    hub, agents = world.hub, agents_of(world, count)
    user = agents[0].user_id
    answer = agents[-1].client(hub).delete("/v1/me/agents")
    assert (answer.status_code, answer.json()) == (200, {"revoked": count})
    states = "SELECT state, count(*) FROM hub.device_request WHERE user_id = %s GROUP BY state"
    assert rows(hub, states, user) == [("failed", count)]
    ended = "SELECT count(DISTINCT target_id) FROM hub.audit WHERE action = 'device_request.failed' AND actor_id = %s"
    assert rows(hub, ended, user) == [(count,)]
    told = "SELECT count(*), count(DISTINCT ref) FROM hub.notification WHERE recipient_id = %s"
    assert rows(hub, told, user) == [(count, count)]
    audited = "SELECT count(DISTINCT target_id) FROM hub.audit WHERE action = 'agent.revoke' AND actor_id = %s"
    assert rows(hub, audited, user) == [(count,)]


def second_member(world: World, count: int) -> OrgDraft:
    """A private organization with `count` orchestrators, which a second member ends (`accept`)."""
    draft = world.private_org()
    orchestrators(world.hub, [draft.id] * count, [world.device("platform").id] * count)
    with world.hub.pool.connection() as connection, connection.transaction():  # the sessions are the founder's own
        owner, org = draft.founder.id, draft.id
        connection.execute(
            "UPDATE hub.agent a SET user_id = %s FROM hub.session s WHERE s.id = a.session_id AND s.org_id = %s",
            (owner, org),
        )
        connection.execute("UPDATE hub.session SET owner_id = %s WHERE org_id = %s", (owner, org))
        connection.execute("UPDATE hub.task SET owner_id = %s WHERE org_id = %s", (owner, org))
    return draft


def accept(world: World, draft: OrgDraft, count: int) -> None:
    other = world.user()
    found = draft.invite(draft.founder, kind="user", role="member")
    draft.append(draft.founder)
    draft.accept(other, found)
    body: dict[str, Any] = {"expected_seq": draft.submitted, "entries": draft.pending(), "wraps": [], "events": []}
    states = (
        "SELECT a.state, a.revoked_reason, count(*) FROM hub.agent a JOIN hub.session s ON s.id = a.session_id"
        " WHERE s.org_id = %s GROUP BY 1, 2"
    )
    assert rows(world.hub, states, draft.id) == [("active", None, count)]
    answer = other.browser.post(f"/v1/orgs/{draft.id}/log", json=body)
    assert answer.status_code == 200, answer.text
    assert rows(world.hub, states, draft.id) == [("revoked", "session_ended", count)]


def test_the_statements_of_a_revocation_do_not_grow_with_the_agents(
    hub: HubHarness, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    world = World(hub)
    revoked, joined = [], []
    for count in (1, 2, 12):
        revoke_all(world, count)
        revoked.append(figures(caplog, "DELETE", "/v1/me/agents")[1])
        accept(world, second_member(world, count), count)
        joined.append(figures(caplog, "POST", "/v1/orgs/{org}/log")[1])
    assert len(set(revoked)) == 1, revoked
    assert len(set(joined)) == 1, joined


@pytest.mark.timing
def test_every_agent_of_a_user_is_revoked_within_the_maximum(
    hub: HubHarness, migrated_db: HubDatabase, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    world = World(hub)
    revoke_all(world, 1)  # the first call of a process imports and plans
    figures(caplog, "DELETE", "/v1/me/agents")
    agents = agents_of(world, AGENTS)
    quiet(migrated_db, *SEEDED)
    answer = agents[-1].client(hub).delete("/v1/me/agents")
    assert (answer.status_code, answer.json()) == (200, {"revoked": AGENTS})
    assert figures(caplog, "DELETE", "/v1/me/agents")[0] < maximum.DEFAULT_SECONDS


@pytest.mark.timing
def test_one_of_many_agents_is_revoked_within_the_maximum(
    hub: HubHarness, migrated_db: HubDatabase, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    agents = agents_of(World(hub), AGENTS)
    quiet(migrated_db, *SEEDED)
    client = agents[-1].client(hub)
    for agent in agents[:2]:  # the first call of a process imports and plans
        assert client.delete(f"/v1/me/agents/{agent.agent_id}").json() == {}
        took = figures(caplog, "DELETE", "/v1/me/agents/{agent_id}")[0]
    assert took < maximum.DEFAULT_SECONDS
    for agent in agents[2:4]:
        assert agent.client(hub).post("/v1/session/end", json={}).json() == {}
        took = figures(caplog, "POST", "/v1/session/end")[0]
    assert took < maximum.DEFAULT_SECONDS
    assert rows(hub, "SELECT count(*) FROM hub.agent WHERE state = 'revoked'") == [(4,)]


@pytest.mark.timing
def test_a_second_member_ends_every_orchestrator_within_the_maximum(
    hub: HubHarness, migrated_db: HubDatabase, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    world = World(hub)
    accept(world, second_member(world, 1), 1)
    figures(caplog, "POST", "/v1/orgs/{org}/log")
    draft = second_member(world, AGENTS)
    quiet(migrated_db, *SEEDED)
    accept(world, draft, AGENTS)
    assert figures(caplog, "POST", "/v1/orgs/{org}/log")[0] < maximum.DEFAULT_SECONDS
