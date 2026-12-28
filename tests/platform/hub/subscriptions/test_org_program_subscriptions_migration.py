"""Migration `20261224093007_org_program_subscriptions` (ADR-1882 as amended on 2026-12-24) on real PostgreSQL: an
organization may own further records of the second agent program's subscription next to its primary one.

It applies on the schema before it with data and writes no stored record: the organization's one record keeps its ID,
bytes, version and primary mark, and even its row version (`xmin`). Afterwards the two checks of `hub.credential` admit
the organization's further records of the kind and refuse everything else they refused before: a second primary one and
an organization's record of a kind it may not hold. A person's further one is admitted since the migration
`20261227160000_subscription_org_use` (`test_subscription_org_use_migration.py`)."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_hub.db import migrate
from agent_hub.db.migrate import run_migrate
from tests.platform.hub.conftest import HubDatabase

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
STEM = "20261224093007_org_program_subscriptions"
PROGRAM, FIRST = "openai_subscription", "claude_subscription"
ORG = "0190f0f0-0000-7000-8000-0000000000a1"
PERSON = "0190f0f0-0000-7000-8000-0000000000b1"
AT = datetime(2026, 12, 24, 9, 0, tzinfo=UTC)
ROWS = "SELECT xmin::text, c.* FROM hub.credential c ORDER BY id"


def _id(number: int) -> str:
    return f"0190f0f0-0000-7000-8000-{number:012d}"


def _record(
    writer: psycopg.Connection[Any],
    number: int,
    owner: str,
    owner_kind: str,
    kind: str,
    *,
    primary: bool,
    version: int = 1,
) -> None:
    writer.execute(
        "INSERT INTO hub.credential (id, owner_id, owner_kind, kind, version, epoch, header_text, ct, sig, updated_at,"
        " created_at, is_primary) VALUES (%s, %s, %s, %s, %s, 1, %s, %s, %s, %s, %s, %s)",
        (_id(number), owner, owner_kind, kind, version, f"h{number}", bytes([number]) * 28, bytes(64), AT, AT, primary),
    )


def test_it_applies_on_the_previous_schema_and_leaves_every_record_as_it_was(
    hub_db: HubDatabase, tmp_path: Path
) -> None:
    paths = sorted(MIGRATIONS.glob("*.sql"))
    before = [path for path in paths if path.stem < STEM]
    until = [path for path in paths if path.stem <= STEM]  # a later one adds columns and rules of its own
    for name, found in (("previous", before), ("until", until)):
        (tmp_path / name).mkdir()
        for path in found:
            shutil.copy(path, tmp_path / name / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=tmp_path / "previous") == (f"applied {len(before)}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        _record(writer, 1, ORG, "org", PROGRAM, primary=True, version=7)
        _record(writer, 2, ORG, "org", FIRST, primary=False)
        _record(writer, 3, PERSON, "user", PROGRAM, primary=True)
        _record(writer, 4, PERSON, "user", FIRST, primary=False)
        # before it, an organization has one record of the kind and no further one
        with pytest.raises(psycopg.errors.CheckViolation):
            _record(writer, 5, ORG, "org", PROGRAM, primary=False)
        stored = writer.execute(ROWS).fetchall()
    assert len(stored) == 4
    assert run_migrate(hub_db.migrate_env(), directory=tmp_path / "until") == (f"applied {len(until)}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        assert writer.execute(ROWS).fetchall() == stored
        kept = "SELECT id::text, version, is_primary FROM hub.credential WHERE owner_id = %s AND kind = %s"
        assert writer.execute(kept, (ORG, PROGRAM)).fetchall() == [(_id(1), 7, True)]
        _record(writer, 5, ORG, "org", PROGRAM, primary=False)
    assert run_migrate(hub_db.migrate_env(), directory=tmp_path / "until") == (f"unchanged {len(until)}", 0)


@pytest.mark.usefixtures("scene_db")
def test_an_organization_may_own_further_records_of_the_kind(writer: psycopg.Connection[Any]) -> None:
    """Several records of one organization; exactly one carries the mark the previous hub code finds a record by (since
    `20261227182400_subscription_own_use` the one that serves the organization longest)."""
    _record(writer, 2, ORG, "org", PROGRAM, primary=True)
    _record(writer, 1, ORG, "org", PROGRAM, primary=False)
    _record(writer, 3, ORG, "org", PROGRAM, primary=False)
    held = "SELECT id::text, is_primary FROM hub.credential WHERE owner_id = %s AND kind = %s ORDER BY id"
    assert writer.execute(held, (ORG, PROGRAM)).fetchall() == [(_id(1), False), (_id(2), True), (_id(3), False)]
    with pytest.raises(psycopg.errors.UniqueViolation, match="credential_owner_primary"):
        _record(writer, 4, ORG, "org", PROGRAM, primary=True)


@pytest.mark.parametrize(
    ("owner_kind", "kind", "primary", "check"),
    [
        # a kind an owner holds one record of
        ("user", "openai_api_key", False, "credential_primary_check"),
        # an organization's records of the first program and its company GitHub records are never primary
        ("org", FIRST, True, "credential_org_check"),
        ("org", "github", True, "credential_org_check"),
        # and it holds no record of any other kind
        ("org", "openai_api_key", True, "credential_org_check"),
        ("org", "openai_api_key", False, "credential_org_check"),
        ("org", "mailbox", False, "credential_org_check"),
        ("org", "personal_rules", False, "credential_org_check"),
    ],
)
@pytest.mark.usefixtures("scene_db")
def test_the_checks_refuse_what_they_refused_before(
    writer: psycopg.Connection[Any], owner_kind: str, kind: str, primary: bool, check: str
) -> None:
    with pytest.raises(psycopg.errors.CheckViolation, match=check):
        _record(writer, 1, ORG if owner_kind == "org" else PERSON, owner_kind, kind, primary=primary)


@pytest.mark.parametrize(
    ("owner_kind", "kind", "primary"),
    [
        ("user", PROGRAM, True),
        # since 20261227182400_subscription_own_use a person's login of the second program needs no mark
        ("user", PROGRAM, False),
        ("user", FIRST, True),
        ("user", FIRST, False),
        ("user", "mailbox", False),
        ("user", "personal_rules", False),
        ("org", FIRST, False),
        ("org", "github", False),
    ],
)
@pytest.mark.usefixtures("scene_db")
def test_the_checks_admit_what_they_admitted_before(
    writer: psycopg.Connection[Any], owner_kind: str, kind: str, primary: bool
) -> None:
    _record(writer, 1, ORG if owner_kind == "org" else PERSON, owner_kind, kind, primary=primary)
    assert writer.execute("SELECT count(*) FROM hub.credential").fetchall() == [(1,)]
