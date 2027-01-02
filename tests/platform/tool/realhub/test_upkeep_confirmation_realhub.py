"""The upkeep of the agent tool and the person's step confirmation through the served hub (ADR-5858). The person revoked
an agent that held the credential key, so every command that writes owes a rotation, which the hub asks the person about:
`task start` runs without a wait, several processes leave one confirmation, a confirmed one takes effect with the next
command, and a declined or expired one is followed by no second request of a command that waits."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import uuid
from typing import Any

import pytest

from agent_hub.stepconfirm import gate
from agent_platform import hub as tool_hub
from agent_platform.hub import AgentClient
from tests.platform.hub.stepconfirm.test_step_confirmation import Person as Passkeys

from .support import Person, RealHub, pair, person, run_ok

ROUTE = "/v1/me/credentials/rotate"


def _rows(real: RealHub, query: str, *params: object) -> list[tuple[Any, ...]]:
    with real.harness.pool.connection() as connection:
        return list(connection.execute(query, params).fetchall())


def _confirmations(real: RealHub, who: Person) -> list[str]:
    """The IDs of every confirmation the person was ever asked for, the oldest first."""
    query = "SELECT id::text FROM hub.step_confirmation WHERE user_id = %s AND route = %s ORDER BY id"
    return [str(row[0]) for row in _rows(real, query, uuid.UUID(who.id), ROUTE)]


def _epoch(real: RealHub, who: Person) -> int:
    query = "SELECT max(epoch) FROM hub.scope_epoch WHERE scope = 'cred' AND scope_id = %s"
    return int(_rows(real, query, uuid.UUID(who.id))[0][0])


def _owing(real: RealHub) -> tuple[Person, Passkeys, str]:
    """A person with a passkey whose newest agent owes the rotation, and a captured task."""
    carol = person(real, "Carol")
    pair(real, carol)
    first = carol.agent_id
    named = ("--name", "Acme", "--display-name", "Carol")
    org = str(run_ok(carol.tool, "org", "create", "--session-vm-cpus", "4", *named)["org_id"])
    wg = str(run_ok(carol.tool, "wg", "list", "--org", org)["workgroups"][0]["wg_id"])
    task = str(run_ok(carol.tool, "task", "capture", "--wg", wg, "--title", "Build")["task_id"])
    pair(real, carol, "--replace", "--reason", "a new computer")
    revoked = carol.actor.browser.delete(f"/v1/me/agents/{first}")
    assert revoked.status_code == 200, revoked.text
    return carol, Passkeys(real.harness, carol.id, carol.actor.browser), task


def _step(answer: dict[str, Any]) -> dict[str, Any]:
    (found,) = [item for item in answer["refused"] if item["step"] == "upkeep.credentials"]
    return dict(found)


def test_the_upkeep_holds_no_command_and_leaves_one_confirmation(
    real: RealHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    carol, owner, task = _owing(real)

    def waited(self: AgentClient, ident: str, expires_at: object) -> str:
        raise AssertionError("the tool waited for the person")

    monkeypatch.setattr(AgentClient, "_await_decision", waited)
    code, started = carol.tool.run("task", "start", "--task", task)
    assert (code, started["ok"], started["error"]) == (1, False, "partly_refused"), started
    assert _rows(real, "SELECT count(*) FROM hub.session WHERE task_id = %s", uuid.UUID(task)) == [(1,)]
    (ident,) = _confirmations(real, carol)
    assert (_step(started)["reason"], _step(started)["confirmation_id"]) == ("confirmation_required", ident)

    argv = [sys.executable, "-m", "agent_platform", "status"]
    environ = {**os.environ, **carol.tool.env}
    processes = [
        subprocess.Popen(argv, env=environ, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        for _ in range(3)
    ]
    answers = [json.loads(process.communicate(timeout=60)[0]) for process in processes]
    assert {_step(answer)["confirmation_id"] for answer in answers} == {ident}
    assert _confirmations(real, carol) == [ident]

    before = _epoch(real, carol)
    confirmed = owner.confirm(ident)
    assert confirmed.status_code == 200, confirmed.text
    assert run_ok(carol.tool, "status")["upkeep"]["credentials"]["status"] == "rotated"
    assert (_epoch(real, carol), _confirmations(real, carol)) == (before + 1, [ident])
    query = "SELECT detail->>'step' FROM hub.audit WHERE action = %s AND target_id = %s ORDER BY seq"
    assert _rows(real, query, gate.AUDIT, ident) == [("requested",), ("confirmed",), ("used",)]
    run_ok(carol.tool, "status")
    assert _confirmations(real, carol) == [ident]


def test_several_processes_at_once_ask_the_person_once(real: RealHub) -> None:
    carol, _owner, _task = _owing(real)
    argv = [sys.executable, "-m", "agent_platform", "status"]
    environ = {**os.environ, **carol.tool.env}
    processes = [
        subprocess.Popen(argv, env=environ, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        for _ in range(4)
    ]
    answers = [json.loads(process.communicate(timeout=90)[0]) for process in processes]
    (ident,) = _confirmations(real, carol)
    assert {_step(answer)["confirmation_id"] for answer in answers} == {ident}


def test_a_declined_upkeep_step_is_not_asked_again(real: RealHub) -> None:
    carol, owner, _task = _owing(real)
    carol.tool.run("status")
    (ident,) = _confirmations(real, carol)
    declined = owner.browser.post(f"/v1/me/step-confirmations/{ident}/decline", json={})
    assert declined.status_code == 200, declined.text
    for _ in range(2):
        assert _step(carol.tool.run("status")[1])["reason"] == "confirmation_declined"
    assert _confirmations(real, carol) == [ident]


@pytest.mark.parametrize("decision", ["declined", "expired"])
def test_a_command_that_waits_sends_no_second_request(
    real: RealHub, monkeypatch: pytest.MonkeyPatch, decision: str
) -> None:
    """`credentials rotate` waits; a decline or an expiry ends it with one confirmation and the old key."""
    monkeypatch.setattr(tool_hub, "CONFIRM_POLL_S", 0.2)
    carol, owner, _task = _owing(real)
    before = _epoch(real, carol)
    result: dict[str, Any] = {}

    def command() -> None:
        result["code"], result["document"] = carol.tool.run("credentials", "rotate")

    runner = threading.Thread(target=command, daemon=True)
    runner.start()
    deadline = time.monotonic() + 30
    while not (asked := _confirmations(real, carol)) and time.monotonic() < deadline:
        time.sleep(0.05)
    (ident,) = asked
    if decision == "declined":
        answer = owner.browser.post(f"/v1/me/step-confirmations/{ident}/decline", json={})
        assert answer.status_code == 200, answer.text
    else:
        with real.harness.pool.connection() as connection, connection.transaction():
            connection.execute(
                "UPDATE hub.step_confirmation SET created_at = created_at - interval '6 minutes',"
                " expires_at = expires_at - interval '6 minutes' WHERE id = %s",
                (uuid.UUID(ident),),
            )
    runner.join(30)
    assert not runner.is_alive(), "the tool did not end"
    reason = "confirmation_declined" if decision == "declined" else "confirmation_required"
    assert (result["code"], result["document"]["reason"]) == (1, reason), result
    assert (_confirmations(real, carol), _epoch(real, carol)) == ([ident], before)
