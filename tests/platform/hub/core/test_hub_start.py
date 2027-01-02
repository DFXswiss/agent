"""The shortcuts of a test hub's start (`tests/platform/hub/hub_start.py`) end where the hub's own start ends."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub import registry
from agent_hub.db.pool import transaction
from agent_hub.jobs import runner
from agent_hub.subscriptions import jobs
from tests.platform.hub import hub_start
from tests.platform.hub.conftest import FixedClock, HubDatabase, HubHarness

Pool = ConnectionPool[psycopg.Connection[Any]]
MARK = "SELECT id, filled_from, filled_to FROM hub.subscription_usage_hour_fill"
SUMS = "SELECT count(*) FROM hub.subscription_usage_hour"
USE = (
    "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot, requests,"
    " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens)"
    " SELECT i, i, i, i, i, %s, 1, 1, 1, 0, 0 FROM (SELECT gen_random_uuid() AS i) one"
)


def _rows(pool: Pool, statement: str) -> list[Any]:
    with transaction(pool) as connection:
        return connection.execute(statement).fetchall()


def _shortcut(pool: Pool, clock: FixedClock) -> bool:
    with transaction(pool) as connection:
        return hub_start.no_hours_left(connection, clock())


def test_without_use_the_mark_is_the_one_the_back_fill_leaves(
    migrated_db: HubDatabase, hub_pool: Pool, clock: FixedClock
) -> None:
    assert jobs.fill_usage_hours(SimpleNamespace(pool=hub_pool, clock=clock)) == 8 * 24
    filled = _rows(hub_pool, MARK)
    assert len(filled) == 1
    assert _shortcut(hub_pool, clock) is False  # a mark stays as it is
    assert _rows(hub_pool, MARK) == filled
    with migrated_db.admin() as admin:  # the hub has no right to delete it
        admin.execute("DELETE FROM hub.subscription_usage_hour_fill")
    assert _shortcut(hub_pool, clock) is True
    assert _rows(hub_pool, MARK) == filled
    assert _rows(hub_pool, SUMS) == [(0,)]
    assert jobs.fill_usage_hours(SimpleNamespace(pool=hub_pool, clock=clock)) == 0


def test_stored_use_is_left_to_the_hubs_own_back_fill(
    migrated_db: HubDatabase, hub_pool: Pool, clock: FixedClock
) -> None:
    with migrated_db.admin() as admin:
        admin.execute("SET session_replication_role = replica")  # no record of a subscription is needed here
        admin.execute(USE, (clock(),))
    assert _shortcut(hub_pool, clock) is False
    assert _rows(hub_pool, MARK) == []
    assert jobs.fill_usage_hours(SimpleNamespace(pool=hub_pool, clock=clock)) == 8 * 24


def test_the_areas_and_the_offsets_are_those_of_the_hub() -> None:
    found = registry.concat_sequences(registry.JOBS)
    for _ in range(2):  # computed, then remembered
        assert hub_start.areas() == hub_start.read_areas() != []
        assert hub_start.offsets(found) == hub_start.spread(found)
    hub_start.areas().clear()
    hub_start.offsets(found)[1].clear()  # a caller's change of its answer reaches no other caller
    assert hub_start.areas() == hub_start.read_areas()
    assert hub_start.offsets(found) == hub_start.spread(found)
    later = [*found[1:], runner.Job("core.test_hub_start", found[0].interval_seconds, lambda _context: None)]
    assert hub_start.offsets(later) == hub_start.spread(later)


def test_only_the_start_takes_them_from_here(hub: HubHarness) -> None:
    del hub  # a started hub
    own = (hub_start.read_areas, hub_start.spread)
    assert (registry.areas, runner._spread) == own
    with hub_start.once_per_process() as started:
        assert (registry.areas, runner._spread) == (hub_start.areas, hub_start.offsets)
        started()
        assert (registry.areas, runner._spread) == own
    with pytest.raises(RuntimeError, match="no start"), hub_start.once_per_process():
        raise RuntimeError("no start")
    assert (registry.areas, runner._spread) == own
