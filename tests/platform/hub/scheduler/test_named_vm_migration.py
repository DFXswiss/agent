"""MIG-01 for migration 20270102163000_session_named_vm: the open sessions of before get the VM they are on, else the one
they were named for, and none of another device or workgroup."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from agent_hub.db import migrate
from agent_hub.db.migrate import run_migrate
from tests.platform.hub.conftest import HubDatabase, uuid7

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
NAMED = "20270102163000_session_named_vm.sql"
AT = datetime(2027, 1, 1, 9, 0, tzinfo=UTC)
TASK = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
    " VALUES (%s, %s, %s, %s, 'working', %s, %s, %s)"
)
VM = (
    "INSERT INTO hub.vm (id, device_id, wg_id, state, golden_version, cpus, memory_mib, disk_gib, created_at, state_at,"
    " replaced_by) VALUES (%s, %s, %s, %s, 'golden-1', 4, 8192, 20, %s, %s, %s)"
)
SESSION = (
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, vm_id, join_vm_id, depth, state,"
    " created_at, ended_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 0, %s, %s, %s)"
)
LIVE, REPLACED, DELETED, JOINED, UNKNOWN = (f"vm-0000000{n}" for n in range(1, 6))
OTHER_DEVICE, OTHER_WG = "vm-00000006", "vm-00000007"


def test_the_open_sessions_from_before_the_migration(hub_db: HubDatabase, tmp_path: Path) -> None:
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.name < NAMED:
            shutil.copy(path, tmp_path / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=tmp_path)[1] == 0
    org, wg, owner, device, task = (uuid7() for _ in range(5))
    vms = (
        (LIVE, device, wg, "running", None),
        (REPLACED, device, wg, "running", LIVE),
        (DELETED, device, wg, "deleted", None),
        (JOINED, device, wg, "running", None),
        (OTHER_DEVICE, uuid7(), wg, "running", None),
        (OTHER_WG, device, uuid7(), "running", None),
    )
    # the VM a session is on, the one it was named for, and the name it has after the migration
    cases: dict[UUID, tuple[str | None, str | None, str | None]] = {
        uuid7(): (LIVE, None, LIVE),
        uuid7(): (REPLACED, None, REPLACED),  # the job names the next one
        uuid7(): (DELETED, JOINED, DELETED),  # likewise
        uuid7(): (None, JOINED, JOINED),
        uuid7(): (UNKNOWN, None, UNKNOWN),  # the hub knows nothing against it
        uuid7(): (None, None, None),
        uuid7(): (OTHER_DEVICE, None, None),
        uuid7(): (OTHER_WG, None, None),
        uuid7(): (None, OTHER_DEVICE, None),
        uuid7(): (None, OTHER_WG, None),
    }
    ended = uuid7()
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        writer.execute(TASK, (task, org, wg, owner, AT, AT, AT))
        for vm, holder, group, state, successor in vms:
            writer.execute(VM, (vm, holder, group, state, AT, AT, successor))
        for session, (on, joined, _named) in cases.items():
            writer.execute(SESSION, (session, task, org, wg, owner, device, on, joined, "suspended", AT, None))
        writer.execute(SESSION, (ended, task, org, wg, owner, device, LIVE, None, "stopped", AT, AT))
    assert run_migrate(hub_db.migrate_env())[1] == 0
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        found = dict(writer.execute("SELECT id, named_vm_id FROM hub.session").fetchall())
        assert found == {**{session: named for session, (_on, _joined, named) in cases.items()}, ended: None}
        built = writer.execute(
            "SELECT c.relname FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid WHERE i.indisvalid"
            " AND c.relname IN ('session_named_open', 'session_named_failed', 'session_named_next',"
            " 'audit_vm_not_ordered') ORDER BY 1"
        ).fetchall()
    assert [name for (name,) in built] == [
        "audit_vm_not_ordered",
        "session_named_failed",
        "session_named_next",
        "session_named_open",
    ]
