"""MIG-01 for migration 0070_local_sessions_removed (ADR-484): it applies on the previous schema with data. Every live
local session ends `failed` with `local_session_removed` and a transition of the hub; its task fails with the same
reason when that session is its newest main session and nothing else works in it; the attention records of those
tasks are derived again by `attention.backfill`; ended local sessions, other sessions and closed tasks are left as
they were."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg

from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from tests.platform.hub.conftest import HubDatabase, uuid7

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
NAME = "local_sessions_removed"
AT = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
ORG, WG, OWNER = uuid7(), uuid7(), uuid7()
REASON = "local_session_removed"


def _task(writer: psycopg.Connection[Any], state: str) -> object:
    task = uuid7()
    writer.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, closed_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (task, ORG, WG, OWNER, state, AT, AT, AT, AT if state == "closed" else None),
    )
    writer.execute(
        "INSERT INTO hub.task_transition (task_id, seq, state, reason, at, by_id) VALUES (%s, 1, %s, NULL, %s, %s)",
        (task, state, AT, OWNER),
    )
    writer.execute(
        "INSERT INTO hub.task_attention (task_id, org_id, wg_id, owner_id, category, reason, since, seq,"
        " subagents_total, subagents_active, updated_at) VALUES (%s, %s, %s, %s, 'working', 'starting', %s, 1, 0, 0,"
        " %s)",
        (task, ORG, WG, OWNER, AT, AT),
    )
    return task


def _session(
    writer: psycopg.Connection[Any], task: object, state: str, *, local: bool, seconds: int, parent: object = None
) -> object:
    session = uuid7()
    reason = "local_unreachable" if state == "failed" else None
    writer.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, parent_session_id, depth, state, state_reason,"
        " created_at, local_session, local_control) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (session, task, ORG, WG, OWNER, parent, 0 if parent is None else 1, state, reason,
         AT + timedelta(seconds=seconds), local, "stop" if local and state == "working" else None),
    )  # fmt: skip
    writer.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at, reported_by)"
        " VALUES (%s, 1, %s, %s, %s, %s, NULL)",
        (session, state, reason, AT, AT),
    )
    return session


def test_the_migration_ends_every_live_local_session(hub_db: HubDatabase, tmp_path: Path) -> None:
    previous = tmp_path / "previous"
    previous.mkdir()
    own = next(path.name for path in MIGRATIONS.glob("*.sql") if NAME in path.name)
    files = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.name < own]
    for path in files:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(files)}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        alone = _task(writer, "working")  # its local session is its newest main session: the task fails
        live = _session(writer, alone, "working", local=True, seconds=0)
        busy = _task(writer, "working")  # a subagent still works in it: the task stays
        busy_local = _session(writer, busy, "working", local=True, seconds=0)
        _session(writer, busy, "working", local=False, seconds=1, parent=busy_local)
        closed = _task(writer, "closed")  # a closed task stays closed, its live local session ends
        closed_local = _session(writer, closed, "requested", local=True, seconds=0)
        older = _task(writer, "idle")  # a newer main session in the cloud: only the old local one ends
        older_local = _session(writer, older, "idle", local=True, seconds=0)
        _session(writer, older, "stopped", local=False, seconds=1)
        ended = _task(writer, "failed")  # an ended local session keeps its end, and its task its record
        ended_local = _session(writer, ended, "failed", local=True, seconds=0)
        cloud = _task(writer, "working")
        cloud_session = _session(writer, cloud, "working", local=False, seconds=0)
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        sessions = {
            row[0]: row[1:]
            for row in writer.execute("SELECT id, state, state_reason, ended_at IS NOT NULL, local_control"
                                      " FROM hub.session").fetchall()
        }  # fmt: skip
        for session in (live, busy_local, closed_local, older_local):
            assert sessions[session] == ("failed", REASON, True, None)
        assert sessions[ended_local] == ("failed", "local_unreachable", False, None)
        assert sessions[cloud_session] == ("working", None, False, None)
        transitions = writer.execute(
            "SELECT seq, state, reason, reported_by FROM hub.session_transition WHERE session_id = %s ORDER BY seq",
            (live,),
        ).fetchall()
        assert transitions == [(1, "working", None, None), (2, "failed", REASON, None)]
        assert writer.execute(
            "SELECT count(*) FROM hub.session_transition WHERE session_id = %s", (ended_local,)
        ).fetchone() == (1,)
        tasks = {row[0]: row[1:] for row in writer.execute("SELECT id, state, state_reason FROM hub.task").fetchall()}
        assert tasks[alone] == ("failed", REASON)
        assert [tasks[task] for task in (busy, closed, older, ended, cloud)] == [
            ("working", None),
            ("closed", None),
            ("idle", None),
            ("failed", None),
            ("working", None),
        ]
        assert writer.execute(
            "SELECT seq, state, reason, by_id FROM hub.task_transition WHERE task_id = %s ORDER BY seq", (alone,)
        ).fetchall() == [(1, "working", None, OWNER), (2, "failed", REASON, None)]
        kept = {row[0] for row in writer.execute("SELECT task_id FROM hub.task_attention").fetchall()}
        assert kept == {ended, cloud}  # the others are derived again by `attention.backfill`
    assert run_migrate(hub_db.migrate_env()) == (f"unchanged {len(load_migrations())}", 0)
