"""`vault show` against the real hub (ADR-4749 D7, ADR-5437 section 4): the agent a person connected stores an item
of the person's own vault and is shown one of its values, from the command to the hub's rows, with no terminal prompt
and no browser. The hub's own code checks the proof of the agent's key, attributes the act to the agent and its
person and tells the person; the value is in the command's answer alone. Another person's agent and a revoked agent
are shown nothing."""

from __future__ import annotations

import json
import logging

import pytest

from .support import RealHub, pair, person, run_ok

VALUE = "VAULTCANARY-realhub-4749"


def _told(real: RealHub, user: str) -> list[str]:
    rows = real.fleet.rows(
        "SELECT ref FROM hub.notification WHERE recipient_id = %s AND kind = 'agent.account_change' ORDER BY id", user
    )
    return [str(row[0]) for row in rows]


def test_the_connected_agent_is_shown_a_value_of_its_persons_vault_end_to_end(
    real: RealHub, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    ada = person(real, "Ada")
    pair(real, ada)
    assert run_ok(ada.tool, "status")["identity"] == "own"
    fields = json.dumps({"password": VALUE, "username": "bot"})
    item = run_ok(ada.tool, "vault", "add", "--kind", "login", "--name", "tracker", stdin=fields)["item_id"]
    shown = run_ok(ada.tool, "vault", "show", "--id", item, "--field", "password")
    assert (shown["item_id"], shown["version"], shown["field"], shown["value"]) == (item, 1, "password", VALUE)
    # the hub: the agent's own proof, used once, as the agent's act for its person - and the person is told
    steps = real.fleet.rows(
        "SELECT detail->>'step', detail->>'act', detail->>'agent', actor_id::text, agent_id::text FROM hub.audit"
        " WHERE action = 'agent.proof' ORDER BY seq"
    )
    assert steps == [
        (step, "vault_reveal", ada.agent_id, ada.id, ada.agent_id) for step in ("issued", "signed", "acted")
    ]
    proofs = real.fleet.rows("SELECT act, target, acted_at IS NOT NULL FROM hub.agent_proof")
    assert proofs == [("vault_reveal", item, True)]
    assert _told(real, ada.id) == [f"agent_act:{ada.agent_id}:vault_reveal:{item}"]
    # the value: in the answer alone
    assert VALUE not in caplog.text
    for table in ("audit", "notification", "agent_proof", "vault_item"):
        rows = real.fleet.rows(f'SELECT to_jsonb(t)::text FROM hub."{table}" t')
        assert VALUE not in json.dumps(rows), table
    # into a file, and then not into the answer
    target = real.root / "value.txt"
    filed = run_ok(ada.tool, "vault", "show", "--id", item, "--field", "password", "--output", str(target))
    assert VALUE not in json.dumps(filed)
    assert target.read_text() == VALUE
    assert len(_told(real, ada.id)) == 2


def test_another_persons_agent_and_a_revoked_agent_are_shown_nothing(real: RealHub) -> None:
    ada, bob = person(real, "Ada"), person(real, "Bob")
    pair(real, ada)
    pair(real, bob)
    fields = json.dumps({"password": VALUE})
    item = run_ok(ada.tool, "vault", "add", "--kind", "login", "--name", "tracker", stdin=fields)["item_id"]
    code, foreign = bob.tool.run("vault", "show", "--id", item, "--field", "password")
    assert code == 1
    assert "not_found" in json.dumps(foreign)
    assert VALUE not in json.dumps(foreign)
    # the person revokes the agent in the browser: its next command is shown nothing
    assert ada.actor.browser.delete(f"/v1/me/agents/{ada.agent_id}").status_code == 200
    code, revoked = ada.tool.run("vault", "show", "--id", item, "--field", "password")
    assert code == 1
    assert VALUE not in json.dumps(revoked)
    assert real.fleet.rows("SELECT count(*) FROM hub.agent_proof WHERE acted_at IS NOT NULL") == [(0,)]
    assert all("vault_reveal" not in ref for ref in _told(real, ada.id))
