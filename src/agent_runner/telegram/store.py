"""Rows of the Telegram bridge (`store/migrations/0077_telegram.sql`): IDs, offsets, states and counters only.

Every function takes the caller's connection; none keeps a token or a text.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

STOPPED = frozenset({"token_revoked", "mismatch"})
"""States that end polling and sending until the owner's record changes."""
HELD, DELIVERING, ACCEPTED, UNCERTAIN, REFUSED, ANSWERED = (
    "held",
    "delivering",
    "accepted",
    "uncertain",
    "refused",
    "answered",
)
SETTLED = frozenset({ACCEPTED, UNCERTAIN, REFUSED, ANSWERED})
"""Update states after which the update is never handled again (only its offset is confirmed)."""
OWED_NOTICE, OWED_LINK_FAILED = "notice", "link_failed"
"""The text a `/start` kept for the bot's pause is owed (`Update.owed`)."""
PENDING, SENT, BLOCKED, FAILED = "pending", "sent", "blocked", "failed"
OUT_FINAL = frozenset({SENT, BLOCKED, FAILED})


@dataclass(frozen=True)
class Poll:
    owner_id: str
    session_id: str
    session_created_at: datetime
    record_version: int | None
    bot_id: int | None
    update_offset: int
    state: str
    refused: int
    blocked: int
    reported: tuple[str | None, int | None, int | None]
    retired: bool
    served: bool
    """The hub took a status of this device with `session_id` (the mirror sends only then)."""
    confirmed_version: int | None = None
    """The record version whose `getMe` named the record's bot (None until it did): `ok` is reported only for it."""
    linked_version: int | None = None
    """The newest record version this device wrote with a linked account (`linked`): no poll while the cached record is
    that record at an older version (`bridge._behind_link`)."""
    linked_record: str | None = None
    """The ID of the record `linked_version` belongs to."""
    record_id: str | None = None
    """The ID of the record `record_version` belongs to: a record deleted and connected again starts at version 1 under
    another ID, and counts as a new record (`set_record`)."""

    @property
    def status(self) -> tuple[str, int, int]:
        """`(state, refused, blocked)`: what the hub is told."""
        return self.state, self.refused, self.blocked


_POLL = (
    "owner_id::text, session_id::text, session_created_at, record_version, bot_id, update_offset, state, refused,"
    " blocked, reported_state, reported_refused, reported_blocked, retired, served, confirmed_version, linked_version,"
    " linked_record::text, record_id::text"
)


def _poll(row: tuple[Any, ...]) -> Poll:
    return Poll(
        owner_id=row[0],
        session_id=row[1],
        session_created_at=row[2],
        record_version=row[3],
        bot_id=row[4],
        update_offset=int(row[5]),
        state=row[6],
        refused=int(row[7]),
        blocked=int(row[8]),
        reported=(row[9], row[10], row[11]),
        retired=bool(row[12]),
        served=bool(row[13]),
        confirmed_version=row[14],
        linked_version=row[15],
        linked_record=row[16],
        record_id=row[17],
    )


async def poll(conn: AsyncConnection[Any], owner: str) -> Poll | None:
    cur = await conn.execute(f"SELECT {_POLL} FROM runner.telegram_poll WHERE owner_id = %s", (owner,))
    row = await cur.fetchone()
    return None if row is None else _poll(row)


async def polls(conn: AsyncConnection[Any]) -> list[Poll]:
    cur = await conn.execute(f"SELECT {_POLL} FROM runner.telegram_poll ORDER BY owner_id")
    return [_poll(row) for row in await cur.fetchall()]


async def serve(conn: AsyncConnection[Any], owner: str, session_id: str, created_at: datetime) -> None:
    """The owner's hosted orchestrator's newest main session on this device: a session newer than every one seen before
    (`session_created_at`) replaces the one in the row (and is asked of the hub again after a retirement, not `served`
    until the hub took it); an older one changes nothing."""
    await conn.execute(
        "INSERT INTO runner.telegram_poll (owner_id, session_id, session_created_at) VALUES (%s, %s, %s)"
        " ON CONFLICT (owner_id) DO UPDATE SET session_id = EXCLUDED.session_id,"
        " session_created_at = EXCLUDED.session_created_at, retired = false, served = false, updated_at = now()"
        " WHERE runner.telegram_poll.session_created_at < EXCLUDED.session_created_at",
        (owner, session_id, created_at),
    )


async def set_record(conn: AsyncConnection[Any], owner: str, version: int, bot_id: int, record_id: str) -> None:
    """A new version of the owner's record, or another record (a disconnect and a new connection, `record_id`): the
    state starts again at `unchecked`, no version is confirmed (a revoked or mismatched token is checked again once the
    record changed), the row is not `served` until the hub takes a status for it (the mirror waits) and a retired owner
    is served again (the status tells the hub). Another bot
    starts its updates afresh: Telegram numbers the updates per bot, so the offset goes back to 0 and the rows of the
    former bot's updates are deleted (an update of the new bot with the same ID is never taken for one of the old), and
    its counters start at 0 (the hub's row of another bot starts there too). One transaction (a savepoint inside the
    caller's): the offset never goes back to 0 without the former bot's rows going too."""
    async with conn.transaction():
        found = await poll(conn, owner)
        other_bot = found is not None and found.bot_id not in (None, bot_id)  # the first record follows no former bot
        await conn.execute(
            "UPDATE runner.telegram_poll SET record_version = %s, bot_id = %s, record_id = %s, state = 'unchecked',"
            " retired = false, served = false, confirmed_version = NULL,"
            " update_offset = CASE WHEN %s THEN 0 ELSE update_offset END,"
            " refused = CASE WHEN %s THEN 0 ELSE refused END, blocked = CASE WHEN %s THEN 0 ELSE blocked END,"
            " updated_at = now() WHERE owner_id = %s",
            (version, bot_id, record_id, other_bot, other_bot, other_bot, owner),
        )
        if other_bot:
            await conn.execute("DELETE FROM runner.telegram_update WHERE owner_id = %s", (owner,))


async def confirm_bot(conn: AsyncConnection[Any], owner: str, version: int) -> None:
    """`getMe` with the token of record version `version` named the record's bot: `ok` may be reported for it."""
    await conn.execute(
        "UPDATE runner.telegram_poll SET confirmed_version = %s, updated_at = now() WHERE owner_id = %s",
        (version, owner),
    )


async def linked(conn: AsyncConnection[Any], owner: str, record_id: str, version: int) -> None:
    """This device wrote version `version` of the record `record_id` with a linked account (`linking.add_account`); for
    the same record it never moves back, another record replaces it. The hub sends the writing device no change notice
    of its own write, so the poller fetches the record before it polls while the cached one is that record at an older
    version (`bridge._behind_link`, which clears it with `unlinked` once that no longer holds)."""
    await conn.execute(
        "UPDATE runner.telegram_poll SET linked_version = CASE WHEN linked_record = %s"
        " THEN GREATEST(COALESCE(linked_version, 0), %s) ELSE %s END, linked_record = %s, updated_at = now()"
        " WHERE owner_id = %s",
        (record_id, version, version, record_id, owner),
    )


async def unlinked(conn: AsyncConnection[Any], owner: str) -> None:
    """The poller no longer waits for a linked version: the cached record holds it, or is another record (a disconnect
    and a new connection) or none."""
    await conn.execute(
        "UPDATE runner.telegram_poll SET linked_version = NULL, linked_record = NULL, updated_at = now()"
        " WHERE owner_id = %s",
        (owner,),
    )


async def set_state(conn: AsyncConnection[Any], owner: str, state: str, record: tuple[int, str] | None = None) -> None:
    """Set the owner's state; with `record` (`(version, record ID)` of the record the state was learned with) only while
    the row still belongs to that record, so a state of a former token never lands on a newer record's row (the status
    names the row's record, `bridge._send_status`)."""
    if record is None:
        await conn.execute(
            "UPDATE runner.telegram_poll SET state = %s, updated_at = now() WHERE owner_id = %s", (state, owner)
        )
        return
    await conn.execute(
        "UPDATE runner.telegram_poll SET state = %s, updated_at = now()"
        " WHERE owner_id = %s AND record_version = %s AND record_id = %s",
        (state, owner, *record),
    )


async def recovered(conn: AsyncConnection[Any], owner: str, record: tuple[int, str]) -> None:
    """Telegram answered a `getUpdates` with the token of `record` (`(version, record ID)`): the state is `ok` again -
    only while the row still belongs to that record and is not `STOPPED` (a `token_revoked` another path set
    meanwhile, or a `mismatch`, stays until the record changes)."""
    await conn.execute(
        "UPDATE runner.telegram_poll SET state = 'ok', updated_at = now()"
        " WHERE owner_id = %s AND record_version = %s AND record_id = %s AND state <> ALL(%s)",
        (owner, *record, sorted(STOPPED)),
    )


COUNTER_MAX = 2**31 - 1
"""The counters stop there, the bound the hub takes (`device-telegram-put.request.json`)."""


async def count(conn: AsyncConnection[Any], owner: str, *, refused: int = 0, blocked: int = 0) -> None:
    await conn.execute(
        "UPDATE runner.telegram_poll SET refused = LEAST(refused + %s, %s), blocked = LEAST(blocked + %s, %s),"
        " updated_at = now()"
        " WHERE owner_id = %s",
        (refused, COUNTER_MAX, blocked, COUNTER_MAX, owner),
    )


async def confirm(conn: AsyncConnection[Any], owner: str, offset: int) -> None:
    """The next `getUpdates` starts at `offset` (Telegram forgets every update below it); never moves back (only a
    renumbering of Telegram's update IDs restarts it, `renumbered`)."""
    await conn.execute(
        "UPDATE runner.telegram_poll SET update_offset = GREATEST(update_offset, %s), updated_at = now()"
        " WHERE owner_id = %s",
        (offset, owner),
    )


async def renumbered(conn: AsyncConnection[Any], owner: str, lowest: int) -> None:
    """Telegram numbered the bot's updates afresh (after a week without an update the next ID is chosen at random, also
    below the stored offset): the offset starts again at the lowest ID it returned, and the rows of the former numbering
    are dropped, as for another bot (`set_record`) - an update of the new numbering with a former ID is never taken for
    the former one. Its prompt's event ID differs from the former one's all the same (the message date is its time,
    `inbound.prompt_id`). One transaction (a savepoint inside the caller's), as `set_record`."""
    async with conn.transaction():
        await conn.execute(
            "UPDATE runner.telegram_poll SET update_offset = %s, updated_at = now() WHERE owner_id = %s",
            (lowest, owner),
        )
        await conn.execute("DELETE FROM runner.telegram_update WHERE owner_id = %s", (owner,))


async def forget_confirmed(conn: AsyncConnection[Any], owner: str, offset: int) -> None:
    """Drop the rows of updates Telegram no longer delivers (below the offset a `getUpdates` just confirmed)."""
    await conn.execute("DELETE FROM runner.telegram_update WHERE owner_id = %s AND update_id < %s", (owner, offset))


async def reported(conn: AsyncConnection[Any], sent: Poll, status: tuple[str, int, int]) -> bool:
    """The hub took the status `sent` was the row of: this device serves the owner with that session (`served`, no
    longer retired) - only while the row still names that session, record and record version; True when it did. A row
    that moved on meanwhile (another pass retired it after a `403`, or took another record) stays as it is: a late
    accept never marks the next session served."""
    cur = await conn.execute(
        "UPDATE runner.telegram_poll SET reported_state = %s, reported_refused = %s, reported_blocked = %s,"
        " served = true, retired = false WHERE owner_id = %s AND session_id = %s"
        " AND record_id IS NOT DISTINCT FROM %s AND record_version IS NOT DISTINCT FROM %s",
        (*status, sent.owner_id, sent.session_id, sent.record_id, sent.record_version),
    )
    return cur.rowcount == 1


async def unserve(conn: AsyncConnection[Any], owner: str) -> None:
    """The hub refused this device's status (any refusal but a retiring one): not `served` until it takes one again."""
    await conn.execute(
        "UPDATE runner.telegram_poll SET served = false, updated_at = now() WHERE owner_id = %s", (owner,)
    )


async def unserve_all(conn: AsyncConnection[Any]) -> None:
    """A start of the daemon (the bridge's first `align`): no row is `served` until the hub takes a status of it."""
    await conn.execute("UPDATE runner.telegram_poll SET served = false, updated_at = now() WHERE served")


async def retire(conn: AsyncConnection[Any], sent: Poll, session_id: str) -> bool:
    """The hub refused the status `sent` was the row of (`403`): it means another session (of another device, or
    another candidate here), which `session_id` - the next candidate - is asked for next (`session_created_at` stays
    the newest one seen). Only while the row still names the session, record and record version the status was sent
    for, as `reported`; True when it did. A row that moved on meanwhile (`serve` took a newer session, `set_record`
    another record) stays as it is: a late `403` for a former session never retires the session served now."""
    cur = await conn.execute(
        "UPDATE runner.telegram_poll SET retired = true, served = false, session_id = %s, updated_at = now()"
        " WHERE owner_id = %s AND session_id = %s"
        " AND record_id IS NOT DISTINCT FROM %s AND record_version IS NOT DISTINCT FROM %s",
        (session_id, sent.owner_id, sent.session_id, sent.record_id, sent.record_version),
    )
    return cur.rowcount == 1


@dataclass(frozen=True)
class Update:
    """The stored state of an update: `unknown` - a hand-over of it had an outcome nobody can tell; `event_id` - the
    event ID of its prompt, stored at its first hand-over and used by every later one; `owed` - the text a `/start`
    kept for the bot's pause is owed (`OWED_NOTICE`, `OWED_LINK_FAILED`), decided when it was kept, None otherwise;
    `kept` - the seconds since the update was first kept for an orchestrator that cannot take it (`park`), None while
    it was not; `told` - the words of the texts its chat got for it meanwhile (`tell`)."""

    state: str
    attempts: int
    unknown: bool
    event_id: str | None
    owed: str | None = None
    kept: float | None = None
    told: tuple[str, ...] = ()


async def update(conn: AsyncConnection[Any], owner: str, update_id: int) -> Update | None:
    """The stored state of an update, None when it was not seen before."""
    cur = await conn.execute(
        "SELECT state, attempts, unknown, event_id::text, owed, EXTRACT(EPOCH FROM now() - kept_at)::float8, told"
        " FROM runner.telegram_update WHERE owner_id = %s AND update_id = %s",
        (owner, update_id),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    return Update(str(row[0]), int(row[1]), bool(row[2]), row[3], row[4], row[5], tuple(row[6]))


async def park(
    conn: AsyncConnection[Any], owner: str, update_id: int, *, unknown: bool = False, told: Sequence[str] = ()
) -> None:
    """Keep an update whose orchestrator cannot take it (`inbound._park`): `held` with its passes at 0 - they bound a
    short hold, the message's age a kept update -, `kept_at` set once, `unknown` once set stays set, and `told` added
    to the words its chat got, whose order stays (the newest last)."""
    await conn.execute(
        "INSERT INTO runner.telegram_update AS u (owner_id, update_id, state, attempts, unknown, kept_at, told)"
        " VALUES (%s, %s, %s, 0, %s, now(), %s) ON CONFLICT (owner_id, update_id) DO UPDATE SET"
        " state = EXCLUDED.state, attempts = 0, unknown = u.unknown OR EXCLUDED.unknown,"
        " kept_at = COALESCE(u.kept_at, EXCLUDED.kept_at),"
        " told = u.told || ARRAY(SELECT word FROM unnest(EXCLUDED.told) word WHERE word <> ALL (u.told)),"
        " updated_at = now()",
        (owner, update_id, HELD, unknown, list(told)),
    )


async def tell(conn: AsyncConnection[Any], owner: str, update_id: int, word: str, *, sent: bool = True) -> None:
    """Record that the chat gets the text `word` for a kept update, before it is sent; `sent` false takes it back when
    Telegram did not take the text (the bot's pause, a refused token), so a later pass sends it."""
    change = "array_append(array_remove(told, %(word)s), %(word)s)" if sent else "array_remove(told, %(word)s)"
    await conn.execute(
        f"UPDATE runner.telegram_update SET told = {change}, updated_at = now()"
        " WHERE owner_id = %(owner)s AND update_id = %(update)s",
        {"word": word, "owner": owner, "update": update_id},
    )


async def mark(
    conn: AsyncConnection[Any],
    owner: str,
    update_id: int,
    state: str,
    *,
    event_id: str | None = None,
    unknown: bool = False,
    owed: str | None = None,
    count: bool = True,
) -> None:
    """Set an update's state; `held` counts one more attempt (not with `count` false: the pass was counted before, by
    `count_pass`); `unknown` once set stays set (a later outcome never makes a hand-over with an unknown outcome a known
    one); `owed` once set stays set (the owed text of a `/start` is what happened when it was kept, never what the
    record says later)."""
    await conn.execute(
        "INSERT INTO runner.telegram_update (owner_id, update_id, state, attempts, event_id, unknown, owed)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (owner_id, update_id) DO UPDATE SET state = EXCLUDED.state,"
        " attempts = runner.telegram_update.attempts + EXCLUDED.attempts,"
        " event_id = COALESCE(EXCLUDED.event_id, runner.telegram_update.event_id),"
        " unknown = runner.telegram_update.unknown OR EXCLUDED.unknown,"
        " owed = COALESCE(runner.telegram_update.owed, EXCLUDED.owed), updated_at = now()",
        (owner, update_id, state, 1 if state == HELD and count else 0, event_id, unknown, owed),
    )


async def count_pass(conn: AsyncConnection[Any], owner: str, update_id: int) -> None:
    """Count one more attempt of an update before its work starts, its state as it is (`held` for an update not seen
    before): a pass that never ends - the daemon stops or crashes during a voice message's download or hand-over - is
    counted all the same, so the stored passes bound the repeats of a crash loop too."""
    await conn.execute(
        "INSERT INTO runner.telegram_update (owner_id, update_id, state, attempts) VALUES (%s, %s, %s, 1)"
        " ON CONFLICT (owner_id, update_id) DO UPDATE SET attempts = runner.telegram_update.attempts + 1,"
        " updated_at = now()",
        (owner, update_id, HELD),
    )


@dataclass(frozen=True)
class Out:
    state: str
    parts_sent: int
    attempts: int
    next_at: datetime | None


async def out(conn: AsyncConnection[Any], session_id: str, message_id: str, chat_id: int) -> Out | None:
    cur = await conn.execute(
        "SELECT state, parts_sent, attempts, next_at FROM runner.telegram_out"
        " WHERE session_id = %s AND message_id = %s AND chat_id = %s",
        (session_id, message_id, chat_id),
    )
    row = await cur.fetchone()
    return None if row is None else Out(str(row[0]), int(row[1]), int(row[2]), row[3])


async def put_out(
    conn: AsyncConnection[Any],
    session_id: str,
    message_id: str,
    chat_id: int,
    *,
    state: str,
    parts_sent: int,
    attempts: int = 0,
    next_at: datetime | None = None,
) -> None:
    await conn.execute(
        "INSERT INTO runner.telegram_out (session_id, message_id, chat_id, state, parts_sent, attempts, next_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (session_id, message_id, chat_id) DO UPDATE SET"
        " state = EXCLUDED.state, parts_sent = EXCLUDED.parts_sent, attempts = EXCLUDED.attempts,"
        " next_at = EXCLUDED.next_at, updated_at = now()",
        (session_id, message_id, chat_id, state, parts_sent, attempts, next_at),
    )


OPEN_LIMIT = 1000
"""Open mirror rows one pass looks at; more are seen by the next passes."""


async def open_out(conn: AsyncConnection[Any], session_id: str) -> dict[tuple[str, int], datetime]:
    """`(message_id, chat_id)` of the session's mirror rows that are not final (`pending`), each with the time it was
    last written (`updated_at`: a row of a link the chat had before it was unlinked and linked again was last written
    before that link, `mirror.pending`)."""
    cur = await conn.execute(
        "SELECT message_id, chat_id, updated_at FROM runner.telegram_out WHERE session_id = %s AND state = %s"
        " ORDER BY updated_at, message_id, chat_id LIMIT %s",
        (session_id, PENDING, OPEN_LIMIT),
    )
    return {(str(row[0]), int(row[1])): row[2] for row in await cur.fetchall()}


async def fail_out(conn: AsyncConnection[Any], session_id: str, message_id: str, chat_id: int) -> bool:
    """Mark a `pending` mirror row `failed`; False when it was not pending (any more)."""
    cur = await conn.execute(
        "UPDATE runner.telegram_out SET state = %s, next_at = NULL, updated_at = now()"
        " WHERE session_id = %s AND message_id = %s AND chat_id = %s AND state = %s",
        (FAILED, session_id, message_id, chat_id, PENDING),
    )
    return cur.rowcount == 1


OUT_RETAIN_S = 7 * 24 * 3600
"""Age after which a mirror row is dropped. A draft can live longer than that in the outbox (`sync.outbox.prune` keeps
what the hub has not acknowledged and the item with the highest `origin_seq`), so the mirror never reads a draft older
than this less `subagents.results.MARGIN` (`mirror.pending`): a message whose row is gone is never sent again."""


async def prune_out(conn: AsyncConnection[Any]) -> None:
    await conn.execute(
        "DELETE FROM runner.telegram_out WHERE updated_at < now() - make_interval(secs => %s)", (OUT_RETAIN_S,)
    )


@dataclass(frozen=True)
class Asked:
    """A question the mirror sent to a chat (`runner.telegram_question`, ADR-993): the Telegram message that holds the
    poll or the buttons, the assistant message (`draft_id`) of the session it came from - one question for every chat
    it went to -, the poll's ID (None for buttons), the message's `date`, the sealed question and options, the update
    that answered the question (in any of its chats; None while it is open) and whether this message was closed."""

    owner_id: str
    chat_id: int
    message_id: int
    session_id: str
    draft_id: str
    bot_id: int
    kind: str
    poll_id: str | None
    sent_date: int
    texts_ct: bytes
    answer_update: int | None
    closed: bool
    close_attempts: int


_ASKED = (
    "owner_id::text, chat_id, message_id, session_id::text, draft_id, bot_id, kind, poll_id, sent_date, texts_ct,"
    " answer_update, closed, close_attempts"
)


def _asked(row: tuple[Any, ...]) -> Asked:
    return Asked(
        owner_id=row[0],
        chat_id=int(row[1]),
        message_id=int(row[2]),
        session_id=row[3],
        draft_id=row[4],
        bot_id=int(row[5]),
        kind=row[6],
        poll_id=row[7],
        sent_date=int(row[8]),
        texts_ct=bytes(row[9]),
        answer_update=row[10],
        closed=bool(row[11]),
        close_attempts=int(row[12]),
    )


async def ask(conn: AsyncConnection[Any], asked: Asked) -> None:
    """Record a question the mirror sent (a repeat of the same message changes nothing)."""
    await conn.execute(
        "INSERT INTO runner.telegram_question (owner_id, chat_id, message_id, session_id, draft_id, bot_id, kind,"
        " poll_id, sent_date, texts_ct) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
        (
            asked.owner_id,
            asked.chat_id,
            asked.message_id,
            asked.session_id,
            asked.draft_id,
            asked.bot_id,
            asked.kind,
            asked.poll_id,
            asked.sent_date,
            asked.texts_ct,
        ),
    )


async def asked_message(
    conn: AsyncConnection[Any], owner: str, bot_id: int, chat_id: int, message_id: int
) -> Asked | None:
    """The question of a Telegram message of the owner's bot (the buttons a press names)."""
    cur = await conn.execute(
        f"SELECT {_ASKED} FROM runner.telegram_question"
        " WHERE owner_id = %s AND bot_id = %s AND chat_id = %s AND message_id = %s",
        (owner, bot_id, chat_id, message_id),
    )
    row = await cur.fetchone()
    return None if row is None else _asked(row)


async def asked_poll(conn: AsyncConnection[Any], owner: str, bot_id: int, poll_id: str) -> Asked | None:
    """The question of a poll of the owner's bot (the poll a vote names)."""
    cur = await conn.execute(
        f"SELECT {_ASKED} FROM runner.telegram_question WHERE owner_id = %s AND bot_id = %s AND poll_id = %s",
        (owner, bot_id, poll_id),
    )
    row = await cur.fetchone()
    return None if row is None else _asked(row)


async def claim_answer(conn: AsyncConnection[Any], asked: Asked, update_id: int) -> bool:
    """Take `update_id` as the answer of the question in every chat it went to, unless another update answered it
    first; True when `update_id` is (now or before) its answer. One answer per question: a second vote, a press in
    another chat or a press after a vote is no answer."""
    async with conn.transaction():
        await conn.execute(
            "UPDATE runner.telegram_question SET answer_update = %s, updated_at = now()"
            " WHERE owner_id = %s AND bot_id = %s AND session_id = %s AND draft_id = %s AND answer_update IS NULL",
            (update_id, asked.owner_id, asked.bot_id, asked.session_id, asked.draft_id),
        )
        cur = await conn.execute(
            "SELECT answer_update FROM runner.telegram_question"
            " WHERE owner_id = %s AND bot_id = %s AND chat_id = %s AND message_id = %s",
            (asked.owner_id, asked.bot_id, asked.chat_id, asked.message_id),
        )
        row = await cur.fetchone()
    return row is not None and row[0] == update_id


CLOSE_LIMIT = 50
"""Questions one pass closes at most; more are closed by the next passes."""


async def to_close(conn: AsyncConnection[Any], owner: str, bot_id: int, attempts: int) -> list[Asked]:
    """The owner's answered questions of the bot whose message is not closed yet, with fewer than `attempts` failed
    attempts, oldest first."""
    cur = await conn.execute(
        f"SELECT {_ASKED} FROM runner.telegram_question WHERE owner_id = %s AND bot_id = %s"
        " AND answer_update IS NOT NULL AND NOT closed AND close_attempts < %s"
        " ORDER BY updated_at, chat_id, message_id LIMIT %s",
        (owner, bot_id, attempts, CLOSE_LIMIT),
    )
    return [_asked(row) for row in await cur.fetchall()]


async def closed(conn: AsyncConnection[Any], asked: Asked, *, done: bool) -> None:
    """The message of an answered question was closed (`done`), or one more attempt failed."""
    await conn.execute(
        "UPDATE runner.telegram_question SET closed = closed OR %s,"
        " close_attempts = close_attempts + CASE WHEN %s THEN 0 ELSE 1 END, updated_at = now()"
        " WHERE owner_id = %s AND bot_id = %s AND chat_id = %s AND message_id = %s",
        (done, done, asked.owner_id, asked.bot_id, asked.chat_id, asked.message_id),
    )


QUESTION_RETAIN_S = 30 * 24 * 3600
"""Age after which a question's row is dropped (a vote on it then gets `texts.QUESTION_CLOSED`)."""


async def prune_questions(conn: AsyncConnection[Any]) -> None:
    await conn.execute(
        "DELETE FROM runner.telegram_question WHERE created_at < now() - make_interval(secs => %s)",
        (QUESTION_RETAIN_S,),
    )


async def notice_sent(conn: AsyncConnection[Any], owner: str, user_id: int) -> bool:
    """The end-to-end notice of the account was recorded as sent (`noticed`)."""
    cur = await conn.execute(
        "SELECT 1 FROM runner.telegram_notice WHERE owner_id = %s AND user_id = %s", (owner, user_id)
    )
    return await cur.fetchone() is not None


async def noticed(conn: AsyncConnection[Any], owner: str, user_id: int) -> bool:
    """Record that Telegram took the end-to-end notice of a linked account (only after it did); False when it was
    recorded before."""
    cur = await conn.execute(
        "INSERT INTO runner.telegram_notice (owner_id, user_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
        (owner, user_id),
    )
    return cur.rowcount == 1
