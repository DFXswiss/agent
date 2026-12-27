"""F-PR2306: the organizations and the workgroup of a scene (`tests/platform/hub/events/support.py`), which every test
of the auto-merge suites prepares, are stored without a wait for the disk, and as the routes store them."""

from __future__ import annotations

import dataclasses

import pytest

from agent_hub.http import timing
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.events.support import stored_batch, stored_org
from tests.platform.hub.orgs.support import Actor, OrgDraft, World, new_id
from tests.platform.hub.orgs.test_member_spans import no_statement_over_the_budget, slow_flush, waiting_commit

STORED = (
    "SELECT o.private, o.platform_access, o.log_head_seq, o.default_wg = w.id, w.session_vm_cpus,"
    " (SELECT count(*) FROM hub.event e WHERE e.org_id = o.id),"
    " (SELECT count(*) FROM hub.key_wrap k WHERE k.scope_id IN (o.id, o.default_wg, w.id))"
    " FROM hub.org o JOIN hub.wg w ON w.org_id = o.id WHERE o.id = %s ORDER BY 4"
)
"""What an organization and its workgroups are in the projections, without their IDs."""


def with_workgroup(draft: OrgDraft, admin: Actor) -> list[dict[str, object]]:
    """The entry of a new workgroup, pending in `draft`; the wraps of its key."""
    wg = new_id()
    draft.add("wg_create", admin, wg=wg, epoch=1)
    return draft.wraps(admin, "wg", wg, 1, [admin])


@pytest.mark.timing
def test_a_scene_stores_its_organization_without_a_wait_for_the_disk(world: World, migrated_db: HubDatabase) -> None:
    """While a commit that waits for the disk takes over 100 ms, none of the scene's does; what it stored is what the
    same two requests store. It runs alone (`timing`): the slow flush holds the write-ahead log of the whole server, so
    commits of a neighbour would wait for it too."""
    founder = world.user()
    owner = "preparation of a scene"
    assert waiting_commit(migrated_db) > timing.BUDGET_SECONDS
    with slow_flush(migrated_db) as pool, timing.attributed(owner):
        slow = World(dataclasses.replace(world.hub, pool=pool))
        draft = stored_org(slow, founder)
        stored_batch(draft, founder, with_workgroup(draft, founder))
    figures = [item for item in timing.TIMINGS.snapshot().statements if item.owner == f"job {owner}"]
    assert sum(item.count for item in figures if item.shape.text == "COMMIT") >= 2  # the organization, the workgroup
    no_statement_over_the_budget(figures)

    requested = world.public_org()
    response = requested.post(requested.founder, with_workgroup(requested, requested.founder))
    assert response.status_code == 200, response.text
    stored = world.rows(STORED, draft.id)
    assert len(stored) == 2
    assert stored == world.rows(STORED, requested.id)
