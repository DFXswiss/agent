"""MIG-01 for migration 20261227063500_open_steps_need_and_age (ADR-2911 decision 5): it applies on the previous schema
with data. An open step whose record was derived again with the last state change of its task gets the time it was
captured, so the older step comes first again; its `seq` stays, so no notice of it comes twice. Every other record, also
one that waits for a person without a `person.request`, stays as it is, and `need` starts empty."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.db import migrate
from agent_hub.db.migrate import run_migrate
from tests.platform.hub.conftest import HubDatabase, uuid7

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
NAME = "open_steps_need_and_age"
AT = datetime(2026, 12, 26, 9, 0, tzinfo=UTC)
ORG, WG, OWNER = uuid7(), uuid7(), uuid7()


def _task(writer: psycopg.Connection[Any], captured: int, since: int, *, op: str | None = "person.request") -> UUID:
    """A task captured `captured` minutes after `AT` by an operation of the type `op`, whose record waits for its owner
    since `since` minutes after `AT`."""
    task, operation = uuid7(), None if op is None else uuid7()
    created, changed = AT + timedelta(minutes=captured), AT + timedelta(minutes=since)
    if operation is not None:
        writer.execute(
            "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
            " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'succeeded', %s)",
            (operation, ORG, WG, uuid7(), uuid7(), uuid7(), OWNER, op, created),
        )
    writer.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at,"
        " request_operation_id) VALUES (%s, %s, %s, %s, 'idle', %s, %s, %s, %s)",
        (task, ORG, WG, OWNER, created, changed, changed, operation),
    )
    writer.execute(
        "INSERT INTO hub.task_attention (task_id, org_id, wg_id, owner_id, category, reason, ref_kind, ref_id, since,"
        " seq, subagents_total, subagents_active, updated_at)"
        " VALUES (%s, %s, %s, %s, 'needs_decision', 'assigned', 'user', %s, %s, 3, 0, 0, %s)",
        (task, ORG, WG, OWNER, OWNER, changed, changed),
    )
    return task


def test_the_migration_gives_every_open_step_the_time_it_was_captured(hub_db: HubDatabase, tmp_path: Path) -> None:
    previous = tmp_path / "previous"
    previous.mkdir()
    own = next(path.name for path in MIGRATIONS.glob("*.sql") if NAME in path.name)
    files = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.name < own]
    for path in files:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(files)}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer, writer.transaction():
        writer.execute(
            "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
            " VALUES (%s, false, %s, %s, %s, 0, 'h')",
            (ORG, WG, OWNER, AT),
        )
        old = _task(writer, 0, 90)  # derived again after an agent worked on it
        young = _task(writer, 30, 30)
        captured = _task(writer, 10, 60, op=None)  # a task a person captured for somebody
    query = "SELECT task_id, since, seq, updated_at FROM hub.task_attention ORDER BY since, task_id"
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        before = {row[0]: row[1:] for row in writer.execute(query).fetchall()}
    shutil.copy(MIGRATIONS / own, previous / own)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(files) + 1}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        rows = writer.execute(query).fetchall()
        needs = writer.execute("SELECT DISTINCT need FROM hub.task_attention").fetchall()
    assert [row[0] for row in rows] == [old, young, captured]
    after = {row[0]: row[1:] for row in rows}
    assert after[old][:2] == (AT, 3)
    assert after[old][2] > before[old][2]  # a client that keeps the newest record takes it
    assert (after[young], after[captured]) == (before[young], before[captured])
    assert needs == [(None,)]
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"unchanged {len(files) + 1}", 0)
