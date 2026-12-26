"""MIG-01 for migration 20261226101626_org_unique_name (ADR-2813): on a filled database it gives no organization a name
and changes no stored row, and the waiting audit rows of before stay; the previous hub code, which names neither
table, still creates an organization."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg

from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from tests.platform.hub.conftest import HubDatabase

STEM = "20261226101626_org_unique_name"
MIGRATIONS = Path(migrate.__file__).with_name("migrations")
AT = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
COLUMNS = (
    "id, private, platform_access, default_wg, created_by, created_at, log_head_seq, log_head_hash,"
    " rotation_pending, platform_access_grant"
)


def _create(writer: psycopg.Connection[Any]) -> UUID:
    """An organization as the hub before the migration writes it."""
    org = uuid4()
    writer.execute(
        "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
        " VALUES (%s, false, %s, %s, %s, 0, 'head')",
        (org, uuid4(), uuid4(), AT),
    )
    return org


def test_a_filled_database_keeps_every_row_and_gets_no_name(hub_db: HubDatabase, tmp_path: Path) -> None:
    previous = tmp_path / "previous"
    previous.mkdir()
    before = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.stem < STEM]
    for path in before:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(before)}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        orgs = sorted(_create(writer) for _ in range(50))
        stored = writer.execute(f"SELECT {COLUMNS} FROM hub.org ORDER BY id").fetchall()
        writer.execute(
            "INSERT INTO hub.audit_read_wait (at, actor_kind, action, result, detail)"
            " VALUES (%s, 'hub', 'org.pull_overview', 'ok', '{\"before_count\": 0, \"count\": 1}'::jsonb)",
            (AT,),
        )
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        assert writer.execute(f"SELECT {COLUMNS} FROM hub.org ORDER BY id").fetchall() == stored
        assert writer.execute("SELECT count(*) FROM hub.org_current_name").fetchone() == (0,)
        assert writer.execute("SELECT count(*) FROM hub.org_unique_name").fetchone() == (0,)
        assert writer.execute("SELECT action FROM hub.audit_read_wait").fetchall() == [("org.pull_overview",)]
        # an organization of before takes a name, and an older hub still creates one without
        writer.execute(
            "INSERT INTO hub.org_unique_name (name, org_id, set_by, set_at) VALUES ('dfx', %s, %s, %s)",
            (orgs[0], uuid4(), AT),
        )
        writer.execute(
            "INSERT INTO hub.org_current_name (org_id, unique_name, set_by, set_at) VALUES (%s, 'dfx', %s, %s)",
            (orgs[0], uuid4(), AT),
        )
        _create(writer)
        assert writer.execute("SELECT count(*) FROM hub.org").fetchone() == (51,)
