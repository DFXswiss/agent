"""U-HUB-support (timing, ADR-096 section 5, ADR-1191 section 6): `GET /v1/orgs/{org}/support` answers within its
maximum at volume while many changes of the support roster wait, on a real PostgreSQL.

Volume: `RELEASES` releases of the organization and `PEOPLE` support persons (the volume of P-PR3272), `ACTIVE` of them
in support now, the most the contract lets one answer name, and `ROWS` waiting rows of `support_people_due` with `ORGS`
organizations each, all of them failed. A member of the organization each row names last asks, once in every form that
carries `people_pending`; the hub itself measures it. The whole answer, the slower form, comes last:
`scripts/measure_response_time.py` enters the newest answer."""

from __future__ import annotations

import logging
from datetime import timedelta

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.http import maximum, timing
from agent_hub.support.routes import RELEASES_TOTAL_MAX
from tests.platform.hub.agents.test_revocation_timing import figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet

ORGS = 1000
ROWS = 100
RELEASES = 20_000
PEOPLE = 12_000
ACTIVE = 10_000
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
"""A random UUID with the version digit of a UUIDv7 (the contracts accept only those IDs)."""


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
        connection.execute(
            "INSERT INTO hub.support_release (wg_id, org_id, access, granted_seq, granted_at)"
            f" SELECT {V7}, %s, 'read', n, %s - make_interval(secs => n) FROM generate_series(1, %s) AS n",
            (draft.id, now, RELEASES),
        )
        connection.execute(
            "INSERT INTO hub.support_person (user_id, active, name, changed_at)"
            f" SELECT {V7}, n <= %s, 'Person ' || md5(n::text), %s FROM generate_series(1, %s) AS n",
            (ACTIVE, now, PEOPLE),
        )
    quiet(migrated_db, "hub.support_people_due", "hub.support_release", "hub.support_person")
    since = format_time(now - timedelta(seconds=ROWS))
    for params, sizes in (({"limit": "10"}, (10, 10)), ({}, (RELEASES, ACTIVE))):
        answer = draft.founder.browser.get(f"/v1/orgs/{draft.id}/support", params=params)
        assert answer.status_code == 200, answer.text
        body = answer.json()
        assert (len(body["releases"]), len(body["people"])) == sizes
        assert body["people_pending"] == {"since": since, "failed": True}
        if params:
            assert (body["releases_total"], body["people_total"]) == (RELEASES_TOTAL_MAX + 1, ACTIVE)
        assert figures(caplog, "GET", "/v1/orgs/{org}/support")[0] < maximum.DEFAULT_SECONDS
