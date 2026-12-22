"""Migration `20261222135242_runner_usage_person_hour` applies on the previous schema with data: every workgroup, UTC
hour and person of `runner_usage_hour` gets one row of `runner_usage_person_hour` with the sum over its kinds, exactly
in `numeric`, also a key kept with 0; nothing else."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from tests.platform.hub.conftest import HubDatabase, uuid7

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
NAME = "runner_usage_person_hour"
HOUR = datetime(2026, 11, 21, 12, tzinfo=UTC)


def test_the_migration_sums_the_existing_hours_per_person(hub_db: HubDatabase, tmp_path: Path) -> None:
    previous = tmp_path / "previous"
    previous.mkdir()
    own = next(path.name for path in MIGRATIONS.glob("*.sql") if NAME in path.name)
    files = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.name < own]
    for path in files:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(files)}", 0)
    first_wg, second_wg, alice, bob = uuid7(), uuid7(), uuid7(), uuid7()
    rows = [
        (first_wg, HOUR, alice, "session", Decimal("1.25")),
        (first_wg, HOUR, alice, "workvm", Decimal("2.5")),
        (first_wg, HOUR, alice, "test_run", Decimal("0.125")),
        (first_wg, HOUR, bob, "ci", Decimal("7")),
        (first_wg, HOUR - timedelta(hours=1), alice, "session", Decimal("3")),
        (second_wg, HOUR, alice, "session", Decimal("4")),
        (second_wg, HOUR, bob, "workvm", Decimal("0")),  # a key kept with 0
    ]
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        writer.cursor().executemany(
            "INSERT INTO hub.runner_usage_hour (wg_id, ts, owner_id, kind, core_seconds) VALUES (%s, %s, %s, %s, %s)",
            rows,
        )
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        found = {
            (row[0], row[1], row[2]): row[3]
            for row in writer.execute("SELECT wg_id, ts, owner_id, core_seconds FROM hub.runner_usage_person_hour")
        }
    assert found == {
        (first_wg, HOUR, alice): Decimal("3.875"),
        (first_wg, HOUR, bob): Decimal("7"),
        (first_wg, HOUR - timedelta(hours=1), alice): Decimal("3"),
        (second_wg, HOUR, alice): Decimal("4"),
        (second_wg, HOUR, bob): Decimal("0"),
    }
