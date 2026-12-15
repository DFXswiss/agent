"""MIG-01 for migration 20261214072649_boards (ADR-906 section 3; work package WM-05): it applies on the previous
schema with data - tasks of two organizations, created at different times, two in the same microsecond. Every existing
task gets the head of its creation, one above the previous task of its organization where that is not later; each
organization's source (`hub.task_counter.rank_last`) is its highest head; the migration writes no history row, and the
trigger ranks every task inserted after it from its organization's source - also by the previous code, which names no
rank. An empty database starts at the clock."""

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


def _task(writer: psycopg.Connection[Any], org: object, seconds: int, found: object = None) -> object:
    found = found or uuid7()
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
        # two tasks created in the same microsecond, and between them (by ID) one of another organization
        first, between, second = sorted((uuid7(), uuid7(), uuid7()), key=str)
        _task(writer, FIRST_ORG, 10, first)
        _task(writer, SECOND_ORG, 10, between)
        _task(writer, FIRST_ORG, 10, second)
        alone = _task(writer, SECOND_ORG, 20)
        history = writer.execute("SELECT count(*) FROM hub.row_history").fetchone()
    assert run_migrate(hub_db.migrate_env(), directory=_directory(tmp_path, "own", OWN))[1] == 0
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        ranked = dict(writer.execute("SELECT id, rank FROM hub.task").fetchall())
        assert [ranked[task] for task in (early, first, second, late)] == [
            rank.head(_micros(0)),
            rank.head(_micros(10)),
            rank.head(_micros(10) + 1),  # one above the previous head of its own organization, whatever stands between
            rank.head(_micros(30)),
        ]
        # another organization: its own source
        assert [ranked[between], ranked[alone]] == [rank.head(_micros(10)), rank.head(_micros(20))]
        assert writer.execute("SELECT org_id, rank_last FROM hub.task_counter ORDER BY rank_last").fetchall() == [
            (SECOND_ORG, _micros(20)),
            (FIRST_ORG, _micros(30)),
        ]
        assert writer.execute("SELECT count(*) FROM hub.row_history").fetchone() == history
        # the previous code inserts without a rank: the trigger gives it the head of the moment of its insert, above
        # its organization's last head - every organization's new task stands after its last one
        added = _task(writer, FIRST_ORG, 40)
        other = _task(writer, SECOND_ORG, 50)
        for task, org in ((added, FIRST_ORG), (other, SECOND_ORG)):
            (found,) = writer.execute("SELECT rank FROM hub.task WHERE id = %s", (task,)).fetchone() or ("",)
            assert all(found > value for value in ranked.values())
            assert writer.execute("SELECT rank_last FROM hub.task_counter WHERE org_id = %s", (org,)).fetchone() == (
                rank.number(str(found)),
            )
        assert writer.execute("SELECT count(*) FROM hub.board").fetchone() == (0,)
    # the migrations after it apply as well
    assert run_migrate(hub_db.migrate_env())[1] == 0


def _micros(seconds: int) -> int:
    return int((AT + timedelta(seconds=seconds)).timestamp()) * 1_000_000


def test_an_empty_database_starts_at_the_clock(hub_db: HubDatabase) -> None:
    assert run_migrate(hub_db.migrate_env())[1] == 0
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        (before,) = writer.execute(
            "SELECT floor(extract(epoch FROM clock_timestamp()) * 1000000)::bigint"
        ).fetchone() or (0,)
        first = _task(writer, FIRST_ORG, 0)
        (found,) = writer.execute("SELECT rank FROM hub.task WHERE id = %s", (first,)).fetchone() or ("",)
        value = rank.number(str(found))
        assert value is not None
        assert value >= before
