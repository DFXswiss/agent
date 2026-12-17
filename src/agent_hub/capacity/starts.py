"""Admission of session-owned work starts. The hub owns order, reservations and retries.

Waiting rows carry only a caller, never a destination. Polls renew a short lease. The
placement lock serializes grants with session placement and safe session releases.
A runner can only collect a grant for its own live session. When the target differs,
the session release protocol must complete before that runner can execute anything.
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
from agent_hub.vm_size import MIB_PER_CPU, offered_sql

LEASE = timedelta(seconds=30)
RETRY = timedelta(seconds=3)


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: UUID
    ticket: str = Field(pattern=r"^[0-9a-f]{16}$")
    cpus: int = Field(strict=True, ge=1, le=64)
    memory_mib: int = Field(strict=True, ge=1, le=1048576)
    kind: Literal["work", "ci"]
    action: Literal["poll", "refuse", "close"]


def _admit(
    db: room.Connection,
    task: TaskRow,
    device: UUID,
    req: Request,
    now: datetime,
    *,
    online: int,
    effects: Effects,
    movable: bool,
    refused: bool,
) -> str:
    found = load.inputs(db, task.wg_id, now, online, owner=task.owner_id, task=task.id)
    model = load.task_model(db, task.id)
    candidates = load.with_model(db, found.candidates, model)
    offers = db.execute(
        "SELECT d.id::text FROM hub.device d WHERE d.id = ANY(%s::uuid[])"
        f" AND (d.vm_class IS NULL OR {offered_sql('d', '%s::integer')})",
        ([item.device_id for item in candidates], req.cpus),
    ).fetchall()
    allowed = {row[0] for row in offers}
    reservations = {
        row[0]
        for row in db.execute(
            "SELECT target::text FROM hub.work_start WHERE target = ANY(%s::uuid[])"
            " AND closed_at IS NULL AND expires_at > %s",
            (list(allowed), now),
        ).fetchall()
    }
    available = []
    for item in candidates:
        if item.device_id not in allowed or item.capacity.strain():
            continue
        if item.device_id == str(device) and refused:
            continue
        if item.device_id != str(device) and not movable:
            continue
        if item.device_id in reservations:
            continue  # a physical start is being confirmed against this report
        if room.has_room(item, req.memory_mib, room.booked_mib(db, item.device_id, now)):
            available.append(item)
    ranked = judge(load.refreshed(db, available), now, strain=True)
    by_load = sorted(ranked.eligible, key=lambda entry: entry[0])
    plan = None
    source = None
    for _, item, _fit in by_load:
        if item.device_id == str(device):
            return "grant"
        if plan is None or source is None:
            source = room.device(db, device, now)
            plan = room.for_moves(db, room.plan(db, task, source, now, online))
        matches = [(p, c) for p, c in zip(plan.candidates, plan.judged, strict=True) if p.device_id == item.device_id]
        if not matches:
            continue
        placement, candidate = matches[0]
        chosen = replace(plan, candidates=(placement,), judged=(candidate,), need_mib=plan.need_mib + req.memory_mib)
        if rebalance.consider(
            db, source, (task.id, req.session_id), now, online=online, effects=effects, chosen=chosen
        ):
            return "moving"
        # A busy task cannot be moved by dispatching another copy of its command.
        if any(other.device_id == str(device) for _, other, _ in ranked.eligible):
            return "grant"
        break
    return "waiting"


def _lock_owner(db: room.Connection, device: UUID, req: Request) -> tuple[TaskRow, Any]:
    """Lock the authenticated task, then the session, before the placement lock."""
    owner = db.execute(
        "SELECT task_id FROM hub.session WHERE id=%s AND device_id=%s", (req.session_id, device)
    ).fetchone()
    if owner is None or (task := lock_task(db, owner[0])) is None:
        raise HubError("forbidden")
    if req.memory_mib < MIB_PER_CPU * req.cpus:
        raise HubError("request_invalid")
    session = db.execute(
        f"SELECT s.task_id,s.state,t.state,s.depth,t.moved_at,{marks.OPEN_SQL} FROM hub.session s"
        " JOIN hub.task t ON t.id=s.task_id WHERE s.id=%s AND s.device_id=%s FOR UPDATE OF s",
        (req.session_id, device),
    ).fetchone()
    if session is None:
        raise HubError("forbidden")
    return task, session


def dispatch(  # noqa: PLR0911 - terminal, leased and waiting tickets have separate outcomes
    db: room.Connection, device: UUID, req: Request, now: datetime, online: int, *, effects: Effects
) -> dict[str, Any]:
    task, session = _lock_owner(db, device, req)
    occupancy.lock(db)
    _task_id, state, task_state, depth, moved, held = session
    key = (req.session_id, req.ticket)
    if (
        req.action == "close"
        or state not in ("working", "idle", "prompt_delivering", "resuming")
        or task_state == "closed"
    ):
        db.execute(
            "UPDATE hub.work_start SET closed_at=%s,target=NULL WHERE session_id=%s AND ticket=%s"
            " AND closed_at IS NULL",
            (now, *key),
        )
        return {"state": "closed"}
    row = db.execute(
        "SELECT seq,cpus,memory_mib,kind,target,closed_at,expires_at,retry_at FROM hub.work_start"
        " WHERE session_id=%s AND ticket=%s FOR UPDATE",
        key,
    ).fetchone()
    if row is None:
        if req.action != "poll":
            return {"state": "closed"}
        inserted = db.execute(
            "INSERT INTO hub.work_start(session_id,ticket,cpus,memory_mib,kind,created_at,expires_at,retry_at)"
            " VALUES(%s,%s,%s,%s,%s,%s,%s,%s) RETURNING seq",
            (*key, req.cpus, req.memory_mib, req.kind, now, now + LEASE, now),
        ).fetchone()
        assert inserted is not None
        seq, retry = inserted[0], now
    else:
        seq, cpus, memory, kind, target, closed, expires, retry = row
        if (cpus, memory, kind) != (req.cpus, req.memory_mib, req.kind):
            raise HubError("request_invalid")
        if closed is not None or expires <= now:
            return {"state": "closed"}
        if target is not None and req.action == "poll":
            return {"state": "grant" if target == device and not held else "waiting"}
    db.execute("UPDATE hub.work_start SET target=NULL,expires_at=%s WHERE seq=%s", (now + LEASE, seq))
    if held:
        db.execute("UPDATE hub.work_start SET retry_at=%s WHERE seq=%s", (now + RETRY, seq))
        return {"state": "moving"}
    if retry > now and req.action != "refuse":
        return {"state": "waiting"}
    # A blocked head yields for one retry interval. Unrelated groups can make progress.
    ahead = db.execute(
        "SELECT 1 FROM hub.work_start WHERE closed_at IS NULL AND target IS NULL AND seq<%s"
        " AND expires_at>%s AND retry_at BETWEEN %s AND %s LIMIT 1",
        (seq, now, now - RETRY, now),
    ).fetchone()
    if ahead:
        # Yield to the older poll once. Do not synchronize all subsequent retries.
        db.execute("UPDATE hub.work_start SET retry_at=%s WHERE seq=%s", (now + timedelta(seconds=1), seq))
        return {"state": "waiting"}
    result = _admit(
        db,
        task,
        device,
        req,
        now,
        online=online,
        effects=effects,
        movable=depth == 0 and req.kind == "work" and not rebalance.cooling(moved, now),
        refused=req.action == "refuse",
    )
    db.execute(
        "UPDATE hub.work_start SET target=%s,retry_at=%s WHERE seq=%s",
        (device if result == "grant" else None, now + RETRY, seq),
    )
    return {"state": result}
