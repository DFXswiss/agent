"""Migration `0099_telegram_bot` (ADR-706) on real PostgreSQL: it applies on the schema before it with data and on a
fresh database; the change notices know the kind `telegram_bot` and keep every earlier kind (`cloudflare_pages` of
`0090_cloudflare_pages_credential` too), the device requests the kind `telegram.link`; a user
holds one `telegram_bot` record (the primary index `credential_owner_primary`), and `hub.telegram_bot_use` holds one
bot per user and one user per claimed bot - unclaimed rows of two users may name one `bot_id`, a second claim of it is
refused by the database (the partial index `telegram_bot_use_bot_id_key`) - with the closed state list, counters that
are never negative, and a row that is never deleted (E-66) but marked `removed_at` and unclaimed."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg import sql

from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from tests.platform.hub.conftest import HubDatabase

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
STEM = "0099_telegram_bot"
ALICE = "0190f0f0-0000-7000-8000-0000000000a1"
BOB = "0190f0f0-0000-7000-8000-0000000000b1"
DEVICE = "0190f0f0-0000-7000-8000-0000000000d1"
ALICE_BOT = "0190f0f0-0000-7000-8000-0000000000c1"
BOB_BOT = "0190f0f0-0000-7000-8000-0000000000c2"
ALICE_SECOND = "0190f0f0-0000-7000-8000-0000000000c3"
REQUEST = "0190f0f0-0000-7000-8000-0000000000e1"
AT = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)
BOT_ID = 123456789
"""The numeric ID of a bot (the number before the colon of its token; no token is stored anywhere here)."""


def _record(writer: psycopg.Connection[Any], record_id: str, owner: str, *, primary: bool = True) -> None:
    writer.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, created_at,"
        " is_primary) VALUES (%s, %s, 'telegram_bot', 1, 1, '{}', %s, %s, %s, %s, %s)",
        (record_id, owner, bytes(28), bytes(64), AT, AT, primary),
    )


def _use(writer: psycopg.Connection[Any], record_id: str, owner: str, bot_id: int) -> None:
    writer.execute(
        "INSERT INTO hub.telegram_bot_use (id, credential_id, owner_id, bot_id) VALUES (gen_random_uuid(), %s, %s, %s)",
        (record_id, owner, bot_id),
    )


def test_the_migration_follows_the_last_one_on_develop() -> None:
    """The migration takes the number after its predecessor in the series (read from the list, not named here)."""
    stems = [item.stem for item in load_migrations()]
    previous = stems[stems.index(STEM) - 1]
    assert int(STEM[:4]) == int(previous[:4]) + 1


def test_it_applies_on_the_previous_schema_with_data(hub_db: HubDatabase, tmp_path: Path) -> None:
    previous = tmp_path / "previous"
    previous.mkdir()
    before = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.stem < STEM]
    for path in before:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(before)}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        # a record of the new kind may exist before (the hub does not check credential kinds); notices may not
        _record(writer, ALICE_BOT, ALICE)
        for kind in ("kas", "cloudflare_pages"):
            writer.execute(
                "INSERT INTO hub.credential_notice (device_id, owner_id, kind, changed_at) VALUES (%s, %s, %s, %s)",
                (DEVICE, ALICE, kind, AT),
            )
        with pytest.raises(psycopg.errors.CheckViolation):
            writer.execute(
                "INSERT INTO hub.credential_notice (device_id, owner_id, kind, changed_at)"
                " VALUES (%s, %s, 'telegram_bot', %s)",
                (DEVICE, ALICE, AT),
            )
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        assert writer.execute("SELECT kind, version FROM hub.credential").fetchall() == [("telegram_bot", 1)]
        assert writer.execute("SELECT kind FROM hub.credential_notice ORDER BY kind").fetchall() == [
            ("cloudflare_pages",),
            ("kas",),
        ]
        assert writer.execute("SELECT count(*) FROM hub.telegram_bot_use").fetchall() == [(0,)]
        _use(writer, ALICE_BOT, ALICE, BOT_ID)
    assert run_migrate(hub_db.migrate_env()) == (f"unchanged {len(load_migrations())}", 0)


def test_the_change_notices_and_device_requests_know_the_new_kinds(writer: psycopg.Connection[Any]) -> None:
    writer.execute(
        "INSERT INTO hub.credential_notice (device_id, owner_id, kind, changed_at) VALUES (%s, %s, 'telegram_bot', %s)",
        (DEVICE, ALICE, AT),
    )
    request = (
        "INSERT INTO hub.device_request (id, user_id, device_id, kind, state, envelope, created_at, expires_at, slot)"
        " VALUES (%s, %s, %s, %s, 'pending', '{}', %s, %s, %s)"
    )
    writer.execute(request, (REQUEST, ALICE, DEVICE, "telegram.link", AT, AT + timedelta(minutes=10), ALICE))
    assert writer.execute("SELECT kind FROM hub.device_request").fetchall() == [("telegram.link",)]
    with pytest.raises(psycopg.errors.CheckViolation):
        writer.execute(
            "INSERT INTO hub.credential_notice (device_id, owner_id, kind, changed_at) VALUES (%s, %s, 'telegram', %s)",
            (DEVICE, BOB, AT),
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        writer.execute(request, (BOB_BOT, BOB, DEVICE, "telegram.unlink", AT, AT + timedelta(minutes=10), BOB))


def test_a_user_holds_one_telegram_bot_record(writer: psycopg.Connection[Any]) -> None:
    _record(writer, ALICE_BOT, ALICE)
    with pytest.raises(psycopg.errors.UniqueViolation, match="credential_owner_primary"):
        _record(writer, ALICE_SECOND, ALICE)
    # a further, non-primary record is only allowed for the kinds with several records (credential_primary_check)
    with pytest.raises(psycopg.errors.CheckViolation, match="credential_primary_check"):
        _record(writer, ALICE_SECOND, ALICE, primary=False)


def test_one_bot_per_user_and_one_user_per_bot(writer: psycopg.Connection[Any]) -> None:
    _record(writer, ALICE_BOT, ALICE)
    _record(writer, BOB_BOT, BOB)
    _use(writer, ALICE_BOT, ALICE, BOT_ID)
    row = writer.execute(
        "SELECT owner_id::text, bot_id, state, refused, blocked, state_at, device_id, claimed FROM hub.telegram_bot_use"
    ).fetchall()
    assert row == [(ALICE, BOT_ID, "unchecked", 0, 0, None, None, False)]
    # the same user with a second row is refused
    with pytest.raises(psycopg.errors.UniqueViolation, match="telegram_bot_use_owner_id_key"):
        _use(writer, BOB_BOT, ALICE, BOT_ID + 1)
    # a record has one row that is not removed
    with pytest.raises(psycopg.errors.UniqueViolation, match="telegram_bot_use_credential_id_key"):
        _use(writer, ALICE_BOT, BOB, BOT_ID + 1)
    # an unclaimed row blocks nobody: another user may name the same bot
    _use(writer, BOB_BOT, BOB, BOT_ID)
    claim = "UPDATE hub.telegram_bot_use SET claimed = true WHERE owner_id = %s"
    writer.execute(claim, (ALICE,))
    # a second claim of the bot is refused by the database
    with pytest.raises(psycopg.errors.UniqueViolation, match="telegram_bot_use_bot_id_key"):
        writer.execute(claim, (BOB,))
    # a released claim frees the bot for the other user
    writer.execute("UPDATE hub.telegram_bot_use SET claimed = false WHERE owner_id = %s", (ALICE,))
    writer.execute(claim, (BOB,))
    claimed = "SELECT owner_id::text FROM hub.telegram_bot_use WHERE claimed"
    assert writer.execute(claimed).fetchall() == [(BOB,)]


@pytest.mark.parametrize(
    ("column", "value"),
    [("bot_id", 0), ("bot_id", -1), ("state", "running"), ("refused", -1), ("blocked", -1)],
)
def test_the_checks_of_the_columns(writer: psycopg.Connection[Any], column: str, value: object) -> None:
    _record(writer, ALICE_BOT, ALICE)
    _use(writer, ALICE_BOT, ALICE, BOT_ID)
    update = sql.SQL("UPDATE hub.telegram_bot_use SET {} = %s").format(sql.Identifier(column))
    with pytest.raises(psycopg.errors.CheckViolation):
        writer.execute(update, (value,))


def test_the_device_reports_the_state(writer: psycopg.Connection[Any]) -> None:
    _record(writer, ALICE_BOT, ALICE)
    _use(writer, ALICE_BOT, ALICE, BOT_ID)
    for state in ("ok", "token_revoked", "conflict", "unreachable", "mismatch", "unchecked"):
        writer.execute(
            "UPDATE hub.telegram_bot_use SET state = %s, refused = 3, blocked = 1, state_at = %s, device_id = %s",
            (state, AT, DEVICE),
        )
        assert writer.execute("SELECT state, refused, blocked FROM hub.telegram_bot_use").fetchall() == [(state, 3, 1)]


def test_a_row_is_never_deleted_but_marked_removed(writer: psycopg.Connection[Any]) -> None:
    """E-66: the writer may not delete a row and no foreign key removes it with its record; a removed row is unclaimed,
    and neither its owner nor its bot blocks a new row."""
    _record(writer, ALICE_BOT, ALICE)
    _use(writer, ALICE_BOT, ALICE, BOT_ID)
    writer.execute("UPDATE hub.telegram_bot_use SET claimed = true WHERE owner_id = %s", (ALICE,))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        writer.execute("DELETE FROM hub.telegram_bot_use WHERE owner_id = %s", (ALICE,))
    writer.execute("DELETE FROM hub.credential WHERE id = %s", (ALICE_BOT,))
    assert writer.execute("SELECT count(*) FROM hub.telegram_bot_use").fetchall() == [(1,)]
    # a removed row is never claimed
    with pytest.raises(psycopg.errors.CheckViolation, match="telegram_bot_use_removed_unclaimed"):
        writer.execute("UPDATE hub.telegram_bot_use SET removed_at = %s WHERE owner_id = %s", (AT, ALICE))
    writer.execute("UPDATE hub.telegram_bot_use SET claimed = false, removed_at = %s WHERE owner_id = %s", (AT, ALICE))
    # the user's next record gets a row of its own, the bot may be claimed again
    _record(writer, ALICE_SECOND, ALICE)
    _use(writer, ALICE_SECOND, ALICE, BOT_ID)
    # the removed row's record ID may get a new row as well (the old one stays)
    writer.execute("UPDATE hub.telegram_bot_use SET removed_at = %s WHERE credential_id = %s", (AT, ALICE_SECOND))
    _use(writer, ALICE_SECOND, ALICE, BOT_ID)
    claim = "UPDATE hub.telegram_bot_use SET claimed = true WHERE credential_id = %s AND removed_at IS NULL"
    writer.execute(claim, (ALICE_SECOND,))
    rows = (
        "SELECT credential_id::text, claimed, removed_at FROM hub.telegram_bot_use"
        " ORDER BY credential_id, removed_at NULLS LAST"
    )
    assert writer.execute(rows).fetchall() == [
        (ALICE_BOT, False, AT),
        (ALICE_SECOND, False, AT),
        (ALICE_SECOND, True, None),
    ]
