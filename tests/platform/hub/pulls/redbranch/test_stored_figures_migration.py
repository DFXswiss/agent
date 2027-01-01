"""MIG-01 for migration 20270101073000_core_branch_stored_figures (KONZEPT E-101): it applies on the previous schema
with data and gives every stored red phase, cause and repository the figure a request worked out before. With the
migration 20270101030200_quota_shown_lock_order before it, the run waits for no request that waits for it."""

from __future__ import annotations

import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.db import migrate
from agent_hub.db.migrate import run_migrate
from tests.platform.hub.conftest import HubDatabase, uuid7

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
NAME = "core_branch_stored_figures"
NEWEST = "20270101161500_session_unsettled"
"""The newest migration of the release before the one that brings `NAME`."""
PENDING = (
    "20270101030200_quota_shown_lock_order",
    "20270101030300_core_branch_notice_lock_order",
    "20270101030400_core_branch_repair_lock_order",
    "20270101030500_core_branch_lock_order",
    "20270101030518_auto_merge_files_unread",
    "20270101035000_core_branch_repair",
    f"20270101073000_{NAME}",
    "20270101115900_merge_constraints_kept_rows_first",
    "20270101124500_ci_check_base",
    "20270101140428_community_reader",
    "20270101153500_core_branch_notice_free",
    "20270101164500_step_wake_asleep",
    "20270101170400_merge_constraints_repair_waits",
    "20270101170500_merge_constraints_kept_follow_selected",
    "20270101171500_ci_head_basis",
    "20270101172000_core_repo_worked",
    "20270101172500_alert_period_end",
    "20270101180000_device_ping_turn",
    "20270101183042_quota_shown_at",
    "20270101183500_pull_record_pull_no_checks",
    "20270101185500_ci_placement_task",
    "20270101202500_step_wake_given_up_listed",
    "20270101205000_ci_placement_task_ended",
)
"""The migrations of `develop` that release does not have; one transaction runs them in this order. Those that run
outside a transaction come after it has ended."""
FIRST = {
    "row_history": "LOCK TABLE hub.row_history IN ROW EXCLUSIVE MODE",
    "task": "LOCK TABLE hub.task IN ROW EXCLUSIVE MODE",
    "core_branch_notice": "UPDATE hub.core_branch_notice SET attempts = attempts + 1 WHERE state = 'open'",
    "ci_placement": "UPDATE hub.ci_placement SET priority = priority WHERE state = 'requested'",
    "quota_snapshot": "LOCK TABLE hub.quota_snapshot IN ROW EXCLUSIVE MODE",
    "subscription_quota": "LOCK TABLE hub.subscription_quota IN ROW EXCLUSIVE MODE",
    "pull_record_pull": "UPDATE hub.pull_record_pull SET state = state WHERE state = 'open'",
}
"""How a running hub holds these tables: it writes them. Any other one it only reads."""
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
AT = datetime(2026, 12, 31, 9, 0, tzinfo=UTC)
ORG = uuid7()
BRANCHES: dict[str, tuple[str, str, str | None, bool, bool]] = {
    "red develop": ("develop", "pending", "red", True, True),
    "red staging": ("staging", "success", "red", True, True),
    "red main": ("main", "failure", "red", True, False),
    "green after all": ("develop", "failure", "green", True, False),
    "no verdict": ("develop", "failure", None, True, True),
    "checks run": ("develop", "pending", None, True, False),
    "off the list": ("develop", "failure", "red", False, False),
}
"""A branch each: its name, CI, verdict, whether it is listed, and whether its repository is blocked."""


def _estate(writer: psycopg.Connection[Any]) -> UUID:
    """A repository for each of `BRANCHES`, and a red phase with a cause of each kind of list; the phase's ID."""
    branch = uuid7()
    for number, (name, ci, light, listed, _blocked) in enumerate(BRANCHES.values()):
        repo, branch = uuid7(), uuid7()
        writer.execute(
            "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (%s, %s, %s, %s)",
            (repo, ORG, f"invented-org/repo-{number}", AT),
        )
        writer.execute(
            "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, unlisted_at, ci, light_state,"
            " light_since) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (branch, ORG, repo, name, AT, None if listed else AT, ci, light, None if light is None else AT),
        )
    red = uuid7()
    writer.execute(
        "INSERT INTO hub.core_branch_red (id, org_id, branch_id, since, head_sha, checks) VALUES (%s, %s, %s, %s, %s,"
        " '{types,tests}')",
        (red, ORG, branch, AT, "a" * 40),
    )
    for kind, pulls in (("code", [7, 8, 9]), ("infrastructure", []), ("unclear", None)):
        writer.execute(
            "INSERT INTO hub.core_branch_red_cause (id, org_id, red_id, kind, reason, since, entries, entries_total,"
            " last_good_sha, unjudged, pulls, pulls_unnamed)"
            " VALUES (%s, %s, %s, %s, 'failed_check', %s, '[]', 0, %s, 0, %s, 0)",
            (uuid7(), ORG, red, kind, AT, "b" * 40, pulls),
        )
    return red


def _released(hub_db: HubDatabase, tmp_path: Path) -> None:
    """The schema of the release before."""
    previous = tmp_path / "previous"
    previous.mkdir()
    released = [path for path in MIGRATIONS.glob("*.sql") if path.stem <= NEWEST and path.stem not in PENDING]
    for path in released:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(released)}", 0)


@pytest.mark.parametrize(
    "tables",
    [
        ("core_repo", "core_branch_red"),
        ("core_branch_red", "core_repo"),
        ("ci_head", "core_repo"),
        ("core_repo", "auto_merge_state"),
        ("row_history", "core_repo"),
        ("core_branch_notice", "core_branch_red"),
        ("ci_placement", "ci_check"),
        ("pull_record_pull", "core_repo"),
        ("workflow_run_request", "core_repo"),
        ("task", "core_repo"),
        ("quota_snapshot", "row_history"),
        ("subscription_quota", "task"),
    ],
    ids=" then ".join,
)
def test_the_pending_migrations_end_in_no_deadlock_with_a_running_hub(
    hub_db: HubDatabase, tmp_path: Path, tables: tuple[str, str]
) -> None:
    """A hub of the release before takes the tables in any order while the pending migrations run on its schema. Red
    before for every order but the second: the transaction of the migrations held the later table and waited for the
    earlier one, which that hub held. `row_history` is held as every write of a table with a history holds it, for
    example the one of a new assignee of a pull request, and `task` as every change of a task holds it;
    `core_branch_notice` as the claim of a notice holds it, which then reads the red phase, and `ci_placement` as the
    end of a check does. `quota_snapshot` and `subscription_quota` are held as a stored reading holds them."""
    _released(hub_db, tmp_path)
    first = FIRST.get(tables[0], f"SELECT count(*) FROM hub.{tables[0]}")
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
            reader.execute(first)
            running = threads.submit(run_migrate, hub_db.migrate_env())
            end = time.monotonic() + 30
            while admin.execute(waiting).fetchone() == (0,):
                assert time.monotonic() < end
                assert not running.done()
                time.sleep(0.01)
            reader.execute(f"SELECT count(*) FROM hub.{tables[1]}")
        assert running.result(60) == (f"applied {len(migrate.load_migrations())}", 0)


def test_the_pending_migrations_queue_for_a_vacuum(hub_db: HubDatabase, tmp_path: Path) -> None:
    """PostgreSQL ends an automatic vacuum only for somebody who queues for its table. Red before: the run only tried
    again and again, so it failed beside a vacuum of more than a minute."""
    _released(hub_db, tmp_path)
    queued = (
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
        " AND cardinality(pg_catalog.pg_blocking_pids(pid)) > 0"
    )
    with (
        hub_db.admin() as admin,
        hub_db.connect(hub_db.owner_role) as vacuum,
        ThreadPoolExecutor(max_workers=1) as threads,
    ):
        with vacuum.transaction():
            vacuum.execute("LOCK TABLE hub.row_history IN SHARE UPDATE EXCLUSIVE MODE")
            running = threads.submit(run_migrate, hub_db.migrate_env())
            end = time.monotonic() + 30
            while admin.execute(queued).fetchone() == (0,):
                assert time.monotonic() < end
                assert not running.done()
                time.sleep(0.01)
        assert running.result(60) == (f"applied {len(migrate.load_migrations())}", 0)


def test_the_pending_migrations_take_no_lock_the_first_one_did_not_take(hub_db: HubDatabase, tmp_path: Path) -> None:
    """A lock that comes later, or is stronger than the one held, is awaited while others are held. Reading waits for
    no writer, and a table the migrations create is known to nobody else."""
    _released(hub_db, tmp_path)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        _estate(writer)
    taken = (
        "SELECT c.relname, l.mode FROM pg_catalog.pg_locks l JOIN pg_catalog.pg_class c ON c.oid = l.relation"
        " WHERE l.pid = pg_catalog.pg_backend_pid() AND l.granted AND c.relkind = 'r' AND c.oid = ANY(%s)"
        " AND l.locktype = 'relation'"
    )
    pending = [migration for migration in migrate.load_migrations() if migration.stem in PENDING]
    assert [migration.stem for migration in pending] == list(PENDING)
    with hub_db.connect(hub_db.owner_role) as owner:
        known = [
            row[0]
            for row in owner.execute(
                "SELECT oid FROM pg_catalog.pg_class WHERE relkind = 'r' AND relnamespace = 'hub'::regnamespace"
            ).fetchall()
        ]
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


def test_the_migration_stores_the_figures_of_the_rows_there_are(hub_db: HubDatabase, tmp_path: Path) -> None:
    previous = tmp_path / "previous"
    previous.mkdir()
    own = next(path.name for path in MIGRATIONS.glob("*.sql") if NAME in path.name)
    files = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.name < own]
    for path in files:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(files)}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        red = _estate(writer)
    shutil.copy(MIGRATIONS / own, previous / own)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(files) + 1}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        blocked = writer.execute("SELECT blocked FROM hub.core_repo ORDER BY full_name").fetchall()
        assert dict(zip(BRANCHES, (row[0] for row in blocked), strict=True)) == {
            case: expected for case, (*_facts, expected) in BRANCHES.items()
        }
        assert writer.execute("SELECT id, checks_total FROM hub.core_branch_red").fetchall() == [(red, 2)]
        causes = writer.execute("SELECT kind, pulls_total FROM hub.core_branch_red_cause ORDER BY kind").fetchall()
        assert causes == [("code", 3), ("infrastructure", 0), ("unclear", None)]
