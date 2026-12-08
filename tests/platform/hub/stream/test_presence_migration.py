"""MIG-01 for migration 0095_device_presence_kept: a device that was offline when it ran gets the last contact the hub
recorded in its audit as an ended presence row; a device without an audited contact keeps no row, and a row of a
connection the hub still counts stays as it was."""

from __future__ import annotations

import shutil
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time
from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from agent_hub.platform import fleet
from agent_hub.stream import presence
from tests.platform.hub.conftest import HubDatabase

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
AT = datetime(2026, 11, 22, 10, 0, tzinfo=UTC)
WINDOW = 30


def _device(writer: psycopg.Connection[Any], device: uuid.UUID) -> None:
    writer.execute("INSERT INTO hub.principal (id, kind, created_at) VALUES (%s, 'device', %s)", (device, AT))
    writer.execute(
        "INSERT INTO hub.device (id, kind, kem_pub, sig_pub, owner_org, state, enrolled_at, agent_version, os, arch,"
        " capacity, updated_at) VALUES (%s, 'platform', %s, %s, NULL, 'active', %s, '0.1.0', 'macos', 'arm64', %s, %s)",
        (device, bytes(32), uuid.uuid4().bytes * 2, AT, Jsonb({}), AT),
    )


def _rows(writer: psycopg.Connection[Any]) -> dict[uuid.UUID, tuple[Any, ...]]:
    found = writer.execute(
        "SELECT device_id, hub_instance, connected_at, last_heartbeat_at, inbox_drained, disconnected_at"
        " FROM hub.device_presence"
    ).fetchall()
    return {row[0]: tuple(row[1:]) for row in found}


def test_0095_carries_the_audited_last_contact_of_offline_devices_over(hub_db: HubDatabase, tmp_path: Path) -> None:
    previous = tmp_path / "previous"
    previous.mkdir()
    names = sorted(path.name for path in MIGRATIONS.glob("*.sql") if path.name < "0095")
    for name in names:
        shutil.copy(MIGRATIONS / name, previous / name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(names)}", 0)
    audited, connect_only, silent, live = (uuid.UUID(f"0190f0f0-0000-7000-8000-00000000000{n}") for n in range(1, 5))
    minute = timedelta(minutes=1)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        for device in (audited, connect_only, silent, live):
            _device(writer, device)
        # audited: two connections, both ended (the previous code deleted their row)
        presence._audit(writer, "device.connect", audited, AT)
        presence._audit(writer, "device.disconnect", audited, AT + minute)
        presence._audit(writer, "device.connect", audited, AT + 2 * minute)
        presence._audit(writer, "device.disconnect", audited, AT + 3 * minute)
        # connect_only: the hub stopped before it audited the end; only its connect is recorded
        presence._audit(writer, "device.connect", connect_only, AT + minute)
        # live: a connection the hub still counts, with older audit rows
        presence._audit(writer, "device.disconnect", live, AT)
        presence._audit(writer, "device.connect", live, AT + 4 * minute)
        writer.execute(
            "INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at)"
            " VALUES (%s, 'hub-one', %s, %s)",
            (live, AT + 4 * minute, AT + 5 * minute),
        )
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        rows = _rows(writer)
        assert rows == {
            audited: ("migration-0095", AT + 2 * minute, AT + 3 * minute, None, AT + 3 * minute),
            connect_only: ("migration-0095", AT + minute, AT + minute, None, AT + minute),
            live: ("hub-one", AT + 4 * minute, AT + 5 * minute, None, None),
        }
        now = AT + 3 * minute + timedelta(seconds=1)  # the audited time is within the online window: still offline
        devices, _more = fleet._devices(writer, now, WINDOW)
        listed = {entry["device_id"]: (entry["online"], entry["last_seen_at"]) for entry in devices}
        assert listed[str(audited)] == (False, format_time(AT + 3 * minute))
        assert listed[str(connect_only)] == (False, format_time(AT + minute))
        assert listed[str(silent)] == (False, None)
        assert not presence.is_online(writer, audited, now, WINDOW)
        # a connect of the device takes the carried-over row over as a new connection
        with writer.transaction():
            assert presence.connect(writer, audited, "hub-two", now, WINDOW) is False
        assert _rows(writer)[audited] == ("hub-two", now, now, None, None)
