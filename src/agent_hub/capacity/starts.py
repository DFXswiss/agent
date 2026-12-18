"""Admission of session-owned work starts. The hub owns order, reservations and retries.

Waiting rows carry only a caller, never a destination. Polls renew a short lease. The
placement lock serializes grants with session placement and safe session releases.
Work requires a live local session. CI also accepts the assigned controller of a linked pull request.
When the target differs, the session release protocol must complete before that runner can execute anything.

The disk decides like the RAM (contracts/changes/WORK-DISK.md, `agent_hub.capacity.disk`): the caller's own device
gets no grant while the disk of the VM does not fit there now (the ticket waits with the reason `disk` and holds
neither the device's one grant nor its turn), a target of a move must hold the disk now, and a start that no device can
ever hold ends at once with the state `impossible` and a message that names the disk - the ticket is closed, so no
poll waits for it. A start of a session that cannot leave its device (a CI check, a subagent, a session without the
move of `capacity.move`) is impossible as soon as its device can never hold the disk; a main session that may move is
impossible only while no other candidate of its task could ever hold it. Each ticket without a grant keeps the reason
of its latest judgement (`REASONS`), which the device monitoring counts (`waiting`).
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
from agent_hub.errors import HubError
from agent_hub.scheduler import load, occupancy
from agent_hub.scheduler.core import Candidate, judge
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import TaskRow, lock_task
from agent_hub.vm_size import CLASSES, memory_mib, offered_sql

LEASE = timedelta(seconds=30)
RETRY = timedelta(seconds=3)
IMPOSSIBLE = "impossible"
"""The final answer to a start that no device of its session can ever hold (module docstring)."""
TURN, BUSY, DISK, MOVING, REFUSED = "turn", "busy", "disk", "moving", "refused"
REASONS = (TURN, BUSY, DISK, MOVING, REFUSED)
"""Why a ticket has no grant (`hub.work_start.reason`, migration `20261218034512_work_start_reason`): an older due
ticket of the device goes first (`turn`), the device holds another open grant (`busy`), the disk does not fit now
(`disk`), the task's release to another device was asked (`moving`), or the device refused its grant physically
(`refused`). A ticket not judged yet has none."""
Verdict = tuple[str, str | None]
"""The state of a judged ticket and the reason it has no grant (None with a grant)."""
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


def _admit(  # noqa: PLR0913 - the inputs of one judgement, each named
    db: room.Connection,
    task: TaskRow,
    device: UUID,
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
) -> Verdict:
    """`grant` on the caller's device, `moving` when the task's release to a better device was asked, `impossible`
    when no device the start may use can ever hold its disk, else `waiting`, each with the reason it has no grant
    (`REASONS`). The caller's own device is the fallback whatever its reported RAM strain: its runner frees room at the
    start (idle VMs give way, ADR-364), and its physical check with `refuse` decides (13-work-vm.md section 2). Its
    disk is judged first (`agent_hub.capacity.disk`): a start whose disk does not fit there now gets no grant there, so
    it never takes the device's one grant only to refuse it."""
    caller = str(device)
    source = room.device(db, device, now)
    local_disk = disk.judge(source.capacity, disk_need)
    free = caller in _offering(db, [caller], req.cpus, now)

    def stay() -> Verdict:
        """The judgement on the caller's own device (the reason with the most to say first)."""
        if local_disk != disk.FITS:
            return "waiting", DISK
        if not free:
            return "waiting", BUSY
        if refused:
            return "waiting", REFUSED
        return ("waiting", TURN) if turn else ("grant", None)

    if pinned:
        # A CI check runs on its controller and a subagent's work VM starts on its session's device: only the caller's
        # device is judged, without the filters of a session placement - and a disk it can never hold ends the start.
        return (IMPOSSIBLE, DISK) if local_disk == disk.NEVER else stay()
    if cooling:
        return stay()  # a session moved a moment ago stays until its cooldown ends (ADR-631); then it may move again
    found = load.inputs(db, task.wg_id, now, online, owner=task.owner_id, task=task.id)
    candidates = load.with_model(db, found.candidates, load.task_model(db, task.id))
    allowed = _offering(db, [item.device_id for item in candidates if item.device_id != caller], req.cpus, now)
    available = [
        item
        for item in candidates
        if item.device_id == caller
        or (
            item.device_id in allowed
            and not item.capacity.strain()
            and disk.judge(item.capacity, disk_need) == disk.FITS
        )
    ]
    ranked = judge(load.refreshed(db, available), now, strain=True)
    plan = None
    # ADR-1452: the order `judge` returns (the smallest occupancy first, the load score only between equal devices).
    # A target without room by its reported RAM is passed in memory. The bookings of a device are read only once it is
    # weighed as the target of a move, for at most `WEIGHED` devices (ADR-1191: a bounded number of statements, never
    # one per candidate of the workgroup); without any target of a move, or once that many targets had no room after
    # their bookings, the search ends and the start stays where it is.
    weighed = 0
    for _, item, _fit in ranked.eligible:
        if item.device_id == caller:
            if local_disk == disk.FITS:
                break  # the caller's own device comes first: the start stays there
            continue  # its disk does not fit there now: the devices after it are weighed as targets as well
        if plan is None:
            plan = room.for_moves(db, room.plan(db, task, source, now, online))
        if not plan.candidates:
            break  # no device may take a move of this task (`capacity.move`, room): it starts where it is
        matches = [(p, c) for p, c in zip(plan.candidates, plan.judged, strict=True) if p.device_id == item.device_id]
        if not matches:
            continue
        placement, candidate = matches[0]
        if not room.has_room(item, need, 0) or not room.has_room(candidate, plan.need_mib + need, 0):
            continue  # no room even before its bookings (a test in memory, no statement): the next target
        if weighed == WEIGHED:
            break  # that many targets had room only before their bookings: the start stays here, and the next
            # judgement of this ticket (it waits again after a `refuse`) or the rebalance job weighs again
        weighed += 1
        booked = room.booked_mib(db, item.device_id, now)
        if not room.has_room(item, need, booked) or not room.has_room(candidate, plan.need_mib + need, booked):
            continue
        chosen = replace(plan, candidates=(placement,), judged=(candidate,), need_mib=plan.need_mib + need)
        if rebalance.consider(
            db, source, (task.id, req.session_id), now, online=online, effects=effects, chosen=chosen
        ):
            return "moving", MOVING
        # A busy task cannot be moved by dispatching another copy of its command: it starts where it is.
        break
    if local_disk == disk.NEVER and not _ever_elsewhere(db, caller, candidates, req.cpus, disk_need):
        return IMPOSSIBLE, DISK
    return stay()


def _ever_elsewhere(
    db: room.Connection, caller: str, candidates: list[Candidate], cpus: int, disk_need: int
) -> bool:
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


def _lock_owner(db: room.Connection, device: UUID, req: Request) -> tuple[TaskRow, Any, str | None]:
    """Lock the authenticated task, then the session, before the placement lock."""
    owner = db.execute(
        "SELECT s.task_id, d.vm_class FROM hub.session s JOIN hub.device d ON d.id=%s"
        " WHERE s.id=%s AND (s.device_id=d.id OR (%s AND EXISTS"
        " (SELECT 1 FROM hub.pr_link l WHERE l.session_id=s.id AND l.task_id=s.task_id)"
        " AND EXISTS (SELECT 1 FROM hub.wg_device a WHERE a.device_id=d.id"
        " AND a.wg_id=s.wg_id AND a.unassigned_seq IS NULL)))",
        (device, req.session_id, req.kind == "ci"),
    ).fetchone()
    if owner is None or (task := lock_task(db, owner[0])) is None:
        raise HubError("forbidden")
    session = db.execute(
        f"SELECT s.task_id,s.state,t.state,s.depth,t.moved_at,{marks.OPEN_SQL} FROM hub.session s"
        " JOIN hub.task t ON t.id=s.task_id WHERE s.id=%s AND s.task_id=%s AND (s.device_id=%s OR %s)"
        " FOR NO KEY UPDATE OF s",
        (req.session_id, task.id, device, req.kind == "ci"),
    ).fetchone()
    if session is None:
        raise HubError("forbidden")
    return task, session, owner[1]


def dispatch(  # noqa: PLR0911 - terminal, leased and waiting tickets have separate outcomes
    db: room.Connection, device: UUID, req: Request, now: datetime, online: int, *, effects: Effects
) -> dict[str, Any]:
    task, session, vm_class = _lock_owner(db, device, req)
    occupancy.lock(db)
    _task_id, state, task_state, depth, moved, held = session
    key = (req.session_id, req.ticket, device, req.kind)
    if (
        req.action == "close"
        or (req.kind == "work" and state not in ("working", "idle", "prompt_delivering", "resuming"))
        or task_state == "closed"
    ):
        db.execute(
            "UPDATE hub.work_start SET closed_at=%s,target=NULL"
            " WHERE session_id=%s AND ticket=%s AND caller=%s AND kind=%s"
            " AND closed_at IS NULL",
            (now, *key),
        )
        return {"state": "closed"}
    if vm_class is None or vm_class not in CLASSES or req.cpus not in CLASSES[vm_class].cpus:
        raise HubError("request_invalid")
    need = memory_mib(req.cpus, vm_class)
    disk_need = disk.need_mib(req.cpus, vm_class)
    row = db.execute(
        "SELECT seq,cpus,memory_mib,kind,target,closed_at,expires_at,retry_at FROM hub.work_start"
        " WHERE session_id=%s AND ticket=%s AND caller=%s AND kind=%s FOR UPDATE",
        key,
    ).fetchone()
    if row is None:
        if req.action != "poll":
            return {"state": "closed"}
        inserted = db.execute(
            "INSERT INTO hub.work_start(session_id,ticket,caller,kind,cpus,memory_mib,disk_mib,created_at,"
            "expires_at,retry_at) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING seq",
            (*key, req.cpus, need, disk_need, now, now + LEASE, now),
        ).fetchone()
        assert inserted is not None
        seq, retry = inserted[0], now
    else:
        seq, cpus, memory, kind, target, closed, expires, retry = row
        if (cpus, memory, kind) != (req.cpus, need, req.kind):
            raise HubError("request_invalid")
        if closed is not None:
            return {"state": "closed"}
        if target is not None and req.action == "poll" and not held and expires > now:
            # a live grant: the poll renews its lease, so a long physical check does not lose it
            db.execute("UPDATE hub.work_start SET expires_at=%s WHERE seq=%s", (now + LEASE, seq))
            return {"state": "grant"}
        # A lapsed lease that nobody closed (a slow check, a hub that did not answer) is taken up again: its grant is
        # void (another start may hold the device now), and the ticket keeps its place in the order.
    # a ticket of before migration 20261218034512_work_start_reason learns its disk at its next poll
    db.execute(
        "UPDATE hub.work_start SET target=NULL,expires_at=%s,disk_mib=%s WHERE seq=%s", (now + LEASE, disk_need, seq)
    )
    if held:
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
    result, reason = _admit(
        db,
        task,
        device,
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
        # final: the ticket is closed, so no poll waits for it and the monitoring no longer counts it
        db.execute("UPDATE hub.work_start SET closed_at=%s,reason=%s WHERE seq=%s", (now, reason, seq))
        return impossible(source_max(db, device), disk_need, req.cpus)
    db.execute(
        "UPDATE hub.work_start SET target=%s,retry_at=%s,reason=%s WHERE seq=%s",
        (device if result == "grant" else None, now + RETRY, reason, seq),
    )
    return {"state": result}


def source_max(db: room.Connection, device: UUID) -> int | None:
    """The most disk one work VM can ever get on the device (`disk.MAX` of its capacity), None while it reports none."""
    row = db.execute("SELECT (capacity->>%s)::bigint FROM hub.device WHERE id=%s", (disk.MAX, device)).fetchone()
    return None if row is None or row[0] is None else int(row[0])


def impossible(max_mib: int | None, need: int, cpus: int) -> dict[str, Any]:
    """The answer `impossible` (module docstring): the disk the size needs and the most the session's device gives one
    VM, and a message that says what the requester can do."""
    most = "" if max_mib is None else f"; its device gives one VM at most {max_mib // 1024} GiB"
    return {
        "state": IMPOSSIBLE,
        "reason": DISK,
        "need_mib": need,
        "max_mib": max_mib,
        "message": f"A work VM of {cpus} cores needs {need // 1024} GiB of disk, which no device this session may use"
        f" can ever hold{most}. Ask for fewer cores.",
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
