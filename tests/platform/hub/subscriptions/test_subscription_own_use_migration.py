"""Migration `20261227182400_subscription_own_use` (ADR-1882, ADR-1892) on real PostgreSQL: no subscription is a primary
one; what a record serves is a use of it.

It applies on the schema before it with every stored shape - a person's records of both programs, an organization's
with and without a marked one, readings, a refused reading, an observed limit and the limits kept under an owner's key -
and loses none of them. Afterwards it serves the previous hub code, which still finds a record by the mark: the mark
follows the use, and a record that code stores or moves gets it."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from agent_hub.subscriptions import ownuse
from tests.platform.hub.conftest import HubDatabase

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
STEM = "20261227182400_subscription_own_use"
FIRST, PROGRAM = "claude_subscription", "openai_subscription"
ALWAYS = "-infinity"


def _id(number: int) -> str:
    return f"0190f0f0-0000-7000-8000-{number:012d}"


ANNA, BEN, ORG, GONE = _id(901), _id(902), _id(903), _id(999)
DEVICE, OTHER, SESSION = _id(801), _id(802), _id(701)
CREATED = datetime(2026, 12, 1, tzinfo=UTC)
LATER = datetime(2026, 12, 10, tzinfo=UTC)
READ = datetime(2026, 12, 27, 10, tzinfo=UTC)
HELD = datetime(2027, 12, 31, tzinfo=UTC)

RECORDS = "SELECT xmin::text, c.* FROM hub.credential c ORDER BY id"
USES = "SELECT credential_id::text, owner_id::text, kind FROM hub.subscription_own_use ORDER BY since, credential_id"
MARKED = "SELECT id::text FROM hub.credential WHERE is_primary ORDER BY id"
ADOPT = "SELECT hub.subscription_records_adopted(%s)"


def _record(
    writer: psycopg.Connection[Any], number: int, owner: str, kind: str, *, marked: bool, created: datetime = CREATED
) -> None:
    writer.execute(
        "INSERT INTO hub.credential (id, owner_id, owner_kind, kind, version, epoch, header_text, ct, sig, updated_at,"
        " created_at, is_primary) VALUES (%s, %s, %s, %s, %s, 1, 'h', %s, %s, %s, %s, %s)",
        (
            _id(number),
            owner,
            "org" if owner == ORG else "user",
            kind,
            number,
            bytes([number]) * 28,
            bytes(64),
            created,
            created,
            marked,
        ),
    )


def _limit(writer: psycopg.Connection[Any], number: int, key: str, kind: str, *, until: datetime | None = None) -> None:
    writer.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, at, until, org_id, session_id, device_id, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (_id(number), key, kind, READ, until, ORG, SESSION, DEVICE, READ),
    )


def _kept_by_owner(writer: psycopg.Connection[Any]) -> None:
    """The readings, observed limits and open limits the previous hub kept by owner."""
    window = (
        'INSERT INTO hub.quota_snapshot (owner_id, "window", used_percent, resets_at, severity, fetched_at, device_id)'
        " VALUES (%s, %s, %s, %s, 'ok', %s, %s)"
    )
    reset = datetime(2026, 12, 28, 1, 2, 3, 456000, tzinfo=UTC)
    writer.execute(window, (ANNA, "five_hour", 12.5, reset, READ, DEVICE))
    writer.execute(window, (ANNA, "seven_day", 50, None, READ, DEVICE))
    # a window an older device measured, which the newest reading no longer names
    writer.execute(window, (ANNA, "weekly:x", 9, None, LATER, OTHER))
    writer.execute(
        "INSERT INTO hub.quota_unreadable (owner_id, since, device_id) VALUES (%s, %s, %s)", (BEN, READ, DEVICE)
    )
    writer.execute(
        "INSERT INTO hub.quota_limit (owner_id, at, until, readable, device_id, fetched_at)"
        " VALUES (%s, %s, NULL, true, %s, %s)",
        (ANNA, LATER, DEVICE, READ),
    )
    _limit(writer, 1, f"own:{ANNA}", "blocked")
    _limit(writer, 2, f"own:{ANNA}", "exhausted", until=HELD)
    _limit(writer, 3, f"own:{ANNA}", "exhausted", until=CREATED)  # over
    _limit(writer, 4, f"own:openai:{ANNA}", "blocked")
    _limit(writer, 5, f"own:openai:{ORG}", "exhausted", until=HELD)
    _limit(writer, 6, f"own:{GONE}", "blocked")  # its record is gone


@pytest.fixture
def taken(hub_db: HubDatabase, tmp_path: Path) -> Iterator[psycopg.Connection[Any]]:
    """The writer's connection after the migration ran on every stored shape."""
    previous = tmp_path / "previous"
    previous.mkdir()
    before = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.stem < STEM]
    for path in before:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(before)}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        _record(writer, 1, ANNA, FIRST, marked=True)
        _record(writer, 2, ANNA, FIRST, marked=False)
        _record(writer, 3, ANNA, PROGRAM, marked=True)
        _record(writer, 4, BEN, FIRST, marked=True)
        # the organization's marked record is not its oldest one
        _record(writer, 5, ORG, PROGRAM, marked=True, created=LATER)
        _record(writer, 6, ORG, PROGRAM, marked=False)
        _record(writer, 7, ORG, FIRST, marked=False)
        _kept_by_owner(writer)
        stored = writer.execute(RECORDS).fetchall()
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        # no record, version or mark is written: not even a row version changed
        assert writer.execute(RECORDS).fetchall() == stored
        yield writer
    assert run_migrate(hub_db.migrate_env()) == (f"unchanged {len(load_migrations())}", 0)


def test_every_record_that_served_its_owner_has_the_own_use(taken: psycopg.Connection[Any]) -> None:
    found = taken.execute(USES).fetchall()
    assert found == [
        (_id(1), ANNA, FIRST),
        (_id(3), ANNA, PROGRAM),
        (_id(4), BEN, FIRST),
        (_id(5), ORG, PROGRAM),  # marked before: held since its creation
        (_id(6), ORG, PROGRAM),  # it served the organization's sessions already: held since the migration
    ]
    unnamed = "SELECT hub.subscription_unnamed(%s, %s)::text"
    assert taken.execute(unnamed, (ORG, PROGRAM)).fetchone() == (_id(5),)
    assert taken.execute(unnamed, (ANNA, FIRST)).fetchone() == (_id(1),)
    assert taken.execute(unnamed, (ORG, FIRST)).fetchone() == (None,)


def test_what_was_kept_by_owner_is_kept_by_record(taken: psycopg.Connection[Any]) -> None:
    readings = taken.execute(
        "SELECT credential_id::text, owner_id::text, windows, unreadable, fetched_at, device_id::text"
        " FROM hub.subscription_quota ORDER BY credential_id"
    ).fetchall()
    assert readings == [
        (
            _id(1),
            ANNA,
            [
                {
                    "window": "five_hour",
                    "used_percent": 12.5,
                    "severity": "ok",
                    "resets_at": "2026-12-28T01:02:03.456Z",
                },
                {"window": "seven_day", "used_percent": 50, "severity": "ok", "resets_at": None},
            ],
            False,
            READ,
            DEVICE,
        ),
        (_id(4), BEN, None, True, READ, DEVICE),
    ]
    limits = "SELECT credential_id::text, owner_id::text, at, until, readable FROM hub.subscription_limit"
    assert taken.execute(limits).fetchall() == [(_id(1), ANNA, LATER, None, True)]
    opened = (
        "SELECT access_key, kind, identity, until FROM hub.access_limit WHERE access_key NOT LIKE 'own:%'"
        " ORDER BY access_key, kind"
    )
    assert taken.execute(opened).fetchall() == [
        # a refusal is one of the version the record has; a used-up mark outlives a renewal of the same login
        (_id(1), "blocked", "1", None),
        (_id(1), "exhausted", None, HELD),
        (_id(3), "blocked", "3", None),
        (_id(5), "exhausted", None, HELD),
    ]
    # the rows it copied from stay
    assert taken.execute("SELECT count(*) FROM hub.access_limit WHERE access_key LIKE 'own:%'").fetchone() == (6,)
    assert taken.execute("SELECT count(*) FROM hub.quota_snapshot").fetchone() == (3,)


def test_a_repeated_adoption_takes_only_what_is_newer(taken: psycopg.Connection[Any]) -> None:
    assert taken.execute(ADOPT, (ALWAYS,)).fetchone() == (0,)
    # the previous hub wrote a newer reading and the end of the observed limit while the release was rolled out
    newer = datetime(2026, 12, 27, 12, tzinfo=UTC)
    taken.execute("UPDATE hub.quota_snapshot SET fetched_at = %s WHERE device_id = %s", (newer, DEVICE))
    taken.execute("UPDATE hub.quota_limit SET until = %s", (newer,))
    assert taken.execute(ADOPT, (HELD,)).fetchone() == (0,)  # nothing was written after that time
    assert taken.execute(ADOPT, (READ,)).fetchone() == (2,)
    assert taken.execute("SELECT until FROM hub.subscription_limit").fetchall() == [(newer,)]
    # a newer reading of the record itself is never replaced by the older one of its owner
    taken.execute("UPDATE hub.subscription_quota SET fetched_at = %s, windows = '[]' WHERE NOT unreadable", (HELD,))
    assert taken.execute(ADOPT, (ALWAYS,)).fetchone() == (0,)


def _started(writer: psycopg.Connection[Any]) -> int:
    """A start of the hub (`agent_hub.app._subscriptions_adopted`); the rows it copied."""
    with writer.transaction():
        return ownuse.adopt(writer)


def test_a_start_copies_each_row_once(taken: psycopg.Connection[Any]) -> None:
    """What the previous hub wrote since the last start is copied at the next one; a reading and limits the hub ended
    or removed meanwhile do not come back with a later start."""
    assert _started(taken) == 0
    taken.execute("UPDATE hub.quota_snapshot SET fetched_at = clock_timestamp() WHERE device_id = %s", (DEVICE,))
    assert _started(taken) == 1
    taken.execute("DELETE FROM hub.subscription_quota")
    taken.execute("DELETE FROM hub.subscription_limit")
    assert [_started(taken), _started(taken)] == [0, 0]
    assert taken.execute("SELECT count(*) FROM hub.subscription_quota").fetchone() == (0,)
    assert taken.execute("SELECT count(*) FROM hub.subscription_limit").fetchone() == (0,)
    assert taken.execute("SELECT count(*), max(id) FROM hub.subscription_adoption").fetchone() == (1, 1)


def test_a_start_after_a_change_of_the_own_use_copies_nothing_to_another_record(
    taken: psycopg.Connection[Any],
) -> None:
    """The own use moves from one record to another: neither the rows a start copied before nor one the previous hub
    wrote for the former record since then reach the other, whatever moment the copy starts from."""
    assert _started(taken) == 0
    taken.execute("UPDATE hub.quota_snapshot SET fetched_at = clock_timestamp() WHERE device_id = %s", (DEVICE,))
    ownuse.give(taken, _id(2), datetime.now(UTC))
    ownuse.take(taken, _id(1))
    assert ownuse.unnamed(taken, ANNA, FIRST) == UUID(_id(2))
    assert _started(taken) == 0
    assert taken.execute(ADOPT, (ALWAYS,)).fetchone() == (0,)
    copied = "SELECT count(*) FROM hub.subscription_quota WHERE credential_id = %s"
    assert taken.execute(copied, (_id(2),)).fetchone() == (0,)
    assert taken.execute(copied.replace("_quota", "_limit"), (_id(2),)).fetchone() == (0,)
    assert taken.execute("SELECT count(*) FROM hub.access_limit WHERE access_key = %s", (_id(2),)).fetchone() == (0,)
    # what the previous hub writes from now on is of the record it finds by the mark now
    taken.execute("UPDATE hub.quota_snapshot SET fetched_at = clock_timestamp() WHERE device_id = %s", (DEVICE,))
    assert _started(taken) == 1
    assert taken.execute(copied, (_id(2),)).fetchone() == (1,)


def test_the_mark_follows_the_use(taken: psycopg.Connection[Any]) -> None:
    held = [_id(1), _id(3), _id(4), _id(5)]
    assert taken.execute(MARKED).fetchall() == [(record,) for record in held]
    # a second record gets the own use: the one that held it longer stays the record an old form means
    taken.execute(
        "INSERT INTO hub.subscription_own_use (credential_id, owner_id, kind, since) VALUES (%s, %s, %s, now())",
        (_id(2), ANNA, FIRST),
    )
    assert taken.execute(MARKED).fetchall() == [(record,) for record in held]
    taken.execute("DELETE FROM hub.subscription_own_use WHERE credential_id = %s", (_id(1),))
    assert taken.execute(MARKED).fetchall() == [(_id(2),), (_id(3),), (_id(4),), (_id(5),)]
    # and a deleted record leaves it to the next one
    taken.execute("DELETE FROM hub.credential WHERE id = %s", (_id(5),))
    assert taken.execute(MARKED).fetchall() == [(_id(2),), (_id(3),), (_id(4),), (_id(6),)]


def test_what_the_previous_hub_stores_or_moves_gets_the_use(taken: psycopg.Connection[Any]) -> None:
    move = "UPDATE hub.credential SET owner_id = %s, owner_kind = %s, is_primary = %s WHERE id = %s"
    taken.execute(move, (ORG, "org", False, _id(3)))
    assert (_id(3), ORG, PROGRAM) in taken.execute(USES).fetchall()
    assert (_id(3),) not in taken.execute(MARKED).fetchall()
    taken.execute(move, (ANNA, "user", True, _id(3)))
    assert (_id(3), ANNA, PROGRAM) in taken.execute(USES).fetchall()
    assert (_id(3),) in taken.execute(MARKED).fetchall()
    _record(taken, 8, BEN, PROGRAM, marked=True)
    _record(taken, 9, BEN, FIRST, marked=False)
    uses = taken.execute(USES).fetchall()
    assert (_id(8), BEN, PROGRAM) in uses
    assert _id(9) not in [use[0] for use in uses]


def test_a_restore_keeps_the_rows_as_they_are(taken: psycopg.Connection[Any]) -> None:
    """Rows inserted while a restore runs carry their own marks and uses; neither trigger adds or changes one."""
    before = taken.execute(USES).fetchall()
    with taken.transaction():
        taken.execute("SELECT set_config('agent_hub.restoring', 'on', true)")
        _record(taken, 10, BEN, PROGRAM, marked=True)
        assert taken.execute(USES).fetchall() == before
        taken.execute("DELETE FROM hub.subscription_own_use WHERE credential_id = %s", (_id(4),))
        assert (_id(4),) in taken.execute(MARKED).fetchall()


def test_an_order_of_the_own_source_may_name_its_record(taken: psycopg.Connection[Any]) -> None:
    definition = "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'session_access_named_check'"
    row = taken.execute(definition).fetchone()
    assert row is not None
    assert "'own'::text" in row[0]
