"""U-HUB-personacts (ADR-4749 section 7): nothing a revoked agent left open takes effect. The release of a pull
request that changes rules documents, passed on by the person's agent, counts while that agent is not revoked: neither
the deciding statement nor the executor's own check takes it afterwards. The person's own release keeps counting."""

from __future__ import annotations

from uuid import UUID

import pytest

from agent_hub.agents import store as agents
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.merging.support import local_client
from tests.platform.hub.personacts.support import Acts, right
from tests.platform.hub.personacts.test_rules_release import NAME, ONLY, changing, core, held, release

PASSED_ON = "SELECT person_id, agent_id FROM hub.rules_release WHERE agent_id IS NOT NULL"


@pytest.fixture
def acts(checkpoints: Checkpoints) -> Acts:
    """The scene's writer, whose confirmed GitHub account is an admin of the repository `NAME`."""
    found = Acts(checkpoints)
    right(checkpoints, "admin", name=NAME)
    return found


def test_the_release_a_revoked_agent_passed_on_counts_no_more(checkpoints: Checkpoints, acts: Acts) -> None:
    changing(checkpoints, ONLY)
    assert release(acts, client=local_client(checkpoints, acts.writer.id))[0] == 200
    assert (held(checkpoints), core(checkpoints)) == (None, True)
    [(person, agent)] = acts.desk.rows(PASSED_ON)
    with acts.hub.pool.connection() as connection, connection.transaction():
        assert agents.revoke(connection, UUID(str(person)), UUID(str(agent)), acts.hub.clock())
    assert (held(checkpoints), core(checkpoints)) == ("rules_release", False)


def test_the_persons_own_release_counts_after_the_revocation_of_an_agent(checkpoints: Checkpoints, acts: Acts) -> None:
    changing(checkpoints, ONLY)
    agent = local_client(checkpoints, acts.writer.id)
    assert release(acts)[0] == 200
    assert agent.delete("/v1/me/agents").status_code == 200
    assert (held(checkpoints), core(checkpoints)) == (None, True)
