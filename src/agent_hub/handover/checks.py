"""A CI check of a device short of room runs on a device with room (`ci.handover`, ADR-631 section 8).

A CI check is not a hub operation: the CI controller asks its own runner over a local socket (`agent_runner.ci.area`).
When that device is short and its admission would not start the check's VM now, its runner resolves the owner of the
pull request (`pull`) as today, seals the controller's head archive together with the check into an object of kind
`workspace` of the owner's session (only the controller holds a GitHub credential, so the target never fetches the
head itself) and hands the check over here:

- **`room`** (`POST /v1/device/ci-handovers/room`, `device:session`): before it uploads anything, the runner asks
  whether `hand` would book a device now for the owner's session and the check's RAM - the same session checks and
  the same plan, the bookings read without the lock. Nothing is written and no audit row of its own appended (the
  request pipeline's generic row of ADR-063 is windowed: repeats are counted), so a device that is refused again and
  again costs no upload and no `ci.handover` row. The answer is a hint like `handover_room`; `hand` decides.
- **`hand`** (`POST /v1/device/ci-handovers`, `device:session`): the owner's session runs on the calling device in a
  workgroup it is assigned to (`404 not_found` / `403 forbidden`), the object is a complete `workspace` object of that
  session by that device (`400 request_invalid` at `/object_id`). While the hub runs with `AGENT_HUB_CAPACITY_MOVE=1`
  and the device is short, the check is booked on the first device with room that announced a CI area (feature
  `ci.checks`; `agent_hub.handover.target`: the room is computed before the global audit lock, the bookings read again
  under it) and the answer names it (`target`);
  otherwise the object is released (`agent_hub.handover.runs.release`) and the answer is `target: null` - the check
  waits for the device's own VM as today. The same `handover_id` again answers a booked one the same (`409
  id_conflict` for other content); after `target: null` no row exists and the object is released, so a repeat is
  refused with `400 request_invalid` at `/object_id`.
- **The target** finds the check in `ci_handovers` of its device state (`listing`) while it is `booked` or `running`,
  reads the object (`agent_hub.handover.runs.readable`), runs the check like a local one, stores the log for the
  owner's task and reports (`report`, `POST /v1/device/ci-handovers/{handover}/report`): `running` once its VM is
  there (the booking ends once a capacity sample of the target came `target.SAMPLE` after it), `ended` with the
  result, or `gone` for a check it lost in a restart or one whose copy it cannot read now (`restore_failed`,
  `context_unavailable`). Allowed steps: `booked` -> `running`/`ended`/`gone`, `running`
  -> `ended`/`gone`; the current state again changes nothing; every other step is `409 id_conflict`. A final step
  releases the object.
- **The source** reads the state and the result from `ci_handovers_out` of its device state (`listing_out`: its open
  checks and those that ended within `KEEP`) for the
  controller's `result` - not from a read endpoint, since the controller polls every few seconds and an audited read
  per poll would flood the audit - and forwards the controller's `cancel` (`superseded`, `closed`, `stopped`; `cancel`,
  `POST /v1/device/ci-handovers/{handover}/cancel`): the reason is kept (the first one wins) and listed to the target,
  which ends the check `cancelled`.

Only the source and the target know a handover (`404 not_found` for every other device). After a restart of either
runner the check is gone: the source forgot it, so the controller's `result` answers `not_found`; the target reports
`gone`, so the source answers `not_found` (decision D-14 stays open). The job `handover.expire` ends a check still
`booked` after `KEEP` and one `running` without a report after `RUNNING_MAX` as `gone` (its object is released) and
releases every `workspace` object that no open run or check names: a complete one older than `ORPHAN`, an upload
without a chunk for `agent_hub.contexts.store.STALE_UPLOAD` (`agent_hub.handover.runs.release_orphans`).

The hub deletes nothing here (KONZEPT E-66): a row stays with its outcome, cancel, times, source and target after the
check ended (the writer has no `DELETE` on `hub.ci_handover`), and an object is only marked released.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb
from pydantic import Field, StringConstraints

from agent_hub.audit.chain import AUDIT_LOCK, AuditRow, DetailValue, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.auth.fields import Strict, Uuid7
from agent_hub.contexts.store import STALE_UPLOAD, own_session
from agent_hub.crypto.encoding import format_time
from agent_hub.device.access import DeviceView
from agent_hub.device.features import CI_CHECKS
from agent_hub.errors import HubError
from agent_hub.handover import runs, target
from agent_hub.sessions.taskstate import TaskRow

Connection = psycopg.Connection[Any]
KEEP = timedelta(hours=1)
"""How long a check stays `booked` without a step, and how long a check that ended stays in `ci_handovers_out`."""
RUNNING_MAX = timedelta(hours=26)
"""A check `running` without a report for this long is `gone`: the longest check (`agent_runner.ci.definition`,
24 h) plus the capture of its log."""
ORPHAN = timedelta(hours=1)
"""A complete `workspace` object no open run or check names is released after this long (its registration or
handover never reached the hub, or the hub kept the run on the session's device); it stays stored (E-66)."""
OPEN = ("booked", "running")
FINAL = frozenset({"ended", "gone"})
ALLOWED_FROM = {
    "running": frozenset({"booked"}),
    "ended": frozenset({"booked", "running"}),
    "gone": frozenset({"booked", "running"}),
}
HANDED = "ci.handover"
REPORTED = "ci.handover_reported"
CANCELLED = "ci.handover_cancelled"
CancelReason = Literal["superseded", "closed", "stopped"]
Code = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z_]{0,63}$")]


class HandRequest(Strict):
    """Body of `POST /v1/device/ci-handovers` (`contracts/api/device-ci-handovers-post.request.json`)."""

    handover_id: Uuid7
    session_id: Uuid7
    object_id: Uuid7
    memory_mib: Annotated[int, Field(ge=1, le=runs.MEMORY_MAX_MIB)]


class RoomRequest(Strict):
    """Body of `POST /v1/device/ci-handovers/room` (`contracts/api/device-ci-handovers-room.request.json`)."""

    session_id: Uuid7
    memory_mib: Annotated[int, Field(ge=1, le=runs.MEMORY_MAX_MIB)]


class Summary(Strict):
    passed: int | None
    failed: int | None
    skipped: int | None
    errors: int | None


class LogRef(Strict):
    object_id: Uuid7
    bytes: Annotated[int, Field(ge=0)]
    stored_bytes: Annotated[int, Field(ge=0)]
    truncated: bool


class CheckResult(Strict):
    """The final answer of a check (`agent_runner.ci.area.Check.answer`)."""

    state: Literal["passed", "failed", "timed_out", "cancelled", "error"]
    exit_code: int | None
    duration_ms: Annotated[int, Field(ge=0)]
    ready_ms: Annotated[int, Field(ge=0)] | None
    summary: Summary | None
    log: LogRef | None
    reason: Code | None
    workvm_id: Annotated[str, StringConstraints(pattern=r"^wvm-[0-9a-f]{8}$")] | None


class ReportRequest(Strict):
    """Body of `POST /v1/device/ci-handovers/{handover}/report`: `result` exactly with `ended`."""

    state: Literal["running", "ended", "gone"]
    result: CheckResult | None = None

    def check_form(self) -> None:
        if (self.state == "ended") != (self.result is not None):
            raise HubError("request_invalid", detail={"pointers": ["/result"]})


class CancelRequest(Strict):
    """Body of `POST /v1/device/ci-handovers/{handover}/cancel`."""

    reason: CancelReason


def _session(connection: Connection, view: DeviceView, device: UUID, session_id: str) -> TaskRow:
    """The task of the owner's session, which runs on the calling device in an assigned workgroup (`404 not_found` /
    `403 forbidden`); a subagent's session counts too."""
    session = own_session(connection, view, device, session_id, main=False)
    return runs.task_row(connection, session.task_id)


def _check_object(connection: Connection, device: UUID, request: HandRequest) -> None:
    try:
        runs.check_copy(connection, device, UUID(request.session_id), request.object_id)
    except HubError:
        raise HubError("request_invalid", detail={"pointers": ["/object_id"]}) from None


def _replay(row: tuple[Any, ...], device: UUID, request: HandRequest) -> dict[str, Any]:
    if (str(row[0]), row[1], str(row[2]), row[3]) != (
        request.session_id,
        device,
        request.object_id,
        request.memory_mib,
    ):
        raise HubError("id_conflict")
    unchanged()
    return {"target": str(row[4]), "replayed": True}


def _audit(
    connection: Connection,
    device: UUID,
    ids: tuple[Any, ...],
    handover: UUID | str,
    *,
    action: str,
    detail: dict[str, DetailValue],
    now: datetime,
) -> None:
    """The audit row of a write (`ids`: organization, workgroup, task and session of the owner's session)."""
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="device",
            actor_id=device,
            action=action,
            result="ok",
            org_id=ids[0],
            wg_id=ids[1],
            task_id=ids[2],
            session_id=ids[3],
            device_id=device,
            target_kind="ci_handover",
            target_id=str(handover),
            detail=detail,
        ),
    )


def room(
    connection: Connection, view: DeviceView, device: UUID, request: RoomRequest, *, gate: runs.Gate, now: datetime
) -> dict[str, Any]:
    """`room` of the module docstring: `{room}` - `hand` would book a device now (the same plan and the bookings read
    now, without the lock). It writes nothing and appends no audit row of its own (`unchanged`)."""
    task = _session(connection, view, device, request.session_id)
    found = runs.plan(
        connection,
        gate,
        task,
        device,
        memory_mib=request.memory_mib,
        now=now,
        kinds=target.CI_KINDS,
        feature=CI_CHECKS,
    )
    unchanged()
    return {"room": target.pick(connection, found, now) is not None}


def hand(
    connection: Connection, view: DeviceView, device: UUID, request: HandRequest, *, gate: runs.Gate, now: datetime
) -> dict[str, Any]:
    """`hand` of the module docstring: `{target, replayed}`."""
    task = _session(connection, view, device, request.session_id)
    found = runs.plan(
        connection,
        gate,
        task,
        device,
        memory_mib=request.memory_mib,
        now=now,
        kinds=target.CI_KINDS,
        feature=CI_CHECKS,
    )
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
    stored = connection.execute(
        "SELECT session_id, source_id, object_id, memory_mib, target_id FROM hub.ci_handover WHERE id = %s",
        (request.handover_id,),
    ).fetchone()
    if stored is not None:
        return _replay(tuple(stored), device, request)
    _check_object(connection, device, request)
    chosen = target.pick(connection, found, now)
    ids = (task.org_id, task.wg_id, task.id, UUID(request.session_id))
    detail: dict[str, DetailValue] = {
        "target_id": None if chosen is None else str(chosen),
        "memory_mib": request.memory_mib,
    }
    _audit(connection, device, ids, request.handover_id, action=HANDED, detail=detail, now=now)
    if chosen is None:
        runs.release(connection, request.object_id, now)
        return {"target": None, "replayed": False}
    connection.execute(
        "INSERT INTO hub.ci_handover (id, org_id, wg_id, task_id, session_id, source_id, target_id, object_id,"
        " memory_mib, state, created_at, updated_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'booked', %s, %s)",
        (
            request.handover_id,
            task.org_id,
            task.wg_id,
            task.id,
            request.session_id,
            device,
            chosen,
            request.object_id,
            request.memory_mib,
            now,
            now,
        ),
    )
    return {"target": str(chosen), "replayed": False}


def _row(connection: Connection, handover: UUID, device: UUID, *, lock: bool = False) -> tuple[Any, ...]:
    row = connection.execute(
        "SELECT source_id, target_id, state, cancel, object_id, org_id, wg_id, task_id, session_id"
        " FROM hub.ci_handover WHERE id = %s" + (" FOR UPDATE" if lock else ""),
        (handover,),
    ).fetchone()
    if row is None or device not in (row[0], row[1]):
        raise HubError("not_found")
    return tuple(row)


def listing_out(connection: Connection, device: UUID, now: datetime) -> list[dict[str, Any]]:
    """`ci_handovers_out` of the source's device state: the checks it handed away that are open or ended in the last
    `KEEP` (`common.json#/$defs/ci_handover_out`); an older row stays stored, only unlisted (E-66)."""
    rows = connection.execute(
        "SELECT id, target_id, state, outcome, started_at FROM hub.ci_handover WHERE source_id = %s"
        " AND (state IN ('booked', 'running') OR updated_at > %s) ORDER BY created_at, id",
        (device, now - KEEP),
    ).fetchall()
    found: list[dict[str, Any]] = []
    for row in rows:
        item = {"handover_id": str(row[0]), "target_id": str(row[1]), "state": row[2], "result": row[3]}
        if row[4] is not None:
            item["started_at"] = format_time(row[4])  # it ran there: never taken back (D-14)
        found.append(item)
    return found


def report(connection: Connection, handover: UUID, device: UUID, request: ReportRequest, now: datetime) -> None:
    """A step of the target (module docstring)."""
    request.check_form()
    row = _row(connection, handover, device, lock=True)
    if row[1] != device:
        raise HubError("forbidden")
    if row[2] == request.state:
        unchanged()
        return
    if row[2] not in ALLOWED_FROM[request.state]:
        raise HubError("id_conflict")
    result = None if request.result is None else Jsonb(request.result.model_dump(mode="json"))
    connection.execute(
        "UPDATE hub.ci_handover SET state = %s, outcome = %s, updated_at = %s,"
        " started_at = CASE WHEN %s THEN COALESCE(started_at, %s) ELSE started_at END WHERE id = %s",
        (request.state, result, now, request.state == "running", now, handover),
    )
    if request.state in FINAL:
        runs.release(connection, row[4], now)
    _audit(connection, device, row[5:9], handover, action=REPORTED, detail={"state": request.state}, now=now)


def cancel(connection: Connection, handover: UUID, device: UUID, reason: str, now: datetime) -> None:
    """The source asks to cancel the check (module docstring); a check that ended keeps its result."""
    row = _row(connection, handover, device, lock=True)
    if row[0] != device:
        raise HubError("forbidden")
    if row[2] not in OPEN or row[3] is not None:
        unchanged()
        return
    connection.execute("UPDATE hub.ci_handover SET cancel = %s, updated_at = %s WHERE id = %s", (reason, now, handover))
    _audit(connection, device, row[5:9], handover, action=CANCELLED, detail={"reason": reason}, now=now)


def listing(connection: Connection, device: UUID) -> list[dict[str, Any]]:
    """`ci_handovers` of the target's device state: its open checks (`common.json#/$defs/ci_handover`)."""
    rows = connection.execute(
        "SELECT id, session_id, task_id, wg_id, org_id, object_id, state, cancel FROM hub.ci_handover"
        " WHERE target_id = %s AND state IN ('booked', 'running') ORDER BY created_at, id",
        (device,),
    ).fetchall()
    found: list[dict[str, Any]] = []
    for row in rows:
        item: dict[str, Any] = {
            "handover_id": str(row[0]),
            "session_id": str(row[1]),
            "task_id": str(row[2]),
            "wg_id": str(row[3]),
            "org_id": str(row[4]),
            "object_id": str(row[5]),
            "state": row[6],
        }
        if row[7] is not None:
            item["cancel"] = row[7]
        found.append(item)
    return found


def expire(connection: Connection, now: datetime) -> int:
    """`handover.expire` (module docstring): the number of checks ended as `gone` and of objects released."""
    stale = connection.execute(
        "UPDATE hub.ci_handover SET state = 'gone', updated_at = %s WHERE state = 'booked' AND updated_at < %s"
        " RETURNING object_id",
        (now, now - KEEP),
    ).fetchall()
    lost = connection.execute(
        "UPDATE hub.ci_handover SET state = 'gone', updated_at = %s WHERE state = 'running' AND updated_at < %s"
        " RETURNING object_id",
        (now, now - RUNNING_MAX),
    ).fetchall()
    for row in [*stale, *lost]:
        runs.release(connection, row[0], now)
    orphans = runs.release_orphans(connection, now, before=now - ORPHAN, stale_before=now - STALE_UPLOAD)
    return len(stale) + len(lost) + orphans
