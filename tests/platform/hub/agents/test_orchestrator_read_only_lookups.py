"""MIG-01 for migration 20261210170003_orchestrator_read_only_lookups (ADR-912 section 5): it applies on the previous
schema with data. Every stored profile with `browser.open` but without the new right `browser.input` - task and session
snapshots and the definitions of organizations and workgroups - gets the right, in sorted order, so nobody loses a
browser tool; the orchestrator's snapshots are left out. Every task and session whose snapshot is the old built-in
`orchestrator` (the name and no operation type) gets the read-only lookups of the new built-in profile and keeps its
read reach; a snapshot of that name with other operation types, every other profile and a missing snapshot stay as
they are; a second run changes nothing."""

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
from agent_hub.profiles.model import BUILTIN, ORCHESTRATOR, ORCHESTRATOR_LOOKUPS
from tests.platform.hub.conftest import HubDatabase, uuid7

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
NAME = "orchestrator_read_only_lookups"
AT = datetime(2026, 12, 10, 17, 0, tzinfo=UTC)
ORG, WG, OWNER = uuid7(), uuid7(), uuid7()
BEFORE = {"name": ORCHESTRATOR, "operations": [], "reads": "all"}
AFTER = {"name": ORCHESTRATOR, "operations": sorted(ORCHESTRATOR_LOOKUPS), "reads": "all"}
"""The snapshot this migration writes; a later one adds the writes of the mission (ADR-2807), so the test ends here."""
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


def test_the_migration_gives_the_old_orchestrator_snapshots_the_read_only_lookups(
    hub_db: HubDatabase, tmp_path: Path
) -> None:
    previous = tmp_path / "previous"
    previous.mkdir()
    own = next(path.name for path in MIGRATIONS.glob("*.sql") if NAME in path.name)
    files = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.name < own]
    for path in files:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(files)}", 0)
    narrow_snapshot = {**BEFORE, "reads": "workgroup"}
    other_types = {**BEFORE, "operations": ["github.get_issue"]}
    assigned = {**BEFORE, "name": "orchestrator_assigned"}
    # a snapshot of the browser that predates the right: it keeps its input tools by getting browser.input, in order
    browsing = {"name": "browsing", "operations": ["browser.close", "browser.open", "github.push"], "reads": "task"}
    browsing_after = {**browsing, "operations": ["browser.close", "browser.input", "browser.open", "github.push"]}
    with_input = {**browsing, "operations": ["browser.input", "browser.open"]}  # already has it: unchanged
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        writer.execute(
            "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
            " VALUES (%s, false, %s, %s, %s, 0, 'h')",
            (ORG, WG, OWNER, AT),
        )
        for name, operations in (
            ("browsing", ["browser.open", "github.push"]),
            ("reader", ["github.get_issue"]),
            ("acting", ["browser.input", "browser.open"]),
        ):
            writer.execute(
                "INSERT INTO hub.agent_profile (scope, scope_id, org_id, name, operations, reads, updated_by,"
                " updated_at) VALUES ('org', %s, %s, %s, %s, 'all', %s, %s)",
                (ORG, ORG, name, operations, OWNER, AT),
            )
        hosted = _task(writer, BEFORE)
        narrow = _task(writer, narrow_snapshot)
        partial = _task(writer, other_types)
        renamed = _task(writer, assigned)
        review = _task(writer, REVIEW)
        plain = _task(writer, None)
        browser_task = _task(writer, browsing)
        acting = _task(writer, with_input)
        looking = _task(writer, AFTER)  # an orchestrator that already looks up pages never gets the right
        tasks: dict[UUID, dict[str, Any] | None] = {
            hosted: AFTER,
            narrow: {**AFTER, "reads": "workgroup"},
            partial: other_types,
        }
        tasks.update({renamed: assigned, review: REVIEW, plain: None})
        tasks.update({browser_task: browsing_after, acting: with_input, looking: AFTER})
        hosted_session = _session(writer, hosted, BEFORE)
        browser_session = _session(writer, browser_task, browsing)
        sessions: dict[UUID, dict[str, Any] | None] = {
            hosted_session: AFTER,
            _session(writer, partial, other_types): other_types,
            _session(writer, review, REVIEW): REVIEW,
            _session(writer, plain, None): None,
            browser_session: browsing_after,
            _session(writer, looking, AFTER): AFTER,
        }
    shutil.copy(MIGRATIONS / own, previous / own)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(files) + 1}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        found_tasks = dict(writer.execute("SELECT id, agent_profile FROM hub.task").fetchall())
        found_sessions = dict(writer.execute("SELECT id, agent_profile FROM hub.session").fetchall())
        definitions = dict(writer.execute("SELECT name, operations FROM hub.agent_profile").fetchall())
        kept = writer.execute(
            "SELECT table_name, op, row_key, old_values, sel_kind, sel_id FROM hub.row_history"
            " WHERE table_name IN ('task', 'session') AND old_values ? 'agent_profile'"
        ).fetchall()
        kept_definitions = writer.execute(
            "SELECT old_values->'operations' FROM hub.row_history WHERE table_name = 'agent_profile'"
        ).fetchall()
    # E-66: the old snapshot of every changed task and session row is kept, in the form of the history triggers
    expected_kept = [
        ("task", hosted, BEFORE),
        ("task", narrow, narrow_snapshot),
        ("task", browser_task, browsing),
        ("session", hosted_session, BEFORE),
        ("session", browser_session, browsing),
    ]
    assert sorted((row[0], str(row[5]), row[3]["agent_profile"]["name"], row[3]) for row in kept) == sorted(
        (kind, str(key), old["name"], {"agent_profile": old}) for kind, key, old in expected_kept
    )
    assert all((row[1], row[2], row[4]) == ("update", {"id": str(row[5])}, row[0]) for row in kept)
    assert kept_definitions == [(["browser.open", "github.push"],)]  # the trigger of hub.agent_profile keeps it
    assert found_tasks == tasks
    assert found_sessions == sessions
    assert definitions == {
        "browsing": ["browser.input", "browser.open", "github.push"],
        "reader": ["github.get_issue"],
        "acting": ["browser.input", "browser.open"],
    }
    assert "browser.input" in REVIEW["operations"]  # the built-in roles with `run` carry it already
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"unchanged {len(files) + 1}", 0)
