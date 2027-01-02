"""U-HUB-agents: the order of the organizations' rows and the global audit lock in a confirmation
(`POST /v1/me/agents`) and a conversion (`POST /v1/agent/identity`) with log batches.

Every append to a membership log locks the organization's row and then the audit lock (`agent_hub.orgs.append`). Both
routes take the audit lock before the agent's row (ADR-4880 section 2) and append after it, so they lock the rows of all
their organizations before the audit lock, in the order of their IDs (`agent_hub.orgs.logs.lock_orgs`). Taken after it,
an append that held the row waited for the audit lock while the route held that and waited for the row."""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from agent_hub.audit.chain import AuditRow, append_audit
from tests.platform.hub.agents.own import confirm_body, paired, user_uuid
from tests.platform.hub.agents.support import agent_row, gesture_client, stored_agent
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.orgs.support import OrgDraft, World

CONVERSION = ("gen", "cert", "user_ct", "batches", "cred_wraps")
ROW = "SELECT 1 FROM hub.org WHERE id = %s FOR UPDATE"


@pytest.fixture
def world(hub: HubHarness) -> World:
    return World(hub)


def _confirmation(world: World, drafts: list[OrgDraft]) -> tuple[uuid.UUID, Callable[[], Any]]:
    """The agent and the call that confirms it, with one batch per organization."""
    hub, user = world.hub, drafts[0].founder
    agent = paired(hub)
    body = confirm_body(hub, agent, user, drafts).body
    session = gesture_client(hub, user_uuid(user), agent.agent_id)
    return agent.agent_id, lambda: session.post("/v1/me/agents", json=body)


def _conversion(world: World, drafts: list[OrgDraft]) -> tuple[uuid.UUID, Callable[[], Any]]:
    """The agent that still holds its user's identity and the call that converts it, as `_confirmation`."""
    hub, user = world.hub, drafts[0].founder
    agent = stored_agent(hub, user_uuid(user))
    body = confirm_body(hub, agent, user, drafts).body
    client = agent.client(hub)
    return agent.agent_id, lambda: client.post("/v1/agent/identity", json={key: body[key] for key in CONVERSION})


def _until_blocked(hub: HubHarness, holder: int) -> None:
    """Wait until another backend waits for a lock the backend `holder` holds; each look is a transaction of its own,
    for `pg_stat_activity` stays as first read within one."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        with hub.pool.connection() as watch:
            found = watch.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
                " AND %s = ANY(pg_blocking_pids(pid))",
                (holder,),
            ).fetchone()
        if found is not None and found[0]:
            return
        time.sleep(0.01)
    pytest.fail("the route never waited for the organization's row")


@pytest.mark.parametrize("route", [_confirmation, _conversion], ids=["confirm", "convert"])
@pytest.mark.parametrize("held", [0, 1], ids=["first row", "second row"])
def test_the_rows_of_the_organizations_come_before_the_audit_lock(
    world: World, route: Callable[[World, list[OrgDraft]], tuple[uuid.UUID, Callable[[], Any]]], held: int
) -> None:
    """Another writer holds the row of one of the two organizations; the route waits for it without the audit lock, so
    the writer appends its audit row and commits, and the route then adds the agent to both logs. The batches come in
    the reverse order of the IDs: while the route waits for the first row it does not hold the second one."""
    hub = world.hub
    first = world.public_org()
    drafts = sorted([first, world.public_org(first.founder)], key=lambda draft: draft.id)
    agent_id, call = route(world, drafts[::-1])
    answers: list[Any] = []
    running = threading.Thread(target=lambda: answers.append(call()))
    with hub.pool.connection() as writer, writer.transaction():
        writer.execute(ROW, (drafts[held].id,))
        running.start()
        _until_blocked(hub, writer.info.backend_pid)
        if held == 0:
            writer.execute(ROW + " NOWAIT", (drafts[1].id,))
        else:
            with pytest.raises(psycopg.errors.LockNotAvailable), writer.transaction():
                writer.execute(ROW + " NOWAIT", (drafts[0].id,))
        # a deadlock when the route holds the audit lock while it waits for the row
        append_audit(writer, AuditRow(at=hub.clock(), actor_kind="anonymous", action="agent.pairing", result="ok"))
    running.join(timeout=20)
    assert [answer.status_code for answer in answers] == [200], [answer.text for answer in answers]
    row = agent_row(hub, agent_id)
    assert row is not None
    assert (row["own_identity"], row["gen"]) == (True, 1)
    added = world.rows("SELECT org_id FROM hub.membership_entry WHERE subject_id = %s ORDER BY org_id", agent_id)
    assert added == [(uuid.UUID(draft.id),) for draft in drafts]
