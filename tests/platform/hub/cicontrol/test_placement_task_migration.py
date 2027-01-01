"""MIG-01 for migrations 20270101185500_ci_placement_task and 20270101205000_ci_placement_task_ended: the placements of
the hub's own checks get the task of their head, the ended ones and those the previous hub code inserts on the new
schema as well, so a page also goes on behind one that had ended before; and no row of the history comes of it."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path

from psycopg import Connection

from agent_hub.cicontrol import waits as waits_page
from agent_hub.db import migrate
from agent_hub.db.migrate import run_migrate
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


def test_the_placements_of_the_hubs_checks_get_the_task_of_their_head(hub_db: HubDatabase, tmp_path: Path) -> None:
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.name < TASK:
            shutil.copy(path, tmp_path / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=tmp_path)[1] == 0
    org, repo, wg, head, task, session = (uuid7() for _ in range(6))

    def placed(connection: Connection, name: str, state: str) -> str:
        check, placement = uuid7(), uuid7()
        connection.execute(CHECK, (check, head, org, name, NOW, NOW))
        ended = NOW if state == "ended" else None
        connection.execute(PLACEMENT, (placement, check, session, wg, state, NOW, ended))
        return str(placement)

    with hub_db.admin() as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")  # the head needs no session here
        admin.execute(REPO, (repo, org, NOW))
        admin.execute(HEAD, (head, org, repo, wg, task, session, NOW, NOW))
        waits, over = placed(admin, "waits", "requested"), placed(admin, "over", "ended")
    assert run_migrate(hub_db.migrate_env())[1] == 0
    with hub_db.admin() as admin, admin.transaction():
        admin.execute("ALTER TABLE hub.ci_placement DROP CONSTRAINT ci_placement_session_id_fkey")
        later = placed(admin, "later", "requested")  # as the previous hub code inserts it
        kept = dict(admin.execute("SELECT id::text, task_id::text FROM hub.ci_placement").fetchall())
        assert kept == {waits: str(task), over: str(task), later: str(task)}
        behind = {"before": over, "task": task, "wg": wg}
        assert admin.execute(waits_page._PLACE, behind).fetchone() == (2, NOW)
        history = "SELECT count(*) FROM hub.row_history WHERE table_name = 'ci_placement'"
        assert admin.execute(history).fetchone() == (0,)
