"""Migration `20261229001031_subscription_state_by_record` (ADR-1892 section 6g) on real PostgreSQL: what the previous
hub code kept of a person's primary first-program record by its owner - the reading, the refusal, the observed limit -
is kept with the record.

It applies on the schema before it with data, copies every owner's rows to the record they are about, changes no row of
the former tables and leaves out what is about a record before the stored one. The triggers copy what the previous hub
code still writes there, during the roll-out and after a rollback; a backup restore copies nothing."""

from __future__ import annotations

import shutil
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest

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

STEM = "20261229001031_subscription_state_by_record"
LOW, HIGH = _id(901), _id(902)
"""The devices that measured."""
LATER, RESET = AT + timedelta(hours=1), AT + timedelta(hours=5)
READINGS = (
    "SELECT credential_id::text, owner_id::text, windows, unreadable, fetched_at, device_id::text, unreadable_since"
    " FROM hub.subscription_quota ORDER BY credential_id"
)
LIMITS = (
    "SELECT credential_id::text, owner_id::text, at, until, readable, device_id::text, fetched_at"
    " FROM hub.subscription_limit ORDER BY credential_id"
)
FORMER = ("quota_snapshot", "quota_unreadable", "quota_limit")
Writer = psycopg.Connection[Any]


def _window(writer: Writer, owner: str, name: str, used: float, at: datetime, device: str = LOW) -> None:
    """One window as the previous hub code writes it (`UPSERT_QUOTA`)."""
    writer.execute(
        'INSERT INTO hub.quota_snapshot (owner_id, "window", used_percent, resets_at, severity, fetched_at, device_id)'
        ' VALUES (%s, %s, %s, %s, NULL, %s, %s) ON CONFLICT (owner_id, "window") DO UPDATE SET'
        " used_percent = EXCLUDED.used_percent, fetched_at = EXCLUDED.fetched_at, device_id = EXCLUDED.device_id",
        (owner, name, used, RESET, at, device),
    )


def _refused(writer: Writer, owner: str, at: datetime) -> None:
    writer.execute("DELETE FROM hub.quota_snapshot WHERE owner_id = %s", (owner,))
    writer.execute(
        "INSERT INTO hub.quota_unreadable (owner_id, since, device_id) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
        (owner, at, LOW),
    )


def _limit(writer: Writer, owner: str, at: datetime, until: datetime | None) -> None:
    writer.execute(
        "INSERT INTO hub.quota_limit (owner_id, at, until, readable, device_id, fetched_at)"
        " VALUES (%s, %s, %s, true, %s, %s)",
        (owner, at, until, LOW, at),
    )


def _shown(name: str, used: float) -> dict[str, Any]:
    return {"window": name, "used_percent": used, "resets_at": "2026-12-24T14:00:00.000Z", "severity": None}


def _former(writer: Writer) -> list[list[tuple[Any, ...]]]:
    return [writer.execute(f"SELECT xmin::text, t.* FROM hub.{name} t ORDER BY 2, 3").fetchall() for name in FORMER]


def _again(writer: Writer, owner: str, former: int, stored: int, created: datetime) -> None:
    """The owner removed the primary record `former` and stored `stored` at `created`."""
    _record(writer, former, owner, "user", FIRST, primary=True)
    writer.execute("DELETE FROM hub.credential WHERE id = %s", (_id(former),))
    _record(writer, stored, owner, "user", FIRST, primary=True)
    writer.execute("UPDATE hub.credential SET created_at = %s WHERE id = %s", (created, _id(stored)))


def test_it_applies_on_the_previous_schema_and_names_the_record_of_every_row(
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
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        owner.execute(subscription_addresses.FIXTURES)
    read, refused, early, again, nobody = (_id(number) for number in range(801, 806))  # the persons
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        _record(writer, 1, read, "user", FIRST, primary=True)
        _window(writer, read, "seven_day", 12.5, LATER)
        _window(writer, read, "five_hour", 40, LATER)
        _window(writer, read, "weekly:Fable", 90, AT, HIGH)  # a stale row of a device that measured before
        _limit(writer, read, LATER, None)
        _record(writer, 2, refused, "user", FIRST, primary=True)
        _refused(writer, refused, LATER)
        _record(writer, 3, refused, "user", FIRST, primary=False)
        _record(writer, 4, ORG, "org", PROGRAM, primary=True)
        for number, owner_id in ((3, refused), (4, ORG)):  # kept with their records already
            writer.execute(
                "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at,"
                " device_id) VALUES (%s, %s, '[]', false, %s, %s)",
                (_id(number), owner_id, AT, LOW),
            )
        # the first record of an owner has none before it: a device whose clock runs behind loses nothing
        _record(writer, 5, early, "user", FIRST, primary=True)
        _window(writer, early, "five_hour", 7, AT - timedelta(minutes=1))
        # measured before the stored record was created, and there was one before it: about that one
        _again(writer, again, 6, 7, LATER)
        _window(writer, again, "five_hour", 99, AT)
        _limit(writer, again, AT, None)
        _window(writer, nobody, "five_hour", 1, AT)  # its record is gone
        rows = _former(writer)
    assert run_migrate(hub_db.migrate_env(), directory=tmp_path / "until") == (f"applied {len(until)}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        windows = [_shown("five_hour", 40), _shown("seven_day", 12.5)]
        assert writer.execute(READINGS).fetchall() == [
            (_id(1), read, windows, False, LATER, LOW, None),
            (_id(2), refused, None, True, LATER, LOW, LATER),
            (_id(3), refused, [], False, AT, LOW, None),
            (_id(4), ORG, [], False, AT, LOW, None),
            (_id(5), early, [_shown("five_hour", 7)], False, AT - timedelta(minutes=1), LOW, None),
        ]
        assert writer.execute(LIMITS).fetchall() == [(_id(1), read, LATER, None, True, LOW, LATER)]
        assert _former(writer) == rows  # nothing is changed or removed there
        assert writer.execute("SELECT 1 FROM hub.row_history WHERE table_name = 'subscription_quota'").fetchall() == []
    assert run_migrate(hub_db.migrate_env(), directory=tmp_path / "until") == (f"unchanged {len(until)}", 0)


OWNER = _id(810)


@pytest.mark.usefixtures("scene_db")
def test_what_the_previous_hub_code_writes_reaches_the_record(writer: Writer) -> None:
    _record(writer, 1, OWNER, "user", FIRST, primary=True)
    _record(writer, 2, OWNER, "user", FIRST, primary=False)

    def reading() -> tuple[Any, ...]:
        [(record, _owner, *found)] = writer.execute(READINGS).fetchall()
        assert record == _id(1)
        return tuple(found)

    with writer.transaction():  # one report, as one push writes it
        _window(writer, OWNER, "five_hour", 20, AT)
        _window(writer, OWNER, "seven_day", 30, AT)
        _limit(writer, OWNER, AT, None)
    both = [_shown("five_hour", 20), _shown("seven_day", 30)]
    assert reading() == (both, False, AT, LOW, None)
    assert writer.execute(LIMITS).fetchall() == [(_id(1), OWNER, AT, None, True, LOW, AT)]
    writer.execute("UPDATE hub.quota_limit SET until = %s WHERE owner_id = %s", (LATER, OWNER))  # released
    assert writer.execute(LIMITS).fetchall() == [(_id(1), OWNER, AT, LATER, True, LOW, AT)]
    with writer.transaction():
        _refused(writer, OWNER, LATER)
    assert reading() == (None, True, LATER, LOW, LATER)
    # what this hub measured since is newer than a late write of the previous one
    writer.execute("UPDATE hub.subscription_quota SET windows = '[]', unreadable = false, unreadable_since = NULL")
    writer.execute("UPDATE hub.subscription_quota SET fetched_at = %s", (LATER + timedelta(hours=1),))
    with writer.transaction():
        writer.execute("DELETE FROM hub.quota_unreadable")
        _window(writer, OWNER, "five_hour", 50, LATER)
    assert reading()[0] == []


@pytest.mark.usefixtures("scene_db")
def test_a_row_about_the_record_before_never_reaches_the_new_one(writer: Writer) -> None:
    _again(writer, OWNER, 1, 2, LATER)
    _window(writer, OWNER, "five_hour", 99, LATER - timedelta(seconds=1))
    _limit(writer, OWNER, LATER - timedelta(seconds=1), None)
    assert (writer.execute(READINGS).fetchall(), writer.execute(LIMITS).fetchall()) == ([], [])
    _window(writer, OWNER, "seven_day", 5, LATER)  # and one of the new record comes without what was before it
    [(record, _owner, windows, *_rest)] = writer.execute(READINGS).fetchall()
    assert (record, windows) == (_id(2), [_shown("seven_day", 5)])


@pytest.mark.usefixtures("scene_db")
def test_a_restore_copies_nothing(writer: Writer) -> None:
    with writer.transaction():
        writer.execute("SELECT pg_catalog.set_config('agent_hub.restoring', 'on', true)")
        _record(writer, 1, OWNER, "user", FIRST, primary=True)
        _window(writer, OWNER, "five_hour", 20, AT)
        _limit(writer, OWNER, AT, None)
    assert (writer.execute(READINGS).fetchall(), writer.execute(LIMITS).fetchall()) == ([], [])
