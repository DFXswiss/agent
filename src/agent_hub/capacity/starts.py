"""Admission of session-owned work starts. The hub owns order, reservations and retries.

Waiting rows carry only a caller, never a destination. Polls renew a short lease. The
placement lock serializes grants with session placement and safe session releases.
Work requires a live local session. CI also accepts the assigned controller of a linked pull request.
When the target differs, the session release protocol must complete before that runner can execute anything.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from agent_hub.capacity import marks, rebalance, room
from agent_hub.errors import HubError
from agent_hub.scheduler import load, occupancy
from agent_hub.scheduler.core import judge
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import TaskRow, lock_task
from agent_hub.vm_size import CLASSES, memory_mib, offered_sql

LEASE = timedelta(seconds=30)
RETRY = timedelta(seconds=3)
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
    device: UUID,
    req: Request,
    now: datetime,
    *,
    need: int,
    online: int,
    effects: Effects,
    movable: bool,
    refused: bool,
) -> str:
    """`grant` on the caller's device, `moving` when the task's release to a better device was asked, else
    `waiting`. The caller's own device is the fallback whatever its reported strain: its runner frees room at the
    start (idle VMs give way, ADR-364), and its physical check with `refuse` decides (13-work-vm.md section 2)."""
    caller = str(device)
    local = caller in _offering(db, [caller], req.cpus, now)
    if req.kind == "ci" or not movable:
        # A CI check runs on its controller and a session that cannot be released stays where it is: only the
        # caller's device is judged, without the filters of a session placement.
        return "grant" if local and not refused else "waiting"
    found = load.inputs(db, task.wg_id, now, online, owner=task.owner_id, task=task.id)
    candidates = load.with_model(db, found.candidates, load.task_model(db, task.id))
    allowed = _offering(db, [item.device_id for item in candidates if item.device_id != caller], req.cpus, now)
    available = [
        item
        for item in candidates
        if item.device_id == caller or (item.device_id in allowed and not item.capacity.strain())
    ]
    ranked = judge(load.refreshed(db, available), now, strain=True)
    plan = None
    source = None
    # ADR-1452: the order `judge` returns (the smallest occupancy first, the load score only between equal devices).
    # A target without room by its reported RAM is passed in memory. The bookings of a device are read only once it is
    # weighed as the target of a move, for at most `WEIGHED` devices (ADR-1191: a bounded number of statements, never
    # one per candidate of the workgroup); without any target of a move, or once that many targets had no room after
    # their bookings, the search ends and the start stays where it is.
    weighed = 0
    for _, item, _fit in ranked.eligible:
        if item.device_id == caller:
            break
        if plan is None or source is None:
            source = room.device(db, device, now)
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
            return "moving"
        # A busy task cannot be moved by dispatching another copy of its command: it starts where it is.
        break
    return "grant" if local and not refused else "waiting"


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
    row = db.execute(
        "SELECT seq,cpus,memory_mib,kind,target,closed_at,expires_at,retry_at FROM hub.work_start"
        " WHERE session_id=%s AND ticket=%s AND caller=%s AND kind=%s FOR UPDATE",
        key,
    ).fetchone()
    if row is None:
        if req.action != "poll":
            return {"state": "closed"}
        inserted = db.execute(
            "INSERT INTO hub.work_start(session_id,ticket,caller,kind,cpus,memory_mib,created_at,expires_at,retry_at)"
            " VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING seq",
            (*key, req.cpus, need, now, now + LEASE, now),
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
    db.execute("UPDATE hub.work_start SET target=NULL,expires_at=%s WHERE seq=%s", (now + LEASE, seq))
    if held:
        db.execute("UPDATE hub.work_start SET retry_at=%s WHERE seq=%s", (now + RETRY, seq))
        return {"state": "moving"}
    if retry > now and req.action != "refuse":
        return {"state": "waiting"}
    # While an older ticket of the same device is due (its retry time passed within the last interval and its runner
    # has not polled since), this ticket leaves the device's one local grant to it: the device's own starts keep their
    # order. It is judged in full all the same, so a move to another device is never held back, and it is judged again
    # after one retry interval like every ticket: no number of older tickets can starve it. Tickets that wait on
    # another device never count here.
    ahead = db.execute(
        "SELECT 1 FROM hub.work_start WHERE closed_at IS NULL AND target IS NULL AND seq<%s AND caller=%s"
        " AND expires_at>%s AND retry_at BETWEEN %s AND %s LIMIT 1",
        (seq, device, now, now - RETRY, now),
    ).fetchone()
    result = _admit(
        db,
        task,
        device,
        req,
        now,
        need=need,
        online=online,
        effects=effects,
        movable=depth == 0 and req.kind == "work" and not rebalance.cooling(moved, now),
        refused=req.action == "refuse" or ahead is not None,
    )
    db.execute(
        "UPDATE hub.work_start SET target=%s,retry_at=%s WHERE seq=%s",
        (device if result == "grant" else None, now + RETRY, seq),
    )
    return {"state": result}
