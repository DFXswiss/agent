"""The migration 20261227103500_github_delivery_lost on the schema before it: a hook that shows an import after more
than GitHub's three days without a walk keeps its time as `unlisted_until`, every other hook has none, and an earlier
gap names no repository, which counts as lost for every one (`agent_hub.automerge.mirrored.LOST`)."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path

from agent_hub.db import migrate
from agent_hub.db.migrate import run_migrate
from tests.platform.hub.conftest import HubDatabase

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
NAME = "20261227103500_github_delivery_lost"
AT = datetime(2026, 12, 27, 3, 0, tzinfo=UTC)


def test_a_pause_that_shows_as_an_import_stays_known(hub_db: HubDatabase, tmp_path: Path) -> None:
    previous = tmp_path / "previous"
    previous.mkdir()
    files = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.stem < NAME]
    for path in files:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(files)}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        for hook, reason in (("app:1", "window"), ("app:2", "missing"), ("app:3", None)):
            writer.execute(
                "INSERT INTO hub.gh_hook_health (hook, kind, created_at, updated_at, import_reason, import_at)"
                " VALUES (%s, 'app', %s, %s, %s, %s)",
                (hook, AT, AT, reason, None if reason is None else AT),
            )
        writer.execute(
            "INSERT INTO hub.gh_delivery_gap (hook, delivery_id, http_status, reason, delivered_at, listed_at)"
            " VALUES ('app:1', 'lost-1', 500, 'failed', %s, %s)",
            (AT, AT),
        )
    assert run_migrate(hub_db.migrate_env())[1] == 0
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        rows = writer.execute("SELECT hook, unlisted_until FROM hub.gh_hook_health ORDER BY hook").fetchall()
        assert [tuple(row) for row in rows] == [("app:1", AT), ("app:2", None), ("app:3", None)]
        assert writer.execute("SELECT repository_id FROM hub.gh_delivery_gap").fetchall() == [(None,)]
