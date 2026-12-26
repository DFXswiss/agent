"""The judgement of a work start whose request met a held placement lock (V23 of the hub call inventory, ADR-1191).

Only a judgement may grant a start, and a judgement needs the placement lock - the global audit lock, which every
writer of the audit chain holds until its commit (`agent_hub.capacity.starts`, "Lock order"). A request that is to be
judged takes that lock when it is free, or when it becomes free within `LOCK_WAIT_MS`
(`agent_hub.scheduler.occupancy.lock_within`). Otherwise it does not wait: it answers what is true of its ticket at
that moment - the ticket waits (`left`) - and names in `poll_after_ms` how soon the asking runner asks again
(`POLL_AFTER_MS`, the hub decides it, rule E-76). Right after that answer's commit the route hands the same request to
the one worker here (`queue`), which judges it by `starts.dispatch` as the request would have. So a start is never
judged only by the luck of its polls: the worker waits in the lock's queue, again and again, and the next poll finds
the grant and renews it.

What `left` writes needs no placement lock: a new ticket gets its row, and with it its place in the order of its
device's starts, at once; a refused grant is given back; a waiting ticket keeps its time. It gives no grant and sets no
target. It takes no row of the task or the session either, because the start judged meanwhile holds them when it is one
of the same task, and only its own ticket's row, `SKIP LOCKED`: a ticket another transaction holds is being judged,
reported or closed right now, so nothing is left to write. A refusal that finds its ticket held changes nothing: the
grant stands, the next poll answers it, and the device checks and refuses it again.

The worker (`_drained`) holds one entry per ticket, oldest first, each in a transaction of its own: the lock first, for
at most `WORKER_WAIT_MS` at a time so that its statement stays within 100 ms, then the rows, as every judgement.
An entry whose lock or rows are held goes to the end of the queue and is tried again until `GIVE_UP_S` after its last
request; after that the next poll of the runner, which goes on until the runner's own deadline, brings it back. A wait
that is given up loses its place in the lock's queue, so while that queue is always longer than `WORKER_WAIT_MS` no such
wait ever reaches its end: a ticket open for `QUEUE_AFTER_S` is judged after an ordinary wait (`occupancy.lock`), as the
hub's other placements wait, and keeps its place. That one statement lasts as long as the queue, over 100 ms only while
the writers of the audit chain hold the lock that long without a pause; no request waits for it, and it is named like
every statement over the bound (`signal work-start`, `agent_hub.http.timing`). The
final answer `impossible` belongs to the runner, and a ticket it closed would answer its next poll `closed` without the
hub's words: the worker takes such a judgement back and keeps only its reason, and the next poll - due at once -
judges the ticket and answers it.

Every wait keeps its end (`starts.BACKSTOP`): a ticket past it whose polls meet a held lock all the time is ended by
`left` itself once the worker had `GRACE` to judge it.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any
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
LOCK_WAIT_MS = 15
"""The longest a request waits for the placement lock before it leaves its judgement to the worker: long enough for one
ordinary writer of the audit chain ahead of it to commit, so most starts are judged in their request, and short enough
that the judgement after it (about 25 to 60 ms at production volume, V23) stays within 100 ms."""
WORKER_WAIT_MS = 50
"""The longest one statement of the worker waits for the lock at first: the hub's usual bound of a lock wait
(`agent_hub.autofix.store.LOCK_WAIT_MS`)."""
QUEUE_AFTER_S = 0.25
"""How long a ticket is open on the worker before it waits its turn for the lock without that bound (module docstring):
soon enough that a start is not granted much later than one that waited in its request, and late enough that the wait
behind a single writer of the longest measured kind (about 300 ms) still stays within 100 ms."""
POLL_AFTER = "poll_after_ms"
"""The added field of the answers `waiting` and `unplaced` of a request whose judgement was left to the worker."""
POLL_AFTER_MS = 100
"""How soon the runner asks again: the worker has judged the ticket by then unless the lock is held that long. It is
most of what a start left to the worker is granted later than one judged in its request, so it is short."""
GRACE = timedelta(seconds=10)
"""How long after `starts.BACKSTOP` a waiting ticket is still left to the worker before `left` ends it unjudged."""
GIVE_UP_S = 10.0
"""How long after its last request the worker tries an entry (module docstring); within the lease of its ticket
(`starts.LEASE`), so it never judges a ticket whose runner is gone for longer."""
PAUSE_S = 0.02
"""The worker's pause after an entry whose task or session row another writer held."""
SESSION_SQL = "SELECT s.state, t.state FROM hub.session s JOIN hub.task t ON t.id = s.task_id WHERE s.id = %s"
TICKET_SQL = (
    "SELECT w.seq, w.cpus, w.memory_mib, w.operation_id, w.closed_at IS NOT NULL, w.created_at, w.reason,"
    " EXISTS (SELECT 1 FROM hub.work_placement p WHERE p.work_start = w.seq"
    " AND p.state IN ('placed', 'accepted', 'running'))"
    " FROM hub.work_start w WHERE w.session_id = %s AND w.ticket = %s AND w.caller = %s AND w.kind = %s"
    " FOR UPDATE OF w SKIP LOCKED"
)
NEW_SQL = (
    "INSERT INTO hub.work_start(session_id, ticket, caller, kind, cpus, memory_mib, disk_mib, created_at, expires_at,"
    " retry_at, operation_id, reason) VALUES(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    " ON CONFLICT (session_id, ticket, caller, kind) DO NOTHING"
)
"""A new ticket, due at once; a ticket another transaction holds (`TICKET_SQL` read none) is there already."""
EXISTS_SQL = "SELECT 1 FROM hub.work_start WHERE session_id = %s AND ticket = %s AND caller = %s AND kind = %s"
KEEP_SQL = "UPDATE hub.work_start SET expires_at = GREATEST(expires_at, %s) WHERE seq = %s AND target IS NULL"
"""The poll renews its ticket's time, as every poll does; never that of a grant or a lapsed one, which only a judgement
settles."""
REFUSED_SQL = (
    "UPDATE hub.work_start SET target = NULL, granted_at = NULL, expires_at = %s, retry_at = %s, reason = %s,"
    " disk_mib = %s, memory_mib = %s WHERE seq = %s"
)
STILL_REFUSED_SQL = (
    f"{EXISTS_SQL} AND closed_at IS NULL AND target IS NULL AND reason = '{starts.REFUSED}' AND retry_at > %s"
)
"""The ticket is as `left` wrote the refusal: no later poll was judged since."""
REASON_SQL = "SELECT reason FROM hub.work_start WHERE session_id = %s AND ticket = %s AND caller = %s AND kind = %s"
ENDS_SQL = (
    "UPDATE hub.work_start SET retry_at = %s, reason = COALESCE(%s, reason)"
    " WHERE session_id = %s AND ticket = %s AND caller = %s AND kind = %s AND closed_at IS NULL"
)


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
    """The answer to a request that is to be judged while another transaction holds the placement lock (module
    docstring), with the checks of the judged path that need no lock. `placed`: a start of the kind `work` the hub
    places on any device (`agent_hub.workplace.store`)."""
    key, lease = (req.session_id, req.ticket, device, req.kind), now + starts.LEASE
    state = db.execute(SESSION_SQL, (req.session_id,)).fetchone()
    if state is None or starts.over(db, device, req, task_id, *state):
        return starts._close(db, key, now, operation=req.operation_id)
    if req.kind == "run":
        assert req.operation_id is not None
        runplace.served(now)
        runplace.check_operation(
            db, req.operation_id, session_id=req.session_id, task_id=task_id, device=device, cpus=req.cpus, key=key
        )
        need, disk_need = starts._run_sizes(req.cpus, starts.run_classes(req.cpus, req.declared))
    elif placed:
        runplace.served(now)  # the hub's time of serving is one for both placements
        need, disk_need = work.sizes(req.cpus)
    else:
        own = starts._need(req, vm_class)
        if own is None or vm_class is None:
            ended = starts._unoffered_placed(db, device, req, now, key)
            if ended is not None:
                return ended
            raise HubError("request_invalid")
        need, disk_need = own, disk.need_mib(req.cpus, vm_class)
    row = db.execute(TICKET_SQL, key).fetchone()
    if row is not None:
        return _left_open(db, device, req, now, row=row, need=need, disk_need=disk_need, placed=placed)
    if req.action == "refuse" and not placed:  # a refusal opens no ticket (a placed start takes it as a poll)
        return _waits(req, None) if db.execute(EXISTS_SQL, key).fetchone() else {"state": "closed"}
    first = starts.TURN if req.kind == "run" else None  # an open run ticket without a reason is a placed one
    db.execute(NEW_SQL, (*key, req.cpus, need, disk_need, now, lease, now, req.operation_id, first))
    return _waits(req, None)


def _left_open(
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
    seq, cpus, memory, operation, closed, created, reason, live_placement = row
    lease = now + starts.LEASE
    # only a refusal of the device's own grant ends one; a placed start is refused by its target alone
    refusal = req.action == "refuse" and req.kind != "run" and not placed
    if req.kind == "run" and (cpus != req.cpus or operation != req.operation_id):
        raise HubError("id_conflict")
    if cpus != req.cpus or (req.kind == "ci" and memory != need):
        raise HubError("request_invalid")
    if closed or live_placement:
        return _waits(req, None)  # its next poll is answered without a judgement, or the worker settles it
    if refusal:
        db.execute(REFUSED_SQL, (lease, now + starts.RETRY, starts.REFUSED, disk_need, need, seq))
        return _waits(req, None)
    if reason in starts.BOUNDED:
        since = created
        if req.kind == "run":
            _failed, last_ended = runplace.failed_attempts(db, seq)
            since = created if last_ended is None else max(created, last_ended)
        if now - since >= starts.BACKSTOP + GRACE:
            most = None if req.kind == "run" or placed else starts.source_max(db, device)
            answer = starts.waited(most, disk_need, req.cpus, now - since, reason)
            return starts._end(db, seq, reason, answer, now)
    db.execute(KEEP_SQL, (lease, seq))
    return _waits(req, reason)


def _waits(req: starts.Request, reason: str | None) -> dict[str, Any]:
    if req.kind == "run":
        return {"state": "unplaced", "reason": reason or starts.PENDING, POLL_AFTER: POLL_AFTER_MS}
    return {"state": "waiting", POLL_AFTER: POLL_AFTER_MS}


def judge(
    db: room.Connection, device: UUID, req: starts.Request, now: datetime, *, context: HubContext, effects: Effects
) -> None:
    """Judge the ticket of `req` as its request would have, with the placement lock held by the caller's transaction,
    which holds no row yet. The final answer `impossible` is taken back to its reason (module docstring)."""
    key = (req.session_id, req.ticket, device, req.kind)
    if req.action == "refuse" and db.execute(STILL_REFUSED_SQL, (*key, now)).fetchone() is None:
        return
    ends = False
    reason: str | None = None
    with db.transaction() as judgement:
        answer = starts.dispatch(
            db,
            device,
            req,
            now,
            context.config.device_online_seconds,
            effects=effects,
            switches=context.config.features,
        )
        if answer["state"] == starts.IMPOSSIBLE:
            found = db.execute(REASON_SQL, key).fetchone()
            ends, reason = True, None if found is None else found[0]
            raise psycopg.Rollback(judgement)
    if ends:
        db.execute(ENDS_SQL, (now, reason, *key))


@dataclass(frozen=True)
class Entry:
    """A request whose judgement is open, until when (`time.monotonic`) the worker tries it and since when its ticket is
    open here without a judgement, whatever polls came meanwhile."""

    context: HubContext
    device: UUID
    req: starts.Request
    until: float
    since: float


_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="work-start")
_lock = threading.Lock()
_pending: OrderedDict[Key, Entry] = OrderedDict()  # the tickets not judged yet, each once, oldest first
_drain: dict[str, Future[None]] = {}  # "drain": the one drain scheduled or running on the worker


def after(context: HubContext, device: UUID, req: starts.Request, answer: Mapping[str, Any]) -> None:
    """After the commit of a request that answered `answer`: queue its judgement when `left` answered it."""
    if POLL_AFTER in answer:
        queue(context, device, req)


def queue(context: HubContext, device: UUID, req: starts.Request) -> None:
    """The ticket's judgement pending once on the worker, at the place it has already: a poll never takes the place of
    a refusal that waits there, a refusal takes that of a poll."""
    key = (device, req.session_id, req.ticket, req.kind)
    with _lock:
        kept = _pending.get(key)
        chosen = kept.req if kept is not None and req.action == "poll" else req
        now = time.monotonic()
        _pending[key] = Entry(context, device, chosen, now + GIVE_UP_S, now if kept is None else kept.since)
        if "drain" not in _drain:
            # the worker thread carries no context: its statements count under `signal work-start` (http.timing)
            _drain["drain"] = _worker.submit(timing.owned("signal", "work-start", _drained))


def _drained() -> None:
    """On the worker: the pending judgements, oldest first, until none is left."""
    while True:
        with _lock:
            if not _pending:
                del _drain["drain"]
                return
            key, entry = _pending.popitem(last=False)
        try:
            done = _judged(entry)
        except Exception:
            LOG.error("work_start.judgement_failed kind=%s", entry.req.kind, exc_info=True)
            continue
        if done:
            continue
        if time.monotonic() >= entry.until:
            LOG.warning("work_start.judgement_left kind=%s", entry.req.kind)
            continue
        with _lock:
            newer = _pending.get(key)  # a request of the ticket that came meanwhile; the ticket keeps its age
            _pending[key] = entry if newer is None else replace(newer, since=entry.since)


def _judged(entry: Entry) -> bool:
    """One try of an entry; False when the placement lock or a row of the start was held."""
    context = entry.context
    if context.pool.closed:
        return True
    effects = Effects()
    try:
        with transaction(context.pool) as db:
            if time.monotonic() - entry.since >= QUEUE_AFTER_S:
                occupancy.lock(db)
            elif not occupancy.lock_within(db, WORKER_WAIT_MS):
                return False
            judge(db, entry.device, entry.req, context.clock(), context=context, effects=effects)
    except HubError as refused:
        if refused.code != "unavailable":
            return True  # its next poll is refused the same way and tells the runner
        time.sleep(PAUSE_S)
        return False
    effects.flush()
    return True


def wait() -> None:
    """Wait until every queued judgement was made or given up, also what was queued meanwhile (tests)."""
    while (drain := _drain.get("drain")) is not None:
        drain.result()
