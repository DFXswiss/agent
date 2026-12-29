"""MIG-01 for migration `20261229142415_owner_head_write_repairs` (ADR-695, addendum of 2026-12-29): on the schema
before it, real PostgreSQL. A merge request that waited in GitHub's merge queue when `20261229120000_owner_head_writes`
was applied may rest on a merge owner's exemption no column recorded; the repair marks each such request still waiting
`owner_exempt`, so its next look asks the owner's authority again (`agent_hub.merging.executor._owner_gone`) and a
revocation takes it out of the queue (Review 2 of #4172 at 1735f402, finding 4). A request enqueued after that
migration keeps what its own assessment wrote, and an ended or not enqueued one stays false."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from agent_hub.db import migrate
from agent_hub.db.migrate import run_migrate
from tests.platform.hub.conftest import HubDatabase, uuid7

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
NAME = "20261229142415_owner_head_write_repairs"
REQUEST = (
    "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
    " idempotency_key, state, reason, merge_sha, created_at, updated_at, ended_at, enqueued_at, looked_at)"
    " VALUES (%s, %s, %s, 'owner/core', %s, 'main', %s, 'hub', 'auto_merge', %s, %s, %s, %s, %s, %s, %s, %s, %s)"
)


def _migrate(hub_db: HubDatabase, tmp_path: Path, *, through: bool) -> tuple[str, int]:
    """`agent-hub migrate` with the migrations before this one, or (`through`) up to and with it."""
    directory = tmp_path / ("through" if through else "previous")
    directory.mkdir()
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.stem < NAME or (through and path.stem == NAME):
            shutil.copy(path, directory / path.name)
    return run_migrate(hub_db.migrate_env(), directory=directory)


def test_a_request_in_the_merge_queue_before_the_record_is_asked_again_at_its_next_look(
    hub_db: HubDatabase, tmp_path: Path
) -> None:
    """Red without the repair: the request enqueued before `20261229120000_owner_head_writes` kept the column's default
    false, so `_owner_gone` never asked the owner's authority again while GitHub's merge queue held it."""
    assert _migrate(hub_db, tmp_path, through=False)[1] == 0
    org, wg = uuid7(), uuid7()
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        [(applied,)] = owner.execute(
            "SELECT applied_at FROM hub.schema_version WHERE version = 20261229120000"
        ).fetchall()
        before, after = applied - timedelta(hours=1), applied + timedelta(hours=1)
        rows: dict[str, UUID] = {}
        cases: list[tuple[str, str, str | None, datetime | None]] = [
            ("enqueued before", "queued", "enqueued", before),
            ("enqueued after", "queued", "enqueued", after),
            ("waiting", "queued", None, None),
            ("merged", "merged", None, None),
        ]
        for number, (name, state, reason, enqueued) in enumerate(cases, start=1):
            rows[name] = uuid7()
            merged = state == "merged"
            at = datetime(2026, 12, 29, 9, 0, tzinfo=UTC)
            owner.execute(
                REQUEST,
                (
                    rows[name],
                    org,
                    wg,
                    number,
                    "a" * 40,
                    f"key-{number}-repairs",
                    state,
                    reason,
                    "b" * 40 if merged else None,
                    at,
                    at,
                    at if merged else None,
                    enqueued,
                    enqueued,
                ),
            )
    assert _migrate(hub_db, tmp_path, through=True)[1] == 0
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        found = dict(owner.execute("SELECT id, owner_exempt FROM hub.merge_request").fetchall())
    assert found == {
        rows["enqueued before"]: True,
        rows["enqueued after"]: False,
        rows["waiting"]: False,
        rows["merged"]: False,
    }
