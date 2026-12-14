"""MIG-01 for migration 20261214072649_boards (ADR-906 section 3; work package WM-05): it applies on the previous
schema with data - tasks of two organizations, created at different times, in topics and without one. Every existing
task gets a rank of eight characters, in the order of its creation within its organization, the migration writes no
history row, and the trigger ranks every task inserted after it from the sequence - also by the previous code, which
names no rank. An empty database starts the sequence at the first head."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg

from agent_hub.boards import rank
from agent_hub.db import migrate
from agent_hub.db.migrate import run_migrate
from tests.platform.hub.conftest import HubDatabase, uuid7

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
OWN = "20261214072649_boards.sql"
AT = datetime(2026, 12, 13, 10, 0, tzinfo=UTC)
FIRST_ORG, SECOND_ORG, WG, OWNER = uuid7(), uuid7(), uuid7(), uuid7()


def _task(writer: psycopg.Connection[Any], org: object, seconds: int) -> object:
    found = uuid7()
    at = AT + timedelta(seconds=seconds)
    writer.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " VALUES (%s, %s, %s, %s, 'idle', %s, %s, %s)",
        (found, org, WG, OWNER, at, at, at),
    )
    return found


def _directory(tmp_path: Path, name: str, last: str) -> Path:
    directory = tmp_path / name
    directory.mkdir()
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.name <= last:
            shutil.copy(path, directory / path.name)
    return directory


def test_the_migration_ranks_the_existing_tasks_by_creation(hub_db: HubDatabase, tmp_path: Path) -> None:
    before = [path.name for path in sorted(MIGRATIONS.glob("*.sql")) if path.name < OWN]
    assert run_migrate(hub_db.migrate_env(), directory=_directory(tmp_path, "previous", before[-1]))[1] == 0
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        late = _task(writer, FIRST_ORG, 30)
        early = _task(writer, FIRST_ORG, 0)
        middle = _task(writer, FIRST_ORG, 10)
        alone = _task(writer, SECOND_ORG, 20)
        history = writer.execute("SELECT count(*) FROM hub.row_history").fetchone()
    assert run_migrate(hub_db.migrate_env(), directory=_directory(tmp_path, "own", OWN))[1] == 0
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        ranked = dict(writer.execute("SELECT id, rank FROM hub.task").fetchall())
        assert [ranked[task] for task in (early, middle, late)] == [rank.head(rank.STEP * n) for n in (1, 2, 3)]
        assert ranked[alone] == rank.head(rank.STEP)
        assert writer.execute("SELECT count(*) FROM hub.row_history").fetchone() == history
        # the previous code inserts without a rank: the trigger gives it the next value of the sequence, which starts
        # above the largest organization's last head - every organization's new task stands after its last one
        added = _task(writer, FIRST_ORG, 40)
        assert writer.execute("SELECT rank FROM hub.task WHERE id = %s", (added,)).fetchone() == (
            rank.head(4 * rank.STEP),
        )
        other = _task(writer, SECOND_ORG, 50)
        assert writer.execute("SELECT rank FROM hub.task WHERE id = %s", (other,)).fetchone() == (
            rank.inserted(4 * rank.STEP + rank.INSERT_STEP),
        )
        assert writer.execute("SELECT count(*) FROM hub.board").fetchone() == (0,)
    # the migrations after it apply as well
    assert run_migrate(hub_db.migrate_env())[1] == 0


def test_an_empty_database_starts_at_the_first_head(hub_db: HubDatabase) -> None:
    assert run_migrate(hub_db.migrate_env())[1] == 0
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        first = _task(writer, FIRST_ORG, 0)
        assert writer.execute("SELECT rank FROM hub.task WHERE id = %s", (first,)).fetchone() == (
            rank.head(rank.STEP),
        )
