"""Migration `20261224204425_transfer_item_program` (ADR-1882 as amended on 2026-12-24) on real PostgreSQL: an item of a
transfer names the agent program of the further subscription it moves, so a start counts the pending items of one
program.

It applies on the schema before it with data: a marked item, whose further subscription is one of the first program,
gets that program and an unmarked one none, and nothing else of the items changes. The statements of the hub code from
before run on the new schema unchanged - its insert names no program, its count reads both programs."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_hub.db import migrate
from agent_hub.db.migrate import run_migrate
from agent_hub.subscriptions import orgowned
from tests.platform.hub.conftest import HubDatabase

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
STEM = "20261224204425_transfer_item_program"
FIRST, SECOND = "claude_subscription", "openai_subscription"
ORG = "0190f0f0-0000-7000-8000-0000000000a1"
PERSON = "0190f0f0-0000-7000-8000-0000000000b1"
JOB = "0190f0f0-0000-7000-8000-0000000000c1"
AT = datetime(2026, 12, 24, 9, 0, tzinfo=UTC)
ITEMS = (
    "SELECT transfer_id, credential_id, from_owner, to_owner, state, reason, updated_at, further, done_seq"
    " FROM hub.subscription_transfer_item ORDER BY credential_id"
)
KINDS = "SELECT credential_id::text, further, further_kind FROM hub.subscription_transfer_item ORDER BY credential_id"
COUNT_BEFORE = (
    "SELECT count(*) FROM hub.subscription_transfer_item WHERE to_owner = %s AND state = 'pending' AND further"
)
"""The bound of a start in the hub code from before."""


def _id(number: int) -> str:
    return f"0190f0f0-0000-7000-8000-{number:012d}"


def _record(writer: psycopg.Connection[Any], number: int, owner: str, kind: str, *, primary: bool) -> None:
    writer.execute(
        "INSERT INTO hub.credential (id, owner_id, owner_kind, kind, version, epoch, header_text, ct, sig, updated_at,"
        " created_at, is_primary) VALUES (%s, %s, %s, %s, 1, 1, 'h', %s, %s, %s, %s, %s)",
        (_id(number), owner, "org" if owner == ORG else "user", kind, bytes(28), bytes(64), AT, AT, primary),
    )


def _item(writer: psycopg.Connection[Any], number: int) -> None:
    """An item as the hub code from before writes it."""
    writer.execute(
        "INSERT INTO hub.subscription_transfer_item (transfer_id, credential_id, from_owner, to_owner, state,"
        " updated_at) VALUES (%s, %s, %s, %s, 'pending', %s)",
        (JOB, _id(number), PERSON, ORG, AT),
    )


def _transfer(writer: psycopg.Connection[Any]) -> None:
    writer.execute("INSERT INTO hub.principal (id, kind, created_at) VALUES (%s, 'user', %s)", (PERSON, AT))
    writer.execute(
        "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
        " VALUES (%s, false, %s, %s, %s, 0, 'h')",
        (ORG, _id(99), PERSON, AT),
    )
    writer.execute(
        "INSERT INTO hub.subscription_transfer (id, org_id, started_by, direction, filter, items, done, failed,"
        " created_at, updated_at) VALUES (%s, %s, %s, 'to_org', 'program', 9, 0, 0, %s, %s)",
        (JOB, ORG, PERSON, AT, AT),
    )


def test_it_names_the_first_program_for_every_marked_item_and_the_previous_code_goes_on(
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
        _transfer(writer)
        _record(writer, 1, PERSON, FIRST, primary=False)
        _record(writer, 2, PERSON, SECOND, primary=True)
        for number in (1, 2, 3):  # a further subscription, a login, a record that is gone
            _item(writer, number)
        stored = writer.execute(ITEMS).fetchall()
    assert run_migrate(hub_db.migrate_env(), directory=tmp_path / "until") == (f"applied {len(until)}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        assert writer.execute(ITEMS).fetchall() == stored
        kept = [(_id(1), True, FIRST), (_id(2), False, None), (_id(3), False, None)]
        assert writer.execute(KINDS).fetchall() == kept
        _record(writer, 4, PERSON, FIRST, primary=False)
        # the first one is the record a form without an ID means, which carries the mark during this release
        _record(writer, 6, ORG, SECOND, primary=False)
        _record(writer, 5, ORG, SECOND, primary=False)
        _item(writer, 4)
        _item(writer, 5)
        assert writer.execute(KINDS).fetchall() == [*kept, (_id(4), True, FIRST), (_id(5), True, SECOND)]
        assert writer.execute(COUNT_BEFORE, (ORG,)).fetchall() == [(3,)]
        for kind, count in ((FIRST, 2), (SECOND, 1)):
            assert writer.execute(orgowned._PENDING_OF, (ORG, kind)).fetchall() == [(count,)]


@pytest.mark.parametrize(("further", "kind"), [(False, FIRST), (True, "github")])
def test_the_mark_and_the_program_stand_together(writer: psycopg.Connection[Any], further: bool, kind: str) -> None:
    """The store refuses a program without the mark and a kind that is no subscription."""
    _transfer(writer)
    with pytest.raises(psycopg.errors.CheckViolation, match="subscription_transfer_item_further_kind_check"):
        writer.execute(
            "INSERT INTO hub.subscription_transfer_item (transfer_id, credential_id, from_owner, to_owner, state,"
            " updated_at, further, further_kind) VALUES (%s, %s, %s, %s, 'pending', %s, %s, %s)",
            (JOB, _id(1), PERSON, ORG, AT, further, kind),
        )
