"""MIG-01 for the migrations 20270101060005_core_check_lock_order, 20270101060010_list_totals_lock_order,
20270101060020_core_pull_wait_lock_order, 20270101060030_release_lock_name_order,
20270101060040_core_pull_order_lock_order, 20270101060050_rules_release_lock_order and
20270101060100_release_tables_lock_order: the migrations that wait for the next release run beside a hub of the release
before and beside a rebuild, and neither waits for the other."""

from __future__ import annotations

import re
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from agent_hub.backup.rebuild import mutable_tables
from agent_hub.db import migrate
from agent_hub.db.migrate import run_migrate
from tests.platform.hub.conftest import HubDatabase

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
STEP = "20270101060005_core_check_lock_order"
NEWEST = "20270101205000_ci_placement_task_ended"
"""The newest migration of the release before."""
DELIVERED = 810
"""How many migrations that release has, without those `PENDING` names. Only a change of the release before changes it:
a new migration belongs into `PENDING`, also one whose number is below `NEWEST`."""
PENDING = frozenset(
    {
        "core_check_lock_order",
        "core_pull_wait_lock_order",
        "release_lock_name_order",
        "core_pull_order_lock_order",
        "core_pull_order_retired_session",
        "org_model_list",
        "model_list_indexes",
        "org_model_list_alive",
        "org_model_list_valid",
        "rules_release_lock_order",
        "rules_release_org_admin",
        "rules_release_scope",
        "core_pull_head_generation",
        "core_pull_wait_offered",
        "release_tables_lock_order",
        "browser_operate",
        "installation_reach_read_only",
        "installation_reach_writable",
        "core_branch_place_characters",
        "release_total",
        "pull_record_pull_no_checks_held",
        "merge_request_written_at",
        "pull_overview_unsettled",
        "core_branch_place_bounds",
        "merge_release_identity",
        "core_base_move_repo",
        "core_pull_awaited",
        "task_mode_reason_hub_leads_off",
        "list_totals_lock_order",
        "pr_task_part",
        "attention_org_total",
        "support_people_due",
        "core_check_counted_at",
    }
)
"""The names of the migrations that release does not have, whose tables the step locks. One that is not there yet is
left out, and none is named by its number, which an open pull request can still change."""
EARLIER = frozenset({"agent_proof", "core_base_move", "core_pull_lock_order", "core_pull_own_change"})
"""The pending migrations that run before the step, so they may lock no table a running hub uses."""
WRITTEN = (
    ("pr_link", "pr_involvement"),
    ("pr_involvement", "pr_link"),
    ("task_attention", "org_member"),
    ("org_member", "task_attention"),
)
"""Pairs of tables that hub writes: the migrations only add triggers to them, which waits for a writer and no reader."""
ALONE = frozenset({"core_head_write_newest", "context_object_counted"})
"""The pending migrations with `-- transaction: none`: they run after the others, which have given their locks back."""
MODES = (
    "AccessShareLock",
    "RowShareLock",
    "RowExclusiveLock",
    "ShareUpdateExclusiveLock",
    "ShareLock",
    "ShareRowExclusiveLock",
    "ExclusiveLock",
    "AccessExclusiveLock",
)
"""The modes of a table lock, the weakest first."""


def _pending(stem: str, names: frozenset[str] = PENDING) -> bool:
    return stem.split("_", 1)[1] in names


def _delivered() -> list[Path]:
    waiting = PENDING | EARLIER | ALONE
    return sorted(path for path in MIGRATIONS.glob("*.sql") if not _pending(path.stem, waiting))


def _released(hub_db: HubDatabase, tmp_path: Path) -> None:
    """The schema of the release before."""
    previous = tmp_path / "previous"
    previous.mkdir()
    released = _delivered()
    for path in released:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(released)}", 0)


def test_every_migration_is_of_the_release_before_or_named() -> None:
    """Red before for `core_pull_wait_offered`: its number is below `NEWEST`, so it counted as delivered, and nobody saw
    that the step did not lock its table."""
    delivered = [path.stem for path in _delivered()]
    assert delivered[-1] == NEWEST, "name the new migration in PENDING"
    assert len(delivered) == DELIVERED, "name the new migration in PENDING, or count again after a release"


@pytest.mark.parametrize(
    "tables",
    [
        ("core_pull", "core_pull_merge_release"),
        ("core_pull_merge_release", "core_pull"),
        ("core_pull", "rules_release"),
        ("rules_release", "core_pull"),
        ("core_pull", "core_pull_order"),
        ("core_pull_order", "core_pull"),
        ("core_pull", "task_mode"),
        ("task_mode", "core_pull"),
        *WRITTEN,
        ("core_pull", "core_pull_wait"),
        ("core_pull_wait", "core_pull"),
        ("core_pull", "core_check"),
        ("core_check", "core_pull"),
    ],
    ids=" then ".join,
)
def test_the_pending_migrations_end_in_no_deadlock_with_a_running_hub(
    hub_db: HubDatabase, tmp_path: Path, tables: tuple[str, str]
) -> None:
    """A hub of the release before uses the two tables in either order while the migrations run. Red before for the
    first order: the migrations held the release and waited for the pull requests, which that hub held."""
    _released(hub_db, tmp_path)
    mode = "ROW EXCLUSIVE" if tables in WRITTEN else "ACCESS SHARE"
    waiting = (
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
        " AND (wait_event = 'PgSleep' OR cardinality(pg_catalog.pg_blocking_pids(pid)) > 0)"
    )
    with (
        hub_db.admin() as admin,
        hub_db.connect(hub_db.owner_role) as reader,
        ThreadPoolExecutor(max_workers=1) as threads,
    ):
        with reader.transaction():
            reader.execute(f"LOCK TABLE hub.{tables[0]} IN {mode} MODE")
            running = threads.submit(run_migrate, hub_db.migrate_env())
            end = time.monotonic() + 30
            while admin.execute(waiting).fetchone() == (0,):
                assert time.monotonic() < end
                assert not running.done()
                time.sleep(0.01)
            reader.execute(f"LOCK TABLE hub.{tables[1]} IN {mode} MODE")
        assert running.result(60) == (f"applied {len(migrate.load_migrations())}", 0)


def test_the_pending_migrations_take_no_lock_the_step_did_not_take(hub_db: HubDatabase, tmp_path: Path) -> None:
    """A lock that comes later, or is stronger than the one held, is awaited while others are held. Reading waits for
    no writer, and a table the migrations create is known to nobody else. Those before the step lock nothing at all
    (red while `core_base_move` came with its foreign key, which locks `core_repo`)."""
    _released(hub_db, tmp_path)
    taken = (
        "SELECT c.relname, l.mode FROM pg_catalog.pg_locks l JOIN pg_catalog.pg_class c ON c.oid = l.relation"
        " WHERE l.pid = pg_catalog.pg_backend_pid() AND l.granted AND c.oid = ANY(%s) AND l.locktype = 'relation'"
    )
    pending = [migration for migration in migrate.load_migrations() if _pending(migration.stem)]
    assert pending[0].stem == STEP
    with hub_db.connect(hub_db.owner_role) as owner:
        tables = "SELECT oid FROM pg_catalog.pg_class WHERE relkind = 'r' AND relnamespace = 'hub'::regnamespace"
        known = [row[0] for row in owner.execute(tables).fetchall()]
        earlier = [migration for migration in migrate.load_migrations() if _pending(migration.stem, EARLIER)]
        assert len(earlier) == len(EARLIER)
        assert earlier[-1].stem < STEP
        for migration in earlier:
            owner.execute(migrate.compose(migration, hub_db.name, hub_db.writer_role))
            assert (migration.stem, owner.execute(taken, (known,)).fetchall()) == (migration.stem, [])
        held: dict[str, int] = {}
        for migration in pending:
            owner.execute(migrate.compose(migration, hub_db.name, hub_db.writer_role))
            locks: dict[str, int] = {}
            for table, mode in owner.execute(taken, (known,)).fetchall():
                locks[table] = max(locks.get(table, 0), MODES.index(mode))
            held = held or locks
            later = {table: MODES[mode] for table, mode in locks.items() if mode > held.get(table, 0)}
            assert (migration.stem, later) == (migration.stem, {})
        owner.rollback()


def test_the_step_takes_its_tables_in_the_order_of_a_rebuild() -> None:
    first = (MIGRATIONS / f"{STEP}.sql").read_text().partition("LOCK TABLE")[2].partition(" IN SHARE UPDATE")[0]
    tables = re.findall(r"hub\.(\w+)", first)
    assert len(tables) == 24
    assert tables == sorted(tables)


def test_the_pending_migrations_end_in_no_deadlock_with_a_rebuild(hub_db: HubDatabase, tmp_path: Path) -> None:
    """A rebuild has locked the first of its tables and waits for a reader of `core_branch_place` when the migrations
    start. Red before: the step held `core_pull`, which the rebuild comes to next, and waited behind the rebuild."""
    _released(hub_db, tmp_path)
    waiting = (
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
        " AND cardinality(pg_catalog.pg_blocking_pids(pid)) > 0"
    )

    def rebuild() -> None:
        with hub_db.connect(hub_db.owner_role) as connection, connection.transaction():
            tables = ", ".join(f"hub.{name}" for name in mutable_tables(connection))
            connection.execute(f"LOCK TABLE {tables} IN EXCLUSIVE MODE")

    def waits(admin: Any, count: int) -> None:
        end = time.monotonic() + 30
        while admin.execute(waiting).fetchone() != (count,):
            assert time.monotonic() < end
            time.sleep(0.01)

    with (
        hub_db.admin() as admin,
        hub_db.connect(hub_db.owner_role) as reader,
        ThreadPoolExecutor(max_workers=2) as threads,
    ):
        with reader.transaction():
            reader.execute("LOCK TABLE hub.core_branch_place IN ROW SHARE MODE")
            rebuilding = threads.submit(rebuild)
            waits(admin, 1)
            running = threads.submit(run_migrate, hub_db.migrate_env())
            waits(admin, 2)
        rebuilding.result(60)
        assert running.result(60) == (f"applied {len(migrate.load_migrations())}", 0)


SCOPE = ("rules_release_scope", "core_pull_head_generation")
"""The migrations that bind a release of rules documents to its base and head. A database that follows develop ran the
step before they came, so each of them takes its two tables itself."""
RELEASE = ("SELECT count(*) FROM hub.core_pull", "INSERT INTO hub.rules_release SELECT * FROM hub.rules_release")
"""What a release of rules documents locks, in its order (`agent_hub.personacts.rules`); the tables are empty here."""


def _but(directory: Path, missing: tuple[str, ...]) -> Path:
    """All migrations but those named `missing`, in `directory`."""
    directory.mkdir()
    for path in MIGRATIONS.glob("*.sql"):
        if not _pending(path.stem, frozenset(missing)):
            shutil.copy(path, directory / path.name)
    return directory


@pytest.mark.parametrize(
    ("missing", "order"),
    [(SCOPE, RELEASE), (SCOPE, RELEASE[::-1]), (SCOPE[1:], RELEASE), (SCOPE[1:], RELEASE[::-1])],
    ids=["both", "both, other order", "the second", "the second, other order"],
)
def test_the_scope_of_a_release_ends_in_no_deadlock_with_a_release(
    hub_db: HubDatabase, tmp_path: Path, missing: tuple[str, ...], order: tuple[str, str]
) -> None:
    """On a database that follows develop a release is stored while the migrations of its scope run: they wait for it
    and then apply. Red before for `both`: they held `rules_release` and waited for `core_pull`, which the release had
    read, and PostgreSQL aborted one of the two."""
    applied = f"applied {len(migrate.load_migrations()) - len(missing)}"
    develop = _but(tmp_path / "develop", missing)
    assert run_migrate(hub_db.migrate_env(), directory=develop) == (applied, 0)
    waiting = (
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
        " AND (wait_event = 'PgSleep' OR cardinality(pg_catalog.pg_blocking_pids(pid)) > 0)"
    )
    with (
        hub_db.admin() as admin,
        hub_db.connect(hub_db.owner_role) as writer,
        ThreadPoolExecutor(max_workers=1) as threads,
    ):
        with writer.transaction():
            writer.execute(order[0])
            running = threads.submit(run_migrate, hub_db.migrate_env())
            end = time.monotonic() + 30
            while admin.execute(waiting).fetchone() == (0,):
                assert time.monotonic() < end
                assert not running.done()
                time.sleep(0.01)
            writer.execute(order[1])
            assert not running.done()
        assert running.result(60) == (f"applied {len(migrate.load_migrations())}", 0)


@pytest.mark.parametrize("missing", [SCOPE, SCOPE[1:]], ids=["both", "the second"])
def test_the_scope_of_a_release_gives_up_beside_a_writer_that_never_ends(
    hub_db: HubDatabase, tmp_path: Path, missing: tuple[str, ...]
) -> None:
    """The run ends as `failed lock`, holds nothing and changes nothing, the writer goes on, and a later run applies.
    The 60 seconds of the migrations are one here; their own lock timeout stays longer, so the step itself gives up."""
    develop = _but(tmp_path / "develop", missing)
    applied = f"applied {len(migrate.load_migrations()) - len(missing)}"
    assert run_migrate(hub_db.migrate_env(), directory=develop) == (applied, 0)
    short = _but(tmp_path / "short", missing)
    for path in MIGRATIONS.glob("*.sql"):
        if _pending(path.stem, frozenset(missing)):
            text = path.read_text()
            assert text.count("interval '60 seconds'") == 1
            (short / path.name).write_text(text.replace("interval '60 seconds'", "interval '1 second'"))
    with hub_db.connect(hub_db.owner_role) as writer:
        writer.execute(RELEASE[0])
        began = time.monotonic()
        assert run_migrate(hub_db.migrate_env(), directory=short) == ("failed lock", 1)
        assert time.monotonic() - began < 30
        writer.execute(RELEASE[1])
        writer.commit()
    assert run_migrate(hub_db.migrate_env(), directory=develop) == (f"unchanged {applied.split()[1]}", 0)
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(migrate.load_migrations())}", 0)
