"""Migrations `20261229003400_access_limit_by_record` and `20261229003401_access_limit_record` (ADR-1892 section 6h) on
real PostgreSQL: on the schema before them with data every open limit under an owner's key names the owner's record,
an ended one from before the record names none, and no other column of any limit changes."""

from __future__ import annotations

import shutil
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg

from agent_hub.db.migrate import run_migrate
from tests.platform.hub import subscription_addresses
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.subscriptions.test_org_program_subscriptions_migration import (
    AT,
    FIRST,
    MIGRATIONS,
    ORG,
    PROGRAM,
    _id,
    _record,
)

STEM, LAST = "20261229003400_access_limit_by_record", "20261229003401_access_limit_record"
EARLIER, LATER = AT - timedelta(days=1), AT + timedelta(hours=1)
FORMER = (
    "SELECT id::text, access_key, kind, model, identity, at, until, ended_at, org_id, session_id, device_id,"
    " created_at, reason, ended_by FROM hub.access_limit ORDER BY id"
)


def _limit(
    writer: psycopg.Connection[Any], number: int, key: str, kind: str, at: datetime, ended: datetime | None = None
) -> None:
    writer.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, org_id, session_id, device_id, created_at, at, ended_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (_id(number), key, kind, ORG, _id(990), _id(901), at, at, ended),
    )


def _named(writer: psycopg.Connection[Any]) -> dict[str, str | None]:
    return dict(writer.execute("SELECT id::text, credential_id::text FROM hub.access_limit").fetchall())


def test_every_open_limit_names_its_record_and_none_changes(hub_db: HubDatabase, tmp_path: Path) -> None:
    paths = sorted(MIGRATIONS.glob("*.sql"))
    before = [path for path in paths if path.stem < STEM]
    until = [path for path in paths if path.stem <= LAST]
    for name, found in (("previous", before), ("until", until)):
        (tmp_path / name).mkdir()
        for path in found:
            shutil.copy(path, tmp_path / name / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=tmp_path / "previous") == (f"applied {len(before)}", 0)
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        owner.execute(subscription_addresses.FIXTURES)
    person, nobody = _id(801), _id(802)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        _record(writer, 1, person, "user", FIRST, primary=True)
        _record(writer, 2, person, "user", PROGRAM, primary=True)
        _record(writer, 3, person, "user", FIRST, primary=False)
        _record(writer, 4, ORG, "org", PROGRAM, primary=True)
        _limit(writer, 101, f"own:{person}", "blocked", EARLIER)  # open: it holds for the record of now
        _limit(writer, 102, f"own:{person}", "blocked", EARLIER, EARLIER)  # ended before the record was created
        _limit(writer, 103, f"own:{person}", "exhausted", LATER, LATER)
        _limit(writer, 104, f"own:openai:{person}", "exhausted", LATER)
        _limit(writer, 105, f"own:openai:{ORG}", "exhausted", LATER)
        _limit(writer, 106, _id(3), "deferred", LATER)  # its key names the record itself
        _limit(writer, 107, f"own:{nobody}", "blocked", LATER)
        _limit(writer, 108, f"apikey:{person}", "runner_refused", LATER)
        rows = writer.execute(FORMER).fetchall()
    assert run_migrate(hub_db.migrate_env(), directory=tmp_path / "until") == (f"applied {len(until)}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        assert writer.execute(FORMER).fetchall() == rows
        assert _named(writer) == {
            _id(101): _id(1),
            _id(102): None,
            _id(103): _id(1),
            _id(104): _id(2),
            _id(105): _id(4),
            _id(106): None,
            _id(107): None,
            _id(108): None,
        }
        # what the previous hub code writes from now on, which knows no such column
        _limit(writer, 109, f"own:openai:{person}", "blocked", LATER)
        _limit(writer, 110, _id(1), "blocked", LATER)
        assert (_named(writer)[_id(109)], _named(writer)[_id(110)]) == (_id(2), None)
        # a restore brings the names back as they were
        with writer.transaction():
            writer.execute("SELECT pg_catalog.set_config('agent_hub.restoring', 'on', true)")
            _record(writer, 5, nobody, "user", FIRST, primary=True)
            _limit(writer, 111, f"own:{person}", "blocked", LATER)
        assert (_named(writer)[_id(107)], _named(writer)[_id(111)]) == (None, None)
    assert run_migrate(hub_db.migrate_env(), directory=tmp_path / "until") == (f"unchanged {len(until)}", 0)
