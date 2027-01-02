"""MIG-01 for migration 20270101222500_core_pull_order_retired_session (ADR-1517 section 10): it applies on the previous
schema with data. An order that was retired and never delivered keeps its session in `retired_session` alone; an open
order, a delivered one and one delivered after all stay as they are."""

from __future__ import annotations

import shutil
from pathlib import Path

from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase, uuid7

STEM = "20270101222500_core_pull_order_retired_session"
MIGRATIONS = Path(migrate.__file__).with_name("migrations")


def test_an_order_retired_before_keeps_its_session_apart(hub_db: HubDatabase, tmp_path: Path) -> None:
    before = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.stem < STEM]
    for path in before:
        shutil.copy(path, tmp_path / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=tmp_path) == (f"applied {len(before)}", 0)
    session, retired, started, still_open, told, told_late, limit = (uuid7() for _ in range(7))
    orders = (
        (retired, "notice", session, FIXED_NOW, None),
        (started, "start", session, FIXED_NOW, None),
        (still_open, "notice", session, None, None),
        (told, "notice", session, None, FIXED_NOW),
        (told_late, "notice", session, FIXED_NOW, FIXED_NOW),
        (limit, "limit", None, None, None),
    )
    with hub_db.admin() as admin:  # the orders without the row of their repository
        admin.execute("SET session_replication_role = replica")
        for order, kind, of, retired_at, delivered_at in orders:
            admin.execute(
                "INSERT INTO hub.core_pull_order (id, org_id, repo_id, number, head_sha, task_id, kind, session_id,"
                " ordered_at, retired_at, delivered_at, delivered_by) VALUES (%(id)s, %(id)s, %(id)s, 7, %(head)s,"
                " %(id)s, %(kind)s, %(session)s, %(at)s, %(retired)s, %(delivered)s,"
                " CASE WHEN %(delivered)s::timestamptz IS NOT NULL THEN %(id)s::uuid END)",
                {
                    "id": order,
                    "head": "a" * 40,
                    "kind": kind,
                    "session": of,
                    "at": FIXED_NOW,
                    "retired": retired_at,
                    "delivered": delivered_at,
                },
            )
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        rows = writer.execute("SELECT id, session_id, retired_session FROM hub.core_pull_order").fetchall()
    assert {row[0]: tuple(row[1:]) for row in rows} == {
        retired: (None, session),
        started: (None, session),
        still_open: (session, None),
        told: (session, None),
        told_late: (session, None),
        limit: (None, None),
    }
