"""MIG-01 for migration 0097_hosted_orchestrator_one_per_user (ADR-763 section 2): on the previous schema with one row
per user in `hub.hosted_orchestrator_task` it adds the unique index on `user_id` and changes no row; with a user that
has two rows it fails loudly (`failed migrate`), applies nothing - no index, no version row - and keeps every row, and
once the owner has decided (here: the extra row is gone) the next run applies it."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from tests.platform.hub.conftest import HubDatabase, uuid7

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
NAME = "hosted_orchestrator_one_per_user"
INDEX = "hosted_orchestrator_task_one_per_user"
AT = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)
ORG, WG = uuid7(), uuid7()

ROWS = "SELECT task_id, user_id, number FROM hub.hosted_orchestrator_task ORDER BY task_id"


def _previous(hub_db: HubDatabase, tmp_path: Path) -> None:
    """The schema of the hub before this migration."""
    previous = tmp_path / "previous"
    previous.mkdir()
    own = next(path.name for path in MIGRATIONS.glob("*.sql") if NAME in path.name)
    files = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.name < own]
    for path in files:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(files)}", 0)


def _hosted(writer: psycopg.Connection[Any], user: UUID, number: int) -> UUID:
    """A task of `user` and its row in `hub.hosted_orchestrator_task`; the task."""
    task = uuid7()
    writer.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " VALUES (%s, %s, %s, %s, 'idle', %s, %s, %s)",
        (task, ORG, WG, user, AT, AT, AT),
    )
    writer.execute(
        "INSERT INTO hub.hosted_orchestrator_task (task_id, user_id, created_at, number) VALUES (%s, %s, %s, %s)",
        (task, user, AT, number),
    )
    return task


def _state(hub_db: HubDatabase) -> tuple[list[tuple[Any, ...]], bool, bool]:
    """The rows of the table, whether the index exists and whether the migration is recorded as applied."""
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        rows = writer.execute(ROWS).fetchall()
        index = writer.execute("SELECT to_regclass(%s) IS NOT NULL", (f"hub.{INDEX}",)).fetchone()
        applied = writer.execute("SELECT count(*) = 1 FROM hub.schema_version WHERE name = %s", (NAME,)).fetchone()
    assert index is not None
    assert applied is not None
    return rows, bool(index[0]), bool(applied[0])


def test_one_row_per_user_gets_the_unique_index(hub_db: HubDatabase, tmp_path: Path) -> None:
    _previous(hub_db, tmp_path)
    first, second = uuid7(), uuid7()
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        _hosted(writer, first, 1)
        _hosted(writer, second, 2)  # a number of ADR-432 section 7 stays as it is
    before, _index, _applied = _state(hub_db)
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)
    assert _state(hub_db) == (before, True, True)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer, pytest.raises(psycopg.errors.UniqueViolation):
        _hosted(writer, first, 1)
    assert _state(hub_db) == (before, True, True)
    assert run_migrate(hub_db.migrate_env()) == (f"unchanged {len(load_migrations())}", 0)


def test_a_user_with_two_rows_fails_the_migration_loudly(hub_db: HubDatabase, tmp_path: Path) -> None:
    _previous(hub_db, tmp_path)
    several, single = uuid7(), uuid7()
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        kept = _hosted(writer, several, 1)
        extra = _hosted(writer, several, 2)
        _hosted(writer, single, 1)
    before, _index, _applied = _state(hub_db)
    assert run_migrate(hub_db.migrate_env()) == ("failed migrate", 1)
    # nothing applied, nothing changed, nothing deleted: no index, no version row, every row as before
    assert _state(hub_db) == (before, False, False)
    assert run_migrate(hub_db.migrate_env()) == ("failed migrate", 1)  # every later run as well, never skipped
    assert _state(hub_db) == (before, False, False)
    # the refusal is the migration's own, with the number of users, before any index is tried (the run prints no
    # database text; this message reaches the server log)
    own = next(item for item in load_migrations() if item.name == NAME)
    with (
        hub_db.connect(hub_db.owner_role, autocommit=True) as owner,
        pytest.raises(psycopg.errors.UniqueViolation) as refused,
    ):
        owner.execute(migrate.compose(own, hub_db.name, hub_db.writer_role))
    message = str(refused.value)
    assert message.startswith("hub.hosted_orchestrator_task: users with more than one row: 1;"), message
    assert _state(hub_db) == (before, False, False)
    # the owner decided (ADR-763 section 4); the hub itself never deletes such a row
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        writer.execute("DELETE FROM hub.hosted_orchestrator_task WHERE task_id = %s", (extra,))
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)
    rows, index, applied = _state(hub_db)
    assert (index, applied) == (True, True)
    assert [row for row in before if row[0] != extra] == rows
    assert (kept, several, 1) in rows
