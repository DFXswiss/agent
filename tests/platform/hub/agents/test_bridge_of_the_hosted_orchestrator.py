"""The laptop bridge and the person's hosted orchestrator (ADR-5429, step D4 of ADR-4749).

The hosted orchestrator is the person's agent with full access: it switches the person's bridge and releases it to a
workgroup as the person does through the agent on the laptop. Each act is decided once more after its rows are locked,
audited `agent.proof` with the agent and the person, and told to the person. A revoked agent, another user's agent and
the agent of an ordinary session change nothing. Serving the bridge from the orchestrator is open work, not yet opened
(ADR-4749 section 4, D4): it takes and answers none of the bridge's requests today.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.hostbridge import service
from tests.platform.hub.agents.route_parity_stage import Stage, staged

PERSONAL_ONLY = {"error": "forbidden", "detail": {"reason": "personal_agent_only"}}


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


def test_the_hosted_orchestrator_serves_no_bridge() -> None:
    """Today's state of the open work D4 (ADR-4749 section 4): the orchestrator takes and answers no request of the
    laptop, also while the bridge is on. The pull request that builds serving replaces this test."""
    with staged("writer", "hosted") as stage:
        client = stage.actor.browser
        assert client.put("/v1/me/host", json={"enabled": True}).status_code == 200
        polled = client.post("/v1/me/host/poll", json={"relay": True})
        assert (polled.status_code, polled.json()) == (403, PERSONAL_ONLY)
        body = {"operation_id": "01930060-0000-7000-8000-000000000401", "attempt": 1, "reason": "denied"}
        answered = client.post("/v1/me/host/answer", json=body)
        assert (answered.status_code, answered.json()) == (403, PERSONAL_ONLY)
        assert rows(stage, "SELECT seen_at IS NOT NULL FROM hub.host_bridge WHERE user_id = %s", stage.person.id) == [
            (True,)  # from the switch alone
        ]
        assert rows(stage, "SELECT count(*) FROM hub.audit WHERE action = 'host.use'") == [(0,)]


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
