"""MIG-01 for migration 20261226222000_orchestrator_notes (ADR-2925): it applies on the previous schema with data.
Every task and session whose snapshot is the built-in `orchestrator` with the types of ADR-2807 gets `pull.note` and
`pull.note_list` and keeps its read reach; a snapshot of that name with other operation types, every other profile and
a missing snapshot stay as they are; the old snapshots are kept; a second run changes nothing."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any
from uuid import UUID

from agent_hub.db.migrate import run_migrate
from agent_hub.profiles.model import (
    BUILTIN,
    ORCHESTRATOR,
    ORCHESTRATOR_LOOKUPS,
    ORCHESTRATOR_NOTES,
    ORCHESTRATOR_WRITES,
)
from tests.platform.hub.agents.test_orchestrator_mission_writes import AT, MIGRATIONS, ORG, OWNER, WG, _session, _task
from tests.platform.hub.conftest import HubDatabase

NAME = "orchestrator_notes"
BEFORE = {"name": ORCHESTRATOR, "operations": sorted(ORCHESTRATOR_LOOKUPS | ORCHESTRATOR_WRITES), "reads": "all"}
AFTER = {**BEFORE, "operations": sorted({*BEFORE["operations"], *ORCHESTRATOR_NOTES})}


def test_the_migration_gives_the_hosted_orchestrators_the_notes(hub_db: HubDatabase, tmp_path: Path) -> None:
    assert set(AFTER["operations"]) - set(BEFORE["operations"]) == {"pull.note", "pull.note_list"}
    previous = tmp_path / "previous"
    previous.mkdir()
    own = next(path.name for path in MIGRATIONS.glob("*.sql") if NAME in path.name)
    files = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.name < own]
    for path in files:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(files)}", 0)
    partial = {**BEFORE, "operations": sorted(ORCHESTRATOR_LOOKUPS)}
    renamed = {**BEFORE, "name": "looking"}  # the same types under another name: an own profile gains nothing
    kinds: list[tuple[dict[str, Any] | None, dict[str, Any] | None]] = [
        (BEFORE, AFTER),
        ({**BEFORE, "reads": "workgroup"}, {**AFTER, "reads": "workgroup"}),
    ]
    kinds += [(same, same) for same in (AFTER, partial, renamed, BUILTIN["review"].as_json(), None)]
    expected: dict[str, dict[UUID, dict[str, Any] | None]] = {"task": {}, "session": {}}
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
            expected["task"][task], expected["session"][session] = after, after
            if before is not None and before != after:
                changed += [("task", str(task), before), ("session", str(session), before)]
    shutil.copy(MIGRATIONS / own, previous / own)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(files) + 1}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        assert dict(writer.execute("SELECT id, agent_profile FROM hub.task").fetchall()) == expected["task"]
        assert dict(writer.execute("SELECT id, agent_profile FROM hub.session").fetchall()) == expected["session"]
        kept = writer.execute(
            "SELECT table_name, op, row_key, old_values, sel_kind, sel_id FROM hub.row_history"
            " WHERE table_name IN ('task', 'session') AND old_values ? 'agent_profile'"
        ).fetchall()
    # E-66: the old snapshot of every changed task and session row is kept, in the form of the history triggers
    assert len(changed) == len(kept) == 4
    for kind, key, old in changed:
        assert (kind, "update", {"id": key}, {"agent_profile": old}, kind, UUID(key)) in kept
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"unchanged {len(files) + 1}", 0)
