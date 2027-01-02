"""U-HUB-support (timing, ADR-096 section 5, ADR-1191 section 6): `GET /v1/orgs/{org}/support` answers within its
maximum while many changes of the support roster wait, on a real PostgreSQL.

Volume: `ROWS` waiting rows of `support_people_due` with `ORGS` organizations each, all of them failed. A member of the
organization each row names last asks, once in every form that carries `people_pending`; the hub itself measures it."""

from __future__ import annotations

import logging
from datetime import timedelta

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.http import maximum, timing
from tests.platform.hub.agents.test_revocation_timing import figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet

ORGS = 1000
ROWS = 100


@pytest.mark.timing
def test_an_organization_reads_what_it_waits_for_within_the_maximum(
    world: World, migrated_db: HubDatabase, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    draft, now = world.public_org(), world.hub.clock()
    with world.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.support_people_due (id, joined_ids, left_ids, org_ids, failed_ids, at)"
            " SELECT gen_random_uuid(), ARRAY[gen_random_uuid()], '{}', o.ids, o.ids, %s - make_interval(secs => n)"
            " FROM generate_series(1, %s) AS n, (SELECT array_agg(gen_random_uuid()) || %s::uuid AS ids"
            " FROM generate_series(1, %s)) AS o",
            (now, ROWS, draft.id, ORGS - 1),
        )
    quiet(migrated_db, "hub.support_people_due")
    for params in ({}, {"limit": "10"}):
        answer = draft.founder.browser.get(f"/v1/orgs/{draft.id}/support", params=params)
        assert answer.status_code == 200, answer.text
        since = format_time(now - timedelta(seconds=ROWS))
        assert answer.json()["people_pending"] == {"since": since, "failed": True}
        assert figures(caplog, "GET", "/v1/orgs/{org}/support")[0] < maximum.DEFAULT_SECONDS
