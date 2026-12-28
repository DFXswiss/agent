"""F-PR2306: the helpers with which the subscription tests store their own data hold the wait for the disk in no
statement. The guard (`tests/platform/hub/statement_budget.py`) counts each `COMMIT` on the hub's pool as the hub's, so
one that waited turned the run red whenever the disk of the test machine stalled."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.http import timing
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.login_timing import block
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.events.support import stored_org
from tests.platform.hub.github.support import Studio
from tests.platform.hub.orgs.support import World
from tests.platform.hub.orgs.test_member_spans import no_statement_over_the_budget, slow_flush, waiting_commit
from tests.platform.hub.subscriptions.test_access_occasion import _mark
from tests.platform.hub.subscriptions.test_org_owned import _first_key
from tests.platform.hub.subscriptions.test_org_owned_timing import _mirrors
from tests.platform.hub.subscriptions.test_org_program_manage import _fill
from tests.platform.hub.subscriptions.test_org_program_manage_timing import _addresses, _records
from tests.platform.hub.subscriptions.test_org_program_subscription import KIND
from tests.platform.hub.subscriptions.test_records import _bulk
from tests.platform.hub.subscriptions.test_verdict import _sealed, _store

pytestmark = pytest.mark.timing
OWNER = "preparation of a subscription test"


def test_the_preparation_of_the_subscription_tests_waits_for_the_disk_in_no_statement(
    desk: Any, migrated_db: HubDatabase
) -> None:
    """The whole scene of a desk with an organization of its own, the desk's key epoch, the studio's own statement and
    the stored records, marks and addresses, while a commit that waits for the disk takes over 100 ms."""
    studio = Studio(desk)
    _first_key(studio)
    writer = desk.scene.writer
    sealed = _sealed(desk, writer)
    assert waiting_commit(migrated_db) > timing.BUDGET_SECONDS
    with slow_flush(migrated_db) as pool, timing.attributed(OWNER):
        world = World(dataclasses.replace(desk.hub, pool=pool))
        slow = dataclasses.replace(studio, desk=dataclasses.replace(desk, world=world, keys=dict(desk.keys)))
        Desk.build(world).stranger_device()  # the scene every test starts from, and a device of another organization
        stored_org(world, private=True)
        assert slow.desk.ck(writer, 2)
        slow.execute("UPDATE hub.device SET features = features WHERE id = %s", desk.scene.device.id)
        [further] = _records(slow, KIND, 1)
        _addresses(slow)
        _fill(slow, KIND, 1)
        _bulk(slow.desk, writer, 1)
        _store(slow.desk, writer, sealed)
        _mirrors(slow, further, studio.org)
        _mark(slow.desk, str(uuid7()))
        block(slow.desk, str(uuid7()))
    figures = [item for item in timing.TIMINGS.snapshot().statements if item.owner == f"job {OWNER}"]
    written = [item for item in figures if item.shape.text.startswith(("INSERT", "UPDATE"))]
    assert sum(item.count for item in written) >= 10, "the helpers no longer store on the hub's pool"
    no_statement_over_the_budget(figures)
