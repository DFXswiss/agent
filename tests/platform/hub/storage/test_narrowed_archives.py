"""U-HUB-storage: decision B of 2026-12-14 (KONZEPT E-66 amendment B, ADR-111 addendum B 2026-12-14; migration
`20261214164822_narrow_archives`, `agent_hub.storage.history.NARROWED_BY`).

- the migration on the database states of `develop`'s chain: production (the archives with their rows; the operator
  step marks `20261214104832_drop_unneeded_archives` applied, `20261214151831_restore_archives` changes nothing) and
  DEV/STG or any database that ran the whole chain (drop, restore, then this migration); no stored row is removed, no
  live table is rewritten or scanned, and a second run changes nothing and locks no live table;
- per class, a deleted row that must still be archived and one that must not: the chunks of a checkpoint superseded
  within its session go, the last checkpoint of each session, logs and uploads stay; no receipt and no nonce is
  archived; a sample the rollup of its bucket took in goes, a work VM sample that did not run, a late sample and a
  sample without a rollup stay; rollups are archived as before.
"""

from __future__ import annotations

import shutil
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
from psycopg import sql

from agent_hub.db import migrate
from agent_hub.db.migrate import compose, load_migrations, run_migrate
from agent_hub.http.nonces import insert_nonce, purge_nonces
from agent_hub.storage.history import (
    ARCHIVED,
    ARCHIVED_WHEN,
    ARCHIVES_RESTORED_BY,
    EXEMPT,
    KEEP_TABLES,
    NARROWED_BY,
    NOT_ARCHIVED,
)
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring.support import insert_sample
from tests.platform.hub.storage.support import DEVICE, Store

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
DROPPED_BY = "20261214104832_drop_unneeded_archives"
BULK = ("context_chunk", "attachment_chunk", "outbox_receipt", "metric_sample", "metric_rollup", "request_nonce")
"""The six live tables whose archives the drop removed and the restore created again."""
Connection = psycopg.Connection[Any]
LIVE_LOCKED = {"context_chunk", "outbox_receipt", "request_nonce"}
"""The live tables whose triggers the migration changes on a database with the full-copy triggers."""


def narrowed_text(database: HubDatabase) -> sql.Composed:
    """The migration as the runner composes it for this database."""
    [migration] = [item for item in load_migrations() if item.stem == NARROWED_BY]
    return compose(migration, database.name, database.writer_role)


def catalog(connection: Connection) -> dict[str, Any]:
    """The archive triggers on the six live tables (`table.trigger` -> deferred), the archive functions and tables."""
    triggers = connection.execute(
        "SELECT c.relname::text || '.' || t.tgname::text, t.tgdeferrable AND t.tginitdeferred FROM pg_trigger t"
        " JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace n ON n.oid = c.relnamespace"
        " JOIN pg_proc p ON p.oid = t.tgfoid WHERE n.nspname = 'hub' AND NOT t.tgisinternal AND c.relname = ANY(%s)"
        " AND p.proname LIKE '%%\\_removed' ORDER BY 1",
        (list(BULK),),
    ).fetchall()
    names = [f"{table}_removed" for table in BULK]
    functions = connection.execute(
        "SELECT p.proname::text FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace"
        " WHERE n.nspname = 'hub' AND p.proname = ANY(%s) ORDER BY 1",
        (names,),
    ).fetchall()
    tables = connection.execute(
        "SELECT c.relname::text FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = 'hub' AND c.relkind = 'r' AND c.relname = ANY(%s) ORDER BY 1",
        (names,),
    ).fetchall()
    return {
        "triggers": {str(row[0]): bool(row[1]) for row in triggers},
        "functions": [row[0] for row in functions],
        "tables": [row[0] for row in tables],
    }


NARROWED: dict[str, Any] = {
    "triggers": {
        "attachment_chunk.attachment_chunk_removed": False,
        "context_chunk.context_chunk_removed": True,
        "metric_rollup.metric_rollup_removed": False,
        "metric_sample.metric_sample_removed": False,
    },
    "functions": sorted(f"{table}_removed" for table in BULK if table not in NOT_ARCHIVED),
    "tables": sorted(f"{table}_removed" for table in BULK),
}
"""The catalog after the migration: receipts and nonces have no trigger and no function any more, their archives stay;
the chunk trigger waits for the commit."""


def sources(connection: Connection) -> dict[str, str]:
    """The body of every archive function."""
    rows = connection.execute(
        "SELECT p.proname::text, p.prosrc FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace"
        " WHERE n.nspname = 'hub' AND p.proname LIKE '%%\\_removed'"
    ).fetchall()
    return {str(name): str(body) for name, body in rows}


def files(connection: Connection) -> dict[str, int]:
    rows = connection.execute(
        "SELECT c.relname::text, c.relfilenode FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = 'hub' AND c.relkind = 'r'"
    ).fetchall()
    return {str(name): int(node) for name, node in rows}


def observed(owner: Connection, database: HubDatabase) -> tuple[set[str], set[str], set[str]]:
    """Runs the migration in a transaction that is rolled back: the tables it locked, the tables it scanned and the
    tables that got a new file (a rewrite)."""
    before = files(owner)
    with owner.transaction(force_rollback=True):
        owner.execute(narrowed_text(database))
        locked = owner.execute(
            "SELECT DISTINCT c.relname::text FROM pg_locks l JOIN pg_class c ON c.oid = l.relation"
            " JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE l.pid = pg_backend_pid() AND n.nspname = 'hub' AND c.relkind = 'r'"
        ).fetchall()
        scans = owner.execute(
            "SELECT relname::text FROM pg_stat_xact_user_tables"
            " WHERE schemaname = 'hub' AND COALESCE(seq_scan, 0) + COALESCE(idx_scan, 0) > 0"
        ).fetchall()
        changed = {name for name, node in files(owner).items() if before.get(name) != node}
    return {row[0] for row in locked}, {row[0] for row in scans}, changed


def test_the_classes_of_decision_b() -> None:
    [narrow] = [item for item in load_migrations() if item.stem == NARROWED_BY]
    assert ARCHIVES_RESTORED_BY in narrow.requires
    assert DROPPED_BY in narrow.requires
    assert set(NOT_ARCHIVED).isdisjoint(ARCHIVED)
    assert set(ARCHIVED_WHEN) <= set(ARCHIVED)
    assert set(NOT_ARCHIVED) | set(ARCHIVED) >= set(BULK)
    assert {f"{table}_removed" for table in NOT_ARCHIVED} <= set(KEEP_TABLES)
    for table in NOT_ARCHIVED:
        assert EXEMPT[table][0] == "not-archived", table
        assert NARROWED_BY in EXEMPT[table][1], table
    assert "dfx_key_state" in EXEMPT["outbox_receipt"][1]
    assert "did not run" in ARCHIVED_WHEN["metric_sample"]


def test_on_production_the_release_narrows_the_triggers_and_keeps_every_row(
    hub_db: HubDatabase, tmp_path: Path
) -> None:
    # production before the release: the archives with their rows, no drop, no restore, no narrowing
    later = {DROPPED_BY, ARCHIVES_RESTORED_BY, NARROWED_BY}
    later |= {item.stem for item in load_migrations() if later & set(item.requires)}
    previous = tmp_path / "previous"
    previous.mkdir()
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.stem not in later:
            shutil.copy(path, previous / path.name)
    count = len(list(previous.glob("*.sql")))
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {count}", 0)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        full = catalog(owner)
        assert set(full["triggers"]) == {f"{table}.{table}_removed" for table in BULK}
        assert not any(full["triggers"].values())
        kept = {name: body for name, body in sources(owner).items() if name in NARROWED["functions"]}
        for table in (*BULK, "context_object", "attachment_object"):  # a stored row in every archive: none may go
            owner.execute(sql.SQL("INSERT INTO {} DEFAULT VALUES").format(sql.Identifier("hub", f"{table}_removed")))
        locked, scanned, changed = observed(owner, hub_db)
        # the operator step of the runbook hub-storage section 8: the drop is marked applied, it never runs
        [drop] = [item for item in load_migrations() if item.stem == DROPPED_BY]
        owner.execute(
            "INSERT INTO hub.schema_version (version, name, checksum, applied_at) VALUES (%s, %s, %s, now())",
            (drop.version, drop.name, drop.checksum),
        )
    assert locked == LIVE_LOCKED | {"context_object_removed"}, locked
    assert scanned <= {"context_object_removed"}, scanned
    assert changed == set()
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert catalog(owner) == NARROWED
        after = sources(owner)
        assert after["attachment_chunk_removed"] == kept["attachment_chunk_removed"]
        assert after["metric_rollup_removed"] == kept["metric_rollup_removed"]
        for table in (*BULK, "context_object", "attachment_object"):
            name = sql.Identifier("hub", f"{table}_removed")
            assert owner.execute(sql.SQL("SELECT count(*) FROM {}").format(name)).fetchone() == (1,), table
        # idempotent: a second run changes nothing and takes no lock on a live table
        locked, _scanned, changed = observed(owner, hub_db)
        assert locked <= {"context_object_removed"}, locked
        assert changed == set()
        owner.execute(narrowed_text(hub_db))
        assert catalog(owner) == NARROWED
        assert sources(owner) == after
    assert run_migrate(hub_db.migrate_env()) == (f"unchanged {len(load_migrations())}", 0)


def test_the_whole_chain_ends_narrowed(owner: Connection, migrated_db: HubDatabase) -> None:
    """DEV, STG and a release without the operator step: drop, restore, then this migration."""
    assert catalog(owner) == NARROWED
    version = int(NARROWED_BY.split("_", 1)[0])
    assert owner.execute("SELECT count(*) FROM hub.schema_version WHERE version = %s", (version,)).fetchone() == (1,)
    locked, _scanned, changed = observed(owner, migrated_db)
    assert locked <= {"context_object_removed"}, locked
    assert changed == set()
    owner.execute(narrowed_text(migrated_db))
    assert catalog(owner) == NARROWED


def archived_objects(store: Store) -> set[UUID]:
    return {row[0] for row in store.rows("SELECT DISTINCT object_id FROM hub.context_chunk_removed")}


def test_only_the_last_checkpoint_of_a_session_keeps_its_chunks(store: Store) -> None:
    first = store.session()
    second = store.session()
    older = store.checkpoint(first)
    other = store.checkpoint(second)  # the last of its session, older than `newer` of another session
    newer = store.checkpoint(first)
    store.execute("DELETE FROM hub.context_object WHERE id = %s", older)
    assert archived_objects(store) == set()  # superseded within its session by `newer`
    store.execute("DELETE FROM hub.context_object WHERE id = %s", other)
    assert archived_objects(store) == {other}  # a newer checkpoint of another session supersedes nothing
    store.execute("DELETE FROM hub.context_object WHERE id = %s", newer)
    assert archived_objects(store) == {other, newer}  # the last checkpoint of its session
    # every removed object keeps its metadata
    assert {row[0] for row in store.rows("SELECT id FROM hub.context_object_removed")} == {older, other, newer}


def test_one_delete_of_a_whole_session_keeps_only_its_newest_checkpoint(store: Store) -> None:
    session = store.session()
    made = [store.checkpoint(session) for _ in range(3)]
    log = store.checkpoint(session, kind="log")
    upload = store.checkpoint(session, state="uploading")
    store.execute("DELETE FROM hub.context_object WHERE session_id = %s", session)
    assert archived_objects(store) == {made[-1], log, upload}


def test_the_decision_waits_for_the_commit(store: Store) -> None:
    """A chunk deleted before its object in the same transaction is judged with the object removed: the decision does
    not depend on the order of the deletes or of the triggers."""
    session = store.session()
    older = store.checkpoint(session)
    store.checkpoint(session)
    with store.hub.pool.connection() as connection, connection.transaction():
        connection.execute("DELETE FROM hub.context_chunk WHERE object_id = %s", (older,))
        connection.execute("DELETE FROM hub.context_object WHERE id = %s", (older,))
    assert archived_objects(store) == set()


def test_no_receipt_and_no_nonce_is_archived(store: Store) -> None:
    store.receipt(1, timedelta(hours=2))
    store.execute("DELETE FROM hub.outbox_receipt")
    assert insert_nonce(store.hub.pool, "platform-root", "old", store.now())
    assert purge_nonces(store.hub.pool, store.now() + timedelta(seconds=601)) == 1
    assert store.count("outbox_receipt") == store.count("request_nonce") == 0
    assert store.count("outbox_receipt_removed") == store.count("request_nonce_removed") == 0


def test_only_a_sample_no_rollup_took_in_is_archived(store: Store) -> None:
    bucket = store.now().replace(minute=0, second=0, microsecond=0) - timedelta(hours=8)
    taken = bucket + timedelta(seconds=30)
    for entity in ("rolled", "stopped", "late"):
        store.execute(
            "INSERT INTO hub.metric_rollup (entity_kind, entity_id, ts, device_id, samples, reachable, state)"
            " VALUES (%s, %s, %s, %s, 1, true, 'running')",
            "device" if entity == "rolled" else "workvm",
            entity,
            bucket,
            DEVICE,
        )
    on_time, late = taken + timedelta(seconds=5), bucket + timedelta(hours=6, seconds=1)
    session = str(store.session())
    insert_sample(store.hub, "device", "rolled", taken, str(DEVICE), received_at=on_time)
    insert_sample(
        store.hub, "workvm", "stopped", taken, str(DEVICE), received_at=on_time, session_id=session, state="stopped"
    )
    insert_sample(store.hub, "workvm", "late", taken, str(DEVICE), received_at=late, session_id=session)
    insert_sample(store.hub, "device", "unrolled", taken, str(DEVICE), received_at=on_time)
    store.execute("DELETE FROM hub.metric_sample")
    kept = {row[0] for row in store.rows("SELECT entity_id FROM hub.metric_sample_removed")}
    assert kept == {"stopped", "late", "unrolled"}
    # rollups are archived as before
    store.execute("DELETE FROM hub.metric_rollup")
    assert store.count("metric_rollup_removed") == 3
