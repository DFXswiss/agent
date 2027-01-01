"""MIG-01 for migration 20270101180000_device_ping_turn (ADR-4685 section 4): it applies on the previous schema with
data. An undelivered ping that an open step of its session was closed names the step's task and gets the end of the
step; the ping of a whiteboard entry, one of another level and a delivered one stay as they are."""

from __future__ import annotations

import shutil
from pathlib import Path

from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase, uuid7

STEM = "20270101180000_device_ping_turn"
MIGRATIONS = Path(migrate.__file__).with_name("migrations")


def test_an_undelivered_close_of_a_step_gets_its_end(hub_db: HubDatabase, tmp_path: Path) -> None:
    before = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.stem < STEM]
    for path in before:
        shutil.copy(path, tmp_path / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=tmp_path) == (f"applied {len(before)}", 0)
    task, close, entry, other_level, told = (uuid7() for _ in range(5))
    pings = (
        (close, "task", str(task), None),
        (entry, "task", str(uuid7()), None),
        (other_level, "workgroup", str(task), None),
        (told, "task", str(task), FIXED_NOW),
    )
    with hub_db.admin() as admin:  # the task without the rows its triggers want
        admin.execute("SET session_replication_role = replica")
        admin.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, status, created_at, state_at, last_activity_at,"
            " closed_at, number, status_at, rank) VALUES (%(id)s, %(id)s, %(id)s, %(id)s, 'closed', 'completed',"
            " %(at)s, %(at)s, %(at)s, %(at)s, 1, %(at)s, hub.rank_head(1))",
            {"id": task, "at": FIXED_NOW},
        )
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        for ping, level, ref, delivered in pings:
            writer.execute(
                "INSERT INTO hub.session_ping (id, session_id, kind, level, ref, created_at, delivered_at)"
                " VALUES (%s, %s, 'whiteboard.entry', %s, %s, %s, %s)",
                (ping, uuid7(), level, ref, FIXED_NOW, delivered),
            )
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        found = dict(writer.execute("SELECT id, step_ended_at FROM hub.session_ping").fetchall())
        assert found == {close: FIXED_NOW, entry: None, other_level: None, told: None}
        assert writer.execute("SELECT count(*) FROM hub.device_ping_turn").fetchone() == (0,)
