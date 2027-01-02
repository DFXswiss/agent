"""U-HUB-workflowruns (ADR-4749 section 7): nothing a revoked agent left open takes effect. A queued start the person's
agent asked for ends `refused` `rights_lost` once that agent is revoked, and nothing is sent to GitHub. GitHub is a
double (`support.Provider`)."""

from __future__ import annotations

from uuid import UUID

from agent_hub.agents import store as agents
from tests.platform.hub.merging.support import hosted_client

from .support import Estate, Provider, sender

ASKED = "SELECT actor_id, agent_id FROM hub.workflow_run_request WHERE agent_id IS NOT NULL"


def test_a_start_a_revoked_agent_asked_for_is_never_sent(estate: Estate) -> None:
    client = hosted_client(estate.checkpoints, estate.scene.admin.id)
    assert estate.start(client)[0] == 200
    [(user, agent)] = estate.desk.rows(ASKED)
    hub = estate.hub
    with hub.pool.connection() as connection, connection.transaction():
        assert agents.revoke(connection, UUID(str(user)), UUID(str(agent)), hub.clock())
    provider = Provider()
    assert estate.sweep(sender(estate, provider)) == {"refused": 1}
    assert estate.stored() == [("refused", "rights_lost")]
    assert provider.calls == []
    assert estate.results()[-1] == ("denied", "workflow_run_request", "refused", "rights_lost")
