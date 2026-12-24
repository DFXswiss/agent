"""MIG-01 for migrations 20261223205700_topic_move and 20261223205701_task_topic_status (ADR-906 section 12, invariant
6; inventory V-PR2190-b): the handover from the previous trigger `hub.task_workflow_status`, which took no lock of the
workflow's row, to the one of 20261223205700, which holds it `FOR SHARE` for a task that enters a status.

A transaction that wrote a task under the previous trigger holds a lock on `hub.workflow_status` (the trigger read the
task's status) until it ends, and 20261223205700 adds a column to that table (`archive_noted_at`) before its backfill:
so the migration waits for the transaction, and its backfill sees the task and names the status archived meanwhile,
which the task holds. A write the backfill could still miss is the job's: `workflows.moves` goes round every topic for
good and records the move of every status a topic's tasks hold that is no live status of its workflow and that no
move names (`moves.reconcile`; the previous code's writes in `test_topic_move_reconcile.py`) - here it finds nothing
more."""

from __future__ import annotations

import shutil
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg

from agent_core.record.connection import parse_connection_string
from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from agent_hub.db.pool import open_pool
from agent_hub.workflows import moves
from tests.platform.hub.conftest import HubDatabase, uuid7

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
NAME = "topic_move"
AT = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
ORG, WG, ADMIN, OWNER = uuid7(), uuid7(), uuid7(), uuid7()
WORKFLOW, TOPIC = uuid7(), uuid7()
DEFAULTS = {category: uuid7() for category in ("todo", "inProgress", "completed")}
GOING, TAKING_OVER = uuid7(), uuid7()


def _previous(hub_db: HubDatabase, tmp_path: Path) -> None:
    """The schema of the hub before 20261223205700_topic_move: the previous trigger."""
    previous = tmp_path / "previous"
    previous.mkdir()
    own = next(path.name for path in MIGRATIONS.glob("*.sql") if path.name.endswith(f"_{NAME}.sql"))
    files = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.name < own]
    for path in files:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(files)}", 0)


def _configuration(writer: psycopg.Connection[Any]) -> None:
    """A workflow with its three default statuses and two own ones of `inProgress`, used by the topic."""
    writer.execute(
        "INSERT INTO hub.workflow (id, org_id, version, created_by, created_at) VALUES (%s, %s, 1, %s, %s)",
        (WORKFLOW, ORG, ADMIN, AT),
    )
    statuses = [(found, category, True) for category, found in DEFAULTS.items()]
    statuses += [(GOING, "inProgress", False), (TAKING_OVER, "inProgress", False)]
    for position, (found, category, default) in enumerate(statuses):
        writer.execute(
            "INSERT INTO hub.workflow_status (id, workflow_id, org_id, category, position, category_default)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            (found, WORKFLOW, ORG, category, position, default),
        )
    writer.execute(
        "INSERT INTO hub.topic_workflow (topic_id, org_id, workflow_id, updated_by, updated_at)"
        " VALUES (%s, %s, %s, %s, %s)",
        (TOPIC, ORG, WORKFLOW, ADMIN, AT),
    )


def _waiting_for_a_lock(hub_db: HubDatabase) -> bool:
    with hub_db.connect(hub_db.owner_role, autocommit=True) as watcher:
        found = watcher.execute(
            "SELECT count(*) FROM pg_catalog.pg_stat_activity WHERE datname = pg_catalog.current_database()"
            " AND wait_event_type = 'Lock'"
        ).fetchone()
    return found is not None and int(found[0]) > 0


def test_a_task_written_under_the_previous_trigger_while_the_migration_runs_is_named_by_a_move(
    hub_db: HubDatabase, tmp_path: Path
) -> None:
    _previous(hub_db, tmp_path)
    task = uuid7()
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        _configuration(writer)
    answers: list[tuple[str, int]] = []
    with hub_db.connect(hub_db.writer_role) as incoming:
        # a task enters the status under the previous trigger, which takes no lock of the workflow's row
        incoming.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at,"
            " topic_id, status, status_id) VALUES (%s, %s, %s, %s, 'idle', %s, %s, %s, %s, 'inProgress', %s)",
            (task, ORG, WG, OWNER, AT, AT, AT, TOPIC, GOING),
        )
        with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
            # the previous code archives the status meanwhile; it cannot see the uncommitted task
            writer.execute(
                "UPDATE hub.workflow_status SET archived_at = %s, archived_by = %s, move_to = %s WHERE id = %s",
                (AT, ADMIN, TAKING_OVER, GOING),
            )
        worker = threading.Thread(target=lambda: answers.append(run_migrate(hub_db.migrate_env())))
        worker.start()
        deadline = time.monotonic() + 30.0
        while worker.is_alive() and not _waiting_for_a_lock(hub_db):
            assert time.monotonic() < deadline, "the migration neither ended nor waited for the task's transaction"
            time.sleep(0.05)
        assert worker.is_alive(), "the migrations ended before the task's transaction did"
        incoming.commit()
    worker.join(timeout=60.0)
    assert answers == [(f"applied {len(load_migrations())}", 0)]

    def recorded() -> list[tuple[Any, ...]]:
        with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
            return writer.execute(
                "SELECT statuses, state, org_id FROM hub.topic_move WHERE topic_id = %s", (TOPIC,)
            ).fetchall()

    # the backfill, which ran after the task's transaction ended, names the archived status the task holds
    assert recorded() == [([GOING], "running", ORG)]
    pool = open_pool(parse_connection_string(hub_db.writer_url), min_size=1, max_size=2)
    try:
        context = SimpleNamespace(pool=pool, clock=lambda: AT)
        # the job's rounds after the migration find nothing more to record
        assert moves.reconcile(context) == 0
        assert moves.reconcile(context) == 0
    finally:
        pool.close()
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        held = writer.execute("SELECT status_id FROM hub.task WHERE id = %s", (task,)).fetchone()
    # the task holds the archived status, and a running move of its topic names it: the job moves it
    assert held == (GOING,)
    assert recorded() == [([GOING], "running", ORG)]
