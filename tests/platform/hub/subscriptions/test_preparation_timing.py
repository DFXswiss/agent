"""F-PR2306: the helpers with which the subscription tests store their own data hold the wait for the disk in no
statement. The guard (`tests/platform/hub/statement_budget.py`) counts each `COMMIT` on the hub's pool as the hub's, so
one that waited turned the run red whenever the disk of the test machine stalled.

The test marked `timing` measures it with a commit that waits `FLUSH_SECONDS`. The test of every run (ADR-3753) runs the
same helpers and asks the server before each `COMMIT` whether that commit waits for the disk; it judges no time."""

from __future__ import annotations

import contextlib
import dataclasses
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_core.record.connection import parse_connection_string
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import open_pool
from agent_hub.http import timing
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.login_timing import block
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.events.support import stored_org
from tests.platform.hub.github.support import Studio
from tests.platform.hub.orgs.support import World
from tests.platform.hub.orgs.test_member_spans import (
    FLUSH_SECONDS,
    no_statement_waited_for_the_flush,
    slow_flush,
    waiting_commit,
)
from tests.platform.hub.subscriptions.test_access_occasion import _mark
from tests.platform.hub.subscriptions.test_org_owned import _first_key
from tests.platform.hub.subscriptions.test_org_owned_timing import _mirrors
from tests.platform.hub.subscriptions.test_org_program_manage import _fill
from tests.platform.hub.subscriptions.test_org_program_manage_timing import _addresses, _further
from tests.platform.hub.subscriptions.test_org_program_subscription import KIND
from tests.platform.hub.subscriptions.test_records import _bulk
from tests.platform.hub.subscriptions.test_verdict import _sealed, _store

Pool = ConnectionPool[psycopg.Connection[Any]]
OWNER = "preparation of a subscription test"
WAITS = (
    b"SELECT pg_catalog.pg_current_xact_id_if_assigned() IS NOT NULL,"
    b" pg_catalog.current_setting('synchronous_commit') <> 'off'"
)
"""Whether the open transaction wrote something, and whether its commit waits for the disk."""


def _prepared(desk: Any, opened: contextlib.AbstractContextManager[Pool]) -> list[timing.StatementFigures]:
    """The hub's figures of the statements of the whole scene, stored through the pool `opened`: a desk with an
    organization of its own, the desk's key epoch, the studio's own statement and the stored records, marks and
    addresses."""
    studio = Studio(desk)
    _first_key(studio)
    writer = desk.scene.writer
    sealed = _sealed(desk, writer)
    with opened as pool, timing.attributed(OWNER):
        world = World(dataclasses.replace(desk.hub, pool=pool))
        slow = dataclasses.replace(studio, desk=dataclasses.replace(desk, world=world, keys=dict(desk.keys)))
        Desk.build(world).stranger_device()  # the scene every test starts from, and a device of another organization
        stored_org(world, private=True)
        assert slow.desk.ck(writer, 2)
        slow.execute("UPDATE hub.device SET features = features WHERE id = %s", desk.scene.device.id)
        [further] = _further(slow, KIND, 1)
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
    return figures


@contextlib.contextmanager
def _asked(database: HubDatabase, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Pool, list[bool]]]:
    """A pool of one connection of the hub's writer, and for each `COMMIT` of the preparation (`OWNER`, never one of a
    route its scene calls) that ends a transaction that wrote, whether it waits for the disk, as the server says right
    before it."""
    commits: list[bool] = []
    send = timing.TimedConnection._exec_command

    def asking(self: timing.TimedConnection, command: Any, *args: Any, **options: Any) -> Any:
        owner = timing.CURRENT.get()
        if command == b"COMMIT" and owner is not None and owner.route == OWNER:
            told = self.pgconn.exec_(WAITS)
            wrote, waits = told.get_value(0, 0), told.get_value(0, 1)
            assert {wrote, waits} <= {b"t", b"f"}, told.error_message
            if wrote == b"t":
                commits.append(waits == b"t")
        return (yield from send(self, command, *args, **options))

    pool = open_pool(parse_connection_string(database.writer_url), min_size=1, max_size=1)
    try:
        with monkeypatch.context() as patched:
            patched.setattr(timing.TimedConnection, "_exec_command", asking)
            yield pool, commits
    finally:
        pool.close()


def test_no_commit_of_the_preparation_of_the_subscription_tests_waits_for_the_disk(
    desk: Any, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _asked(migrated_db, monkeypatch) as (pool, commits):
        with timing.attributed(OWNER), pool.connection() as connection:
            connection.execute("SELECT pg_catalog.pg_logical_emit_message(true, 'test', 'a write that waits')")
        assert commits == [True], "a commit that waits is not seen"
        commits.clear()
        _prepared(desk, contextlib.nullcontext(pool))
        assert len(commits) >= 10, "the helpers no longer commit on the hub's pool"
        assert not any(commits), commits


@pytest.mark.timing
def test_the_preparation_of_the_subscription_tests_waits_for_the_disk_in_no_statement(
    desk: Any, migrated_db: HubDatabase
) -> None:
    """The same while a commit that waits for the disk takes over `FLUSH_SECONDS`."""
    assert waiting_commit(migrated_db) > FLUSH_SECONDS
    no_statement_waited_for_the_flush(_prepared(desk, slow_flush(migrated_db)))
