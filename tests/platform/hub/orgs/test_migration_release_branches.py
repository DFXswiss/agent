"""MIG-01 for migration 20261229000500_org_release_branches (ADR-3800, amendment of 2026-12-29): on a filled database
every organization gets the three names that stood in the code before, set by nobody, and no other row changes; the
waiting audit rows of before stay; an organization the previous hub code creates afterwards has no row, which holds
every branch; the table takes only lower case, at most ten names and no empty entry."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from agent_hub.workflowruns import releasebranches
from tests.platform.hub.conftest import HubDatabase

STEM = "20261229000500_org_release_branches"
MIGRATIONS = Path(migrate.__file__).with_name("migrations")
AT = datetime(2026, 12, 28, 10, 0, tzinfo=UTC)
START = ["main", "master", "staging"]


def _create(writer: psycopg.Connection[Any]) -> UUID:
    """An organization as the hub before the migration writes it."""
    org = uuid4()
    writer.execute(
        "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
        " VALUES (%s, false, %s, %s, %s, 0, 'head')",
        (org, uuid4(), uuid4(), AT),
    )
    return org


def test_every_organization_starts_with_the_names_of_the_constant(hub_db: HubDatabase, tmp_path: Path) -> None:
    previous = tmp_path / "previous"
    previous.mkdir()
    before = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.stem < STEM]
    for path in before:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(before)}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        orgs = sorted(_create(writer) for _ in range(50))
        stored = writer.execute("SELECT * FROM hub.org ORDER BY id").fetchall()
        writer.execute(
            "INSERT INTO hub.audit_read_wait (at, actor_kind, action, result, detail)"
            " VALUES (%s, 'hub', 'org.pull_overview', 'ok', '{\"before_count\": 0, \"count\": 1}'::jsonb)",
            (AT,),
        )
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        assert writer.execute("SELECT * FROM hub.org ORDER BY id").fetchall() == stored
        query = "SELECT org_id, branches, set_by FROM hub.org_release_branches ORDER BY org_id"
        assert writer.execute(query).fetchall() == [(org, START, None) for org in orgs]
        assert writer.execute("SELECT action FROM hub.audit_read_wait").fetchall() == [("org.pull_overview",)]
        assert releasebranches.held(writer, orgs[0], "Main")
        assert not releasebranches.held(writer, orgs[0], "develop")
        later = _create(writer)
        assert releasebranches.held(writer, later, "develop")


@pytest.mark.parametrize(
    "names", [["Main"], [f"b{index}" for index in range(11)], ["main", None], [["main", "master"], ["a", "b"]]]
)
def test_the_table_refuses_a_list_no_admin_can_save(migrated_db: HubDatabase, names: list[Any]) -> None:
    with (
        migrated_db.connect(migrated_db.writer_role, autocommit=True) as writer,
        pytest.raises(psycopg.errors.CheckViolation),
    ):
        writer.execute(
            "INSERT INTO hub.org_release_branches (org_id, branches, set_at) VALUES (%s, %s::text[], %s)",
            (uuid4(), names, AT),
        )
