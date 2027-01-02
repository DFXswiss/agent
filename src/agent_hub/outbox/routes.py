"""Route of the device outbox: `POST /v1/device/outbox` (03-api.md section 6.1, right `device` plus the item rights).

The device must be `active` (`agent_hub.device.keys.ActiveDevice`, decision HUB-08 2). The body is at most 4 MiB (the
route's body limit, `413 size_exceeded`) with 1 to 500 items (`400 request_invalid`); the pushes of a device are paced
by a token bucket of one push per 100 ms with a reserve of ten (`agent_hub.outbox.pacing`, `429 rate_limited`); the
runner starts a push at most every 100 ms and sends a late push once more at most every 2 s (ADR-050), so the copy
may arrive while the first request is processed or after later pushes (the device's stream row serialises them; a copy
of a push this process still runs waits for its end without a connection, `agent_hub.outbox.copies`). The push
runs in a worker thread in consecutive parts of one transaction each (`agent_hub.outbox.process`, rule 2): one part
as a rule, more where an item that may wait for a lock meets an event, so that no append of the workgroup waits for the
push's items. At most `PARTS` of them hold an event or took the audit lock, and at most `QUIET_PARTS` quiet ones run
beside these (`_Run`). A failure of the first part fails the push; one of a later part is logged and ends the push at
the part before, whose items are stored and acknowledged. How many parts a push stored and whether it ended at the
limit with items left is counted in memory (`agent_hub.outbox.parts`). After the last commit its frames, hints and
signals go out through `agent_hub.stream.publish` and `agent_hub.signals`, also in a worker thread (subscribers may do
I/O); then the work an item left for after the commit runs, each call on a connection of its own (`Outcome.follow`). A
part that PostgreSQL aborts as a deadlock victim (the global audit lock meets row locks of other writers,
decision HUB-10 25) is run once more, and so is one that cannot store its events beside its items after all, then with
both apart (`agent_hub.outbox.base.EventsFirst`). One whose items' common rows the database refused as data is run again
with half of its new items until the one at fault is alone and rejected (`agent_hub.outbox.process.RowsRefused`); what
is behind it follows in the next part or, after the last one, with the runner's next push. One whose `metrics` item
finds a work VM held by another push is run again up to the item before, and the push ends there
(`agent_hub.outbox.base.WorkvmHeld`).

A push with `ahead` is no part of the stream: it brings the steps of one start before the older items of the device, in
one transaction that leaves the stream position and the receipts as they are (`agent_hub.outbox.ahead`).

A push with `later`, one with `ahead` included, is answered at once: with its own answer when it is stored within a
short time, else with an ID, with which the device asks for that answer at `POST /v1/device/outbox/answer`
(`agent_hub.outbox.later`). A request of an older runner waits for its push as before.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit import turns
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.features import ADMIN_PRIVATE_ACCESSES
from agent_hub.http.context import Context
from agent_hub.http.routing import EVENT_BATCH_BYTES, HubRouter
from agent_hub.notifications.rules import publish_rows_async
from agent_hub.outbox import ahead, later, parts
from agent_hub.outbox.base import AuditFirst, EventsFirst, PartsSpent, SavepointsFirst, TurnFirst, WorkvmHeld
from agent_hub.outbox.bodies import OutboxAnswerRequest, OutboxRequest, RawItem
from agent_hub.outbox.chains import chains
from agent_hub.outbox.copies import announced, run_push
from agent_hub.outbox.pacing import pacer_of
from agent_hub.outbox.process import PARTS, QUIET_PARTS, Outcome, RowsRefused, loud, process

LOG = logging.getLogger("agent_hub.outbox")
router = HubRouter()
chains()  # a broken handler registration stops the start of the hub, never a push


@dataclass
class _Part:
    """What the runs of one part so far say of the next one (`agent_hub.outbox.process.process`)."""

    apart: bool = False
    audited: bool = False
    limit: int | None = None
    refused: tuple[int, ...] = ()
    stop: int | None = None
    """The new item the part and the push end before: another push holds a work VM of it (`WorkvmHeld`)."""
    repeated: bool = False
    """The part ran again as a deadlock's victim: it does so once."""
    guarded: bool = False
    """The part met an item that is refused (`SavepointsFirst`): it runs with a savepoint per item, also when the call
    ends for a turn before it is stored."""


@dataclass
class _Run:
    """The work of one push: its parts one after the other (`agent_hub.outbox.process`, rule 2). `run_push` calls it
    once, or again in its turn when it ended with `TurnFirst`: then it goes on with the part that was rolled back and
    with what its runs found (`part`), and the parts before, which are stored, keep their results and effects."""

    device: UUID
    items: Sequence[RawItem]
    attempt: Callable[..., Outcome]
    turn: bool
    """Whether the call has a turn, so a part may wait for the audit lock (rule 2d)."""
    part: _Part = field(default_factory=_Part)
    outcome: Outcome | None = None
    ran: int = 0
    """The parts so far that spend the push's `PARTS`: every part but the quiet ones counted in `quiet`."""
    quiet: int = 0
    """The quiet parts so far (`Outcome.quiet`) that spend none of them, at most `QUIET_PARTS`."""
    stored: int = 0

    def __call__(self) -> Outcome:
        try:
            return self._parts()
        except TurnFirst:
            self.turn = self.part.audited = True  # the audit lock before the first item of the part
            raise

    def _counted(self, part: Outcome) -> None:
        """Count a part that ran: a quiet one spends none of the `PARTS` while the push has `QUIET_PARTS` left."""
        if part.quiet and self.quiet < QUIET_PARTS:
            self.quiet += 1
        else:
            self.ran += 1

    def _room(self, outcome: Outcome) -> bool:
        """Whether the push may run its next part: while it has one of its `PARTS` left, and after them while it has
        a quiet part left and the part's first item does not say that it is none (`loud`; what the part holds behind
        that item `process` judges, `spent`)."""
        if self.ran < PARTS:
            return True
        following = outcome.following
        return self.quiet < QUIET_PARTS and following is not None and not loud(self.items[following])

    def _parts(self) -> Outcome:
        outcome = self.outcome
        if outcome is None:
            outcome = self.outcome = self._part(None, spent=False)
            resends = [result.status for result in outcome.results] == ["replayed"] * len(self.items)
            self.stored = int(outcome.stores or resends)  # a push of nothing but resends is one part
            self._counted(outcome)
        limited = False
        while outcome.following is not None:
            spent = self.ran >= PARTS
            if not self._room(outcome):
                limited = True
                break
            try:
                following = self._part(outcome, spent=spent)
            except TurnFirst:
                raise
            except PartsSpent:  # not quiet after all: rolled back, and the push ends at its limit
                limited = True
                break
            except Exception as error:
                # the parts before are committed and acknowledged: the runner pushes the rest, whose first part this
                # one is then, and gets its failure as the answer; the class and codes only, no value of an item
                LOG.warning(
                    "an outbox push ended before a part that failed device_id=%s acked_through=%d error=%s code=%s",
                    self.device,
                    outcome.acked_through,
                    type(error).__name__,
                    getattr(error, "code", None) or getattr(error, "sqlstate", None),
                )
                break
            outcome.join(following)
            self._counted(following)
            self.stored += following.stores
        if self.stored:
            parts.PUSHES.ended(self.stored, limited=limited)
        return outcome

    def _part(self, before: Outcome | None, *, spent: bool) -> Outcome:
        """The next part of the push, run again at most once as a deadlock's victim, once with its events apart and once
        with the audit lock first, with half of its new items each time the database refuses their common rows, and
        up to the item before one whose work VM another push holds, each time an earlier item (`WorkvmHeld`). It
        runs its items without a savepoint each until one of them is refused, then once more with them. With `spent`
        the push has run its `PARTS`: the part is stored only if it is quiet, and is `PartsSpent` otherwise, which
        it raises where it would take the audit lock (`PushContext.spent`), so never `AuditFirst` or `TurnFirst`."""
        part = self.part
        while True:
            try:
                outcome = self.attempt(
                    before,
                    apart=part.apart,
                    audited=part.audited,
                    bare=not part.guarded,
                    turn=self.turn,
                    limit=part.limit,
                    refused=part.refused,
                    spent=spent,
                    stop=part.stop,
                )
            except WorkvmHeld as held:  # the items before that one again; the push ends there, nothing of it dropped
                part.stop = held.origin_seq
            except SavepointsFirst:  # the same items again, each in its savepoint: the refused one is rejected alone
                part.guarded = True
            except psycopg.errors.DeadlockDetected:
                if part.repeated:
                    raise
                part.repeated = True
            except RowsRefused as rows:
                if len(rows.origin_seqs) > 1:
                    part.limit = len(rows.origin_seqs) // 2
                else:
                    part.limit, part.refused = 1, rows.origin_seqs
            except EventsFirst:
                part.apart = True
            except AuditFirst:  # a part without events; the same items again, or fewer of them, stay one
                part.audited = True
            else:
                self.part = _Part()
                return outcome


@router.post("/v1/device/outbox", auth="device", right="device", max_body=EVENT_BATCH_BYTES)
async def post_outbox(context: Context, principal: ActiveDevice, body: OutboxRequest) -> dict[str, Any]:
    device = device_id(principal)
    retry_after = pacer_of(context.limiter, context.clock).admit(device)
    if retry_after is not None:
        raise HubError("rate_limited", headers={"Retry-After": str(retry_after)})
    if body.ahead:
        ahead.check(body.items)
    now = context.clock()
    # a request that is cancelled leaves the transaction running: what follows its commit goes out all the same
    if body.later:
        return await later.answer(device, body, lambda: _stored(context, device, body, now))
    return await turns.kept(_stored(context, device, body, now))


@router.post("/v1/device/outbox/answer", auth="device", right="device")
async def post_outbox_answer(context: Context, principal: ActiveDevice, body: OutboxAnswerRequest) -> dict[str, Any]:
    return await later.result(device_id(principal), UUID(body.push))


async def _stored(context: Context, device: UUID, body: OutboxRequest, now: datetime) -> dict[str, Any]:
    """Store the push in its turn and send what follows its commit; its answer."""
    root = context.config.platform_root_key
    if body.ahead:
        return await _answered(context, turns.REGISTRATIONS.run(lambda: _ahead(context, device, body.items, now)))

    def attempt(
        before: Outcome | None,
        *,
        apart: bool,
        audited: bool,
        bare: bool,
        turn: bool,
        limit: int | None,
        refused: tuple[int, ...],
        spent: bool,
        stop: int | None,
    ) -> Outcome:
        with context.pool.connection() as connection, connection.transaction():
            return process(
                connection,
                device,
                body.items,
                now=now,
                root_key=root,
                online_seconds=context.config.device_online_seconds,
                read_log=context.read_log,
                admin=context.config.features.enabled(ADMIN_PRIVATE_ACCESSES),
                apart=apart,
                audited=audited,
                bare=bare,
                turn=turn,
                limit=limit,
                refused=refused,
                before=before,
                clock=context.clock,
                spent=spent,
                stop=stop,
            )

    run = _Run(device, body.items, attempt, turn=announced(body.items))
    return await _answered(context, run_push(device, body.items, run))


def _ahead(context: Context, device: UUID, items: Sequence[RawItem], now: datetime) -> Outcome:
    """The steps of a start before the older items of the device (`agent_hub.outbox.ahead`), run again at most once as a
    deadlock's victim, as a part of a push is."""

    def attempt() -> Outcome:
        with context.pool.connection() as connection, connection.transaction():
            return ahead.process(
                connection, device, items, now=now, root_key=context.config.platform_root_key, clock=context.clock
            )

    try:
        return attempt()
    except psycopg.errors.DeadlockDetected:
        return attempt()


async def _answered(context: Context, storing: Awaitable[Outcome]) -> dict[str, Any]:
    """Wait for the push that is stored and send what its items left for after the commit; the answer of the push."""
    outcome = await storing
    await asyncio.to_thread(outcome.flush)
    await publish_rows_async(context, outcome.notices)
    # what an item left for a connection of its own (the log counts of `handlers_audit`; the `session` frames of the
    # push's `usage` items and a decision of the model access made again are the notification worker's,
    # `usage.outbox.frame_later` and `hub.access_pending`); no thread for a push that left nothing
    if outcome.later:
        await asyncio.to_thread(outcome.follow, context)
    return outcome.answer()
