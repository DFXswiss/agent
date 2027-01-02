"""U-HUB-stepconfirm (state, contracts/changes/STEP-CONFIRMATION-STATE.md): `GET /v1/me/step-confirmations/{id}` tells
whoever waits for the person's decision how one confirmation stands, also after it left the list of the open ones.

End to end through the hub's HTTP app: each of the five states by the hub's clock, for the person's browser and for
every kind of agent of the user that reads the list; another user's confirmation, an unknown one and an ID of another
form are `404 not_found`; the read changes nothing and is in the read log; with the switch off the route does not exist.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.stepconfirm import gate
from agent_hub.stepconfirm.state import state_of
from tests.platform.hub.agents.support import stored_agent
from tests.platform.hub.conftest import FIXED_NOW, uuid7
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import hosted_client, local_client, session_client
from tests.platform.hub.stepconfirm.test_step_confirmation import (
    NO_CONTRACT,
    WITHOUT_STEP,
    Person,
    person,
    required,
    rows,
    victim,
)

LATER = gate.TTL.total_seconds() + 1


def read(client: Any, ident: str) -> Any:
    return client.get(f"/v1/me/step-confirmations/{ident}")


def state(client: Any, ident: str) -> str:
    """The state the route answers, and that the answer holds nothing but the three fields."""
    answer = read(client, ident)
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert set(body) == {"confirmation_id", "state", "expires_at"}
    assert body["confirmation_id"] == ident
    return str(body["state"])


def test_an_open_confirmation_reads_open_with_the_time_of_the_list(checkpoints: Checkpoints) -> None:
    owner = person(checkpoints)
    agent = local_client(checkpoints, owner.user_id)
    ident = required(agent.delete(victim(owner.hub, owner.user_id)))
    listed = agent.get("/v1/me/step-confirmations").json()["confirmations"]
    assert read(agent, ident).json() == {
        "confirmation_id": ident,
        "state": "open",
        "expires_at": listed[0]["expires_at"],
    }
    assert listed[0]["expires_at"] == format_time(owner.hub.clock() + gate.TTL)


def test_a_confirmed_one_reads_confirmed_then_used(checkpoints: Checkpoints) -> None:
    owner = person(checkpoints)
    agent = local_client(checkpoints, owner.user_id)
    path = victim(owner.hub, owner.user_id)
    ident = required(agent.delete(path))
    assert owner.confirm(ident).status_code == 200
    assert agent.get("/v1/me/step-confirmations").json()["confirmations"] == []  # it left the list
    assert state(agent, ident) == "confirmed"
    assert agent.delete(path).status_code == 200
    assert state(agent, ident) == "used"
    owner.hub.clock.advance(LATER)
    assert state(agent, ident) == "used"  # a used one stays used after its time


def test_a_declined_one_reads_declined(checkpoints: Checkpoints) -> None:
    owner = person(checkpoints)
    agent = local_client(checkpoints, owner.user_id)
    ident = required(agent.delete(victim(owner.hub, owner.user_id)))
    assert owner.browser.post(f"/v1/me/step-confirmations/{ident}/decline", json={}).status_code == 200
    assert state(agent, ident) == "declined"


@pytest.mark.parametrize("decision", [None, "confirm", "decline"])
def test_after_its_time_it_reads_expired_whatever_was_decided(checkpoints: Checkpoints, decision: str | None) -> None:
    owner = person(checkpoints)
    agent = local_client(checkpoints, owner.user_id)
    ident = required(agent.delete(victim(owner.hub, owner.user_id)))
    if decision == "confirm":
        assert owner.confirm(ident).status_code == 200
    elif decision == "decline":
        assert owner.browser.post(f"/v1/me/step-confirmations/{ident}/decline", json={}).status_code == 200
    owner.hub.clock.advance(LATER)
    assert state(agent, ident) == "expired"


@pytest.mark.parametrize("outcome", [None, "confirmed", "declined"])
def test_the_time_is_over_at_its_last_instant(outcome: str | None) -> None:
    """At `expires_at` itself the gate admits nothing any more, so the state is `expired` from that instant on."""
    before = FIXED_NOW - timedelta(milliseconds=1)
    assert state_of(outcome, FIXED_NOW, None, before) == (outcome or "open")
    assert state_of(outcome, FIXED_NOW, None, FIXED_NOW) == "expired"
    assert state_of("confirmed", FIXED_NOW, before, FIXED_NOW) == "used"


@pytest.mark.parametrize("side", ["browser", "local", "hosted", "session"])
def test_whoever_reads_the_list_reads_one(checkpoints: Checkpoints, side: str) -> None:
    """The person's browser, a local agent, the hosted orchestrator and an agent of a session, each also for a
    confirmation another agent of the user asked for."""
    owner = person(checkpoints)
    ident = required(local_client(checkpoints, owner.user_id).delete(victim(owner.hub, owner.user_id)))
    clients = {"local": local_client, "hosted": hosted_client, "session": session_client}
    reader = owner.browser if side == "browser" else clients[side](checkpoints, owner.user_id)
    assert reader.get("/v1/me/step-confirmations").status_code == 200
    assert state(reader, ident) == "open"


def test_another_users_and_an_unknown_one_are_not_found(checkpoints: Checkpoints) -> None:
    owner = person(checkpoints)
    admin = checkpoints.scene.admin
    stranger = Person(owner.hub, admin.id, admin.browser)
    agent = local_client(checkpoints, owner.user_id)
    ident = required(agent.delete(victim(owner.hub, owner.user_id)))
    unknown = str(uuid7(owner.hub.clock()))
    for client, asked in (
        (stranger.browser, ident),
        (local_client(checkpoints, admin.id), ident),
        (hosted_client(checkpoints, admin.id), ident),
        (owner.browser, unknown),
        (agent, unknown),
    ):
        answer = read(client, asked)
        assert (answer.status_code, answer.json()) == (404, {"error": "not_found"})
    malformed = agent.get("/v1/me/step-confirmations/no-id", extensions=NO_CONTRACT)
    assert (malformed.status_code, malformed.json()) == (404, {"error": "not_found"})


def test_the_read_changes_nothing_and_its_polls_are_one_row_of_the_read_log(checkpoints: Checkpoints) -> None:
    owner = person(checkpoints)
    hub = owner.hub
    agent = stored_agent(hub, UUID(owner.user_id))
    client = agent.client(hub)
    ident = required(client.delete(victim(hub, owner.user_id)))
    stored = "SELECT to_jsonb(c) FROM hub.step_confirmation c"
    steps = "SELECT count(*) FROM hub.audit WHERE action = %s"
    before = (rows(hub, stored), rows(hub, steps, gate.AUDIT))
    for _ in range(3):
        assert state(client, ident) == "open"
    assert (rows(hub, stored), rows(hub, steps, gate.AUDIT)) == before
    logged = rows(
        hub,
        "SELECT result, target_kind, target_id, agent_id FROM hub.audit WHERE action = 'read.me.step_confirmation'",
    )
    assert [(result, kind, str(target), who) for result, kind, target, who in logged] == [
        ("ok", "confirmation_id", ident, agent.agent_id)
    ]


@pytest.mark.parametrize("switches", [WITHOUT_STEP], ids=["step-confirmation-off"])
def test_with_the_switch_off_the_route_does_not_exist(checkpoints: Checkpoints) -> None:
    owner = person(checkpoints)
    path = f"/v1/me/step-confirmations/{uuid7(owner.hub.clock())}"
    for client in (owner.browser, local_client(checkpoints, owner.user_id)):
        assert client.get(path, extensions=NO_CONTRACT).status_code == 404
    served = {getattr(route, "path", "") for route in owner.hub.app.routes}
    assert not [path for path in served if path.startswith("/v1/me/step-confirmations")]
