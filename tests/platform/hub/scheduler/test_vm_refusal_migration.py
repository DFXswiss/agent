"""MIG-01 for migration 20270102101500_vm_refusal (ADR-5880): it applies on the previous schema with data, which stays
as it is. The hub's writer stores a refusal and ends it, never removes one (rule E-66), and the table takes no figure that
says nothing."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from psycopg import errors

from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase, uuid7

STEM = "20270102101500_vm_refusal"
MIGRATIONS = Path(migrate.__file__).with_name("migrations")
INSERT = (
    "INSERT INTO hub.vm_refusal (session_id, device_id, resource, need_mib, free_mib, reported_mib, refused_at,"
    " changed_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
)


def test_the_writer_keeps_every_refusal(hub_db: HubDatabase, tmp_path: Path) -> None:
    before = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.stem < STEM]
    for path in before:
        shutil.copy(path, tmp_path / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=tmp_path) == (f"applied {len(before)}", 0)
    ping = uuid7()
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        writer.execute(
            "INSERT INTO hub.session_ping (id, session_id, kind, level, ref, created_at)"
            " VALUES (%s, %s, 'whiteboard.entry', 'task', %s, %s)",
            (ping, uuid7(), str(uuid7()), FIXED_NOW),
        )
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        assert writer.execute("SELECT id FROM hub.session_ping").fetchall() == [(ping,)]
        session, device = uuid7(), uuid7()
        writer.execute(INSERT, (session, device, "memory", 8400, 0, 900, FIXED_NOW, None))
        writer.execute("UPDATE hub.vm_refusal SET changed_at = %s", (FIXED_NOW,))
        for resource, need, free, reported, changed in (
            ("cpu", 1, 0, 0, None),  # an unknown resource
            ("disk", 0, 0, 0, None),  # no need
            ("disk", 1, -1, 0, None),
            ("disk", 1, 0, -1, None),
            ("disk", 1, 0, None, None),  # it stands, and no figure could ever end it
        ):
            with pytest.raises(errors.CheckViolation):
                writer.execute(INSERT, (uuid7(), device, resource, need, free, reported, FIXED_NOW, changed))
        with pytest.raises(errors.InsufficientPrivilege):
            writer.execute("DELETE FROM hub.vm_refusal")
        assert writer.execute("SELECT session_id, changed_at FROM hub.vm_refusal").fetchall() == [(session, FIXED_NOW)]
