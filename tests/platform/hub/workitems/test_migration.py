"""MIG-01 for migration 20261212172315_issue_types (ADR-906 section 2; work package WM-03): it applies on the previous
schema with data - tasks in topics, tasks without a topic, numbered tasks with statuses, and the events of a topic and
of an adopted number list (sealed custom field values, which the migration never reads). Every existing task becomes a
root task of type `task` without a rewrite of its row, no topic has keys and no task a key until a start, the counters
of the tasks' numbers are untouched, and the triggers guard and number what comes after."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_hub.db import migrate
from agent_hub.db.migrate import run_migrate
from tests.platform.hub.conftest import HubDatabase, uuid7

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
OWN = "20261212172315_issue_types.sql"
AT = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)
ORG, WG, OWNER = uuid7(), uuid7(), uuid7()
FIRST_TOPIC, SECOND_TOPIC = uuid7(), uuid7()


def _task(writer: psycopg.Connection[Any], seconds: int, topic: object | None, status: str = "todo") -> object:
    found = uuid7()
    at = AT + timedelta(seconds=seconds)
    writer.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, status,"
        " topic_id) VALUES (%s, %s, %s, %s, 'idle', %s, %s, %s, %s, %s)",
        (found, ORG, WG, OWNER, at, at, at, status, topic),
    )
    return found


def _directory(tmp_path: Path, name: str, last: str) -> Path:
    directory = tmp_path / name
    directory.mkdir()
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.name <= last:
            shutil.copy(path, directory / path.name)
    return directory


def test_the_migration_applies_on_a_schema_with_tasks_and_topics(hub_db: HubDatabase, tmp_path: Path) -> None:
    before = [path.name for path in sorted(MIGRATIONS.glob("*.sql")) if path.name < OWN]
    previous = _directory(tmp_path, "previous", before[-1])
    assert run_migrate(hub_db.migrate_env(), directory=previous)[1] == 0
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        first = _task(writer, 0, FIRST_TOPIC)
        second = _task(writer, 10, FIRST_TOPIC, "inProgress")
        loose = _task(writer, 20, None)
        elsewhere = _task(writer, 30, SECOND_TOPIC, "completed")
        numbers = dict(writer.execute("SELECT id, number FROM hub.task").fetchall())
        statuses = dict(writer.execute("SELECT id, status FROM hub.task").fetchall())
        counters = writer.execute("SELECT org_id, last FROM hub.task_counter").fetchall()
    assert run_migrate(hub_db.migrate_env(), directory=_directory(tmp_path, "own", OWN))[1] == 0
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        tasks = (first, second, loose, elsewhere)
        stored = {
            row[0]: row[1:]
            for row in writer.execute(
                "SELECT id, issue_type, type_id, parent_id, color, hub.task_level(issue_type, type_id), number, status,"
                " topic_id FROM hub.task"
            ).fetchall()
        }
        assert [stored[task][:5] for task in tasks] == [("task", None, None, None, "standard")] * 4
        assert [stored[task][5] for task in tasks] == [numbers[task] for task in tasks]
        assert [stored[task][6] for task in tasks] == [statuses[task] for task in tasks]
        assert [stored[task][7] for task in tasks] == [FIRST_TOPIC, FIRST_TOPIC, None, SECOND_TOPIC]
        assert writer.execute("SELECT org_id, last FROM hub.task_counter").fetchall() == counters
        for table in ("issue_type", "topic_type", "topic_key_counter", "task_key"):
            assert writer.execute(f"SELECT count(*) FROM hub.{table}").fetchone() == (0,), table
        # no key before a start: a move into a topic without keys numbers nothing
        writer.execute("UPDATE hub.task SET topic_id = %s WHERE id = %s", (FIRST_TOPIC, loose))
        assert writer.execute("SELECT count(*) FROM hub.task_key").fetchone() == (0,)
        # a start (as the route writes it) - then the trigger numbers every task that enters the topic
        writer.execute(
            "INSERT INTO hub.topic_key_counter (topic_id, org_id, last, adopted, started_by, started_at)"
            " VALUES (%s, %s, 0, 0, %s, %s)",
            (SECOND_TOPIC, ORG, OWNER, AT),
        )
        writer.execute("UPDATE hub.task SET topic_id = %s WHERE id = %s", (SECOND_TOPIC, loose))
        assert writer.execute("SELECT task_id, number FROM hub.task_key").fetchall() == [(loose, 1)]
        # the hierarchy is guarded on the migrated rows: an epic holds a story, a task is no parent of a task
        writer.execute("UPDATE hub.task SET issue_type = 'epic' WHERE id = %s", (first,))
        writer.execute("UPDATE hub.task SET issue_type = 'story', parent_id = %s WHERE id = %s", (first, second))
        with pytest.raises(psycopg.errors.CheckViolation):
            writer.execute("UPDATE hub.task SET parent_id = %s WHERE id = %s", (elsewhere, loose))
    # the migrations after it apply as well
    assert run_migrate(hub_db.migrate_env())[1] == 0
