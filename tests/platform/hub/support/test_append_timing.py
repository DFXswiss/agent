"""U-HUB-support (timing, ADR-096 section 3, ADR-1191 section 6): an append to the log of an organization that released
many workgroups to support answers within the maximum, on a real PostgreSQL.

Volume: `WORKGROUPS` workgroups released to support, the key of each wrapped to `WRAPS` recipients more that are no
readers. Every append derives the rotations they owe from these wraps (`agent_hub.support.store.owed`)."""

from __future__ import annotations

import logging
import uuid

import pytest

from agent_hub.http import maximum, timing
from tests.platform.hub.agents.test_revocation_timing import figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import World, new_id
from tests.platform.hub.quiet import quiet
from tests.platform.hub.seeding import storing
from tests.platform.hub.support.conftest import Roots

WORKGROUPS = 100
WRAPS = 100


@pytest.mark.timing
@pytest.mark.timeout(600)
def test_an_append_with_many_releases_answers_within_the_maximum(
    world: World, roots: Roots, migrated_db: HubDatabase, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    person = world.user()
    roots.support(person)
    draft = world.public_org()
    admin, wgs = draft.founder, [draft.default_wg]
    for _ in range(WORKGROUPS - 1):
        wgs.append(new_id())
        draft.add("wg_create", admin, wg=wgs[-1], epoch=1)
        draft.append(admin, draft.wraps(admin, "wg", wgs[-1], 1, [admin]))
    for wg in wgs:
        draft.add("support_grant", admin, wg=wg, access="read")
        info = draft.event(admin, "support.info", scope="wg", scope_id=wg, wg=wg)
        draft.append(admin, draft.wraps(admin, "wg", wg, 1, [person]), [info])
    with storing(world.hub.pool) as connection:
        connection.execute(
            "INSERT INTO hub.key_wrap (scope, scope_id, epoch, recipient_id, wrap, wrapped_by, sig, created_at)"
            " SELECT 'wg', w.id, 1, gen_random_uuid(), sha512('wrap'), %s, sha512('sig'), %s"
            " FROM unnest(%s::uuid[]) AS w(id), generate_series(1, %s)",
            (admin.id, world.hub.clock(), wgs, WRAPS),
        )
    quiet(migrated_db, "hub.key_wrap", "hub.support_release", "hub.membership_entry", "hub.wg", "hub.audit")
    for _ in range(2):  # the first call of a process imports and plans
        draft.add("wg_create", admin, wg=(wg := new_id()), epoch=1)
        response = draft.post(admin, draft.wraps(admin, "wg", wg, 1, [admin]))
        assert response.status_code == 200, response.text
        took = figures(caplog, "POST", "/v1/orgs/{org}/log")[0]
    ((pending,),) = world.rows("SELECT rotation_pending FROM hub.org WHERE id = %s", uuid.UUID(draft.id))
    assert {item["scope_id"] for item in pending} == set(wgs)
    assert took < maximum.DEFAULT_SECONDS
