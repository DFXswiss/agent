"""U-HUB-storage: decision B of 2026-12-14 (KONZEPT E-66 amendment B, ADR-111 addendum B 2026-12-14; migration
`20261214164822_narrow_archives`, `agent_hub.storage.history.NARROWED_BY`).

- the probe of a production release: the whole chain (the drop `20261214104832`, recorded only by #1224's
  `RECORDED_ONLY`, the restore `20261214151831`, this migration and `EMPTIED_BY` of #1256) on a database of
  production's shape (archives, full-copy triggers, rows): the triggers end narrowed, this migration deletes no row,
  and the six archives are empty by `EMPTIED_BY`; no live table is rewritten or scanned, and a second run changes
  nothing and locks no live table. Both orders - this migration in the same run before `EMPTIED_BY`, or late after it
  - end in the same state. Late after `EMPTIED_BY` (production since 2026-12-15) it deletes none of the rows the
  full-copy triggers put into the emptied archives, and the append-only guard stays enabled always. A drop recorded
  by hand ends the same way (without `EMPTIED_BY` it keeps every row); a database that ran the drop before (DEV,
  STG) gets empty archives, narrowed the same way;
- the order: the files rule refuses this migration without the restore's file, `agent-hub migrate` itself does not
  check a `requires` line (it applies an older restore after this migration), so the migration refuses to run before
  the restore;
- per class, a deleted row that must still be archived and one that must not, with a case for every condition of the
  two predicates: the chunks of a checkpoint superseded within its session go, the last checkpoint of each session,
  logs and uploads stay (also an upload older than a complete checkpoint, and a checkpoint followed only by a newer
  log, live or archived, and a chunk of a live object whose ID the archive holds too); a live successor is found
  through the index `context_object_task`, never by reading the live table; no receipt and no nonce is archived; a
  sample its bucket's rollup took in goes (the pass takes in up to the newest receipt of the bucket), a work VM
  sample that did not run, a sample received after the rollup became final (a stalled pass), a sample that committed
  after the pass that read a newer one (the late-commit bound), a sample of another kind's rollup and a sample whose
  own bucket has no rollup stay; a recompute raises `received_through`; rollups are archived as before, with
  `received_through`;
- the trigger's literals match the Python they copy (`rollup.ran`, `BUCKET_SECONDS`); `ran` also accepts a NULL
  state, which `metric_sample.state NOT NULL` never stores, so only this comparison pins that part.
"""

from __future__ import annotations

import shutil
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

import psycopg
import pytest
from psycopg import sql

from agent_hub.db import migrate
from agent_hub.db.migrate import MigrationFileError, compose, load_migrations, run_migrate
from agent_hub.http.nonces import insert_nonce, purge_nonces
from agent_hub.monitoring.rollup import BUCKET_SECONDS, LATE_COMMIT_SECONDS, ROLLUP, bucket_start, ran, roll_up
from agent_hub.storage.classes import ALL_ROLLUPS, LIVE_ROLLUPS, SUPERSEDED, folded
from agent_hub.storage.history import (
    ARCHIVED,
    ARCHIVED_WHEN,
    ARCHIVES_RESTORED_BY,
    EXEMPT,
    KEEP_TABLES,
    NARROWED_BY,
    NOT_ARCHIVED,
    SAMPLES_ENDED_BY,
)
from tests.platform.hub.backup.support import fresh_database
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring.support import insert_sample
from tests.platform.hub.storage import test_emptied_archives as emptied
from tests.platform.hub.storage.support import DEVICE, Store

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
DROPPED_BY = "20261214104832_drop_unneeded_archives"
EMPTIED_BY = "20261215011719_empty_six_archives"
"""#1256 (the owner's decision of 2026-12-15): empties the six archives once; a newer ID than this migration's."""
BULK = ("context_chunk", "attachment_chunk", "outbox_receipt", "metric_sample", "metric_rollup", "request_nonce")
"""The six live tables whose archives the drop removed and the restore created again."""
ARCHIVES = (*(f"{table}_removed" for table in BULK), "context_object_removed", "attachment_object_removed")
ENDED_BY = "20270101210200_metric_sample_archive_ends"
"""Ends the copies of the raw samples later (ADR-3022, `test_sample_archive_ends.py`): the tests here run the chain
without it."""
Connection = psycopg.Connection[Any]
DECISION_B = ("outbox_receipt", "request_nonce")
"""The live tables whose copies this migration ends."""
LIVE_LOCKED = {"context_chunk", "outbox_receipt", "request_nonce", "metric_rollup"}
"""The live tables whose catalog the migration changes on a database with the full-copy triggers."""


def migration(stem: str) -> Any:
    [found] = [item for item in load_migrations() if item.stem == stem]
    return found


def narrowed_text(database: HubDatabase) -> sql.Composed:
    """The migration as the runner composes it for this database."""
    return compose(migration(NARROWED_BY), database.name, database.writer_role)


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
    "functions": sorted(f"{table}_removed" for table in BULK if table not in DECISION_B),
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


def counts(connection: Connection) -> dict[str, int]:
    found: dict[str, int] = {}
    for table in ARCHIVES:
        row = connection.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier("hub", table))).fetchone()
        assert row is not None
        found[table] = int(row[0])
    return found


def observed(owner: Connection, database: HubDatabase) -> tuple[set[str], set[str], set[str]]:
    """Runs the migration in a transaction that is rolled back: the tables it locked, the tables it scanned and the
    tables that got a new file (a rewrite)."""
    before = files(owner)
    scan_count = (
        "SELECT relname::text, COALESCE(seq_scan, 0) + COALESCE(idx_scan, 0) FROM pg_stat_xact_user_tables"
        " WHERE schemaname = 'hub'"
    )
    with owner.transaction(force_rollback=True):
        # the counts of this backend not yet reported are part of the view: the migration's scans are the difference
        start = dict(owner.execute(scan_count).fetchall())
        owner.execute(narrowed_text(database))
        locked = owner.execute(
            "SELECT DISTINCT c.relname::text FROM pg_locks l JOIN pg_class c ON c.oid = l.relation"
            " JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE l.pid = pg_backend_pid() AND n.nspname = 'hub' AND c.relkind = 'r'"
        ).fetchall()
        scans = {name for name, count in owner.execute(scan_count).fetchall() if count > start.get(name, 0)}
        changed = {name for name, node in files(owner).items() if before.get(name) != node}
    return {row[0] for row in locked}, scans, changed


def directory(target: Path, *, leave_out: set[str]) -> Path:
    """The package migrations in `target` without `leave_out` and without every migration that requires one of them,
    itself or through another one; `ENDED_BY` is always left out."""
    out = {ENDED_BY} | leave_out
    while more := {item.stem for item in load_migrations() if out & set(item.requires)} - out:
        out |= more
    target.mkdir(parents=True)
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.stem not in out:
            shutil.copy(path, target / path.name)
    return target


def chain(tmp_path: Path) -> Path:
    """Every package migration but `ENDED_BY`, whose state this module describes."""
    target = tmp_path / "chain"
    return target if target.exists() else directory(target, leave_out=set())


def production(hub_db: HubDatabase, tmp_path: Path) -> None:
    """A database of production's shape before the release: the archives with full-copy triggers and a row in each."""
    previous = directory(tmp_path / "previous", leave_out={DROPPED_BY, ARCHIVES_RESTORED_BY, NARROWED_BY})
    assert run_migrate(hub_db.migrate_env(), directory=previous)[1] == 0
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        full = catalog(owner)
        assert set(full["triggers"]) == {f"{table}.{table}_removed" for table in BULK}
        assert not any(full["triggers"].values())
        for table in ARCHIVES:
            owner.execute(sql.SQL("INSERT INTO {} DEFAULT VALUES").format(sql.Identifier("hub", table)))


def operator_step(hub_db: HubDatabase) -> None:
    """The drop marked applied by hand, never run (the former operator step of #1224's runbook, section 8)."""
    drop = migration(DROPPED_BY)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        owner.execute(
            "INSERT INTO hub.schema_version (version, name, checksum, applied_at) VALUES (%s, %s, %s, now())",
            (drop.version, drop.name, drop.checksum),
        )


# --- the classes ------------------------------------------------------------------------------------------------------


def test_the_classes_of_decision_b() -> None:
    narrow = migration(NARROWED_BY)
    assert ARCHIVES_RESTORED_BY in narrow.requires
    assert DROPPED_BY in narrow.requires
    assert set(NOT_ARCHIVED).isdisjoint(ARCHIVED)
    assert set(ARCHIVED_WHEN) <= set(ARCHIVED)
    assert set(NOT_ARCHIVED) | set(ARCHIVED) >= set(BULK)
    assert {f"{table}_removed" for table in NOT_ARCHIVED} <= set(KEEP_TABLES)
    assert set(NOT_ARCHIVED) == {*DECISION_B, "metric_sample"}
    for table in NOT_ARCHIVED:
        assert EXEMPT[table][0] == "not-archived", table
        assert (NARROWED_BY if table in DECISION_B else ENDED_BY) in EXEMPT[table][1], table
    assert SAMPLES_ENDED_BY == ENDED_BY
    assert "dfx_key_state" in EXEMPT["outbox_receipt"][1]


@pytest.mark.usefixtures("sample_copies")
def test_the_trigger_copies_the_python_it_mirrors(owner: Connection) -> None:
    """The trigger's literals are those of `agent_hub.monitoring.rollup`: the samples that count and the bucket, and the
    pass writes what the trigger compares with."""
    body = sources(owner)["metric_sample_removed"]
    assert ran("OLD") in body
    assert f"EXTRACT(epoch FROM OLD.ts) / {BUCKET_SECONDS}) * {BUCKET_SECONDS})" in body
    assert "OLD.received_at <= r.received_through" in body
    assert "max(s.received_at)" in ROLLUP
    assert "received_through = EXCLUDED.received_through" in ROLLUP


# --- the probe of a production release --------------------------------------------------------------------------------


def recorded_drop(owner: Connection) -> list[tuple[Any, ...]]:
    return owner.execute("SELECT name FROM hub.schema_version WHERE version = 20261214104832").fetchall()


def after_the_release(migrations: list[Any]) -> dict[str, int]:
    """The archive rows of `production` after a release with `migrations`: the six archives are empty when `EMPTIED_BY`
    (#1256, the owner's decision of 2026-12-15) is among them, else every row stays (`agent-hub migrate` records the
    drop without running it, #1224); the object archives keep theirs. This migration deletes no row either way."""
    if EMPTIED_BY not in {item.stem for item in migrations}:
        return dict.fromkeys(ARCHIVES, 1)
    return {**{f"{table}_removed": 0 for table in BULK}, "context_object_removed": 1, "attachment_object_removed": 1}


def test_a_production_release_narrows_the_archives_it_leaves(hub_db: HubDatabase, tmp_path: Path) -> None:
    """This migration arriving late: everything else first - the drop, which `agent-hub migrate` records only (#1224),
    the restore and `EMPTIED_BY`, which empties the six archives - then this older ID alone, which narrows the
    triggers and deletes no row (production, DEV and STG, where `EMPTIED_BY` is applied before this migration
    arrives)."""
    production(hub_db, tmp_path)
    # every migration but this one first, to observe this migration alone on production's catalog
    restored = directory(tmp_path / "restored", leave_out={NARROWED_BY})
    assert run_migrate(hub_db.migrate_env(), directory=restored)[1] == 0
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert recorded_drop(owner) == [("drop_unneeded_archives",)]
        kept = {name: body for name, body in sources(owner).items() if name == "attachment_chunk_removed"}
        before = counts(owner)
        locked, scanned, changed = observed(owner, hub_db)
    assert before == after_the_release(load_migrations(restored))
    assert locked == LIVE_LOCKED | {"context_object_removed", "metric_rollup_removed", "schema_version"}, locked
    assert scanned <= {"context_object_removed", "schema_version"}, scanned
    assert changed == set()
    assert run_migrate(hub_db.migrate_env(), directory=chain(tmp_path)) == (
        f"applied {len(load_migrations(chain(tmp_path)))}",
        0,
    )
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert catalog(owner) == NARROWED
        after = sources(owner)
        assert after["attachment_chunk_removed"] == kept["attachment_chunk_removed"]
        assert counts(owner) == before  # this migration deletes no row
        # idempotent: a second run changes nothing and takes no lock on a live table
        locked, _scanned, changed = observed(owner, hub_db)
        assert locked <= {"context_object_removed", "schema_version"}, locked
        assert changed == set()
        owner.execute(narrowed_text(hub_db))
        assert catalog(owner) == NARROWED
        # the metric archives' functions are replaced again by `20261219200000_disk_series` (#1865), which requires
        # this migration: a rerun of it alone gives them its own body, every other function stays as it was
        later = {"metric_sample_removed", "metric_rollup_removed"}
        assert {k: v for k, v in sources(owner).items() if k not in later} == {
            k: v for k, v in after.items() if k not in later
        }
    assert run_migrate(hub_db.migrate_env(), directory=chain(tmp_path)) == (
        f"unchanged {len(load_migrations(chain(tmp_path)))}",
        0,
    )


def test_a_late_narrowing_keeps_what_the_archives_took_since_the_emptying(hub_db: HubDatabase, tmp_path: Path) -> None:
    """Production since 2026-12-15 (and DEV, STG): the chain up to `EMPTIED_BY` is applied without this migration, and
    the full-copy triggers have refilled the six archives with a few rows. This older ID arrives late: it narrows the
    triggers, deletes none of those rows, leaves the append-only guard of every archive enabled always, and a second
    run is `unchanged`."""
    production(hub_db, tmp_path)
    first = directory(tmp_path / "first", leave_out={NARROWED_BY})
    assert EMPTIED_BY in {path.stem for path in first.glob("*.sql")}
    assert run_migrate(hub_db.migrate_env(), directory=first)[1] == 0
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert counts(owner) == after_the_release(load_migrations(first))
        assert set(catalog(owner)["triggers"]) == {f"{table}.{table}_removed" for table in BULK}
    emptied.fill(hub_db, emptied.ARCHIVES)  # a row in each archive and a live nonce
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        writer.execute("DELETE FROM hub.request_nonce")  # the full-copy trigger copies it
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        refilled = counts(owner)
        guard = emptied.tables(owner, hub_db)["triggers"]
    assert refilled["request_nonce_removed"] >= 2, refilled  # the row of `fill` and the copy of the trigger
    assert all(refilled[f"{table}_removed"] >= 1 for table in BULK), refilled
    assert guard
    assert {row[2] for row in guard} == {"A"}, guard  # enabled always
    count = len(load_migrations(chain(tmp_path)))
    assert run_migrate(hub_db.migrate_env(), directory=chain(tmp_path)) == (
        f"applied {count}",
        0,
    )  # this migration alone, late
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        version = migration(NARROWED_BY).version
        applied = owner.execute("SELECT count(*) FROM hub.schema_version WHERE version = %s", (version,)).fetchone()
        assert applied == (1,)
        assert catalog(owner) == NARROWED
        assert counts(owner) == refilled  # no stored row is deleted
        assert emptied.tables(owner, hub_db)["triggers"] == guard
        emptied.assert_guarded(owner)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        writer.execute(
            "INSERT INTO hub.request_nonce (key_id, nonce, seen_at) VALUES ('platform-root', 'after-narrowing', now())"
        )
        writer.execute("DELETE FROM hub.request_nonce")  # no copy any more
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert counts(owner) == refilled
    assert run_migrate(hub_db.migrate_env(), directory=chain(tmp_path)) == (f"unchanged {count}", 0)


def test_one_run_of_the_whole_chain_narrows_the_archives_it_leaves(hub_db: HubDatabase, tmp_path: Path) -> None:
    """The automatic production release: one `agent-hub migrate` with the drop, the restore and this migration pending
    ends narrowed, with the archive rows of `after_the_release`."""
    production(hub_db, tmp_path)
    assert run_migrate(hub_db.migrate_env(), directory=chain(tmp_path)) == (
        f"applied {len(load_migrations(chain(tmp_path)))}",
        0,
    )
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert catalog(owner) == NARROWED
        assert counts(owner) == after_the_release(load_migrations(chain(tmp_path)))
        assert recorded_drop(owner) == [("drop_unneeded_archives",)]


def test_a_drop_recorded_by_hand_ends_narrowed(hub_db: HubDatabase, tmp_path: Path) -> None:
    """A database whose drop row was inserted by hand (the former operator step of #1224's runbook) never runs the drop
    and ends narrowed; its archive rows are what `EMPTIED_BY` leaves, and without it every row stays."""
    production(hub_db, tmp_path)
    operator_step(hub_db)
    assert run_migrate(hub_db.migrate_env(), directory=chain(tmp_path)) == (
        f"applied {len(load_migrations(chain(tmp_path)))}",
        0,
    )
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert catalog(owner) == NARROWED
        assert counts(owner) == after_the_release(load_migrations(chain(tmp_path)))
        assert recorded_drop(owner) == [("drop_unneeded_archives",)]
    without = directory(tmp_path / "without_emptying", leave_out={EMPTIED_BY})
    with fresh_database() as other:
        production(other, tmp_path / "other")
        operator_step(other)
        assert run_migrate(other.migrate_env(), directory=without)[1] == 0
        with other.connect(other.owner_role, autocommit=True) as owner:
            assert catalog(owner) == NARROWED
            assert counts(owner) == dict.fromkeys(ARCHIVES, 1)


def state(connection: Connection) -> dict[str, Any]:
    """What the two orders must agree on: the archive catalog and functions of this module, the full catalog of the
    six archives and their copy triggers of `test_emptied_archives`, the archive rows and the applied versions."""
    versions = connection.execute("SELECT version, name, checksum FROM hub.schema_version ORDER BY 1").fetchall()
    return {
        "catalog": catalog(connection),
        "sources": sources(connection),
        "counts": counts(connection),
        "versions": versions,
    }


def test_both_orders_with_the_emptying_end_in_the_same_state(hub_db: HubDatabase, tmp_path: Path) -> None:
    """This migration's ID is older than `EMPTIED_BY`'s: one run applies this migration first; a database that applied
    `EMPTIED_BY` before this migration arrived (production, DEV and STG) applies it after. Both end in the same
    state."""
    assert migration(NARROWED_BY).version < migration(EMPTIED_BY).version
    production(hub_db, tmp_path / "one_run")
    assert run_migrate(hub_db.migrate_env(), directory=chain(tmp_path)) == (
        f"applied {len(load_migrations(chain(tmp_path)))}",
        0,
    )
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        one_run = state(owner)
        one_run_tables = emptied.tables(owner, hub_db)
        one_run_live = emptied.live(owner, hub_db)
    with fresh_database() as late:
        production(late, tmp_path / "late")
        first = directory(tmp_path / "late" / "first", leave_out={NARROWED_BY})
        assert EMPTIED_BY in {path.stem for path in first.glob("*.sql")}
        assert run_migrate(late.migrate_env(), directory=first)[1] == 0
        with late.connect(late.owner_role, autocommit=True) as owner:
            assert counts(owner) == after_the_release(load_migrations(chain(tmp_path)))  # emptied before this migration
        assert run_migrate(late.migrate_env(), directory=chain(tmp_path)) == (
            f"applied {len(load_migrations(chain(tmp_path)))}",
            0,
        )  # this migration alone
        with late.connect(late.owner_role, autocommit=True) as owner:
            assert state(owner) == one_run
            assert emptied.tables(owner, late) == one_run_tables
            assert emptied.live(owner, late) == one_run_live
    assert one_run["catalog"] == NARROWED
    assert one_run["counts"] == after_the_release(load_migrations(chain(tmp_path)))


def test_a_database_that_ran_the_drop_ends_narrowed_with_empty_archives(hub_db: HubDatabase, tmp_path: Path) -> None:
    """DEV and STG: the drop ran before the restore existed; the restore creates the archives empty, this migration
    narrows them."""
    production(hub_db, tmp_path)
    dropped = directory(tmp_path / "dropped", leave_out={ARCHIVES_RESTORED_BY, NARROWED_BY})
    assert run_migrate(hub_db.migrate_env(), directory=dropped)[1] == 0
    assert run_migrate(hub_db.migrate_env(), directory=chain(tmp_path)) == (
        f"applied {len(load_migrations(chain(tmp_path)))}",
        0,
    )
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert catalog(owner) == NARROWED
        found = counts(owner)
    assert found == {
        **{f"{table}_removed": 0 for table in BULK},
        "context_object_removed": 1,
        "attachment_object_removed": 1,
    }


@pytest.mark.usefixtures("sample_copies")
def test_the_whole_chain_ends_narrowed(owner: Connection, migrated_db: HubDatabase) -> None:
    """DEV, STG and a fresh database: drop, restore, then this migration."""
    assert catalog(owner) == NARROWED
    version = migration(NARROWED_BY).version
    assert owner.execute("SELECT count(*) FROM hub.schema_version WHERE version = %s", (version,)).fetchone() == (1,)
    locked, _scanned, changed = observed(owner, migrated_db)
    assert locked <= {"context_object_removed", "schema_version"}, locked
    assert changed == set()


# --- the order --------------------------------------------------------------------------------------------------------


def test_the_files_rule_refuses_the_migration_without_the_restore(tmp_path: Path) -> None:
    target = tmp_path / "without_restore"
    target.mkdir()
    for path in MIGRATIONS.glob("*.sql"):
        if path.stem != ARCHIVES_RESTORED_BY:
            shutil.copy(path, target / path.name)
    with pytest.raises(MigrationFileError) as refused:
        load_migrations(target)
    assert refused.value.rule == "requires"


def test_the_runner_applies_a_late_restore_so_the_migration_refuses_to_run_before_it(
    hub_db: HubDatabase, tmp_path: Path
) -> None:
    production(hub_db, tmp_path)
    operator_step(hub_db)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        # the migration itself refuses while the restore is not applied, and changes nothing
        with pytest.raises(psycopg.errors.RaiseException, match="requires 20261214151831_restore_archives"):
            owner.execute(narrowed_text(hub_db))
        assert len(catalog(owner)["triggers"]) == len(BULK)
        # probe of the runner: were this migration recorded without the restore, `agent-hub migrate` would apply the
        # older restore after it (a `requires` line is no order at run time) and bring every full-copy trigger back
        narrow = migration(NARROWED_BY)
        owner.execute(
            "INSERT INTO hub.schema_version (version, name, checksum, applied_at) VALUES (%s, %s, %s, now())",
            (narrow.version, narrow.name, narrow.checksum),
        )
    assert run_migrate(hub_db.migrate_env(), directory=chain(tmp_path))[1] == 0
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert set(catalog(owner)["triggers"]) == {f"{table}.{table}_removed" for table in BULK}


# --- the checkpoints --------------------------------------------------------------------------------------------------


def archived_objects(store: Store) -> set[UUID]:
    return {row[0] for row in store.rows("SELECT DISTINCT object_id FROM hub.context_chunk_removed")}


def delete(store: Store, *objects: UUID) -> None:
    for found in objects:
        store.execute("DELETE FROM hub.context_object WHERE id = %s", found)


def test_only_the_last_checkpoint_of_a_session_keeps_its_chunks(store: Store) -> None:
    first = store.session()
    second = store.session()
    older = store.checkpoint(first)
    other = store.checkpoint(second)  # the last of its session, older than `newer` of another session
    newer = store.checkpoint(first)
    delete(store, older)
    assert archived_objects(store) == set()  # superseded within its session by `newer`
    delete(store, other)
    assert archived_objects(store) == {other}  # a newer checkpoint of another session supersedes nothing
    delete(store, newer)
    assert archived_objects(store) == {other, newer}  # the last checkpoint of its session
    # every removed object keeps its metadata
    assert {row[0] for row in store.rows("SELECT id FROM hub.context_object_removed")} == {older, other, newer}


def test_the_newest_checkpoint_keeps_its_chunks_while_an_older_one_is_live(store: Store) -> None:
    session = store.session()
    store.checkpoint(session)
    newest = store.checkpoint(session)
    delete(store, newest)  # an older checkpoint supersedes nothing
    assert archived_objects(store) == {newest}


def test_a_log_is_no_checkpoint_and_keeps_its_chunks(store: Store) -> None:
    session = store.session()
    log = store.checkpoint(session, kind="log")
    store.checkpoint(session)  # a newer complete checkpoint of the same session
    delete(store, log)
    assert archived_objects(store) == {log}


def test_an_incomplete_newer_object_supersedes_nothing(store: Store) -> None:
    session = store.session()
    older = store.checkpoint(session)
    store.checkpoint(session, state="uploading")  # live, newer, not complete
    delete(store, older)
    assert archived_objects(store) == {older}


def test_an_upload_older_than_a_complete_checkpoint_keeps_its_chunks(store: Store) -> None:
    """Only a complete checkpoint can be superseded (`r.state = 'complete'`): an upload never committed is no
    checkpoint, also when a newer complete one of its session exists."""
    session = store.session()
    upload = store.checkpoint(session, state="uploading")
    store.checkpoint(session)
    delete(store, upload)
    assert archived_objects(store) == {upload}
    # Review 1 of d863f013: the class `checkpoint-superseded` keeps the archived upload as well (`r.state`)
    query = f"SELECT count(*) FROM hub.context_chunk_removed t WHERE t.object_id = %s AND {SUPERSEDED}"
    assert store.rows(query, upload) == [(0,)]


def test_a_newer_log_supersedes_no_checkpoint(store: Store) -> None:
    """Only a newer context checkpoint supersedes (`n.kind = 'context'`), live or archived: a log of the same session
    does not."""
    session = store.session()
    live_case = store.checkpoint(session)
    store.checkpoint(session, kind="log")  # newer, live, complete
    delete(store, live_case)
    assert archived_objects(store) == {live_case}
    other = store.session()
    archived_case = store.checkpoint(other)
    log = store.checkpoint(other, kind="log")  # newer, complete, archived first
    delete(store, log)
    delete(store, archived_case)
    assert archived_objects(store) == {live_case, log, archived_case}


def plan_nodes(plan: dict[str, Any]) -> list[dict[str, Any]]:
    """Every node of a JSON plan."""
    found = [plan]
    for child in plan.get("Plans", []):
        found.extend(plan_nodes(child))
    return found


def live_lookups(owner: Connection, query: str) -> list[dict[str, Any]]:
    """The plan nodes of `query` that read the live `hub.context_object` as the successor `n`, planned with sequential
    scans disabled: a node that can use an index uses it, one that cannot stays a sequential scan."""
    with owner.transaction(force_rollback=True):
        owner.execute("SET LOCAL enable_seqscan = off")
        row = owner.execute(f"EXPLAIN (FORMAT JSON) {query}").fetchone()
    assert row is not None
    nodes = plan_nodes(row[0][0]["Plan"])
    return [node for node in nodes if node.get("Relation Name") == "context_object" and node.get("Alias") == "n"]


def test_a_live_successor_is_found_through_the_task_index(owner: Connection) -> None:
    """Review 1: the chunk trigger looked up a live successor by `session_id`, which no index of `context_object`
    starts with, so it read the whole live table once per deleted chunk. With the session's task it is a lookup of
    `context_object_task (task_id, session_id, id DESC) WHERE state = 'complete'` - in the trigger and in the class
    `checkpoint-superseded`, which share the predicate."""
    body = sources(owner)["context_chunk_removed"]
    condition = body[body.index("IF EXISTS") + len("IF ") : body.index(" THEN")]
    trigger = "SELECT " + condition.replace("OLD.object_id", "'00000000-0000-7000-8000-000000000001'::uuid")
    cleanup = f"SELECT 1 FROM hub.context_chunk_removed t WHERE {SUPERSEDED}"
    for query in (trigger, cleanup):
        [lookup] = live_lookups(owner, query)
        assert lookup["Node Type"] in ("Index Scan", "Index Only Scan"), lookup
        assert lookup["Index Name"] == "context_object_task", lookup
        assert "task_id = r.task_id" in lookup["Index Cond"], lookup
        assert "session_id = r.session_id" in lookup["Index Cond"], lookup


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


OBJECT_COLUMNS = (
    "id, org_id, wg_id, task_id, session_id, author_id, state, chunks, size, epoch, digest, manifest_text, sig,"
    " created_at, updated_at, completed_at, kind"
)


def test_a_chunk_deleted_while_its_object_is_live_is_archived(store: Store) -> None:
    """Only an object that is not live any more can be superseded (`NOT EXISTS ... context_object o WHERE o.id = r.id`,
    trigger and class): no key spans the live table and its archive, so an ID can be live again after its removal (a
    restore, a device uploading under the ID again). A chunk deleted while its object is live is copied, also when an
    archived row of that ID has a newer checkpoint of its session, and the class does not take that copy."""
    session = store.session()
    older = store.checkpoint(session)
    store.checkpoint(session)
    delete(store, older)  # superseded: its metadata is archived, its chunk is not
    assert archived_objects(store) == set()
    store.execute(
        f"INSERT INTO hub.context_object ({OBJECT_COLUMNS}) SELECT {OBJECT_COLUMNS} FROM hub.context_object_removed"
        " WHERE id = %s",
        older,
    )
    store.execute(
        "INSERT INTO hub.context_chunk (object_id, chunk_index, ct, sha256) VALUES (%s, 0, %s, %s)",
        older,
        bytes(8),
        bytes(32),
    )
    store.execute("DELETE FROM hub.context_chunk WHERE object_id = %s", older)  # the object stays live
    assert archived_objects(store) == {older}
    query = f"SELECT count(*) FROM hub.context_chunk_removed t WHERE t.object_id = %s AND {SUPERSEDED}"
    assert store.rows(query, older) == [(0,)]


# --- receipts and nonces ----------------------------------------------------------------------------------------------


def test_no_receipt_and_no_nonce_is_archived(store: Store) -> None:
    store.receipt(1, timedelta(hours=2))
    store.execute("DELETE FROM hub.outbox_receipt")
    assert insert_nonce(store.hub.pool, "platform-root", "old", store.now())
    assert purge_nonces(store.hub.pool, store.now() + timedelta(seconds=601)) == 1
    assert store.count("outbox_receipt") == store.count("request_nonce") == 0
    assert store.count("outbox_receipt_removed") == store.count("request_nonce_removed") == 0


# --- the samples ------------------------------------------------------------------------------------------------------


def rollup(store: Store, kind: str, entity: str, bucket: datetime, received_through: datetime | None) -> None:
    store.execute(
        "INSERT INTO hub.metric_rollup (entity_kind, entity_id, ts, device_id, samples, reachable, state,"
        " received_through) VALUES (%s, %s, %s, %s, 1, true, 'running', %s)",
        kind,
        entity,
        bucket,
        DEVICE,
        received_through,
    )


def device(name: str) -> str:
    """The entity of a device's samples is the device's ID, a UUID the pass's `STEP_FILL` casts (#1234): a test that
    runs `roll_up` names its device by `name` through a UUID of its own."""
    return str(uuid5(NAMESPACE_URL, name))


def archived_samples(store: Store) -> set[str]:
    return {row[0] for row in store.rows("SELECT entity_id FROM hub.metric_sample_removed")}


@pytest.mark.usefixtures("sample_copies")
def test_only_a_sample_no_rollup_took_in_is_archived(store: Store) -> None:
    bucket = store.now().replace(minute=0, second=0, microsecond=0) - timedelta(hours=8)
    taken, through = bucket + timedelta(seconds=30), bucket + timedelta(minutes=10)
    on_time, late = taken + timedelta(seconds=5), through + timedelta(seconds=1)
    session = str(store.session())
    for kind, entity, received in (
        ("device", "rolled", through),
        ("workvm", "stopped", through),
        ("workvm", "late", through),
        ("device", "unknown", None),
        ("session", "other-kind", through),
    ):
        rollup(store, kind, entity, bucket, received)
    insert_sample(store.hub, "device", "rolled", taken, str(DEVICE), received_at=on_time)
    insert_sample(
        store.hub, "workvm", "stopped", taken, str(DEVICE), received_at=on_time, session_id=session, state="stopped"
    )
    insert_sample(store.hub, "workvm", "late", taken, str(DEVICE), received_at=late, session_id=session)
    insert_sample(store.hub, "device", "unknown", taken, str(DEVICE), received_at=on_time)  # rollup before the column
    insert_sample(store.hub, "device", "other-kind", taken, str(DEVICE), received_at=on_time)  # a session's rollup
    insert_sample(store.hub, "device", "unrolled", taken, str(DEVICE), received_at=on_time)
    store.execute("DELETE FROM hub.metric_sample")
    assert archived_samples(store) == {"stopped", "late", "unknown", "other-kind", "unrolled"}
    # rollups are archived as before, with what they took in
    store.execute("DELETE FROM hub.metric_rollup")
    assert store.count("metric_rollup_removed") == 5
    assert store.rows("SELECT received_through FROM hub.metric_rollup_removed WHERE entity_id = 'rolled'") == [
        (through,)
    ]


@pytest.mark.usefixtures("sample_copies")
def test_the_pass_takes_in_up_to_its_newest_receipt(store: Store) -> None:
    """`received_through` is the newest `received_at` of the samples the pass took in (`max`, not the first): both
    samples of the bucket count as taken in, so the sample trigger copies neither."""
    bucket = store.now().replace(minute=0, second=0, microsecond=0) - timedelta(days=1)
    first = bucket + timedelta(seconds=30)
    early, later = first + timedelta(seconds=5), first + timedelta(minutes=2)
    two = device("two")
    insert_sample(store.hub, "device", two, first, str(DEVICE), received_at=later)
    insert_sample(store.hub, "device", two, first + timedelta(seconds=15), str(DEVICE), received_at=early)
    with store.hub.pool.connection() as connection:
        roll_up(connection, bucket + timedelta(minutes=10))
    rows = store.rows("SELECT samples, received_through FROM hub.metric_rollup WHERE entity_id = %s", two)
    assert rows == [(2, later)]
    store.execute("DELETE FROM hub.metric_sample")
    assert store.count("metric_sample_removed") == 0


@pytest.mark.usefixtures("sample_copies")
def test_only_the_rollup_of_the_samples_own_bucket_takes_it_in(store: Store) -> None:
    """Review 1 of d863f013 (`r.ts = <bucket>`): the rollup of an earlier bucket of the same entity, whose
    `received_through` is after the sample's `received_at`, does not take in a sample of a bucket without a rollup."""
    bucket = store.now().replace(minute=0, second=0, microsecond=0) - timedelta(hours=8)
    later = bucket + timedelta(seconds=BUCKET_SECONDS)
    rollup(store, "device", "earlier-only", bucket, later + timedelta(minutes=10))
    insert_sample(
        store.hub,
        "device",
        "earlier-only",
        later + timedelta(seconds=30),
        str(DEVICE),
        received_at=later + timedelta(seconds=40),
    )
    store.execute("DELETE FROM hub.metric_sample")
    assert archived_samples(store) == {"earlier-only"}


@pytest.mark.usefixtures("sample_copies")
def test_a_recompute_raises_what_the_rollup_took_in(store: Store) -> None:
    """Review 1 of d863f013 (`ON CONFLICT ... received_through = EXCLUDED.received_through`): a second pass over a
    bucket that can still be updated takes in a sample that arrived after the first pass and raises `received_through`
    to it, so deleting both samples copies neither."""
    bucket = store.now().replace(minute=0, second=0, microsecond=0) - timedelta(days=1)
    first = bucket + timedelta(seconds=30)
    again = device("again")
    insert_sample(store.hub, "device", again, first, str(DEVICE), received_at=first + timedelta(seconds=5))
    with store.hub.pool.connection() as connection:
        roll_up(connection, bucket + timedelta(minutes=10))
    second_received = bucket + timedelta(minutes=8)
    insert_sample(store.hub, "device", again, first + timedelta(seconds=15), str(DEVICE), received_at=second_received)
    store.execute("UPDATE hub.metric_rollup_cursor SET received_through = %s WHERE id = 1", bucket)
    with store.hub.pool.connection() as connection:
        roll_up(connection, bucket + timedelta(minutes=12))  # the bucket is not final yet: recomputed
    rows = store.rows("SELECT samples, received_through FROM hub.metric_rollup WHERE entity_id = %s", again)
    assert rows == [(2, second_received)]
    store.execute("DELETE FROM hub.metric_sample")
    assert store.count("metric_sample_removed") == 0


def database_clock(store: Store) -> datetime:
    [(found,)] = store.rows("SELECT statement_timestamp()")
    assert isinstance(found, datetime)
    return found


@pytest.mark.usefixtures("sample_copies")
def test_a_sample_committed_after_the_pass_that_read_a_newer_one_is_archived(store: Store) -> None:
    """Review 1 of d863f013: `received_at` is the start of the inserting transaction, not its commit. Sample S starts
    before S2 but commits after the pass that took in S2; that was the last recompute of the bucket, so the next pass
    finds the bucket final, never takes S in and prunes it. `received_through` stays under the pass's late-commit bound
    (its start minus `LATE_COMMIT_SECONDS`, `TAKEN_IN_THROUGH`), so the trigger copies S. The passes run on the hub
    clock (`now`), the bound on the database clock, which also sets `received_at`."""
    clock = database_clock(store)
    bucket = bucket_start(clock - timedelta(hours=6, minutes=55))
    s2_received, s_received = clock - timedelta(seconds=60), clock - timedelta(seconds=120)
    late_commit = device("late-commit")
    insert_sample(
        store.hub, "device", late_commit, bucket + timedelta(seconds=30), str(DEVICE), received_at=s2_received
    )
    with store.hub.pool.connection() as connection:
        roll_up(connection, clock)  # the bucket's last recompute: takes in S2
    [(samples, through)] = store.rows(
        "SELECT samples, received_through FROM hub.metric_rollup WHERE entity_id = %s", late_commit
    )
    assert samples == 1
    assert through <= clock - timedelta(seconds=LATE_COMMIT_SECONDS) + timedelta(seconds=5)
    # S commits now, with the `received_at` of its earlier start
    insert_sample(store.hub, "device", late_commit, bucket + timedelta(seconds=45), str(DEVICE), received_at=s_received)
    with store.hub.pool.connection() as connection:
        roll_up(connection, clock + timedelta(minutes=15))  # the bucket is final: S is not taken in, both are pruned
    assert store.rows("SELECT samples FROM hub.metric_rollup WHERE entity_id = %s", late_commit) == [(1,)]
    assert store.count("metric_sample") == 0
    assert s_received in {row[0] for row in store.rows("SELECT received_at FROM hub.metric_sample_removed")}


@pytest.mark.usefixtures("sample_copies")
def test_a_later_rollup_of_the_bucket_does_not_make_an_archived_sample_taken_in(store: Store) -> None:
    """Review 1 of 19c61ecb: a bucket can have two rollups over its life. Late sample S is copied (rollup X did not take
    it in); X is pruned after 90 days; sample S' of the same bucket arrives and the pass builds rollup X' from S' alone,
    with a later `received_through`. `sample-archive` judges S against X, the rollup live when S was pruned, not
    against X'; so it keeps S. The passes run on the hub clock: bucket + 10 min, + 8 h, + 91 d, + 91 d 5 min."""
    bucket = store.now().replace(minute=0, second=0, microsecond=0) - timedelta(days=200)
    first = bucket + timedelta(seconds=30)
    late = bucket + timedelta(hours=7)
    two_lives = device("two-lives")
    insert_sample(store.hub, "device", two_lives, first, str(DEVICE), received_at=first + timedelta(seconds=5))

    def roll(at: timedelta) -> None:
        store.execute("UPDATE hub.metric_rollup_cursor SET received_through = %s WHERE id = 1", bucket)
        with store.hub.pool.connection() as connection:
            roll_up(connection, bucket + at)

    roll(timedelta(minutes=10))  # rollup X takes in the first sample
    insert_sample(store.hub, "device", two_lives, first + timedelta(seconds=15), str(DEVICE), received_at=late)
    roll(timedelta(hours=8))  # the bucket is final: S is not taken in; both samples are pruned, S is copied
    assert store.rows("SELECT received_at FROM hub.metric_sample_removed WHERE entity_id = %s", two_lives) == [(late,)]
    roll(timedelta(days=91))  # X is pruned into its archive
    again = bucket + timedelta(days=91)
    insert_sample(store.hub, "device", two_lives, first + timedelta(seconds=45), str(DEVICE), received_at=again)
    roll(timedelta(days=91, minutes=5))  # X' from S' alone, pruned with S' in the same pass
    rows = store.rows(
        "SELECT samples, received_through FROM hub.metric_rollup_removed WHERE entity_id = %s ORDER BY removed_seq",
        two_lives,
    )
    assert rows == [(1, first + timedelta(seconds=5)), (1, again)]
    query = "SELECT t.received_at FROM hub.metric_sample_removed t WHERE t.entity_id = %s AND "
    assert store.rows(query + folded(ALL_ROLLUPS), two_lives) == []
    assert store.rows(query + folded(LIVE_ROLLUPS), two_lives) == []


@pytest.mark.usefixtures("sample_copies")
def test_a_sample_a_stalled_pass_never_took_in_is_archived(store: Store) -> None:
    """The case of Review 1: the pass stalls, a sample arrives 5 h 30 after its bucket's start, the next pass runs 7 h
    30 after it - the bucket's rollup is final and keeps it out (`ON CONFLICT ... WHERE ts >= complete`)."""
    bucket = store.now().replace(minute=0, second=0, microsecond=0) - timedelta(days=1)
    first = bucket + timedelta(seconds=30)
    stalled = device("stalled")
    insert_sample(store.hub, "device", stalled, first, str(DEVICE), received_at=first + timedelta(seconds=5))
    with store.hub.pool.connection() as connection:
        roll_up(connection, bucket + timedelta(minutes=10))
    rows = store.rows("SELECT samples, received_through FROM hub.metric_rollup WHERE entity_id = %s", stalled)
    assert rows == [(1, first + timedelta(seconds=5))]
    insert_sample(
        store.hub,
        "device",
        stalled,
        first + timedelta(seconds=15),
        str(DEVICE),
        received_at=bucket + timedelta(hours=5, minutes=30),
    )
    store.execute("UPDATE hub.metric_rollup_cursor SET received_through = %s WHERE id = 1", bucket)
    with store.hub.pool.connection() as connection:
        roll_up(connection, bucket + timedelta(hours=7, minutes=30))  # recomputes, keeps the final rollup, prunes
    assert store.rows("SELECT samples FROM hub.metric_rollup WHERE entity_id = %s", stalled) == [(1,)]
    assert store.count("metric_sample") == 0
    assert store.rows("SELECT received_at FROM hub.metric_sample_removed") == [
        (bucket + timedelta(hours=5, minutes=30),)
    ]
