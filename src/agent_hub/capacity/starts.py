"""Admission of session-owned work starts. The hub owns order, reservations and retries.

Waiting rows carry only a caller, never a destination. Polls renew a short lease. The
placement lock serializes grants with session placement and safe session releases.
Work requires a live local session. CI also accepts the assigned controller of a linked pull request.
When the target differs, the session release protocol must complete before that runner can execute anything.

Lock order (`dispatch`): the caller is authenticated without a lock, then the placement lock - the global audit lock,
`agent_hub.scheduler.occupancy.lock` - is taken while the request holds no row, and only then the task row and the
session row, each `SKIP LOCKED`, as the jobs that take the audit lock before a task do (`agent_hub.capacity.rebalance`,
`agent_hub.failover.sweep`). A writer that holds the audit lock and then waits for the task (a registration of
`agent_hub.operations.register`, a prompt whose event appends its audit row before `lock_task`) and a writer that holds
the task and then waits for the audit lock (`agent_hub.sessions.taskstate`) can therefore never close a cycle with a
work start: the task and session rows were taken first, before the audit lock, until the deadlocks of 2026-12-18 on
this route. A task or session row another writer holds answers `agent_hub.errors.busy` (`503`, `Retry-After: 1`):
nothing changed, and the runner polls the same ticket with the same action again. A `close` takes no row lock at all:
it only ends the caller's own ticket.

Without the placement lock (`_unjudged`, ADR-1191): only a judgement may give a grant, so only a judgement takes the
placement lock. A `close` takes neither that lock nor a row (above). A `poll` that renews a live grant, waits out its
retry time or waits for the release of its task never counts a device and never sets a target (it only voids one): it
takes the task and session rows (`SKIP LOCKED`, as above) and its own ticket, and answers without the global audit
lock. The release mark it reads
is serialized by the session row it holds, as in the judged path, and a grant is still only written under the
placement lock, so the one open grant of a device and the order of its tickets hold. A new ticket and a ticket the
unlocked read finds due (no live grant, no release asked, its retry time passed) go to the judged path at once,
which reads every row again under the lock; one that became due after that read is handed over as well, after the
savepoint of `_unjudged` is rolled back, so the request takes the placement lock while it holds no row. Before this,
every poll queued behind every audit writer (production 2026-12-19: 6090 of 6093 work starts over 100 ms in four
minutes, the advisory lock their slowest statement).

The disk decides like the RAM (contracts/changes/WORK-DISK.md, `agent_hub.capacity.disk`): the caller's own device
gets no grant while the disk of the VM does not fit there now (the ticket waits with the reason `disk` and holds
neither the device's one grant nor its turn), a target of a move must hold the disk now, and a start that no device can
ever hold ends at once with the state `impossible` and a message that names the disk - the ticket is closed, so no
poll waits for it. A start the hub does not place off its caller's device today (a CI check, a subagent, a session
without the move of `capacity.move`; "Room elsewhere" below) is impossible as soon as that device can never hold the
disk; a main session that may move is
impossible only while no other candidate of its task could ever hold it. Each ticket without a grant keeps the reason
of its latest judgement (`REASONS`), which the device monitoring counts (`waiting`).

Where only the disk of the caller's ready agent pool VMs (unassigned warm VMs of the sessions) closes the gap
(`disk.YIELD`), a target of a move with headroom comes first; only when the start stays on the caller (no target, a
subagent, a CI check, a cooldown, a `busy` release) does the hub grant it with the order to give that disk back
(`GRANT_YIELD`): the reserve yields only when it alone blocks the start, nothing assigned is touched, the work VM quota
still bounds the start, and the pool refills by itself once the disk is free again.

Every wait for the disk or for a move has an end (`BACKSTOP`): a ticket that waited that long for either ends with
`impossible` and the reason `wait`, also while another device could hold it later or while its task's release is
answered `busy` again and again; after a `busy` the hub asks no new release for `BUSY_HOLD`. The answer is final for
the ticket only: the session decides whether it asks again, for the same or a smaller size.

The one-core rule of every work VM (ADR-2054, the switch `work_vm_one_core_all`): while it is on, a
ticket of the kind `work` above `agent_hub.sessions.work_cap.start_cap` ends at once with `impossible` and the reason
`cap`, whatever the device asks; the kind `ci` is judged as before.

Room elsewhere (ADR-2020 D-2020-14, ML-18 of docs/platform/runner-host-inventory.md): every judgement that gives no
grant records on the ticket whether another eligible device of the task passed the tests a grant there would need
(`_room_elsewhere`): it offers the size and holds no open grant (`_offering`), is eligible and not strained by the
scheduler's judgement, its disk fits now with what the hub granted there since it measured (`disk.judge` with the
candidate's reservations), and its RAM covers the start with everything booked there (`room.has_room` with
`room.booked_mib`, at most `WEIGHED` devices read per judgement, shared with the move). A judgement that asks a move
records true (its target passed the same tests). `hub.work_start.room_elsewhere` keeps true once it was true
(migration `20261222190010_work_start_room_elsewhere`): it is the measure of the binding that ML-18 ends - a ticket of
the kind `work` that waited more than 60 s, or got no grant, while it was true waited only because the start is bound
to its session's device. That binding is not a rule (D-2020-14) and ends with the second part of ML-18
(`agent_hub.workplace.store`): while the switch `work_vm_anywhere` is on and the caller announced `work.placed`, a start
of the kind `work` - a main session's and a subagent's alike - is placed on the first eligible device with room by the
order of ADR-1452, the caller's own device one candidate among the others, without `stay()`, `stays` or a move of its
task (`rebalance.consider` is not called), and a judgement without a placement records `room_elsewhere` false (no
other device had room, or it would have been placed there). Otherwise the caller's own device is still the only device
a work VM starts on, a subagent's and a CI check's included (`pinned`), and a main session reaches another device only
by the move of its task (`_move`). The kind `ci` stays on its controller until ML-20.
The switch gates only new placements. A ticket the hub placed while it was on and that comes back on this path (the
switch went off, or its caller no longer announces `work.placed`) is never answered as the caller's own grant: a grant
on another device than its caller, a live placement or a size of another class (`_foreign`) makes it judged anew under
the placement lock in the caller's class, its unstarted placement withdrawn (`work.withdraw`: the target deletes the
VM); a close ends that placement too (`_close`), and a closed ticket whose VM started on a placement answers it. The
placement's reports and its cancel stay served (`agent_hub.workplace.routes`), so a VM that runs keeps running until
its source releases it.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from agent_hub.capacity import disk, marks, rebalance, room
from agent_hub.crypto.encoding import format_time
from agent_hub.device.features import CAPACITY_MOVE, announced
from agent_hub.errors import HubError, busy
from agent_hub.features import Switches
from agent_hub.scheduler import load, occupancy
from agent_hub.scheduler.core import Candidate, judge
from agent_hub.sessions import work_cap
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import TaskRow
from agent_hub.vm_size import CLASSES, memory_mib, offered_sql
from agent_hub.workplace import store as work

LEASE = timedelta(seconds=30)
RETRY = timedelta(seconds=3)
IMPOSSIBLE = "impossible"
"""The final answer to a start that no device of its session can ever hold (module docstring)."""
GRANT_YIELD = "grant_yield"
"""The judgement of a grant on the caller's device whose disk fits only with its ready agent pool VMs' disk
(`disk.YIELD`): the answer `{state: grant_yield}`, the hub's order to give that disk to the start (the runner claims
only unassigned pool VMs, `agent_runner.vm.pool.Pool.claim_ready`)."""
TURN, BUSY, DISK, MOVING, REFUSED = "turn", "busy", "disk", "moving", "refused"
REASONS = (TURN, BUSY, DISK, MOVING, REFUSED)
"""Why a ticket has no grant (`hub.work_start.reason`, migration `20261218034512_work_start_reason`): an older due
ticket of the device goes first (`turn`), the device holds another open grant (`busy`), the disk does not fit now
(`disk`), the task's release to another device was asked (`moving`), or the device refused its grant physically
(`refused`). A ticket not judged yet has none."""
WAIT = "wait"
"""The reason of the answer `impossible` when the backstop ended a wait (`BACKSTOP`); `disk` when no device can ever
hold the size."""
BACKSTOP = timedelta(seconds=300)
"""The longest a ticket waits for the disk or for the move of its task (`BOUNDED`) from its first poll: then the hub
ends it with `impossible` and the reason `wait`, whatever another device might give later or however often a move is
answered `busy` - a wait without an end is a bug (owner, 2026-12-03). It ends the ticket well before the runner's own
deadline (`WORKVM_QUEUE_SECONDS`, 900 s), so the session learns why at once and asks for less or again on its own
decision, never by a silent repetition."""
BOUNDED = frozenset({DISK, MOVING})
"""The reasons the backstop bounds: a wait for room that only ending VMs or a move can give. The queue of a device
with room (`turn`, `busy`) and the runner's physical refusal (`refused`) keep the runner's deadline."""
BUSY_HOLD = timedelta(seconds=60)
"""After the device answered a release of the session `busy` (`hub.session.release_outcome`, a turn or an operation of
the task runs, `agent_hub.capacity.marks.settle`), the start asks no new release for this long: the hub does not ask the
same busy device again every retry interval, and the backstop ends the wait if the task stays busy. None of the
existing windows does this job: `rebalance.cooling` (`marks.MOVE_COOLDOWN`) holds a task after a move that happened,
`rebalance.requested_lately` with `REBALANCE_PER_ROUND` bounds the releases one source device is asked per round of
the job, and `marks.busy` tells from the hub's own data whether a task is busy before it asks; this one holds after
the device itself answered `busy` to the session's last release (`hub.session.release_outcome`)."""
Verdict = tuple[str, str | None]
"""The state of a judged ticket and the reason it has no grant (None with a grant)."""
Judgement = tuple[str, str | None, bool | None]
"""A `Verdict` and whether another eligible device had room for the start (module docstring, "Room elsewhere"); None
with a grant, which records nothing."""
Eligible = tuple[tuple[int, Candidate, Any], ...]
"""The eligible candidates of a judgement in the scheduler's order (`agent_hub.scheduler.core.Judged.eligible`)."""
WEIGHED = 4
"""The targets of a move one admission weighs with their bookings at most, the least occupied first, among those with
room by their reported RAM (ADR-1191: each costs a few statements, so the call stays within 100 ms however many devices
the workgroup has)."""


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: UUID
    ticket: str = Field(pattern=r"^[0-9a-f]{16}$")
    cpus: int = Field(strict=True, ge=1, le=64)
    kind: Literal["work", "ci"]
    action: Literal["poll", "refuse", "close"]


def _admit(
    db: room.Connection,
    task: TaskRow,
    source: room.Device,
    req: Request,
    now: datetime,
    *,
    need: int,
    disk_need: int,
    online: int,
    effects: Effects,
    pinned: bool,
    cooling: bool,
    refused: bool,
    turn: bool,
) -> Judgement:
    """`grant` on the caller's device, `moving` when the task's release to a better device was asked, `impossible`
    when no device the start may use can ever hold its disk, else `waiting`, each with the reason it has no grant
    (`REASONS`) and, without a grant, whether another eligible device had room for it (module docstring, "Room
    elsewhere"). The caller's own device is the fallback whatever its reported RAM strain: its runner frees room at the
    start (idle VMs give way, ADR-364), and its physical check with `refuse` decides (13-work-vm.md section 2). Its
    disk is judged first (`agent_hub.capacity.disk`): a start whose disk does not fit there now gets no grant there, so
    it never takes the device's one grant only to refuse it. `source`: the caller's device as `dispatch` read it, whose
    capacity also sizes the grant's disk (`disk.clone_mib`)."""
    caller = str(source.device_id)
    # what the hub granted on the caller since it measured counts as taken (#1855: a closed grant whose VM the next
    # heartbeat does not show yet, a session VM created meanwhile), never the ticket judged now (its grant is void)
    reserved = disk.reservations(db, [caller], now).get(caller, disk.NONE)
    local_disk = disk.judge(source.capacity, disk_need, reserved=reserved)
    free = caller in _offering(db, [caller], req.cpus, now)
    # the bookings of the devices weighed in this judgement (`room.booked_mib`), shared by the move and the record of
    # room elsewhere: at most `WEIGHED` devices are read, however both use them (ADR-1191)
    bookings: dict[str, int] = {}

    def judged(verdict: Verdict, eligible: Eligible | None = None) -> Judgement:
        """`verdict` with the record of room elsewhere when it gives no grant; `eligible`: the candidates this
        judgement ranked already, else read now without taking a turn of the scheduler (it decides nothing)."""
        state, reason = verdict
        if state in ("grant", GRANT_YIELD):
            return state, reason, None
        if eligible is None:
            eligible = _eligible(
                db, task, caller, cpus=req.cpus, now=now, online=online, disk_need=disk_need, locked=False
            )[2]
        return state, reason, _room_elsewhere(db, caller, eligible, need=need, now=now, bookings=bookings)

    def stay() -> Verdict:
        """The judgement on the caller's own device (the reason with the most to say first): a grant with the order to
        give the ready agent pool's disk back (`GRANT_YIELD`) where only that disk lets the start fit."""
        if local_disk not in (disk.FITS, disk.YIELD):
            return "waiting", DISK
        if not free:
            return "waiting", BUSY
        if refused:
            return "waiting", REFUSED
        if turn:
            return "waiting", TURN
        return (GRANT_YIELD if local_disk == disk.YIELD else "grant"), None

    if pinned:
        # Today's state, not a rule (module docstring, "Room elsewhere"): a CI check runs on its controller and, while
        # the switch `work_vm_anywhere` is off or the caller lacks `work.placed`, a subagent's work VM starts on its
        # session's device, so only the caller's device is judged for the grant - and a disk it can never hold ends the
        # start. With the switch on and the feature a work start never reaches here (`agent_hub.workplace.store`, where
        # nothing is pinned but the kind `ci`). Without a grant the other devices are judged for the record.
        return judged((IMPOSSIBLE, DISK) if local_disk == disk.NEVER else stay())
    if cooling or _answered_busy(db, req.session_id, now):
        # a session moved a moment ago stays until its cooldown ends (ADR-631), one whose release the device answered
        # `busy` a moment ago is not asked again yet (`BUSY_HOLD`); then it may move again, and the backstop bounds it
        return judged(stay())
    # the workgroup's devices are read once: the plan of a move (`room.plan`) takes the same rows, read in this
    # transaction with nothing written since (ADR-1191: each read of them costs a statement over every device)
    read, candidates, eligible = _eligible(
        db, task, caller, cpus=req.cpus, now=now, online=online, disk_need=disk_need, locked=True
    )
    if _move(
        db,
        task,
        req=req,
        now=now,
        source=source,
        eligible=eligible,
        # the caller keeps its place only where its disk fits now: where it would need its warm agent pool, a target
        # with headroom is weighed first, and the pool gives its disk only when no move is to be had (`stay`)
        stays=local_disk == disk.FITS,
        need=need,
        online=online,
        effects=effects,
        read=read,
        bookings=bookings,
    ):
        return "moving", MOVING, True  # its target passed the tests of room elsewhere
    if local_disk == disk.NEVER and not _ever_elsewhere(db, caller, candidates, req.cpus, disk_need):
        return judged((IMPOSSIBLE, DISK), eligible)
    return judged(stay(), eligible)


def _eligible(
    db: room.Connection,
    task: TaskRow,
    caller: str,
    *,
    cpus: int,
    now: datetime,
    online: int,
    disk_need: int,
    locked: bool,
) -> tuple[list[Candidate], list[Candidate], Eligible]:
    """The workgroup's candidates as read (`load.candidates`), those of the task (its owner, program and model), and,
    in the scheduler's order, the eligible ones a start could go to: the caller, and every other device that offers the
    size and holds no open grant (`_offering`), is not strained and whose disk fits now. `locked`: the judgement may
    give a grant or ask a move and takes its turn of the scheduler (`load.refreshed`); false for the record of room
    elsewhere alone, which decides nothing."""
    read = load.candidates(db, task.wg_id, now, online)
    found = load.inputs(db, task.wg_id, now, online, owner=task.owner_id, task=task.id, read=read)
    candidates = load.with_model(db, found.candidates, load.task_model(db, task.id))
    allowed = _offering(db, [item.device_id for item in candidates if item.device_id != caller], cpus, now)
    available = [
        item
        for item in candidates
        if item.device_id == caller
        or (
            item.device_id in allowed
            and not item.capacity.strain()
            and disk.judge(item.capacity, disk_need, reserved=item.reserved) == disk.FITS
        )
    ]
    return read, candidates, judge(load.refreshed(db, available, locked=locked), now, strain=True).eligible


def _room_elsewhere(
    db: room.Connection, caller: str, eligible: Eligible, *, need: int, now: datetime, bookings: dict[str, int]
) -> bool:
    """Whether a device of `eligible` other than the caller has room for the start (module docstring, "Room
    elsewhere"): its reported RAM covers the start (a test in memory), then with everything booked there. The bookings
    are read for at most `WEIGHED` devices per judgement, together with those the move read (`bookings`, filled in
    here); once that many are read, a device not yet read is passed and the devices read already are still judged, and
    when none of them has room the answer is false (ADR-1191: a bounded number of statements)."""
    for _, item, _fit in eligible:
        if item.device_id == caller or not room.has_room(item, need, 0):
            continue
        if item.device_id not in bookings:
            if len(bookings) >= WEIGHED:
                continue
            bookings[item.device_id] = room.booked_mib(db, item.device_id, now)
        if room.has_room(item, need, bookings[item.device_id]):
            return True
    return False


def _move(
    db: room.Connection,
    task: TaskRow,
    *,
    req: Request,
    now: datetime,
    source: room.Device,
    eligible: tuple[tuple[int, Candidate, Any], ...],
    stays: bool,
    need: int,
    online: int,
    effects: Effects,
    read: list[Candidate],
    bookings: dict[str, int],
) -> bool:
    """Whether the task's release to a target of `eligible` was asked; `stays`: the caller's own device holds the
    start's disk now, so it comes first where it ranks; `read`: the workgroup's candidates `_admit` read, which the
    plan of the move takes instead of reading them again; `bookings`: the bookings read in this judgement, filled in
    here (`_room_elsewhere` reads none of them again).

    ADR-1452: the order `judge` returns (the smallest occupancy first, the load score only between equal devices).
    A target without room by its reported RAM is passed in memory. The bookings of a device are read only once it is
    weighed as the target of a move, for at most `WEIGHED` devices (ADR-1191: a bounded number of statements, never
    one per candidate of the workgroup); without any target of a move, or once that many targets had no room after
    their bookings, the search ends and the start stays where it is."""
    plan = None
    for _, item, _fit in eligible:
        if item.device_id == source.device_id:
            if stays:
                return False  # the caller's own device comes first: the start stays there
            continue  # its disk does not fit there now: the devices after it are weighed as targets as well
        if plan is None:
            plan = room.for_moves(db, room.plan(db, task, source, now, online, read=read))
        if not plan.candidates:
            return False  # no device may take a move of this task (`capacity.move`, room): it starts where it is
        matches = [(p, c) for p, c in zip(plan.candidates, plan.judged, strict=True) if p.device_id == item.device_id]
        if not matches:
            continue
        placement, candidate = matches[0]
        if not room.has_room(item, need, 0) or not room.has_room(candidate, plan.need_mib + need, 0):
            continue  # no room even before its bookings (a test in memory, no statement): the next target
        if len(bookings) >= WEIGHED:
            return False  # that many targets had room only before their bookings: the start stays here, and the
            # next judgement of this ticket (it waits again after a `refuse`) or the rebalance job weighs again
        booked = bookings[item.device_id] = room.booked_mib(db, item.device_id, now)
        if not room.has_room(item, need, booked) or not room.has_room(candidate, plan.need_mib + need, booked):
            continue
        chosen = replace(plan, candidates=(placement,), judged=(candidate,), need_mib=plan.need_mib + need)
        # A busy task cannot be moved by dispatching another copy of its command: it starts where it is.
        return rebalance.consider(
            db, source, (task.id, req.session_id), now, online=online, effects=effects, chosen=chosen
        )
    return False


def _answered_busy(db: room.Connection, session: UUID, now: datetime) -> bool:
    """The session's newest release was asked within `BUSY_HOLD` and its device answered it `busy`."""
    row = db.execute(
        "SELECT 1 FROM hub.session WHERE id=%s AND release_outcome='busy' AND release_requested_at > %s",
        (session, now - BUSY_HOLD),
    ).fetchone()
    return row is not None


def _ever_elsewhere(db: room.Connection, caller: str, candidates: list[Candidate], cpus: int, disk_need: int) -> bool:
    """Whether a start the caller's device can never hold may still go elsewhere one day: the caller announced the
    move of `capacity.move` (else no release of its session is ever asked, `room.for_moves`) and another candidate of
    the task, online or not, offers the size and could ever hold the disk (`disk.judge` not `NEVER`)."""
    if not announced(db, caller, CAPACITY_MOVE):
        return False
    others = [
        item.device_id
        for item in candidates
        if item.device_id != caller and disk.judge(item.capacity, disk_need) != disk.NEVER
    ]
    if not others:
        return False
    found = db.execute(
        f"SELECT 1 FROM hub.device d WHERE d.id = ANY(%s::uuid[]) AND {offered_sql('d', '%s::integer')} LIMIT 1",
        (others, cpus),
    ).fetchone()
    return found is not None


def _offering(db: room.Connection, devices: list[str], cpus: int, now: datetime) -> set[str]:
    """The devices among `devices` that offer the size and hold no other open grant (one start at a time each)."""
    if not devices:
        return set()
    offers = db.execute(
        "SELECT d.id::text FROM hub.device d WHERE d.id = ANY(%s::uuid[])"
        f" AND {offered_sql('d', '%s::integer')}"
        " AND NOT EXISTS (SELECT 1 FROM hub.work_start w WHERE w.target=d.id"
        " AND w.closed_at IS NULL AND w.expires_at > %s)",
        (devices, cpus, now),
    ).fetchall()
    return {row[0] for row in offers}


LIVE = ("working", "idle", "prompt_delivering", "resuming")
"""The session states in which a work start of the session is judged; in any other the ticket is closed."""


def _close(db: room.Connection, key: tuple[Any, ...], now: datetime) -> dict[str, Any]:
    """End the caller's own open ticket `key` (session, ticket, caller, kind) and its grant; a ticket of the kind `work`
    also ends its placement that has not started (`work.close`), whether the switch `work_vm_anywhere` is on or off, so
    a placement made while it was on is never left live behind a closed ticket."""
    if key[3] == "work":
        return work.close(db, key, now)
    db.execute(
        "UPDATE hub.work_start SET closed_at=%s,target=NULL"
        " WHERE session_id=%s AND ticket=%s AND caller=%s AND kind=%s"
        " AND closed_at IS NULL",
        (now, *key),
    )
    return {"state": "closed"}


def _owner(db: room.Connection, device: UUID, req: Request) -> tuple[UUID, str | None]:
    """The task of the authenticated session and the caller's VM class, read without a lock (module docstring, "Lock
    order"); `403 forbidden` for a session the caller may not start work for."""
    owner = db.execute(
        "SELECT s.task_id, d.vm_class FROM hub.session s JOIN hub.device d ON d.id=%s"
        " WHERE s.id=%s AND (s.device_id=d.id OR (%s AND EXISTS"
        " (SELECT 1 FROM hub.pr_link l WHERE l.session_id=s.id AND l.task_id=s.task_id)"
        " AND EXISTS (SELECT 1 FROM hub.wg_device a WHERE a.device_id=d.id"
        " AND a.wg_id=s.wg_id AND a.unassigned_seq IS NULL)))",
        (device, req.session_id, req.kind == "ci"),
    ).fetchone()
    if owner is None:
        raise HubError("forbidden")
    return owner[0], owner[1]


def _lock_owner(db: room.Connection, device: UUID, req: Request, task_id: UUID) -> tuple[TaskRow, Any]:
    """The task, then the session, each `SKIP LOCKED` under the placement lock (module docstring, "Lock order"):
    `agent_hub.errors.busy` while another writer holds either, so the request never waits for a row while it holds the
    audit lock."""
    found = db.execute(
        "SELECT id, org_id, wg_id, owner_id, state, state_reason FROM hub.task WHERE id=%s"
        " FOR NO KEY UPDATE SKIP LOCKED",
        (task_id,),
    ).fetchone()
    if found is None:
        raise busy()  # the session's task exists (its foreign key): another writer holds it
    task = TaskRow(*found)
    session = db.execute(
        f"SELECT s.task_id,s.state,t.state,s.depth,t.moved_at,{marks.OPEN_SQL} FROM hub.session s"
        " JOIN hub.task t ON t.id=s.task_id WHERE s.id=%s AND s.task_id=%s AND (s.device_id=%s OR %s)"
        " FOR NO KEY UPDATE OF s SKIP LOCKED",
        (req.session_id, task.id, device, req.kind == "ci"),
    ).fetchone()
    if session is None:
        raise busy()  # `_owner` found it under the same conditions: another writer holds it
    return task, session


_LIVE_PLACEMENT = "IN ('placed', 'accepted', 'running')"
PEEK_SQL = (
    f"SELECT w.closed_at, w.target IS NOT NULL AND w.target = w.caller AND w.expires_at > %s, w.retry_at <= %s,"
    f" {marks.OPEN_SQL}, w.seq, w.memory_mib, (w.target IS NOT NULL AND w.target <> w.caller)"
    f" OR EXISTS (SELECT 1 FROM hub.work_placement p WHERE p.work_start = w.seq AND p.state {_LIVE_PLACEMENT}),"
    " w.closed_at IS NOT NULL AND EXISTS (SELECT 1 FROM hub.work_placement p WHERE p.work_start = w.seq"
    " AND p.started_at IS NOT NULL)"
    " FROM hub.work_start w JOIN hub.session s ON s.id = w.session_id"
    " WHERE w.session_id=%s AND w.ticket=%s AND w.caller=%s AND w.kind=%s"
)
"""The unlocked read of `_unjudged`: one statement by the ticket's unique key. Besides its state it tells whether the
ticket carries a placement of ML-18 (`placed`: a grant on another device than the caller, or a live placement by
`work_placement_live`) and whether its VM started on one (`work_placement_ticket`); both are false for every ticket the
hub never placed, and a kind other than `work` is never placed."""
TICKET_SQL = (
    "SELECT seq,cpus,memory_mib,kind,target,closed_at,expires_at,retry_at,created_at,yield_pool,"
    f" EXISTS (SELECT 1 FROM hub.work_placement p WHERE p.work_start = seq AND p.state {_LIVE_PLACEMENT})"
    " FROM hub.work_start WHERE session_id=%s AND ticket=%s AND caller=%s AND kind=%s FOR UPDATE"
)
"""The ticket under its row lock, with whether it has a live placement (`work_placement_live`, one probe)."""


def _need(req: Request, vm_class: str | None) -> int | None:
    """The RAM of the start in the caller's class; None for a size the class does not offer (`request_invalid`)."""
    if vm_class is None or vm_class not in CLASSES or req.cpus not in CLASSES[vm_class].cpus:
        return None
    return memory_mib(req.cpus, vm_class)


def _foreign(
    req: Request, device: UUID, *, target: UUID | None, memory: int, need: int | None, live_placement: bool
) -> bool:
    """Whether a ticket on the path of today's answers carries what the hub placed while `work_vm_anywhere` was on
    (module docstring, "Room elsewhere"): a grant on another device than its caller, a live placement, or the size of
    another class. Such a grant is never the caller's own and its size is no request of the caller's: the ticket is
    judged anew in the caller's class, its live placement withdrawn (`work.withdraw`). Only the kind `work` is ever
    placed; for any other kind a size that differs stays `request_invalid`."""
    return req.kind == "work" and ((target is not None and target != device) or live_placement or memory != need)


class _Judge(Exception):
    """The ticket must be judged after all (its retry time passed and its task is not held): `_unjudged` rolls its
    savepoint back, so the request holds no row again before it takes the placement lock."""


def _unjudged(  # noqa: PLR0911 - a new, closed, placed, due and held ticket answer apart
    db: room.Connection, device: UUID, req: Request, now: datetime, *, task_id: UUID, vm_class: str | None
) -> dict[str, Any] | None:
    """The answer to a poll that grants nothing and judges nothing, without the placement lock (module docstring,
    "Without the placement lock"), or None when the ticket is to be judged: a new ticket, a refusal, or a ticket
    without a live grant whose retry time has passed. The rows are taken in the order and with the `SKIP LOCKED` of
    the judged path; the branches are those of `dispatch` after the lock, so the answer is the one the judged path
    would give - except for a closed ticket, which answers `closed` before the size and session checks (it is final
    either way)."""
    key = (req.session_id, req.ticket, device, req.kind)
    if req.action != "poll":
        return None
    peek = db.execute(PEEK_SQL, (now, now, *key)).fetchone()
    if peek is None:
        return None  # a new ticket is judged at once
    closed, live, due, held, seq, memory, placed, started = peek
    if closed is not None:
        # a closed ticket never opens again; one whose VM started on a placement answers it (`work.closed_answer`)
        return (work.closed_answer(db, seq) if started else None) or {"state": "closed"}
    if placed or (memory != _need(req, vm_class) and req.kind == "work"):
        # a ticket the hub placed while `work_vm_anywhere` was on, now on this path (module docstring, "Room
        # elsewhere"): its grant and its size are not the caller's own, so it is judged anew under the placement lock
        return None
    if due and not live and not held:
        # due by the unlocked read: judged at once, without taking its rows first; the judged path reads them all
        # again under the placement lock, so a change since this read is decided there
        return None
    # whether it is due depends on its task's release mark as well (a held ticket answers `moving` whatever its retry
    # time, and the backstop ends it there): decided under the row locks, handed to the judged path when it is due
    try:
        with db.transaction():
            return _unjudged_locked(db, device, req, now, task_id=task_id, vm_class=vm_class, key=key)
    except _Judge:
        return None


def _unjudged_locked(
    db: room.Connection,
    device: UUID,
    req: Request,
    now: datetime,
    *,
    task_id: UUID,
    vm_class: str | None,
    key: tuple[Any, ...],
) -> dict[str, Any]:
    """`_unjudged` inside its savepoint, with the task, session and ticket rows taken; `_Judge` when the ticket must be
    judged after all."""
    _task, session = _lock_owner(db, device, req, task_id)
    _task_id, state, task_state, _depth, _moved, held = session
    if (req.kind == "work" and state not in LIVE) or task_state == "closed":
        return _close(db, key, now)
    if vm_class is None or vm_class not in CLASSES or req.cpus not in CLASSES[vm_class].cpus:
        raise HubError("request_invalid")
    need = memory_mib(req.cpus, vm_class)
    disk_need = disk.need_mib(req.cpus, vm_class)
    row = db.execute(TICKET_SQL, key).fetchone()
    assert row is not None  # the unlocked read found it, and `hub.work_start` keeps its rows
    seq, cpus, memory, kind, target, closed, expires, retry, created, yielding, live_placement = row
    if (cpus, kind) != (req.cpus, req.kind) or (memory != need and req.kind != "work"):
        raise HubError("request_invalid")
    if closed is not None:
        return {"state": "closed"}
    if _foreign(req, device, target=target, memory=memory, need=need, live_placement=live_placement):
        raise _Judge  # placed by the hub meanwhile: judged anew under the lock, as the unlocked read would have
    if target is not None and not held and expires > now:
        db.execute("UPDATE hub.work_start SET expires_at=%s WHERE seq=%s", (now + LEASE, seq))
        return {"state": GRANT_YIELD if yielding else "grant"}
    if not held and retry <= now:
        # due after all (another request of the ticket changed it since the unlocked read): judged under the lock
        raise _Judge
    # as in the judged path: a grant it held is void, and so is its time (`disk.reservations` counts a grant by it)
    db.execute(
        "UPDATE hub.work_start SET target=NULL,granted_at=NULL,expires_at=%s,disk_mib=%s WHERE seq=%s",
        (now + LEASE, disk_need, seq),
    )
    if held:
        if now - created >= BACKSTOP:
            answer = waited(source_max(db, device), disk_need, req.cpus, now - created, MOVING)
            return _end(db, seq, MOVING, answer, now)
        db.execute("UPDATE hub.work_start SET retry_at=%s,reason=%s WHERE seq=%s", (now + RETRY, MOVING, seq))
        return {"state": "moving"}
    return {"state": "waiting"}


def dispatch(  # noqa: PLR0911, PLR0912, PLR0915 - terminal, leased, waiting, ended and placed tickets answer apart
    db: room.Connection,
    device: UUID,
    req: Request,
    now: datetime,
    online: int,
    *,
    effects: Effects,
    switches: Switches | None = None,
) -> dict[str, Any]:
    task_id, vm_class = _owner(db, device, req)
    key = (req.session_id, req.ticket, device, req.kind)
    # ML-18 (module docstring, "Room elsewhere"): behind `work_vm_anywhere` a work start of a caller that announced
    # `work.placed` is placed on any eligible device (`agent_hub.workplace.store`); one statement, only while it is on.
    # The switch gates only new placements: a ticket placed while it was on is settled on the path of today's answers
    # once it is off (`_unjudged`, `_foreign`, `_close`), and its placement's reports and cancel are served as before
    placed = req.kind == "work" and work.anywhere(db, switches, device)
    if req.action == "close":
        # only ends the caller's own ticket (and its placement that has not started): no placement lock
        return _close(db, key, now)
    cap = work_cap.start_cap(switches, req.kind)
    if cap is not None and req.cpus > cap:
        # ADR-2054 (module docstring, "The one-core rule"): a constant comparison before any row of the task or
        # session is taken; the caller's own open ticket of the size, one from before the switch, ends as a close
        _close(db, key, now)
        return work_cap.start_refused(req.cpus, cap)
    if placed:
        unjudged = work.unjudged(db, device, req, now, task_id=task_id)
    else:
        unjudged = _unjudged(db, device, req, now, task_id=task_id, vm_class=vm_class)
    if unjudged is not None:
        return unjudged
    occupancy.lock(db)  # the audit lock while the request holds no row (module docstring, "Lock order")
    task, session = _lock_owner(db, device, req, task_id)
    _task_id, state, task_state, depth, moved, held = session
    if (req.kind == "work" and state not in LIVE) or task_state == "closed":
        return _close(db, key, now)
    if placed:
        # the session's device is one candidate among the others: no `stay()`, no move of the task, a subagent's start
        # included (`pinned` holds only the kind `ci` on this path, until ML-20)
        return work.dispatch(db, device, req, now, online, task=task, key=key, effects=effects)
    if vm_class is None or vm_class not in CLASSES or req.cpus not in CLASSES[vm_class].cpus:
        raise HubError("request_invalid")
    need = memory_mib(req.cpus, vm_class)
    disk_need = disk.need_mib(req.cpus, vm_class)
    row = db.execute(TICKET_SQL, key).fetchone()
    if row is None:
        if req.action != "poll":
            return {"state": "closed"}
        inserted = db.execute(
            "INSERT INTO hub.work_start(session_id,ticket,caller,kind,cpus,memory_mib,disk_mib,created_at,"
            "expires_at,retry_at) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING seq",
            (*key, req.cpus, need, disk_need, now, now + LEASE, now),
        ).fetchone()
        assert inserted is not None
        seq, retry, created = inserted[0], now, now  # a new ticket has no grant, so no order to renew
    else:
        seq, cpus, memory, kind, target, closed, expires, retry, created, yielding, live_placement = row
        if (cpus, kind) != (req.cpus, req.kind) or (memory != need and req.kind != "work"):
            raise HubError("request_invalid")
        if closed is not None:
            return (work.closed_answer(db, seq) if req.kind == "work" else None) or {"state": "closed"}
        foreign = _foreign(req, device, target=target, memory=memory, need=need, live_placement=live_placement)
        if live_placement:
            # placed while `work_vm_anywhere` was on (module docstring, "Room elsewhere"): its unstarted placement is
            # withdrawn - its target deletes the VM - and the ticket is judged anew below in the caller's class
            work.withdraw(db, seq, now)
        if target is not None and req.action == "poll" and not held and expires > now and not foreign:
            # a live grant: the poll renews its lease, so a long physical check does not lose it; it answers the
            # grant's own kind, so a lost `grant_yield` is not repeated as a grant without the order
            db.execute("UPDATE hub.work_start SET expires_at=%s WHERE seq=%s", (now + LEASE, seq))
            return {"state": GRANT_YIELD if yielding else "grant"}
        # A lapsed lease that nobody closed (a slow check, a hub that did not answer) is taken up again: its grant is
        # void (another start may hold the device now), and the ticket keeps its place in the order.
    # a ticket of before migration 20261218034512_work_start_reason learns its disk at its next poll
    # judged again: a grant it held is void, and so is its time (`disk.reservations` never counts it against itself);
    # its RAM is the caller's class's again (a placed ticket's was its target's)
    db.execute(
        "UPDATE hub.work_start SET target=NULL,granted_at=NULL,expires_at=%s,disk_mib=%s,memory_mib=%s WHERE seq=%s",
        (now + LEASE, disk_need, need, seq),
    )
    if held:
        if now - created >= BACKSTOP:
            answer = waited(source_max(db, device), disk_need, req.cpus, now - created, MOVING)
            return _end(db, seq, MOVING, answer, now)
        db.execute("UPDATE hub.work_start SET retry_at=%s,reason=%s WHERE seq=%s", (now + RETRY, MOVING, seq))
        return {"state": "moving"}
    if retry > now and req.action != "refuse":
        return {"state": "waiting"}
    # While an older ticket of the same device is due (its retry time passed within the last interval and its runner
    # has not polled since), this ticket leaves the device's one local grant to it: the device's own starts keep their
    # order. It is judged in full all the same, so a move to another device is never held back, and it is judged again
    # after one retry interval like every ticket: no number of older tickets can starve it. Tickets that wait on
    # another device never count here, nor do tickets whose disk did not fit the device at their last judgement: they
    # would not take the grant, so a start too large for the device never holds back a smaller one (head of line).
    ahead = db.execute(
        "SELECT 1 FROM hub.work_start WHERE closed_at IS NULL AND target IS NULL AND seq<%s AND caller=%s"
        " AND expires_at>%s AND retry_at BETWEEN %s AND %s AND reason IS DISTINCT FROM %s LIMIT 1",
        (seq, device, now, now - RETRY, now, DISK),
    ).fetchone()
    source = room.device(db, device, now)
    result, reason, elsewhere = _admit(
        db,
        task,
        source,
        req,
        now,
        need=need,
        disk_need=disk_need,
        online=online,
        effects=effects,
        pinned=req.kind == "ci" or depth != 0,
        cooling=rebalance.cooling(moved, now),
        refused=req.action == "refuse",
        turn=ahead is not None,
    )
    if result == IMPOSSIBLE:
        answer = impossible(source_max(db, device), disk_need, req.cpus)
        return _end(db, seq, reason, answer, now, elsewhere=elsewhere)
    granted = result in ("grant", GRANT_YIELD)
    if not granted and reason in BOUNDED and now - created >= BACKSTOP:
        answer = waited(source_max(db, device), disk_need, req.cpus, now - created, reason)
        return _end(db, seq, reason, answer, now, elsewhere=elsewhere)
    # a grant reserves the disk its clone takes, the larger of its class disk and the work image's clone base, as it was
    # admitted (`disk.clone_mib`): `diskroom.reservations` counts it - also once the ticket closed - until the next
    # measurement holds it (release review of #1895); a ticket without a grant keeps its class disk
    reserve = disk.clone_mib(source.capacity, disk_need) if granted else disk_need
    db.execute(
        "UPDATE hub.work_start SET target=%s,granted_at=%s,retry_at=%s,reason=%s,yield_pool=%s,disk_mib=%s,"
        f"{ELSEWHERE_SQL} WHERE seq=%s",
        (
            device if granted else None,
            now if granted else None,
            now + RETRY,
            reason,
            result == GRANT_YIELD,
            reserve,
            elsewhere,
            elsewhere,
            seq,
        ),
    )
    return {"state": result}


ELSEWHERE_SQL = "room_elsewhere=COALESCE(room_elsewhere OR %s::boolean, room_elsewhere, %s::boolean)"
"""The record of room elsewhere (module docstring), its judgement given twice: true once true, false only while it
was never true, unchanged by a grant (None)."""


def _end(
    db: room.Connection,
    seq: int,
    reason: str | None,
    answer: dict[str, Any],
    now: datetime,
    *,
    elsewhere: bool | None = None,
) -> dict[str, Any]:
    """A final answer: the ticket is closed, so no poll waits for it and the monitoring no longer counts it; a judgement
    that ended it records room elsewhere (`elsewhere`, module docstring), the end of a held move changes none."""
    db.execute(
        f"UPDATE hub.work_start SET closed_at=%s,reason=%s,{ELSEWHERE_SQL} WHERE seq=%s",
        (now, reason, elsewhere, elsewhere, seq),
    )
    return answer


def source_max(db: room.Connection, device: UUID) -> int | None:
    """The most disk one work VM can ever get on the device (`disk.MAX` of its capacity), None while it reports none."""
    row = db.execute("SELECT (capacity->>%s)::bigint FROM hub.device WHERE id=%s", (disk.MAX, device)).fetchone()
    return None if row is None or row[0] is None else int(row[0])


def impossible(max_mib: int | None, need: int, cpus: int) -> dict[str, Any]:
    """The answer `impossible` with the reason `disk` (module docstring): the disk the size needs and the most the
    session's device gives one VM, and a message that says what the requester can do."""
    most = "" if max_mib is None else f"; its device gives one VM at most {max_mib // 1024} GiB"
    return {
        "state": IMPOSSIBLE,
        "reason": DISK,
        "need_mib": need,
        "max_mib": max_mib,
        "message": f"A work VM of {cpus} cores needs {need // 1024} GiB of disk, which no device this session may use"
        f" can ever hold{most}. Ask for fewer cores.",
    }


def waited(max_mib: int | None, need: int, cpus: int, age: timedelta, reason: str | None) -> dict[str, Any]:
    """The answer `impossible` with the reason `wait` (module docstring, `BACKSTOP`): the ticket waited for the disk
    or for the move of its task longer than the backstop allows; the message names what it waited for and what the
    requester can do."""
    what = "the move of its task to a device with room" if reason == MOVING else f"{need // 1024} GiB of disk"
    return {
        "state": IMPOSSIBLE,
        "reason": WAIT,
        "need_mib": need,
        "max_mib": max_mib,
        "message": f"A work VM of {cpus} cores waited {int(age.total_seconds())} s for {what} and no device this"
        " session may use came free. Ask for fewer cores, end work VMs you no longer need, or ask again later.",
    }


def waiting(db: room.Connection, devices: list[str], now: datetime) -> dict[str, dict[str, Any]]:
    """The central work starts that wait now, per caller device of `devices` (the device monitoring): the tickets
    without a grant whose lease is live - a closed, granted or lapsed ticket (its runner no longer polls) is not
    counted, and each ticket counts once, for its caller -, the time the oldest of them was asked first, and how many
    wait for each reason (`REASONS`; `new` for a ticket not judged yet). A device without such a ticket is absent."""
    if not devices:
        return {}
    rows = db.execute(
        "SELECT caller::text, reason, count(*), min(created_at) FROM hub.work_start WHERE caller = ANY(%s::uuid[])"
        " AND closed_at IS NULL AND target IS NULL AND expires_at > %s GROUP BY caller, reason",
        (devices, now),
    ).fetchall()
    found: dict[str, dict[str, Any]] = {}
    for caller, reason, count, since in rows:
        entry = found.setdefault(caller, {"waiting": 0, "since": since, "reasons": {}})
        entry["waiting"] += int(count)
        entry["since"] = min(entry["since"], since)
        entry["reasons"][reason or "new"] = int(count)
    return {
        caller: {
            "waiting": entry["waiting"],
            "oldest_since": format_time(entry["since"]),
            "oldest_seconds": max(int((now - entry["since"]).total_seconds()), 0),
            "reasons": dict(sorted(entry["reasons"].items())),
        }
        for caller, entry in found.items()
    }
