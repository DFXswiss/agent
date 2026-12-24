"""The migration 20261223202833_github_delivery_redelivery on the schema before it (L3 of Review 2 at df355cbd): a walk
an earlier version left unfinished keeps its cursor, its start and its counts and loses its `walk_accepted_at`, which
that version took from any listed `2XX`, also one this hub did not store; every other row stays as it was."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path

from agent_hub.db import migrate
from agent_hub.db.migrate import run_migrate
from tests.platform.hub.conftest import HubDatabase

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
NAME = "20261223202833_github_delivery_redelivery"
AT = datetime(2026, 12, 23, 10, 0, tzinfo=UTC)
ROWS = (
    "SELECT hook, walk_cursor, walk_started_at, walk_missing, walk_accepted_at, compared_through"
    " FROM hub.gh_hook_health ORDER BY hook"
)


def _previous(hub_db: HubDatabase, tmp_path: Path) -> None:
    """The schema of the hub before this migration."""
    previous = tmp_path / "previous"
    previous.mkdir()
    files = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.stem < NAME]
    for path in files:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(files)}", 0)


def test_an_unfinished_walk_of_the_earlier_version_loses_its_unverified_acceptance(
    hub_db: HubDatabase, tmp_path: Path
) -> None:
    _previous(hub_db, tmp_path)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        writer.execute(
            "INSERT INTO hub.gh_hook_health (hook, kind, created_at, updated_at, walk_cursor, walk_started_at,"
            " walk_missing, walk_accepted_at, compared_through)"
            " VALUES ('app:1', 'app', %s, %s, 'v1_7', %s, 3, %s, %s),"
            " ('app:2', 'app', %s, %s, NULL, NULL, 0, NULL, %s)",
            (AT, AT, AT, AT, AT, AT, AT, AT),
        )
    assert run_migrate(hub_db.migrate_env())[1] == 0
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        rows = [tuple(row) for row in writer.execute(ROWS).fetchall()]
    assert rows == [("app:1", "v1_7", AT, 3, None, AT), ("app:2", None, None, 0, None, AT)]
