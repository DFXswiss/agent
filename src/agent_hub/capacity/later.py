"""The judgement of every work start, made after the answer to its request (V23 of the hub call inventory, ADR-1191).

Only a judgement may grant a start, and a judgement needs the placement lock (`agent_hub.scheduler.occupancy`, "Lock
order"; never the global audit lock) and the rows of its task, its session and its ticket, and it reads every device of
the workgroup: at production volume up to 86 statements and 102.9 ms (V23), so no request makes one, also while every
lock is free (`starts.dispatch`). A request that is to be judged answers what is true of its ticket at that moment -
the ticket waits (`left`) - and names in `poll_after_ms` how soon the asking runner asks again (`_poll_ms`, the hub
decides it, rule E-76): soon, since the judgement is about to come and the runner may have little time left for its
grant, growing while a lock holds the judgement back. A poll that needs no judgement names no time, so the runner asks
again at its usual interval: a start that waits for room costs one call more per judgement. Right after that answer's
commit the route hands the same request to the one worker here (`queue`), which judges it by `starts.dispatch`. So a
start is never judged only by the luck of its polls, and the next poll finds the grant and renews it.

What `left` writes needs no placement lock: a new ticket gets its row, and with it its place in the order of its
device's starts, at once (`starts.opened`: of the first polls that arrive together one opens the ticket, and the first
tickets of one run operation bind its cores, its vault items and its model access, `starts.first_access`, one after
another; a request that meets the other one before its commit writes nothing, and the worker judges the ticket once
that one committed); a refused grant is given back; a waiting ticket keeps its time. It gives no grant and sets no
target. It takes no row of the task or the session either, because the start judged meanwhile holds them when it is one
of the same task, and only its own ticket's row, `SKIP LOCKED`: a ticket another transaction holds is being judged,
reported or closed right now, so nothing is left to write.
Without the row of the session, whose stop may commit right after its read, it hands out no run attempt or placement
made meanwhile either: the next poll answers that one under the rows (`starts._unjudged_run`, `work.unjudged`).

A refusal that finds its ticket's row held cannot give the grant back yet, so `left` keeps it (`_refused`): the grant
the ticket holds at that moment, by its `granted_at`, which only a new grant changes, never a renewal. The worker, or
the next poll if it gets the row first (`refusing`), gives back exactly that grant (`starts.Request.refuses`); until
then no poll renews it or is told of it. A ticket that has another grant or none by then is judged as by a poll: a newer
grant is only renewed. This concerns the grants on the caller's own device (the kinds `work` and `ci`). A start the hub
places (`run`, and `work` under `work_vm_anywhere`) is refused by its target alone, so a refusal of its caller is a poll
there. A hub that restarts meanwhile has lost what it kept: the grant stands, the next poll renews it, and the device
checks and refuses it again; without a poll the lease of the grant (`starts.LEASE`) ends it.

The worker never opens a ticket, it only judges one whose row is there (`starts.there`). A first poll may leave none:
the insert needs the key of the session's row, and while another transaction holds that one longer than the bound of a
lock wait the savepoint of `left` is rolled back, and the request answers that its ticket waits. A `close` after it
finds no ticket, ends nothing and answers `closed`, so a ticket the worker opened later would start what the runner gave
up. Without a `close` nothing is lost: the runner's next poll opens the ticket. While another request is opening the
ticket the worker tries again, as with a held row.

The worker (`_drained`) holds one entry per ticket, oldest first, each try in a transaction of its own: the placement
lock first, for at most `TRY_WAIT_MS` in its queue (`occupancy.lock_alone`), then the rows, as every judgement. An
entry that met the held lock goes back to the front of the queue, since every other entry meets the same lock: no
younger ticket is judged before it. One whose task, session or ticket row is held goes to the end, so it holds back no
other task. The worker then pauses for `PAUSE_S` without a transaction or a connection, and the entry is tried again
until `GIVE_UP_S` after its last request, five of the runner's usual intervals; after that the next poll of the runner,
which goes on until the runner's own deadline, brings it back. That end is read before each try and
again right after the try got the lock, so a ticket whose runner is gone is never judged late, also when it stood behind
others all the time: it takes no room of a device and moves no task. A ticket that waits for its judgement for
`GIVE_UP_S` from its first request on is logged once (`work_start.judgement_left`), after whichever try comes next, a
successful first one included, and also while its runner goes on asking: its polls renew the time it is tried, never the
time it waits.

What guarantees progress: each try takes a place in the queue of the placement lock, and only placements stand there,
never the other writers of the audit chain. A placement that takes the audit lock as well holds that one while it waits
here, so at most one of them stands before the worker, beside the one that holds the lock; a request takes no part.
So a ticket is judged at the first try before which those two together hold the lock for less than
`TRY_WAIT_MS`. No statement waits longer than that. The limit of this: PostgreSQL keeps a place only while a statement
waits in it, so while single placements hold the lock for longer than that, the ticket is tried again after `PAUSE_S`.
The log above makes such a time visible, and the holder of the lock is what has to become shorter then.

The final answer `impossible` belongs to the runner, and a ticket it closed would answer its next poll `closed` without
the hub's words: the worker's judgement leaves the ticket open with its reason, its times and its record of room
elsewhere (`starts.untold`) and keeps the answer in memory (`Found`). The next poll is due at once: `left` delivers the
kept answer and closes the ticket. It does so only while the ticket is as the worker left it (`retry_at` is the time of
that judgement, which every later judgement, refusal or placement replaces) and for `starts.RETRY`, as long as every
judgement of a ticket stands; an older one is made anew, since the devices may have changed. When that one is final too,
its answer is told for `starts.LEASE` (`Found.stands`): else a runner that asks less often than `starts.RETRY` would
never hear it, and its start would wait without an end. Only the close waits for that poll. Whatever else the
judgement did stands with its commit: the end of an unstarted placement it withdrew (`work.withdraw`), of an expired
attempt under which another ticket carried the operation (`starts._carried`), or a release it asked for. Were one of
them undone, a target could still start the VM of a start that ended. A hub that restarted has no kept answer and
judges again. A run that used up its attempts needs no judgement: they never come
back, so `left` ends its ticket itself, after it settled an attempt whose lease ran out, its own or that of another
ticket of its operation (`_carried`), as the poll without the lock does.

Every result of a judgement reaches the runner although none of its polls judges. A result the hub wrote
is read from its rows by the next poll that needs no judgement (`starts._answered`): a grant (`grant_yield` too), a
placement, a move, a closed ticket, and the attempt under which another ticket carries the operation of a run
(`duplicate`, `starts._carried`). A wait and its end by time are told by `left` itself. Only what no row holds is kept
here: `impossible` and `held_back` (`Found`). A refusal of the request writes nothing: the checks of `left` and of the
poll without the lock are those of the judgement, so they refuse the next poll with the same error.

The worker keeps the reason of a wait for the next answers as well (`held_back`, ML-16): a poll before the ticket's
retry time (`told`) and the due one that leaves the next judgement (`left`) name the reason of the last one.

A `close` that met its ticket's row held (a judgement, a report) or its ticket not committed yet comes here as well
(`starts.close_or_leave`), so the runner waits for nothing and the placement the holder has just made does not outlive
the ticket. It takes the place of the ticket's pending poll or refusal, and no later poll takes its place, also not one
that came while the worker tried the `close` (`_drained`): nobody wants that start any more. It needs no placement lock
(`_closed`), so it goes before every judgement, also before one that met the held lock; one that met the held row again
goes to the end. It has no end by time (`Entry.until`): it is tried until the row is free. The runner reads no answer to
its `close`, so it needs to ask for nothing; should this process stop before the row is free, or a try fail
unexpectedly, the ticket and what it holds end as when no `close` came at all: by their lease before the start, a
running attempt of a run with its operation, its session or its task (`_closed`).

Every wait keeps its end (`starts.BACKSTOP`): a ticket past it that the worker cannot judge all the time is ended by
`left` itself once its polls gave the worker `GRACE` to judge it (`_graced`), never by the first poll after a gap. While
a rollout holds the caller's device closed `left` marks the ticket and names `rollout` as a judgement does
(`starts._rollout`), so neither the hub nor the runner ends the start for the time of the rollout.
"""

from __future__ import annotations

import itertools
import logging
import math
import threading
import time
from collections import OrderedDict
from collections.abc import Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import UUID

import psycopg

from agent_hub.capacity import disk, room, starts
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.http import timing
from agent_hub.http.context import HubContext
from agent_hub.runplace import store as runplace
from agent_hub.scheduler import occupancy
from agent_hub.sessions.effects import Effects
from agent_hub.workplace import store as work

type Key = tuple[UUID, UUID, str, str]

LOG = logging.getLogger("agent_hub.capacity")
POLL_AFTER = "poll_after_ms"
"""The added field of the answers `waiting` and `unplaced` of a request whose judgement was left to the worker."""
FIRST_POLL_MS = 250
"""How soon the runner asks again for a ticket that is to be judged: the worker has judged it by then unless a lock is
held that long."""
POLL_MS = 2000
"""The runner's usual interval (`agent_runner.workvm.manager.QUEUE_POLL`), the longest `poll_after_ms`."""
GRACE = timedelta(seconds=10)
"""How long the polls of a ticket past `starts.BACKSTOP` still leave it to the worker before `left` ends it unjudged
(`_graced`)."""
GIVE_UP_S = 10.0
"""How long after its last request the worker tries an entry (module docstring); within the lease of its ticket
(`starts.LEASE`), so it never judges a ticket whose runner is gone for longer."""
PAUSE_S = 0.02
"""The worker's pause after a try that met the held lock or a held row, outside any transaction."""
FAILED_PAUSE_S = 1.0
"""The worker's pause after a drain that failed beside a judgement (`_drained`): long enough that a failure which stays
costs one try and one log entry a second, short beside the leases of the tickets that wait."""
CLOSE = "close"
"""The action of a request that gives its start up."""
HELD_BACK = "held_back"
"""The field of the answer `waiting` of a judgement that names why the start waits (`agent_hub.capacity.held`)."""
SESSION_SQL = (
    "SELECT s.state, t.state, pg_catalog.set_config('lock_timeout', %s, true)"
    " FROM hub.session s JOIN hub.task t ON t.id = s.task_id WHERE s.id = %s"
)
"""The first read of `_left`. It also bounds every lock wait of the rest of the request (`occupancy.TRY_WAIT_MS`)."""
TICKET_SQL = (
    f"SELECT w.seq, w.cpus, w.memory_mib, w.operation_id, {runplace.ASK_SQL}, w.vault_items,"
    " w.closed_at IS NOT NULL, w.created_at, w.retry_at, w.reason, w.granted_at,"
    " EXISTS (SELECT 1 FROM hub.work_placement p WHERE p.work_start = w.seq"
    " AND p.state IN ('placed', 'accepted', 'running'))"
    " FROM hub.work_start w WHERE w.session_id = %s AND w.ticket = %s AND w.caller = %s AND w.kind = %s"
    " FOR UPDATE OF w SKIP LOCKED"
)
AGE_SQL = (
    f"SELECT w.cpus, w.memory_mib, w.operation_id, {runplace.ASK_SQL}, w.vault_items, w.closed_at IS NOT NULL,"
    " w.created_at, w.retry_at FROM hub.work_start w"
    " WHERE w.session_id = %s AND w.ticket = %s AND w.caller = %s AND w.kind = %s"
)
"""What binds a ticket whose row another transaction holds (`starts.same`) and the figures of `_poll_ms`, read without a
lock."""
RETRY_SQL = "SELECT retry_at FROM hub.work_start WHERE session_id = %s AND ticket = %s AND caller = %s AND kind = %s"
"""The retry time of a ticket, read without a lock (`_standing`)."""
GRANT_SQL = (
    "SELECT granted_at FROM hub.work_start WHERE session_id = %s AND ticket = %s AND caller = %s AND kind = %s"
    " AND closed_at IS NULL AND target = caller AND granted_at IS NOT NULL"
)
"""The grant on the caller's own device the ticket holds, read without a lock (`refusing`, `_keep_refusal`)."""
KEEP_SQL = "UPDATE hub.work_start SET expires_at = GREATEST(expires_at, %s) WHERE seq = %s AND target IS NULL"
"""The poll renews its ticket's time, as every poll does; never that of a grant or a lapsed one, which only a judgement
settles."""
REFUSED_SQL = (
    "UPDATE hub.work_start SET target = NULL, granted_at = NULL, expires_at = %s, retry_at = %s, reason = %s,"
    " held = NULL, disk_mib = %s, memory_mib = %s WHERE seq = %s"
)
UNPLACED_SQL = (
    "UPDATE hub.work_start SET target = NULL, granted_at = NULL, expires_at = %s, disk_mib = %s, memory_mib = %s"
    " WHERE seq = %s"
)
"""A ticket whose placement was withdrawn (`starts._foreign`) names no target and has its caller's size again."""
STILL_REFUSED_SQL = (
    f"{starts.EXISTS_SQL} AND closed_at IS NULL AND target IS NULL AND reason = '{starts.REFUSED}' AND retry_at > %s"
)
"""The ticket is as `left` wrote the refusal: no later poll was judged since."""
VOID_SQL = "UPDATE hub.work_start SET target = NULL, granted_at = NULL WHERE seq = %s"
"""A lapsed grant is void once its ticket was judged, as on the judged path."""


def left(
    db: room.Connection,
    device: UUID,
    req: starts.Request,
    now: datetime,
    *,
    task_id: UUID,
    vm_class: str | None,
    placed: bool,
) -> dict[str, Any]:
    """The answer to a request that is to be judged (module docstring), with the checks of the judged path that need no
    lock. `placed`: a start of the kind
    `work` the hub places on any device (`agent_hub.workplace.store`). A lock it does not get in the bound of
    `SESSION_SQL` is a wait as well: its savepoint is rolled back, so nothing is written, and the worker judges the
    ticket if it is there; a new one is opened by the next poll (module docstring). A refusal that could not give its
    grant back is kept with it."""
    try:
        with db.transaction():
            answer = _left(db, device, req, now, task_id=task_id, vm_class=vm_class, placed=placed)
    except psycopg.errors.LockNotAvailable:
        answer = waits(req)
    if req.action == "refuse" and req.kind != "run" and not placed and POLL_AFTER in answer:
        _keep_refusal(db, device, req, now)
    return answer


def _keep_refusal(db: room.Connection, device: UUID, req: starts.Request, now: datetime) -> None:
    """Keep the refusal `req` with the grant its ticket still holds (module docstring); nothing to keep once the grant
    is given back. A refusal that was kept already stays bound to its own grant. The runner sends the requests of a
    ticket one after another, so the grant read here is the one it refuses."""
    if req.kept:
        return
    found = db.execute(GRANT_SQL, (req.session_id, req.ticket, device, req.kind)).fetchone()
    with _lock:
        for old in [one for one, kept in _refused.items() if now - kept.at > 2 * starts.LEASE]:
            del _refused[old]  # its grant ended by its lease
        if found is not None:
            _refused[_key(device, req)] = Refused(now, found[0])


def refusing(db: room.Connection, device: UUID, req: starts.Request) -> starts.Request:
    """The request `req` of a runner, at the start of `starts.dispatch`: while its ticket still holds a grant whose
    refusal is kept, a poll is that refusal too, so it never renews the grant and gives it back itself when it gets the
    ticket's row. A refusal kept for a grant that is gone is dropped. Reads the ticket only when one is kept."""
    if req.action == CLOSE:
        return req
    key = _key(device, req)
    with _lock:
        kept = _refused.get(key)
    if kept is None:
        return req
    found = db.execute(GRANT_SQL, (req.session_id, req.ticket, device, req.kind)).fetchone()
    if found is not None and found[0] == kept.grant:
        return req.refusing(kept.grant)
    with _lock:
        if _refused.get(key) is kept:
            del _refused[key]
    return req


def _left(
    db: room.Connection,
    device: UUID,
    req: starts.Request,
    now: datetime,
    *,
    task_id: UUID,
    vm_class: str | None,
    placed: bool,
) -> dict[str, Any]:
    """`left` inside its savepoint."""
    key = (req.session_id, req.ticket, device, req.kind)
    state = db.execute(SESSION_SQL, (f"{occupancy.TRY_WAIT_MS}ms", req.session_id)).fetchone()
    if state is None or starts.over(db, device, req, task_id=task_id, state=state[0], task_state=state[1]):
        return starts.close_or_leave(db, req, key, now)
    if req.kind == "run":
        assert req.operation_id is not None
        runplace.served(now)
        runplace.check_operation(
            db,
            req.operation_id,
            session_id=req.session_id,
            task_id=task_id,
            device=device,
            cpus=req.cpus,
            key=key,
            ask=req.ask(),
            items=req.vault,
        )
        need, disk_need = starts._run_sizes(req.cpus, starts.run_classes(req.cpus, req.declared))
    elif placed:
        runplace.served(now)  # the hub's time of serving is one for both placements
        need, disk_need = work.sizes(req.cpus)
    else:
        own = starts._need(req, vm_class)
        if own is None or vm_class is None:
            try:
                ended = starts._unoffered_placed(db, device, req, now, key)
            except starts.Held:
                return waits(req, None)  # its placement is judged or reported right now
            if ended is not None:
                return ended
            raise HubError("request_invalid")
        need, disk_need = own, disk.need_mib(req.cpus, vm_class)
    row = db.execute(TICKET_SQL, key).fetchone()
    if row is None:
        answer = _unseen(db, req, key, now, need=need, disk_need=disk_need, placed=placed)
        if answer is not None:
            return answer
        # its row is held, or another request opened it meanwhile: then it is checked like every ticket that is there
        row = db.execute(TICKET_SQL, key).fetchone()
    if row is None:
        # held or not committed yet by the other request: the worker judges it. Not written because
        # another ticket of the same operation is being opened: the next poll opens it, or is refused
        return _unlocked(db, req, key, now, need) or waits(req)
    return _left_open(db, device, req, now, row=row, need=need, disk_need=disk_need, placed=placed)


def _unseen(
    db: room.Connection,
    req: starts.Request,
    key: tuple[Any, ...],
    now: datetime,
    *,
    need: int,
    disk_need: int,
    placed: bool,
) -> dict[str, Any] | None:
    """The answer to a request that got no row of its ticket, when the ticket is a new one: a poll opens it, a refusal
    does not (a placed start takes that one as a poll). None when the ticket is there, held or opened meanwhile, or is
    being opened."""
    if req.action == "refuse" and not placed:
        return _unlocked(db, req, key, now, need) or {"state": "closed"}
    reason = starts.TURN if req.kind == "run" else None  # an open run ticket without a reason is a placed one
    seq = starts.opened(db, req, key, need=need, disk_need=disk_need, now=now, reason=reason)
    return None if seq is None else _opened(db, req, seq, now)


def _opened(db: room.Connection, req: starts.Request, seq: int, now: datetime) -> dict[str, Any]:
    """The answer to the first poll, which has just opened the ticket `seq`: it waits from now on. The model access of a
    run is judged and bound with its first ticket on this path too (`starts.first_access`), so its next poll names what
    the operation is bound to; a refused one ends the ticket here, for good."""
    refused = starts.first_access(db, req, seq, now)
    if refused is not None:
        return refused
    if req.kind == "run":
        _carried(db, req, seq, now)  # another ticket's expired attempt ends now, not only with the judgement
    rollout, _counted_from = starts._rollout(db, seq, now, now)
    return {**waits(req), **rollout}


def _unlocked(
    db: room.Connection, req: starts.Request, key: tuple[Any, ...], now: datetime, need: int
) -> dict[str, Any] | None:
    """The answer `waits` for a ticket whose row another transaction holds, once `req` names that ticket's start
    (`starts.same`); None for a ticket no committed row shows."""
    found = db.execute(AGE_SQL, key).fetchone()
    if found is None:
        return None
    cpus, memory, operation, ask, items, closed, created, retry = found
    asked = runplace.ask_of(ask)
    starts.same(req, cpus=cpus, memory=memory, operation=operation, need=need, ask=asked, items=items, closed=closed)
    return waits(req, poll_ms=_poll_ms(_key(key[2], req), now, created, retry))


def _left_open(  # noqa: PLR0911 - placed, refused, ended and waiting tickets answer apart
    db: room.Connection,
    device: UUID,
    req: starts.Request,
    now: datetime,
    *,
    row: tuple[Any, ...],
    need: int,
    disk_need: int,
    placed: bool,
) -> dict[str, Any]:
    """`left` for a ticket that is there: `row` is its row of `TICKET_SQL`, held by this transaction."""
    seq, cpus, memory, operation, ask, items, closed, created, retry, reason, granted, live_placement = row
    lease = now + starts.LEASE
    # only a refusal of the device's own grant ends one; a placed start is refused by its target alone
    refusal = req.refuses(granted) and req.kind != "run" and not placed
    asked = runplace.ask_of(ask)
    starts.same(req, cpus=cpus, memory=memory, operation=operation, need=need, ask=asked, items=items, closed=closed)
    if placed and live_placement:
        found = work.live(db, seq)
        live_placement = found is not None and work.settle(db, found, now) is not None
    elif live_placement and not closed:
        # the hub places the start no more: as in its judgement (`starts._foreign`), but not only once that one comes
        work.withdraw(db, seq, now)
        db.execute(UNPLACED_SQL, (lease, disk_need, need, seq))
    if closed or live_placement:
        return waits(req, None)  # its next poll is answered without a judgement, or the worker settles it
    if refusal:
        db.execute(REFUSED_SQL, (lease, now + starts.RETRY, starts.REFUSED, disk_need, need, seq))
        rollout, _counted_from = starts._rollout(db, seq, created, now)  # it waits from now on, without a grant
        return {**waits(req, None, poll_ms=POLL_MS), **rollout}
    since = created
    if req.kind == "run":
        attempt = runplace.live(db, seq)
        placed_now = attempt is not None and runplace.settle(db, attempt, now) is not None
        if placed_now or _carried(db, req, seq, now):
            return waits(req, None)  # placed meanwhile: its next poll is answered without a judgement
        over = runplace.ended_outcome(db, seq, now)
        if over is not None:
            return over
        failed, last_ended = runplace.failed_attempts(db, seq)
        if failed >= runplace.RUN_ATTEMPTS:
            return starts._end(db, seq, starts.REFUSED, starts.attempts(disk_need, req.cpus, failed), now)
        since = created if last_ended is None else max(created, last_ended)
    judged = _last(_key(device, req))
    if judged is not None and judged.retry_at != retry:
        judged = None  # the ticket was judged, refused or placed since
    if judged is not None and judged.final and now - judged.at <= judged.stands:
        db.execute(VOID_SQL, (seq,))
        return starts._end(db, seq, reason, judged.answer, now, told=True)
    rollout, counted_from = starts._rollout(db, seq, since, now)
    past = reason in starts.BOUNDED and now - counted_from >= starts.BACKSTOP
    if past and _graced(_key(device, req), now):
        source = None if req.kind == "run" or placed else starts.source_capacity(db, device)
        most = None if source is None else source.optional.get(disk.MAX)
        answer = starts.waited(most, disk_need, req.cpus, now - counted_from, reason, source=source)
        return starts._end(db, seq, reason, answer, now, told=True)
    db.execute(KEEP_SQL, (lease, seq))
    held_back = None if judged is None else judged.answer.get(HELD_BACK)
    return {**waits(req, reason, held_back, poll_ms=_poll_ms(_key(device, req), now, created, retry)), **rollout}


def _graced(key: Key, now: datetime) -> bool:
    """Whether the worker had `GRACE` to judge the ticket `key`, which waits past the backstop: its polls came for that
    long, none of them further apart than that, and no judgement came of them (`_over`). The first poll after a gap -
    the runner or the hub was away - begins that time anew: the devices may have room by now."""
    with _lock:
        for old in [one for one, (_first, last) in _past.items() if now - last > GRACE]:
            del _past[old]
        first, _last = _past.get(key, (now, now))
        _past[key] = first, now
    return now - first >= GRACE


def _carried(db: room.Connection, req: starts.Request, seq: int, now: datetime) -> bool:
    """Whether another ticket carries the operation of the run ticket `seq`, or its row is held. An attempt of it that
    is over before its start is settled here (`starts._carried`): the poll without the lock settled it too, but gave
    that back with its savepoint, and `left` may end this ticket without the worker. Were the attempt left alive, its
    target could still start the VM of a run that ended."""
    assert req.operation_id is not None
    try:
        return starts._carried(db, req.operation_id, seq, now) is not None
    except starts.Held:
        return True


def told(
    db: room.Connection, device: UUID, req: starts.Request, answer: dict[str, Any], now: datetime
) -> dict[str, Any]:
    """The answer `waiting` of a poll before its ticket's retry time with the `held_back` of the judgement that stands:
    the worker made it after an answer, so none named it yet. Any other answer as it is. One that says the ticket is
    `moving` ends the reason of every judgement until then (`_last`): the runner dropped it, also where a held row kept
    this request from writing the ticket (`starts._unjudged`)."""
    if answer["state"] == starts.MOVING:
        with _lock:
            _moved[_key(device, req)] = Moved(now, next(_turns))
        return answer
    kept = _standing(db, device, req, answer, now)
    return answer if kept is None else {**answer, HELD_BACK: kept.answer[HELD_BACK]}


def _last(key: Key) -> Found | None:
    """What the last judgement of the ticket `key` answered, for its next request; a wait no more once a request
    answered `moving` after that judgement (`Found.turn`), whatever their clocks say and whenever the worker keeps
    it."""
    with _lock:
        kept, moved = _found.get(key), _moved.get(key)
    if kept is None or kept.final or moved is None:
        return kept
    return kept if kept.turn > moved.turn else None


def _standing(
    db: room.Connection, device: UUID, req: starts.Request, answer: dict[str, Any], now: datetime
) -> Found | None:
    """The kept wait of the judgement that stands, for an `answer` before its ticket's retry time (`told`): while the
    ticket has the retry time of that judgement (`Found.retry_at`), which a refusal or a move replaces. One read by the
    ticket's key, and only when such a wait is kept."""
    if answer != {"state": "waiting"}:
        return None
    kept = _last(_key(device, req))
    if kept is None or kept.final or kept.retry_at <= now:
        return None
    found = db.execute(RETRY_SQL, (req.session_id, req.ticket, device, req.kind)).fetchone()
    return kept if found == (kept.retry_at,) else None


def _poll_ms(key: Key, now: datetime, created: datetime, retry: datetime) -> int:
    """When the runner asks again for a ticket that is to be judged (module docstring): as long again as it waits for
    that judgement, from `FIRST_POLL_MS` up to `POLL_MS`, so a judgement costs three polls more at most and its grant is
    told soon. The first one is waited for since the ticket was opened at `created`; each one after it, which `retry`
    past that tells, since the worker was first asked for it (`_waiting`). A judgement that failed unexpectedly ends
    that wait too, so the next poll begins at `FIRST_POLL_MS` again."""
    waited = now - created
    if retry > created:
        with _lock:
            wait = _waiting.get(key)
        waited = timedelta(seconds=0.0 if wait is None else time.monotonic() - wait.since)
    return min(POLL_MS, max(FIRST_POLL_MS, int(waited / timedelta(milliseconds=1))))


def waits(
    req: starts.Request,
    reason: str | None = None,
    held_back: dict[str, Any] | None = None,
    *,
    poll_ms: int = FIRST_POLL_MS,
) -> dict[str, Any]:
    """The answer that the ticket of `req` waits, with `poll_after_ms`: the worker goes on with it (`after`)."""
    if req.kind == "run":
        return {"state": "unplaced", "reason": reason or starts.PENDING, POLL_AFTER: poll_ms}
    waits: dict[str, Any] = {"state": "waiting", POLL_AFTER: poll_ms}
    return waits if held_back is None else {**waits, HELD_BACK: held_back}


@dataclass(frozen=True)
class Refused:
    """A refusal kept at `at` because its ticket's row was held: `grant` is the `granted_at` of the grant it gives back
    (module docstring)."""

    at: datetime
    grant: datetime


@dataclass(frozen=True)
class Found:
    """What the worker's judgement at `at` answered and no request delivered yet (module docstring): the final answer
    `impossible`, or a wait with its `held_back`; `retry_at` is that of the ticket as the judgement left it. `again`:
    the ticket's judgement before was final as well, and no poll came in time to tell it. `turn`: its place among the
    judgements and the answers `moving` (`_turns`), taken while the judgement holds its rows, so a release asked after
    it has a later one."""

    at: datetime
    retry_at: datetime
    answer: dict[str, Any]
    again: bool = False
    turn: int = 0

    @property
    def stands(self) -> timedelta:
        """How long after the judgement a poll tells its final answer (module docstring)."""
        return starts.LEASE if self.again else starts.RETRY

    @property
    def final(self) -> bool:
        return bool(self.answer["state"] == starts.IMPOSSIBLE)


@dataclass(frozen=True)
class Moved:
    """The last answer `moving` of a ticket's requests: when, and its place among the judgements (`Found.turn`)."""

    at: datetime
    turn: int


def judge(
    db: room.Connection, device: UUID, req: starts.Request, now: datetime, *, context: HubContext, effects: Effects
) -> Found | None:
    """Judge the ticket of `req`, with the placement lock held by the caller's transaction,
    which holds no row yet. The final answer `impossible` leaves the ticket open (module docstring). Returns what a
    later request of the ticket is to be told, None when its row says it all. A ticket without a row is not judged,
    whatever its kind, so `starts.dispatch` opens none here; `starts.Held` while another request is opening it. A poll
    that came during the ticket's last judgement finds it judged and not due: what that one answered stays.

    A refusal whose grant `left` gave back is judged as one while the ticket is as `left` wrote it; a kept one gives
    back its own grant (`starts.Request.refuses`, decided under the ticket's row). Every other one is judged as a poll:
    a grant made since stands, and the ticket of a session that ended is closed."""
    key = (req.session_id, req.ticket, device, req.kind)
    if req.action == "refuse" and db.execute(STILL_REFUSED_SQL, (*key, now)).fetchone() is not None:
        req = req.refusing(None)
    elif not starts.there(db, key):
        return None
    elif req.action == "refuse" and not req.kept:
        req = req.polling()
    with starts.untold():
        answer = starts.dispatch(
            db,
            device,
            req,
            now,
            context.config.device_online_seconds,
            effects=effects,
            switches=context.config.features,
            leave=False,
        )
    if answer["state"] == starts.IMPOSSIBLE:
        return Found(now, now, answer)
    if HELD_BACK in answer:
        return Found(now, now + starts.RETRY, answer, turn=next(_turns))
    return _standing(db, device, req, answer, now)


@dataclass(frozen=True)
class Entry:
    """A request whose judgement or `close` is open, and until when (`time.monotonic`) the worker tries it."""

    context: HubContext
    device: UUID
    req: starts.Request
    until: float


@dataclass
class Wait:
    """A ticket's wait for its judgement: since when (`time.monotonic`), and whether the log named it."""

    since: float
    told: bool = False


_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="work-start")
_lock = threading.Lock()
_pending: OrderedDict[Key, Entry] = OrderedDict()  # the tickets not judged yet, each once, oldest first
_waiting: dict[Key, Wait] = {}  # since when each ticket without a judgement waits for it, over all its requests
_found: dict[Key, Found] = {}  # what the worker's last judgement of a ticket answered, for `starts.LEASE`
_moved: dict[Key, Moved] = {}  # the last answer `moving` of a ticket, longer than a wait kept before it (`_keep`)
_turns = itertools.count(1)  # the order of the judgements that wait and of the answers `moving` (`Found.turn`)
_past: dict[Key, tuple[datetime, datetime]] = {}  # the first and last poll of a ticket past the backstop (`_graced`)
_refused: dict[Key, Refused] = {}  # the refusals whose grant is not given back yet (module docstring)
_drain: dict[str, Future[None]] = {}  # "drain": the one drain scheduled or running on the worker


def _key(device: UUID, req: starts.Request) -> Key:
    return device, req.session_id, req.ticket, req.kind


def after(context: HubContext, device: UUID, req: starts.Request, answer: Mapping[str, Any]) -> None:
    """After the commit of a request that answered `answer`: queue its judgement when `left` answered it."""
    if POLL_AFTER in answer:
        queue(context, device, req)


def queue(context: HubContext, device: UUID, req: starts.Request) -> None:
    """The ticket's request pending once on the worker, at the place it has already: a poll never takes the place of a
    refusal that waits there, a refusal takes that of a poll. A `close` takes the place of either, goes first and stays
    (module docstring). While a refusal is kept each poll and refusal is queued as that one. What waits there is judged
    with the `unready` and the `scope` of the ticket's newest poll, the words in which two polls of a ticket differ
    (ML-18): the caller's device may have lost or got back what it needs since, and a runner names the scope only while
    its device state carries `work_start_scope`."""
    key = _key(device, req)
    with _lock:
        refused = _refused.get(key)
        if refused is not None and req.action != CLOSE:
            req = req.refusing(refused.grant)
        _waiting.setdefault(key, Wait(time.monotonic()))
        kept = _pending.get(key)
        stays = kept is not None and (req.action == "poll" or kept.req.action == CLOSE)
        chosen = kept.req if kept is not None and stays else req
        closes = chosen.action == CLOSE
        if not closes and (chosen.unready, chosen.scope) != (req.unready, req.scope):
            chosen = chosen.model_copy(update={"unready": req.unready, "scope": req.scope})
        _pending[key] = Entry(context, device, chosen, math.inf if closes else time.monotonic() + GIVE_UP_S)
        if closes:
            _pending.move_to_end(key, last=False)
        if "drain" not in _drain:
            _start()


def _start() -> None:
    """Start the one drain; the caller holds `_lock` and found no other."""
    # the worker thread carries no context: its statements count under `signal work-start` (http.timing)
    _drain["drain"] = _worker.submit(timing.owned("signal", "work-start", _drained))


def _drained() -> None:
    """On the worker: the pending judgements, oldest first, until none is left. A failure beside a judgement ends this
    drain; after `FAILED_PAUSE_S` it starts a new one when anything is pending then, so nothing waits for a further
    request - a `close` gets none. Its entry `drain` stays during the pause, so no request starts a second one, and it
    is given up or replaced under the lock under which `_pending` is read: were it to stay without a drain, no request
    of this process would ever start one again."""
    try:
        _drain_pending()
    except Exception:
        try:
            LOG.error("work_start.drain_failed", exc_info=True)
        finally:
            time.sleep(FAILED_PAUSE_S)
            with _lock:
                _drain.pop("drain", None)
                if _pending:
                    _start()


def _drain_pending() -> None:
    """The loop of `_drained`. It takes the entry `drain` back under the same lock under which it found nothing pending,
    so no request that comes then is left without a drain. Whatever fails after a try, a ticket with nothing pending any
    more leaves no wait behind: no later try would ever take it out of `_waiting`."""
    while True:
        with _lock:
            if not _pending:
                del _drain["drain"]
                return
            key, entry = _pending.popitem(last=False)
        try:
            met = _judged(entry)
        except Exception:
            LOG.error("work_start.judgement_failed kind=%s", entry.req.kind, exc_info=True)
            met = None
        if met in {"lock", "row"}:
            _again(key, entry, first=met == "lock")  # before `_tell`, whose failure would lose the entry in hand
        try:
            _tell(key, entry)
            if met is None:
                _over(key)
        except Exception:
            _forget(key)
            raise
        if met == "late":
            _forget(key)
        elif met is not None:
            time.sleep(PAUSE_S)


def _again(key: Key, entry: Entry, *, first: bool) -> None:
    """Put an entry back that is to be tried again; `first`: it met the held lock (module docstring)."""
    with _lock:
        # a request of the ticket that came meanwhile stands there already; it gives way to a `close` alone, since
        # nobody wants that start any more
        if entry.req.action == CLOSE or key not in _pending:
            _pending[key] = entry
        if first:
            _pending.move_to_end(key, last=False)
            # a `close` needs no lock: none waits behind the entry that does
            for one in [other for other, waiting in _pending.items() if waiting.req.action == CLOSE]:
                _pending.move_to_end(one, last=False)


def _tell(key: Key, entry: Entry) -> None:
    """After every try, whatever came of it: a ticket that waited `GIVE_UP_S` in all is logged, once per wait - also one
    that stood behind others all the time and is judged at its first try."""
    now = time.monotonic()
    with _lock:
        wait = _waiting.setdefault(key, Wait(now))
        long = now - wait.since >= GIVE_UP_S and not wait.told
        wait.told = wait.told or long
    if long:
        LOG.warning("work_start.judgement_left kind=%s waited_s=%d", entry.req.kind, now - wait.since)


def _over(key: Key) -> None:
    """The ticket waits for no judgement any more; a request that came during the last try begins a new wait."""
    with _lock:
        _waiting.pop(key, None)
        _past.pop(key, None)
        if key in _pending:
            _waiting[key] = Wait(time.monotonic())


def _forget(key: Key) -> None:
    """The ticket's wait ends unless something of it is pending: an entry that was put back, or a request that came
    during the last try, goes on with the same wait."""
    with _lock:
        if key not in _pending:
            _waiting.pop(key, None)


def _judged(  # noqa: PLR0911 - every end of a try answers apart
    entry: Entry,
) -> Literal["lock", "row", "late"] | None:
    """One try of an entry; what it met when it could not judge: the held placement lock, a held row of the start (its
    task's, its session's or its ticket's, also one another request opens right now), or its own end (`Entry.until`),
    read before the try and again once it has the lock: nobody asks for the ticket any more, so it gets no grant."""
    context = entry.context
    if context.pool.closed:
        return None
    if entry.req.action == CLOSE:
        return _closed(entry)
    if time.monotonic() >= entry.until:
        return "late"
    effects = Effects()
    try:
        with transaction(context.pool) as db:
            occupancy.lock_alone(db)
            if time.monotonic() >= entry.until:
                return "late"
            now = context.clock()
            found = judge(db, entry.device, entry.req, now, context=context, effects=effects)
    except occupancy.PlacementHeld:
        return "lock"
    except (starts.Held, psycopg.errors.LockNotAvailable):
        # the second: a statement beside the judgement's own savepoint (`starts.judge_start`) met a held row
        return "row"
    except HubError:
        return None  # its next poll gets the same refusal and tells the runner
    _keep(_key(entry.device, entry.req), found, now)
    effects.flush()
    return None


def _closed(entry: Entry) -> Literal["row"] | None:
    """One try of a `close` its request left (module docstring): the request was checked already, so it only ends the
    ticket, without the placement lock. A run ticket that was not committed yet may turn out to belong to another
    operation or to name other vault items (`starts._bound`): then it is not the caller's to close.

    The limit: a try that fails unexpectedly (the database is gone) is logged as `work_start.judgement_failed`, and the
    `close` is not tried again. What the ticket holds then ends as when no `close` came: a grant by its lease
    (`starts.LEASE`), an attempt or placement that has not started once the ticket's time lapsed (`source_gone`). A
    running attempt ends with its operation, its session or its task (`runplace.store.source_gone`), a running placement
    with its session or its task (`workplace.store.source_gone`): its target renews its lease until then. A few more
    tries `PAUSE_S` apart would be over before such a failure is, and tries without an end would keep a `close` that can
    never succeed."""
    req = entry.req
    key = (req.session_id, req.ticket, entry.device, req.kind)
    try:
        with transaction(entry.context.pool) as db:
            starts._close(db, key, entry.context.clock(), operation=req.operation_id, items=req.vault)
    except starts.Held:
        return "row"
    except HubError:
        return None
    return None


def _keep(key: Key, found: Found | None, now: datetime) -> None:
    """After the commit of a judgement: its answer for the ticket's next request, in place of an earlier one, which no
    longer fits the ticket's row anyway (`Found.retry_at`); answers older than a ticket's time (`starts.LEASE`) go."""
    with _lock:
        for old in [one for one, kept in _found.items() if now - kept.at > starts.LEASE]:
            del _found[old]
        if found is not None:
            before = _found.get(key)
            again = found.final and before is not None and before.final
            _found[key] = replace(found, again=again)
        else:
            _found.pop(key, None)  # granted, placed or closed: no final answer before it counts any more
        # only here, on the worker, so never between a judgement and what is kept of it, nor before the wait it ends
        for old in [one for one, last in _moved.items() if one not in _found and now - last.at > starts.LEASE]:
            del _moved[old]


def wait() -> None:
    """Wait until every queued judgement was made or given up, also what was queued meanwhile (tests). The drain is read
    under `_lock`, under which a failed one is replaced by its successor (`_drained`), and waited for outside it."""
    while True:
        with _lock:
            drain = _drain.get("drain")
        if drain is None:
            return
        drain.result()
