"""DR-01 with the membership spans (migration `20261215074814_org_member_span`): right after the migration an org whose
member left and joined again holds only the newest membership, so `rebuild-projections --check` finds a difference
and a restore of its export would fail with `projections`; after the one-time fill `orgs.fill_member_spans` (which the
hub runs at start, before the first request) the check finds none and the export restores."""

from __future__ import annotations

from types import SimpleNamespace

from agent_hub.backup import rebuild
from agent_hub.orgs import jobs
from tests.platform.hub.backup.support import Estate
from tests.platform.hub.backup.test_restore import run as restore
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.test_member_spans import as_migrated, leave_and_rejoin


def check(estate: Estate) -> rebuild.RebuildResult:
    with estate.hub.pool.connection() as connection:
        connection.autocommit = True
        return rebuild.rebuild(connection, estate.hub.config, check=True)


def test_after_the_fill_the_rebuild_check_finds_nothing_and_the_export_restores(
    estate: Estate, target: HubDatabase
) -> None:
    world = estate.scene.world
    # a third org of the estate's hub, whose member left and joined again
    draft = world.public_org()
    member = world.user()
    world.join(draft, member)
    leave_and_rejoin(world, draft, member)
    as_migrated(world)
    # right after the migration: the earlier membership is missing
    assert check(estate).differences == ("org_member_span",)
    assert jobs.fill_member_spans(SimpleNamespace(pool=estate.hub.pool, config=estate.hub.config)) == 3
    assert check(estate).differences == ()
    assert restore(target, [estate.export(draft.id)]).startswith("restored ")
