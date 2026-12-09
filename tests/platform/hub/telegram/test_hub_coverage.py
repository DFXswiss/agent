"""ADR-706 sections 2 and 6: the paths of the hub's Telegram code the other files of the suite leave out, on real
PostgreSQL.

- A stored `telegram_bot` record without its mirror row (no route leaves this state behind - `0099_telegram_bot`
  creates the mirror with the kind, and every write of the kind writes its row in the same transaction -; the test
  removes the row directly, as a defensive path): a repeat of its bytes is `400 request_invalid` (`stored_bot` finds
  no `bot_id`), and the next version writes the mirror row again.
- No token in exception texts (ADR-706 section 2: never in an error text or a log line): every refusal the Telegram
  code raises on the real path - `bot_in_use` of a write naming a claimed bot, `bot_in_use` of a second claim with the
  database's unique violation as its context, a repeat under another bot, a missing `bot_id`, a device write naming
  another bot, the other unique violation of the mirror - holds none of the canaries (the fake token, its secret part,
  the bot's name, the link code) in its message, its detail, its traceback or the captured log.
"""

from __future__ import annotations

import logging
import threading
import time
import traceback
import uuid
from collections.abc import Callable
from typing import Any, cast

import psycopg
import psycopg.errors
import pytest

from agent_hub.credentials import records
from agent_hub.errors import HubError
from agent_hub.telegram import store
from tests.platform.hub.agents.test_orchestrator import execute
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import World
from tests.platform.hub.telegram.support import BOT_ID, BOT_NAME, CODE, FAKE_TOKEN, KIND, NO_CONTRACT, Bot, Json

CANARIES = (FAKE_TOKEN, FAKE_TOKEN.split(":", 1)[1], BOT_NAME, CODE)
POINTER = {"pointers": ["/bot_id"]}
Connection = psycopg.Connection[Any]


def test_a_repeat_of_a_record_without_its_mirror_row_is_refused(bot: Bot) -> None:
    record = bot.created()
    record_id = record["header"]["id"]
    # no row that is not removed (the hub never deletes one, E-66)
    execute(bot.hub, "UPDATE hub.telegram_bot_use SET removed_at = now() WHERE owner_id = %s", bot.user.id)
    response = bot.put(record, 0)
    assert response.status_code == 400, response.text
    assert (response.json()["error"], response.json()["detail"]) == ("request_invalid", POINTER)
    assert bot.stored() == []
    assert bot.rows("SELECT version FROM hub.credential WHERE id = %s", record_id) == [(1,)]
    # the next version mirrors the bot again
    assert bot.put(bot.record(version=2, record_id=record_id), 1).json() == {"version": 2}
    assert bot.stored() == [(record_id, BOT_ID, "unchecked", 0, 0, None, None)]


def _author(connection: Connection, owner: Bot) -> records.Author:
    key = records.identity_key(connection, uuid.UUID(owner.user.id))
    assert key is not None
    return records.Author(id=uuid.UUID(owner.user.id), kind="user", sig_public=key)


def _put(connection: Connection, owner: Bot, record: Json, expected: int, bot_id: int | None) -> None:
    records.put_record(
        connection,
        owner=uuid.UUID(owner.user.id),
        kind=KIND,
        record=record,
        expected_version=expected,
        author=_author(connection, owner),
        now=owner.hub.clock(),
        root_key=owner.hub.config.platform_root_key,
        bot_id=bot_id,
    )


def _raised(bot: Bot, work: Callable[[Connection], None], expected: type[BaseException]) -> BaseException:
    """What `work` raises on a real connection (of the type `expected`); its transaction is rolled back."""
    with bot.hub.pool.connection() as connection:
        with pytest.raises(expected) as raised, connection.transaction(force_rollback=True):
            work(connection)
        return raised.value


def _texts(error: BaseException) -> str:
    """Message, representation, detail and the whole traceback with its chained causes and contexts."""
    parts = [str(error), repr(error), "".join(traceback.format_exception(error))]
    if isinstance(error, HubError):
        parts.append(repr(error.detail))
    return "\n".join(parts)


def test_no_exception_of_the_telegram_code_holds_a_canary(
    world: World, fleet: Fleet, bot: Bot, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    record = bot.created()
    record_id = record["header"]["id"]
    other = Bot.build(world, fleet)
    unclaimed = other.created()  # the same bot, not claimed yet: allowed
    assert bot.status("ok").status_code == 200  # the owner's claim
    taken = other.record(version=2, record_id=unclaimed["header"]["id"])
    owner_id, other_id = uuid.UUID(bot.user.id), uuid.UUID(other.user.id)

    def claim(connection: Connection) -> None:
        found = store.Report("ok", 0, 0, (uuid.UUID(unclaimed["header"]["id"]), 1), BOT_ID)
        store.report(connection, other_id, uuid.UUID(other.device.id), found, other.hub.clock())

    def stray_row(connection: Connection) -> None:
        # the owner's mirror row under the record ID of another owner's row breaks `credential_id` unique (among the
        # rows not removed), not the bot's constraint
        store.mirror(connection, uuid.UUID(unclaimed["header"]["id"]), owner_id, BOT_ID + 7, bot.hub.clock())

    cases: dict[str, tuple[Callable[[Connection], None], type[BaseException], str | None, object]] = {
        "bot_in_use": (lambda c: _put(c, other, taken, 1, BOT_ID), HubError, "id_conflict", {"reason": "bot_in_use"}),
        "claim_in_use": (claim, HubError, "id_conflict", {"reason": "bot_in_use"}),
        "repeat_other_bot": (lambda c: _put(c, bot, record, 0, BOT_ID + 1), HubError, "request_invalid", POINTER),
        "missing_bot_id": (lambda c: _put(c, bot, record, 0, None), HubError, "request_invalid", POINTER),
        "device_other_bot": (
            lambda c: store.require_stored(c, owner_id, BOT_ID + 1),
            HubError,
            "request_invalid",
            POINTER,
        ),
        "other_unique": (stray_row, psycopg.errors.UniqueViolation, None, None),
    }
    found: list[str] = []
    for name, (work, kind, code, detail) in cases.items():
        error = _raised(bot, work, kind)
        if isinstance(error, HubError):
            assert (error.code, error.detail) == (code, detail), name
        found.append(_texts(error))
    # the refusal of a second claim keeps the database's violation only as its context, never as a message of its own
    conflict = _raised(bot, cases["claim_in_use"][0], HubError)
    assert str(conflict) == "id_conflict"
    assert isinstance(conflict.__context__, psycopg.errors.UniqueViolation)
    assert cast(Any, conflict.__context__).diag.constraint_name == store.BOT_CONSTRAINT
    # nothing of those attempts stayed
    assert bot.stored()[0][:2] == (record_id, BOT_ID)
    assert other.stored()[0][1:3] == (BOT_ID, "unchecked")
    assert not other.claimed()
    # the same refusals through the routes
    refused_put = other.put(taken, 1)
    assert refused_put.status_code == 409, refused_put.text
    refused_claim = other.status("ok")
    assert refused_claim.status_code == 409, refused_claim.text
    wrong = bot.put(record, 0, bot_id=BOT_ID + 1, extensions=NO_CONTRACT)
    assert wrong.status_code == 400, wrong.text
    found.extend((refused_put.text, refused_claim.text, wrong.text, caplog.text))
    text = "\n".join(found)
    for canary in CANARIES:
        assert canary not in text, canary


def _blocked(bot: Bot, pid: int) -> bool:
    """Whether the backend `pid` waits for a lock another backend holds."""
    return bool(bot.rows("SELECT cardinality(pg_catalog.pg_blocking_pids(%s)) > 0", pid)[0][0])


def test_a_stale_report_never_overwrites_a_new_version_written_at_the_same_time(bot: Bot) -> None:
    """A report checked with version 1 that starts while the owner writes version 2 of the same bot waits for the
    owner's credential lock (`records.lock_owner`) and then compares the committed version: `409 version_conflict`
    with reason `record_outdated`, and the row keeps the `unchecked` of version 2 (no `token_revoked` of a former
    token over it)."""
    record = bot.created()
    record_id = uuid.UUID(record["header"]["id"])
    assert bot.status("ok").status_code == 200  # the row's state is `ok`: version 2 sets it back to `unchecked`
    owner_id, device = uuid.UUID(bot.user.id), uuid.UUID(bot.device.id)
    stale = store.Report("token_revoked", 0, 0, (record_id, 1))
    outcome: list[BaseException | store.Outcome | None] = []
    with bot.hub.pool.connection() as writer, bot.hub.pool.connection() as reporter:
        pid = reporter.info.backend_pid

        def report() -> None:
            try:
                with reporter.transaction():
                    outcome.append(store.report(reporter, owner_id, device, stale, bot.hub.clock()))
            except HubError as error:
                outcome.append(error)

        with writer.transaction():
            _put(writer, bot, bot.record(version=2, record_id=str(record_id)), 1, BOT_ID)  # not committed yet
            thread = threading.Thread(target=report)
            thread.start()
            deadline = time.monotonic() + 10
            while not _blocked(bot, pid):  # the report waits for the write
                assert thread.is_alive(), outcome
                assert time.monotonic() < deadline
                time.sleep(0.01)
        thread.join(10)
    assert not thread.is_alive()
    [error] = outcome
    assert isinstance(error, HubError), error
    assert (error.code, error.detail) == ("version_conflict", {"expected": 2, "reason": "record_outdated"})
    assert bot.stored_version() == 2
    assert bot.stored()[0][:3] == (str(record_id), BOT_ID, "unchecked")


def test_only_the_bot_constraint_is_bot_in_use(world: World, fleet: Fleet, bot: Bot, owner: Connection) -> None:
    """A unique violation of a report that is not `BOT_CONSTRAINT` is no `bot_in_use`: it stays the database's error
    (a test index stands in for any other unique index of the table; it exists only in this test's transaction, which
    is rolled back, so no other connection ever sees it)."""
    mine = uuid.UUID(bot.created()["header"]["id"])
    other = Bot.build(world, fleet)
    theirs = uuid.UUID(other.created()["header"]["id"])
    owner_id, other_id = uuid.UUID(bot.user.id), uuid.UUID(other.user.id)

    def two_reports(connection: Connection) -> None:
        now = bot.hub.clock()
        store.report(connection, owner_id, uuid.UUID(bot.device.id), store.Report("conflict", 5, 0, (mine, 1)), now)
        store.report(connection, other_id, uuid.UUID(other.device.id), store.Report("conflict", 5, 0, (theirs, 1)), now)

    with owner.transaction(force_rollback=True):
        owner.execute("CREATE UNIQUE INDEX telegram_test_refused ON hub.telegram_bot_use (refused) WHERE refused > 0")
        with pytest.raises(psycopg.errors.UniqueViolation) as raised, owner.transaction():
            two_reports(owner)
    assert cast(Any, raised.value).diag.constraint_name == "telegram_test_refused"
    assert owner.execute("SELECT to_regclass('hub.telegram_test_refused')").fetchone() == (None,)
