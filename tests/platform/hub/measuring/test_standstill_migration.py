"""MIG-01 for migration 20270101113000_measuring_standstill_repairs: a run that stands still and a VM the hub gave back
before it keep what they say, and the reason of that refusal is still found although its new column is empty."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest

from agent_hub.db import migrate
from agent_hub.db.migrate import run_migrate
from agent_hub.measuring import standstill
from tests.platform.hub.conftest import HubDatabase, uuid7

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
REPAIRS = "20270101113000_measuring_standstill_repairs.sql"
BEGUN = datetime(2026, 12, 31, 1, 0, tzinfo=UTC)
REPO = (
    "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds)"
    " VALUES (%s, %s, 'invented-org/invented-core', %s, 'ok', 60)"
)
RUN = (
    "INSERT INTO hub.measuring_run (id, org_id, repo_id, head, night, state, created_at, stands_since, stands_at,"
    " stands_why) VALUES (%s, %s, %s, repeat('a', 40), '2026-12-31', 'measuring', %s, %s, %s, 'not_started')"
)
JOB = (
    "INSERT INTO hub.measuring_job (id, org_id, run_id, kind, state, attempts, cores, seconds, waits_since, reason,"
    " refused_at) VALUES (%s, %s, %s, 'test', 'waiting', 1, 2, 60, %s, %s, %s)"
)
OVER = "20270101145900_measuring_standstill_over.sql"
EXPIRING = "20270102101500_branch_expiring_notice.sql"
NOTICE = (
    "INSERT INTO hub.notification (id, recipient_id, kind, org_id, ref, created_at) VALUES (%s, %s, %s, %s, %s, %s)"
)


def test_the_standstill_and_the_refusals_from_before_the_migration(hub_db: HubDatabase, tmp_path: Path) -> None:
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.name < REPAIRS:
            shutil.copy(path, tmp_path / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=tmp_path)[1] == 0
    org, repo, run, noticed = uuid7(), uuid7(), uuid7(), BEGUN + timedelta(hours=3)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        writer.execute(REPO, (repo, org, BEGUN))
        writer.execute(RUN, (run, org, repo, BEGUN, BEGUN, noticed))
        writer.execute(JOB, (uuid7(), org, run, BEGUN, "no_capacity", BEGUN + timedelta(hours=1)))
        writer.execute(JOB, (uuid7(), org, run, BEGUN, "no_order", BEGUN + timedelta(hours=2)))
    assert run_migrate(hub_db.migrate_env())[1] == 0
    kept = "SELECT stands_since, stands_at, stands_why, stands_failed, stands_failed_at FROM hub.measuring_run"
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        assert writer.execute(kept).fetchall() == [(BEGUN, noticed, "not_started", None, None)]
        assert writer.execute("SELECT DISTINCT refused_why FROM hub.measuring_job").fetchall() == [(None,)]
        asked = {"run": run, "org": org, "moved": BEGUN}
        assert writer.execute(standstill._REFUSED, asked).fetchone() == ("no_order", True)


def test_the_notices_from_before_the_kind_of_the_end(hub_db: HubDatabase, tmp_path: Path) -> None:
    """MIG-01 for migration 20270101145900_measuring_standstill_over: the notices there are stay and can be read and
    marked, and the kinds of before and the new one can be written."""
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.name < OVER:
            shutil.copy(path, tmp_path / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=tmp_path)[1] == 0
    person, org = uuid7(), uuid7()
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        for kind in ("measuring.standstill", "branch.red"):
            writer.execute(NOTICE, (uuid7(), person, kind, org, f"{kind} before", BEGUN))
        with pytest.raises(psycopg.errors.CheckViolation):
            writer.execute(NOTICE, (uuid7(), person, "measuring.standstill_over", org, "too early", BEGUN))
    assert run_migrate(hub_db.migrate_env())[1] == 0
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        writer.execute("UPDATE hub.notification SET read_at = %s", (BEGUN,))
        for kind in ("measuring.standstill", "measuring.standstill_over", "branch.red"):
            writer.execute(NOTICE, (uuid7(), person, kind, org, f"{kind} after", BEGUN))
        with pytest.raises(psycopg.errors.CheckViolation):
            writer.execute(NOTICE, (uuid7(), person, "measuring.unknown", org, "no kind", BEGUN))
        assert writer.execute("SELECT kind, read_at FROM hub.notification ORDER BY read_at, kind").fetchall() == [
            ("branch.red", BEGUN),
            ("measuring.standstill", BEGUN),
            ("branch.red", None),
            ("measuring.standstill", None),
            ("measuring.standstill_over", None),
        ]


def test_the_notices_from_before_the_warning(hub_db: HubDatabase, tmp_path: Path) -> None:
    """MIG-01 for migration 20270102101500_branch_expiring_notice: the notices there are stay, and the kinds of before
    and the new one can be written."""
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.name < EXPIRING:
            shutil.copy(path, tmp_path / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=tmp_path)[1] == 0
    person, org = uuid7(), uuid7()
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        writer.execute(NOTICE, (uuid7(), person, "branch.red", org, "before", BEGUN))
        with pytest.raises(psycopg.errors.CheckViolation):
            writer.execute(NOTICE, (uuid7(), person, "branch.expiring", org, "too early", BEGUN))
    assert run_migrate(hub_db.migrate_env())[1] == 0
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        for kind in ("branch.red", "branch.expiring", "measuring.standstill_over"):
            writer.execute(NOTICE, (uuid7(), person, kind, org, "after", BEGUN))
        kept = writer.execute("SELECT kind, ref FROM hub.notification ORDER BY ref DESC, kind").fetchall()
        assert kept == [
            ("branch.red", "before"),
            ("branch.expiring", "after"),
            ("branch.red", "after"),
            ("measuring.standstill_over", "after"),
        ]
