"""U-HUB-automerge (ADR-4749 section 7): a revocation ends what the agent left open. The open merge orders an agent
set for its admin end in the transaction of the agent's revocation, each audited as the end of an order; an order the
admin set in the browser stays open."""

from __future__ import annotations

from uuid import UUID

from agent_hub.agents import store as agents
from agent_hub.automerge import orders
from tests.platform.hub.automerge.test_decision import hosted_agent
from tests.platform.hub.automerge.test_merge_orders import REPO, admin_session_agent, order, orders_path
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.contexts.test_pr_watch import scene
from tests.platform.hub.tasks.support import audit_rows

OTHER = "invented-org/invented-other"
SET_BY = "SELECT agent_id FROM hub.audit WHERE action = %s AND target_id = %s AND agent_id IS NOT NULL"
ORDERS = "SELECT id::text, ended_by::text, ended_at IS NOT NULL FROM hub.auto_merge_order ORDER BY set_at, id"


def test_a_revocation_ends_the_merge_orders_the_agent_set(checkpoints: Checkpoints) -> None:
    admin, desk, hub = checkpoints.scene.admin, checkpoints.outbox.desk, checkpoints.outbox.hub
    _task, session = scene(checkpoints)
    person = checkpoints.scene.writer.id
    hosted = hosted_agent(checkpoints, session, admin_session_agent(checkpoints, session))
    status, made = error(hosted.post(orders_path(checkpoints), json={"person_id": person, "repo": REPO}))
    assert status == 200, made
    hub.clock.advance(1)
    status, own = order(checkpoints, person_id=person, repo=OTHER)
    assert status == 200, own
    [(agent,)] = desk.rows(SET_BY, orders.AUDIT_SET, made["id"])
    hub.clock.advance(1)
    with hub.pool.connection() as connection, connection.transaction():
        assert agents.revoke(connection, UUID(admin.id), UUID(str(agent)), hub.clock())
    assert desk.rows(ORDERS) == [(made["id"], admin.id, True), (own["id"], None, False)]
    [ended] = audit_rows(desk, orders.AUDIT_END)
    assert ended[3]["person_id"] == person
