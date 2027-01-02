"""The laptop bridge and the person's hosted orchestrator (ADR-5429, step D4 of ADR-4749).

The hosted orchestrator is the person's agent with full access: it switches the person's bridge and releases it to a
workgroup as the person does through the agent on the laptop. Each act is decided once more after its rows are locked,
audited `agent.proof` with the agent and the person, and told to the person. A revoked agent, another user's agent and
the agent of an ordinary session change nothing. The orchestrator also takes and answers the requests of the bridge it
serves on its own computer (ADR-5552), each taking and each recorded answer its own act.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.hostbridge import gates, routes, service
from tests.platform.hub.agents.route_parity_stage import Stage, staged


def rows(stage: Stage, query: str, *params: object) -> list[tuple[Any, ...]]:
    with stage.hub.pool.connection() as connection:
        return connection.execute(query, params).fetchall()


def proofs(stage: Stage) -> list[tuple[str, str, str, str, dict[str, Any]]]:
    """The audit rows of the agent's own acts: actor, agent, target and detail, in order."""
    found = rows(
        stage,
        "SELECT actor_kind, actor_id::text, agent_id::text, target_id, detail FROM hub.audit"
        " WHERE action = 'agent.proof' ORDER BY seq",
    )
    return [(str(row[0]), str(row[1]), str(row[2]), str(row[3]), dict(row[4])) for row in found]


def acts(stage: Stage, action: str) -> list[tuple[Any, ...]]:
    """The audit rows of `action`: the agent they name and their detail, in order."""
    return rows(stage, "SELECT agent_id::text, detail FROM hub.audit WHERE action = %s ORDER BY seq", action)


def told(stage: Stage) -> list[str]:
    """What the person was told of acts of the agent, sorted (the clock of the tests stands still)."""
    found = rows(
        stage,
        "SELECT ref FROM hub.notification WHERE recipient_id = %s AND kind = 'agent.account_change'"
        " AND ref LIKE 'agent_act:%%'",
        stage.person.id,
    )
    return sorted(str(ref) for (ref,) in found)


def proof(stage: Stage, act: str, target: str) -> tuple[str, str, str, str, dict[str, Any]]:
    detail = {"proof": "agent_key", "agent": stage.agent.id, "act": act, "step": "acted"}
    return ("user", stage.person.id, stage.agent.id, target, detail)


def test_the_hosted_orchestrator_switches_and_releases_its_persons_bridge() -> None:
    """From end to end: the release to the person's private workgroup, the switch on and off. Every request is sent
    first by a revoked agent of the person, by another user's agent and by the agent of an ordinary session, and none
    of them passes."""
    with staged("writer", "hosted", others=True) as stage:
        others = stage.client.others
        assert others is not None
        others.session_refused = True
        client, wg, person, agent = stage.actor.browser, stage.private.default_wg, stage.person.id, stage.agent.id
        released = client.put(f"/v1/workgroups/{wg}/host", json={"enabled": True})
        assert released.status_code == 200, released.text
        assert (released.json()["wg_id"], released.json()["enabled"]) == (wg, True)
        switched = client.put("/v1/me/host", json={"enabled": True})
        assert (switched.status_code, switched.json()["enabled"]) == (200, True)
        off = client.put("/v1/me/host", json={"enabled": False})
        assert (off.status_code, off.json()["enabled"]) == (200, False)
        taken_back = client.put(f"/v1/workgroups/{wg}/host", json={"enabled": False})
        assert (taken_back.status_code, taken_back.json()["enabled"]) == (200, False)
        assert others.passed == []
        # every act is the agent's own, for its person: never a gesture of the person
        assert proofs(stage) == [
            proof(stage, "host_release", wg),
            proof(stage, "host_switch", person),
            proof(stage, "host_switch", person),
            proof(stage, "host_release", wg),
        ]
        assert told(stage) == [
            f"agent_act:{agent}:host_release:{wg}",
            f"agent_act:{agent}:host_release:{wg}",
            f"agent_act:{agent}:host_switch:{person}",
            f"agent_act:{agent}:host_switch:{person}",
        ]
        assert acts(stage, "host.switch") == [(agent, {"enabled": True}), (agent, {"enabled": False})]
        assert acts(stage, "host.release") == [(agent, {"enabled": True}), (agent, {"enabled": False})]


def test_the_agent_on_the_persons_computer_writes_no_proof() -> None:
    """The person's local agent is the bridge itself: its switch is what it was, without a further row or notice."""
    with staged("writer", "local") as stage:
        switched = stage.actor.browser.put("/v1/me/host", json={"enabled": True})
        assert (switched.status_code, switched.json()["enabled"]) == (200, True)
        assert proofs(stage) == []
        assert told(stage) == []


OPERATION = "01930060-0000-7000-8000-000000000401"
HANDED = {"operation_id": OPERATION, "attempt": 1, "type": "host.exec"}


def test_the_hosted_orchestrator_takes_and_answers_a_request_of_its_persons_bridge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADR-5552: the two writes of a bridge that serves. A poll that takes nothing writes no row; the taking and the
    recorded answer are each the agent's own act, told to the person. A revoked agent of the person, another user's
    agent and the agent of an ordinary session send every request first, and none of them passes."""
    monkeypatch.setattr(routes, "HOLD", 0.0)
    with staged("writer", "hosted", others=True) as stage:
        others = stage.client.others
        assert others is not None
        others.session_refused = True
        client, agent = stage.actor.browser, stage.agent.id
        assert client.put("/v1/me/host", json={"enabled": True}).status_code == 200
        idle = client.post("/v1/me/host/poll", json={"relay": True})
        assert (idle.status_code, idle.json()) == (200, {"enabled": True, "request": None})
        assert proofs(stage) == [proof(stage, "host_switch", stage.person.id)]
        assert rows(stage, "SELECT agent_id::text FROM hub.host_bridge WHERE user_id = %s", stage.person.id) == [
            (agent,)
        ]
        # a request waits: what the store hands over and records is its own test (tests/platform/hub/hostbridge)
        real_poll, real_answer = service.poll, service.answer
        recorded = [True]

        def poll(connection: Any, user: Any, *args: Any, **kwargs: Any) -> Any:
            if str(user) != stage.person.id:
                return real_poll(connection, user, *args, **kwargs)
            return {"enabled": True, "request": dict(HANDED)}

        def answer(connection: Any, user: Any, *args: Any, **kwargs: Any) -> Any:
            if str(user) != stage.person.id:  # another user's agent finds no such request of its own user
                return real_answer(connection, user, *args, **kwargs)
            return {"recorded": recorded[0]}

        monkeypatch.setattr(service, "poll", poll)
        monkeypatch.setattr(service, "answer", answer)
        monkeypatch.setattr(service, "handed", lambda found: None)
        taken = client.post("/v1/me/host/poll", json={"relay": True})
        assert (taken.status_code, taken.json()["request"]) == (200, HANDED)
        body = {"operation_id": OPERATION, "attempt": 1, "reason": "failed"}
        answered = client.post("/v1/me/host/answer", json=body)
        assert (answered.status_code, answered.json()) == (200, {"recorded": True})
        recorded[0] = False  # an answer the store did not record is no act
        assert client.post("/v1/me/host/answer", json=body).json() == {"recorded": False}
        assert others.passed == []
        assert proofs(stage)[1:] == [proof(stage, "host_take", OPERATION), proof(stage, "host_answer", OPERATION)]
        assert told(stage) == [
            f"agent_act:{agent}:host_answer:{OPERATION}",
            f"agent_act:{agent}:host_switch:{stage.person.id}",
            f"agent_act:{agent}:host_take:{OPERATION}",
        ]


@pytest.mark.parametrize("step", ["poll", "answer"])
def test_an_orchestrator_revoked_while_it_takes_or_answers_changes_nothing(
    step: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The revocation arrives after the gate admitted the request and before the act is decided: `key_revoked`, the
    taking is rolled back - the request's parameters are not handed on - and no row or notice is left."""
    monkeypatch.setattr(routes, "HOLD", 0.0)
    with staged("writer", "hosted") as stage:
        client = stage.actor.browser
        assert client.put("/v1/me/host", json={"enabled": True}).status_code == 200
        before = (proofs(stage), told(stage))
        handed: list[Any] = []

        def revoked_meanwhile(*args: Any, **kwargs: Any) -> Any:
            with stage.hub.pool.connection() as connection:
                connection.execute(
                    "UPDATE hub.agent SET state = 'revoked', revoked_at = %s WHERE id = %s",
                    (stage.hub.clock(), stage.agent.id),
                )
            return {"enabled": True, "request": dict(HANDED)} if step == "poll" else {"recorded": True}

        monkeypatch.setattr(service, step, revoked_meanwhile)
        monkeypatch.setattr(service, "handed", handed.append)
        body = {"relay": True} if step == "poll" else {"operation_id": OPERATION, "attempt": 1, "reason": "failed"}
        answer = client.post(f"/v1/me/host/{step}", json=body)
        assert (answer.status_code, answer.json()["error"]) == (401, "key_revoked")
        assert handed == []
        assert (proofs(stage), told(stage)) == before


ORDER = "01930060-0000-7000-8000-000000000601"


def gate(stage: Stage, **changes: Any) -> dict[str, Any]:
    """An order of the stage's agent for the gate of its person's laptop, in the form the hub passes on. The hub reads
    who sent it; the laptop verifies the signature (`tests/platform/tool/test_hostorder.py`)."""
    order = {"id": ORDER, "user": stage.person.id, "agent": stage.agent.id, "action": "confirm", "state": "off"}
    return {
        "gate": {
            "order": {**order, **changes},
            "challenge": "A" * 43,
            "expires": "2027-01-02T03:15:00.000Z",
            "sig": "A" * 86,
        }
    }


def test_the_hosted_orchestrator_sends_an_order_for_the_gate_of_its_persons_laptop() -> None:
    """ADR-5576: the order is the agent's own act, recorded with agent and person and told to the person; it waits in
    the hub's memory for the laptop's bridge and changes nothing at the hub. A revoked agent of the person, another
    user's agent and the agent of an ordinary session send the request first, and none of them passes."""
    with staged("writer", "hosted", others=True) as stage:
        others = stage.client.others
        assert others is not None
        others.session_refused = True
        client, person = stage.actor.browser, UUID(stage.person.id)
        gates.GATES.take(person, stage.hub.clock())
        sent = gate(stage)
        answer = client.put("/v1/me/host", json=sent)
        assert (answer.status_code, answer.json()["enabled"]) == (200, False)
        assert others.passed == []
        assert proofs(stage) == [proof(stage, "host_gate", ORDER)]
        assert told(stage) == [f"agent_act:{stage.agent.id}:host_gate:{ORDER}"]
        assert gates.GATES.take(person, stage.hub.clock()) == [sent["gate"]]
        assert rows(stage, "SELECT count(*) FROM hub.host_bridge") == [(0,)]
        # an order that names another agent or person, and a body with both or neither, is no order
        wrong = [gate(stage, agent=stage.person.id), gate(stage, user=stage.agent.id), {}, {**sent, "enabled": True}]
        for body in wrong:
            assert client.put("/v1/me/host", json=body).status_code == 400
        assert gates.GATES.held() == 0
        assert len(proofs(stage)) == 1


def test_the_agent_on_the_persons_computer_sets_its_gate_there_and_sends_no_order() -> None:
    with staged("writer", "local") as stage:
        answer = stage.actor.browser.put("/v1/me/host", json=gate(stage))
        assert (answer.status_code, answer.json()["detail"]) == (403, {"reason": "gate_on_this_computer"})
        assert gates.GATES.held() == 0
        assert proofs(stage) == []
        assert told(stage) == []


def test_an_orchestrator_revoked_while_it_sends_an_order_leaves_none(monkeypatch: pytest.MonkeyPatch) -> None:
    with staged("writer", "hosted") as stage:
        real = service.view

        def revoked_meanwhile(*args: Any, **kwargs: Any) -> Any:
            found = real(*args, **kwargs)
            with stage.hub.pool.connection() as connection:
                connection.execute(
                    "UPDATE hub.agent SET state = 'revoked', revoked_at = %s WHERE id = %s",
                    (stage.hub.clock(), stage.agent.id),
                )
            return found

        monkeypatch.setattr(service, "view", revoked_meanwhile)
        answer = stage.actor.browser.put("/v1/me/host", json=gate(stage))
        assert (answer.status_code, answer.json()["error"]) == (401, "key_revoked")
        assert gates.GATES.held() == 0
        assert proofs(stage) == []
        assert told(stage) == []


@pytest.mark.parametrize("path", ["/v1/me/host", "/v1/workgroups/{wg}/host"])
def test_an_orchestrator_revoked_during_the_act_changes_nothing(path: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The person revokes the orchestrator after the gate admitted its request and before the act is decided: the act
    is refused as `key_revoked` and leaves no switch, no release, no audit row and no notice."""
    with staged("writer", "hosted") as stage:
        name = "switch" if path == "/v1/me/host" else "set_release"
        real = getattr(service, name)

        def revoked_meanwhile(*args: Any, **kwargs: Any) -> Any:
            found = real(*args, **kwargs)
            with stage.hub.pool.connection() as connection:
                connection.execute(
                    "UPDATE hub.agent SET state = 'revoked', revoked_at = %s WHERE id = %s",
                    (stage.hub.clock(), stage.agent.id),
                )
            return found

        monkeypatch.setattr(service, name, revoked_meanwhile)
        answer = stage.actor.browser.put(path.format(wg=stage.private.default_wg), json={"enabled": True})
        assert (answer.status_code, answer.json()["error"]) == (401, "key_revoked")
        assert rows(stage, "SELECT count(*) FROM hub.host_bridge") == [(0,)]
        assert rows(stage, "SELECT count(*) FROM hub.host_release") == [(0,)]
        assert rows(stage, "SELECT count(*) FROM hub.audit WHERE action LIKE 'host.%%'") == [(0,)]
        assert proofs(stage) == []
        assert told(stage) == []
