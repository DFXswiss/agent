"""MIG-01 for the migrations of the follow-ups of ADR-4979: each applies on the previous schema with data.

20270101133500_core_branch_notice_place: the notices there are get their places in the order the hub sent them in
before, the red one of a phase ahead of its green one; a notice written without naming the column, as the previous hub
code does, comes behind them."""

from __future__ import annotations

import shutil
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase, uuid7

STEM = "20270101133500_core_branch_notice_place"
MIGRATIONS = Path(migrate.__file__).with_name("migrations")
ORDER = "SELECT red_id, side FROM hub.core_branch_notice ORDER BY place"


def _branch(writer: psycopg.Connection[Any]) -> tuple[UUID, UUID]:
    """A listed branch: its organization and its ID."""
    org, repo, branch = uuid7(), uuid7(), uuid7()
    writer.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds)"
        " VALUES (%s, %s, 'invented-org/core', %s, 'ok', 60)",
        (repo, org, FIXED_NOW),
    )
    writer.execute(
        "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at) VALUES (%s, %s, %s, 'develop', %s)",
        (branch, org, repo, FIXED_NOW),
    )
    return org, branch


def _phase(writer: psycopg.Connection[Any], org: UUID, branch: UUID, minutes: int) -> UUID:
    """An ended red phase that began `minutes` after the start."""
    at = FIXED_NOW + timedelta(minutes=minutes)
    red = uuid7(at)
    writer.execute(
        "INSERT INTO hub.core_branch_red (id, org_id, branch_id, since, head_sha, checks, ended_at, green_sha)"
        " VALUES (%s, %s, %s, %s, %s, '{ci}', %s, %s)",
        (red, org, branch, at, "a" * 40, at, "b" * 40),
    )
    return red


def _notice(writer: psycopg.Connection[Any], org: UUID, red: UUID, side: str) -> None:
    writer.execute(
        "INSERT INTO hub.core_branch_notice (red_id, side, org_id, at, ref, state) VALUES (%s, %s, %s, %s, %s, 'open')",
        (red, side, org, FIXED_NOW, f"{red}:code:invented-org/core:develop"),
    )


def test_the_notices_there_are_keep_their_order_and_later_ones_follow(hub_db: HubDatabase, tmp_path: Path) -> None:
    before = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.stem < STEM]
    for path in before:
        shutil.copy(path, tmp_path / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=tmp_path) == (f"applied {len(before)}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        org, branch = _branch(writer)
        first, second, third = (_phase(writer, org, branch, minutes) for minutes in (0, 1, 2))
        for red, side in ((second, "green"), (second, "red"), (first, "green"), (first, "red")):
            _notice(writer, org, red, side)
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        kept = [(first, "red"), (first, "green"), (second, "red"), (second, "green")]
        assert writer.execute(ORDER).fetchall() == kept
        _notice(writer, org, third, "red")
        assert writer.execute(ORDER).fetchall() == [*kept, (third, "red")]


def test_the_notices_there_are_count_as_never_having_waited(hub_db: HubDatabase, tmp_path: Path) -> None:
    """20270101153500_core_branch_notice_free applies on the previous schema with data; the previous hub code goes on
    writing its rows."""
    stem = "20270101153500_core_branch_notice_free"
    before = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.stem < stem]
    for path in before:
        shutil.copy(path, tmp_path / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=tmp_path) == (f"applied {len(before)}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        org, branch = _branch(writer)
        red = _phase(writer, org, branch, 0)
        _notice(writer, org, red, "red")
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        _notice(writer, org, red, "green")
        free = "SELECT side, free_at FROM hub.core_branch_notice ORDER BY place"
        assert writer.execute(free).fetchall() == [("red", None), ("green", None)]
