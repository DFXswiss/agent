"""The Telegram bridge of the hosted orchestrator on this device (I11; 05-runner.md section 17.8; aligned by the
reconcile step `telegram` and every `TICK_S` by the daemon task `telegram`, which stops it with the daemon).

**Which owners** (`targets`): an owner is served on the device that runs the owner's hosted orchestrator's newest main
session - a local main session (`depth` 0) whose effective rights profile is the built-in `orchestrator` (no operation
type) in the private organization of its owner in the verified log (`orgs.book.private_refusal`), the test of
`model.hosted`. The session is remembered in `runner.telegram_poll` and stays served after it ended (so the fixed "not
running" text can answer) until a newer one replaces it; when the hub refuses this device's status with `403` (another
device runs the owner's newest hosted orchestrator session, I5) the owner is `retired` here until a newer session or a
new record version comes. An owner without a `telegram_bot` record is not polled (the unconfigured default).

**Per owner** two asyncio tasks run, never a blocking call on the event loop:

- the **poller** (`poll_once`): the record for one pass (`telegram.bot.opened`: the body only inside it); a new record
  version starts at `unchecked`; `getMe` first (after every start and every new record): another `id` than the record's
  `bot_id` is `mismatch` and nothing is polled; then one long poll `getUpdates(offset, POLL_TIMEOUT_S)`. Every update is
  handled in order (`telegram.inbound.handle`) and its offset confirmed (`telegram_poll.update_offset`, the next
  `getUpdates` confirms it at Telegram) only after it is settled; an update that must wait stops the batch. Telegram's
  answers: `401` -> `token_revoked` (no polling, no sending until the record changes), `409` -> `conflict` (another
  poller of the same bot) with `sync.backoff.Backoff`, `429` -> wait `retry_after`, anything else -> `unreachable` with
  the backoff.
- the **mirror** (`telegram.mirror.mirror_once`).

**Status** (I5, `report`): `{state, refused, blocked}` goes to the hub (`PUT /v1/device/telegram/{owner}`) when it
changed since the last report and once after every start of the daemon - never while `unchecked`, the hub's own state
until a device reports; metadata only, never a token or a text.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from typing import Any

from psycopg import AsyncConnection

from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.model.hosted import ORCHESTRATOR
from agent_runner.orgs.book import book_for, private_refusal
from agent_runner.orgs.db import session
from agent_runner.profiles import state as profiles
from agent_runner.sessions import records
from agent_runner.sessions.records import LocalSession
from agent_runner.sync.backoff import Backoff
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime
from agent_runner.telegram import bot, inbound, mirror, store
from agent_runner.telegram.bot import Bot, Revoked
from agent_runner.telegram.client import TelegramClient, TelegramError

POLL_TIMEOUT_S = 25
"""Seconds Telegram holds one `getUpdates` open."""
TICK_S = 5.0
"""Seconds between two looks of the daemon task at which owners this device serves (every reconcile run looks too)."""
IDLE_S = 30.0
"""Wait of an owner with nothing to do: no record, `token_revoked`, `mismatch`, retired."""
HOLD_S = 5.0
"""Wait before a kept update is offered again."""
MIRROR_S = 2.0
"""Seconds between two passes of the mirror."""
RETIRING = frozenset({403})
"""The hub's answer to the status of a device that does not run the owner's newest hosted orchestrator session
(`404` - no record at the hub - retires nothing: the next record version is reported again)."""
ATTRIBUTE = "telegram_bridge"


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.telegram {text}\n")
    context.log.flush()


async def hosted(context: Any, conn: AsyncConnection[Any], current: LocalSession) -> bool:
    """The session is the owner's hosted orchestrator (module docstring)."""
    profile = await profiles.effective(conn, current.id, current.parent_id)
    if profile is None or profile.name != ORCHESTRATOR or profile.operations:
        return False
    book = book_for(context)
    await book.ensure_loaded(conn)
    return private_refusal(book, current.org_id, current.owner_id) is None


async def targets(context: Any) -> list[str]:
    """Remember the newest hosted orchestrator's main session of every owner and return the owners served here."""
    async with session(context.pool) as conn:
        seen: set[str] = set()
        for current in reversed(await records.listed(conn)):  # newest first
            owner = current.owner_id
            if current.depth != 0 or owner is None or owner in seen:
                continue
            if await hosted(context, conn, current):
                seen.add(owner)
                await store.serve(conn, owner, current.id, current.created_at)
        return [found.owner_id for found in await store.polls(conn)]


async def _set_state(context: Any, owner: str, state: str) -> None:
    async with session(context.pool) as conn:
        await store.set_state(conn, owner, state)


async def _failed(context: Any, owner: str, error: TelegramError, backoff: Backoff) -> float:
    """The wait after a failed `getMe` or `getUpdates` (module docstring)."""
    _line(context, f"poll_failed owner={owner} kind={error.kind}")
    if error.kind == "unauthorized":
        await _set_state(context, owner, "token_revoked")
        return IDLE_S
    if error.kind == "rate_limited":
        return float(error.retry_after or 1)
    await _set_state(context, owner, "conflict" if error.kind == "conflict" else "unreachable")
    return backoff.next()


def _updates(found: list[dict[str, Any]], offset: int) -> list[dict[str, Any]]:
    """The updates of an answer from `offset` on, by `update_id` (the client checked that each has an integer one)."""
    return sorted((item for item in found if int(item["update_id"]) >= offset), key=lambda item: int(item["update_id"]))


async def _with_record(context: Any, owner: str, poll: store.Poll, found: Bot, checked: dict[str, int]) -> store.Poll:
    """The owner's poll row for the opened record: a new record version or bot is stored and checked again."""
    if poll.record_version == found.version and poll.bot_id == found.bot_id:
        return poll
    async with session(context.pool) as conn:
        await store.set_record(conn, owner, found.version, found.bot_id)
        current = await store.poll(conn, owner)
    checked.pop(owner, None)
    assert current is not None  # the row is never deleted
    return current


async def _checked_bot(
    context: Any, owner: str, found: Bot, client: TelegramClient, *, backoff: Backoff, checked: dict[str, int]
) -> float | None:
    """`getMe` once per record version (module docstring): the wait when it failed or named another bot, else None."""
    if checked.get(owner) == found.version:
        return None
    try:
        me = await client.get_me()
    except TelegramError as error:
        return await _failed(context, owner, error, backoff)
    if me.id != found.bot_id:
        _line(context, f"bot_mismatch owner={owner}")
        await _set_state(context, owner, "mismatch")
        return IDLE_S
    checked[owner] = found.version
    return None


async def _settle_updates(
    context: Any, owner: str, poll: store.Poll, found: Bot, client: TelegramClient, *, answer: list[dict[str, Any]]
) -> float:
    """Handle the updates in order and confirm each settled one; an update that must wait stops the batch."""
    for update in _updates(answer, poll.update_offset):
        if not await inbound.handle(context, poll, found, client, update):
            return HOLD_S
        async with session(context.pool) as conn:
            await store.confirm(conn, owner, int(update["update_id"]) + 1)
    return 0.0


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
    if poll.retired or poll.state in store.STOPPED:
        return IDLE_S
    wait = await _checked_bot(context, owner, found, client, backoff=backoff, checked=checked)
    if wait is not None:
        return wait
    try:
        answer = await client.get_updates(poll.update_offset, POLL_TIMEOUT_S)
    except TelegramError as error:
        return await _failed(context, owner, error, backoff)
    backoff.reset()
    async with session(context.pool) as conn:
        if poll.state != "ok":
            await store.set_state(conn, owner, "ok")
        await store.forget_confirmed(conn, owner, poll.update_offset)
        current = await store.poll(conn, owner)
    assert current is not None
    return await _settle_updates(context, owner, current, found, client, answer=answer)


async def poll_once(context: Any, owner: str, backoff: Backoff, checked: dict[str, int]) -> float:
    """One pass of the poller (module docstring); the seconds until the next. `checked`: the record version whose
    `getMe` passed since this daemon started, per owner."""
    async with session(context.pool) as conn:
        poll = await store.poll(conn, owner)
    if poll is None:
        return IDLE_S
    try:
        async with bot.opened(context, owner) as (found, client):
            return await _pass(context, owner, poll, found, client, backoff=backoff, checked=checked)
    except Revoked:
        await _set_state(context, owner, "token_revoked")
        return IDLE_S
    except CredentialUnavailable as unavailable:
        if unavailable.reason != "missing":
            _line(context, f"record_unavailable owner={owner} reason={unavailable.reason}")
        return IDLE_S


async def report(context: Any, owner: str, *, force: bool = False) -> bool:
    """Tell the hub the status when it changed (or `force`, after a start); module docstring. False only when the hub
    could not be reached (the report is due again)."""
    sync = runtime(context)
    async with session(context.pool) as conn:
        poll = await store.poll(conn, owner)
    if sync is None or poll is None or poll.retired or poll.state == "unchecked":
        return True  # `unchecked` is what the hub shows until a device reports (`device-telegram-put.request.json`)
    if not force and poll.reported == poll.status:
        return True
    state, refused, blocked = poll.status
    try:
        await sync.client.request(
            "PUT", f"/v1/device/telegram/{owner}", {"state": state, "refused": refused, "blocked": blocked}
        )
    except HubRefusal as refusal:
        _line(context, f"status_refused owner={owner} code={refusal.code}")
        if refusal.status in RETIRING:
            async with session(context.pool) as conn:
                await store.retire(conn, owner)
        return True
    except HubTransportError as error:
        _line(context, f"status_unreachable owner={owner} reason={error.reason}")
        return False
    async with session(context.pool) as conn:
        await store.reported(conn, owner, poll.status)
    return True


class Bridge:
    """The owners' tasks of this daemon (module docstring)."""

    def __init__(self, context: Any) -> None:
        self.context = context
        self.tasks: dict[str, list[asyncio.Task[None]]] = {}
        self.checked: dict[str, int] = {}
        self.reported: set[str] = set()
        self.aligning = asyncio.Lock()

    async def align(self) -> None:
        """Start the tasks of the owners served here, stop those of the others (the reconcile step and the bridge's
        own tick both call it; one at a time)."""
        async with self.aligning:
            wanted = set(await targets(self.context))
            for owner in sorted(set(self.tasks) - wanted):
                await self.stop(owner)
            for owner in sorted(wanted - set(self.tasks)):
                self.tasks[owner] = [
                    asyncio.create_task(self.loop(owner, self.poll_pass), name=f"telegram-poll-{owner}"),
                    asyncio.create_task(self.loop(owner, self.mirror_pass), name=f"telegram-mirror-{owner}"),
                ]

    async def stop(self, owner: str) -> None:
        found = self.tasks.pop(owner, [])
        for task in found:
            task.cancel()
        await asyncio.gather(*found, return_exceptions=True)

    async def poll_pass(self, owner: str, backoff: Backoff) -> float:
        return await poll_once(self.context, owner, backoff, self.checked)

    async def mirror_pass(self, owner: str, _backoff: Backoff) -> float:
        try:
            return await mirror.mirror_once(self.context, owner, IDLE_S, MIRROR_S)
        except Revoked:
            await _set_state(self.context, owner, "token_revoked")
            return IDLE_S
        except CredentialUnavailable:
            return IDLE_S

    async def loop(self, owner: str, step: Callable[[str, Backoff], Awaitable[float]]) -> None:
        """Run one pass after the other; a failing pass is logged and waits the backoff (one owner never ends the
        bridge). The status goes to the hub after every pass."""
        backoff = Backoff()
        while True:
            try:
                delay = await step(owner, backoff)
            except Exception as exc:
                _line(self.context, f"pass_failed owner={owner} error={type(exc).__name__}")
                delay = backoff.next()
            with contextlib.suppress(Exception):
                if await report(self.context, owner, force=owner not in self.reported):
                    self.reported.add(owner)
            if delay > 0:
                await self.context.host.sleep(delay)

    async def run(self) -> None:
        """Align the owners every `TICK_S` until the daemon stops, then stop every owner's tasks."""
        stopping: asyncio.Event = self.context.stopping
        try:
            while not stopping.is_set():
                try:
                    await self.align()
                except Exception as exc:
                    _line(self.context, f"align_failed error={type(exc).__name__}")
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stopping.wait(), timeout=TICK_S)
        finally:
            for owner in sorted(self.tasks):
                await self.stop(owner)


def bridge_for(context: Any) -> Bridge:
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, Bridge):
        return found
    built = Bridge(context)
    setattr(context, ATTRIBUTE, built)
    return built
