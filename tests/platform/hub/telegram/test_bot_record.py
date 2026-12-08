"""U-HUB-telegram (I2): the user's `telegram_bot` record carries the plaintext `bot_id`, mirrored in
`hub.telegram_bot_use` in the record's transaction - required for this kind and refused for every other kind (`400
request_invalid`, pointer `/bot_id`), inserted on create, set `unchecked` again (with `state_at`, audited) by a new
version with the same `bot_id`; another one
marks the old row `removed_at` with the status it had and inserts a new one (E-66: nothing is overwritten); a bot
another user claims (its device reported `ok`) is `409 id_conflict` with reason `bot_in_use`, for a write and for a
device's claim, decided by the partial unique index (also for two concurrent claims); a bot ID named without its
token blocks nobody, and `token_revoked` or `mismatch` releases a claim; a device answering `telegram.link` names the
stored `bot_id` unchanged; `DELETE` keeps the row, marked `removed_at` and unclaimed (E-66), and the next record gets
a row of its own; a `CK` rotation keeps it."""

from __future__ import annotations

import threading
import uuid
from typing import Any

import httpx
import psycopg
import psycopg.errors
import pytest

from agent_hub.credentials import records
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.telegram import store
from tests.platform.hub.agents.test_orchestrator import execute, refused
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import World
from tests.platform.hub.telegram.support import BOT_ID, KIND, NO_CONTRACT, Bot, Json, body

POINTER = {"pointers": ["/bot_id"]}


def invalid(response: httpx.Response) -> None:
    assert response.status_code == 400, response.text
    assert (response.json()["error"], response.json()["detail"]) == ("request_invalid", POINTER)


def test_the_bot_id_is_mirrored_with_the_record(bot: Bot) -> None:
    record = bot.record()
    response = bot.put(record, 0)
    assert (response.status_code, response.json()) == (200, {"version": 1})
    record_id = record["header"]["id"]
    assert bot.stored() == [(record_id, BOT_ID, "unchecked", 0, 0, None, None)]
    # an update with the same bot keeps the row and its counters; its state is `unchecked` again (a new token or a link:
    # the device checks it once more), `state_at` moved and the change audited as `telegram.status`
    assert bot.status("ok", 3, 0).status_code == 200
    bot.hub.clock.advance(5)
    second = bot.record(version=2, record_id=record_id)
    assert bot.put(second, 1).json() == {"version": 2}
    assert bot.stored() == [(record_id, BOT_ID, "unchecked", 3, 0, bot.hub.clock(), bot.device.id)]
    assert bot.me()["telegram"] == {
        "bot_id": BOT_ID,
        "state": "unchecked",
        "state_at": format_time(bot.hub.clock()),
        "refused": 3,
        "blocked": 0,
    }
    assert bot.claimed()  # the claim stays with the bot until the device's check says otherwise
    assert bot.rows(
        "SELECT actor_kind, actor_id::text, detail FROM hub.audit WHERE action = 'telegram.status' ORDER BY seq DESC"
        " LIMIT 1"
    ) == [("user", bot.user.id, {"state": "unchecked", "refused": 3, "blocked": 0, "claimed": True})]
    # the device's next check moves it on, the next version back; a further version of the unchecked row changes no
    # state and writes no `telegram.status` row
    assert bot.status("ok", 3, 0).status_code == 200
    assert bot.stored()[0][2] == "ok"
    third_same = bot.record(version=3, record_id=record_id)
    assert bot.put(third_same, 2).json() == {"version": 3}
    assert bot.stored()[0][2] == "unchecked"
    statuses = bot.rows("SELECT count(*) FROM hub.audit WHERE action = 'telegram.status'")
    fourth_same = bot.record(version=4, record_id=record_id)
    assert bot.put(fourth_same, 3).json() == {"version": 4}
    assert bot.rows("SELECT count(*) FROM hub.audit WHERE action = 'telegram.status'") == statuses
    second = fourth_same
    # the same bytes again are a repeat; under another bot they are refused and change nothing
    assert bot.put(second, 3).json() == {"version": 4}
    invalid(bot.put(second, 3, bot_id=BOT_ID + 1, extensions=NO_CONTRACT))
    # another bot gets a new row (the status of the old bot does not apply to it); the old row stays with its status,
    # removed and unclaimed (E-66)
    assert bot.status("ok", 3, 0).status_code == 200
    third = bot.record(version=5, record_id=record_id, sealed=body(987654321, token="987654321:" + "F" * 35))
    assert bot.put(third, 4, bot_id=987654321).json() == {"version": 5}
    assert bot.stored() == [(record_id, 987654321, "unchecked", 0, 0, None, None)]
    [(old_id, old_bot, old_claimed, old_removed)] = bot.removed()
    assert (old_id, old_bot, old_claimed) == (record_id, BOT_ID, False)
    assert old_removed is not None
    assert bot.rows(
        "SELECT state, refused FROM hub.telegram_bot_use WHERE owner_id = %s AND removed_at IS NOT NULL", bot.user.id
    ) == [("ok", 3)]
    [detail] = bot.rows(
        "SELECT detail FROM hub.audit WHERE action = 'credential.put' AND target_id = %s ORDER BY seq DESC LIMIT 1",
        record_id,
    )
    assert detail == ({"kind": KIND, "version": 5, "owner_kind": "user"},)


def test_the_bot_id_only_and_always_for_the_telegram_bot(bot: Bot) -> None:
    invalid(bot.put(bot.record(), 0, bot_id=None, extensions=NO_CONTRACT))
    assert bot.rows("SELECT count(*) FROM hub.credential WHERE owner_id = %s", bot.user.id) == [(0,)]
    sent = {"record": bot.record(), "expected_version": 0, "bot_id": BOT_ID}
    invalid(bot.user.browser.put("/v1/me/credentials/github", json=sent, extensions=NO_CONTRACT))
    for wrong in (0, -1, "123", 2**53):
        response = bot.put(bot.record(), 0, bot_id=wrong, extensions=NO_CONTRACT)  # type: ignore[arg-type]
        assert response.status_code == 400, (wrong, response.text)
    assert bot.stored() == []
    # the function itself refuses either way before it touches anything
    with bot.hub.pool.connection() as connection:
        for kind, bot_id in ((KIND, None), ("github", BOT_ID)):
            with pytest.raises(HubError) as raised:
                records.put_record(
                    connection,
                    owner=uuid.UUID(bot.user.id),
                    kind=kind,
                    record={},
                    expected_version=0,
                    author=records.Author(uuid.UUID(bot.user.id), "user", b""),
                    now=bot.hub.clock(),
                    root_key=bot.hub.config.platform_root_key,
                    bot_id=bot_id,
                )
            assert (raised.value.code, raised.value.detail) == ("request_invalid", POINTER)


def test_two_users_never_share_a_bot(world: World, fleet: Fleet, bot: Bot) -> None:
    bot.created()
    assert bot.status("ok").status_code == 200  # the owner's device confirmed the token: the bot is claimed
    assert bot.claimed()
    other = Bot.build(world, fleet)
    taken = other.put(other.record(), 0)
    refused(taken, 409, "id_conflict", "bot_in_use")
    assert other.stored() == []
    assert other.rows("SELECT count(*) FROM hub.credential WHERE owner_id = %s", other.user.id) == [(0,)]
    # another bot is fine, and moving to a claimed bot is refused as well
    first = other.record(sealed=body(555000111))
    assert other.put(first, 0, bot_id=555000111).status_code == 200
    moved = other.record(version=2, record_id=first["header"]["id"])
    refused(other.put(moved, 1), 409, "id_conflict", "bot_in_use")
    assert [row[1] for row in other.stored()] == [555000111]
    # after the first user deleted its record, the bot is free again
    assert bot.user.browser.delete(f"/v1/me/credentials/{KIND}").json() == {}
    assert other.put(moved, 1).json() == {"version": 2}


def test_a_bot_id_without_its_token_never_blocks_the_owner(world: World, fleet: Fleet, bot: Bot) -> None:
    """Defect 10 of Review 1: whoever stores another person's bot ID first (the ID is no secret) claims nothing. The
    owner stores the bot, the owner's device confirms the token and claims it; the squatter's device reports what its
    `getMe` found (`mismatch`, another bot, or `token_revoked`, `401`) and never claims; its `ok` would be refused."""
    squatter = Bot.build(world, fleet)
    squatted = squatter.created()  # the owner's bot ID with a token that is not the bot's
    assert not squatter.claimed()
    # the owner is not blocked: an unconfirmed row claims nothing
    record = bot.created()
    assert bot.stored()[0][:3] == (record["header"]["id"], BOT_ID, "unchecked")
    # the squatter's device: `getMe` named another bot, then Telegram refused the token - no claim either way
    for state in ("mismatch", "token_revoked"):
        assert squatter.status(state).status_code == 200
        assert not squatter.claimed()
    # the owner's device confirms the token: the claim holds, the squatter's `ok` and next write are refused
    assert bot.status("ok").status_code == 200
    assert bot.claimed()
    refused(squatter.status("ok"), 409, "id_conflict", "bot_in_use")
    assert squatter.stored()[0][2] == "token_revoked"  # the refused report wrote nothing
    refused(squatter.put(squatter.record(version=2, record_id=squatted["header"]["id"]), 1), 409, "id_conflict")


def test_a_failed_check_releases_the_claim(world: World, fleet: Fleet, bot: Bot) -> None:
    """A claim follows the device's check: states without a check result keep it, `token_revoked` and `mismatch`
    release it, and the bot is free for another user's confirmed token; another bot of the record drops the claim."""
    record = bot.created()
    assert bot.status("ok").status_code == 200
    for state in ("conflict", "unreachable"):
        assert bot.status(state).status_code == 200
        assert bot.claimed(), state
    other = Bot.build(world, fleet)
    for state in ("token_revoked", "mismatch"):
        assert bot.status("ok").status_code == 200
        assert bot.claimed()
        assert bot.status(state).status_code == 200
        assert not bot.claimed(), state
    assert other.put(other.record(), 0).status_code == 200
    assert other.status("ok").status_code == 200
    assert other.claimed()
    refused(bot.status("ok"), 409, "id_conflict", "bot_in_use")
    # the first owner moves to another bot: its row starts unclaimed for the new bot
    moved = bot.record(version=2, record_id=record["header"]["id"], sealed=body(555000111))
    assert bot.put(moved, 1, bot_id=555000111).json() == {"version": 2}
    assert bot.stored()[0][1:3] == (555000111, "unchecked")
    assert not bot.claimed()
    assert bot.status("ok").status_code == 200
    assert bot.claimed()


def test_concurrent_claims_of_one_bot_keep_exactly_one(world: World, fleet: Fleet, bot: Bot) -> None:
    """The partial unique index decides: of two users who both stored one bot, exactly one concurrent claim wins."""
    other = Bot.build(world, fleet)
    for owner in (bot, other):
        owner.created()
    barrier = threading.Barrier(2, timeout=30)
    outcomes: list[tuple[int, Any]] = []

    def claim(owner: Bot) -> None:
        barrier.wait()
        response = owner.status("ok")
        outcomes.append((response.status_code, response.json()))

    threads = [threading.Thread(target=claim, args=(owner,)) for owner in (bot, other)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
        assert not thread.is_alive()
    assert sorted(status for status, _ in outcomes) == [200, 409]
    assert [answer["detail"] for status, answer in outcomes if status == 409] == [{"reason": "bot_in_use"}]
    assert bot.rows("SELECT count(*) FROM hub.telegram_bot_use WHERE bot_id = %s AND claimed", BOT_ID) == [(1,)]


def test_another_unique_violation_is_not_a_bot_in_use(bot: Bot) -> None:
    """Only the `bot_id` constraint answers `bot_in_use`; any other violation is no content error of the write."""
    record = bot.created()
    with bot.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        stray = uuid7()
        # a row of another owner under a record ID (no foreign key: only the mirror row matters here)
        connection.execute(
            "INSERT INTO hub.telegram_bot_use (id, credential_id, owner_id, bot_id) VALUES (%s, %s, %s, 41)",
            (uuid7(), stray, uuid7()),
        )
        # the owner's mirror row for that record ID breaks `credential_id` unique, not the bot's constraint
        with pytest.raises(psycopg.errors.UniqueViolation) as raised:
            store.mirror(connection, uuid.UUID(stray), uuid.UUID(bot.user.id), 42, bot.hub.clock())
        assert raised.value.diag.constraint_name == "telegram_bot_use_credential_id_key"
        assert raised.value.diag.constraint_name != store.BOT_CONSTRAINT
    assert [row[0] for row in bot.stored()] == [record["header"]["id"]]


def test_the_device_answering_the_link_names_the_stored_bot(bot: Bot) -> None:
    record = bot.created()
    record_id = record["header"]["id"]
    request_id = bot.linked()
    linked = body(accounts=[{"user_id": 1001, "chat_id": 1001, "linked_at": "2026-11-21T12:00:00.000Z"}])
    written = bot.record(version=2, record_id=record_id, author=bot.device, sealed=linked)
    invalid(bot.device_put(written, 1, request_id, bot_id=BOT_ID + 1, extensions=NO_CONTRACT))
    invalid(bot.device_put(written, 1, request_id, bot_id=None, extensions=NO_CONTRACT))
    response = bot.device_put(written, 1, request_id)
    assert (response.status_code, response.json()) == (200, {"version": 2})
    assert [(row[0], row[1]) for row in bot.stored()] == [(record_id, BOT_ID)]
    (author,) = bot.rows("SELECT header_text::jsonb ->> 'author' FROM hub.credential WHERE id = %s", record_id)
    assert author == (bot.device.id,)
    # an answered link never writes again
    assert bot.answer(request_id).status_code == 200
    again = bot.record(version=3, record_id=record_id, author=bot.device)
    refused(bot.device_put(again, 2, request_id), 403, "forbidden")


def test_a_device_never_creates_the_record_and_never_writes_another_kind_with_a_bot(bot: Bot) -> None:
    request_id = bot.linked()
    created = bot.record(author=bot.device)
    invalid(bot.device_put(created, 0, request_id, extensions=NO_CONTRACT))
    assert bot.stored() == []
    # a link lets the device write no other kind
    sent: Json = {"record": created, "expected_version": 0, "request_id": request_id, "bot_id": BOT_ID}
    other = bot.client().put(f"/v1/device/credentials/{bot.user.id}/github", json=sent, extensions=NO_CONTRACT)
    refused(other, 403, "forbidden")


def test_a_rotation_keeps_the_row_and_delete_marks_it_removed(bot: Bot) -> None:
    """E-66: deleting the record keeps its mirror row, marked `removed_at` and unclaimed; the bot is free for another
    user at once, and the owner's next record gets a row of its own."""
    record = bot.created()
    record_id = record["header"]["id"]
    execute(
        bot.hub,
        "UPDATE hub.telegram_bot_use SET state = 'ok', blocked = 2, claimed = true WHERE owner_id = %s",
        bot.user.id,
    )
    response = bot.rotate(record)
    assert response.status_code == 200, response.text
    assert bot.rows("SELECT version, epoch FROM hub.credential WHERE id = %s", record_id) == [(2, 2)]
    assert bot.stored() == [(record_id, BOT_ID, "ok", 0, 2, None, None)]
    assert bot.user.browser.delete(f"/v1/me/credentials/{KIND}").json() == {}
    assert bot.stored() == []
    [(removed_id, removed_bot, claimed, removed_at)] = bot.removed()
    assert (removed_id, removed_bot, claimed) == (record_id, BOT_ID, False)
    assert removed_at is not None
    assert bot.me() == {"telegram": None}
    # a second delete finds nothing and changes nothing
    refused(bot.user.browser.delete(f"/v1/me/credentials/{KIND}"), 404, "not_found")
    assert bot.removed() == [(record_id, BOT_ID, False, removed_at)]
    # the next record of the owner, with the same bot: a new row beside the removed one
    again = bot.record(epoch=max(bot.keys))
    assert bot.put(again, 0).status_code == 200
    assert [row[:2] for row in bot.stored()] == [(again["header"]["id"], BOT_ID)]
    assert bot.rows("SELECT count(*) FROM hub.telegram_bot_use WHERE owner_id = %s", bot.user.id) == [(2,)]
    assert bot.status().status_code == 200
    assert bot.claimed()


def test_deleting_a_record_of_another_kind_leaves_the_mirror_alone(bot: Bot) -> None:
    """`delete_record` marks a mirror row removed only for `telegram_bot`: deleting the owner's record of another kind
    through `DELETE /v1/me/credentials/{kind}` changes no `telegram_bot_use` row."""
    record = bot.created()
    execute(bot.hub, "UPDATE hub.telegram_bot_use SET state = 'ok', claimed = true WHERE owner_id = %s", bot.user.id)
    other = uuid7()
    # the owner's primary record of another kind: a copy of the stored row, so every column check holds
    execute(
        bot.hub,
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, created_at,"
        " is_primary) SELECT %s, owner_id, 'kas', version, epoch, header_text, ct, sig, updated_at, created_at, true"
        " FROM hub.credential WHERE id = %s",
        other,
        record["header"]["id"],
    )
    every_row = "SELECT * FROM hub.telegram_bot_use ORDER BY credential_id"
    before = bot.rows(every_row)
    assert before
    assert bot.user.browser.delete("/v1/me/credentials/kas").json() == {}
    assert bot.rows("SELECT count(*) FROM hub.credential WHERE id = %s", other) == [(0,)]
    assert bot.rows(every_row) == before
    assert bot.claimed()
    assert bot.removed() == []


def test_a_removed_record_id_gets_a_new_row(bot: Bot) -> None:
    """A write that names the record ID of a removed row gets a new row with a fresh state; the removed row stays as
    it was (E-66: a row is never taken back or overwritten)."""
    record = bot.created()
    record_id = record["header"]["id"]
    with bot.hub.pool.connection() as connection:
        store.remove(connection, uuid.UUID(record_id), bot.hub.clock())
        assert store.stored_bot(connection, uuid.UUID(record_id)) is None
        store.mirror(connection, uuid.UUID(record_id), uuid.UUID(bot.user.id), BOT_ID, bot.hub.clock())
    assert bot.stored() == [(record_id, BOT_ID, "unchecked", 0, 0, None, None)]
    # the removed row stays as it was beside the new one (E-66)
    assert [row[:3] for row in bot.removed()] == [(record_id, BOT_ID, False)]
