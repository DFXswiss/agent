"""U-HUB-storage: the owner's decision of 2026-12-14 (KONZEPT E-66 amendment, ADR-111 addendum 2026-12-14; migration
`20261214104832_drop_unneeded_archives`).

- the migration on the schema before it, with rows in every archive: the six archives of `history.DELETED`, their
  AFTER DELETE triggers and trigger functions are gone; no live table is rewritten (same file), none is scanned, only
  the six live tables are locked, and every row of a live table and of the two kept archives stays;
- from then on a deleted chunk, receipt, sample, rollup or nonce leaves no copy, while a removed checkpoint object still
  moves to `context_object_removed`;
- the catalog check of the leftovers fails when a trigger or an archive is left in place (it is no empty check).
"""

from __future__ import annotations

import shutil
from datetime import timedelta
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql

from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from agent_hub.http.nonces import insert_nonce, purge_nonces
from agent_hub.storage import contexts
from agent_hub.storage.counts import Pruned
from agent_hub.storage.history import ARCHIVED, DELETED, DROPPED_BY, EXEMPT
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.storage.support import DEVICE, Store

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
Connection = psycopg.Connection[Any]


def leftovers(connection: Connection) -> dict[str, list[str]]:
    """What of the dropped archives exists: their tables, the triggers on the live tables that name them, and their
    trigger functions; every list is empty after the migration."""
    names = [f"{table}_removed" for table in DELETED]
    tables = connection.execute(
        "SELECT c.relname::text FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = 'hub' AND c.relname = ANY(%s) ORDER BY 1",
        (names,),
    ).fetchall()
    triggers = connection.execute(
        "SELECT c.relname::text || '.' || t.tgname::text FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid"
        " JOIN pg_namespace n ON n.oid = c.relnamespace JOIN pg_proc p ON p.oid = t.tgfoid"
        " WHERE n.nspname = 'hub' AND NOT t.tgisinternal AND c.relname = ANY(%s) AND p.proname LIKE '%%\\_removed'"
        " ORDER BY 1",
        (list(DELETED),),
    ).fetchall()
    functions = connection.execute(
        "SELECT p.proname::text FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace"
        " WHERE n.nspname = 'hub' AND p.proname = ANY(%s) ORDER BY 1",
        (names,),
    ).fetchall()
    return {
        "tables": [row[0] for row in tables],
        "triggers": [row[0] for row in triggers],
        "functions": [row[0] for row in functions],
    }


NONE_LEFT: dict[str, list[str]] = {"tables": [], "triggers": [], "functions": []}


def _files(connection: Connection) -> dict[str, int]:
    """The file of every table of the schema `hub` (a rewrite gives a table a new one)."""
    rows = connection.execute(
        "SELECT c.relname::text, c.relfilenode FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = 'hub' AND c.relkind = 'r'"
    ).fetchall()
    return {str(name): int(node) for name, node in rows}


def _previous(tmp_path: Path) -> tuple[Path, int]:
    previous = tmp_path / "previous"
    previous.mkdir()
    # the schema right before the drop: without it and without the migrations that build on it
    after = {item.stem for item in load_migrations() if DROPPED_BY in item.requires}
    before = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.stem not in {DROPPED_BY, *after}]
    for path in before:
        shutil.copy(path, previous / path.name)
    return previous, len(before)


def test_the_six_live_tables_are_the_class_deleted_and_two_archives_stay() -> None:
    assert set(DELETED) == {table for table, (kind, _reason) in EXEMPT.items() if kind == "deleted"}
    assert set(ARCHIVED) == {"context_object", "attachment_object"}
    assert set(DELETED).isdisjoint(ARCHIVED)
    assert DROPPED_BY in {item.stem for item in load_migrations()}
    for table in DELETED:
        assert "owner's decision of 2026-12-14" in EXEMPT[table][1], table


def test_the_migration_drops_the_archives_without_touching_a_live_table(hub_db: HubDatabase, tmp_path: Path) -> None:
    previous, count = _previous(tmp_path)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {count}", 0)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert leftovers(owner) == {
            "tables": sorted(f"{table}_removed" for table in DELETED),
            "triggers": sorted(f"{table}.{table}_removed" for table in DELETED),
            "functions": sorted(f"{table}_removed" for table in DELETED),
        }
        for table in (*DELETED, *ARCHIVED):  # a row in every archive, the kept ones as well
            owner.execute(sql.SQL("INSERT INTO {} DEFAULT VALUES").format(sql.Identifier("hub", f"{table}_removed")))
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        # before the migration a removed nonce still moves to its archive
        writer.execute("INSERT INTO hub.request_nonce (key_id, nonce, seen_at) VALUES ('platform-root', 'gone', now())")
        writer.execute("DELETE FROM hub.request_nonce WHERE nonce = 'gone'")
        assert writer.execute("SELECT count(*) FROM hub.request_nonce_removed").fetchone() == (2,)
        writer.execute("INSERT INTO hub.request_nonce (key_id, nonce, seen_at) VALUES ('platform-root', 'live', now())")
    text = (MIGRATIONS / f"{DROPPED_BY}.sql").read_text(encoding="utf-8")
    with hub_db.connect(hub_db.owner_role) as owner:
        files = _files(owner)
        owner.execute(text)
        # inside the migration's transaction: locks only on the six live tables (the dropped archives are gone from
        # the catalog), no scan of any table, and no new file for a table that stays
        locked = owner.execute(
            "SELECT DISTINCT c.relname::text, l.mode FROM pg_locks l JOIN pg_class c ON c.oid = l.relation"
            " JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE l.pid = pg_backend_pid() AND n.nspname = 'hub' AND c.relkind = 'r'"
        ).fetchall()
        scans = owner.execute(
            "SELECT relname::text, COALESCE(seq_scan, 0) + COALESCE(idx_scan, 0) FROM pg_stat_xact_user_tables"
            " WHERE schemaname = 'hub' AND COALESCE(seq_scan, 0) + COALESCE(idx_scan, 0) > 0"
        ).fetchall()
        changed = {name for name, node in _files(owner).items() if files.get(name) != node}
        owner.rollback()
    assert {name for name, _mode in locked} == set(DELETED), locked
    assert scans == []
    assert changed == set()
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert leftovers(owner) == NONE_LEFT
        after = _files(owner)
        assert {name: node for name, node in files.items() if name in after} == after  # no table rewritten
        assert set(files) - set(after) == {f"{table}_removed" for table in DELETED}
        assert owner.execute("SELECT nonce FROM hub.request_nonce").fetchall() == [("live",)]
        for table in ARCHIVED:
            name = sql.Identifier("hub", f"{table}_removed")
            assert owner.execute(sql.SQL("SELECT count(*) FROM {}").format(name)).fetchone() == (1,), table
    assert run_migrate(hub_db.migrate_env()) == (f"unchanged {len(load_migrations())}", 0)


def test_a_deleted_live_row_leaves_no_copy(store: Store, migrated_db: HubDatabase) -> None:
    session = store.session(store.task(closed_days=40))
    gone = store.checkpoint(session, size=10)
    rule = contexts.closed(store.now() - timedelta(days=30))
    assert contexts.delete(store.hub.pool, rule, [gone]) == Pruned(1, 10)
    store.receipt(1, timedelta(hours=2))
    store.sample(timedelta(hours=8))
    store.execute(
        "INSERT INTO hub.metric_rollup (entity_kind, entity_id, ts, device_id, samples, reachable, state)"
        " VALUES ('device', %s, date_trunc('hour', %s::timestamptz), %s, 1, true, 'active')",
        str(DEVICE),
        store.now() - timedelta(days=100),
        DEVICE,
    )
    assert insert_nonce(store.hub.pool, "platform-root", "old", store.now())
    for table in ("outbox_receipt", "metric_sample", "metric_rollup"):
        store.execute(f"DELETE FROM hub.{table}")
    assert purge_nonces(store.hub.pool, store.now() + timedelta(seconds=601)) == 1
    for table in DELETED:
        assert store.count(table) == 0, table
    # the metadata of the removed checkpoint still moves to its archive (the two kept archives receive their rows)
    assert store.rows("SELECT id, size FROM hub.context_object_removed") == [(gone, 10)]
    removed = store.rows(
        "SELECT c.relname::text FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = 'hub' AND c.relkind = 'r' AND c.relname LIKE '%%\\_removed' ORDER BY 1"
    )
    assert removed == [("attachment_object_removed",), ("context_object_removed",)]
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        assert leftovers(owner) == NONE_LEFT


def test_the_leftover_check_finds_a_trigger_or_an_archive_left_in_place(owner: Connection) -> None:
    """Mutation: a migration that left a trigger or an archive would fail the tests above."""
    assert leftovers(owner) == NONE_LEFT
    owner.execute(
        "CREATE TRIGGER outbox_receipt_removed AFTER DELETE ON hub.outbox_receipt"
        " FOR EACH ROW EXECUTE FUNCTION hub.context_object_removed()"
    )
    owner.execute("CREATE TABLE hub.metric_sample_removed (removed_seq bigint PRIMARY KEY)")
    found = leftovers(owner)
    assert found["triggers"] == ["outbox_receipt.outbox_receipt_removed"]
    assert found["tables"] == ["metric_sample_removed"]
