"""U-HUB-storage: the owner's decision of 2026-12-15 („löschen“, ADR-111 addendum 2026-12-15): migration `EMPTIED_BY`
deletes every row of the six archives once and leaves them empty, with the catalog of their tables as
`20261210092541_removed_archives` made them.

- production as it is (the drop `20261214104832` recorded without running, `20261214151831_restore_archives` applied,
  the archives full, full-copy triggers): after `agent-hub migrate` the six archives are empty, their old files hold no
  byte, their tables have the catalog of a fresh database; the object archives and every other table keep their rows
  and their files; the copy triggers on the live tables and their functions are as the migration found them - with
  `20261214164822_narrow_archives` (#1215) applied before, pending in the same run, or not present at all;
- DEV and STG (the drop ran, the restore applied, the archives filled again): the rows taken since go too;
- a fresh database: the six archives empty with the same catalog; a second run changes nothing;
- a run that fails after this migration rolls it back: every archive row is still there;
- an archive with a column the migration does not know stops it before anything changes.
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
from agent_hub.storage.history import ARCHIVES_EMPTIED_BY
from tests.platform.hub.backup.support import fresh_database
from tests.platform.hub.conftest import HubDatabase

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
EMPTIED_BY = ARCHIVES_EMPTIED_BY
DROP = "20261214104832_drop_unneeded_archives"
RESTORE = "20261214151831_restore_archives"
CREATED_BY = "20261210092541_removed_archives"
NARROW = "20261214164822_narrow_archives"
"""Decision B (#1215): it narrows the copy triggers on the live tables, which `EMPTIED_BY` leaves as it finds them."""
LIVE = ("context_chunk", "attachment_chunk", "outbox_receipt", "metric_sample", "metric_rollup", "request_nonce")
ARCHIVES = tuple(f"{table}_removed" for table in LIVE)
OBJECT_ARCHIVES = ("context_object_removed", "attachment_object_removed")
Connection = psycopg.Connection[Any]


def migration(stem: str) -> Any:
    [found] = [item for item in load_migrations() if item.stem == stem]
    return found


def has_narrow() -> bool:
    return (MIGRATIONS / f"{NARROW}.sql").exists()


def directory(target: Path, *, leave_out: set[str]) -> Path:
    """The package migrations in `target` without `leave_out` and without every migration that requires one of them."""
    out = set(leave_out)
    while True:
        more = out | {item.stem for item in load_migrations() if out & set(item.requires)}
        if more == out:
            break
        out = more
    target.mkdir()
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.stem not in out:
            shutil.copy(path, target / path.name)
    return target


def named(rows: list[tuple[Any, ...]], db: HubDatabase) -> list[tuple[Any, ...]]:
    def one(value: Any) -> Any:
        if not isinstance(value, str):
            return value
        return value.replace(db.owner_role, "<owner>").replace(db.writer_role, "<writer>")

    return [tuple(one(value) for value in row) for row in rows]


def tables(connection: Connection, db: HubDatabase) -> dict[str, list[tuple[Any, ...]]]:
    """The catalog of the six archive TABLES: columns (with identity and default), indexes, their own triggers with
    their state, owner and grants."""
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
        assert owner.execute("SELECT count(*) FROM hub.schema_version WHERE version = 20261214104832").fetchone() == (
            1,
        )
        assert counts(owner, ARCHIVES)["context_chunk_removed"] == 2, "the release kept the archive rows"


@pytest.fixture(scope="module")
def reference(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """The catalog of a fresh database migrated with every file but `EMPTIED_BY`: the six tables as the migrations
    before it made them (also with `received_through` of the narrowing where it is present), and the copy triggers."""
    before = directory(tmp_path_factory.mktemp("reference") / "migrations", leave_out={EMPTIED_BY})
    with fresh_database() as db:
        assert run_migrate(db.migrate_env(), directory=before)[1] == 0
        with db.connect(db.owner_role, autocommit=True) as owner:
            assert counts(owner, ARCHIVES) == dict.fromkeys(ARCHIVES, 0)
            return {"tables": tables(owner, db), "live": live(owner, db)}


def test_the_migration_requires_the_chain_it_follows() -> None:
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
    count = len(load_migrations())
    assert run_migrate(hub_db.migrate_env()) == (f"applied {count}", 0)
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
        applied = owner.execute(
            "SELECT count(*) FROM hub.schema_version WHERE version = %s", (migration(EMPTIED_BY).version,)
        ).fetchone()
        assert applied == (1,)
    assert bytes_on_disk(hub_db, old) == 0
    # a delete after the migration is archived exactly as the copy trigger present says
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        writer.execute("DELETE FROM hub.request_nonce")
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        copies = bool([row for row in live(owner, hub_db)["triggers"] if row[0] == "request_nonce"])
        assert counts(owner, ("request_nonce_removed",)) == {"request_nonce_removed": 1 if copies else 0}
    assert run_migrate(hub_db.migrate_env()) == (f"unchanged {count}", 0)


def test_dev_and_stg_lose_the_rows_taken_since_the_restore(
    hub_db: HubDatabase, tmp_path: Path, reference: dict[str, Any]
) -> None:
    before = directory(tmp_path / "before", leave_out={DROP, RESTORE, EMPTIED_BY, NARROW})
    assert run_migrate(hub_db.migrate_env(), directory=before)[1] == 0
    fill(hub_db, (*ARCHIVES, *OBJECT_ARCHIVES))
    dropped = directory(tmp_path / "dropped", leave_out={RESTORE, EMPTIED_BY, NARROW})  # the drop ran (#1133)
    assert run_migrate(hub_db.migrate_env(), directory=dropped)[1] == 0
    restored = directory(tmp_path / "restored", leave_out={EMPTIED_BY})
    assert run_migrate(hub_db.migrate_env(), directory=restored)[1] == 0
    fill(hub_db, ARCHIVES)  # filled again since the restore
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert counts(owner, ARCHIVES)["metric_sample_removed"] == 1
        assert counts(owner, OBJECT_ARCHIVES) == dict.fromkeys(OBJECT_ARCHIVES, 1)
        found_live = live(owner, hub_db)
    count = len(load_migrations())
    assert run_migrate(hub_db.migrate_env()) == (f"applied {count}", 0)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert counts(owner, ARCHIVES) == dict.fromkeys(ARCHIVES, 0)
        assert counts(owner, OBJECT_ARCHIVES) == dict.fromkeys(OBJECT_ARCHIVES, 1)
        assert tables(owner, hub_db) == reference["tables"]
        assert live(owner, hub_db) == found_live
    assert run_migrate(hub_db.migrate_env()) == (f"unchanged {count}", 0)


def test_a_fresh_database_has_the_six_archives_empty(migrated_db: HubDatabase, reference: dict[str, Any]) -> None:
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as owner:
        assert counts(owner, ARCHIVES) == dict.fromkeys(ARCHIVES, 0)
        assert tables(owner, migrated_db) == reference["tables"]
        assert live(owner, migrated_db) == reference["live"]


def test_a_failed_release_keeps_every_archive_row(hub_db: HubDatabase, tmp_path: Path) -> None:
    """One transaction: a migration after this one fails, and the drops and creates are rolled back with it."""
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
        assert owner.execute("SELECT count(*) FROM hub.schema_version WHERE version = %s", (version,)).fetchone() == (
            0,
        )
    previous = directory(tmp_path / "previous", leave_out={EMPTIED_BY})
    assert run_migrate(hub_db.migrate_env(), directory=previous)[0].startswith("unchanged")


def test_an_unknown_column_stops_the_migration_before_anything_changes(hub_db: HubDatabase, tmp_path: Path) -> None:
    production(hub_db, tmp_path, pending=set())
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        owner.execute("ALTER TABLE hub.request_nonce_removed ADD COLUMN later integer NULL")
    assert run_migrate(hub_db.migrate_env()) == ("failed migrate", 1)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert counts(owner, ARCHIVES)["context_chunk_removed"] == 2
