"""The device request `telegram.link` (ADR-706 section 3): a Telegram account is linked to the owner's bot by
`/start <code>`.

The browser addresses the request to the device of the owner's hosted orchestrator's newest main session with a device;
its sealed body is `{code_hash}` with `code_hash = b64u(SHA-256("telegram-link\\0" || code))` and `code` 8
characters of the Crockford alphabet (the agent-pairing helpers of the runner's crypto copy, `crypto.agent.parse_code`). The device never
learns the code itself.

The deviation from E-62 / ADR-538 named in ADR-706 (open owner decision): the runner device that serves the hosted
orchestrator holds the bot token in plaintext, writes new versions of the `telegram_bot` record and handles the
Telegram chat texts in plaintext; ADR-538 already places the bridge, its token and `telegram.link` at the central
executor (Summary, §1, §4), only their package step (a §2 row and an entry in P4) waits for the owner's decision, and
the deviation ends at the latest with P6, whose strip removes the credential cache the bridge reads the record through;
the chat texts it handles are session content under ADR-538 §4a / P7
(D-538-3). ADR-835 widens it: the same device downloads a linked account's voice messages with the token (`getFile`
and the download) and carries the audio in memory, for the one hand-over only, to the orchestrator's guest, which
transcribes it offline; the transcript becomes the prompt.

- `handle(flow)` (`telegram/requests.py:HANDLERS`) holds the request open for the owner (one per owner: a newer request
  replaces the running one, `requests.service`) until it is answered, ends or expires (10 minutes,
  `requests.service.EXPIRY_BY_KIND`: the flow's own timeout answers `timeout`). An owner without a `telegram_bot`
  record (none cached and the hub answers `404`, `_record_missing`) gets `failed` `credential_missing` at once. The
  follow-up `{"cancel": true}` (the user closed the flow) ends the request early: the code is dropped and the request
  answered `failed` `timeout`, the closest code of the closed failure list (`_follow_ups`); any other follow-up body is
  ignored.
- `on_start(context, owner, text, user_id, chat_id, username=...)` (the poller, for a `/start` of a private chat from a
  person): only `/start` or `/start@<the bot's username>` is a link attempt (`start_argument`; a command addressed to
  another bot is none and never a miss); the code is parsed and its hash compared in constant time with the open
  request's. A match writes the record's next
  version with `{user_id, chat_id, linked_at}` added (`add_account`) and answers the request `done`; then the request is
  gone, so a second `/start` with the same code links nothing. A wrong code counts a miss of its sender (the Telegram
  user ID): the sender's fifth miss bars that sender from this request (`barred`, nothing compared any more), never
  the request itself, so a stranger who writes to the bot cannot end the owner's link; the request ends by a match or
  its expiry. A request counts the misses of at most `MAX_SENDERS` senders; any further sender is `barred` at once -
  except the owner's own linked accounts (`linked`, at most `forms.MAX_ACCOUNTS`), so strangers who fill the count
  never bar them (their own fifth miss still does).
  Without an open request (none, expired, answered) nothing is linked. Any end of the write without a link - also an
  error nobody expected or a cancellation, which is raised again after the answer - answers the request `failed`
  (`upstream_error`), so the request taken for the write never stays open without an answer.

`add_account` writes as the device answering the request (`PUT /v1/device/credentials/{owner}/telegram_bot`): the
current record is read and verified (`credentials.cache.fetch`), the account is added to its body (a known `user_id`
gets the new chat; at most `MAX_ACCOUNTS`; `bot_id`, token and every other field unchanged), sealed under the
newest `CK` epoch at version + 1 with `expected_version` (`{record, expected_version, request_id, bot_id}`: the opened
body's `bot_id`, which the hub requires equal to the stored one of `hub.telegram_bot_use`, 03-api.md section 6.1). A
`version_conflict` reads the record again and adds the account to the new body (never a body of an older version); a
write lost in transport is sent again with the same bytes. `credentials.cache.put` is not used: it seals one body for
every attempt, and after a conflict that body would drop a change another writer (the browser removing an account)
made in between.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
from dataclasses import dataclass, field
from typing import Any, cast

from agent_runner.credentials import cache
from agent_runner.credentials.cache import CredentialUnavailable, RecordRefused
from agent_runner.crypto import credential as credential_format
from agent_runner.crypto.agent import parse_code
from agent_runner.crypto.encoding import body_json, is_b64u
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.wraps import CRED
from agent_runner.orgs.db import session
from agent_runner.orgs.keys import load_scope_key
from agent_runner.requests.service import RESPOND_DELAYS, Flow, FollowUp, RequestClosed
from agent_runner.sessions.records import time_text
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime
from agent_runner.telegram import bot, store
from agent_runner.telegram.forms import LINK_KIND, MAX_ACCOUNTS, code_hash

KIND = LINK_KIND
COMMAND = "/start"
CODE_LENGTH = 8
MAX_MISSES = 5
MAX_SENDERS = 1000
"""Senders with a miss one request counts; a further sender counts as barred (the request's memory stays bounded)."""
HASH_LENGTH = 43
"""Characters of the b64u text of a SHA-256 digest."""
ATTRIBUTE = "telegram_links"
LINKED, MISSED, BARRED, FAILED, NO_REQUEST = "linked", "missed", "barred", "failed", "no_request"
IGNORED = "ignored"


class LinkFailed(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass
class Link:
    flow: Flow
    code_hash: str
    misses: dict[int, int] = field(default_factory=dict)
    """Wrong codes per sender (Telegram user ID); a sender with `MAX_MISSES` is barred from this request."""
    taken: bool = False
    """A `/start` matched: no second link (set before the record is written)."""
    ended: asyncio.Event = field(default_factory=asyncio.Event)
    """The request was answered: its handler returns."""


def links(context: Any) -> dict[str, Link]:
    """The open link requests of this daemon by owner."""
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, dict):
        return found
    created: dict[str, Link] = {}
    setattr(context, ATTRIBUTE, created)
    return created


async def handle(flow: Flow) -> None:
    """The handler of `telegram.link` (module docstring): it waits for the end of the link or a follow-up
    (`_follow_ups`)."""
    hashed = flow.body.get("code_hash")
    if not isinstance(hashed, str) or len(hashed) != HASH_LENGTH or not is_b64u(hashed):
        # a body of another form: `upstream_error`, as `credential.check` and `vnc.open` answer one (the closed list of
        # `requests/objects.json#/$defs/failure_code` has no `request_invalid`)
        await flow.respond({"step": "failed", "code": "upstream_error"}, final=True)
        return
    registry = links(flow.context)
    link = Link(flow=flow, code_hash=hashed)
    registry[flow.user] = link
    try:
        if await _record_missing(flow.context, flow.user) and not link.taken:
            await _answer(link, {"step": "failed", "code": "credential_missing"})
        await _follow_ups(link, registry)
    finally:
        if registry.get(flow.user) is link:
            del registry[flow.user]


def is_cancel(body: object) -> bool:
    """The one follow-up of `telegram.link` (`contracts/requests/telegram.link.request.json`), the user closed the
    flow: exactly `{"cancel": true}` - the boolean, never `1` (which Python's `==` takes for `True`)."""
    return isinstance(body, dict) and list(body) == ["cancel"] and body["cancel"] is True


async def _follow_ups(link: Link, registry: dict[str, Link]) -> None:
    """Wait until the request is answered (`Link.ended`), taking its follow-ups meanwhile. A follow-up whose body is
    exactly `{"cancel": true}` ends the request: the link is dropped first, so a later `/start` with its code links
    nothing, then the root is answered `failed` `timeout` - the code expires early, and the closed list of
    `requests/objects.json#/$defs/failure_code` has no closer fitting code (ADR-706 section 3). A cancel while a
    matching `/start` writes the record (`Link.taken`) changes nothing: that write answers the request. Any other
    follow-up body is ignored (logged). After the request's time no follow-up is awaited: the flow's own timeout
    answers it."""
    flow = link.flow
    ended = asyncio.ensure_future(link.ended.wait())
    waiting: asyncio.Future[FollowUp | None] | None = None
    try:
        while not link.ended.is_set():
            waiting = asyncio.ensure_future(flow.wait_follow_up(flow.remaining()))
            done, _pending = await asyncio.wait({ended, waiting}, return_when=asyncio.FIRST_COMPLETED)
            if waiting not in done or link.ended.is_set():
                return  # answered (a link, `credential_missing`): the waiting is cancelled below
            follow = waiting.result()
            if follow is None:
                await ended  # the request's time is up: the flow's own timeout answers it
                return
            if not is_cancel(follow.request.body) or link.taken:
                reason = "taken" if link.taken else "body"
                flow.context.log.write(f"runner.telegram link_follow_up_ignored owner={flow.user} reason={reason}\n")
                flow.context.log.flush()
                continue
            if registry.get(flow.user) is link:
                del registry[flow.user]
            link.taken = True
            await _answer(link, {"step": "failed", "code": "timeout"})
            flow.context.log.write(f"runner.telegram link_cancelled owner={flow.user}\n")
            flow.context.log.flush()
    finally:
        # never awaited here: a cancellation of the handler itself stays one
        ended.cancel()
        if waiting is not None:
            waiting.cancel()


async def _record_missing(context: Any, owner: str) -> bool:
    """The owner has no `telegram_bot` record: none is cached (`bot.version`) and the hub answers `404` for it
    (`cache.fetch`, the cache's own lookup). An unreachable hub, another refusal or a record that does not verify
    proves no absence: the request stays open and a link attempt reads the record again."""
    if await bot.version(context, owner) is not None:
        return False
    try:
        return await cache.fetch(context, owner, bot.KIND) is None
    except (HubRefusal, HubTransportError, RecordRefused, CredentialUnavailable):
        return False


def start_argument(text: str, username: str | None) -> str | None:
    """The argument of a `/start` addressed to this bot (empty without one): `/start` or `/start@<username>`, the bot's
    username compared without case as Telegram does. None for any other text - also a `/start@` of another bot, or of
    any bot while the record names no username: no link attempt, never a miss."""
    parts = text.split(maxsplit=1)
    command, at, addressee = (parts[0] if parts else "").partition("@")
    if command != COMMAND or (at and (username is None or addressee.casefold() != username.casefold())):
        return None
    return parts[1].strip() if len(parts) == 2 else ""


def _code(argument: str) -> str | None:
    """The canonical code of the argument of `/start`, None for anything else."""
    try:
        return parse_code(argument, CODE_LENGTH)
    except CryptoError:
        return None


async def _answer(link: Link, body: dict[str, object]) -> bool:
    """Answer the request (final) and end its handler; False when the hub no longer takes the answer."""
    try:
        await link.flow.respond(body, final=True)
        return True
    except RequestClosed:
        return False
    finally:
        link.ended.set()


async def on_start(
    context: Any,
    owner: str,
    text: str,
    user_id: int,
    chat_id: int,
    *,
    username: str | None = None,
    bot_id: int | None = None,
    linked: bool = False,
) -> str:
    """Match a `/start` against the owner's open request (module docstring): `linked`, `missed`, `barred` (the sender
    has `MAX_MISSES` wrong codes, or `MAX_SENDERS` other senders are counted and it is none of the owner's linked
    accounts - `linked`), `failed` (the record could not be written), `no_request`, or `ignored` for a text that is no
    `/start` addressed to the bot named `username` (`start_argument`; never a miss). `bot_id`: the bot that received
    the `/start`; the account is added only to a record of that bot (`add_account`)."""
    argument = start_argument(text, username)
    if argument is None:
        return IGNORED
    link = links(context).get(owner)
    if link is None or link.taken:
        return NO_REQUEST
    misses = link.misses.get(user_id, 0)
    crowded = not linked and user_id not in link.misses and len(link.misses) >= MAX_SENDERS
    if misses >= MAX_MISSES or crowded:
        return BARRED
    code = _code(argument)
    if code is None or not hmac.compare_digest(code_hash(code), link.code_hash):
        link.misses[user_id] = misses + 1
        return MISSED
    link.taken = True
    try:
        await add_account(context, link.flow, user_id, chat_id, bot_id=bot_id)
    except (Exception, asyncio.CancelledError) as exc:  # any end of the write, also a cancellation: answered failed
        # (never `KeyboardInterrupt` or `SystemExit`, which end the process without an answer to the hub)
        code = exc.code if isinstance(exc, LinkFailed) else type(exc).__name__
        context.log.write(f"runner.telegram link_failed owner={owner} code={code}\n")
        context.log.flush()
        await _answer(link, {"step": "failed", "code": "upstream_error"})
        if not isinstance(exc, Exception):
            raise  # a cancellation stays one once the request is answered
        return FAILED
    await _answer(link, {"step": "done"})
    return LINKED


def with_account(body: dict[str, Any], accounts: tuple[bot.Account, ...], account: bot.Account) -> dict[str, Any]:
    """The body with `account` added (a known user gets the new chat); `LinkFailed("quota_exceeded")` beyond
    `MAX_ACCOUNTS`."""
    kept = [found for found in accounts if found.user_id != account.user_id]
    if len(kept) >= MAX_ACCOUNTS:
        raise LinkFailed("quota_exceeded")
    listed = [{"user_id": a.user_id, "chat_id": a.chat_id, "linked_at": a.linked_at} for a in (*kept, account)]
    return {**body, "accounts": listed}


async def _send(context: Any, flow: Flow, target: str, body: dict[str, object]) -> dict[str, Any]:
    """The write, sent again with the same bytes after each of `RESPOND_DELAYS` while the hub is unreachable."""
    sync = runtime(context)
    assert sync is not None  # add_account
    attempt = 0
    while True:
        try:
            return cast(dict[str, Any], await sync.client.request("PUT", target, body))
        except HubTransportError:
            if attempt == len(RESPOND_DELAYS):
                raise LinkFailed("hub_unreachable") from None
            await flow.sleep(RESPOND_DELAYS[attempt])
            attempt += 1


async def _prepared(
    context: Any, owner: str, account: bot.Account, expected: int | None
) -> tuple[int, str, bytes, int]:
    """`(version, record ID, plaintext of the next body, bot_id)` of the owner's current record; the `bot_id` of the
    opened body, which the hub requires unchanged with the write (`require_stored`). A record of another bot than
    `expected` (the bot that received the `/start`; the owner stored a new bot meanwhile) is
    `LinkFailed("bot_changed")`: that bot never saw the account. ID, version and body come from the one record that
    opened (`cache.opened_header`): a record connected again between the fetch and the opening (another ID) is never
    paired with the fetched one's ID."""
    try:
        record = await cache.fetch(context, owner, bot.KIND)
    except HubRefusal as refusal:
        raise LinkFailed(refusal.code) from None
    except HubTransportError:
        raise LinkFailed("hub_unreachable") from None
    except RecordRefused as refused:
        raise LinkFailed(refused.code) from None
    if record is None:
        raise LinkFailed("not_found")
    try:
        async with cache.opened_header(context, owner, bot.KIND) as (header, body):
            version, record_id = int(header["version"]), str(header["id"])
            _token, bot_id, accounts = bot.checked(body)
            if expected is not None and bot_id != expected:
                raise LinkFailed("bot_changed")
            changed = with_account(body, accounts, account)
            plaintext = body_json(changed)
            changed.clear()
    except CredentialUnavailable as unavailable:
        raise LinkFailed(unavailable.reason) from None
    return version, record_id, plaintext, bot_id


async def add_account(context: Any, flow: Flow, user_id: int, chat_id: int, *, bot_id: int | None = None) -> int:
    """Write the record's next version with the account added (module docstring), only to a record of the bot
    `bot_id` received the `/start` with (when named); the stored version, also kept as the poll row's
    `linked_version`."""
    sync = runtime(context)
    if sync is None:
        raise LinkFailed("unenrolled")
    owner = flow.user
    account = bot.Account(user_id=user_id, chat_id=chat_id, linked_at=time_text(sync.wall()))
    target = f"/v1/device/credentials/{owner}/{bot.KIND}"
    for _attempt in range(cache.PUT_ATTEMPTS):
        version, record_id, plaintext, stored_bot = await _prepared(context, owner, account, bot_id)
        epoch = await cache.newest_epoch(context, owner)
        async with session(context.pool) as conn:
            key = None if epoch is None else await load_scope_key(conn, sync.storage_key, CRED, owner, epoch)
        if epoch is None or key is None:
            raise LinkFailed("key_missing")
        header = credential_format.new_header(
            id=record_id,
            owner=owner,
            kind=bot.KIND,
            version=version + 1,
            epoch=epoch,
            author=context.identity.device.device_id,
            ts=time_text(sync.wall()),
        )
        record = credential_format.seal_credential(key, header, plaintext, context.identity.keys.signing_key())
        sent: dict[str, object] = {
            "record": record,
            "expected_version": version,
            "request_id": flow.id,
            "bot_id": stored_bot,
        }
        try:
            answer = await _send(context, flow, target, sent)
        except HubRefusal as refusal:
            if refusal.code == "version_conflict":
                continue
            raise LinkFailed(refusal.code) from None
        stored = answer.get("version")
        if not isinstance(stored, int) or isinstance(stored, bool) or stored < 1:
            raise LinkFailed("response_invalid")
        async with session(context.pool) as conn:
            await store.linked(conn, owner, record_id, stored)  # the poller waits for it (`bridge._behind_link`)
        with contextlib.suppress(Exception):
            await cache.fetch(context, owner, bot.KIND)  # the poller reads the new accounts at its next pass
        return stored
    raise LinkFailed("version_conflict")
