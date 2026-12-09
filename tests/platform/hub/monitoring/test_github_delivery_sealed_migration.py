"""MIG-01 for migration 0101_github_delivery_sealed (ADR-798 A1.3a): on the schema of `0100_github_webhooks` with
deliveries stored in the clear it drops the routed columns, keeps every delivery with its event, action and times, and
rewrites the table, so its file on disk holds none of the values it stored before (`DROP COLUMN` alone only hides a
column, and the append-only table is never rewritten by an update)."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from tests.platform.hub.conftest import HubDatabase, uuid7

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
NAME = "github_delivery_sealed"
AT = datetime(2026, 12, 9, 9, 0, tzinfo=UTC)
REPO = "secret-org/hidden-repository"
SHA = "c0ffee" + "0" * 34

KEPT = (
    "SELECT seq, delivery_id, event, action, sent_at, received_at, epoch, sealed FROM hub.github_delivery ORDER BY seq"
)


def _previous(hub_db: HubDatabase, tmp_path: Path) -> None:
    """The schema of the hub before this migration."""
    previous = tmp_path / "previous"
    previous.mkdir()
    own = next(path.name for path in MIGRATIONS.glob("*.sql") if NAME in path.name)
    files = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.name < own]
    for path in files:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(files)}", 0)


def _on_disk(hub_db: HubDatabase) -> tuple[int, bytes]:
    """The file node of the table and its main file as written to disk (after a checkpoint)."""
    with hub_db.admin() as admin:
        admin.execute("CHECKPOINT")
        row = admin.execute(
            "SELECT pg_relation_filenode('hub.github_delivery'),"
            " pg_read_binary_file(pg_relation_filepath('hub.github_delivery'))"
        ).fetchone()
    assert row is not None
    return int(row[0]), bytes(row[1])


def test_the_plaintext_of_earlier_deliveries_leaves_the_table_files(hub_db: HubDatabase, tmp_path: Path) -> None:
    _previous(hub_db, tmp_path)
    hook = uuid7()
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        for seq, (event, action) in enumerate((("check_run", "completed"), ("pull_request", "closed")), start=1):
            writer.execute(
                "INSERT INTO hub.github_delivery (seq, delivery_id, hook_id, event, action, repo, head_sha, number,"
                " state, sent_at, received_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (seq, f"delivery-{seq}", hook, event, action, REPO, SHA, 4242, "success", AT, AT),
            )
    node_before, before = _on_disk(hub_db)
    assert REPO.encode() in before and SHA.encode() in before  # the reading below sees what the table holds

    earlier = len(list((tmp_path / "previous").glob("*.sql")))
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations()) - earlier}", 0)

    node_after, after = _on_disk(hub_db)
    assert node_after != node_before  # rewritten, not only altered
    assert REPO.encode() not in after and SHA.encode() not in after
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        rows: list[tuple[Any, ...]] = writer.execute(KEPT).fetchall()
        clustered = writer.execute(
            "SELECT count(*) FROM pg_catalog.pg_index WHERE indrelid = 'hub.github_delivery'::regclass"
            " AND indisclustered"
        ).fetchone()
    assert rows == [
        (1, "delivery-1", "check_run", "completed", AT, AT, None, None),
        (2, "delivery-2", "pull_request", "closed", AT, AT, None, None),
    ]
    assert clustered is not None and clustered[0] == 0  # no lasting CLUSTER mark on the table
