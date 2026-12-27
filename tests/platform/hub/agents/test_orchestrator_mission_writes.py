"""MIG-01 for migration 20261226101500_orchestrator_mission_writes (ADR-2807): it applies on the previous schema with
data. Every task and session whose snapshot is the built-in `orchestrator` with the read-only lookups of ADR-912 gets
the coordinating writes of the mission and keeps its read reach; a snapshot of that name with other operation types,
every other profile and a missing snapshot stay as they are; the old snapshots are kept; a second run changes
nothing."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.db import migrate
from agent_hub.db.migrate import run_migrate
from agent_hub.profiles.model import BUILTIN, ORCHESTRATOR, ORCHESTRATOR_LOOKUPS, ORCHESTRATOR_WRITES
from tests.platform.hub.conftest import HubDatabase, uuid7

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
NAME = "orchestrator_mission_writes"
AT = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
ORG, WG, OWNER = uuid7(), uuid7(), uuid7()
BEFORE = {"name": ORCHESTRATOR, "operations": sorted(ORCHESTRATOR_LOOKUPS), "reads": "all"}
AFTER = {**BEFORE, "operations": sorted(ORCHESTRATOR_LOOKUPS | ORCHESTRATOR_WRITES)}
"""The snapshot this migration writes; a later one adds the notes (ADR-2925), so the test ends here."""
REVIEW = BUILTIN["review"].as_json()


def _task(writer: psycopg.Connection[Any], profile: dict[str, Any] | None) -> UUID:
    task = uuid7()
    writer.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at,"
        " agent_profile) VALUES (%s, %s, %s, %s, 'idle', %s, %s, %s, %s)",
        (task, ORG, WG, OWNER, AT, AT, AT, None if profile is None else Jsonb(profile)),
    )
    return task


def _session(writer: psycopg.Connection[Any], task: UUID, profile: dict[str, Any] | None) -> UUID:
    session = uuid7()
    writer.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, parent_session_id, depth, state,"
        " created_at, agent_profile) VALUES (%s, %s, %s, %s, %s, NULL, 0, 'stopped', %s, %s)",
        (session, task, ORG, WG, OWNER, AT, None if profile is None else Jsonb(profile)),
    )
    return session


def test_the_migration_gives_the_hosted_orchestrators_the_writes_of_the_mission(
    hub_db: HubDatabase, tmp_path: Path
) -> None:
    assert set(AFTER["operations"]) - set(BEFORE["operations"]) == {
        "github.comment",
        "github.create_issue",
        "github.update_issue",
        "github.update_pull_request",
    }
    previous = tmp_path / "previous"
    previous.mkdir()
    own = next(path.name for path in MIGRATIONS.glob("*.sql") if NAME in path.name)
    files = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.name < own]
    for path in files:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(files)}", 0)
    narrow = {**BEFORE, "reads": "workgroup"}
    partial = {**BEFORE, "operations": ["github.get_issue"]}
    renamed = {**BEFORE, "name": "looking"}  # the same types under another name: an own profile gains nothing
    kinds = [(BEFORE, AFTER), (narrow, {**AFTER, "reads": "workgroup"}), (AFTER, AFTER)]
    kinds += [(same, same) for same in (partial, renamed, REVIEW)]
    tasks: dict[UUID, dict[str, Any] | None] = {}
    sessions: dict[UUID, dict[str, Any] | None] = {}
    changed: list[tuple[str, str, dict[str, Any]]] = []
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        writer.execute(
            "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
            " VALUES (%s, false, %s, %s, %s, 0, 'h')",
            (ORG, WG, OWNER, AT),
        )
        for before, after in kinds:
            task = _task(writer, before)
            session = _session(writer, task, before)
            tasks[task], sessions[session] = after, after
            if before != after:
                changed += [("task", str(task), before), ("session", str(session), before)]
        plain = _task(writer, None)
        tasks[plain], sessions[_session(writer, plain, None)] = None, None
    shutil.copy(MIGRATIONS / own, previous / own)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(files) + 1}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        found_tasks = dict(writer.execute("SELECT id, agent_profile FROM hub.task").fetchall())
        found_sessions = dict(writer.execute("SELECT id, agent_profile FROM hub.session").fetchall())
        kept = writer.execute(
            "SELECT table_name, op, row_key, old_values, sel_kind, sel_id FROM hub.row_history"
            " WHERE table_name IN ('task', 'session') AND old_values ? 'agent_profile'"
        ).fetchall()
    assert found_tasks == tasks
    assert found_sessions == sessions
    # E-66: the old snapshot of every changed task and session row is kept, in the form of the history triggers
    assert sorted((row[0], str(row[5]), row[3]["agent_profile"]["reads"]) for row in kept) == sorted(
        (kind, key, old["reads"]) for kind, key, old in changed
    )
    assert all(row[3]["agent_profile"]["operations"] == BEFORE["operations"] for row in kept)
    assert all((row[1], row[2], row[4]) == ("update", {"id": str(row[5])}, row[0]) for row in kept)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"unchanged {len(files) + 1}", 0)
