"""MIG-01 for migration `20261211180655_workflows` (ADR-906 section 1, work package WM-02): on the schema before it,
with tasks and their audit rows, it changes no value of an existing task but gives each the time of its last status
change - the newest audited status change, else the time it was closed, else the time it was created -, leaves every
task in the default status of its category, and the statements of the previous hub release keep working on the new
schema."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from tests.platform.hub.conftest import HubDatabase, uuid7

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
NAME = "20261211180655_workflows"
AT = datetime(2026, 12, 9, 9, 0, tzinfo=UTC)
INSERT = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, closed_at)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
)


def _previous(hub_db: HubDatabase, tmp_path: Path) -> None:
    """The schema of the hub before this migration."""
    previous = tmp_path / "previous"
    previous.mkdir()
    files = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.stem < NAME]
    for path in files:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(files)}", 0)


def _audit(writer: Any, ids: tuple[UUID, UUID, UUID], task: UUID, action: str, at: datetime, **detail: Any) -> None:
    org, wg, user = ids
    row = AuditRow(
        at=at,
        actor_kind="user",
        actor_id=user,
        action=action,
        result="ok",
        org_id=org,
        wg_id=wg,
        task_id=task,
        target_kind="task",
        target_id=str(task),
        detail=detail,
    )
    append_audit(writer, row)


def test_it_applies_on_the_previous_schema_with_data(hub_db: HubDatabase, tmp_path: Path) -> None:
    _previous(hub_db, tmp_path)
    org, wg, user = (uuid7() for _ in range(3))
    ids = (org, wg, user)
    plain, closed, moved, audited_close, later = (uuid7() for _ in range(5))
    hour = timedelta(hours=1)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        for task, state, closed_at in (
            (plain, "idle", None),
            (closed, "closed", AT + hour),
            (moved, "idle", None),
            (audited_close, "closed", AT + hour),
        ):
            writer.execute(INSERT, (task, org, wg, user, state, AT, closed_at or AT, AT, closed_at))
        # a status change and, after it, a change of another field: the status change is the time
        _audit(writer, ids, moved, "task.fields", AT + 2 * hour, status="todo")
        _audit(writer, ids, moved, "task.fields", AT + 3 * hour, urgency="high")
        # a close audited after the row's own time, and an earlier status change: the newest of them
        _audit(writer, ids, audited_close, "task.fields", AT + hour, status="inProgress")
        _audit(writer, ids, audited_close, "task.close", AT + 4 * hour, by="user")
        before = writer.execute(
            "SELECT id, status, urgency, state, created_at, state_at, closed_at FROM hub.task ORDER BY id"
        ).fetchall()

    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)

    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        after = writer.execute(
            "SELECT id, status, urgency, state, created_at, state_at, closed_at FROM hub.task ORDER BY id"
        ).fetchall()
        assert after == before
        found = {
            task: rest
            for task, *rest in writer.execute("SELECT id, status_at, status_id, resolution_id FROM hub.task").fetchall()
        }
        assert found == {
            plain: [AT, None, None],
            closed: [AT + hour, None, None],
            moved: [AT + 2 * hour, None, None],
            audited_close: [AT + 4 * hour, None, None],
        }
        # the backfill is no change of a kept value: nothing was written to the history of a task
        history = writer.execute("SELECT count(*) FROM hub.row_history WHERE table_name = 'task'").fetchall()
        assert history == [(0,)]
        # the statements of the previous release on the new schema: an insert and a close without the new columns
        writer.execute(INSERT, (later, org, wg, user, "idle", AT + 5 * hour, AT + 5 * hour, AT + 5 * hour, None))
        writer.execute(
            "UPDATE hub.task SET state = 'closed', state_at = %s, closed_at = %s WHERE id = %s",
            (AT + 6 * hour, AT + 6 * hour, plain),
        )
        written = {
            task: rest
            for task, *rest in writer.execute(
                "SELECT id, status, status_at, status_id FROM hub.task WHERE id = ANY(%s)", ([later, plain],)
            ).fetchall()
        }
    assert written == {
        later: ["inProgress", AT + 5 * hour, None],
        plain: ["completed", AT + 6 * hour, None],
    }
