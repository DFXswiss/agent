"""MIG-01 for migration `20261223193552_topic_per_org` (ADR-906 section 1, "A topic's identity"): on the schema before
it, with rows a second organization wrote through a topic with the ref of the first one's topic, it repairs them
without deleting a row - a topic whose row names another organization's workflow goes back to the built-in default
workflow, a task and a board's map that name another organization's status let go of it, a key numbered from another
organization's counter ends -, keeps every row that was right as it was, and keys the tables by organization and
topic."""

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
from agent_hub.workflows import topic_repair
from tests.platform.hub.conftest import HubDatabase, uuid7

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
NAME = "20261223193552_topic_per_org"
AT = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
TASK = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, topic_id,"
    " status, status_id) VALUES (%s, %s, %s, %s, 'working', %s, %s, %s, %s, 'inProgress', %s)"
)


def _previous(hub_db: HubDatabase, tmp_path: Path) -> None:
    """The schema of the hub before this migration."""
    previous = tmp_path / "previous"
    previous.mkdir()
    files = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.stem < NAME]
    for path in files:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(files)}", 0)


def _through(hub_db: HubDatabase, tmp_path: Path) -> None:
    """This migration on the schema before it, without the later ones: a later index built concurrently on `hub.task`
    (`20261224022723_topic_per_org_indexes`) waits for every older transaction that wrote the table, and the run ends
    `failed lock` after its lock timeout (`agent_hub.db.migrate`), so it runs once the open writer ended."""
    through = tmp_path / "through"
    through.mkdir()
    files = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.stem <= NAME]
    for path in files:
        shutil.copy(path, through / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=through) == (f"applied {len(files)}", 0)


def test_it_repairs_the_rows_written_across_organizations(hub_db: HubDatabase, tmp_path: Path) -> None:
    _previous(hub_db, tmp_path)
    ours, theirs, wg, other_wg, user = (uuid7() for _ in range(5))
    overwritten, shared = uuid7(), uuid7()
    our_flow, their_flow, review = uuid7(), uuid7(), uuid7()
    our_task, their_task, board, column, mapped = (uuid7() for _ in range(5))
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        for flow, org in ((our_flow, ours), (their_flow, theirs)):
            writer.execute(
                "INSERT INTO hub.workflow (id, org_id, created_by, created_at) VALUES (%s, %s, %s, %s)",
                (flow, org, user, AT),
            )
        writer.execute(
            "INSERT INTO hub.workflow_status (id, workflow_id, org_id, category, position) VALUES (%s, %s, %s, %s, 0)",
            (review, our_flow, ours, "inProgress"),
        )
        # our topic's row as the other organization's `PUT` left it: its workflow, its mapping
        writer.execute(
            "INSERT INTO hub.topic_workflow (topic_id, org_id, workflow_id, mapping, updated_by, updated_at)"
            " VALUES (%s, %s, %s, '{\"a\": null}', %s, %s)",
            (overwritten, ours, their_flow, user, AT),
        )
        # a topic of ours that is right, with keys started by us
        writer.execute(
            "INSERT INTO hub.topic_workflow (topic_id, org_id, workflow_id, updated_by, updated_at)"
            " VALUES (%s, %s, %s, %s, %s)",
            (shared, ours, our_flow, user, AT),
        )
        writer.execute(
            "INSERT INTO hub.topic_key_counter (topic_id, org_id, started_by, started_at) VALUES (%s, %s, %s, %s)",
            (shared, ours, user, AT),
        )
        # our task and the other organization's task with the same topic ref, both in our status: the trigger of the
        # previous schema kept it for both, and numbered both from our counter
        writer.execute(TASK, (our_task, ours, wg, user, AT, AT, AT, shared, review))
        writer.execute(TASK, (their_task, theirs, other_wg, user, AT, AT, AT, shared, review))
        # the other organization's board of the topic that maps our status
        writer.execute(
            "INSERT INTO hub.board (id, org_id, topic_id, mode, swimlane, position, created_by, created_at, updated_by,"
            " updated_at) VALUES (%s, %s, %s, 'kanban', 'none', 0, %s, %s, %s, %s)",
            (board, theirs, shared, user, AT, user, AT),
        )
        writer.execute(
            "INSERT INTO hub.board_column (id, board_id, org_id, position) VALUES (%s, %s, %s, 0)",
            (column, board, theirs),
        )
        writer.execute(
            "INSERT INTO hub.board_column_status (id, board_id, column_id, org_id, status_id, added_at)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            (mapped, board, column, theirs, review, AT),
        )
        assert writer.execute("SELECT status_id FROM hub.task WHERE id = %s", (their_task,)).fetchone() == (review,)
        assert writer.execute("SELECT task_id, number FROM hub.task_key ORDER BY number").fetchall() == [
            (our_task, 1),
            (their_task, 2),
        ]

    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)

    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        topics = writer.execute(
            "SELECT topic_id, org_id, workflow_id, mapping FROM hub.topic_workflow ORDER BY topic_id"
        ).fetchall()
        assert topics == sorted([(overwritten, ours, None, {}), (shared, ours, our_flow, {})])
        statuses = dict(writer.execute("SELECT id, status_id FROM hub.task").fetchall())
        assert statuses == {our_task: review, their_task: None}
        ((ended,),) = writer.execute("SELECT ended_at FROM hub.board_column_status WHERE id = %s", (mapped,)).fetchall()
        assert ended is not None
        found = writer.execute("SELECT task_id, number, ended_at IS NULL FROM hub.task_key ORDER BY number").fetchall()
        assert found == [(our_task, 1, True), (their_task, 2, False)]
        # every overwritten value is kept
        kept = dict(
            writer.execute(
                "SELECT table_name, count(*) FROM hub.row_history WHERE table_name IN"
                " ('topic_workflow', 'task', 'board_column_status', 'task_key') GROUP BY table_name"
            ).fetchall()
        )
        assert set(kept) == {"topic_workflow", "task", "board_column_status", "task_key"}
        # the tables are keyed by organization and topic: the other organization's rows of the same ref fit - but for
        # the one row of `hub.topic_workflow` a ref keeps until the later stage (the previous release's upsert names
        # the key by `topic_id`)
        with pytest.raises(psycopg.errors.UniqueViolation) as refused:
            writer.execute(
                "INSERT INTO hub.topic_workflow (topic_id, org_id, workflow_id, updated_by, updated_at)"
                " VALUES (%s, %s, %s, %s, %s)",
                (shared, theirs, their_flow, user, AT),
            )
        assert refused.value.diag.constraint_name == "topic_workflow_pkey"
        writer.execute(
            "INSERT INTO hub.topic_key_counter (topic_id, org_id, started_by, started_at) VALUES (%s, %s, %s, %s)",
            (shared, theirs, user, AT),
        )
        writer.execute(
            "INSERT INTO hub.task_key (topic_id, number, task_id, org_id, assigned_at) VALUES (%s, 1, %s, %s, %s)",
            (shared, their_task, theirs, AT),
        )
        for org in (ours, theirs):
            writer.execute(
                "INSERT INTO hub.topic_type (id, topic_id, org_id, issue_type, position) VALUES (%s, %s, %s, 'bug', 0)",
                (uuid7(), shared, org),
            )
        # a task of the other organization takes no status of our topic's workflow
        writer.execute("UPDATE hub.task SET status_id = %s WHERE id = %s", (review, their_task))
        assert writer.execute("SELECT status_id FROM hub.task WHERE id = %s", (their_task,)).fetchone() == (None,)
        assert _key_of(writer, shared, review, "inProgress") == str(review)


def _step(hub_db: HubDatabase) -> int | None:
    """One pass of the job `workflows.topic_repair` in its own transaction."""
    with hub_db.connect(hub_db.writer_role) as connection, connection.transaction():
        return topic_repair.step(connection, AT)


def _handover(hub_db: HubDatabase) -> tuple[bool, bool, int] | None:
    """`(noted, repaired, rows)` of the job's row."""
    with hub_db.connect(hub_db.writer_role, autocommit=True) as reader:
        found = reader.execute(
            "SELECT waiting IS NOT NULL, repaired_at IS NOT NULL, repaired FROM hub.topic_org_handover"
        ).fetchone()
    return None if found is None else (bool(found[0]), bool(found[1]), int(found[2]))


def _kept(writer: psycopg.Connection[Any]) -> int:
    """The rows of `hub.row_history` of the task table."""
    found = writer.execute("SELECT count(*) FROM hub.row_history WHERE table_name = 'task'").fetchone()
    return 0 if found is None else int(found[0])


def test_a_write_of_the_previous_code_that_commits_after_the_migration_s_repair_is_repaired_by_the_job(
    hub_db: HubDatabase, tmp_path: Path
) -> None:
    """A transaction of the previous hub code that ran the replaced trigger before the migration and commits after it:
    the migration's repair cannot see its write, the job waits for it without a lock and repairs it once it ended."""
    _previous(hub_db, tmp_path)
    ours, theirs, other_wg, user = (uuid7() for _ in range(4))
    shared, our_flow, review, their_task = uuid7(), uuid7(), uuid7(), uuid7()
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        writer.execute(
            "INSERT INTO hub.workflow (id, org_id, created_by, created_at) VALUES (%s, %s, %s, %s)",
            (our_flow, ours, user, AT),
        )
        writer.execute(
            "INSERT INTO hub.workflow_status (id, workflow_id, org_id, category, position) VALUES (%s, %s, %s, %s, 0)",
            (review, our_flow, ours, "inProgress"),
        )
        writer.execute(
            "INSERT INTO hub.topic_workflow (topic_id, org_id, workflow_id, updated_by, updated_at)"
            " VALUES (%s, %s, %s, %s, %s)",
            (shared, ours, our_flow, user, AT),
        )
        writer.execute(TASK, (their_task, theirs, other_wg, user, AT, AT, AT, shared, None))
    with hub_db.connect(hub_db.writer_role) as old:
        # the previous code puts the other organization's task into our status; the replaced trigger keeps it
        old.execute("UPDATE hub.task SET status_id = %s WHERE id = %s", (review, their_task))
        assert old.execute("SELECT status_id FROM hub.task WHERE id = %s", (their_task,)).fetchone() == (review,)
        # the migration runs and commits meanwhile, without waiting for the open transaction
        _through(hub_db, tmp_path)
        assert _handover(hub_db) == (False, False, 0)
        # the job notes the open transaction (it holds a lock on `hub.topic_workflow`) and waits for it
        assert _step(hub_db) is None
        assert _step(hub_db) is None
        assert _handover(hub_db) == (True, False, 0)
        old.commit()
    # the later migrations, among them the concurrent index builds, once the writer ended
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        # the write committed after the migration's repair: the task holds our status
        assert writer.execute("SELECT status_id FROM hub.task WHERE id = %s", (their_task,)).fetchone() == (review,)
        before = _kept(writer)
    assert _step(hub_db) == 1
    assert _handover(hub_db) == (True, True, 1)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        assert writer.execute("SELECT status_id FROM hub.task WHERE id = %s", (their_task,)).fetchone() == (None,)
        # the overwritten status is kept
        assert _kept(writer) == before + 1
        # from now on every writer runs the new trigger: nothing is left for a repair
        writer.execute("UPDATE hub.task SET status_id = %s WHERE id = %s", (review, their_task))
        assert writer.execute("SELECT status_id FROM hub.task WHERE id = %s", (their_task,)).fetchone() == (None,)
    assert _step(hub_db) == 0
    assert _handover(hub_db) == (True, True, 1)


def _key_of(writer: object, topic: UUID, status: UUID, category: str) -> str:
    found = writer.execute(  # type: ignore[attr-defined]
        "SELECT hub.board_status_key(%s, %s, %s)", (topic, status, category)
    ).fetchone()
    return str(found[0])
