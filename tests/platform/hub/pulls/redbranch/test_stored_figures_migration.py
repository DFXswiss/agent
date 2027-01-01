"""MIG-01 for migration 20270101073000_core_branch_stored_figures (KONZEPT E-101): it applies on the previous schema
with data and gives every stored red phase, cause and repository the figure a request worked out before. With the
migration 20270101030500_core_branch_lock_order before it, the run waits for no request that waits for it."""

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
STORED = f"20270101073000_{NAME}"
PENDING = ("20270101030500_core_branch_lock_order", "20270101030518_auto_merge_files_unread")
"""The migrations before `STORED` that the release before it does not have."""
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


@pytest.mark.parametrize(
    "tables",
    [
        ("core_repo", "core_branch_red"),
        ("core_branch_red", "core_repo"),
        ("ci_head", "core_repo"),
        ("core_repo", "auto_merge_state"),
    ],
    ids=lambda tables: " then ".join(tables),
)
def test_the_pending_migrations_end_in_no_deadlock_with_a_running_hub(
    hub_db: HubDatabase, tmp_path: Path, tables: tuple[str, str]
) -> None:
    """A hub of the release before reads the tables in any order while the pending migrations run on its schema. Red
    before for every order but the second: the transaction of the migrations held the later table and waited for the
    earlier one, which that hub held."""
    previous = tmp_path / "previous"
    previous.mkdir()
    released = [path for path in MIGRATIONS.glob("*.sql") if path.stem < STORED and path.stem not in PENDING]
    for path in released:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(released)}", 0)
    waiting = (
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
        " AND (wait_event = 'PgSleep' OR cardinality(pg_catalog.pg_blocking_pids(pid)) > 0)"
    )
    with (
        hub_db.admin() as admin,
        hub_db.connect(hub_db.writer_role) as reader,
        ThreadPoolExecutor(max_workers=1) as threads,
    ):
        with reader.transaction():
            reader.execute(f"SELECT count(*) FROM hub.{tables[0]}")
            running = threads.submit(run_migrate, hub_db.migrate_env())
            end = time.monotonic() + 30
            while admin.execute(waiting).fetchone() == (0,):
                assert time.monotonic() < end
                assert not running.done()
                time.sleep(0.01)
            reader.execute(f"SELECT count(*) FROM hub.{tables[1]}")
        assert running.result(60) == (f"applied {len(migrate.load_migrations())}", 0)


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
