"""U-HUB-storage: the owner's decision of 2026-12-15 („löschen“, ADR-111 addendum 2026-12-15): migration `EMPTIED_BY`
empties each of the six archives that holds rows, once, by TRUNCATE, and leaves an empty one untouched.

- production as it is (the drop `20261214104832` recorded without running, `20261214151831_restore_archives`
  applied, the archives full, full-copy triggers): the six archives are empty, their old files hold no byte, their
  catalog equals a fresh database's, the append-only guard refuses DELETE and TRUNCATE as before; the object archives
  and every other table keep their rows and files; the copy triggers on the live tables are as the migration found
  them - with `20261214164822_narrow_archives` (#1215) applied before, pending in the same run, or not present;
- DEV and STG: archives that collected rows since the restore are emptied; empty ones are not touched (same files);
- a fresh database: nothing changes; a second run is `unchanged`; a run that fails after it keeps every row;
- the limits (Review 2 of #1256): an append-only trigger of any `*_removed` table, the object archives included, that
  is not enabled always when the last step checks fails the run; the `_no_truncate` trigger of an archive with rows is
  enabled always by the migration itself, whatever its state before, so it never fails the run unless it is missing,
  which fails its `DISABLE TRIGGER`; any other missing trigger is not detected; a missing archive is left out; the
  identity of `removed_seq` goes on where it was.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg import sql

from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from tests.platform.hub.backup.support import fresh_database
from tests.platform.hub.conftest import HubDatabase

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
EMPTIED_BY = "20261215011719_empty_six_archives"
DROP = "20261214104832_drop_unneeded_archives"
RESTORE = "20261214151831_restore_archives"
CREATED_BY = "20261210092541_removed_archives"
NARROW = "20261214164822_narrow_archives"
"""Decision B (#1215): it narrows the copy triggers on the live tables, which `EMPTIED_BY` leaves as it finds them."""
LIVE = ("context_chunk", "attachment_chunk", "outbox_receipt", "metric_sample", "metric_rollup", "request_nonce")
ARCHIVES = tuple(f"{table}_removed" for table in LIVE)
OBJECT_ARCHIVES = ("context_object_removed", "attachment_object_removed")
ENDED_BY = "20270101210200_metric_sample_archive_ends"
"""Ends the copies of the raw samples later (ADR-3022, `test_sample_archive_ends.py`): the tests here run the chain
without it."""
Connection = psycopg.Connection[Any]


def migration(stem: str) -> Any:
    [found] = [item for item in load_migrations() if item.stem == stem]
    return found


def has_narrow() -> bool:
    return (MIGRATIONS / f"{NARROW}.sql").exists()


def directory(target: Path, *, leave_out: set[str]) -> Path:
    """The package migrations in `target` without `leave_out` and without every migration that requires one of them;
    `ENDED_BY` is always left out."""
    out = {ENDED_BY, *leave_out}
    while more := {item.stem for item in load_migrations() if out & set(item.requires)} - out:
        out |= more
    target.mkdir()
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.stem not in out:
            shutil.copy(path, target / path.name)
    return target


def chain(tmp_path: Path) -> Path:
    """Every package migration but `ENDED_BY`, whose state this module describes."""
    target = tmp_path / "chain"
    return target if target.exists() else directory(target, leave_out=set())


def named(rows: list[tuple[Any, ...]], db: HubDatabase) -> list[tuple[Any, ...]]:
    def one(value: Any) -> Any:
        if not isinstance(value, str):
            return value
        return value.replace(db.owner_role, "<owner>").replace(db.writer_role, "<writer>")

    return [tuple(one(value) for value in row) for row in rows]


def tables(connection: Connection, db: HubDatabase) -> dict[str, list[tuple[Any, ...]]]:
    """The catalog of the six archive tables: columns (with identity and default), indexes, their own triggers with
    their state (`A`: enabled always), owner and grants."""
    columns = connection.execute(
        "SELECT c.relname::text, a.attnum, a.attname::text, format_type(a.atttypid, a.atttypmod), a.attnotnull,"
        " a.attidentity::text, pg_get_expr(d.adbin, d.adrelid) FROM pg_attribute a"
        " JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace"
        " LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum"
        " WHERE n.nspname = 'hub' AND c.relname = ANY(%s) AND a.attnum > 0 AND NOT a.attisdropped ORDER BY 1, 2",
        (list(ARCHIVES),),
    ).fetchall()
    indexes = connection.execute(
        "SELECT tablename::text, indexname::text, indexdef FROM pg_indexes"
        " WHERE schemaname = 'hub' AND tablename = ANY(%s) ORDER BY 1, 2",
        (list(ARCHIVES),),
    ).fetchall()
    triggers = connection.execute(
        "SELECT c.relname::text, t.tgname::text, t.tgenabled::text, p.proname::text, t.tgtype FROM pg_trigger t"
        " JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace n ON n.oid = c.relnamespace"
        " JOIN pg_proc p ON p.oid = t.tgfoid"
        " WHERE n.nspname = 'hub' AND NOT t.tgisinternal AND c.relname = ANY(%s) ORDER BY 1, 2",
        (list(ARCHIVES),),
    ).fetchall()
    rights = connection.execute(
        "SELECT c.relname::text, pg_get_userbyid(c.relowner)::text, c.relacl::text FROM pg_class c"
        " JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = 'hub' AND c.relkind = 'r' AND c.relname = ANY(%s) ORDER BY 1",
        (list(ARCHIVES),),
    ).fetchall()
    return {
        "columns": named(columns, db),
        "indexes": named(indexes, db),
        "triggers": named(triggers, db),
        "rights": named(rights, db),
    }


def live(connection: Connection, db: HubDatabase) -> dict[str, list[tuple[Any, ...]]]:
    """The copy triggers on the six live tables and their functions `hub.<table>_removed()`, with their text."""
    triggers = connection.execute(
        "SELECT c.relname::text, t.tgname::text, t.tgenabled::text, t.tgdeferrable, t.tginitdeferred, p.proname::text,"
        " t.tgtype FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace n ON n.oid = c.relnamespace"
        " JOIN pg_proc p ON p.oid = t.tgfoid"
        " WHERE n.nspname = 'hub' AND NOT t.tgisinternal AND c.relname = ANY(%s) AND p.proname = ANY(%s)"
        " ORDER BY 1, 2",
        (list(LIVE), list(ARCHIVES)),
    ).fetchall()
    functions = connection.execute(
        "SELECT p.proname::text, p.prosecdef, p.proconfig::text, p.prosrc, p.proacl::text FROM pg_proc p"
        " JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'hub' AND p.proname = ANY(%s) ORDER BY 1",
        (list(ARCHIVES),),
    ).fetchall()
    return {"triggers": named(triggers, db), "functions": named(functions, db)}


def counts(connection: Connection, names: tuple[str, ...]) -> dict[str, int]:
    found: dict[str, int] = {}
    for table in names:
        row = connection.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier("hub", table))).fetchone()
        assert row is not None
        found[table] = int(row[0])
    return found


def every_table(connection: Connection) -> dict[str, tuple[int, int]]:
    """Per table of the schema `hub`: its rows and its file."""
    rows = connection.execute(
        "SELECT c.relname::text, c.relfilenode FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = 'hub' AND c.relkind = 'r' ORDER BY 1"
    ).fetchall()
    found = counts(connection, tuple(str(name) for name, _node in rows))
    return {str(name): (found[str(name)], int(node)) for name, node in rows}


def archive_files(connection: Connection) -> list[str]:
    """The data files of the six archives, their TOAST tables and every index."""
    rows = connection.execute(
        "SELECT pg_relation_filepath(r.oid) FROM pg_class t JOIN pg_namespace n ON n.oid = t.relnamespace"
        " AND n.nspname = 'hub' JOIN pg_class r ON r.oid = t.oid OR r.oid = t.reltoastrelid"
        " OR r.oid IN (SELECT i.indexrelid FROM pg_index i WHERE i.indrelid IN (t.oid, t.reltoastrelid))"
        " WHERE t.relname = ANY(%s) ORDER BY 1",
        (list(ARCHIVES),),
    ).fetchall()
    return [str(row[0]) for row in rows]


def bytes_on_disk(db: HubDatabase, paths: list[str]) -> int:
    with db.admin() as admin:
        total = 0
        for path in paths:
            row = admin.execute("SELECT (pg_stat_file(%s, true)).size", (path,)).fetchone()
            total += int(row[0] or 0) if row else 0
        return total


def fill(db: HubDatabase, archives: tuple[str, ...]) -> None:
    """A row in each archive of `archives` (one chunk large enough for TOAST) and a live nonce."""
    with db.connect(db.owner_role, autocommit=True) as owner:
        for table in archives:
            owner.execute(sql.SQL("INSERT INTO {} DEFAULT VALUES").format(sql.Identifier("hub", table)))
        if "context_chunk_removed" in archives:
            owner.execute(
                "INSERT INTO hub.context_chunk_removed (ct) SELECT decode(string_agg(md5(random()::text), ''), 'hex')"
                " FROM generate_series(1, 4096)"
            )
    with db.connect(db.writer_role, autocommit=True) as writer:
        writer.execute(
            "INSERT INTO hub.request_nonce (key_id, nonce, seen_at) VALUES ('platform-root', %s, now())"
            " ON CONFLICT DO NOTHING",
            (f"live-{len(archives)}",),
        )


def production(db: HubDatabase, tmp_path: Path, *, pending: set[str]) -> None:
    """Production as it is since its release of 2026-12-15: the schema before #1133 with rows in every archive, then a
    release with the drop and the restore, which recorded the drop without running it; `pending` stays out."""
    before = directory(tmp_path / "before", leave_out={DROP, RESTORE, EMPTIED_BY, NARROW})
    assert run_migrate(db.migrate_env(), directory=before)[1] == 0
    fill(db, (*ARCHIVES, *OBJECT_ARCHIVES))
    released = directory(tmp_path / "released", leave_out={EMPTIED_BY, *pending})
    assert run_migrate(db.migrate_env(), directory=released)[1] == 0
    with db.connect(db.owner_role, autocommit=True) as owner:
        recorded = owner.execute("SELECT count(*) FROM hub.schema_version WHERE version = 20261214104832").fetchone()
        assert recorded == (1,)
        assert counts(owner, ARCHIVES)["context_chunk_removed"] == 2, "the release kept the archive rows"


def dev_and_stg(db: HubDatabase, tmp_path: Path) -> None:
    """DEV and STG: the drop ran before the restore existed, then the restore created the archives again, empty."""
    before = directory(tmp_path / "before", leave_out={DROP, RESTORE, EMPTIED_BY, NARROW})
    assert run_migrate(db.migrate_env(), directory=before)[1] == 0
    fill(db, (*ARCHIVES, *OBJECT_ARCHIVES))
    dropped = directory(tmp_path / "dropped", leave_out={RESTORE, EMPTIED_BY, NARROW})
    assert run_migrate(db.migrate_env(), directory=dropped)[1] == 0
    restored = directory(tmp_path / "restored", leave_out={EMPTIED_BY})
    assert run_migrate(db.migrate_env(), directory=restored)[1] == 0


def assert_guarded(connection: Connection) -> None:
    """The append-only guard refuses UPDATE, DELETE and TRUNCATE on every archive, also for the owner (a row is put in
    each first, so the row trigger fires; everything is rolled back)."""
    with connection.transaction(force_rollback=True):
        for table in ARCHIVES:
            connection.execute(sql.SQL("INSERT INTO {} DEFAULT VALUES").format(sql.Identifier("hub", table)))
        for statement in ("UPDATE {} SET removed_at = removed_at", "DELETE FROM {}", "TRUNCATE {}"):
            for table in ARCHIVES:
                with pytest.raises(psycopg.errors.RaiseException), connection.transaction():
                    connection.execute(sql.SQL(statement).format(sql.Identifier("hub", table)))


@pytest.fixture(scope="module")
def reference(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """The catalog of a fresh database migrated with every file but `EMPTIED_BY`: the six tables and the copy
    triggers as the migrations before it made them (with the narrowing where it is present)."""
    before = directory(tmp_path_factory.mktemp("reference") / "migrations", leave_out={EMPTIED_BY})
    with fresh_database() as db:
        assert run_migrate(db.migrate_env(), directory=before)[1] == 0
        with db.connect(db.owner_role, autocommit=True) as owner:
            assert counts(owner, ARCHIVES) == dict.fromkeys(ARCHIVES, 0)
            return {"tables": tables(owner, db), "live": live(owner, db)}


def test_the_migration_follows_the_chain() -> None:
    emptied = migration(EMPTIED_BY)
    assert {CREATED_BY, DROP, RESTORE} <= set(emptied.requires)
    assert emptied.version > migration(RESTORE).version
    if has_narrow():
        assert emptied.version > migration(NARROW).version


PENDING = [pytest.param(set(), id="narrowing-before-or-absent")]
if has_narrow():
    PENDING.append(pytest.param({NARROW}, id="narrowing-in-the-same-run"))


@pytest.mark.parametrize("pending", PENDING)
def test_production_loses_the_archive_rows_and_keeps_everything_else(
    hub_db: HubDatabase, tmp_path: Path, reference: dict[str, Any], pending: set[str]
) -> None:
    production(hub_db, tmp_path, pending=pending)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        before = every_table(owner)
        found_live = live(owner, hub_db)
        old = archive_files(owner)
    assert bytes_on_disk(hub_db, old) > 64 * 1024
    count = len(load_migrations(chain(tmp_path)))
    assert run_migrate(hub_db.migrate_env(), directory=chain(tmp_path)) == (f"applied {count}", 0)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        after = every_table(owner)
        assert counts(owner, ARCHIVES) == dict.fromkeys(ARCHIVES, 0)
        assert counts(owner, OBJECT_ARCHIVES) == dict.fromkeys(OBJECT_ARCHIVES, 1)
        kept = {name: value for name, value in before.items() if name not in (*ARCHIVES, "schema_version")}
        assert {name: after[name] for name in kept} == kept  # rows and files of every other table
        assert tables(owner, hub_db) == reference["tables"]
        assert live(owner, hub_db) == reference["live"]
        if not pending:
            assert live(owner, hub_db) == found_live  # the copy triggers as the migration found them
        assert set(old).isdisjoint(archive_files(owner))
        assert_guarded(owner)
    assert bytes_on_disk(hub_db, old) == 0
    # a delete after the migration is archived exactly as the copy trigger present says
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        writer.execute("DELETE FROM hub.request_nonce")
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        copies = bool([row for row in live(owner, hub_db)["triggers"] if row[0] == "request_nonce"])
        assert counts(owner, ("request_nonce_removed",)) == {"request_nonce_removed": 1 if copies else 0}
    assert run_migrate(hub_db.migrate_env(), directory=chain(tmp_path)) == (f"unchanged {count}", 0)


def test_dev_and_stg_with_empty_archives_are_not_touched(
    hub_db: HubDatabase, tmp_path: Path, reference: dict[str, Any]
) -> None:
    dev_and_stg(hub_db, tmp_path)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        before = every_table(owner)
        assert counts(owner, ARCHIVES) == dict.fromkeys(ARCHIVES, 0)
    count = len(load_migrations(chain(tmp_path)))
    assert run_migrate(hub_db.migrate_env(), directory=chain(tmp_path)) == (f"applied {count}", 0)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        after = every_table(owner)
        assert {name: after[name] for name in before if name != "schema_version"} == {
            name: value for name, value in before.items() if name != "schema_version"
        }  # the same files: an empty archive is not truncated
        assert tables(owner, hub_db) == reference["tables"]


def test_dev_and_stg_lose_the_rows_taken_since_the_restore(
    hub_db: HubDatabase, tmp_path: Path, reference: dict[str, Any]
) -> None:
    dev_and_stg(hub_db, tmp_path)
    fill(hub_db, ARCHIVES)  # filled again since the restore
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert counts(owner, OBJECT_ARCHIVES) == dict.fromkeys(OBJECT_ARCHIVES, 1)
        found_live = live(owner, hub_db)
    count = len(load_migrations(chain(tmp_path)))
    assert run_migrate(hub_db.migrate_env(), directory=chain(tmp_path)) == (f"applied {count}", 0)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert counts(owner, ARCHIVES) == dict.fromkeys(ARCHIVES, 0)
        assert counts(owner, OBJECT_ARCHIVES) == dict.fromkeys(OBJECT_ARCHIVES, 1)
        assert tables(owner, hub_db) == reference["tables"]
        assert live(owner, hub_db) == found_live
        assert_guarded(owner)
    assert run_migrate(hub_db.migrate_env(), directory=chain(tmp_path)) == (f"unchanged {count}", 0)


def test_a_fresh_database_has_the_catalog_of_before(migrated_db: HubDatabase, reference: dict[str, Any]) -> None:
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        assert counts(owner, ARCHIVES) == dict.fromkeys(ARCHIVES, 0)
        assert tables(owner, migrated_db) == reference["tables"]
        # the copies of the raw samples ended later
        found = live(owner, migrated_db)
        ended = {
            name: [row for row in rows if "metric_sample_removed" in row] for name, rows in reference["live"].items()
        }
        assert all(ended.values())
        assert found == {
            name: [row for row in rows if row not in ended[name]] for name, rows in reference["live"].items()
        }


def test_a_failed_run_keeps_every_archive_row(hub_db: HubDatabase, tmp_path: Path) -> None:
    """One transaction: a migration after this one fails, and the truncates are rolled back with it."""
    production(hub_db, tmp_path, pending=set())
    failing = directory(tmp_path / "failing", leave_out=set())
    (failing / "29991231235959_fails.sql").write_text(
        "-- 29991231235959_fails: a migration that fails after the archives were emptied\nSELECT 1 / 0;\n",
        encoding="utf-8",
    )
    assert run_migrate(hub_db.migrate_env(), directory=failing) == ("failed migrate", 1)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert counts(owner, ARCHIVES)["context_chunk_removed"] == 2
        assert counts(owner, ARCHIVES)["request_nonce_removed"] == 1
        version = migration(EMPTIED_BY).version
        recorded = owner.execute("SELECT count(*) FROM hub.schema_version WHERE version = %s", (version,)).fetchone()
        assert recorded == (0,)
    previous = directory(tmp_path / "previous", leave_out={EMPTIED_BY})
    assert run_migrate(hub_db.migrate_env(), directory=previous)[0].startswith("unchanged")


def applied(connection: Connection) -> bool:
    version = migration(EMPTIED_BY).version
    row = connection.execute("SELECT count(*) FROM hub.schema_version WHERE version = %s", (version,)).fetchone()
    assert row is not None
    return bool(row[0])


@pytest.mark.parametrize(
    ("table", "trigger", "state"),
    [
        pytest.param("context_object_removed", "no_change", sql.SQL("DISABLE"), id="object-archive-disabled"),
        pytest.param("attachment_object_removed", "no_change", sql.SQL("ENABLE"), id="object-archive-origin"),
        pytest.param("context_object_removed", "no_truncate", sql.SQL("ENABLE REPLICA"), id="object-archive-replica"),
        pytest.param("attachment_object_removed", "no_truncate", sql.SQL("DISABLE"), id="object-archive-truncate"),
        pytest.param("metric_rollup_removed", "no_change", sql.SQL("DISABLE"), id="emptied-archive-disabled"),
    ],
)
def test_an_append_only_trigger_not_enabled_always_fails_the_migration(
    hub_db: HubDatabase, tmp_path: Path, table: str, trigger: str, state: sql.SQL
) -> None:
    """The final check of `EMPTIED_BY` reads every append-only trigger of a `*_removed` table of the schema, also of the
    two object archives it does not empty: one it leaves untouched that is not enabled always fails the run, and nothing
    is emptied."""
    production(hub_db, tmp_path, pending=set())
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        owner.execute(
            sql.SQL("ALTER TABLE {} {} TRIGGER {}").format(
                sql.Identifier("hub", table), state, sql.Identifier(f"{table}_{trigger}")
            )
        )
        before = counts(owner, (*ARCHIVES, *OBJECT_ARCHIVES))
    assert run_migrate(hub_db.migrate_env(), directory=chain(tmp_path)) == ("failed migrate", 1)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert counts(owner, (*ARCHIVES, *OBJECT_ARCHIVES)) == before
        assert not applied(owner)


@pytest.mark.parametrize(
    "state",
    [
        pytest.param(sql.SQL("DISABLE"), id="disabled"),
        pytest.param(sql.SQL("ENABLE"), id="origin"),
        pytest.param(sql.SQL("ENABLE REPLICA"), id="replica"),
    ],
)
def test_the_truncate_trigger_of_an_archive_it_empties_is_enabled_always_whatever_it_was(
    hub_db: HubDatabase, tmp_path: Path, state: sql.SQL
) -> None:
    """For an archive with rows the migration disables `<archive>_no_truncate` and enables it always again before its
    last step, so a trigger that was not enabled always before does not fail the run: it is enabled always
    afterwards."""
    production(hub_db, tmp_path, pending=set())
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert counts(owner, ("context_chunk_removed",)) == {"context_chunk_removed": 2}
        owner.execute(
            sql.SQL("ALTER TABLE hub.context_chunk_removed {} TRIGGER context_chunk_removed_no_truncate").format(state)
        )
    count = len(load_migrations(chain(tmp_path)))
    assert run_migrate(hub_db.migrate_env(), directory=chain(tmp_path)) == (f"applied {count}", 0)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert applied(owner)
        assert counts(owner, ARCHIVES) == dict.fromkeys(ARCHIVES, 0)
        row = owner.execute(
            "SELECT tgenabled::text FROM pg_trigger WHERE tgrelid = 'hub.context_chunk_removed'::regclass"
            " AND tgname = 'context_chunk_removed_no_truncate'"
        ).fetchone()
        assert row == ("A",)


def test_a_missing_truncate_trigger_of_an_archive_with_rows_fails_the_migration(
    hub_db: HubDatabase, tmp_path: Path
) -> None:
    """The migration disables `<archive>_no_truncate` of an archive with rows by its name: when that trigger is missing,
    its `ALTER TABLE ... DISABLE TRIGGER` fails the run, and nothing is emptied."""
    production(hub_db, tmp_path, pending=set())
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        owner.execute("DROP TRIGGER context_chunk_removed_no_truncate ON hub.context_chunk_removed")
        before = counts(owner, ARCHIVES)
    assert run_migrate(hub_db.migrate_env(), directory=chain(tmp_path)) == ("failed migrate", 1)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert counts(owner, ARCHIVES) == before
        assert not applied(owner)


def test_a_missing_archive_is_left_out(hub_db: HubDatabase, tmp_path: Path) -> None:
    """An archive that does not exist is skipped (`to_regclass` is NULL); the others are emptied."""
    production(hub_db, tmp_path, pending=set())
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        owner.execute("DROP TABLE hub.request_nonce_removed")
    count = len(load_migrations(chain(tmp_path)))
    assert run_migrate(hub_db.migrate_env(), directory=chain(tmp_path)) == (f"applied {count}", 0)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        present = tuple(table for table in ARCHIVES if table != "request_nonce_removed")
        assert counts(owner, present) == dict.fromkeys(present, 0)
        assert counts(owner, OBJECT_ARCHIVES) == dict.fromkeys(OBJECT_ARCHIVES, 1)
        row = owner.execute("SELECT to_regclass('hub.request_nonce_removed')").fetchone()
        assert row == (None,)
        assert applied(owner)


def identities(connection: Connection) -> dict[str, int | None]:
    """Per archive: the `last_value` of the identity sequence of `removed_seq` (None before its first value)."""
    found: dict[str, int | None] = {}
    for table in ARCHIVES:
        row = connection.execute(
            "SELECT s.last_value FROM pg_sequences s"
            " WHERE format('%%I.%%I', s.schemaname, s.sequencename)::regclass"
            " = pg_get_serial_sequence(%s, 'removed_seq')::regclass",
            (f"hub.{table}",),
        ).fetchone()
        assert row is not None
        found[table] = None if row[0] is None else int(row[0])
    return found


def highest(connection: Connection, table: str) -> int:
    row = connection.execute(sql.SQL("SELECT max(removed_seq) FROM {}").format(sql.Identifier("hub", table))).fetchone()
    assert row is not None
    assert row[0] is not None
    return int(row[0])


def test_the_emptying_keeps_the_identity_of_each_archive(hub_db: HubDatabase, tmp_path: Path) -> None:
    """`TRUNCATE` keeps the identity (no `RESTART IDENTITY`): the sequence of `removed_seq` stays where it was, so a row
    archived after the emptying never gets the `removed_seq` of a deleted one."""
    production(hub_db, tmp_path, pending=set())
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        before = identities(owner)
        last = {table: highest(owner, table) for table in ARCHIVES}
    count = len(load_migrations(chain(tmp_path)))
    assert run_migrate(hub_db.migrate_env(), directory=chain(tmp_path)) == (f"applied {count}", 0)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert counts(owner, ARCHIVES) == dict.fromkeys(ARCHIVES, 0)
        assert identities(owner) == before
        for table in ARCHIVES:
            owner.execute(sql.SQL("INSERT INTO {} DEFAULT VALUES").format(sql.Identifier("hub", table)))
            assert highest(owner, table) == last[table] + 1


@pytest.mark.parametrize("table", ["context_object_removed", "request_nonce_removed"])
def test_a_missing_append_only_trigger_is_not_detected(hub_db: HubDatabase, tmp_path: Path, table: str) -> None:
    """The limit of the final check: it reads the triggers that exist, so a dropped `<table>_no_change` passes it and
    the migration applies (the runbook's check before the release looks for it, hub-storage.md section 8)."""
    production(hub_db, tmp_path, pending=set())
    trigger = f"{table}_no_change"
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        owner.execute(sql.SQL("DROP TRIGGER {} ON {}").format(sql.Identifier(trigger), sql.Identifier("hub", table)))
    count = len(load_migrations(chain(tmp_path)))
    assert run_migrate(hub_db.migrate_env(), directory=chain(tmp_path)) == (f"applied {count}", 0)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert applied(owner)
        assert counts(owner, ARCHIVES) == dict.fromkeys(ARCHIVES, 0)
        row = owner.execute(
            "SELECT count(*) FROM pg_trigger WHERE tgrelid = %s::regclass AND tgname = %s", (f"hub.{table}", trigger)
        ).fetchone()
        assert row == (0,)
