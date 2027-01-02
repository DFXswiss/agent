"""Outbox push to the hub (03-api.md section 6.1, 05-runner.md section 2.3, 04-crypto.md section 5.12).

`Pusher.push_once()` sends one batch: the items after `pushed_origin_seq`, at most 500 items and 4 MiB of request
body. Pacing (KOR-13, ADR-048): a push starts at once when an item is due and no push started within the last
`MIN_INTERVAL_S` (leading edge); otherwise it starts `MIN_INTERVAL_S` after the *start* of the previous push (start to
start), so items written while a push is on the way are collected and leave together with the next one. One push is on
the way at a time (`lock`). The hub's pacer counts arrivals with a token bucket of the same rate and a reserve of
several pushes, so the jitter of the way never costs a `429`. A batch is taken after
that wait, never before it, so items committed meanwhile go with it (PERF-03) and are sealed in the same transaction as
the rest. Before anything is sent the events of the batch are sealed (first attempt) and the sealed bytes are committed,
so every retry sends the same bytes.

Size of a batch (ADR-048, amendment of 2026-12-30). The hub stores at most a few parts of a push and acknowledges
those (`agent_hub.outbox.process`, rule 2), but it reads, checks and hashes every item sent. After an answer that left
items of the batch over, the next batch therefore holds `BATCH_HEADROOM` times what the hub stored, at least
`BATCH_LEAST` items, and once the hub stored such a full batch completely, the next one holds up to 500 again (`_fit`):
a long run of items behind short parts costs one more push. Before, the whole rest went with every push again, so a
push of a device with a backlog cost the most and moved the queue the least. A reseal says nothing about the size and
changes nothing.

One commit per push (HOT-25: each one waits for the disk of the device). The loop (`run`) keeps the position the hub
acknowledged (`_acked`) and stores it in the transaction that seals the next batch, at the end of the interval at the
latest; before, a push of a busy device wrote three times: the batch before the wait, the batch after it and the
acknowledgement. Nothing is confirmed before it is durable: the position only says what the *hub* has stored. A runner
that ends before it is written sends those items again, the hub answers `replayed`, and the position is stored then. A
direct call (`push_once`, `drain`) stores it before it returns, and so does the end of the loop.

An answer that needs a new item (`sync.resync`, `_follow_ups`) is stored at once, the position and the new items in one
transaction: never one without the other. While that transaction fails both stay in memory and the next push stores
them first, unless the store has the position already (only the confirmation of the commit was lost); when the runner
ends before it, the items go again and `replayed` leads to the same new items.

Hedged push (ACC-FINAL, ADR-050): a push still unanswered `hedge_after` seconds after it left is sent once more, with
the same body and a new signature, on another connection of the pool (the first one is busy). The first verified
answer of the two counts and the other request is cancelled; when one of them fails, the other one's answer is
awaited, and when both fail the error of the first request propagates. The hub stores each `origin_seq` once; the
request that did not count may still reach it and is answered `replayed`, or refused without effect when an item of
its batch was stored meanwhile with other bytes (resealed, renumbered). Both requests have ended before `_post`
returns, so no later push reads that answer (ADR-050 sections 2 and 3). `hedge_after` is three times the median
time to an answer of the last 16 answered pushes, at least `HEDGE_MIN_S`: a single push that hangs on a lossy link (a
dropped segment waits for the retransmission timer) no longer holds every later item for half a second, while a hub
that is slow for every push (many busy sessions) is not sent each push twice. At most one copy is sent per
`HEDGE_SPACING_S` (the hub's pacer, ADR-048) and none for a batch above `HEDGE_MAX_BYTES`. `hedge_min=None` turns
hedging off.

Answer handling:

- `acked_through` advances `pushed_origin_seq` (the only way it moves forward); `rejected` items are logged and
  skipped (the hub acknowledged them); `reseal` marks the item to be sealed again with a newer epoch.
- A `rejected` item (HOT-44) is logged `runner.sync item_rejected origin_seq=… item_kind=… error=<code>`, a
  `session_transition` also with `from=<the hub's state> to=<the reported state>` (states of the closed list and codes
  only, never content), raises `runner.alert outbox_item_rejected …` or `runner.alert session_transition_rejected …`
  and counts in `rejected` (the metric `agent_runner_device_outbox_rejected_total` and its alert). For a refused
  `session_transition` the session's full current state follows as a new item, or a refused final one without its nulls
  (`sync.resync`), so a refusal never leaves the hub's state wrong for good. The same follows a `replayed` one that
  names a null: the answer that got lost may have been a refusal. A refused item with a field only a newer hub
  takes follows once more without it, a combined `runtime` item as one item per measurement (`resync.as_before`), behind
  the items already written. The exception is a live state without a null whose
  refusal is lost and that is sent again: the hub keeps its state until the session's next change of state.
- A push that holds a combined `runtime` item says so (`needs`, `resync.NEEDS`). A hub gone back to one that takes no
  such item does not know the field either and refuses the whole push (`400 request_invalid`) without a receipt: no
  item was refused alone, so no lost answer leaves open whether it was charged. The runner then asks for the hub's
  position (`GET /v1/device/state`, `_divide`). A combined item at or below it was stored by the hub that took it: it is
  only compared. One above it is divided (`outbox.divide`): its first measurement goes under its number, and only once
  the hub acknowledged that one do the others follow as new items, in the transaction of the acknowledgement
  (`outbox.follow`).
- A combined item never goes without `needs` where a hub could store it: restored from a backup since it named its
  position, an older hub would refuse the item alone, and a lost answer would leave that open. So the item is compared
  (`_Batch.compare`): alone in a push that ends with a number no outbox reaches (`NEVER`), which the hub refuses as a
  whole. `409 origin_seq_conflict`: another body has the receipt. `409 origin_seq_gap`: none has, and
  `detail.expected` names the hub's position in the same answer. At the item or beyond it, this is the answer
  `replayed` (`_compared`); before it, the hub was restored, and the item goes with `needs` again (`_gap`).
- While the two hubs change places, a push that was still under way may store a combined item behind the position the
  older one named. The first measurement then meets `409 origin_seq_conflict`, found with single items as below. None
  of the others was written yet, so the item gets its combined body back (`outbox.undivide`) and the runner asks
  whether the hub has that one, as below; then nothing follows. All of this stands in the item's row, so a restart
  changes nothing.
- The hub compares a resend only while it has the receipt, and deletes one after an hour, except the receipt at its
  position. So a first measurement answered `replayed` alone proves nothing. A push therefore ends at a divided item,
  and nothing behind it is sent before the hub acknowledged it. The position in the same answer (`acked_through`)
  decides, never one asked for later, since the hub may be restored in between. At the item, its receipt was there and
  compared: the hub has the first measurement, and the others follow. Beyond it, another push stored the item, which
  can only be the one with the combined body: the item gets that body back, counts as acknowledged, and nothing follows.
- A power cut may cost the store the commit that divided an item whose first measurement the hub has. The combined item
  then meets `409 origin_seq_conflict`. Before this is taken for a lost tail, which would charge the measurements again
  under new numbers, the runner asks which body the hub has (`_asked`; the store keeps the combined body): in turn with
  the first measurement and with the combined item, each only compared as above, so no question is ever stored.
  `replayed` by a hub whose position is the item was compared: it has the body that was sent. The combined item is then
  acknowledged; after the first measurement the item is divided and the others follow.
- Any other single answer proves nothing: the hub may delete the receipt between two of them, or be restored, and a late
  push may then store the item. Three answers in a row that agree decide (`_weigh`; the middle one is the other
  body's), when no more than `SERIES_S` lie between the start of each push and the answer to the next: no hub is
  restored in that time, so both are about the same state of it. Else the runner goes on asking, however many slower
  answers agree: no number of them proves that the hub was not restored in between, and the runner has no rule of its
  own that would make them enough (ADR-820). The outbox waits until the hub answers in time again, which the alert on
  its backlog shows. Three conflicts: the hub has a foreign item there, and the conflict is one like any other; the
  hub's position, which the repair needs, must come as soon after the last of them (`position_late`: the runner asks
  on). So must it after the one conflict of an item that is not asked for, which is then sent again under its number.
  A conflict between two `replayed`: the receipt is there, so the hub has the body that was `replayed`. Nothing
  follows (`_taken`), since nobody knows which of the others it has when that is the first measurement. Three
  `replayed`: the receipt is gone and nothing was compared (`_unproven`). When the combined item met a conflict
  (`_met`), alone or as one of several, this ends in a stop (`unproven`): the hub may have charged it or its first
  measurement, or have a foreign item there. The age of the item tells none of these apart, since the hub's clock may
  have been set forward for a while. So an item never gets another number for a receipt that is missing, and nothing
  is left out or charged twice unseen. The same holds for every other item stored by then, as far as the hub's
  position reaches: the stop names them all (`conflict_range`), and the store keeps that position (`outbox.UNPROVEN`):
  the range is open. An item written from then on gets a number behind it. The items of the range go on
  alone: one that is `replayed` is done, whatever its age, and the log names it (`item_unproven`). One the hub proves
  to be foreign moves behind the range (`item_moved`), and with it the later ones the hub does not have and that must
  not go before it (`others`, `outbox._follow_aside`). Such a one the hub may have is only compared, as a combined item
  above (`outbox.follows`): a hub restored to right before it would store it at once. Every other keeps its number,
  also when the hub is restored to a position in the range: then the items go again from there. With no item left, and
  a position of the hub that came in time (`SERIES_S`), the range is closed and the outbox stops, in one commit.
  `outbox.step_range` alone decides all of it. Nothing behind the range is sent before, but for the steps of a start
  (`start_ahead`), which the hub stores under no number: so a hub that is not beyond it has no item under a second
  number, whatever commits the store lost. The table of all states stands in 05-runner.md section 2.3. When the item
  asked for met no conflict, only its receipt is gone, as after any hour without a connection: it
  counts as acknowledged, whatever its age. That holds also when its first measurement met one, which mostly is the
  combined item of a late push; a foreign item there cannot be told from it any more, and the item then stays uncharged.
- The commit that divides an item after `replayed` for its first measurement also ends the question about it. When only
  the confirmation of that commit is lost, the store says whether it happened (`_answered_asked`): the item goes on as a
  divided one, or is asked for again.
- The receipt may also go between a conflict of several items and the next push. So the store keeps the last number of
  such a push (`outbox.NARROWED`) until the conflict is settled: up to it also a later process sends single items and
  asks for a combined one younger than `RECEIPT_S` that is answered `replayed` by a hub beyond it. An older one may have
  lost its receipt long before and counts as acknowledged, and so does one of any other form; the log names each
  (`item_unproven`), since a stop behind it no longer does. An item `replayed` without a conflict that this runner saw
  counts as acknowledged too: a missing receipt alone is no proof against it, since the hub's clock may have been set
  forward and back. After an answered push of this process a conflict asks nothing and is fatal: the store lost nothing
  since then.
- The number of the item that is asked for is stored (`outbox.ASKED`) with whether it met a conflict, so a later process
  asks for it as well, from the beginning. When that write fails, or the one of a conflict of several items, it goes
  with the next batch, before anything else is sent (`_questions`). It holds while the item is the first one
  after `pushed_origin_seq`; a restored hub that no longer has the item and a fatal condition end it. When the process
  ends before that next batch and the receipt goes too, no later process knows of the conflict, and the item stays
  uncharged.
- When a power cut takes the commit that wrote the other measurements after some item behind them was pushed, the
  position lies beyond the item as if the hub had the combined one. Which of the others the hub has cannot be proved, so
  nothing follows: those not pushed before stay uncharged, and none is charged twice. The log line
  `runtime_undivided` names the item.
- The answer to a session's `vm_ready` releases or ends the start that waits for it (`sync.confirm`, ADR-2928).
- `409 origin_seq_gap` rewinds to `detail.expected` and resends from there. When the outbox no longer holds
  `expected` (a hub restored from an export older than the retention of acknowledged items, KOR-10) and the hub's
  `GET /v1/device/state` confirms the position, the stored items from there on are renumbered to follow it and the
  pruned ones are reported lost (`outbox.realign`); pushing goes on. Unconfirmed, the push is retried.
- `409 origin_seq_conflict` after a power cut that cost the store its newest commits (HOT-25: the hub has items the
  store lost, and the store numbered new items the same) is repaired once per process. The hub does not name the
  disputed item, and the store may still hold some items the hub has (identical, answered `replayed`): a conflict on
  a batch of several items therefore switches to single items (`conflict_probe`; `replayed` answers advance
  `pushed_origin_seq` and keep the repair possible) until a single item meets the conflict, which is then the
  disputed one; a `replayed` answer names the hub's position as `acked_through`, which may lie beyond the batch, so
  only the batch counts as acknowledged. When no push of this process was answered with anything but `replayed` yet,
  the disputed item is
  `pushed_origin_seq + 1`, and `GET /v1/device/state` confirms that the hub is at or past it and at most `LOSS_LIMIT`
  items ahead of `pushed_origin_seq`, the runner takes the hub's position (`outbox.adopt_after_loss`: its
  unacknowledged items move behind it, audit `runner.alert` `outbox_conflict_recovered` with the number of lost
  items, log `runner.alert outbox_conflict_recovered pushed=P hub=L lost=N`) and pushes on. Every other conflict is
  real (two devices with one identity: it comes again or after answered pushes; a store from an old backup: far
  behind) and fatal:
  `sync_fatal` is persisted, `runner.sync conflict_fatal reason=<why>` and `runner.alert origin_seq_conflict` are
  logged, the metric flag `fatal` is set and `SyncFatal` stops the `sync` task (sessions keep running; an operator
  clears it).
- Transport errors (unreachable hub, answers that do not verify) and other refusals are retried by `run` with
  backoff 1 s -> 30 s (±20 %); `429` waits for `Retry-After`.

While the hub's position is unknown (fresh or wiped store) `push_once` asks `GET /v1/device/state` for
`last_origin_seq` and adopts it (`outbox.adopt_hub_position`); a device that is not `active` yet sends nothing.

Scope queues (KOR-08, ADR-047): an event that cannot be sealed (no key of the needed epoch, no verified log head)
holds back only its own scope. Before a batch is taken every scope queue whose first item can be sealed now is
released (`runner.sync scope_released`); when the walk over the batch meets an event it cannot seal, that event and
the later items of its scope move into the scope's queue (`runner.sync scope_held`) and the walk starts again, so the
items of other scopes go out at once. Queues of scopes the device may read no more are discarded by the reconcile
step of this area (`sync.reconcile`).

Starts ahead (ADR-048, amendment of 2027-01-01): a start waits until the hub took its `vm_ready` (`sync.confirm`), which
stood behind every older item. While the newest device state names `starts_ahead`, `start_ahead` sends the steps of such
a start, `vm_assigning` and `vm_ready`, at once in a request of their own with `ahead`. They stay in the outbox with
their numbers, go with it as well and are answered `replayed` then: the order of the outbox, the acknowledged position
and every other item are untouched, and a request whose answer is lost costs nothing. The steps after them, up to
`prompt_delivering` or the `failed` of the start, go the same way while the device state names `start_steps_ahead`
(`sync.starts`, `steps_ahead`).

Answers later (ADR-048, amendment of 2027-01-02): a push may wait at the hub behind those of other devices. While the
newest device state names `outbox_answers_later`, every push says that it takes its answer later (`later`). The hub
then answers `{queued: <id>}` when the push is not stored yet, and the runner asks for the answer with that ID every
`ANSWER_ASK_S` until it is there (`_answer_of`). `queued` acknowledges nothing: the push counts as on the way, and only
its own answer moves the position. An ID the hub does not hold any more (it was restarted) fails the push like any
other refusal: the items go again, and those that were stored are `replayed`. A hub gone back to one without the field
refuses the whole push and stores nothing; it goes at once without the field.
"""

from __future__ import annotations

import asyncio
import statistics
import time
from collections import deque
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Any, TextIO

import psycopg

from agent_runner.crypto.errors import CryptoError
from agent_runner.sync import outbox, resync
from agent_runner.sync.backoff import Backoff
from agent_runner.sync.codes import HUB_ERROR_CODES, SESSION_STATES
from agent_runner.sync.confirm import CONFIRMED_BY, Confirmations
from agent_runner.sync.http import HubClient, HubRefusal, HubTransportError, encode_body
from agent_runner.sync.seal import Sealer
from agent_runner.sync.starts import Starts

MAX_ITEMS = 500
MAX_BATCH_BYTES = 4 * 1024 * 1024
BATCH_HEADROOM = 4
"""After a push the hub stored only in part, the next batch holds this many times the stored items: the parts of two
pushes differ in length, so the hub finds enough to store, and what it leaves over stays a small multiple."""
BATCH_LEAST = 32
"""The fewest items such a batch holds, also when the hub stored none (another push held a work VM of the first one)."""
MIN_INTERVAL_S = 0.1
"""Start-to-start push interval (03-api.md section 6.1; the hub's pacer admits this rate with a reserve)."""
HEDGE_MIN_S = 0.15
"""Shortest wait before an unanswered push is sent once more (ADR-050)."""
HEDGE_FACTOR = 3.0
HEDGE_WINDOW = 16
"""The hedge waits `HEDGE_FACTOR` times the median time to an answer of the last `HEDGE_WINDOW` answered pushes."""
HEDGE_SPACING_S = 2.0
"""At most one copy within this time: a hedged push takes longer than the 100 ms interval, so the copies never spend
more of the hub's pacer than the starts they replace (ADR-050)."""
HEDGE_MAX_BYTES = 256 * 1024
"""A larger batch is not copied: its upload alone may outlast the wait and would always be sent twice."""
IDLE_POLL_S = 5.0
WAITING_REMIND_S = 3600.0
"""A scope queue that stays is logged again (`scope_waiting`) at the first push after a start and then hourly."""
OUTBOX_TARGET = "/v1/device/outbox"
ANSWER_TARGET = "/v1/device/outbox/answer"
LATER = "outbox_answers_later"
"""The field of the device state with which a hub says that it takes `later` with a push (`SyncRuntime.take`)."""
ANSWER_ASK_S = 0.25
"""The wait before the runner asks for the answer of a push the hub named with `queued`, each time."""
STATE_TARGET = "/v1/device/state"
CONFLICT = "origin_seq_conflict"
CORRUPT = "outbox_corrupt"
ALERT_STATUSES = frozenset({400, 413})
"""Batch-level refusals that repeat on every retry of the same batch: retried, but each raises `runner.alert`."""
GAP = "origin_seq_gap"
LOSS_LIMIT = MAX_ITEMS
"""The most items a power cut may have taken from the store for a conflict to be repaired (HOT-25): the commits of the
last moments, not the hours of an old backup."""
RECEIPT_S = 1800.0
"""The hub keeps the receipt of an item for an hour. Up to half of it an item without one is asked for while a conflict
of several items is narrowed (`_suspected`): an older one may have lost its receipt long before that conflict."""
FIRST = "first"
"""The question whether the hub has the first measurement of a combined item under its number."""
COMBINED = "combined"
"""The question whether it has the combined item there."""
OTHER = {FIRST: COMBINED, COMBINED: FIRST}
UNPROVEN = "unproven"
"""The log's word for an item whose receipt is gone: one that met no conflict is done (`_taken`), one that met a
conflict stops the outbox (`_stop`)."""
DIFFERS = "conflict"
"""The answer that the hub has another body: its receipt is there."""
MAYBE = "replayed"
"""The answer `replayed` of a hub beyond the item: it has this body, or no receipt any more."""
SERIES_S = 10.0
"""The longest time from the start of a request to the answer of the next one for both to count as being about the same
state of the hub: one that is stopped, restored from a backup and started again is away for longer. At the usual pace
of the pushes it is a fraction of a second; answers that take up to half of it each still decide. However many slower
ones agree, they prove nothing: the runner asks on."""
WITHOUT_POSITION = ("after_answer", "not_contiguous")
"""The reasons of a fatal conflict for which the hub is not asked for its position (`_conflict_reason`)."""
NEVER = 2**53 - 1
"""The highest `origin_seq` of the contract: behind an item that is only compared it makes the hub refuse the push."""
_SAMPLE: dict[str, Any] = {
    "entity_kind": "vm",
    "entity_id": "vm-00000000",
    "ts": "2026-01-01T00:00:00.000Z",
    "cpu_ratio": None,
    "mem_used_bytes": None,
    "mem_limit_bytes": None,
    "disk_used_bytes": None,
    "disk_limit_bytes": None,
    "net_rx_bytes": None,
    "net_tx_bytes": None,
    "uptime_seconds": None,
    "reachable": False,
    "state": "none",
    "free_mem_bytes": None,
}
BEYOND: dict[str, Any] = {"origin_seq": NEVER, "item_kind": "metrics", "body": {"samples": [_SAMPLE]}}
"""The item with that number. No hub stores it, so its body only has to be valid. It is a measurement: for one the hub
neither reads anything ahead nor lets the push wait for its turn at the audit lock, so no answer comes later for it."""
STATUSES = frozenset({"ok", "replayed", "rejected", "reseal"})
AGAIN_NAMES = ("session_id", "placement_id", "vm_id")
"""The ID the log line of a repeated item names (`resync.as_before`): the first of these its body has."""
_ENVELOPE_BYTES = len(encode_body({"items": [], "needs": [resync.NEEDS]}))


def awake_or_not() -> float:
    """Seconds of a clock that goes on while the host sleeps, which `time.monotonic` does not: `CLOCK_BOOTTIME` on
    Linux, `CLOCK_MONOTONIC` on macOS."""
    return time.clock_gettime(getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC))


class SyncFatal(Exception):
    """Pushing must stop until an operator acts (`code` is `origin_seq_conflict` or `origin_seq_gap`)."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class PushOutcome:
    """`sent` items in the batch; `more` when another batch is due at once; `waiting` names why nothing was sent."""

    sent: int = 0
    acked_through: int | None = None
    more: bool = False
    waiting: str | None = None


@dataclass
class _Batch:
    wire: list[dict[str, Any]] = field(default_factory=list)
    epochs: dict[int, int] = field(default_factory=dict)
    divided: int | None = None
    """The number of the divided item the batch ends at, whose other measurements are still to follow
    (`outbox.divide`)."""
    compare: bool = False
    """The batch is one item the hub must only compare, never store (module docstring)."""
    waiting: str | None = None
    unsealable: outbox.StoredItem | None = None


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _state(value: object) -> str:
    """A session state for a log line: only a value of the closed list, else `unknown` (no content in the log)."""
    return value if isinstance(value, str) and value in SESSION_STATES else "unknown"


class Pusher:
    def __init__(
        self,
        *,
        pool: Any,
        client: HubClient,
        storage_key: bytes,
        sealer: Sealer,
        log: TextIO,
        clock: Callable[[], float],
        sleep: Callable[[float], Awaitable[None]],
        backoff: Backoff | None = None,
        max_items: int = MAX_ITEMS,
        max_bytes: int = MAX_BATCH_BYTES,
        min_interval: float = MIN_INTERVAL_S,
        hedge_min: float | None = HEDGE_MIN_S,
        hedge_timer: Callable[[float], Awaitable[None]] = asyncio.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        elapsed: Callable[[], float] = awake_or_not,
    ) -> None:
        self.pool = pool
        self.client = client
        self.storage_key = storage_key
        self.sealer = sealer
        self.log = log
        self.clock = clock
        self.sleep = sleep
        self.backoff = backoff or Backoff()
        self.max_items = max_items
        self.max_bytes = max_bytes
        # the items of the next batch, at most `max_items`: what the hub's last answers say it stores (`_fit`)
        self.batch_items = max_items
        self.min_interval = min_interval
        # the hedge runs on real time even where tests drive `clock`/`sleep`: it races a request on the wire
        self.hedge_min = hedge_min
        self.hedge_timer = hedge_timer
        self.monotonic = monotonic
        self.wall = wall
        # tells whether the hub may have been restored between two answers (`SERIES_S`)
        self.elapsed = elapsed
        # items the hub acknowledged as `rejected` since the daemon started (metric and alert, HOT-44)
        self.rejected = 0
        # whether the hub takes a null model and version of a session transition (`SyncRuntime.take`)
        self.transition_resets = False
        # whether the hub takes the steps of a start ahead of the outbox (`SyncRuntime.take`)
        self.starts_ahead = False
        # whether the hub answers a push before it is stored (`SyncRuntime.take`)
        self.answers_later = False
        # the starts whose later steps go ahead of the outbox as well
        self.starts = Starts(
            states=self._session_states, begun=self._starts_left, send=self.steps_ahead, line=self.line
        )
        # the starts that wait until the hub took their `vm_ready` (ADR-2928)
        self.confirmations = Confirmations(
            lambda: client.request("GET", STATE_TARGET), ahead=self.start_ahead, begun=self.starts.follow
        )
        self._answer_times: deque[float] = deque(maxlen=HEDGE_WINDOW)
        self._last_hedge: float | None = None
        # origin_seq -> refused epoch of items the hub answered with `reseal` (lost on restart: the hub asks again).
        self.reseal: dict[int, int] = {}
        self.fatal: str | None = None
        # an `origin_seq_conflict` may be repaired only before the first answered push of this process, and once
        self.conflict_repairable = True
        # after a conflict on a batch of several items: push single items until one meets it (module docstring)
        self.probe = False
        # the hub said that it has every item up to this one: a combined one of them is only compared (`_walk`)
        self._hub_has = 0
        # the number of the combined item that is asked for, alone in its push, and the question (`_weigh`)
        self._asked: int | None = None
        self._question = FIRST
        # its last answers, at most three, each behind the start of its push and the time it came (`elapsed`)
        self._answers: list[tuple[float, float, str]] = []
        self._begun = 0.0
        # whether the combined item itself met a conflict, or is suspected after one of several items
        self._met = outbox.UNMET
        # the last number of those items that met a conflict together: one of them has it (`outbox.NARROWED`)
        self._narrowed: int | None = None
        # the end of the open range, 0 without one (`outbox.UNPROVEN`), and the hub's position in the last answer about
        # the item asked for
        self._open, self._hub_at = 0, 0
        # whether the store may not have one of the two, because the write failed (`_questions`)
        self._unsaved = False
        # whether what an earlier process left in the store about both was read (`outbox.asked`, `outbox.narrowed`)
        self._asked_read = False
        self.wake = asyncio.Event()
        self.lock = asyncio.Lock()
        self._last_start: float | None = None
        # the position the hub acknowledged that the store does not have yet (`run`; module docstring)
        self._acked: int | None = None
        # session -> (its transition, the hub's answer) that a new item follows; stored with `_acked`, never without
        self._follow_ups: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
        # (kind, body) of the refused items that go once more in another form (`resync.as_before`), stored likewise
        self._again: list[tuple[str, dict[str, Any]]] = []
        # the divided item the hub acknowledged, and whether the hub has its first measurement: then the others follow
        # (`outbox.follow`), else the hub has the combined item (`outbox.undivide`)
        self._rest: tuple[int, bool] | None = None
        # (scope, scope_id) -> clock time the waiting queue was last logged
        self._waiting_logged: dict[tuple[str, str], float] = {}

    def line(self, text: str) -> None:
        self.log.write(f"runner.sync {text}\n")
        self.log.flush()

    def notify(self) -> None:
        """Wake the push loop and the starts that go ahead of it (new items committed, reconnect)."""
        self.wake.set()
        self.starts.notify()

    # --- one batch ---------------------------------------------------------------------------------------------

    async def _fetch_position(self, conn: Any) -> bool:
        state = await self.client.request("GET", STATE_TARGET)
        last = _int(state.get("last_origin_seq"))
        if state.get("state") != "active" or last is None or last < 0:
            self.line(f"position_unavailable state={'active' if state.get('state') == 'active' else 'other'}")
            return False
        if await outbox.adopt_hub_position(conn, self.storage_key, last):
            self.line(f"position_adopted last_origin_seq={last}")
        return True

    async def _wire_body(self, conn: Any, item: outbox.StoredItem, batch: _Batch) -> dict[str, Any] | None:
        if item.item_kind != outbox.EVENT:
            return item.body
        refused = self.reseal.get(item.origin_seq)
        sealed: dict[str, Any] | None = item.sealed
        if sealed is None or refused is not None:
            sealed = await self.sealer.seal(conn, item.body, min_epoch=1 if refused is None else refused + 1)
            if sealed is None:
                batch.unsealable = item
                return None
            await outbox.store_sealed(conn, item.origin_seq, sealed)
            self.reseal.pop(item.origin_seq, None)
        header = sealed["header"]
        assert isinstance(header, dict)
        batch.epochs[item.origin_seq] = int(header["epoch"])
        return {"event": sealed}

    async def _release(self, conn: Any) -> None:
        """Release every scope queue whose first item can be sealed now (it keeps the sealed bytes)."""
        for scope, scope_id, count in await outbox.held_scopes(conn):
            first = await outbox.first_held(conn, self.storage_key, scope, scope_id)
            if first is None:
                continue  # discarded meanwhile
            assert first.item_kind == outbox.EVENT  # a queue starts with the event that could not be sealed
            sealed = await self.sealer.seal(conn, first.body, min_epoch=first.min_epoch)
            if sealed is None:
                self._remind(scope, scope_id, count)
                continue
            self._waiting_logged.pop((scope, scope_id), None)
            released = await outbox.release(conn, self.storage_key, scope, scope_id, first=first.held_id, sealed=sealed)
            await conn.commit()
            self.line(f"scope_released scope={scope} scope_id={scope_id} items={released}")

    def _remind(self, scope: str, scope_id: str, count: int) -> None:
        """Log a queue that still waits: once after a start, then every `WAITING_REMIND_S`."""
        now = self.clock()
        last = self._waiting_logged.get((scope, scope_id))
        if last is None or now - last >= WAITING_REMIND_S:
            self._waiting_logged[(scope, scope_id)] = now
            self.line(f"scope_waiting scope={scope} scope_id={scope_id} items={count}")

    async def _hold(self, conn: Any, item: outbox.StoredItem) -> None:
        """Move an event that cannot be sealed, with the later items of its scope, into the scope's queue."""
        refused = self.reseal.get(item.origin_seq)
        min_epoch = 1 if refused is None else refused + 1
        scope, scope_id, moved = await outbox.hold(conn, self.storage_key, item.origin_seq, min_epoch=min_epoch)
        await conn.commit()
        # the numbers from this item on changed: a refused epoch noted for them belongs to the moved event
        self.reseal = {seq: epoch for seq, epoch in self.reseal.items() if seq < item.origin_seq}
        self._waiting_logged[(scope, scope_id)] = self.clock()
        self.line(f"scope_held scope={scope} scope_id={scope_id} items={moved}")

    async def _walk(self, conn: Any, pushed: int) -> _Batch:
        """Seal and size one batch after `pushed`; stops at the first event that cannot be sealed."""
        batch = _Batch()
        if self._asked != pushed + 1:
            self._asked = None  # its repair was stored, only the confirmation of the commit was lost
        single = self.probe or max(self._narrowed or 0, self._open) > pushed
        items = await outbox.load_batch(conn, self.storage_key, pushed, 1 if single else self.batch_items)
        size = _ENVELOPE_BYTES
        for item in items:
            if batch.wire and item.origin_seq != batch.wire[-1]["origin_seq"] + 1:
                break  # the hub refuses a push with a hole in it; alone the item behind it is answered with a gap
            body = await self._wire_body(conn, item, batch)
            if body is None:
                break
            asked = item.origin_seq == self._asked
            if asked and self._question == FIRST:
                body = resync.per_tick(body)[0]
            had = item.origin_seq <= self._hub_has
            compare = asked or (had and resync.combined(item.item_kind, body))
            if item.origin_seq <= self._open and not compare:
                compare = await outbox.follows(conn, self.storage_key, item)
            if compare and batch.wire:
                break  # it is compared alone
            entry = {"origin_seq": item.origin_seq, "item_kind": item.item_kind, "body": body}
            grow = len(encode_body(entry)) + (1 if batch.wire else 0)
            if batch.wire and size + grow > self.max_bytes:
                break
            batch.wire.append(entry)
            size += grow
            if item.divided:
                batch.divided = item.origin_seq
            batch.compare = compare
            if item.divided or compare:
                break  # nothing behind it goes before its answer (module docstring)
        if not items:
            batch.waiting = "idle"
            self.probe = False
        return batch

    async def _prepare(self) -> tuple[int, _Batch]:
        if self._follow_ups or self._again or self._rest:
            await self._store_acked()  # an earlier try failed: the position never goes without them
        async with self.pool.connection() as conn:
            fatal = await outbox.sync_fatal(conn)
            if fatal is not None:
                self.fatal = fatal
                raise SyncFatal(fatal)
            acked = self._acked
            if acked is not None:
                await outbox.acknowledge(conn, acked)
            pushed = await outbox.pushed_origin_seq(conn)
            if pushed is None:
                if not await self._fetch_position(conn):
                    return 0, _Batch(waiting="position_unknown")
                await conn.commit()
                pushed = await outbox.pushed_origin_seq(conn)
                assert pushed is not None
            await self._questions(conn, pushed)
            try:
                await self._release(conn)
                pushed, batch = await self._next(conn, pushed)
                while batch.unsealable is not None:
                    await self._hold(conn, batch.unsealable)
                    pushed, batch = await self._next(conn, pushed)
            except CryptoError:
                corrupt = True
            else:
                corrupt = False
            if corrupt:
                await conn.rollback()
                raise await self._fail(CORRUPT)
            done = await outbox.range_done(conn, pushed)
        self._acked, self._unsaved = None, False  # committed with the batch
        if done:  # nothing behind the range is sent before it is closed
            asked = self.elapsed()
            hub_last = await self._confirmed_position()
            if self.elapsed() - asked > SERIES_S:
                # the hub may have been restored since it named this position: then the range must not be closed by it
                self.line(f"position_late origin_seq={pushed + 1}")
                raise HubTransportError("position_late")
            await self._step_range(pushed, hub_last)
            return await self._prepare()  # a restored hub gets the items of the range again
        return pushed, batch

    async def _next(self, conn: Any, pushed: int) -> tuple[int, _Batch]:
        """The next batch and the position before it, which passes the numbers without an item in an open range."""
        if self._open:
            pushed = await outbox.skip_hole(conn, pushed)
        return pushed, await self._walk(conn, pushed)

    async def _store_acked(self) -> bool:
        """Store the acknowledged position now, when one waits for the next push's transaction, together with the items
        that follow from the answer (module docstring); True when an item was written. A store failure keeps both in
        memory and propagates. When only the confirmation of the commit was lost, the store has the position and the
        items already: they are not written once more, since a repeated `usage` would count twice."""
        if self._acked is None:
            return False
        lines: list[str] = []
        written = False
        async with self.pool.connection() as conn:
            if self._follow_ups or self._again or self._rest:
                # before the session rows are read: a transition written meanwhile is never followed by an older state;
                # and before the position is: the commit of an earlier try whose answer was lost may still run
                await outbox.order_lock(conn)
            if (await outbox.pushed_origin_seq(conn) or 0) >= self._acked:
                written = bool(self._follow_ups or self._again)
                self._follow_ups, self._again = {}, []
            await outbox.acknowledge(conn, self._acked)
            for session_id, (sent, result) in self._follow_ups.items():
                line, wrote = await self._follow_up(conn, session_id, sent, result)
                lines.append(line)
                written = written or wrote
            for kind, former in self._again:
                await outbox.enqueue(conn, self.storage_key, kind, former)
                bearer = next((name for name in AGAIN_NAMES if name in former), AGAIN_NAMES[0])
                lines.append(f"{kind}_again {bearer}={former.get(bearer)}")
                written = True
            if self._rest is not None:
                seq, first_stored = self._rest
                # the row says whether its rest is still to come, so no earlier try makes it follow twice
                if first_stored:
                    items = await outbox.follow(conn, self.storage_key, seq, resync.per_tick)
                    lines.append(f"runtime_rest origin_seq={seq} items={items}")
                    written = True
                else:
                    await outbox.undivide(conn, self.storage_key, seq)
                    lines.append(f"runtime_undivided origin_seq={seq}")
        self._acked = None
        self._follow_ups, self._again, self._rest = {}, [], None
        for line in lines:
            self.line(line)
        return written

    async def _follow_up(
        self, conn: Any, session_id: str, sent: dict[str, Any], result: dict[str, Any]
    ) -> tuple[str, bool]:
        """Write what follows the hub's answer to one session's transition (`sync.resync`) in the transaction of the
        acknowledgement: `(log line, whether an item was written)`. Data that can never be stored (an ID out of form)
        costs only this session its report, or it would hold the outbox back for good."""
        try:
            async with conn.transaction():
                found = await resync.body(conn, sent, result, self.wall(), self.transition_resets)
                if found is not None:
                    await outbox.enqueue(conn, self.storage_key, resync.SESSION_TRANSITION, found)
        except (psycopg.DataError, ValueError) as error:
            return f"resync_failed session_id={session_id} error={type(error).__name__}", False
        if found is None:
            return f"resync_skipped session_id={session_id}", False
        return f"resync session_id={session_id} state={_state(found['state'])}", True

    async def _rate_limit(self) -> bool:
        """Wait until `min_interval` after the start of the previous push (nothing when that has passed: a push that
        took longer than the interval is followed at once). False without a wait when nothing is left to do then."""
        if self._last_start is not None:
            due = self._last_start + self.min_interval - self.clock()
            if due > 0:
                if self._acked is None and not await self._due():
                    return False
                await self.sleep(due)
        return True

    async def _due(self) -> bool:
        """Whether the next transaction has anything to do; a read, so a quiet device does not wait for nothing."""
        async with self.pool.connection() as conn:
            return await outbox.due(conn)

    async def _fail(self, code: str) -> SyncFatal:
        """Stop until an operator clears the marker. That settles every question; an open range stays."""
        self.fatal = code
        # the store has both (`_questions`) and is read again once the marker is cleared, also for the flush when this
        # process ends, and when only the confirmation of this commit is lost
        self._asked = self._narrowed = None
        self._asked_read, self._unsaved = False, False
        self._answers = []
        async with self.pool.connection() as conn:
            if self._acked is not None:
                await outbox.acknowledge(conn, self._acked)
            await outbox.set_state(conn, outbox.FATAL, code)
            await outbox.settle(conn)
        self._acked = None
        self.line(f"alert code={code}")
        self.log.write(f"runner.alert {code}\n")
        self.log.flush()
        return SyncFatal(code)

    async def _keep_open(self, first: int) -> None:
        """Log and keep which items nothing proves anything about: from `first` to the last one written so far, as far
        as the hub's position reaches; an item written later gets a number behind that (`outbox.UNPROVEN`). Logged
        before the commit, whose confirmation may get lost: then the store is read again (`_questions`)."""
        self._asked_read = False
        async with self.pool.connection() as conn:
            await outbox.order_lock(conn)  # an item written meanwhile is named or gets a number behind the range
            await self._name(conn, first, self._hub_at)
            await outbox.set_unproven(conn, self._hub_at)
        self._asked_read, self._open = True, self._hub_at

    async def _name(self, conn: Any, first: int, hub: int) -> None:
        """The log line with the items from `first` to the hub's position."""
        found = await outbox.kinds(conn, first, hub)
        through = first
        for _kind, _count, highest in found:
            through = max(through, highest)
        items = ",".join(f"{kind}:{count}" for kind, count, _highest in found)
        self.line(f"conflict_range from={first} to={through} hub={hub} items={items}")

    def _body(self, batch: _Batch) -> dict[str, Any]:
        """The request body of a batch: with `needs` when it holds a combined item, or in a form no hub stores when its
        item is only compared (module docstring)."""
        if batch.compare:
            return {"items": [*batch.wire, BEYOND]}
        needs = any(resync.combined(entry["item_kind"], entry["body"]) for entry in batch.wire)
        return {"items": batch.wire} | ({"needs": [resync.NEEDS]} if needs else {})

    @staticmethod
    def _compared(refusal: HubRefusal, batch: _Batch) -> dict[str, object] | None:
        """The answer `replayed` with the hub's position, as the refusal of a compared item gives it; None for any
        other refusal, also of a restored hub that no longer has the item."""
        expected, number = _int(refusal.detail.get("expected")), batch.wire[0]["origin_seq"]
        if not batch.compare or refusal.code != GAP or expected is None or expected <= number:
            return None
        return {"acked_through": expected - 1, "results": [{"origin_seq": number, "status": "replayed"}]}

    async def _divide(self) -> PushOutcome:
        """The hub takes no combined item and stored nothing of the push (module docstring): divide those it does not
        have. Its own position says which; unconfirmed, the push is retried."""
        state = await self.client.request("GET", STATE_TARGET)
        last = _int(state.get("last_origin_seq"))
        if state.get("state") != "active" or last is None:
            self.line("divide_unconfirmed")
            raise HubTransportError("position_unconfirmed")
        divided = await self._divide_stored(last)
        self._hub_has = last
        self.line(f"runtime_divided hub={last} items={divided}")
        return PushOutcome(more=True)

    async def _divide_stored(self, hub_last: int, only: int | None = None) -> int:
        async with self.pool.connection() as conn:
            try:
                return await outbox.divide(conn, self.storage_key, resync.RUNTIME, hub_last, resync.per_tick, only=only)
            except CryptoError:
                await conn.rollback()
        raise await self._fail(CORRUPT)

    async def _ask(self, pushed: int, origin_seq: int, body: str, answer: str, met: str) -> PushOutcome:
        """Ask which body of a combined item the hub has under its number (module docstring), after its `answer` to this
        one. The number is stored, so a later process asks as well: the hub may have deleted the receipt by then. This
        one knows it before, so it asks also when the store fails."""
        self._asked, self._question, self._answers = origin_seq, body, []
        await self._remember(origin_seq, met)
        return await self._weigh(pushed, origin_seq, answer)

    async def _remember(self, origin_seq: int, met: str) -> None:
        self._met, self._unsaved = met, True
        async with self.pool.connection() as conn:
            await outbox.set_asked(conn, origin_seq, met)
        self._unsaved = False

    async def _questions(self, conn: Any, pushed: int) -> None:
        """Read once what an earlier process left about an item in conflict, and write in the transaction of the batch
        what this one could not store before (`_unsaved`): nothing is sent until a later process knows it as well."""
        if not self._asked_read:
            left, self._narrowed = await outbox.asked(conn, pushed), await outbox.narrowed(conn, pushed)
            self._open = await outbox.unproven(conn)
            self._asked_read = True  # only now: a failed read is repeated
            if left is not None:
                self._asked, self._met = left
        if self._unsaved and self._asked == pushed + 1:
            await outbox.set_asked(conn, self._asked, self._met)
        if self._unsaved and self._narrowed is not None:
            await outbox.set_narrowed(conn, self._narrowed)

    async def _weigh(self, pushed: int, origin_seq: int, answer: str) -> PushOutcome:
        """The next step after `answer` to the open question (module docstring): three answers in a row that agree
        settle it, when they are about the same state of the hub (`SERIES_S`), else the other body is asked for."""
        came = self.elapsed()
        if answer == DIFFERS and self._question == COMBINED and self._met != outbox.MET:
            await self._remember(origin_seq, outbox.MET)
        self._answers = [*self._answers[-2:], (self._begun, came, answer)]
        body, self._question = self._question, OTHER[self._question]
        given = [one for _begun, _came, one in self._answers]
        near = all(later[1] - one[0] <= SERIES_S for one, later in pairwise(self._answers))
        if len(given) == 3 and given[0] == answer and near:
            if given[1] == answer:
                return await (self._repair(pushed, origin_seq) if answer == DIFFERS else self._unproven(origin_seq))
            if answer == MAYBE:
                return self._taken(origin_seq, body)
        self.line(f"runtime_asked origin_seq={origin_seq} question={self._question}")
        return PushOutcome(more=True)

    async def _answered_asked(
        self, pushed: int, batch: _Batch, replayed: bool, position: int
    ) -> PushOutcome | tuple[int, bool] | None:
        """What the hub's answer to a batch says about a combined item that is asked for (module docstring): the next
        step, `(its number, True)` when its other measurements follow, or None for an answer like any other.
        `position`: the hub's, as the answer names it."""
        number = batch.wire[0]["origin_seq"]
        if self._asked is None:
            return await self._suspected(pushed, batch, position) if replayed else None
        if replayed and position > number:
            self._hub_at = position
            return await self._weigh(pushed, number, MAYBE)
        if self._question == COMBINED:
            return None  # the hub has the combined item
        # should only the confirmation of the next commit get lost, the store says whether the item is still asked for
        self._asked, self._asked_read = None, False
        await self._divide_stored(number - 1, number)  # what the lost commit had written
        self._asked_read = True
        return number, True

    async def _suspected(self, pushed: int, batch: _Batch, position: int) -> PushOutcome | None:
        """Whether a `replayed` item may be the one of several that met a conflict, its receipt deleted since (module
        docstring): the next step for a young combined one below the hub's `position`, else None, and the log names the
        item. One of an open range is done and named as well."""
        entry = batch.wire[0]  # alone in its push while a conflict is narrowed (`_walk`)
        number = entry["origin_seq"]
        if number >= position:
            return None  # the receipt at the hub's position is never deleted
        if number > self._open:
            if number > (self._narrowed or 0):
                return None
            # an item old enough may have lost its receipt long before: it is `replayed` like any other
            if resync.combined(entry["item_kind"], entry["body"]) and await self._young(number):
                return await self._ask(pushed, number, COMBINED, MAYBE, outbox.SUSPECTED)
        self.line(f"item_unproven origin_seq={number} item_kind={entry['item_kind']}")
        return None

    async def _narrow(self, last: int | None) -> None:
        """Keep in the store that one of the items up to `last` met a conflict, or that this is settled. While the
        store fails, this process goes on as if one did."""
        self._narrowed, self._unsaved = last or self._narrowed, True
        async with self.pool.connection() as conn:
            await outbox.set_narrowed(conn, last)
        self._narrowed, self._unsaved = last, False

    async def _end_narrowing(self, replayed: bool) -> None:
        """Once the hub stored something of this process, an earlier conflict of several items is settled. An open range
        is not: that the hub stores one of its items, restored to right before it, says nothing of the others."""
        if not replayed and self._narrowed is not None:
            await self._narrow(None)

    def _taken(self, origin_seq: int, body: str) -> PushOutcome:
        """The hub has `body`: the combined item, or its first measurement and nobody knows which others, or an item
        without a conflict whose receipt is gone (`UNPROVEN`). It counts as acknowledged and nothing follows (module
        docstring)."""
        self._asked, self._acked = None, origin_seq
        self.line(f"runtime_taken origin_seq={origin_seq} as={body}")
        return PushOutcome(sent=1, acked_through=origin_seq, more=True)

    async def _unproven(self, origin_seq: int) -> PushOutcome:
        """The hub deleted the receipt of the item before it said which one it is (module docstring)."""
        if self._met != outbox.UNMET and origin_seq > self._open:
            await self._keep_open(origin_seq)
        if origin_seq <= self._open:
            self.line(f"item_unproven origin_seq={origin_seq} item_kind={resync.RUNTIME}")
        return self._taken(origin_seq, UNPROVEN)

    async def _stop(self, reason: str) -> SyncFatal:
        """A conflict nothing settles: the outbox stops for an operator (`_fail`)."""
        self.line(f"conflict_fatal reason={reason}")
        return await self._fail(CONFLICT)

    async def _young(self, origin_seq: int) -> bool:
        """Whether the hub, had it taken the item, should still have its receipt (`RECEIPT_S`)."""
        async with self.pool.connection() as conn:
            return await outbox.written_within(conn, origin_seq, RECEIPT_S)

    async def _undivide(self, pushed: int, origin_seq: int) -> PushOutcome:
        """The hub holds another body under the number of a divided item (module docstring): give the item back the one
        it had and ask whether the hub has that one."""
        async with self.pool.connection() as conn:
            await outbox.undivide(conn, self.storage_key, origin_seq)
        self.line(f"runtime_undivided origin_seq={origin_seq}")
        return await self._ask(pushed, origin_seq, FIRST, DIFFERS, outbox.UNMET)

    async def _gap(self, refusal: HubRefusal, pushed: int) -> PushOutcome:
        expected = _int(refusal.detail.get("expected"))
        missing: int | None = None
        self._answers = []  # they were about the hub before it was restored
        if self._open and expected is not None and 1 <= expected <= self._open:
            if await self._confirmed_position() != expected - 1:
                raise HubTransportError("position_unconfirmed")
            await self._step_range(pushed, expected - 1)
            return PushOutcome(more=True)
        self._asked_read = False  # when only the confirmation of a commit is lost, the store is read again
        async with self.pool.connection() as conn:
            last = await outbox.last_origin_seq(conn)
            if expected is None or not 1 <= expected <= last + 1:
                fatal = True
            elif expected > last or await outbox.stored(conn, expected):
                fatal = False
                await outbox.rewind(conn, expected)
            else:
                fatal, missing = False, expected
        if fatal:
            raise await self._fail(GAP)
        # the hub was restored: what it held may be gone
        self._asked, self._narrowed, self._hub_has = None, None, 0
        if missing is not None:
            return await self._realign(missing)
        self.line(f"gap pushed={pushed} expected={expected}")
        return PushOutcome(more=True)

    async def _realign(self, expected: int) -> PushOutcome:
        """The hub asks for an item that was pruned (KOR-10). One refusal is not enough to give items up: the hub's
        own position (`GET /v1/device/state`) must confirm it (`last_origin_seq == expected - 1`), else the push is
        retried like a transport error."""
        state = await self.client.request("GET", STATE_TARGET)
        if state.get("state") != "active" or _int(state.get("last_origin_seq")) != expected - 1:
            self.line(f"gap_unconfirmed expected={expected}")
            raise HubTransportError("position_unconfirmed")
        async with self.pool.connection() as conn:
            try:
                lost = await outbox.realign(conn, self.storage_key, expected)
            except CryptoError:
                await conn.rollback()
                corrupt = True
            else:
                corrupt = False
        if corrupt:
            raise await self._fail(CORRUPT)
        # numbers from `expected` on moved: a pending reseal named an item that has another number now
        self.reseal.clear()
        if lost is not None:
            self.log.write(f"runner.alert {outbox.LOST_ALERT} expected={expected} lost={lost}\n")
            self.log.flush()
        return PushOutcome(more=True)

    async def _conflict(self, pushed: int, batch: _Batch) -> PushOutcome:
        """`origin_seq_conflict` for `batch`: narrowed to a single item, repaired when that is a divided one, a combined
        one that was divided before, or a lost tail, else fatal."""
        entry = batch.wire[0]
        first = entry["origin_seq"]
        if self._asked == first:  # alone in its batch (`_walk`)
            return await self._weigh(pushed, first, DIFFERS)
        divided = batch.divided is not None
        if len(batch.wire) > 1 and (divided or (self.conflict_repairable and first == pushed + 1)):
            self.probe = True
            # a divided item, always the last one, finds out by itself whether the conflict is its own (`_undivide`)
            await self._narrow(batch.wire[-2 if divided else -1]["origin_seq"])
            self.line(f"conflict_probe pushed={pushed} items={len(batch.wire)}")
            return PushOutcome(more=True)
        if divided:
            return await self._undivide(pushed, first)
        # with a hole before it, a question about the item would not hold (`_walk`), and nothing repairs the conflict
        asks = first == pushed + 1 and (self.conflict_repairable or self._open)
        if asks and resync.combined(entry["item_kind"], entry["body"]):
            return await self._ask(pushed, first, COMBINED, DIFFERS, outbox.MET)
        return await self._repair(pushed, first)

    async def _repair(self, pushed: int, first: int) -> PushOutcome:
        """The hub has a foreign item under the number `first`: repaired when it is a lost tail, else fatal."""
        self.probe = False
        reason, hub_last = await self._conflict_reason(pushed, first)
        if reason not in WITHOUT_POSITION and self.elapsed() - self._begun > SERIES_S:
            # whatever the item is, the hub may have been restored since its last answer, and may have taken the item
            # from a late push: the item is sent again under its number
            self.line(f"position_late origin_seq={first}")
            return PushOutcome(more=True)
        if reason is None and self._open:
            await self._step_range(pushed, hub_last, foreign=True)
            return PushOutcome(more=True)
        if reason is None:
            async with self.pool.connection() as conn:
                try:
                    lost = await outbox.adopt_after_loss(conn, self.storage_key, hub_last)
                except CryptoError:
                    await conn.rollback()
                    lost, corrupt = None, True
                else:
                    corrupt = False
            if corrupt:
                raise await self._fail(CORRUPT)
            reason = "not_contiguous" if lost is None else None
        if reason is not None:
            raise await self._stop(reason)
        self.conflict_repairable = False
        self._asked, self._narrowed = None, None
        self.reseal.clear()  # numbers moved: a pending reseal named an item that has another number now
        self.log.write(f"runner.alert {outbox.CONFLICT_ALERT} pushed={pushed} hub={hub_last} lost={lost}\n")
        self.log.flush()
        return PushOutcome(more=True)

    async def _step_range(self, pushed: int, hub_last: int, *, foreign: bool = False) -> None:
        """Take the open range one step further; what becomes of each item `outbox.step_range` decides alone. Once the
        range is closed the outbox stops for an operator."""
        self._asked_read = False  # when only the confirmation of the commit is lost, the store is read again
        async with self.pool.connection() as conn:
            await outbox.order_lock(conn)
            if hub_last > self._open:
                await self._name(conn, pushed + 1, hub_last)
            before = await outbox.behind(conn)
            try:
                closed, found = await outbox.step_range(conn, self.storage_key, hub_last, foreign=foreign)
                others = await outbox.behind(conn) - before - foreign
            except CryptoError:
                await conn.rollback()
                corrupt = True
            else:
                corrupt = False
        if corrupt:
            raise await self._fail(CORRUPT)
        if closed:
            raise await self._stop(UNPROVEN)
        self._asked, self._narrowed, self._answers = None, None, []
        self.reseal.clear()  # a pending reseal may name an item that has another number now
        along = f" others={others}" if others else ""
        if foreign:
            self.line(f"item_moved origin_seq={pushed + 1} to={found}{along}")
            return
        self._hub_has = 0  # the hub was restored
        self.line(f"range_again from={hub_last + 1} filled={found}{along}")
        if found:
            self.log.write(f"runner.alert {outbox.LOST_ALERT} expected={hub_last + 1} lost={found}\n")
            self.log.flush()

    async def _confirmed_position(self) -> int:
        """The hub's position now; without it the push is retried."""
        state = await self.client.request("GET", STATE_TARGET)
        last = _int(state.get("last_origin_seq"))
        if state.get("state") != "active" or last is None:
            self.line("conflict_unconfirmed")
            raise HubTransportError("position_unconfirmed")
        return last

    async def _conflict_reason(self, pushed: int, first: int) -> tuple[str | None, int]:
        """Why the conflict cannot be a lost tail (None when it may be) and the hub's confirmed position."""
        if not self.conflict_repairable and not self._open:  # with a range open the outbox stops anyway
            return WITHOUT_POSITION[0], 0
        if first != pushed + 1:
            return WITHOUT_POSITION[1], 0
        last = await self._confirmed_position()
        if last < first:
            return "hub_behind", last
        if last - pushed > LOSS_LIMIT and not self._open:
            return "too_far", last
        return None, last

    async def push_once(self) -> PushOutcome:
        """Send at most one batch and store the position the hub acknowledged; see the module docstring for the answer
        handling."""
        async with self.lock:
            outcome = await self._push()
            await self._store_acked()
            return outcome

    async def _push(self) -> PushOutcome:
        """`push_once` under the lock, which leaves the acknowledged position to the caller (`_acked`)."""
        if not await self._rate_limit():
            self.probe = False
            return PushOutcome(waiting="idle")
        # taken after the wait: items committed meanwhile go out now, not one interval later (PERF-03)
        pushed, batch = await self._prepare()
        if not batch.wire:
            return PushOutcome(waiting=batch.waiting)
        self._last_start, self._begun = self.clock(), self.elapsed()
        body = self._body(batch)
        try:
            answer = await self._answer_of(self._post, body)
        except HubRefusal as refusal:
            compared = self._compared(refusal, batch)
            if compared is None:
                if "needs" in body and (refusal.status, refusal.code) == (400, resync.SCHEMA_REFUSAL):
                    return await self._divide()
                if refusal.code == CONFLICT:
                    return await self._conflict(pushed, batch)
                if refusal.code == GAP:
                    return await self._gap(refusal, pushed)
                raise
            answer = compared
        return await self._apply(answer, pushed, batch)

    async def _answer_of(
        self, send: Callable[[dict[str, Any]], Awaitable[dict[str, object]]], body: dict[str, Any]
    ) -> dict[str, object]:
        """The answer of the push `send(body)`, asked for while the hub has not stored it yet (module docstring)."""
        later = self.answers_later
        try:
            answer = await send(body | {"later": True} if later else body)
        except HubRefusal as refusal:
            if not later or (refusal.status, refusal.code) != (400, resync.SCHEMA_REFUSAL):
                raise
            # a hub without the field, or the refusal is about the rest of the body and comes again
            self.answers_later = False
            answer = await send(body)
        while "queued" in answer:
            await self.sleep(ANSWER_ASK_S)
            answer = await self.client.request("POST", ANSWER_TARGET, {"push": answer["queued"]})
        return answer

    def hedge_after(self) -> float | None:
        """Seconds an unanswered push waits before it is sent once more; None when hedging is off."""
        if self.hedge_min is None:
            return None
        if not self._answer_times:
            return self.hedge_min
        return max(self.hedge_min, HEDGE_FACTOR * statistics.median(self._answer_times))

    def _may_hedge(self, body: dict[str, Any], started: float) -> bool:
        if len(encode_body(body)) > HEDGE_MAX_BYTES:
            return False
        return self._last_hedge is None or started - self._last_hedge >= HEDGE_SPACING_S

    async def _post(self, body: dict[str, Any]) -> dict[str, object]:
        """POST one batch; sent once more when the answer is late (module docstring)."""
        started = self.monotonic()
        after = self.hedge_after() if self._may_hedge(body, started) else None
        first: asyncio.Future[dict[str, object]] = asyncio.ensure_future(
            self.client.request("POST", OUTBOX_TARGET, body)
        )
        requests = [first]
        tasks: list[asyncio.Future[Any]] = [first]
        try:
            if after is not None:
                timer: asyncio.Future[Any] = asyncio.ensure_future(self.hedge_timer(after))
                tasks.append(timer)
                await asyncio.wait((first, timer), return_when=asyncio.FIRST_COMPLETED)
                if not first.done():
                    self._last_hedge = self.monotonic()
                    self.line(f"push_hedged after_ms={round(after * 1000)}")
                    second = asyncio.ensure_future(self.client.request("POST", OUTBOX_TARGET, body))
                    requests.append(second)
                    tasks.append(second)
            answer = await (self._first_answer(requests) if len(requests) > 1 else first)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        self._answer_times.append(self.monotonic() - started)
        return answer

    @staticmethod
    async def _first_answer(requests: list[asyncio.Future[dict[str, object]]]) -> dict[str, object]:
        """The first answer of the requests; when all fail, the error of the first request."""
        pending: set[asyncio.Future[dict[str, object]]] = set(requests)
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for task in requests:
                if task in done and task.exception() is None:
                    return task.result()
        return requests[0].result()  # raises the first request's error

    async def _apply(self, answer: dict[str, object], pushed: int, batch: _Batch) -> PushOutcome:
        first, last = batch.wire[0]["origin_seq"], batch.wire[-1]["origin_seq"]
        acked = _int(answer.get("acked_through"))
        results = answer.get("results")
        if acked is None or acked < pushed or not isinstance(results, list):
            raise HubTransportError("response_invalid")
        replayed = bool(results) and all(isinstance(r, dict) and r.get("status") == "replayed" for r in results)
        if acked > last and not replayed:
            raise HubTransportError("response_invalid")
        # a batch the hub had already: it names its own position, which may lie beyond what the store still holds after
        # a power cut (HOT-25); only the batch counts as acknowledged
        position, acked = acked, min(acked, last)
        rest = await self._answered_asked(pushed, batch, replayed, position) if acked == last else None
        if isinstance(rest, PushOutcome):
            return rest
        if rest is None and batch.divided is not None and batch.divided <= acked:
            rest = batch.divided, position == acked  # beyond it, the hub has the combined item (module docstring)
        resealed = False
        follow_ups: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
        again: list[tuple[str, dict[str, Any]]] = []
        for result in results:
            seq = _int(result.get("origin_seq")) if isinstance(result, dict) else None
            if seq is None or not first <= seq <= last:
                raise HubTransportError("response_invalid")
            status = result.get("status")
            if status not in STATUSES or (status == "reseal" and seq != acked + 1):
                raise HubTransportError("response_invalid")
            entry = batch.wire[seq - first]
            self._confirm(entry, result)
            if entry["item_kind"] == resync.SESSION_TRANSITION and seq <= acked:
                self._keep(follow_ups, entry["body"], result)
            former = resync.as_before(entry["item_kind"], entry["body"], result) if seq <= acked else []
            again += [(entry["item_kind"], body) for body in former]
            if status == "rejected":
                self._rejected(seq, entry, result)
            elif status == "reseal" and seq in batch.epochs:
                self.reseal[seq] = batch.epochs[seq]
                resealed = True
                self.line(f"reseal origin_seq={seq} epoch={batch.epochs[seq]}")
        if not replayed:
            # the hub stored something of this process: a later conflict is real; single items end
            self.conflict_repairable = self.probe = False
        if not resealed:
            self._fit(len(batch.wire), acked - pushed)
        self._acked = acked if acked > pushed else None
        # an acknowledged conflict is settled; a renumbering may give the number to another item
        self._asked = None if acked > pushed else self._asked
        self._follow_ups, self._again = follow_ups, again
        self._rest = rest
        reported = await self._store_acked() if follow_ups or again or rest else False
        await self._end_narrowing(replayed)  # last, so a failure of the store loses nothing of the answer
        more = resealed or reported or (acked > pushed and batch.waiting is None)
        return PushOutcome(sent=len(batch.wire), acked_through=acked, more=more)

    def _fit(self, sent: int, stored: int) -> None:
        """Size the next batch by what the hub stored of this one (module docstring). A batch smaller than the size
        that was stored completely says nothing: the queue was short, or its bytes were at their limit."""
        if stored < sent:
            self.batch_items = min(self.max_items, max(BATCH_LEAST, BATCH_HEADROOM * stored))
        elif sent >= self.batch_items:
            self.batch_items = self.max_items

    def _confirm(self, entry: dict[str, Any], result: dict[str, Any]) -> None:
        """Tell a waiting start how the hub answered its `vm_ready` (`agent_runner.sync.confirm`)."""
        body = entry["body"]
        if entry["item_kind"] == resync.SESSION_TRANSITION and body.get("state") == CONFIRMED_BY:
            self.confirmations.answered(str(body.get("session_id")), str(result["status"]), result.get("state"))

    async def start_ahead(self, session_id: str) -> None:
        """Send the steps of a start that waits for the hub before the items in front of them (module docstring), on a
        request of its own beside the push that is on the way. The outbox stays as it is and nothing is stored here:
        without a usable answer the start waits for the outbox, or for the next call."""
        if not self.starts_ahead or self.fatal is not None:
            return
        try:
            async with self.pool.connection() as conn:
                pushed = await outbox.pushed_origin_seq(conn)
                if pushed is None:
                    return
                after = max(pushed, self._acked or 0)
                items = await outbox.starting(conn, self.storage_key, after, session_id)
            if items:
                await self._send_ahead(session_id, items)
        except (HubRefusal, HubTransportError, psycopg.Error, CryptoError) as error:
            self._ahead_failed(session_id, error)

    async def steps_ahead(self, session_id: str) -> bool:
        """Send the steps of a start the hub has not acknowledged (`outbox.passing`) before the items in front of them
        (`agent_runner.sync.starts`), like `start_ahead`. Nothing is sent when the hub has them
        all, or when they are the very next items of the outbox: then the next push brings them. False when they have to
        go again: without a usable answer, and while the position is not known."""
        if self.fatal is not None:
            return False
        try:
            async with self.pool.connection() as conn:
                pushed = await outbox.pushed_origin_seq(conn)
                if pushed is None:
                    return False
                after = max(pushed, self._acked or 0)
                items = await outbox.start_steps(conn, self.storage_key, after, session_id)
            if items and items[-1].origin_seq > after + len(items):
                await self._send_ahead(session_id, items)
        except (HubRefusal, HubTransportError, psycopg.Error, CryptoError) as error:
            self._ahead_failed(session_id, error)
            return False
        return True

    async def _starts_left(self) -> list[str] | None:
        """The starts whose steps wait in the outbox (`outbox.begun`); None while the position is not known."""
        async with self.pool.connection() as conn:
            pushed = await outbox.pushed_origin_seq(conn)
            if pushed is None:
                return None
            return await outbox.begun(conn, self.storage_key, max(pushed, self._acked or 0))

    async def _session_states(self, session_ids: Collection[str]) -> dict[str, str]:
        async with self.pool.connection() as conn:
            return await outbox.session_states(conn, list(session_ids))

    def _ahead_failed(self, session_id: str, error: Exception) -> None:
        code = error.code if isinstance(error, HubRefusal) else type(error).__name__
        self.line(f"start_ahead_failed session_id={session_id} error={code}")

    async def _send_ahead(self, session_id: str, items: list[outbox.StoredItem]) -> None:
        """One request with `ahead`; its answer is checked whole before any of it counts."""
        wire: list[dict[str, Any]] = [
            {"origin_seq": item.origin_seq, "item_kind": item.item_kind, "body": item.body} for item in items
        ]
        answer = await self._answer_of(
            lambda body: self.client.request("POST", OUTBOX_TARGET, body), {"items": wire, "ahead": True}
        )
        results = answer.get("results")
        if not isinstance(results, list) or len(results) != len(wire):
            raise HubTransportError("response_invalid")
        for entry, result in zip(wire, results, strict=True):
            if (
                not isinstance(result, dict)
                or result.get("origin_seq") != entry["origin_seq"]
                or result.get("status") not in STATUSES - {"reseal"}
            ):
                raise HubTransportError("response_invalid")
        self.line(f"start_ahead session_id={session_id} items={len(wire)} status={results[-1]['status']}")
        for entry, result in zip(wire, results, strict=True):
            self._confirm(entry, result)

    @staticmethod
    def _keep(
        follow_ups: dict[str, tuple[dict[str, Any], dict[str, Any]]], sent: dict[str, Any], result: dict[str, Any]
    ) -> None:
        """Keep a transition whose answer a new item follows (`sync.resync`): one per session, the newest, except that a
        final one with a null stays (`resync.body` checks the ID)."""
        session_id = str(sent.get("session_id"))
        kept = follow_ups.get(session_id)
        if resync.follows(sent, result) and (kept is None or not resync.stays(kept[0])):
            follow_ups[session_id] = (sent, result)

    def _rejected(self, seq: int, entry: dict[str, Any], result: dict[str, Any]) -> None:
        """Log a rejected item with its kind and code - a session transition also with the hub's state (`from`) and
        the reported one (`to`), states and codes only - and raise the alert (HOT-44)."""
        self.rejected += 1
        kind = entry["item_kind"]
        error = result.get("error")
        code = error if isinstance(error, str) and error in HUB_ERROR_CODES else "invalid"
        if kind != resync.SESSION_TRANSITION:
            self.line(f"item_rejected origin_seq={seq} item_kind={kind} error={code}")
            self._alert(f"outbox_item_rejected origin_seq={seq} item_kind={kind} error={code}")
            return
        body = entry["body"]
        hub_state, state = _state(result.get("state")), _state(body.get("state"))
        self.line(f"item_rejected origin_seq={seq} item_kind={kind} error={code} from={hub_state} to={state}")
        self._alert(f"session_transition_rejected origin_seq={seq} from={hub_state} to={state} error={code}")

    def _alert(self, text: str) -> None:
        self.log.write(f"runner.alert {text}\n")
        self.log.flush()

    # --- loop ----------------------------------------------------------------------------------------------------

    async def drain(self) -> PushOutcome:
        """Push until nothing more is due at once (reconnect order, shutdown flush); errors propagate."""
        outcome = await self.push_once()
        while outcome.more:
            outcome = await self.push_once()
        return outcome

    async def _wait(self, delay: float | None) -> None:
        """Until `notify()` or `delay` seconds (`IDLE_POLL_S` when None)."""
        waiter = asyncio.ensure_future(self.wake.wait())
        sleeper = asyncio.ensure_future(self.sleep(IDLE_POLL_S if delay is None else delay))
        try:
            await asyncio.wait({waiter, sleeper}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            waiter.cancel()
            sleeper.cancel()
            await asyncio.gather(waiter, sleeper, return_exceptions=True)

    async def run(self, stopping: asyncio.Event) -> None:
        """Push whenever items are due until `stopping`; returns on `SyncFatal` after logging it. After a refused or
        failed push the loop waits the whole `Retry-After` or backoff: new items (`notify()`) end only the idle wait
        (KOR-13; a reconnect drains on its own, `agent_runner.sync.ws`). The position the hub acknowledged goes with
        the next transaction (module docstring), so the loop waits for new items only when none is left to store."""
        starts = asyncio.ensure_future(self.starts.run())
        try:
            await self._run(stopping)
        finally:
            starts.cancel()
            await asyncio.gather(starts, return_exceptions=True)
            async with self.lock:
                await self._store_acked()

    async def _run(self, stopping: asyncio.Event) -> None:
        while not stopping.is_set():
            delay: float | None = None
            failed = True
            # cleared before the attempt, so a notification during the attempt still ends the next wait at once
            self.wake.clear()
            try:
                async with self.lock:
                    outcome = await self._push()
            except SyncFatal as fatal:
                self.line(f"stopped code={fatal.code}")
                return
            except HubRefusal as refusal:
                retry = refusal.retry_after if refusal.status == 429 else None
                delay = self.backoff.next() if retry is None else float(retry)
                self.line(f"push_refused status={refusal.status} error={refusal.code}")
                if refusal.status in ALERT_STATUSES:
                    self.log.write(f"runner.alert push_refused_{refusal.status}\n")
                    self.log.flush()
            except HubTransportError as error:
                delay = self.backoff.next()
                self.line(f"push_failed {error.describe()}")
            else:
                failed = False
                self.backoff.reset()
                if outcome.more or self._acked is not None:
                    continue
                if outcome.waiting == "position_unknown":
                    delay = IDLE_POLL_S
            if failed:
                assert delay is not None
                await self.sleep(delay)
            else:
                await self._wait(delay)
