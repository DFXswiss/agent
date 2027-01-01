"""MIG-01 for migrations 20270101185500_ci_placement_task and 20270101205000_ci_placement_task_ended: the placements of
the hub's own checks that have not ended get the task of their head, also those the previous hub code inserts on the new
schema; one that had ended before keeps none, also when a restore inserts it, and a page still goes on behind it. No row
of the history comes of it."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from psycopg import Connection

from agent_hub.cicontrol import waits as waits_page
from agent_hub.db import migrate
from agent_hub.db.migrate import run_migrate
from agent_hub.errors import HubError
from tests.platform.hub.conftest import HubDatabase, uuid7

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
TASK = "20270101185500_ci_placement_task.sql"
NOW = datetime(2027, 1, 1, 18, 0, tzinfo=UTC)
REPO = (
    "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds)"
    " VALUES (%s, %s, 'invented-org/invented-core', %s, 'ok', 60)"
)
HEAD = (
    "INSERT INTO hub.ci_head (id, org_id, repo_id, number, head_sha, base, digest, wg_id, task_id, session_id,"
    " priority, state, post_after, created_at) VALUES (%s, %s, %s, 7, repeat('a', 40), 'develop', '0123456789ab',"
    " %s, %s, %s, 2, 'open', %s, %s)"
)
CHECK = (
    "INSERT INTO hub.ci_check (id, head_id, org_id, name, place, command, cwd, cpus, timeout_seconds, n, attempt, held,"
    " state, not_before, created_at) VALUES (%s, %s, %s, %s, 0, 'make check', '.', 1, 600, 1, 1, false, 'queued',"
    " %s, %s)"
)
PLACEMENT = (
    "INSERT INTO hub.ci_placement (id, check_id, session_id, wg_id, cpus, priority, state, created_at, ended_at)"
    " VALUES (%s, %s, %s, %s, 1, 2, %s, %s, %s)"
)


def test_an_ended_placement_keeps_no_task_and_a_page_goes_on_behind_it(hub_db: HubDatabase, tmp_path: Path) -> None:
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.name < TASK:
            shutil.copy(path, tmp_path / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=tmp_path)[1] == 0
    org, repo, wg, head, task, session = (uuid7() for _ in range(6))

    def placed(connection: Connection, name: str, state: str) -> str:
        check, placement = uuid7(), uuid7()
        connection.execute(CHECK, (check, head, org, name, NOW, NOW))
        asked, ended = (NOW - timedelta(minutes=1), NOW) if state == "ended" else (NOW, None)
        connection.execute(PLACEMENT, (placement, check, session, wg, state, asked, ended))
        return str(placement)

    with hub_db.admin() as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")  # the head needs no session here
        admin.execute(REPO, (repo, org, NOW))
        admin.execute(HEAD, (head, org, repo, wg, task, session, NOW, NOW))
        waits, over = placed(admin, "waits", "requested"), placed(admin, "over", "ended")
    assert run_migrate(hub_db.migrate_env())[1] == 0
    with hub_db.admin() as admin, admin.transaction():
        admin.execute("ALTER TABLE hub.ci_placement DROP CONSTRAINT ci_placement_session_id_fkey")
        # the page before the migration ended with `over`: the next one of the task and of the run still opens
        for run in (None, head):
            page = waits_page.of_task(admin, task, wg, waits_page.Asked(run=run, before=UUID(over)))
            assert [item["check"] for item in page["waiting"]] == ["waits"]
        with pytest.raises(HubError, match="request_invalid"):  # but for its own task alone
            waits_page.of_task(admin, uuid7(), wg, waits_page.Asked(before=UUID(over)))
        later = placed(admin, "later", "requested")  # as the previous hub code inserts it
        restored = placed(admin, "restored", "ended")  # as a restore inserts one whose export names no task
        kept = dict(admin.execute("SELECT id::text, task_id::text FROM hub.ci_placement").fetchall())
        assert kept == {waits: str(task), over: None, later: str(task), restored: None}
        history = "SELECT count(*) FROM hub.row_history WHERE table_name = 'ci_placement'"
        assert admin.execute(history).fetchone() == (0,)
