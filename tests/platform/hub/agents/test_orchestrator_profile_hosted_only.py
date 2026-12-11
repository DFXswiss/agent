"""MIG-01 for migration 0092_orchestrator_profile_hosted_only (ADR-320 section 3): it applies on the previous schema
with data. A task created as a hosted orchestrator (its `task.create` audit row with `orchestrator: true`, or one
that `hub.hosted_orchestrator` or `hub.hosted_orchestrator_task` names) keeps its snapshot of the built-in profile
`orchestrator`, or gets it when its snapshot differs, and its child sessions with another snapshot name get the name
`orchestrator`; any other task with that snapshot, and a child session of such a task with it, keeps its operation
types and read reach under the name `orchestrator_assigned`, which is not locked; other profiles stay. Every later
migration runs as well: `20261210170003_orchestrator_read_only_lookups` then gives the built-in snapshots their
read-only lookups (ADR-912)."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.agents import hosted
from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from agent_hub.errors import HubError
from agent_hub.profiles.model import BUILTIN, ORCHESTRATOR
from agent_hub.sessions.taskstate import Actor, TaskRow, audit
from tests.platform.hub.conftest import HubDatabase, uuid7

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
NAME = "orchestrator_profile_hosted_only"
AT = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
ORG, WG, OWNER = uuid7(), uuid7(), uuid7()
SNAPSHOT = BUILTIN[ORCHESTRATOR].as_json()
"""The built-in snapshot after every migration (since `20261210170003_orchestrator_read_only_lookups` with the
read-only lookups of ADR-912)."""
BEFORE = {"name": ORCHESTRATOR, "operations": [], "reads": "all"}
"""The built-in snapshot as the data held it when `0092` ran (no operation type)."""
REVIEW = BUILTIN["review"].as_json()
RENAMED = "orchestrator_assigned"


def _task(writer: psycopg.Connection[Any], profile: dict[str, Any] | None, *, hosted: bool | None) -> UUID:
    """A task with `profile`; `hosted` writes its `task.create` audit row (with `orchestrator: true` when True)."""
    task = uuid7()
    writer.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at,"
        " agent_profile) VALUES (%s, %s, %s, %s, 'idle', %s, %s, %s, %s)",
        (task, ORG, WG, OWNER, AT, AT, AT, None if profile is None else Jsonb(profile)),
    )
    if hosted is not None:
        detail = {"origin": "browser", **({"orchestrator": True} if hosted else {})}
        row = TaskRow(task, ORG, WG, OWNER, "idle", None)
        audit(writer, Actor("user", OWNER), "task.create", row, AT, detail=detail)
    return task


def _child_session(writer: psycopg.Connection[Any], task: UUID, profile: dict[str, Any]) -> UUID:
    """A main session of `task` and a child of it started with the snapshot `profile`; the child's ID."""
    main, child = uuid7(), uuid7()
    for session, parent, depth, snapshot in ((main, None, 0, None), (child, main, 1, Jsonb(profile))):
        writer.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, parent_session_id, depth, state,"
            " created_at, agent_profile) VALUES (%s, %s, %s, %s, %s, %s, %s, 'stopped', %s, %s)",
            (session, task, ORG, WG, OWNER, parent, depth, AT, snapshot),
        )
    return child


def test_the_migration_keeps_the_orchestrator_profile_only_on_hosted_tasks(hub_db: HubDatabase, tmp_path: Path) -> None:
    previous = tmp_path / "previous"
    previous.mkdir()
    own = next(path.name for path in MIGRATIONS.glob("*.sql") if NAME in path.name)
    files = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.name < own]
    for path in files:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(files)}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        replaced = _task(writer, BEFORE, hosted=True)  # an earlier hosted task: its user's row names a newer one
        current = _task(writer, BEFORE, hosted=True)
        writer.execute(
            "INSERT INTO hub.hosted_orchestrator (user_id, task_id, created_at) VALUES (%s, %s, %s)",
            (OWNER, current, AT),
        )
        named = _task(writer, BEFORE, hosted=None)  # named by the row alone
        writer.execute(
            "INSERT INTO hub.hosted_orchestrator (user_id, task_id, created_at) VALUES (%s, %s, %s)",
            (uuid7(), named, AT),
        )
        numbered = _task(writer, REVIEW, hosted=None)  # named by its own row alone (ADR-432 section 7)
        writer.execute(
            "INSERT INTO hub.hosted_orchestrator_task (task_id, user_id, created_at, number) VALUES (%s, %s, %s, 2)",
            (numbered, OWNER, AT),
        )
        changed = _task(writer, REVIEW, hosted=True)  # a hosted task with another snapshot
        cleared = _task(writer, None, hosted=True)  # a hosted task without a snapshot
        assigned = _task(writer, BEFORE, hosted=False)  # an ordinary task with the built-in profile
        unaudited = _task(writer, BEFORE, hosted=None)
        narrow = _task(writer, {**BEFORE, "reads": "task"}, hosted=False)
        review = _task(writer, REVIEW, hosted=False)
        plain = _task(writer, None, hosted=False)
        assigned_child = _child_session(writer, review, BEFORE)  # a child of an ordinary task with the profile
        hosted_child = _child_session(writer, current, BEFORE)
        changed_child = _child_session(writer, changed, REVIEW)  # a child of a hosted task with another snapshot
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        profiles = {row[0]: row[1] for row in writer.execute("SELECT id, agent_profile FROM hub.task").fetchall()}
        children = {
            row[0]: row[1]
            for row in writer.execute(
                "SELECT id, agent_profile FROM hub.session WHERE id IN (%s, %s, %s)",
                (assigned_child, hosted_child, changed_child),
            ).fetchall()
        }
        mains = writer.execute(
            "SELECT count(*) FROM hub.session WHERE parent_session_id IS NULL AND agent_profile IS NOT NULL"
        ).fetchone()
    assert children == {
        assigned_child: {"name": RENAMED, "operations": [], "reads": "all"},
        hosted_child: SNAPSHOT,
        changed_child: {**REVIEW, "name": ORCHESTRATOR},
    }
    assert mains == (0,)  # a session without a snapshot keeps none
    restored = (replaced, current, named, numbered, changed, cleared)
    assert [profiles[task] for task in restored] == [SNAPSHOT] * len(restored)
    renamed = {"name": RENAMED, "operations": [], "reads": "all"}
    assert [profiles[task] for task in (assigned, unaudited)] == [renamed, renamed]
    assert profiles[narrow] == {**renamed, "reads": "task"}
    assert (profiles[review], profiles[plain]) == (REVIEW, None)
    # the renamed snapshot is no longer locked: its writers change it through the normal route
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        hosted.locked(writer, assigned, "review")
        for task in restored:
            with pytest.raises(HubError) as refused:
                hosted.locked(writer, task, "review")
            assert (refused.value.code, refused.value.detail) == ("forbidden", {"reason": "orchestrator"})
    assert run_migrate(hub_db.migrate_env()) == (f"unchanged {len(load_migrations())}", 0)
