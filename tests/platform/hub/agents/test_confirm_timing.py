"""U-HUB-agents (confirmation at volume, ADR-1191 section 6): `POST /v1/me/agents`, a browser session that confirms a
pairing from another computer, answers within the maximum for a user with `AGENTS` agents and `UNREAD` unread
notifications, on a real PostgreSQL. It writes one notice (`agent_hub.agents.notify`) and counts the unread ones behind
its frame."""

from __future__ import annotations

import logging

import pytest

from agent_hub.http import maximum, timing
from tests.platform.hub.agents.support import rows, stored_agent
from tests.platform.hub.agents.test_remote import confirm_remote, new_user
from tests.platform.hub.agents.test_revocation_timing import figures
from tests.platform.hub.conftest import HubDatabase, HubHarness
from tests.platform.hub.quiet import quiet
from tests.platform.hub.seeding import storing

AGENTS = 1000
UNREAD = 10_000


@pytest.mark.timing
def test_a_pairing_is_confirmed_within_the_maximum(
    hub: HubHarness, migrated_db: HubDatabase, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    user = new_user(hub)
    for _ in range(AGENTS):
        stored_agent(hub, user)
    with storing(hub.pool) as connection:
        connection.execute(
            "INSERT INTO hub.notification (id, recipient_id, kind, org_id, ref, created_at)"
            " SELECT gen_random_uuid(), %s, 'message.direct', gen_random_uuid(), 'seeded', %s"
            " FROM generate_series(1, %s)",
            (user, hub.clock(), UNREAD),
        )
    quiet(migrated_db, "hub.agent", "hub.notification", "hub.audit")
    for gen in (1, 2):  # the first call of a process imports and plans
        confirm_remote(hub, user, gen)
        took = figures(caplog, "POST", "/v1/me/agents")[0]
    told = "SELECT count(*) FROM hub.notification WHERE recipient_id = %s AND kind = 'agent.account_change'"
    assert rows(hub, told, user) == [(2,)]
    assert took < maximum.DEFAULT_SECONDS
