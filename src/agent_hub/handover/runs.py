"""A `test.run` of a device short of room runs on a device with room (ADR-631 section 8).

The session's device registers the run with `workspace_copy {object_id, memory_mib}` (contracts/changes/ADR-631.md)
after it uploaded the sealed copy of the workspace the run uses as an object of kind `workspace`
(`agent_hub.contexts.store`). The registration (`agent_hub.operations.register`) then:

1. checks the copy: only for `test.run` with `local_check: "passed"`, and the object a complete `workspace` object
   of the registering session authored by the registering device - else `400 request_invalid` at `/workspace_copy`;
2. before the global audit lock, while the hub runs with `AGENT_HUB_CAPACITY_MOVE=1`, computes the candidates with
   room (`target.plan`; none while the device is not short);
3. once the operation is `accepted`, under the audit lock, books the run on the first candidate that still has room
   (`target.pick`): `hub.operation.handed_to`, `handed_object`, `handed_mib`, and answers `handed_to`. Otherwise -
   another decision, the gate off, the device not short or no device with room - the copy is deleted and the answer
   names no `handed_to`: the run starts on the session's device as today.

The target device finds the run in `handed_runs` of its device state (`listing`) while the operation is `accepted`
(booked on it until a heartbeat or connect of it came `target.SAMPLE`, 15 s, after the run started). It reads the
copy (`readable`), reports the operation's steps, writes the run's events and stores its log for the session as the
session's device would (`reporter`, `handed_session`). The copy is deleted when the operation ends (`ended`). A restart
of either runner changes nothing here: the target fails a run it lost as the pipeline fails one found `executing`
(ADR-080), and the session's device reads the result from the operation.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.config import HubConfig
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.handover import target
from agent_hub.scheduler import load
from agent_hub.sessions.taskstate import TaskRow

Connection = psycopg.Connection[Any]
TEST_RUN = "test.run"
OPEN = ("accepted", "executing")
WORKSPACE = "workspace"
MEMORY_MAX_MIB = 1048576
"""The largest RAM a handed run or check may book (1 TiB; the contract's bound)."""


@dataclass(frozen=True)
class Gate:
    """`AGENT_HUB_CAPACITY_MOVE` and the presence window of the scheduler."""

    enabled: bool
    online_seconds: int


OFF = Gate(enabled=False, online_seconds=0)


def gate(config: HubConfig) -> Gate:
    return Gate(enabled=config.capacity_move, online_seconds=config.device_online_seconds)


def _invalid(pointer: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [pointer]})


def check_form(op_type: str, local_check: str, has_copy: bool) -> None:
    """A copy only comes with a `test.run` that passed the local checks (module docstring step 1)."""
    if has_copy and (op_type != TEST_RUN or local_check != "passed"):
        raise _invalid("/workspace_copy")


def check_copy(connection: Connection, device: UUID, session_id: UUID, object_id: str) -> None:
    """The copy is a complete `workspace` object of the session by the device (module docstring step 1)."""
    row = connection.execute(
        "SELECT session_id, author_id, state, kind FROM hub.context_object WHERE id = %s", (object_id,)
    ).fetchone()
    if row is None or (row[0], row[1], row[2], row[3]) != (session_id, device, "complete", WORKSPACE):
        raise _invalid("/workspace_copy/object_id")


def task_row(connection: Connection, task_id: UUID) -> TaskRow:
    """The task of the registering session, read without a lock (for `plan`)."""
    row = connection.execute(
        "SELECT id, org_id, wg_id, owner_id, state, state_reason FROM hub.task WHERE id = %s", (task_id,)
    ).fetchone()
    assert row is not None  # the session's task exists
    return TaskRow(*row)


def plan(
    connection: Connection,
    chosen: Gate,
    task: TaskRow,
    device: UUID,
    *,
    memory_mib: int,
    now: datetime,
    kinds: frozenset[str] = load.WORK_KINDS,
    feature: str | None = None,
) -> target.Plan | None:
    """Step 2 of the module docstring: before the audit lock; None while the gate is off or the device not short
    (`feature`: only candidates that announced it, `target.plan`)."""
    if not chosen.enabled:
        return None
    return target.plan(
        connection,
        task,
        device,
        need_mib=memory_mib,
        now=now,
        online_seconds=chosen.online_seconds,
        kinds=kinds,
        feature=feature,
    )


def hand(
    connection: Connection, operation: UUID, state: str, found: target.Plan | None, *, object_id: str, memory_mib: int
) -> UUID | None:
    """Step 3 of the module docstring (the caller holds the audit lock): the device the run is handed to, or None."""
    chosen = target.pick(connection, found) if state == "accepted" else None
    if chosen is None:
        drop(connection, object_id)
        return None
    connection.execute(
        "UPDATE hub.operation SET handed_to = %s, handed_object = %s, handed_mib = %s WHERE id = %s",
        (chosen, object_id, memory_mib, operation),
    )
    return chosen


def handed_to(connection: Connection, operation: UUID) -> UUID | None:
    """The device a run was handed to (for the answer of a repeated registration)."""
    row = connection.execute("SELECT handed_to FROM hub.operation WHERE id = %s", (operation,)).fetchone()
    return None if row is None else row[0]


def drop(connection: Connection, object_id: str | UUID) -> None:
    """Delete a workspace object (its chunks go with it)."""
    connection.execute("DELETE FROM hub.context_object WHERE id = %s AND kind = %s", (object_id, WORKSPACE))


def sweep_orphans(connection: Connection, before: datetime) -> int:
    """Delete the complete `workspace` objects committed before `before` that no open handed run and no booked or
    running CI check names: their registration or handover never reached the hub, or the hub kept the run on the
    session's device after it read the copy. The number deleted."""
    rows = connection.execute(
        "DELETE FROM hub.context_object o WHERE o.kind = %s AND o.state = 'complete' AND o.completed_at < %s"
        " AND NOT EXISTS (SELECT 1 FROM hub.operation p WHERE p.handed_object = o.id AND p.state = ANY(%s))"
        " AND NOT EXISTS (SELECT 1 FROM hub.ci_handover c WHERE c.object_id = o.id"
        " AND c.state IN ('booked', 'running')) RETURNING o.id",
        (WORKSPACE, before, list(OPEN)),
    ).fetchall()
    return len(rows)


def ended(connection: Connection, operation: UUID) -> None:
    """The operation reached a final state: its copy goes (module docstring)."""
    row = connection.execute("SELECT handed_object FROM hub.operation WHERE id = %s", (operation,)).fetchone()
    if row is not None and row[0] is not None:
        drop(connection, row[0])


def listing(connection: Connection, device: UUID) -> list[dict[str, str]]:
    """`handed_runs` of the device (`common.json#/$defs/handed_run`): each run handed to it while it has not started,
    with `decided_at` (the device skips one near the expiry of an accepted operation), and each run - started or not -
    whose task closed or whose session ended with `cancel` (`task_closed`, `session_ended`): the device ends it."""
    rows = connection.execute(
        "SELECT o.id, o.session_id, o.task_id, o.wg_id, o.handed_object, o.decided_at, o.state,"
        " t.state = 'closed', s.state IN ('stopped', 'failed') FROM hub.operation o JOIN hub.task t ON t.id = o.task_id"
        " JOIN hub.session s ON s.id = o.session_id WHERE o.handed_to = %s AND o.state = ANY(%s)"
        " ORDER BY o.created_at, o.id",
        (device, list(OPEN)),
    ).fetchall()
    found: list[dict[str, str]] = []
    for row in rows:
        cancel = "task_closed" if row[7] else "session_ended" if row[8] else None
        if row[6] != "accepted" and cancel is None:
            continue  # it runs: nothing to tell the device
        item = {
            "operation_id": str(row[0]),
            "session_id": str(row[1]),
            "task_id": str(row[2]),
            "wg_id": str(row[3]),
            "object_id": str(row[4]),
            "decided_at": format_time(row[5]),
        }
        if cancel is not None:
            item["cancel"] = cancel
        found.append(item)
    return found


OUT_KEEP = timedelta(hours=1)
"""How long a handed run that ended is listed to its session's device in `handed_runs_out`."""


def listing_out(connection: Connection, device: UUID, now: datetime) -> list[dict[str, Any]]:
    """`handed_runs_out` of the session's device (`common.json#/$defs/handed_run_out`): the runs it handed away that
    ended in the last `OUT_KEEP`, with the hub's final state, its error code and the result event the target named:
    the device ends a run the hub ended itself and takes exactly the attested result."""
    rows = connection.execute(
        "SELECT id, state, error_code, result_event_id FROM hub.operation WHERE device_id = %s"
        " AND handed_to IS NOT NULL AND state IN ('succeeded', 'failed', 'expired') AND finished_at > %s"
        " ORDER BY finished_at, id",
        (device, now - OUT_KEEP),
    ).fetchall()
    return [
        {
            "operation_id": str(row[0]),
            "state": row[1],
            "error_code": row[2],
            "result_event_id": None if row[3] is None else str(row[3]),
        }
        for row in rows
    ]


def reporter(connection: Connection, operation: UUID, device: UUID) -> bool:
    """The device is the one the run was handed to: it reports the run's steps (`handlers_operation`; a repeated
    final step after the end too)."""
    row = connection.execute(
        "SELECT 1 FROM hub.operation WHERE id = %s AND handed_to = %s", (operation, device)
    ).fetchone()
    return row is not None


def handed_session(connection: Connection, session_id: object, device: object, *, checks: bool = False) -> bool:
    """The device runs an open handed run of the session (it writes the run's events and stores its log for the
    session), or - with `checks` - an open handed CI check of it (it stores the check's log for the session)."""
    query = "SELECT 1 FROM hub.operation WHERE session_id = %s AND handed_to = %s AND state = ANY(%s)"
    params: tuple[object, ...] = (session_id, device, list(OPEN))
    if checks:
        query += (
            " UNION ALL SELECT 1 FROM hub.ci_handover WHERE session_id = %s AND target_id = %s"
            " AND state IN ('booked', 'running')"
        )
        params += (session_id, device)
    return connection.execute(query + " LIMIT 1", params).fetchone() is not None


def readable(connection: Connection, object_id: UUID, device: UUID) -> bool:
    """The device may read the workspace object: a run or a CI check that names it is handed to it and still open."""
    row = connection.execute(
        "SELECT 1 FROM hub.operation WHERE handed_object = %s AND handed_to = %s AND state = ANY(%s)"
        " UNION ALL SELECT 1 FROM hub.ci_handover WHERE object_id = %s AND target_id = %s"
        " AND state IN ('booked', 'running') LIMIT 1",
        (object_id, device, list(OPEN), object_id, device),
    ).fetchone()
    return row is not None
