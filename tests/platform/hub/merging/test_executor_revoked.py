"""U-HUB-merging (ADR-4749 section 7): nothing a revoked agent left open takes effect. A queued merge request the
person's agent asked for ends `refused` `rights_lost` once that agent is revoked, and the executor writes nothing; the
person's own request of the same pull request is merged."""

from __future__ import annotations

from uuid import UUID

from agent_hub.agents import store as agents
from agent_hub.merging import policy, requests
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import HEAD, Engine, Writer, ask, grant, local_client, pull
from tests.platform.hub.merging.test_executor import run, state

NUMBER = 33
ASKED = "SELECT agent_id FROM hub.audit WHERE action = %s AND target_id = %s AND agent_id IS NOT NULL"


def test_a_merge_a_revoked_agent_asked_for_is_never_written(checkpoints: Checkpoints) -> None:
    engine, writer = Engine(), Writer()
    policy.configure(assessor=engine)
    person, hub = checkpoints.scene.writer, checkpoints.outbox.hub
    pull(checkpoints, NUMBER)
    assert grant(checkpoints, person.id)[0] == 200
    status, body = ask(checkpoints, local_client(checkpoints, person.id), NUMBER)
    assert status == 200, body
    ident = str(body["id"])
    [(agent,)] = checkpoints.outbox.desk.rows(ASKED, requests.AUDIT, ident)
    with hub.pool.connection() as connection, connection.transaction():
        assert agents.revoke(connection, UUID(person.id), UUID(str(agent)), hub.clock())
    run(checkpoints, engine, writer)
    assert state(checkpoints, ident)[:2] == ("refused", "rights_lost")
    assert writer.calls == []
    # the person asks again themselves: their own request is written
    status, body = ask(checkpoints, person, NUMBER)
    assert status == 200, body
    run(checkpoints, engine, writer)
    assert state(checkpoints, str(body["id"]))[0] == "merged"
    assert writer.calls == [(str(body["id"]), HEAD, "squash")]
