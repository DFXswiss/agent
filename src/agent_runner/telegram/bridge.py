"""The Telegram bridge of the hosted orchestrator on this device (ADR-706 sections 4 to 6; 05-runner.md section 17.8;
aligned by the reconcile step `telegram` and every `TICK_S` by the daemon task `telegram`, which stops it with the
daemon).

The deviation from E-62 / ADR-538 named in ADR-706 (open owner decision): the runner device that serves the hosted
orchestrator holds the bot token in plaintext, writes new versions of the `telegram_bot` record and handles the
Telegram chat texts in plaintext; ADR-538 already places the bridge, its token and `telegram.link` at the central
executor (Summary, §1, §4), only their package step (a §2 row and an entry in P4) waits for the owner's decision, and
the deviation ends at the latest with P6, whose strip removes the credential cache the bridge reads the record through;
the chat texts it handles are session content under ADR-538 §4a / P7
(D-538-3). ADR-835 widens it: the same device downloads a linked account's voice messages with the token (`getFile`
and the download) and carries the audio in memory, for the one hand-over only, to the orchestrator's guest, which
transcribes it offline; the transcript becomes the prompt.

**Which owners** (`targets`): an owner is served on the device that runs the main session the hub names - the newest
main session with a device of the user's hosted orchestrator (ADR-763, `GET /v1/me/orchestrator` `orchestrator`, also
when closed; the hub's `agents.hosted.channel`).
Its candidates here are the local main sessions (`depth` 0)
whose effective rights profile is the built-in `orchestrator` (by the name the hub sends, ADR-912 section 4) in the
private organization of their
owner in the verified log (`orgs.book.private_refusal`), the test of `model.hosted` (`candidates`, newest first). The
newest one is remembered in `runner.telegram_poll` and stays there after it ended (so the fixed "not running" text can
answer) until a newer one replaces it. The hub decides whether this device serves the owner with that session: right
before every `getUpdates`, again before a batch of updates is handled, and before every update that follows a voice
message of a batch (its hand-over can take minutes, `_settle_updates`), the poller sends its status with the session
(`serving`; an unchanged status writes nothing at the hub) and goes on only when the hub took it, which also marks the
row `served` (the mirror sends only then). A `403` (the hub means another session - one of another device, or another
candidate here, such as an older main session of the orchestrator - or none, ADR-706 section 6) retires the owner and
puts the next candidate into the row (`store.retire`), and this daemon forgets the owner's voice waits and albums
answered (`inbound.forget`); a retired owner is asked again every `IDLE_S` with that
candidate, without opening the record (unless the cached record is newer than the row's: then it is opened and checked
first), and serves again once the hub takes it - so the channel comes back when the hub names this device's session
again (ADR-706 section 10). A `404` (no `telegram_bot` record at the hub) and an unreachable hub skip the poll. So a
device whose session moved, also with its state still `ok`, never takes or confirms an update: Telegram keeps it for
the device that serves. An owner without a cached `telegram_bot` record is not polled and causes no hub request (the
unconfigured default): it gets no task until the credential refresh brings its record in, only its row, which
remembers its newest hosted orchestrator main session here while that one runs (`targets`; the hub lists the profile
of a running session only), so a session that ended before the record came is served all the same and a text gets the
fixed "not running" text (ADR-706 section 10).

**Per owner** two asyncio tasks run, never a blocking call on the event loop:

- the **poller** (`poll_once`): the record for one pass (`telegram.bot.opened`: the body only inside it); a new record
  version or another record (another ID, also at version 1) starts at `unchecked`, not `served` and with no version
  confirmed (another bot also starts its update offset at 0, and an answer of only update IDs below the offset -
  Telegram numbered the updates afresh after a week without one - restarts it at the lowest of them, `_renumbered`);
  `getMe` first (after every start and
  every new record): another `id` than the record's `bot_id` is `mismatch` and nothing is polled, the record's bot is
  `ok`; then the hub's check (`serving`), the bot's command menu once per record version (`_command_menu`, ADR-706
  section 12) and one long poll `getUpdates(offset, POLL_TIMEOUT_S)`. Every update is handled in order
  (`telegram.inbound.handle`) and its offset confirmed (`telegram_poll.update_offset`, the next `getUpdates`
  confirms it at Telegram) only after it is settled; an update that must wait stops the batch, and a link ends it
  (the rest is judged at the next pass with the record that names the new account: while the cached record is
  the record the link wrote at an older version, `telegram_poll.linked_version` and `linked_record`, the pass fetches it
  first and waits without a `getUpdates` when that fails; another record or none ends the wait, `_behind_link`). Right
  after a batch that
  settled an update, `getUpdates(offset, 0)` confirms the new offset at Telegram (`_acknowledge`), before the hub is
  asked again: a device that loses the owner then hands nothing it settled to the next one (and a prompt that still
  reaches a second device carries the same event ID, which the hub refuses: `inbound.prompt_id`). Telegram's
  answers: `401` -> `token_revoked` (no polling, no sending until the record changes), `409` -> `conflict` (another
  poller of the same bot) with `sync.backoff.Backoff`, `429` -> wait `retry_after`, anything else -> `unreachable` with
  the backoff. A `429` pauses the whole bot (`bot.pause_of`, ADR-706 section 6): whichever of the poller, the mirror
  and the fixed texts got it, none of them calls Telegram until `retry_after` passed (the client raises `rate_limited`
  with the remaining wait before any request), and the poller ends a batch at the pause, before its next update.
- the **mirror** (`telegram.mirror.mirror_once`).

**Status** (ADR-706 section 6, 05-runner.md section 17.8 item 6, `report`): `{session_id, state, refused, blocked,
record_id, record_version}` - with every state the record the state belongs to, and with `ok` also the `bot_id` that
`getMe` confirmed, on which the hub claims the bot (the hub refuses a status of another record or another version
than its own with `409 version_conflict`, and the row stops being `served` until the hub takes a status again; the
device then fetches the record, `_fetch_newer`, which catches up a link write it never learned of) - goes
to the hub (`PUT /v1/device/telegram/{owner}`) when it changed since the last report, once after every start of the
daemon and before every poll (`serving`) - never while `unchecked`, the hub's own state until a device reports and
again after a new record version of the same bot written by the owner or a link (a `CK` rotation keeps the hub's state,
unless it deletes a record whose version a removed device wrote;
this row starts every new version at `unchecked` all the same), never while the row belongs to another record or
version than the cached one (`store.Poll.record_id`), `ok` only for the record version `getMe` confirmed
(`store.Poll.confirmed_version`), and from `report` never for a retired owner (`serving` asks for it); metadata only,
never a token or a text. The hub audits every counter change (E-66), so higher counters alone - a stranger who writes
to the bot raises `refused` on every pass - go out at most once per `forms.COUNTER_WINDOW_S` (`outgoing`): in between,
every status (also the one of `serving` before each poll) carries the counters last reported, which the hub takes as
unchanged; a new state, lower counters, a row not `served` (a new session, record or device) and the first report
after a start send the counters at once.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

from psycopg import AsyncConnection

from agent_runner.credentials import cache
from agent_runner.credentials.cache import CredentialUnavailable, RecordRefused
from agent_runner.logrepeat import Repeats
from agent_runner.model.hosted import orchestrator_profile
from agent_runner.orgs.book import book_for, private_refusal
from agent_runner.orgs.db import session
from agent_runner.sessions import records
from agent_runner.sessions.records import LocalSession
from agent_runner.sync.backoff import Backoff
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime
from agent_runner.telegram import agentinbox, bot, inbound, media, mirror, store, texts
from agent_runner.telegram.bot import Bot, Revoked
from agent_runner.telegram.client import UPDATE_LIMIT, AnswerTooLarge, TelegramClient, TelegramError
from agent_runner.telegram.forms import COUNTER_WINDOW_S

POLL_TIMEOUT_S = 25
"""Seconds Telegram holds one `getUpdates` open."""
TICK_S = 5.0
"""Seconds between two looks of the daemon task at which owners this device serves (every reconcile run looks too)."""
IDLE_S = 30.0
"""Wait of an owner with nothing to do: no record, `token_revoked`, `mismatch`; between two questions of a retired
owner to the hub; and before a message kept for an orchestrator that cannot take it is offered again
(`inbound._park`)."""
HOLD_S = 5.0
"""Wait before a kept update is offered again."""
MIRROR_S = 2.0
"""Seconds between two passes of the mirror."""
RETIRING = frozenset({403})
"""The hub's answer to a status whose device and session are not the newest main session with a device of the
user's hosted orchestrator, or when the user has none (`404` - no record at the hub - retires nothing: the next record
version is reported again)."""
ATTRIBUTE = "telegram_bridge"
SENDING = "telegram_sending"
"""The attribute of the daemon's context that holds, per owner, the lock that sends one status at a time
(`_send_status`)."""
COUNTED = "telegram_counted"
"""The attribute of the daemon's context that holds, per owner, when the hub last took higher counters of this device
(`outgoing`, on the host's monotonic clock)."""
REFUSED_FETCHES = "telegram_refused_fetches"
"""The attribute of the daemon's context that holds, per owner, the record whose fetch after a refused status the cache
refused (`_fetch_newer`)."""
SENT, REFUSED, UNREACHABLE = "sent", "refused", "unreachable"
"""The outcomes of one status report to the hub (`_send_status`)."""
REPLACED, KEPT, LATER = "replaced", "kept", "later"
"""The outcomes of replacing the cached record with the hub's one of another ID (`_replaced`)."""
WEBHOOKS = "telegram_webhooks"
"""The attribute of the daemon's context that holds the owners whose bot's webhook this daemon deleted once
(`_webhook_deleted`)."""
TRANSIENT = frozenset({429})
"""Refusals of a status the hub answers for a passing reason (with every `5xx`): the poller waits its backoff, as for an
unreachable hub, and the row stays `served` (`_send_locked`); a `429` waits at least its `Retry-After`."""
MENUS = "telegram_menus"
"""The attribute of the daemon's context that holds, per owner, the record whose command menu was set
(`_command_menu`)."""
HUB_WAITS = "telegram_hub_waits"
"""The attribute of the daemon's context that holds, per owner, the end of the `Retry-After` of the hub's last passing
refusal (`_hub_waits`)."""
REFUSAL_LINES = "telegram_refusal_lines"
"""The attribute of the daemon's context that holds the `status_refused` line of each owner, written once per owner
and code, then counted (`agent_runner.logrepeat`, 2026-12-11: `device_not_assigned` every few seconds)."""


async def hosted(context: Any, conn: AsyncConnection[Any], current: LocalSession) -> bool:
    """The session is the owner's hosted orchestrator (module docstring): the owner's private organization in the
    verified log (in memory once loaded, so a session of another organization costs no profile read), then the profile
    test of `model.hosted` (`orchestrator_profile`) on the caller's connection."""
    book = book_for(context)
    await book.ensure_loaded(conn)
    if private_refusal(book, current.org_id, current.owner_id) is not None:
        return False
    return await orchestrator_profile(conn, current.id, current.parent_id)


async def targets(context: Any) -> list[str]:
    """Remember the newest local hosted orchestrator main session of every owner - also of an owner without a cached
    `telegram_bot` record, so a session that ended before the record reached this device is still remembered (the hub
    lists the profile of a running session only, `profiles.state`) and answers with the fixed "not running" text once
    the record comes - and return the owners served here: only those with a cached record (the credential refresh
    brings a new record in, `credentials.cache.refresh_owner`), so an owner without a bot gets no task and no hub
    request. A session not newer than the one remembered is not looked at (`store.serve` would keep the row)."""
    async with session(context.pool) as conn:
        known = {found.owner_id: found.session_created_at for found in await store.polls(conn)}
        seen: set[str] = set()
        for current in reversed(await records.listed(conn)):  # newest first
            owner = current.owner_id
            if current.depth != 0 or owner is None or owner in seen:
                continue
            if owner in known and current.created_at <= known[owner]:  # this one and every older one: nothing new
                seen.add(owner)
                continue
            if await hosted(context, conn, current):
                seen.add(owner)
                await store.serve(conn, owner, current.id, current.created_at)
        return [
            found.owner_id
            for found in await store.polls(conn)
            if await cache.cached(conn, found.owner_id, bot.KIND) is not None
        ]


async def candidates(context: Any, conn: AsyncConnection[Any], owner: str) -> list[str]:
    """The IDs of the owner's hosted orchestrator main sessions on this device, newest first (module docstring)."""
    found: list[str] = []
    for current in reversed(await records.listed(conn)):
        if current.depth == 0 and current.owner_id == owner and await hosted(context, conn, current):
            found.append(current.id)
    return found


def following(found: list[str], current: str) -> str:
    """The candidate after `current` (the first after the last, or when `current` is none of them); `current` without
    candidates."""
    if not found:
        return current
    return found[(found.index(current) + 1) % len(found)] if current in found else found[0]


async def _set_state(context: Any, owner: str, state: str, record: tuple[int, str] | None = None) -> None:
    async with session(context.pool) as conn:
        await store.set_state(conn, owner, state, record)


def _webhooks(context: Any) -> set[str]:
    """The owners whose bot's webhook this daemon deleted once (`WEBHOOKS`), in this daemon's memory."""
    found = getattr(context, WEBHOOKS, None)
    if not isinstance(found, set):
        found = set()
        setattr(context, WEBHOOKS, found)
    return cast(set[str], found)


async def _webhook_deleted(context: Any, owner: str, error: TelegramError, client: TelegramClient | None) -> bool:
    """A `409` that names a webhook (a webhook set for the bot elsewhere makes every `getUpdates` a conflict): delete it
    once per owner and daemon start (`deleteWebhook`, the pending updates kept) and ask again at once; True when it was
    deleted. A webhook set again afterwards stays `conflict` until the daemon starts again (ADR-706 section 6)."""
    if client is None or "webhook" not in (error.description or "").lower() or owner in _webhooks(context):
        return False
    _webhooks(context).add(owner)
    try:
        await client.delete_webhook()
    except TelegramError as failed:
        inbound.log_line(context, f"webhook_delete_failed owner={owner} kind={failed.kind}")
        return False
    inbound.log_line(context, f"webhook_deleted owner={owner}")
    return True


async def _failed(
    context: Any, owner: str, error: TelegramError, backoff: Backoff, client: TelegramClient | None = None
) -> float:
    """The wait after a failed `getMe` or `getUpdates` (module docstring)."""
    inbound.log_line(context, f"poll_failed owner={owner} kind={error.kind}")
    if error.kind == "unauthorized":
        await _set_state(context, owner, "token_revoked")
        return IDLE_S
    if error.kind == "rate_limited":
        return float(error.retry_after or 1)
    if error.kind == "conflict" and await _webhook_deleted(context, owner, error, client):
        return 0.0
    await _set_state(context, owner, "conflict" if error.kind == "conflict" else "unreachable")
    return backoff.next()


def _updates(found: list[dict[str, Any]], offset: int) -> list[dict[str, Any]]:
    """The updates of an answer from `offset` on, by `update_id` (the client checked that each has an integer one)."""
    return sorted((item for item in found if int(item["update_id"]) >= offset), key=lambda item: int(item["update_id"]))


async def _with_record(context: Any, owner: str, poll: store.Poll, found: Bot, checked: dict[str, int]) -> store.Poll:
    """The owner's poll row for the opened record: a new record version, another record (a disconnect and a new
    connection, which starts at version 1 again) or another bot is stored and checked again."""
    if (poll.record_version, poll.bot_id, poll.record_id) == (found.version, found.bot_id, found.record_id):
        return poll
    async with session(context.pool) as conn:
        await store.set_record(conn, owner, found.version, found.bot_id, found.record_id)
        current = await store.poll(conn, owner)
    checked.pop(owner, None)
    assert current is not None  # the row is never deleted
    return current


async def _checked_bot(
    context: Any, owner: str, found: Bot, client: TelegramClient, *, backoff: Backoff, checked: dict[str, int]
) -> float | None:
    """`getMe` once per record version (module docstring): the wait when it failed or named another bot - also a
    user account, whose token is no bot's (`is_bot` false) -, else None."""
    if checked.get(owner) == found.version:
        return None
    try:
        me = await client.get_me()
    except TelegramError as error:
        return await _failed(context, owner, error, backoff)
    if me.id != found.bot_id or not me.is_bot:
        inbound.log_line(context, f"bot_mismatch owner={owner}")
        await _set_state(context, owner, "mismatch")
        return IDLE_S
    async with session(context.pool) as conn:
        await store.confirm_bot(conn, owner, found.version)
    checked[owner] = found.version
    return None


def _menus(context: Any) -> dict[str, tuple[str, int]]:
    """Per owner the record (ID, version) whose command menu this daemon set (`MENUS`, `_command_menu`)."""
    found = getattr(context, MENUS, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, MENUS, found)
    return cast(dict[str, tuple[str, int]], found)


async def _command_menu(context: Any, owner: str, client: TelegramClient, found: Bot) -> None:
    """The bot's command menu (`setMyCommands`, `texts.COMMANDS`: the default and the German one; ADR-706 section 12),
    set by the device that serves the owner (after the hub took its status, `serving`) once per record version - not
    again until the next version, the next start of the owner's bridge or of the daemon. A failure is logged by its
    kind and not tried again for that version, except the bot's pause: while it holds, and after a `429`, the menu is
    not taken as set, and the first pass after the pause sets it; a `401` is `Revoked` (`poll_once`:
    `token_revoked`)."""
    menus = _menus(context)
    if menus.get(owner) == (found.record_id, found.version) or client.paused() > 0:
        return
    for language, commands in texts.COMMANDS.items():
        try:
            await client.set_my_commands(commands, language)
        except TelegramError as error:
            if error.kind == "unauthorized":
                raise Revoked from None
            inbound.log_line(context, f"commands_failed owner={owner} kind={error.kind}")
            if error.kind == "rate_limited":  # not set yet: the first pass after the bot's pause sets it
                return
    menus[owner] = (found.record_id, found.version)


async def _settle_updates(
    context: Any,
    owner: str,
    poll: store.Poll,
    found: Bot,
    client: TelegramClient,
    *,
    updates: list[dict[str, Any]],
    backoff: Backoff,
) -> float:
    """Handle the updates in order and confirm each settled one; an update that must wait stops the batch, and so does a
    link: the rest of the batch is judged at the next pass with the record that names the new account. So does a pause
    of the bot (a `429` of a fixed text, or of the mirror meanwhile): the rest waits for its end, so no fixed text is
    lost to it. An update that must wait is offered again after `HOLD_S`, or after the pause when it waits for a longer
    one (a `429` of its own fixed text), or after the wait of that voice message itself (`inbound.voice_wait`: the guest
    still transcribes it, or it is held after its hand-over); one kept for an orchestrator that cannot take it
    (`inbound._park`) after `IDLE_S`, and the updates behind it are looked at meanwhile (`_behind_kept`). The messages
    of a group (ADR-911: a text of the user and
    the messages forwarded with it, `inbound.group`) are handled as one update - the lead, with its members - and
    confirmed together; a group or a text of the user that ends the batch waits `inbound.gather_wait` first, as more
    messages of it may still come, and the batch stops there. Before every update that follows a voice message of the
    batch the hub is asked again (`serving`, with the row it took): that hand-over may have taken up to
    `guestlink.VOICE_TIMEOUT_S`, and a device that lost the owner meanwhile hands nothing more over and confirms
    nothing more - the rest stays at Telegram for the device that serves. The new offset goes to Telegram at once
    (`_acknowledge`), also by a device that has just retired at such a question: the updates it confirmed were settled
    while it served, so the device that serves now never gets them again."""
    wait, start = 0.0, poll.update_offset
    offset = start
    pause = bot.pause_of(context, owner, found.bot_id)
    after_voice = False
    index = 0
    while index < len(updates):
        update = updates[index]
        if pause.remaining() > 0:
            wait = pause.remaining()
            break
        if after_voice:
            sent: list[store.Poll] = []
            served = await serving(context, owner, backoff, sent=sent)
            if served is not None:
                wait = served
                break
            poll = sent[0]
        after_voice = after_voice or _voice(update, found)
        members = await inbound.group(context, owner, found, updates, index)
        last = index + len(members)
        gather = inbound.gather_wait(context, owner, found, updates, last)
        if gather > 0:  # the group, or a text that a forwarded message may follow, may still grow (ADR-911)
            wait = gather
            break
        outcome = await inbound.handle(context, poll, found, client, update, members=members)
        if outcome == inbound.WAIT:
            async with session(context.pool) as conn:
                row = await store.update(conn, owner, int(update["update_id"]))
            if row is not None and row.kept is not None:
                kept = Kept(updates[index:], members, row)
                wait = await _behind_kept(context, owner, poll, found, client, kept=kept, backoff=backoff)
                break
            voice = inbound.voice_wait(context, owner, poll.bot_id, int(update["update_id"]))
            wait = max(HOLD_S, pause.remaining(), voice)
            break
        offset = int(updates[last]["update_id"]) + 1
        async with session(context.pool) as conn:
            await store.confirm(conn, owner, offset)
        if outcome == inbound.LINKED:
            break
        index = last + 1
    if offset > start:  # the batch's own start: `poll` may be a row read again after a confirm (`serving`)
        await _acknowledge(context, owner, client, offset)
    return wait


@dataclass(frozen=True)
class Kept:
    """An update kept for an orchestrator that cannot take it, with what waits behind it (`_behind_kept`)."""

    updates: list[dict[str, Any]]
    """The updates of the answer from the kept one on."""
    members: Sequence[Mapping[str, Any]]
    """The other messages of the kept one's group (`inbound.group`)."""
    row: store.Update


async def _behind_kept(
    context: Any,
    owner: str,
    poll: store.Poll,
    found: Bot,
    client: TelegramClient,
    *,
    kept: Kept,
    backoff: Backoff,
) -> float:
    """The updates behind a kept one (`inbound.Behind`), and the wait of the batch that ends with it. Its
    offset stays unconfirmed, so Telegram returns them with it at every pass until it is settled. What the orchestrator
    would get is kept behind it, in order, and its chat told once; what the bridge answers itself - `/status`, `/help`,
    a `/start`, a sticker, a stranger - is settled now and skipped once the offset reaches it. Telegram returns at most
    `client.UPDATE_LIMIT` updates: the last message kept of a full answer is told that later ones get no word - with
    its own text when it ends the answer, otherwise after the walk (`inbound.tell_last`). No wait when a `/start` linked
    an account: the rest is judged with the record that names it. The bot's pause ends the walk, and after a kept voice
    message, whose hand-over can take minutes, the hub is asked first (`serving`, as in `_settle_updates`)."""
    pause = bot.pause_of(context, owner, found.bot_id)
    updates, members = kept.updates, kept.members
    full = len(updates) >= UPDATE_LIMIT
    waiting = (updates[0], members)
    reason = inbound.reason_now(context, owner)
    chats = await inbound.chats_told(context, poll, found, updates[0], kept.row.told)
    index = 1 + len(members)
    if index < len(updates) and _voice(updates[0], found):
        sent: list[store.Poll] = []
        served = await serving(context, owner, backoff, sent=sent)
        if served is not None:
            return served
        poll = sent[0]
    while index < len(updates) and pause.remaining() <= 0:
        update, members = updates[index], await inbound.group(context, owner, found, updates, index)
        last = index + len(members)
        behind = inbound.Behind(reason=reason, chats=chats, last=full and last == len(updates) - 1)
        outcome = await inbound.handle(context, poll, found, client, update, members=members, behind=behind)
        if outcome == inbound.LINKED:
            return 0.0
        if outcome == inbound.WAIT:
            waiting = (update, members)
        index = last + 1
    if full and pause.remaining() <= 0:
        await inbound.tell_last(context, poll, found, client, waiting[0], members=waiting[1])
    return max(IDLE_S, pause.remaining())


async def _acknowledge(context: Any, owner: str, client: TelegramClient, offset: int) -> None:
    """`getUpdates(offset, 0)`: Telegram forgets the settled updates now, not only at the next long poll, which a device
    that no longer serves the owner never sends (module docstring). Its answer is not handled (the next long poll gets
    the same updates again); a failure is logged, and the next `getUpdates` confirms the offset again."""
    try:
        await client.get_updates(offset, 0, limit=1)  # its answer is not read: one update at most
    except TelegramError as error:
        inbound.log_line(context, f"acknowledge_failed owner={owner} kind={error.kind}")


async def _pass(
    context: Any,
    owner: str,
    poll: store.Poll,
    found: Bot,
    client: TelegramClient,
    *,
    backoff: Backoff,
    checked: dict[str, int],
) -> float:
    """One pass with the opened record (module docstring); the seconds until the next."""
    poll = await _with_record(context, owner, poll, found, checked)
    if poll.state in store.STOPPED:
        return IDLE_S
    wait = await _checked_bot(context, owner, found, client, backoff=backoff, checked=checked)
    if wait is not None:
        return wait
    if poll.state == "unchecked":  # `getMe` named the record's bot: the token works
        await _set_state(context, owner, "ok")
    wait = await serving(context, owner, backoff)
    if wait is not None:
        return wait
    await _command_menu(context, owner, client, found)
    answer = await _long_poll(context, owner, client, poll.update_offset, backoff)
    if isinstance(answer, float):  # failed, or an update too large to read skipped: the wait
        return answer
    backoff.reset()
    async with session(context.pool) as conn:
        # Telegram answered: `ok` again after a conflict or an unreachable Telegram - never over a `token_revoked` the
        # mirror set meanwhile (a `401` of a send), nor for a newer record the poller has not checked yet
        await store.recovered(conn, owner, (found.version, found.record_id))
        current = await store.poll(conn, owner)
        assert current is not None
        if _renumbered(answer, current.update_offset):
            lowest = min(int(item["update_id"]) for item in answer)
            await store.renumbered(conn, owner, lowest)
            inbound.log_line(context, f"updates_renumbered owner={owner}")
            current = await store.poll(conn, owner)
            assert current is not None
        else:
            await store.forget_confirmed(conn, owner, poll.update_offset)
    # a non-empty answer always has updates due (one of only former IDs is a renumbering, handled above), so an answer
    # with updates never ends a pass that settled none without a wait (the next long poll would return them at once)
    updates = _updates(answer, current.update_offset)
    if updates:
        # the long poll took up to `POLL_TIMEOUT_S`: asked again before anything is handled or confirmed, so updates
        # that reached a device which no longer serves the owner stay at Telegram for the device that does
        sent: list[store.Poll] = []
        wait = await serving(context, owner, backoff, sent=sent)
        if wait is not None:
            return wait
        # handled with the row the hub just took the status of (its session: `store.serve` may have put a newer one
        # into the row since it was read above), never with the one read before it
        current = sent[0]
    return await _settle_updates(context, owner, current, found, client, updates=updates, backoff=backoff)


def _voice(update: Mapping[str, Any], found: Bot) -> bool:
    """Whether the update is a voice message of a linked account that may be handed over (`inbound.classify`'s
    `VOICE`, not too long or too large by what Telegram names), whose download and hand-over can take minutes: the hub
    is asked again before every update after it (`_settle_updates`). A voice message of anybody else, or one answered
    at once with its fixed text, takes no time, so no `serving` call follows it. A picture or a file (ADR-908) is
    downloaded and handed over the same way, so it counts as well."""
    verdict = inbound.classify(update, found)
    if verdict.file is not None:
        return media.file_too_large(verdict.file) is None
    return verdict.voice is not None and media.too_long_or_large(verdict.voice) is None


async def _long_poll(
    context: Any, owner: str, client: TelegramClient, offset: int, backoff: Backoff
) -> list[dict[str, Any]] | float:
    """The long poll's updates (at most `client.UPDATE_LIMIT`), or the wait after a failure (`_failed`) or after an
    update skipped (`_skip`). An answer over `client.MAX_BODY_BYTES` all the same (updates of long texts in escaped
    JSON, replies with the replied-to message) is asked again for one update, so the updates go on one by one; when that
    one update alone is over the cap, it is skipped by its `update_id` (read from the answer's start), so no sender can
    block the channel with updates too large to read. Without a readable `update_id` it stays `invalid` (the backoff of
    an answer of the wrong form)."""
    try:
        try:
            return await client.get_updates(offset, POLL_TIMEOUT_S)
        except AnswerTooLarge:
            inbound.log_line(context, f"updates_too_large owner={owner} limit={UPDATE_LIMIT}")
        try:
            return await client.get_updates(offset, 0, limit=1)
        except AnswerTooLarge as large:
            if large.first_update_id is None:
                raise
            skipped = large.first_update_id
    except TelegramError as error:
        return await _failed(context, owner, error, backoff, client)
    return await _skip(context, owner, client, backoff, skipped)


async def _skip(context: Any, owner: str, client: TelegramClient, backoff: Backoff, update_id: int) -> float:
    """Confirm the update `update_id`, too large to read, without handling it (`_long_poll`), once the hub still names
    this device's session (as for every confirmation, `serving`): the offset goes one above it, here and at Telegram
    (`_acknowledge`). Its sender is not told: its chat is in the part of the answer that is not read."""
    wait = await serving(context, owner, backoff)
    if wait is not None:
        return wait
    inbound.log_line(context, f"update_skipped owner={owner} update_id={update_id} reason=too_large")
    async with session(context.pool) as conn:
        await store.confirm(conn, owner, update_id + 1)
    await _acknowledge(context, owner, client, update_id + 1)
    return 0.0


def _renumbered(answer: list[dict[str, Any]], offset: int) -> bool:
    """Telegram numbered the bot's updates afresh (after a week without an update the next ID is chosen at random): a
    non-empty answer of only IDs below the stored offset - `getUpdates(offset)` returns no other update of the current
    numbering (`store.renumbered`). Telegram returns such updates for an offset more than ten above its last ID; new IDs
    within ten below the stored offset it takes as confirmed, a chance of about one in 10^8 that no device can see."""
    return bool(answer) and all(int(item["update_id"]) < offset for item in answer)


def _behind(record: Mapping[str, Any] | None, poll: store.Poll) -> bool:
    """`record` is the record the link wrote (`linked_record`) at an older version than `linked_version`."""
    if record is None or poll.linked_version is None:
        return False
    header = record["header"]
    return str(header["id"]) == poll.linked_record and int(header["version"]) < poll.linked_version


async def _behind_link(context: Any, owner: str, poll: store.Poll) -> bool:
    """The cached record is the one this device wrote with a linked account (`store.linked`) at an older version, and a
    fetch cannot bring the newer one in (the hub sends the writing device no change notice of its own write): the pass
    waits without a `getUpdates`, so a text of the new account is never judged with the record that does not name it.
    Once the cached record holds that version, or is another record (a disconnect and a new connection), or none, the
    wait ends for good (`store.unlinked`)."""
    if poll.linked_version is None:
        return False
    async with session(context.pool) as conn:
        found = await cache.cached(conn, owner, bot.KIND)
    if found is not None and not _behind(found[1], poll):  # it holds that version, or it is another record
        async with session(context.pool) as conn:
            await store.unlinked(conn, owner)
        return False
    try:  # nothing cached, or the linked record at an older version: ask the hub
        record = await cache.fetch(context, owner, bot.KIND)
    except (HubRefusal, HubTransportError, RecordRefused, CredentialUnavailable) as error:
        inbound.log_line(context, f"record_behind_link owner={owner} error={type(error).__name__}")
        return True
    if _behind(record, poll):
        return True
    async with session(context.pool) as conn:
        await store.unlinked(conn, owner)
    return False


async def poll_once(context: Any, owner: str, backoff: Backoff, checked: dict[str, int]) -> float:
    """One pass of the poller (module docstring); the seconds until the next. `checked`: the record version whose
    `getMe` passed since this daemon started, per owner. A retired owner is asked of the hub first, without opening
    the record; the pass goes on only once the hub took the status. A retired owner whose cached record is newer than
    the row's opens it instead (its status belongs to the former version; the new one is checked with `getMe` first)."""
    async with session(context.pool) as conn:
        poll = await store.poll(conn, owner)
    if poll is not None and poll.retired and (poll.record_version, poll.record_id) == await bot.cached(context, owner):
        wait = await serving(context, owner, backoff)
        if wait is not None:
            return wait
        async with session(context.pool) as conn:
            poll = await store.poll(conn, owner)
    if poll is None:
        return IDLE_S
    if await _behind_link(context, owner, poll):
        return HOLD_S
    try:
        async with bot.opened(context, owner) as (found, client):
            return await _pass(context, owner, poll, found, client, backoff=backoff, checked=checked)
    except Revoked:
        await _set_state(context, owner, "token_revoked")
        return IDLE_S
    except CredentialUnavailable as unavailable:
        if unavailable.reason != "missing":
            inbound.log_line(context, f"record_unavailable owner={owner} reason={unavailable.reason}")
        return IDLE_S


def _counted(context: Any) -> dict[str, float]:
    """Per owner the time the hub last took higher counters of this device (`COUNTED`), in this daemon's memory."""
    found = getattr(context, COUNTED, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, COUNTED, found)
    return cast(dict[str, float], found)


def outgoing(context: Any, poll: store.Poll) -> tuple[str, int, int]:
    """The `(state, refused, blocked)` a status of `poll` sends (module docstring, ADR-706 section 6): the row's
    counters, except that higher counters alone are held - the last reported ones go out instead - while the hub took
    higher counters of this device less than `COUNTER_WINDOW_S` ago. They go out at once with a new state, with lower
    counters (another bot, a reset), while the row is not `served` (a new session, record or device: the hub's row may
    hold other counters), before the row's first report and after a start of the daemon (no time known), so the hub,
    which audits every counter change (E-66), gets at most one counter-only change per window from a stranger who
    writes to the bot."""
    state, refused, blocked = poll.status
    reported_state, reported_refused, reported_blocked = poll.reported
    if reported_refused is None or reported_blocked is None:
        return poll.status
    last = _counted(context).get(poll.owner_id)
    held = (
        poll.served
        and state == reported_state
        and reported_refused <= refused
        and reported_blocked <= blocked
        and last is not None
        and context.host.clock() - last < COUNTER_WINDOW_S
    )
    return (state, reported_refused, reported_blocked) if held else poll.status


async def _send_status(
    context: Any, owner: str, *, retired: bool, force: bool = True, sent: list[store.Poll] | None = None
) -> str | None:
    """`PUT /v1/device/telegram/{owner}` with the status of the owner's row and its session, with every state the
    record it belongs to (`record_id`, `record_version`: the hub refuses a status of another record or another version
    than its own, `409 version_conflict`, so a late state of a former token never replaces the `unchecked` of a newer
    one) and with `ok` also the `bot_id` that `getMe` confirmed: `SENT` (the row is `served`), `REFUSED` (the row is no
    longer `served`; a `403` also retires the owner here with the next candidate session), `UNREACHABLE`, or None when
    no status can be sent (`_reportable`) or, without `force`, what `outgoing` sends has not changed.

    The record is the row's (`record_id`, `record_version`): `_reportable` sends only while it is the cached one, and
    `ok` only while `getMe` confirmed that version (`confirmed_version == record_version`); every other state was set
    for the row's record - `set_record` starts each new record at `unchecked`, which is never reported, and a state
    learned with another record's token is not written to the row (`store.set_state` with `record`). The counters are
    the ones `outgoing` lets go out; when the hub took other counters than the reported ones, their time is kept.

    The poller and the mirror both send statuses of one owner: they go one after the other (`_sending`), and each one
    reads the row only once it holds the owner's lock (`_reportable` inside it), so the statuses reach the hub in the
    order their rows were read - a state read before a newer one never follows it - and each answer is stored before
    the next status is read. An answer is stored only on the row it was sent for: when another path moved the row on
    while the status was out (`store.serve` took a newer session, `set_record` another record; neither takes this
    lock), an accept (`store.reported`) or a `403` (`store.retire`) changes nothing, is `REFUSED` here and keeps no
    counter time. `sent` (when given) receives the row the status was sent for (`_pass` handles the updates with it)."""
    async with _sending(context, owner):
        found = await _reportable(context, owner, retired=retired)
        if found is None:
            return None
        sync, poll = found
        if not force and poll.reported == outgoing(context, poll):
            return None
        if sent is not None:
            sent.append(poll)
        return await _send_locked(context, sync, poll)


def _refusal_lines(context: Any) -> Repeats:
    """The daemon's `status_refused` lines (`REFUSAL_LINES`): once per owner and code, then counted."""
    found = getattr(context, REFUSAL_LINES, None)
    if not isinstance(found, Repeats):
        found = Repeats(lambda text: inbound.log_line(context, text), time.monotonic)
        setattr(context, REFUSAL_LINES, found)
    return found


def _sending(context: Any, owner: str) -> asyncio.Lock:
    """The owner's lock of `_send_status` (`SENDING`), in this daemon's memory."""
    found = getattr(context, SENDING, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, SENDING, found)
    return cast(dict[str, asyncio.Lock], found).setdefault(owner, asyncio.Lock())


async def _send_locked(context: Any, sync: Any, poll: store.Poll) -> str:
    """`_send_status` under the owner's lock, with the row read there."""
    owner = poll.owner_id
    status = outgoing(context, poll)
    state, refused, blocked = status
    body: dict[str, object] = {
        "session_id": poll.session_id,
        "state": state,
        "refused": refused,
        "blocked": blocked,
        "record_id": poll.record_id,
        "record_version": poll.record_version,
    }
    if state == "ok":  # the bot `getMe` named, on which the hub claims it
        body["bot_id"] = poll.bot_id
    try:
        answer = await sync.client.request("PUT", f"/v1/device/telegram/{owner}", body)
    except HubRefusal as refusal:
        _refusal_lines(context).say(owner, f"status_refused owner={owner} code={refusal.code}")
        if refusal.status >= 500 or refusal.status in TRANSIENT:
            # a passing refusal (a server error, a rate limit) says nothing about who serves the owner: waited out with
            # the backoff like an unreachable hub, and the row stays `served`; a `Retry-After` is the least wait
            if refusal.retry_after is not None:
                _hub_waits(context)[owner] = context.host.clock() + float(refusal.retry_after)
            return UNREACHABLE
        if refusal.status in RETIRING:
            await _retire(context, poll)
            return REFUSED
        async with session(context.pool) as conn:  # the hub did not take it: the mirror stops until it takes one again
            await store.unserve(conn, owner)
        if refusal.code == "version_conflict":
            await _fetch_newer(context, poll)
        return REFUSED
    except HubTransportError as error:
        inbound.log_line(context, f"status_unreachable owner={owner} reason={error.reason}")
        return UNREACHABLE
    _refusal_lines(context).end(owner, f"status_accepted owner={owner}")
    async with session(context.pool) as conn:
        taken = await store.reported(conn, poll, status)
    if not taken:  # the row moved on meanwhile: the accept was for a session or record it no longer names
        inbound.log_line(context, f"status_stale owner={owner}")
        return REFUSED
    inbound.take_group(context, owner, answer)  # the hub's gap and wait of forwarded messages (ADR-911)
    agentinbox.take_agents(context, owner, answer)  # the owner's local agents with full access (ADR-5556)
    try:
        await agentinbox.flush(context, owner, poll.session_id)  # what waited for a hub that gave no answer
    except Exception as error:  # noqa: BLE001 - the status was taken; the waiting messages go with the next one
        inbound.log_line(context, f"inbox_failed owner={owner} error={type(error).__name__}")
    if (refused, blocked) != poll.reported[1:]:
        _counted(context)[owner] = context.host.clock()
    return SENT


async def _retire(context: Any, poll: store.Poll) -> None:
    """Retire the owner here after the hub's `403` (module docstring): the next candidate goes into the row
    (`store.retire`), and this daemon forgets the owner's voice waits and albums answered (`inbound.forget`: the
    owner's updates are not polled any more). A row that moved on meanwhile stays as it is: the `403` was for a session
    or record it no longer names."""
    owner = poll.owner_id
    async with session(context.pool) as conn:
        found = await candidates(context, conn, owner)
        retired = await store.retire(conn, poll, following(found, poll.session_id))
    if retired:
        inbound.forget(context, owner)
    else:
        inbound.log_line(context, f"status_stale owner={owner}")


def _refused_fetches(context: Any) -> dict[str, tuple[str | None, int | None]]:
    """Per owner the record (ID, version of the row) whose fetch the cache refused (`REFUSED_FETCHES`), in this
    daemon's memory."""
    found = getattr(context, REFUSED_FETCHES, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, REFUSED_FETCHES, found)
    return cast(dict[str, tuple[str | None, int | None]], found)


async def _fetch_newer(context: Any, poll: store.Poll) -> None:
    """The hub holds another version of the record than the row's (`409 version_conflict`, `record_outdated`): fetch
    it, so the next pass works with the hub's version (`_with_record` checks it with `getMe`, and its status names it).
    The hub sends the writing device no change notice of its own write, so a link write whose answer was lost (every
    attempt of `linking._send` unanswered, a cancellation or a crash after the hub stored it) would otherwise leave the
    device one version behind for good. A fetch the hub or the network let fail is logged and tried again at the next
    refused status. A lower version under another ID, which the cache's rollback guard refuses (it compares versions
    only), is another record - a disconnect and a new connection whose `404` this device missed - and replaces the
    cached one (`_replaced`); a replacement the hub or the network let fail is tried again at the next refused status
    as well. Any other record the cache refuses (`RecordRefused`: a lower version of the same record, or a record it
    cannot verify; audited once by the cache) is not tried again while the row names the same record and version, so
    a refusal that persists never audits every pass."""
    owner, row = poll.owner_id, (poll.record_id, poll.record_version)
    refused = _refused_fetches(context)
    if refused.get(owner) == row:
        return
    try:
        await cache.fetch(context, owner, bot.KIND)
    except RecordRefused as error:
        outcome = await _replaced(context, owner) if error.code == "version_conflict" else KEPT
        if outcome == REPLACED:
            refused.pop(owner, None)
            return
        if outcome == KEPT:
            refused[owner] = row
        inbound.log_line(context, f"record_fetch_failed owner={owner} error={type(error).__name__}")
    except (HubRefusal, HubTransportError, CredentialUnavailable) as error:
        inbound.log_line(context, f"record_fetch_failed owner={owner} error={type(error).__name__}")
    else:
        refused.pop(owner, None)


async def _replaced(context: Any, owner: str) -> str:
    """Whether the hub's record replaces the cached one: read once, verified as the cache verifies every record
    (`cache.verify_record`) and under another ID, it takes the cached record's place in one step (`cache.replace`), so
    the owner is never left without a cached record (and out of `targets`). The cache's rollback guard stays as it is:
    the hub can bring in any verified record after a `404` all the same, so taking one of another ID gives it nothing
    new, while a lower version of the same record stays refused.

    `REPLACED` once the hub's record is cached; `KEPT` when it cannot replace the cached one - the same record, or a
    record that does not verify; `LATER` (logged) when the step cannot be taken now - no sync runtime, nothing cached,
    a refusal of the hub or the network, or a cached row that no longer holds the record ID compared here (`replace`
    compares only that ID: another path stored another record meanwhile, for example a newer version of the hub's
    one) -, the cached record untouched, so the next refused status tries again."""
    sync = runtime(context)
    async with session(context.pool) as conn:
        found = await cache.cached(conn, owner, bot.KIND)
    if sync is None or found is None:
        reason = "no_runtime" if sync is None else "nothing_cached"
        inbound.log_line(context, f"record_replace_later owner={owner} reason={reason}")
        return LATER
    try:
        answer = await sync.client.request("GET", f"/v1/device/credentials/{owner}/{bot.KIND}")
        record = answer.get("record")
        header, _key = await cache.verify_record(context, owner, bot.KIND, record)
    except RecordRefused as error:
        inbound.log_line(context, f"record_replace_refused owner={owner} code={error.code}")
        return KEPT
    except (HubRefusal, HubTransportError, CredentialUnavailable) as error:
        inbound.log_line(context, f"record_replace_later owner={owner} error={type(error).__name__}")
        return LATER
    cached_id = str(found[1]["header"]["id"])
    if str(header["id"]) == cached_id:
        return KEPT
    if not await cache.replace(context, owner, bot.KIND, cast(dict[str, Any], record), cached_id):
        # another path moved the cached record on since it was read here (a newer version fetched on a change
        # notice, a purge): it is not rolled back; the next refused status looks again
        inbound.log_line(context, f"record_replace_later owner={owner} reason=cache_moved")
        return LATER
    inbound.log_line(context, f"record_replaced owner={owner}")
    return REPLACED


async def _reportable(context: Any, owner: str, *, retired: bool) -> tuple[Any, store.Poll] | None:
    """The sync runtime and the owner's poll row, read under the owner's lock (`_send_status`), when a status can be
    sent: enrolled, served, not `unchecked` - what
    the hub shows until a device reports and again after a new record version of the same bot written by the owner or
    a link, not after a `CK` rotation (`device-telegram-put.request.json`) -, unless `retired`, not retired, only
    while the row belongs to the cached record (its version and ID: a state of a former record is never reported for a
    newer one or for a record connected again), and `ok` only for the record version `getMe` confirmed (never for a
    record this device has not checked yet: the hub claims the bot on `ok`)."""
    sync = runtime(context)
    async with session(context.pool) as conn:
        poll = await store.poll(conn, owner)
    if sync is None or poll is None or (poll.retired and not retired) or poll.state == "unchecked":
        return None
    if (poll.record_version, poll.record_id) != await bot.cached(context, owner):
        return None  # the state belongs to another record (or version) than the cached one: the next pass checks it
    if poll.state == "ok" and poll.confirmed_version != poll.record_version:
        return None
    return sync, poll


async def report(context: Any, owner: str, *, force: bool = False) -> bool:
    """Tell the hub the status when what `outgoing` sends changed (or `force`, after a start); module docstring. False
    only when the hub could not be reached (the report is due again)."""
    return await _send_status(context, owner, retired=False, force=force) != UNREACHABLE


async def serving(context: Any, owner: str, backoff: Backoff, *, sent: list[store.Poll] | None = None) -> float | None:
    """Whether this device serves the owner with the row's session, asked of the hub right before a poll and every
    `IDLE_S` for a retired owner (module docstring): None when the hub took the status, so this device runs the newest
    main session with a device of the user's hosted orchestrator; else the wait - `IDLE_S` when the hub means
    another session or none
    (`403`, retired here with the next candidate), the hub has no record (`404`) or refuses the status, or no
    status can be sent, the backoff when the hub could not be reached or refused it for a passing reason (`5xx`,
    `429`: at least its `Retry-After`). `sent` (when given) receives the row the status
    was sent for (`_send_status`)."""
    outcome = await _send_status(context, owner, retired=True, sent=sent)
    if outcome == SENT:
        return None
    if outcome != UNREACHABLE:
        return IDLE_S
    # a hub that asked for a wait (`Retry-After` of a `429`) is not asked again before it ran out; a wait stored by an
    # earlier `report` that already ran out is dropped, only its rest counts
    until = _hub_waits(context).pop(owner, None)
    rest = 0.0 if until is None else max(0.0, until - context.host.clock())
    return max(backoff.next(), rest)


def _hub_waits(context: Any) -> dict[str, float]:
    """Per owner the end of the `Retry-After` of the hub's last passing refusal of a status (`HUB_WAITS`), on the
    host's monotonic clock in this daemon's memory; `serving` takes it once, with only the rest that has not passed."""
    found = getattr(context, HUB_WAITS, None)
    if not isinstance(found, dict):
        found = {}
        setattr(context, HUB_WAITS, found)
    return cast(dict[str, float], found)


class Bridge:
    """The owners' tasks of this daemon (module docstring)."""

    def __init__(self, context: Any) -> None:
        self.context = context
        self.tasks: dict[str, list[asyncio.Task[None]]] = {}
        self.checked: dict[str, int] = {}
        self.reported: set[str] = set()
        self.aligning = asyncio.Lock()
        self.aligned = False
        """The first `align` of this daemon ran: it took `served` from every row (`store.unserve_all`)."""

    async def align(self) -> None:
        """Start the tasks of the owners served here, stop those of the others (the reconcile step and the bridge's
        own tick both call it; one at a time). Once the daemon stops (`context.stopping`), nothing starts: a reconcile
        run after `run` stopped every owner's tasks starts none again. The first one of a daemon takes `served` from
        every row: the hub took those statuses before the daemon stopped and may name another device's session since,
        so the mirror sends nothing until the hub took a status of this daemon (`serving`)."""
        async with self.aligning:
            stopping: asyncio.Event | None = getattr(self.context, "stopping", None)
            if stopping is not None and stopping.is_set():
                return
            if not self.aligned:
                async with session(self.context.pool) as conn:
                    await store.unserve_all(conn)
                self.aligned = True
            wanted = set(await targets(self.context))
            for owner in sorted(set(self.tasks) - wanted):
                await self.stop(owner)
            for owner in sorted(wanted - set(self.tasks)):
                self.tasks[owner] = [
                    asyncio.create_task(self.loop(owner, self.poll_pass), name=f"telegram-poll-{owner}"),
                    asyncio.create_task(self.loop(owner, self.mirror_pass), name=f"telegram-mirror-{owner}"),
                ]

    async def stop(self, owner: str) -> None:
        """End the owner's tasks and forget what this daemon learned for the owner: a later start checks the token with
        `getMe` again, sends the status once at its first pass (`report` with `force`), holds no higher counters for
        a window of the former service (`_counted`, as after a start of the daemon) and tries a refused fetch once more
        (`_refused_fetches`), and drops the owner's voice waits (also an owed text) and the albums answered
        (`inbound.forget`: its updates are not polled any more). The row is no longer `served`: the mirror of a later
        start sends nothing before the hub took a status again."""
        found = self.tasks.pop(owner, [])
        for task in found:
            task.cancel()
        await asyncio.gather(*found, return_exceptions=True)
        with contextlib.suppress(Exception):  # a store that fails here leaves it to the first `align` of the next start
            async with session(self.context.pool) as conn:
                await store.unserve(conn, owner)
        self.checked.pop(owner, None)
        self.reported.discard(owner)
        _counted(self.context).pop(owner, None)
        _refused_fetches(self.context).pop(owner, None)
        _menus(self.context).pop(owner, None)
        inbound.forget(self.context, owner)

    async def poll_pass(self, owner: str, backoff: Backoff) -> float:
        return await poll_once(self.context, owner, backoff, self.checked)

    async def mirror_pass(self, owner: str, backoff: Backoff) -> float:
        """One pass of the mirror; a pass that ran through resets the backoff, so a later failure waits from its start
        again (the poller resets it after each `getUpdates` that Telegram answered). A revoked token is `token_revoked`
        only while the row still belongs to the record the mirror opened: the poller may have taken a newer record in
        the meantime, whose state is `unchecked` until its own `getMe`."""
        try:
            delay = await mirror.mirror_once(self.context, owner, IDLE_S, MIRROR_S)
        except Revoked as revoked:
            await _set_state(self.context, owner, "token_revoked", revoked.record)
            return IDLE_S
        except CredentialUnavailable:
            return IDLE_S
        backoff.reset()
        return delay

    async def loop(self, owner: str, step: Callable[[str, Backoff], Awaitable[float]]) -> None:
        """Run one pass after the other; a failing pass is logged and waits the backoff (one owner never ends the
        bridge). The status goes to the hub after every pass."""
        backoff = Backoff()
        while True:
            try:
                delay = await step(owner, backoff)
            except Exception as exc:
                inbound.log_line(self.context, f"pass_failed owner={owner} error={type(exc).__name__}")
                delay = backoff.next()
            with contextlib.suppress(Exception):
                if await report(self.context, owner, force=owner not in self.reported):
                    self.reported.add(owner)
            if delay > 0:
                await self.context.host.sleep(delay)

    async def tick(self) -> None:
        """One tick of the daemon task: align the owners, then drop the mirror's old rows (once per tick, not per owner
        and pass)."""
        await self.align()
        async with session(self.context.pool) as conn:
            await store.prune_out(conn)
            await store.prune_questions(conn)

    async def run(self) -> None:
        """Align the owners every `TICK_S` until the daemon stops, then stop every owner's tasks - under the lock of
        `align`, so an alignment that runs meanwhile (the reconcile step) has ended first and none starts after it."""
        stopping: asyncio.Event = self.context.stopping
        try:
            while not stopping.is_set():
                try:
                    await self.tick()
                except Exception as exc:
                    inbound.log_line(self.context, f"align_failed error={type(exc).__name__}")
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stopping.wait(), timeout=TICK_S)
        finally:
            async with self.aligning:
                for owner in sorted(self.tasks):
                    await self.stop(owner)


def bridge_for(context: Any) -> Bridge:
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, Bridge):
        return found
    built = Bridge(context)
    setattr(context, ATTRIBUTE, built)
    return built
