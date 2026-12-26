"""U-HUB-storage (bounded retention, ADR-3022, migration `20261226200100_bounded_retention`): the archive of removed
context chunks keeps 72 hours (`agent_hub.storage.archive`), the hook and read records of a session 14 days
(`agent_hub.storage.expired`). The rules stand in the database: whoever calls the functions, nothing younger, no other
kind and no other table's row goes, and what leaves `hub.event` is accounted in `event_pruned`."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from functools import reduce
from operator import xor
from uuid import UUID

import psycopg
import pytest

from agent_hub.storage import archive, expired, jobs
from agent_hub.storage.counts import Pruned
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.storage.support import WG, Store

OTHER = UUID("01930037-0000-7000-8000-0000000000a2")
MINUTE = timedelta(minutes=1)


def ago(age: timedelta) -> datetime:
    """A time by the database's clock, which the rules use."""
    return datetime.now(UTC) - age


def removed(database: HubDatabase, age: timedelta, size: int = 10) -> int:
    """A chunk that came into the archive `age` ago, its `removed_seq`."""
    with database.connect(database.owner_role, autocommit=True) as owner:
        row = owner.execute(
            "INSERT INTO hub.context_chunk_removed (removed_at, object_id, chunk_index, ct, sha256)"
            " VALUES (%s, %s, 0, %s, %s) RETURNING removed_seq",
            (ago(age), new_id(), bytes(size), bytes(32)),
        ).fetchone()
    assert row is not None
    return int(row[0])


def archived(store: Store) -> list[int]:
    return [int(row[0]) for row in store.rows("SELECT removed_seq FROM hub.context_chunk_removed ORDER BY 1")]


def kept(store: Store, scope: UUID = WG) -> list[int]:
    return [int(row[0]) for row in store.rows("SELECT scope_seq FROM hub.event WHERE scope_id = %s ORDER BY 1", scope)]


def test_the_database_holds_the_numbers_of_the_modules(store: Store) -> None:
    hours, days = timedelta(hours=archive.KEEP_HOURS), timedelta(days=expired.KEEP_DAYS)
    assert (hours, days) == (timedelta(hours=72), timedelta(days=14))
    assert store.rows(
        "SELECT hub.context_archive_expired(%s), hub.context_archive_expired(%s)",
        ago(hours + MINUTE),
        ago(hours - MINUTE),
    ) == [(True, False)]
    for kind in (*sorted(expired.KINDS), "session.tool", "session.output", "prompt", "workvm.run", "workvm.state"):
        named = kind in expired.KINDS
        assert store.rows(
            "SELECT hub.event_expired(%s, %s), hub.event_expired(%s, %s)",
            kind,
            ago(days + MINUTE),
            kind,
            ago(days - MINUTE),
        ) == [(named, False)], kind


def test_the_archive_loses_its_expired_chunks_oldest_first(store: Store, migrated_db: HubDatabase) -> None:
    old = [removed(migrated_db, timedelta(hours=100 - index), size=10 + index) for index in range(3)]
    young = removed(migrated_db, timedelta(hours=71))
    pool = store.hub.pool
    assert archive.prune(pool, chunks=1, statements=1) == Pruned(1, 10)
    assert archived(store) == [*old[1:], young]
    # a pass ends at the first chunk that is not expired
    assert archive.prune(pool, chunks=2) == Pruned(2, 11 + 12)
    assert archive.prune(pool, chunks=2) == Pruned()
    assert archived(store) == [young]


def test_a_removed_checkpoint_leaves_the_database_and_its_row_stays(store: Store, migrated_db: HubDatabase) -> None:
    """The way of a checkpoint of a closed task: retention, archive, and 72 hours later nothing but the object's row."""
    context = store.hub.app.state.hub
    store.checkpoint(store.session(store.task(closed_days=31)), size=7)
    assert jobs.context_retention(context) == Pruned(1, 7)
    assert len(archived(store)) == 1
    assert jobs.context_archive(context) == Pruned()  # just removed: kept
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        owner.execute("ALTER TABLE hub.context_chunk_removed DISABLE TRIGGER context_chunk_removed_no_change")
        owner.execute("UPDATE hub.context_chunk_removed SET removed_at = now() - interval '73 hours'")
        owner.execute("ALTER TABLE hub.context_chunk_removed ENABLE ALWAYS TRIGGER context_chunk_removed_no_change")
    assert jobs.context_archive(context) == Pruned(1, 7)
    assert archived(store) == []
    assert store.rows("SELECT state, size FROM hub.context_object_removed") == [("complete", 7)]


def test_expired_events_go_and_are_accounted_per_scope(store: Store) -> None:
    old, session = ago(timedelta(days=15)), store.session()
    gone = [
        store.event(session, kind, 20, received_at=old) for kind in ("session.hook", "platform.read", "session.hook")
    ]
    stay = [store.event(session, kind, 20, received_at=old) for kind in ("session.tool", "prompt", "workvm.run")]
    stay.append(store.event(session, "session.hook", 20, received_at=ago(timedelta(days=13))))
    other = store.event(session, "session.hook", 5, scope=OTHER, received_at=old - MINUTE)
    pool = store.hub.pool
    # the oldest first, whatever its scope
    assert expired.prune(pool, store.now(), events=1, statements=1) == Pruned(1, 5)
    assert store.pruned(OTHER) == (1, other, 5)
    assert expired.prune(pool, store.now(), events=2) == Pruned(3, 60)
    assert kept(store) == stay
    assert store.pruned() == (3, reduce(xor, gone), 60)
    assert store.count("event_removed") == 0  # no placeholder
    assert expired.prune(pool, store.now()) == Pruned()


def test_an_event_stays_until_the_audit_job_counted_it(store: Store) -> None:
    old, session = ago(timedelta(days=20)), store.session()
    above = store.event(session, "session.hook", received_at=old, covered=False)
    store.event(session, "session.hook", scope=OTHER, received_at=old + MINUTE)
    # the uncounted one is older and does not hold up the others
    assert expired.prune(store.hub.pool, store.now(), events=1) == Pruned(1, 100)
    assert kept(store) == [above]
    store.cover(WG, above)
    assert expired.prune(store.hub.pool, store.now()) == Pruned(1, 100)
    assert kept(store) == []


def test_nothing_else_leaves_the_two_tables(store: Store, migrated_db: HubDatabase) -> None:
    """The writer has no DELETE; the owner's delete is refused without the setting of exactly this table and, with it,
    for every row the rule does not name; the functions reset the setting."""
    old = store.event(None, "session.hook", received_at=ago(timedelta(days=15)))
    young = store.event(None, "session.hook", received_at=ago(timedelta(days=1)))
    tool = store.event(None, "session.tool", received_at=ago(timedelta(days=15)))
    chunks = [removed(migrated_db, timedelta(hours=100)), removed(migrated_db, timedelta(hours=1))]
    delete_event = "DELETE FROM hub.event WHERE scope_seq = %s"
    delete_chunk = "DELETE FROM hub.context_chunk_removed WHERE removed_seq = %s"
    with psycopg.connect(migrated_db.writer_url, autocommit=True) as writer:
        for setting, statement, key in (
            ("event-expired", delete_event, old),
            ("context-archive", delete_chunk, chunks[0]),
        ):
            writer.execute("SELECT set_config('hub.prune', %s, false)", (setting,))
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                writer.execute(statement, (key,))
    refused = (
        ("", delete_event, old),
        ("context-archive", delete_event, old),
        ("event-expired", delete_event, young),
        ("event-expired", delete_event, tool),
        ("", delete_chunk, chunks[0]),
        ("event-expired", delete_chunk, chunks[0]),
        ("context-archive", delete_chunk, chunks[1]),
        ("context-archive", "UPDATE hub.context_chunk_removed SET ct = NULL WHERE removed_seq = %s", chunks[0]),
    )
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        for setting, statement, key in refused:
            owner.execute("SELECT set_config('hub.prune', %s, false)", (setting,))
            with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
                owner.execute(statement, (key,))
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            owner.execute("TRUNCATE hub.context_chunk_removed")
    with store.hub.pool.connection() as connection, connection.transaction():
        assert connection.execute("SELECT * FROM hub.prune_expired_events(50, now())").fetchone() == (1, 100)
        assert connection.execute("SELECT current_setting('hub.prune', true)").fetchone() == ("",)
        assert connection.execute("SELECT * FROM hub.prune_context_archive(50)").fetchone() == (1, 10)
        assert connection.execute("SELECT current_setting('hub.prune', true)").fetchone() == ("",)
    assert kept(store) == [young, tool]
    assert archived(store) == [chunks[1]]


def test_the_oldest_expired_events_come_from_their_index(store: Store, migrated_db: HubDatabase) -> None:
    """Among many events of other kinds the search reads `event_expiry`, never the table (ADR-1191)."""
    for index in range(3):
        store.event(None, "session.hook", received_at=ago(timedelta(days=15 + index)))
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        owner.execute(
            "INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, author_id, author_kind, kind, ref,"
            " epoch, ts, lh, header_text, ct, sig, size, received_at)"
            " SELECT e.scope_id, 1000 + n, gen_random_uuid(), e.scope, e.org_id, e.wg_id, e.author_id, e.author_kind,"
            " 'session.output', e.ref, e.epoch, e.ts, e.lh, e.header_text, e.ct, e.sig, e.size, e.received_at"
            " FROM (SELECT * FROM hub.event LIMIT 1) e, generate_series(1, 20000) n"
        )
        owner.execute("VACUUM ANALYZE hub.event")
        plan = "\n".join(
            str(row[0])
            for row in owner.execute(
                "EXPLAIN SELECT e.scope_id, e.scope_seq FROM hub.event e JOIN hub.event_audit_cover c"
                " ON c.scope_id = e.scope_id AND e.scope_seq <= c.covered_seq"
                " WHERE e.kind IN ('session.hook', 'platform.read') AND e.received_at < now() - interval '14 days'"
                " ORDER BY e.received_at, e.scope_id, e.scope_seq LIMIT 50"
            )
        )
    assert "event_expiry" in plan
    assert "Seq Scan on event e" not in plan
    assert expired.prune(store.hub.pool, store.now()) == Pruned(3, 300)


def test_the_jobs_log_what_they_removed(
    store: Store, migrated_db: HubDatabase, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="agent_hub.storage")
    context = store.hub.app.state.hub
    assert jobs.context_archive(context) == jobs.event_retention(context) == Pruned()
    assert caplog.messages == []
    removed(migrated_db, timedelta(hours=73), size=12)
    store.event(None, "platform.read", 34, received_at=ago(timedelta(days=15)))
    jobs.context_archive(context)
    jobs.event_retention(context)
    assert caplog.messages == [
        "storage.context_archive chunks=1 bytes=12",
        "storage.event_retention events=1 bytes=34",
    ]


def test_the_archive_is_vacuumed_like_the_live_chunks(store: Store) -> None:
    options = "SELECT c.reloptions, t.reloptions FROM pg_catalog.pg_class c JOIN pg_catalog.pg_class t"
    where = " ON t.oid = c.reltoastrelid WHERE c.oid = %s::regclass"
    assert store.rows(options + where, "hub.context_chunk_removed") == store.rows(options + where, "hub.context_chunk")
