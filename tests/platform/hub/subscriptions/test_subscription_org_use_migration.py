"""Migration `20261227160000_subscription_org_use` (ADR-1882 as amended on 2026-12-27) on real PostgreSQL: the
subscriptions of both agent programs follow the same rules.

It applies on the schema before it with data and changes no stored record. An organization's record of the second
program gets the use mirror that names its organization, as it served it before; no record of the first program gets
one, since one without a mirror is measured only, and no record of a person does. Afterwards a person may own further
records of the second program, and a record of either program that becomes an organization's - stored new or moved to it
- has that mirror unless it has one already; a backup restore writes none."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_hub.db.migrate import run_migrate
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.subscriptions.test_org_program_subscriptions_migration import (
    AT,
    FIRST,
    MIGRATIONS,
    ORG,
    PERSON,
    PROGRAM,
    ROWS,
    _id,
    _record,
)

STEM = "20261227160000_subscription_org_use"
MIRRORS = "SELECT credential_id::text, owner_id::text, pool, orgs FROM hub.subscription_use ORDER BY credential_id"
KINDS = pytest.mark.parametrize("kind", [FIRST, PROGRAM])


def _of_org(number: int) -> tuple[Any, ...]:
    """The mirror that names the record's own organization alone."""
    return (_id(number), ORG, False, [ORG])


def _written(kind: str, number: int) -> list[tuple[Any, ...]]:
    """What the trigger writes for a new record of an organization: nothing for the first program, whose use the
    clients and the logins seal, since a runner from before this change refuses a record without one."""
    return [_of_org(number)] if kind == PROGRAM else []


def _mirror(writer: psycopg.Connection[Any], number: int, owner: str, orgs: str) -> None:
    writer.execute(
        "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)"
        " VALUES (%s, %s, true, %s::jsonb, %s)",
        (_id(number), owner, orgs, AT),
    )


def test_it_applies_on_the_previous_schema_and_names_the_organization_of_its_program_logins(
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
        _record(writer, 2, ORG, "org", PROGRAM, primary=False)
        _record(writer, 3, ORG, "org", FIRST, primary=False)  # measured only, as its admin chose
        _record(writer, 4, ORG, "org", FIRST, primary=False)
        _mirror(writer, 4, ORG, "[]")
        _record(writer, 5, PERSON, "user", PROGRAM, primary=True)
        _record(writer, 6, PERSON, "user", FIRST, primary=False)
        # before it, a person has one record of the second program and no further one
        with pytest.raises(psycopg.errors.CheckViolation, match="credential_primary_check"):
            _record(writer, 7, PERSON, "user", PROGRAM, primary=False)
        stored = writer.execute(ROWS).fetchall()
    assert len(stored) == 6
    assert run_migrate(hub_db.migrate_env(), directory=tmp_path / "until") == (f"applied {len(until)}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        assert writer.execute(ROWS).fetchall() == stored
        kept: tuple[Any, ...] = (_id(4), ORG, True, [])
        assert writer.execute(MIRRORS).fetchall() == [_of_org(1), _of_org(2), kept]
        _record(writer, 7, PERSON, "user", PROGRAM, primary=False)
        _record(writer, 8, PERSON, "user", PROGRAM, primary=False)
        assert writer.execute(MIRRORS).fetchall() == [_of_org(1), _of_org(2), kept]
    assert run_migrate(hub_db.migrate_env(), directory=tmp_path / "until") == (f"unchanged {len(until)}", 0)


@KINDS
@pytest.mark.usefixtures("scene_db")
def test_a_record_stored_for_an_organization_serves_it_for_the_second_program(
    writer: psycopg.Connection[Any], kind: str
) -> None:
    _record(writer, 1, ORG, "org", kind, primary=False)
    _record(writer, 2, PERSON, "user", kind, primary=False)
    _record(writer, 3, ORG, "org", "github", primary=False)  # no subscription
    assert writer.execute(MIRRORS).fetchall() == _written(kind, 1)
    # a later version of the record brings a removed mirror back to nobody: the empty use stays chosen
    writer.execute("DELETE FROM hub.subscription_use")
    writer.execute("UPDATE hub.credential SET version = version + 1")
    assert writer.execute(MIRRORS).fetchall() == []


@KINDS
@pytest.mark.usefixtures("scene_db")
def test_a_moved_record_of_the_second_program_serves_its_organization_unless_it_names_a_use(
    writer: psycopg.Connection[Any], kind: str
) -> None:
    _record(writer, 1, PERSON, "user", kind, primary=False)
    _record(writer, 2, PERSON, "user", kind, primary=False)
    _mirror(writer, 2, PERSON, "[]")
    writer.execute("UPDATE hub.credential SET owner_id = %s, owner_kind = 'org'", (ORG,))
    # the mirror a record brings along stays as it is: the store writes its new owner in the same transaction
    assert writer.execute(MIRRORS).fetchall() == [*_written(kind, 1), (_id(2), PERSON, True, [])]
    writer.execute("DELETE FROM hub.subscription_use")
    writer.execute("UPDATE hub.credential SET owner_id = %s, owner_kind = 'user'", (PERSON,))
    assert writer.execute(MIRRORS).fetchall() == []


@KINDS
@pytest.mark.usefixtures("scene_db")
def test_a_restore_writes_the_mirrors_of_the_backup_alone(writer: psycopg.Connection[Any], kind: str) -> None:
    with writer.transaction():
        writer.execute("SELECT pg_catalog.set_config('agent_hub.restoring', 'on', true)")
        _record(writer, 1, ORG, "org", kind, primary=False)
        _record(writer, 2, PERSON, "user", kind, primary=False)
        writer.execute("UPDATE hub.credential SET owner_id = %s, owner_kind = 'org' WHERE id = %s", (ORG, _id(2)))
    assert writer.execute(MIRRORS).fetchall() == []
    _record(writer, 3, ORG, "org", kind, primary=False)
    assert writer.execute(MIRRORS).fetchall() == _written(kind, 3)
