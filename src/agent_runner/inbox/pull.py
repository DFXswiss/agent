"""Inbox: pull loop, cursors and inbound event verification (05-runner.md sections 2.3 and 2.4, 03-api.md section 6.1
`GET /v1/device/pull`, 04-crypto.md sections 6.1 (L10) and 6.4, 02-data-model.md section 4 `inbox_cursor`).

The device pulls the scopes it is entitled to by its **verified** logs (`OrgBook.pull_scopes`: the workgroups it is
assigned to in acting orgs and their org scopes), one cursor per scope (`runner.inbox_cursor`, the highest
`scope_seq` handled). `pull_all` repeats `GET /v1/device/pull?cursor=<scope>:<seq>&...` until the hub answers
`more:false` or nothing advances. It asks only for the kinds a consumer is registered for (`kinds`), and for the
present position of every scope (`heads=true`, read in the same snapshot as the page): a scope the hub has nothing left
of gets its cursor set to that position, unless the device left the scope or stopped its org during the pull: what it
did not read then stays above the cursor. So the device passes any number of events nobody here reads - the tool calls,
files and hooks of every session of the workgroup, nearly all of its traffic - in one step, without receiving, checking
or storing one of them. On 2026-12-26 a device handled each of them in a transaction of its own and stood 38,000 events,
about 20 minutes, behind its workgroup, and the prompts of people waited behind them. Triggers: the `events` hint, the
`pull` connect hook, every 30 s (task `inbox`), the callers that pull for themselves, and the wakes and the retry series
listed under "The pull does not wait for a hint" below.

Every event is checked before anything acts on it, in this order:

1. the item belongs to a pulled scope and is new (`scope_seq` above the cursor; gaps are normal because the hub
   never sends a watched kind to devices and deletes events it no longer keeps); the header names the same scope and
   org and is well-formed (E1/E2);
   an event ID handled before by this daemon under another `scope_seq` is a replay (`event_conflict`), and one it
   handled at this very place (a fetch that ran ahead, see below) is passed without a second check or hand-over.
   Both are judged again right before the hand-over, one at a time per event (`_commit`): a pull and a fetch may
   have checked the same event side by side;
2. L10: an `lh` beyond the verified head refreshes the platform log and that org's log; if the hub's own head reaches
   `lh` but its entries did not verify, the event is refused (`log_chain`); if the hub withholds them it is a
   `log_fork` (the org is stopped, alerted and audited like in reconcile step 2);
3. E3-E5 against the verified log at `lh` (`crypto.log.events.check_event`: kind for scope and author kind, author
   signature, the kind's right at `lh` - `wg:write` for prompts and settings), decertified platform devices excluded;
   an author outside the org log is checked against the support persons of the verified platform log (ADR-096; a
   refusal `author_not_writer` of such an author refreshes the platform log once and checks again);
4. only for kinds a consumer is registered for: the scope key of the header's epoch (when it is missing, at most one
   wrap refresh per pull, and none for a slot a finished refresh already missed at the same generation and log state,
   see below). Still missing: if the log says the device held that epoch, the scope waits for the wrap (held, retried
   at the next pull); otherwise (an epoch before the device's assignment) the event is skipped with a log line. Then
   decryption and a body JSON object.

**A slot the hub had no wrap of is asked for again only once a wrap may have come** (ADR-1191, ADR-820): a refresh that
returned (one that raised keeps nothing), that judged the slot's wrap if the hub had one (a wrap left for later because
the logs could not be refreshed keeps its slot open, `Run.wraps_unsure`), and after which the key of a slot
`(scope, scope_id, epoch)` is still missing marks the slot with the inbox's `generation` and the verified log heads
taken right before the refresh, and later pulls do not ask `GET /v1/device/wraps` for it again while both stay
(`judged`: the head of the slot's org and the platform head, whoever advanced them - a wrap refused for one log state
is checked again at the next, `reconcile.wraps`). The heads before the refresh are a lower bound of every state a wrap
of it was judged at (they only advance; the refresh may advance them itself, between two wraps of its answer), so a
refresh that moved a head reopens its slots for the next pull. The generation moves on the hub's `wraps` hint, which
it sends whenever it stores a wrap for the device, and on its `reconcile` hint (`wraps_hinted`), on every (re)connect
(at the start of the first connect hook, `reconcile.connect`), and when a key is newly stored by any wraps run, the
inbox's own refresh included (`keys_stored`, which also wakes the inbox, so a held scope goes on at once); no timer or
count moves it. A lost hint is not lost to the inbox: the hub replaces the hints a device missed by a `reconcile` hint
(a full socket buffer, a gap of its bus) or the device reconnects, and either reopens the kept slots, also when the
reconcile run that follows fails before its step `wraps` or the connection ends before its pull. Without this, a
scope held for a wrap the hub does not have asked for the wraps on every pull, and the device pulls on every `events`
hint.

A refused event is ignored, audited (`runner.inbound_rejected`, source `event`), counted, and its cursor advances.
A verified event is handed to the consumers of its kind (`inbox.dispatch`) in the transaction that advances the
cursor. A scope that waits (failing consumer, missing
key, stopped org) is left out of the following rounds of the same pull, so it never starves the other scopes.

**A workgroup scope begins at its present position** (ADR-538 section 6a, a runner is only hardware): a device that
gets a workgroup scope for the first time (no `runner.inbox_cursor` row) loads no history. `_begin` asks the hub for
the events of `BEGIN_KINDS` together with the scope's present position (`heads=true`, read in the same snapshot):
the kinds whose latest event is a state a later decision reads (the workgroup settings, task titles and agent names,
the whiteboards). They pass the checks above and reach their consumers exactly as a pull from the start would hand
them; then the cursor is set to the position and kept with it in `runner.inbox_start` (migration
`20261216093000_inbox_start`), in one transaction. Every later event comes through the pull as before. A begin keeps
how far it came (`runner.inbox_begin`, migration `20261225021500_inbox_begin`) in the transaction that hands an event
to its consumers. So one that fails (the hub, a check that waits for a key or a log, a consumer) or is cut off (a
restart, a caller's time limit) loses and repeats nothing: the scope has no cursor yet and waits like a blocked one,
and the next pull goes on behind the last event handled, up to the scope's position of that moment. One pull reads at
most `MAX_ROUNDS` pages of a begin, so the other scopes get their turn; the next pull, which starts at once, goes on. No
number of events is too many for a begin. A workgroup scope the device gets while a pull
runs (its log refresh verified the `device_assign`) is left out of that pull's rounds and begun by the next pull, never
pulled from 0. The position is the hub's (rule E-76): an
answer without it (an older hub, or `request_invalid` for `heads`) is such a failure, never a path of the device's
own; a position 0 begins the scope at its start, without a `runner.inbox_start` row. The org scope holds only state
(profiles, the org whiteboard, the skill sources of every epoch) and is pulled from its start as before.

What lies below the position and is not of `BEGIN_KINDS` - a prompt, an operation's params or result, the chat of a
task - is fetched only as something names it (`fetch`): the same checks, the same consumers, the cursor untouched; a
fetch that cannot be done raises `FetchFailed`, so the start or read that needed it fails loudly instead of going on
without it. An event this daemon handled already is skipped, never refused as a replay.

**What is named waits for no other event** (2026-12-26): a person's prompt, the request of a child placed here and the
result an operation waits for are fetched by their own key also above the cursor (`fetch` with `ahead`), whatever the
pull still has before them, and while a pull runs: a fetch takes no lock of the pull, which holds its own as long as it
has a backlog. The cursor stays where it is, and the pull passes the event later. What must be known before such an
event is brought first, in the same fetch: the workgroup's settings between the cursor and the event (`RIGHTS_KIND`),
which may restrict what the prompt's turn is allowed. They are asked for once the event is there and up to its place,
so one written while the fetch ran is not overtaken either; a membership change
needs nothing, since the check of the event refreshes the log to its `lh` (step 2). A workgroup scope that has not
begun yet is left to its begin, which loads the settings and names the position: a fetch from 0 would load its history.
A caller that needs the earlier
prompts of the task too asks for the task's prompts from the cursor on (`prompts.deliver`); the fetch reads the cursor
and the begun position itself, in one statement, so a begin that ended since the caller looked never makes it load the
history below that position. After a restart the pull may
hand such an event over again: every consumer keeps an event once (`dispatch`).

**The pull does not wait for a hint** (ADR-1191): the hub sends the `events` hint only for the kinds a device consumes
to a runner that announces `wait.self_pull` (`subagents.remote.FEATURE`), so whatever waited for "the next pull" asks
for it itself. A key a wraps run stored wakes the loop (`keys_stored`, called by `reconcile.wraps.sync_wraps`), so a
scope held for it goes on at once. A scope that became pullable - a workgroup the device got during a pull, or one a
reconcile run's verified logs added or gave back (`scopes_added`, called by `reconcile.engine.Engine.run_once`) - wakes
it too; a scope a pull that raised set out to cover counts as covered, so it waits for the retry below instead. A pull
that ended at `MAX_ROUNDS` while the hub still had more, every round having moved, wakes it for the rest, and so does
one that left a begin at `MAX_ROUNDS`. The hub's
`reconcile` hint, which it also sends after hints of the device it lost, wakes it as well (`hints_lost`, called by
`reconcile.hints`), since a lost `events` hint is not sent again. A pull that raised, or that left a scope blocked by
a failing consumer or begin, is tried again after `RETRY_FIRST_S`, then after twice the wait before, up to `PERIOD_S`
(`sync.backoff.Backoff` without jitter); a pull without either forgets the wait. That holds for every pull, whoever
started it (the loop, the connect hook, a start or refresh that pulls for itself): each pull sets the loop's next wait
from its end (`Inbox.next_wait`) and ends the wait the loop is in (`Inbox.rearm`). A held scope (`_Held`, a key the
hub has no wrap of yet) and a stopped org do not count: a stored key or a reconcile run wakes them.

So the loop asks about a failure that lasts at most once a second at first and then ever more rarely, never faster
than the `events` hints of a busy workgroup (one pull per 0.6 to 0.75 s before ADR-1191); other callers pull when they
need to, not on this series. The added wait after the cause ended is never more than `PERIOD_S`. While only the loop
pulls, it is also less than the time the failure lasted plus one second; a failing pull of another caller moves the
same series on, so then only the bound of `PERIOD_S` holds.
"""

from __future__ import annotations

import asyncio
import time
import weakref
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, cast

from psycopg import AsyncConnection

from agent_runner import taskseal
from agent_runner.crypto.encoding import b64u_decode, parse_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.event import check_header, open_event
from agent_runner.crypto.log.events import check_event
from agent_runner.crypto.log.verify import VerifiedLog
from agent_runner.inbox.dispatch import Consumer, VerifiedEvent, consumers
from agent_runner.logrepeat import Repeats
from agent_runner.operations import records as operation_records
from agent_runner.orgs import audit
from agent_runner.orgs.book import OrgBook, book_for
from agent_runner.orgs.db import session
from agent_runner.orgs.keys import load_scope_key
from agent_runner.reconcile import logs, wire, wraps
from agent_runner.reconcile.engine import Run, describe
from agent_runner.sync.backoff import Backoff
from agent_runner.sync.runtime import runtime

TARGET = "/v1/device/pull"
PERIOD_S = 30.0
RETRY_FIRST_S = 1.0
"""The wait of the loop after a pull that failed or left a scope blocked by a failing consumer or begin, doubled after
every further such pull up to `PERIOD_S` and forgotten after a pull without either (module docstring, "The pull does not
wait for a hint")."""
PAGE_LIMIT = 200
MAX_ROUNDS = 1000
"""The pages one pull reads in its rounds, and of each begin, before the next pull goes on: a turn, never a limit of
what a scope may hold (what was handled is kept with its events; module docstring)."""
MAX_SEEN = 100_000
MAX_SEQ = 2**63 - 1
ATTRIBUTE = "inbox"
WG = "wg"
BEGIN_KINDS = (
    "settings.workgroup",  # operations.settings: the latest valid settings, which may restrict rights
    "task.agent_name",  # sessions.profiles: the main agents' names
    "task.meta",  # sessions.profiles: the task titles of the harness context and the read tools
    "whiteboard.delete",
    "whiteboard.edit",
    "whiteboard.entry",  # queries.read: the live entries of the workgroup and task whiteboards
)
"""The workgroup kinds a scope's begin loads up to its present position (module docstring): latest-wins state per
object, never the event stream of the scope (prompts, outputs, operations, reads); in the order of their names, as the
begin names them to the hub."""
RIGHTS_KIND = "settings.workgroup"
"""What a fetch ahead of the cursor brings first (module docstring): the settings that may restrict rights."""
FETCHES = 4
"""The fetches that run at the same time at most: each holds a connection of the store while it asks the hub."""


class FetchFailed(Exception):
    """Events named for a session start or a read could not be fetched or verified now (module docstring)."""


class BeginUnfinished(Exception):
    """The hub said that more of a begun scope follows and named none of it: the begin stays where it is, never a cursor
    over state events it did not take (module docstring)."""


@dataclass(frozen=True)
class _Item:
    scope_id: str
    scope_seq: int
    received_at: str
    event: object


@dataclass(frozen=True)
class _Rejected:
    code: str


@dataclass
class _Refresh:
    """The one wraps refresh of a pull or of a fetch beside it: each keeps its own, as its `Run.wraps_unsure`."""

    asked: bool = False
    began: tuple[int, Heads] | None = None
    """The inbox's `generation` and the verified log heads the refresh began at, once it returned: a lower bound of
    every log state a wrap of it was judged at, also when it advanced the heads itself between two wraps. None before
    it, while it runs and after it raised: then no slot is kept as missing."""


class _Stopped(Exception):
    """The event's org was stopped while verifying it (L10 fork)."""


class _Held(Exception):
    """The device is entitled to the event's epoch key but does not hold it yet: the scope waits."""


def parse_page(answer: Mapping[str, Any]) -> tuple[list[_Item], bool]:
    """`{events:[{scope_id, scope_seq, received_at, event}], more}`, sorted by scope and `scope_seq`."""
    items: list[_Item] = []
    for raw in wire.array(answer.get("events"), "events"):
        data = wire.obj(raw, "events")
        if set(data) != {"scope_id", "scope_seq", "received_at", "event"} or not isinstance(data["received_at"], str):
            raise wire.ResponseInvalid("events")
        items.append(
            _Item(
                wire.uuid_text(data["scope_id"], "events"),
                wire.seq(data["scope_seq"], "events", 1),
                data["received_at"],
                data["event"],
            )
        )
    more = answer.get("more")
    if not isinstance(more, bool):
        raise wire.ResponseInvalid("more")
    return sorted(items, key=lambda item: (item.scope_id, item.scope_seq)), more


async def load_cursors(conn: AsyncConnection[Any], scope_ids: Sequence[str]) -> dict[str, int]:
    """The cursor of each scope (0 for a scope never pulled)."""
    cur = await conn.execute(
        "SELECT scope_id::text, scope_seq FROM runner.inbox_cursor WHERE scope_id = ANY(%s::uuid[])", (list(scope_ids),)
    )
    found = {str(scope_id): int(seq) for scope_id, seq in await cur.fetchall()}
    return {scope_id: found.get(scope_id, 0) for scope_id in scope_ids}


async def unpulled(conn: AsyncConnection[Any], scope_ids: Sequence[str]) -> set[str]:
    """The scopes of `scope_ids` this device never pulled (no cursor row)."""
    cur = await conn.execute(
        "SELECT scope_id::text FROM runner.inbox_cursor WHERE scope_id = ANY(%s::uuid[])", (list(scope_ids),)
    )
    return set(scope_ids) - {str(row[0]) for row in await cur.fetchall()}


async def start_of(conn: AsyncConnection[Any], scope_id: str) -> int:
    """The position the device began the scope at (module docstring); 0 for a scope pulled from its start."""
    cur = await conn.execute("SELECT start_seq FROM runner.inbox_start WHERE scope_id = %s", (scope_id,))
    row = await cur.fetchone()
    return 0 if row is None else int(row[0])


async def place_of(conn: AsyncConnection[Any], scope_id: str) -> tuple[int, int | None]:
    """The position the device began the scope at (`start_of`) and its cursor (None: never pulled), read in one
    statement: a begin that ends meanwhile sets both or none."""
    cur = await conn.execute(
        "SELECT (SELECT start_seq FROM runner.inbox_start WHERE scope_id = %(scope)s),"
        " (SELECT scope_seq FROM runner.inbox_cursor WHERE scope_id = %(scope)s)",
        {"scope": scope_id},
    )
    row = await cur.fetchone()
    assert row is not None  # two subqueries, always one row
    return int(row[0] or 0), None if row[1] is None else int(row[1])


def parse_heads(answer: Mapping[str, Any], scope_id: str) -> int:
    """The scope's present position of a pull answer with `heads=true`; `wire.ResponseInvalid` when the hub names
    none (module docstring: the begin fails visibly)."""
    found = wire.obj(answer.get("heads"), "heads").get(scope_id)
    if found is None:
        raise wire.ResponseInvalid("heads")
    return wire.seq(found, "heads", 0)


async def save_cursor(conn: AsyncConnection[Any], scope_id: str, scope_seq: int) -> None:
    await conn.execute(
        "INSERT INTO runner.inbox_cursor (scope_id, scope_seq) VALUES (%s, %s) ON CONFLICT (scope_id) "
        "DO UPDATE SET scope_seq = GREATEST(runner.inbox_cursor.scope_seq, EXCLUDED.scope_seq)",
        (scope_id, scope_seq),
    )


async def begun_to(conn: AsyncConnection[Any], scope_id: str) -> int:
    """The last position a begin of the scope that has not ended handled (module docstring); 0 for none."""
    cur = await conn.execute("SELECT scope_seq FROM runner.inbox_begin WHERE scope_id = %s", (scope_id,))
    row = await cur.fetchone()
    return 0 if row is None else int(row[0])


async def save_begin(conn: AsyncConnection[Any], scope_id: str, scope_seq: int) -> None:
    await conn.execute(
        "INSERT INTO runner.inbox_begin (scope_id, scope_seq) VALUES (%s, %s) ON CONFLICT (scope_id) "
        "DO UPDATE SET scope_seq = EXCLUDED.scope_seq",
        (scope_id, scope_seq),
    )


Save = Callable[[AsyncConnection[Any], str, int], Awaitable[None]]
"""Where the position of a handled event is kept, in the transaction of its consumers: `save_cursor` or `save_begin`."""
Heads = tuple[int | None, Mapping[str, int]]
"""The verified platform log head and the verified head of every org log the device holds (`heads`)."""


def heads(book: OrgBook) -> Heads:
    """The verified log heads now: whatever advances them (the inbox's L10 refresh and its platform log refresh for a
    support author, the reconcile run's log steps, the log refresh of a wraps run) can change how a wrap is judged."""
    platform = book.platform_head
    orgs = {org: head.seq for org in book.logs if (head := book.head(org)) is not None}
    return (None if platform is None else platform.seq), MappingProxyType(orgs)


def judged(book: OrgBook, slot: tuple[str, str, int], at: Heads) -> tuple[object, ...]:
    """The log state a check of a wrap of `slot` (an `org` or `wg` slot; the inbox never holds a `cred` one, so the
    bound of a former agent's wrap does not apply) depends on at `at`, as `reconcile.wraps._position` reads it: the
    head of the slot's org and the platform head (decertified devices). A wrap refused for a log state is checked again
    once it moved, so the inbox asks again then (module docstring)."""
    scope, scope_id, _epoch = slot
    org = scope_id if scope == "org" else book.org_of_wg(scope_id)
    platform, orgs = at
    return org, None if org is None else orgs.get(org), platform


class Inbox:
    def __init__(self, context: Any, registered: Sequence[Consumer]) -> None:
        self.context = context
        self.consumers = list(registered)
        self.trigger = asyncio.Event()
        self.lock = asyncio.Lock()
        self.pulls = 0
        self.seen: dict[str, str] = {}
        """The IDs of the events this daemon handled, each with its place (`scope_id:scope_seq`)."""
        self.fetching = asyncio.Semaphore(FETCHES)
        self.settling: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()
        """The locks of the events handed over or refused right now (`_commit`); each goes with its last user."""
        self.asking = asyncio.Lock()
        """Held while a missing key is asked for and noted (`_ask_key`): a pull and the fetches beside it share
        `missing`."""
        self.refused: set[str] = set()
        """The positions (`scope_id:scope_seq`) of refused and audited events (`_commit`, bounded like `seen`)."""
        self.started = 0
        """The number of pulls begun (`pull_all`)."""
        self.repeats = Repeats(self.line, time.monotonic)
        """The `key_waiting` line of a scope that waits, once per event and epoch (`logrepeat`)."""
        self.drained: dict[str, int] = {}
        """Per scope the number (`started`) of the newest pull that left it drained: the hub had no event of it left
        after the page (`more` false) and the scope was not blocked. Its keys are the scopes this daemon pulled to the
        end at least once (a start reads settings only once they came, `skills.session_request`). A pull begun after a
        moment that drained a scope has every event of the scope up to that moment (`subagents.remote`: a child waits
        for its request only then)."""
        self.failing = False
        """The newest pull raised or left a scope blocked by a failing consumer or begin (`loop`, module docstring)."""
        self.retry = Backoff(base=RETRY_FIRST_S, cap=PERIOD_S, jitter=0.0)
        """The retry series (`_wait_after`): `RETRY_FIRST_S` doubling to `PERIOD_S`, reset after a pull without
        failure; without jitter, so no wait is shorter than `RETRY_FIRST_S` or longer than `PERIOD_S`."""
        self.next_wait = PERIOD_S
        """The loop's wait from the end of the newest pull, whoever started it (`_settle`, module docstring)."""
        self.rearm = asyncio.Event()
        """Set at the end of every pull: the loop starts its wait again with `next_wait` (`loop`)."""
        self.pulled: frozenset[str] = frozenset()
        """The scopes the newest pull covered, and those a pull that raised set out to cover (`scopes_added`)."""
        self.tried: frozenset[str] = frozenset()
        """The scopes the running or newest pull set out to cover, once its book was loaded (`pull_all`)."""
        self.generation = 0
        """Moved when a new wrap may exist (`wraps_hinted`, `reconcile.connect`, `keys_stored`; module docstring)."""
        self.missing: dict[tuple[str, str, int], tuple[int, tuple[object, ...]]] = {}
        """Per slot `(scope, scope_id, epoch)` the `generation` of a refresh after which its key was still missing and
        the log state that refresh judged the slot's wraps against (`judged`): no refresh for it again while both stay
        (module docstring; bounded like `seen`)."""

    def line(self, text: str) -> None:
        self.context.log.write(f"runner.inbox {text}\n")
        self.context.log.flush()

    def request(self) -> None:
        self.trigger.set()

    def new_wraps(self) -> None:
        """The hub said that it stored a wrap for this device, or that the device may have missed what it said (a
        `reconcile` hint, a (re)connect): every missing slot is asked for again."""
        self.generation += 1

    def key_arrived(self) -> None:
        """A wraps run stored a key: a held scope goes on at once, not at the next hint or `PERIOD_S`."""
        self.new_wraps()
        self.request()

    def consumers_of(self, kind: str) -> list[Consumer]:
        return [consumer for consumer in self.consumers if kind in consumer.kinds]

    def _read_kinds(self) -> str:
        """The kinds a consumer is registered for, as the pull names them to the hub (`kinds`)."""
        return ",".join(sorted({kind for consumer in self.consumers for kind in consumer.kinds}))

    async def pending(self, scope_id: str, kinds: Sequence[str]) -> bool:
        """The hub holds an event of `kinds` of the scope after this device's cursor (one probe of one event; events of
        other kinds the scope holds back, such as one waiting for its key, do not count)."""
        sync = runtime(self.context)
        if sync is None:
            return True
        async with session(self.context.pool) as conn:
            after = (await load_cursors(conn, [scope_id]))[scope_id]
        target = f"{TARGET}?cursor={scope_id}:{after}&kinds={','.join(sorted(kinds))}&limit=1"
        items, _more = parse_page(await sync.client.request("GET", target))
        return bool(items)

    # --- one pull ----------------------------------------------------------------------------------------------

    async def pull_all(self) -> int:
        """Pull every scope until the hub has nothing more; returns the number of events handled. Every pull, whoever
        started it, sets the loop's retry series (`_settle`), also when it raises."""
        sync = runtime(self.context)
        if sync is None:
            return 0
        async with self.lock:
            try:
                handled, failed = await self._pull(sync)
            except Exception:
                # the scopes it set out to cover count as pulled: the retry series asks for them again, so no reconcile
                # run starts a pull at once for them while pulls keep raising (`scopes_added`)
                self.pulled |= self.tried
                self._settle(failing=True)
                raise
            self._settle(failing=failed)
            return handled

    def _settle(self, *, failing: bool) -> None:
        """The end of a pull: the retry series goes on or is forgotten (`_wait_after`), and the loop waits `next_wait`
        from now (module docstring)."""
        self.failing = failing
        self.next_wait = self._wait_after()
        self.rearm.set()

    async def _pull(self, sync: Any) -> tuple[int, bool]:
        """One pull under the lock: the number of events handled, and whether a scope stayed blocked by a failing
        consumer or begin."""
        book = book_for(self.context)
        self.tried = frozenset()
        async with session(self.context.pool) as conn:
            async with book.lock:
                await book.ensure_loaded(conn)
            self.tried = frozenset(book.pull_scopes())
            run = Run(context=self.context, sync=sync, book=book)
            self.started += 1
            number = self.started
            handled = 0
            keys_refreshed = _Refresh()
            blocked: set[str] = set()
            failed: set[str] = set()  # the blocked scopes whose consumer or begin failed (module docstring)
            workgroups = [scope_id for scope_id, (_org, kind) in book.pull_scopes().items() if kind == WG]
            present = set(workgroups)
            kinds = self._read_kinds()
            handled += await self._begins(
                run, conn, workgroups, refreshed=keys_refreshed, blocked=blocked, failed=failed
            )
            for _ in range(MAX_ROUNDS):
                # a blocked scope (failing consumer, missing key, stopped org) is left out of the next rounds, so it
                # never fills the pages of the other scopes; a workgroup scope the device got during this pull (a log
                # refresh verified its `device_assign`) as well: the next pull begins it, never from 0 (docstring)
                scopes = [
                    scope_id
                    for scope_id, (_org, kind) in book.pull_scopes().items()
                    if scope_id not in blocked and (kind != WG or scope_id in present)
                ]
                if not scopes:
                    break
                cursors = await load_cursors(conn, sorted(scopes))
                query = "&".join(f"cursor={scope_id}:{cursors[scope_id]}" for scope_id in sorted(scopes))
                target = f"{TARGET}?{query}&kinds={kinds}&heads=true&limit={PAGE_LIMIT}"
                answer = await sync.client.request("GET", target)
                items, more = parse_page(answer)
                ends = {scope_id: parse_heads(answer, scope_id) for scope_id in scopes}
                advanced = await self._page(
                    run, conn, items, cursors=cursors, refreshed=keys_refreshed, blocked=blocked, failed=failed
                )
                handled += advanced
                if not more:
                    # the hub has nothing more of these scopes: the device knows every event of them up to now, and
                    # the cursor passes what it has no consumer for (module docstring)
                    pulled = book.pull_scopes()
                    read = [scope_id for scope_id in scopes if scope_id in pulled and scope_id not in blocked]
                    async with conn.transaction():
                        for scope_id in read:
                            if ends[scope_id] > cursors[scope_id]:
                                await save_cursor(conn, scope_id, ends[scope_id])
                    self.drained.update(dict.fromkeys(read, number))
                    break
                if advanced == 0:
                    break
            else:
                # every round moved and the hub still has more: the rest is pulled at once, not with the next consumed
                # hint or `PERIOD_S` (module docstring)
                self.request()
            self.pulls += 1
            now = book.pull_scopes()
            # a workgroup the device got during this pull is begun by the next one, which starts at once (docstring)
            added = {scope_id for scope_id, (_org, kind) in now.items() if kind == WG and scope_id not in present}
            self.pulled = frozenset(now) - added
            if added:
                self.request()
            return handled, bool(failed)

    async def _page(
        self,
        run: Run,
        conn: AsyncConnection[Any],
        items: list[_Item],
        *,
        cursors: dict[str, int],
        refreshed: _Refresh,
        blocked: set[str],
        failed: set[str],
    ) -> int:
        advanced = 0
        for item in items:
            scopes = run.book.pull_scopes()
            if item.scope_id not in scopes or item.scope_id not in cursors:
                # also a scope whose org stopped or whose assignment ended since the request: its events are not read,
                # so its cursor must not pass them (`_pull`)
                self.line(f"unexpected_scope scope={item.scope_id}")
                blocked.add(item.scope_id)
                continue
            if item.scope_id in blocked or item.scope_seq <= cursors[item.scope_id]:
                continue
            org, scope = scopes[item.scope_id]
            if self._handled(item):  # a fetch that ran ahead brought it (module docstring)
                async with conn.transaction():
                    await save_cursor(conn, item.scope_id, item.scope_seq)
                cursors[item.scope_id] = item.scope_seq
                advanced += 1
                continue
            try:
                result = await self._verify(run, conn, item, org=org, scope=scope, refreshed=refreshed)
            except (_Stopped, _Held):
                blocked.add(item.scope_id)
                continue
            try:
                await self._commit(run, conn, org, item, result)
            except Exception as exc:
                self.line(f"consumer_failed scope={item.scope_id} seq={item.scope_seq} error={describe(exc)}")
                blocked.add(item.scope_id)
                failed.add(item.scope_id)
                continue
            cursors[item.scope_id] = item.scope_seq
            advanced += 1
        return advanced

    # --- begin at the present position, fetch what is named ----------------------------------------------------

    async def _begins(
        self,
        run: Run,
        conn: AsyncConnection[Any],
        workgroups: Sequence[str],
        *,
        refreshed: _Refresh,
        blocked: set[str],
        failed: set[str],
    ) -> int:
        """Begin each scope of `workgroups` this device never pulled, or go on with its begin (`_begin`); the number of
        events handled. A scope whose begin did not end has no cursor and is `blocked` for the rounds of this pull, so
        it is never pulled from 0; it is `failed` as well when the begin failed (module docstring)."""
        handled = 0
        for scope_id in sorted(await unpulled(conn, workgroups)):
            failing = ("begin_failed", scope_id)
            try:
                taken, ended = await self._begin(run, conn, scope_id, refreshed=refreshed)
            except (_Stopped, _Held):
                # the scope waits for its key or its org as in `_page` (`key_waiting` said by `_verify`); no failure -
                # a stored key or a reconcile run wakes it (module docstring), so a `begin_failed` said before ends here
                self.repeats.end(failing, f"begin_failed_ended scope={scope_id}")
                blocked.add(scope_id)
            except Exception as exc:
                # the next pull goes on with the begin; said once per scope, then counted (`logrepeat`)
                self.repeats.say(failing, f"begin_failed scope={scope_id} error={describe(exc)}")
                blocked.add(scope_id)
                failed.add(scope_id)
            else:
                self.repeats.end(failing, f"begin_failed_ended scope={scope_id}")
                handled += taken
                if not ended:  # the next pull, which starts at once, goes on
                    blocked.add(scope_id)
                    self.request()
        return handled

    async def _begin(
        self, run: Run, conn: AsyncConnection[Any], scope_id: str, *, refreshed: _Refresh
    ) -> tuple[int, bool]:
        """Begin a workgroup scope this device never pulled at its present position, or go on with its begin (module
        docstring); the number of `BEGIN_KINDS` events handled now, and whether the begin ended: False after
        `MAX_ROUNDS` pages with more to come. Raises when it cannot go on now. Unless it ended the scope has no cursor,
        and the next call goes on behind the last event handled."""
        org = run.book.pull_scopes()[scope_id][0]
        kinds = ",".join(BEGIN_KINDS)
        position, head, handled = await begun_to(conn, scope_id), None, 0
        for _ in range(MAX_ROUNDS):
            target = f"{TARGET}?cursor={scope_id}:{position}&kinds={kinds}&heads=true&limit={PAGE_LIMIT}"
            answer = await run.sync.client.request("GET", target)
            found = parse_heads(answer, scope_id)  # the hub names the position, on every page
            head = found if head is None else head
            items, more = parse_page(answer)
            moved = False
            for item in items:
                if item.scope_id != scope_id or item.scope_seq <= position:
                    continue
                if item.scope_seq > head:
                    more = False  # after the position: the pull hands it over
                    break
                position, moved = item.scope_seq, True
                handled += await self._take(run, conn, item, org=org, scope=WG, refreshed=refreshed, save=save_begin)
            if not more or position >= head:  # reached the position: nothing more to ask
                break
            if not moved:  # `more` without a new event of the scope: out of contract, never taken as the end
                raise BeginUnfinished("no_progress")
        else:
            self.line(f"begin_goes_on scope={scope_id} seq={position} head={head} state_events={handled}")
            return handled, False
        assert head is not None
        async with conn.transaction():
            await save_cursor(conn, scope_id, head)
            await conn.execute("DELETE FROM runner.inbox_begin WHERE scope_id = %s", (scope_id,))
            if head > 0:  # at position 0 the scope is pulled from its start: nothing lies below it
                await conn.execute(
                    "INSERT INTO runner.inbox_start (scope_id, start_seq) VALUES (%s, %s)"
                    " ON CONFLICT (scope_id) DO NOTHING",
                    (scope_id, head),
                )
        self.line(f"begun scope={scope_id} at={head} state_events={handled}")
        return handled, True

    async def _take(
        self,
        run: Run,
        conn: AsyncConnection[Any],
        item: _Item,
        *,
        org: str,
        scope: str,
        refreshed: _Refresh,
        save: Save | None = None,
    ) -> int:
        """Check one event below a begun scope's position and hand it to its consumers without moving the cursor; 1
        when it was handled now, 0 for one this daemon handled before (never refused as a replay). `save` keeps its
        position (a begin's; a fetch keeps none). Raises `_Held` or `_Stopped` when it cannot be checked now, and what a
        consumer raises."""
        header = item.event.get("header") if isinstance(item.event, dict) else None
        where = f"{item.scope_id}:{item.scope_seq}"
        if where in self.refused or (isinstance(header, dict) and header.get("id") in self.seen):
            if save is not None:
                await save(conn, item.scope_id, item.scope_seq)
            return 0
        result = await self._verify(run, conn, item, org=org, scope=scope, refreshed=refreshed)
        return int(await self._commit(run, conn, org, item, result, save=save))

    def _handled(self, item: _Item) -> bool:
        """This daemon handled or refused the event at exactly this place."""
        where = f"{item.scope_id}:{item.scope_seq}"
        header = item.event.get("header") if isinstance(item.event, dict) else None
        found = header.get("id") if isinstance(header, dict) else None
        return where in self.refused or (isinstance(found, str) and self.seen.get(found) == where)

    async def fetch(
        self,
        scope_id: str,
        kinds: Sequence[str],
        *,
        after: int = 0,
        upto: int | None = None,
        ref: str | None = None,
        task: str | None = None,
        limit: int = PAGE_LIMIT,
        ahead: bool = False,
    ) -> int:
        """Hand the events of `kinds` (only those of `task` or with `ref` when given) of a scope this device began at
        its present position, after `after` and up to that position (and `upto`), to their consumers (module
        docstring); the number handled now. Nothing to do for a scope pulled from its start. With `ahead` also those
        above the cursor, which the pull has not reached (module docstring), up to `upto` when given; nothing for a
        scope that has not begun yet. Without a `ref` such a fetch names events above the cursor, whatever `after` the
        caller read before: one whose `upto` lies below the begun position is fetched alone. It waits for no pull.
        `FetchFailed` when they cannot be read or checked now."""
        sync = runtime(self.context)
        if sync is None:
            raise FetchFailed("no_runtime")
        book = book_for(self.context)
        filters = "".join(f"&{name}={value}" for name, value in (("ref", ref), ("task", task)) if value is not None)
        async with session(self.context.pool) as conn:
            begun, reached = await place_of(conn, scope_id)
        waits = ahead and begun == 0 and reached is None
        cursor = max(begun, reached or 0) if ahead else begun
        highest = MAX_SEQ if ahead else begun
        ceiling = highest if upto is None else min(upto, highest)
        if ahead and ref is None and upto is not None and upto <= begun:
            after = max(after, upto - 1)  # begun since the caller looked: the named event alone, never the history
        elif after >= begun or (ahead and ref is None):
            after = max(after, cursor)
        if after >= ceiling:
            return 0  # the pull handed it over, or will
        async with self.fetching, session(self.context.pool) as conn:
            async with book.lock:
                await book.ensure_loaded(conn)
            scopes = book.pull_scopes()
            if scope_id not in scopes:
                raise FetchFailed("scope_not_pulled")
            if waits:
                return 0  # its begin comes first (module docstring)
            org, scope = scopes[scope_id]
            run = Run(context=self.context, sync=sync, book=book)
            query = f"&kinds={','.join(kinds)}&limit={limit}{filters}"  # in the caller's order
            try:
                return await self._pages(
                    run,
                    conn,
                    scope_id,
                    query,
                    org=org,
                    scope=scope,
                    after=after,
                    ceiling=ceiling,
                    pulled=(begun, cursor),
                    rights=cursor if ahead and scope == WG and self.consumers_of(RIGHTS_KIND) else None,
                )
            except FetchFailed:
                raise
            except (_Held, _Stopped) as waits:
                raise FetchFailed("key_or_log_waiting" if isinstance(waits, _Held) else "org_stopped") from None
            except Exception as failed:  # the hub, an answer out of contract, a consumer: the named read failed
                raise FetchFailed(describe(failed)) from None

    async def _pages(
        self,
        run: Run,
        conn: AsyncConnection[Any],
        scope_id: str,
        query: str,
        *,
        org: str,
        scope: str,
        after: int,
        ceiling: int,
        pulled: tuple[int, int] = (0, 0),
        rights: int | None = None,
    ) -> int:
        """The pages of a `fetch` after `after` up to `ceiling`, without the events after `pulled[0]` up to `pulled[1]`,
        which the pull handed over; the number handled now. With `rights`, the place up to which this device knows the
        workgroup's settings, those behind it up to the last event of a page come before the page (module docstring).
        `FetchFailed` for an answer that does not move: never a part for the whole. No bound of the pages: each brings
        an event behind the one before, so they end at the ceiling."""
        position, handled, refreshed = after, 0, _Refresh()
        while True:
            items, more = parse_page(
                await run.sync.client.request("GET", f"{TARGET}?cursor={scope_id}:{position}{query}")
            )
            if rights is not None:
                last = max(
                    (
                        item.scope_seq
                        for item in items
                        if item.scope_id == scope_id and item.scope_seq <= ceiling and not self._handled(item)
                    ),
                    default=0,
                )
                if last > rights:
                    first = f"&kinds={RIGHTS_KIND}&limit={PAGE_LIMIT}"
                    await self._pages(run, conn, scope_id, first, org=org, scope=scope, after=rights, ceiling=last)
                    rights = last
            moved = False
            for item in items:
                if item.scope_id != scope_id or item.scope_seq <= position:
                    continue
                if item.scope_seq > ceiling:
                    more = False
                    break
                position, moved = item.scope_seq, True
                if pulled[0] < item.scope_seq <= pulled[1]:
                    continue
                handled += await self._take(run, conn, item, org=org, scope=scope, refreshed=refreshed)
            if not more or position >= ceiling:  # reached the ceiling: nothing more to ask
                return handled
            if not moved:  # `more` without a new event of the scope: out of contract
                raise FetchFailed("no_progress")

    async def _commit(
        self,
        run: Run,
        conn: AsyncConnection[Any],
        org: str,
        item: _Item,
        result: VerifiedEvent | _Rejected | None,
        *,
        save: Save | None = save_cursor,
    ) -> bool:
        """Hand a checked event to its consumers, or audit its refusal, and keep the position; False for one that was
        settled at this place meanwhile, whose position alone is kept. A pull and the fetches beside it check side by
        side, so what is judged here and what is remembered are one step per event ID (per place for a refusal, whose
        ID nobody signed): an event is handed over once, and the same one at another place is a replay. The lock is
        held for one event's hand-over, never while the hub is asked."""
        where = f"{item.scope_id}:{item.scope_seq}"
        refused = isinstance(result, _Rejected)
        key = where if refused else str(cast(dict[str, Any], item.event)["header"]["id"])
        lock = self.settling.setdefault(key, asyncio.Lock())  # kept as long as somebody holds or awaits it
        async with lock:
            at = (where if where in self.refused else None) if refused else self.seen.get(key)
            if at is None:
                await self._hand_over(run, conn, org, item, result, save=save)
                if refused:  # audited once: whoever meets this place again passes it
                    if len(self.refused) >= MAX_SEEN:
                        self.refused.clear()
                    self.refused.add(where)
                else:
                    self.remember(key, where)
                return True
            if at == where:
                if save is not None:
                    async with conn.transaction():
                        await save(conn, item.scope_id, item.scope_seq)
                return False
        return await self._commit(run, conn, org, item, _Rejected("event_conflict"), save=save)

    async def _hand_over(
        self,
        run: Run,
        conn: AsyncConnection[Any],
        org: str,
        item: _Item,
        result: VerifiedEvent | _Rejected | None,
        *,
        save: Save | None,
    ) -> None:
        """The one transaction of an event: its consumers or the audit of its refusal, and its position."""
        task_id = taskseal.task_of(cast(dict[str, Any], item.event).get("header"))
        if isinstance(result, VerifiedEvent) and task_id is not None:
            # a consumer keeps a task's event sealed with the task's key (`taskseal`): read or made before the
            # transaction, so no file work runs in it
            await operation_records.task_key(task_id)
        async with conn.transaction():
            if isinstance(result, VerifiedEvent) and task_id is not None:
                await taskseal.lock(conn, task_id)  # never while the task's wipe marks, deletes and destroys its key
            if isinstance(result, _Rejected):
                await audit.reject(
                    self.context,
                    run.sync,
                    conn,
                    source="event",
                    code=result.code,
                    target_kind="event",
                    target_id=f"{item.scope_id}:{item.scope_seq}",
                )
            elif result is not None:
                for consumer in self.consumers_of(result.kind):
                    handle = consumer.handle if result.opened else consumer.unopened
                    if handle is not None:
                        await handle(self.context, conn, result)
            if save is not None:
                await save(conn, item.scope_id, item.scope_seq)
        if isinstance(result, VerifiedEvent) and result.opened:
            for consumer in self.consumers_of(result.kind):
                if consumer.committed is not None:
                    consumer.committed(self.context, result)

    def remember(self, event_id: str, where: str) -> None:
        """Keep the ID of a handled event with its place (bounded): the same signed event under another `scope_seq` is a
        replay, at the same place it is passed (`_handled`)."""
        if len(self.seen) >= MAX_SEEN:
            self.seen.clear()
        self.seen[event_id] = where

    async def _refresh_log(self, run: Run, conn: AsyncConnection[Any], org: str, lh: int) -> _Rejected | None:
        """L10: refresh the platform log (a new entry may name a newer certification) and the org's log for an `lh`
        beyond the verified head. Still beyond it: when the hub's own head reaches `lh`, its entries up to there were
        refused (the event cannot be verified: `log_chain`); otherwise the hub withholds what the author saw, a
        `log_fork` that stops the org."""
        book = run.book
        result: _Rejected | None = None
        async with book.lock:
            await logs.refresh_platform(run, conn)
            answered = await logs.refresh_org(run, conn, org, None)
            log = book.log(org)
            if log is not None and lh > log.head.seq and answered is not None and answered.seq >= lh:
                result = _Rejected("log_chain")
            elif log is not None and lh > log.head.seq:
                async with conn.transaction():
                    await book.stop(conn, org, "log_fork")
                    await audit.log_alert(
                        self.context,
                        run.sync,
                        conn,
                        code="log_fork",
                        target_kind="org",
                        target_id=org,
                        verified_seq=log.head.seq,
                        offered_seq=lh,
                    )
        if book.log(org) is None:
            raise _Stopped
        return result

    async def _check(
        self, run: Run, conn: AsyncConnection[Any], item: _Item, *, org: str, scope: str
    ) -> tuple[dict[str, object], VerifiedLog] | _Rejected:
        """Steps 1-3 of the module docstring: the checked header and the log, or a rejection."""
        book: OrgBook = run.book
        event = item.event
        header = event.get("header") if isinstance(event, dict) else None
        if not isinstance(header, dict) or (header.get("org"), header.get("scope"), header.get("scope_id")) != (
            org,
            scope,
            item.scope_id,
        ):
            return _Rejected("header_invalid")
        try:
            # E1/E2 before anything else: a malformed header never triggers a refresh or a stop
            checked_header = check_header(header)
        except CryptoError as refused:
            return _Rejected(refused.code)
        where = f"{item.scope_id}:{item.scope_seq}"
        if self.seen.get(str(checked_header["id"]), where) != where:
            return _Rejected("event_conflict")
        lh = cast(int, checked_header["lh"])
        head = book.head(org)
        if head is not None and lh > head.seq:
            refused_lh = await self._refresh_log(run, conn, org, lh)
            if refused_lh is not None:
                return refused_lh
        log = book.log(org)
        # the org is acting (its scope was pulled) and a refresh that stopped it raised `_Stopped` above
        assert log is not None
        return await self._check_event(run, conn, event, log, org=org, author=str(checked_header["author"]))

    async def _check_event(
        self, run: Run, conn: AsyncConnection[Any], event: object, log: VerifiedLog, *, org: str, author: str
    ) -> tuple[dict[str, object], VerifiedLog] | _Rejected:
        """Step 3; an author outside the org log may be a support person this copy of the platform log does not know
        yet (ADR-096): a refusal `author_not_writer` refreshes the platform log once and checks again."""
        book: OrgBook = run.book
        try:
            checked, _rule = check_event(event, log, excluded=book.excluded(org), support=book.support_roster())
        except CryptoError as refused:
            if refused.code != "author_not_writer" or author in log.state.principals:
                return _Rejected(refused.code)
        else:
            return checked, log
        async with book.lock:
            await logs.refresh_platform(run, conn)
        try:
            checked, _rule = check_event(event, log, excluded=book.excluded(org), support=book.support_roster())
        except CryptoError as again:
            return _Rejected(again.code)
        return checked, log

    async def _verify(
        self, run: Run, conn: AsyncConnection[Any], item: _Item, *, org: str, scope: str, refreshed: _Refresh
    ) -> VerifiedEvent | _Rejected | None:
        """The verified event, a rejection, or None (verified, but no consumer or no key: only the cursor moves)."""
        checked = await self._check(run, conn, item, org=org, scope=scope)
        if isinstance(checked, _Rejected):
            return checked
        header, log = checked
        if not self.consumers_of(str(header["kind"])):
            return None
        epoch = cast(int, header["epoch"])
        key = await load_scope_key(conn, run.sync.storage_key, scope, item.scope_id, epoch)
        slot = (scope, item.scope_id, epoch)
        if key is None:
            key = await self._ask_key(run, conn, slot, refreshed)
        else:
            self._note(run.book, slot, found=True, began=None)
        waiting = ("key_waiting", item.scope_id)
        if key is None and run.book.device_id in log.epoch_holders(scope, item.scope_id, epoch):
            # every pull meets the waiting scope again: logged once per event and epoch, then counted (`logrepeat`)
            self.repeats.say(waiting, f"key_waiting scope={item.scope_id} seq={item.scope_seq} epoch={epoch}")
            raise _Held
        self.repeats.end(waiting, f"key_waiting_ended scope={item.scope_id}")
        if key is None:
            self.line(f"key_missing scope={item.scope_id} seq={item.scope_seq} epoch={epoch}")
            return self._unopened(item, header, org=org, scope=scope)
        author_sig = run.book.author_sig(org, cast(int, header["lh"]), str(header["author"]))
        try:
            body = parse_json(open_event(key, item.event, b64u_decode(author_sig)))
        except CryptoError as refused:
            return _Rejected(refused.code)
        if not isinstance(body, dict):
            # a consumer that names `unopened` keeps it as it came (it may stand for a setting, ADR-433 section 1)
            return self._unopened(item, header, org=org, scope=scope) or _Rejected("header_invalid")
        return VerifiedEvent(
            org_id=org,
            scope=scope,
            scope_id=item.scope_id,
            scope_seq=item.scope_seq,
            received_at=item.received_at,
            header=header,
            body=body,
            sealed=cast(dict[str, object], item.event),
        )

    async def _ask_key(
        self, run: Run, conn: AsyncConnection[Any], slot: tuple[str, str, int], refreshed: _Refresh
    ) -> bytes | None:
        """The key of a slot this device does not hold, after at most one wraps refresh per pull or fetch (module
        docstring); one caller at a time, since a pull and the fetches beside it share `missing`."""
        async with self.asking:
            # another caller's refresh may have brought it meanwhile
            key = await load_scope_key(conn, run.sync.storage_key, *slot)
            if (
                key is None
                and not refreshed.asked
                and self.missing.get(slot) != (self.generation, judged(run.book, slot, heads(run.book)))
            ):
                refreshed.asked = True  # `began` counts only once it returned; one that raises keeps nothing
                # a hint during the request moves the generation past it; a head the refresh advances itself (between
                # two wraps of its answer) moves past the heads it began at: either reopens the slot for the next pull
                began = (self.generation, heads(run.book))
                await wraps.sync_wraps(run, lent=conn)  # on the inbox's connection, never a second one (HOT-42)
                refreshed.began = began
                key = await load_scope_key(conn, run.sync.storage_key, *slot)
            began_at = None if slot in run.wraps_unsure else refreshed.began
            self._note(run.book, slot, found=key is not None, began=began_at)
            return key

    def _note(self, book: OrgBook, slot: tuple[str, str, int], *, found: bool, began: tuple[int, Heads] | None) -> None:
        """Keep a slot whose key a finished refresh of this pull did not bring with the generation and the slot's log
        state that refresh began at (module docstring: a lower bound of what any wrap of it was judged against, so a
        head that moved since, also during the refresh, reopens the slot); forget it once its key is there. `began` is
        that refresh's of the same pull or fetch, never another one's (`_Refresh.began`); None keeps nothing - no
        refresh, one that raised, or one that left the slot's wrap for later (`Run.wraps_unsure`): the next pull asks
        again."""
        if found:
            self.missing.pop(slot, None)
            return
        if began is None:
            return
        if slot not in self.missing and len(self.missing) >= MAX_SEEN:
            self.missing.clear()
        generation, returned = began
        self.missing[slot] = (generation, judged(book, slot, returned))

    def _unopened(self, item: _Item, header: dict[str, object], *, org: str, scope: str) -> VerifiedEvent | None:
        """An event of an epoch this device holds no key of, or whose body is no object: None, unless a consumer of its
        kind names `unopened` (`dispatch`) - then the event with its verified header and sealed form and no body."""
        if not any(consumer.unopened is not None for consumer in self.consumers_of(str(header["kind"]))):
            return None
        return VerifiedEvent(
            org_id=org,
            scope=scope,
            scope_id=item.scope_id,
            scope_seq=item.scope_seq,
            received_at=item.received_at,
            header=header,
            body={},
            sealed=cast(dict[str, object], item.event),
            opened=False,
        )

    # --- loop --------------------------------------------------------------------------------------------------

    async def wait(self, seconds: float, stopping: asyncio.Event) -> bool:
        """Wait `seconds`, a request or `stopping`; True when only the end of another pull (`rearm`) ended it, so the
        loop waits again with that pull's `next_wait`."""
        sleeper = asyncio.ensure_future(self.context.host.sleep(seconds))
        waiters = {
            asyncio.ensure_future(self.trigger.wait()),
            asyncio.ensure_future(stopping.wait()),
            asyncio.ensure_future(self.rearm.wait()),
            sleeper,
        }
        try:
            await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for waiter in waiters:
                waiter.cancel()
            await asyncio.gather(*waiters, return_exceptions=True)
        slept = sleeper.done() and not sleeper.cancelled()
        return self.rearm.is_set() and not (slept or self.trigger.is_set() or stopping.is_set())

    def _wait_after(self) -> float:
        """The loop's wait after a pull (module docstring): `PERIOD_S` after a pull that neither raised nor left a scope
        blocked by a failing consumer or begin; else `RETRY_FIRST_S` after the first such pull of a series and twice the
        wait before after each further one, at most `PERIOD_S`."""
        if not self.failing:
            self.retry.reset()
            return PERIOD_S
        return self.retry.next()

    async def loop(self, stopping: asyncio.Event) -> None:
        """Pull every `PERIOD_S` and on request until `stopping`; a failed pull is logged and tried again after a wait
        that starts at `RETRY_FIRST_S` and doubles up to `PERIOD_S` (`_wait_after`). A pull another caller started
        ends the wait, which starts again with that pull's `next_wait` (module docstring)."""
        while not stopping.is_set():
            self.trigger.clear()
            try:
                await self.pull_all()
            except Exception as exc:
                self.line(f"pull_failed error={describe(exc)}")
            self.rearm.clear()  # the loop's own pull: its `next_wait` is the wait below
            while await self.wait(self.next_wait, stopping):
                self.rearm.clear()


def wraps_hinted(context: Any) -> None:
    """The hub's `wraps` or `reconcile` hint (`reconcile.hints`) or a (re)connect (`reconcile.connect`): the inbox of
    this daemon, if it has one, asks for the wraps of a missing slot again (module docstring)."""
    inbox = getattr(context, ATTRIBUTE, None)
    if isinstance(inbox, Inbox):
        inbox.new_wraps()


def keys_stored(context: Any) -> None:
    """A wraps run stored at least one key (`reconcile.wraps.sync_wraps`): the inbox of this daemon, if it has one,
    pulls at once (module docstring)."""
    inbox = getattr(context, ATTRIBUTE, None)
    if isinstance(inbox, Inbox):
        inbox.key_arrived()


def hints_lost(context: Any) -> None:
    """The hub's `reconcile` hint, which it also sends for hints of the device it lost (`reconcile.hints`): the inbox of
    this daemon, if it has one, pulls at once, since a lost `events` hint is not sent again (module docstring)."""
    inbox = getattr(context, ATTRIBUTE, None)
    if isinstance(inbox, Inbox):
        inbox.request()


def scopes_added(context: Any, book: OrgBook) -> None:
    """A reconcile run ended (`reconcile.engine.Engine.run_once`): the inbox of this daemon, if it has one, pulls at
    once when the verified logs now give the device a scope its newest pull did not cover (module docstring)."""
    inbox = getattr(context, ATTRIBUTE, None)
    if isinstance(inbox, Inbox) and inbox.pulls and not set(book.pull_scopes()) <= inbox.pulled:
        inbox.request()


def inbox_for(context: Any) -> Inbox | None:
    """The inbox of this daemon with the discovered consumers; None while the device is not enrolled."""
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, Inbox):
        return found
    if context.identity is None:
        return None
    inbox = Inbox(context, consumers(context.host.package))
    setattr(context, ATTRIBUTE, inbox)
    return inbox
