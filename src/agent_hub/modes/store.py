"""The record of working modes (`hub.task_mode`, ADR-098 section 3) and its only writers.

Every write goes through `switch_on` or `switch_off` in the caller's transaction (the task locked by the caller), and
the only callers are the three ways of ADR-098 section 3: the person routes and task creation (`modes.routes`,
`tasks.service`: ways `web`, `tool`, `inherited`), the device route of an executing `task.mode` (way `sentence`), the
revocation when a chooser loses `wg:write` (`modes.signals`) and, for the mode `coordinator` alone and only for a task
of a workgroup whose setting `coordinator.hubleads` is on, the hub's enrolment (`coordinator.enrol`, way `hub`), with
its way back, which only switches off (`coordinator.withdraw`). A test holds this list closed (no default, E-19).

- `switch_on`: a mode that is on already is answered unchanged (no audit); otherwise the row becomes `on` with the
  chooser, the way, the operation and the originating task, and `task.mode_on` is audited with the acting principal.
  A mode whose `needs` are not all on (or chosen in the same request, `also`) is `409 mode_needs` with the missing
  names in `detail.modes` - nothing is switched on implicitly (ADR-098 section 2).
- `switch_off`: a mode that is not on is answered unchanged; otherwise the row becomes `off` with the reason and
  `task.mode_off` is audited. The driver state stays with the row. A later `on` starts the driver afresh: it is
  cleared then - but for the mode `coordinator` the hub had ended itself (`ENDED_BY_HUB`), which goes on from the kept
  state (`_resumed`), so nothing the hub ordered before is ordered a second time. Every end of the mode `coordinator`,
  whoever asked for it, also writes the hub's own row `task.mode_driver` of each kept pull request, without a job
  (`_end_rows`): in one append with `task.mode_off`, so the global audit lock is held for no second one. When the mode
  goes on, the reasons that still stand are named again (`_tell_went_on`).
- `keep_hub_driver`: the driver state of a mode the hub runs itself (ADR-1417), written by its hub job and by a
  device's report of a delivered job (audited by that device); it never switches a mode on or off.

**The mode's row is never waited for** (`_current`, `store_driver`). The callers of `switch_on`, `switch_off` and
`store_driver` hold the task and with it the global audit lock, and a decision of the coordinator
(`agent_hub.coordinator.store.step`) holds the mode's row while it waits for that lock at its end: a wait for the row
under the audit lock would be a deadlock. So the row is taken `NOWAIT`, and `psycopg.errors.LockNotAvailable` ends the
caller's transaction, which frees the audit lock and lets the decision end. The caller then does the whole step again: a
route within its bound (`modes.routes`), the revocation (`modes.signals`) and the coordinator's jobs after a moment.

- `active(connection, task_id)`: the modes that are on, in the API form (`common.json#/$defs/task_mode`), by name.
- `devices_of(connection, task_id)`: the devices of the task's live sessions, which get `reconcile {}` after a change.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.audit.chain import AuditRow, append_audits
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.modes.catalog import Mode
from agent_hub.sessions.taskstate import Actor, TaskRow, audit, audit_row

Connection = psycopg.Connection[Any]
ON, OFF = "on", "off"
WEB, TOOL, SENTENCE, INHERITED = "web", "tool", "sentence", "inherited"
HUB_WAY = "hub"
"""The way of the mode `coordinator` the hub itself switches on for the task of an open pull request while it leads
every one of its workgroup (`agent_hub.coordinator.hubleads`, `agent_hub.coordinator.enrol`, ADR-098 addendum of
2026-12-24): no person's
choice, recorded with the task's owner."""
PERSON, SESSION, CHOOSER_LEFT = "person", "session", "chooser_left"
HUB_LEADS_OFF = "hub_leads_off"
"""Why the hub ended a mode of its own way `hub`: the setting of the task's workgroup went off
(`agent_hub.coordinator.withdraw`)."""
ENDED_BY_HUB = (CHOOSER_LEFT, HUB_LEADS_OFF)
"""The reasons of a mode the hub switched off itself: no person's no, so the hub takes the task again
(`agent_hub.coordinator.enrol`)."""
COORDINATOR = "coordinator"
_COLUMNS = "mode, version, chosen_by, way, origin_task, changed_at"


@dataclass(frozen=True)
class Choice:
    """Who switches a mode on and how (ADR-098 section 3)."""

    chosen_by: UUID
    way: str
    operation_id: UUID | None = None
    origin_task: UUID | None = None


def _json(row: tuple[Any, ...]) -> dict[str, Any]:
    mode, version, chosen_by, way, origin, changed_at = row
    return {
        "mode": mode,
        "version": version,
        "chosen_by": str(chosen_by),
        "way": way,
        "origin_task": None if origin is None else str(origin),
        "changed_at": format_time(changed_at),
    }


def active(connection: Connection, task_id: UUID | str) -> list[dict[str, Any]]:
    """The modes that are on for the task, by name (module docstring)."""
    rows = connection.execute(
        f"SELECT {_COLUMNS} FROM hub.task_mode WHERE task_id = %s AND state = 'on' ORDER BY mode", (task_id,)
    ).fetchall()
    return [_json(row) for row in rows]


def is_on(connection: Connection, task_id: UUID | str, name: str) -> bool:
    found = connection.execute(
        "SELECT 1 FROM hub.task_mode WHERE task_id = %s AND mode = %s AND state = 'on'", (task_id, name)
    ).fetchone()
    return found is not None


def missing_needs(connection: Connection, task_id: UUID, mode: Mode, also: Collection[str] = ()) -> list[str]:
    """The modes `mode` needs that are neither on for the task nor in `also`."""
    return [name for name in mode.needs if name not in also and not is_on(connection, task_id, name)]


def require_needs(connection: Connection, task_id: UUID, mode: Mode, also: Collection[str] = ()) -> None:
    missing = missing_needs(connection, task_id, mode, also)
    if missing:
        raise HubError("mode_needs", detail={"modes": missing})


def _current(connection: Connection, task_id: UUID, name: str) -> dict[str, Any] | None:
    """The mode while it is on, its row held and never waited for (module docstring)."""
    row = connection.execute(
        f"SELECT {_COLUMNS}, state FROM hub.task_mode WHERE task_id = %s AND mode = %s FOR UPDATE NOWAIT",
        (task_id, name),
    ).fetchone()
    if row is None or row[-1] != ON:
        return None
    return _json(row[:-1])


def _resumed(connection: Connection, task_id: UUID, name: str, now: datetime) -> dict[str, Any] | None:
    """The driver state a mode that goes on starts from: none, but for the mode `coordinator` whose end was the hub's
    own (`ENDED_BY_HUB`) the kept one, without the jobs no session got (`agent_hub.coordinator.store.resumed`) and
    without a number that cannot be written (`_writable`). The caller holds the mode's row (`_current`)."""
    if name != COORDINATOR:
        return None
    row = connection.execute(
        "SELECT driver_state::text FROM hub.task_mode WHERE task_id = %s AND mode = %s AND state = 'off'"
        " AND reason = ANY(%s) AND driver_state IS NOT NULL",
        (task_id, name, list(ENDED_BY_HUB)),
    ).fetchone()
    if row is None:
        return None
    from agent_hub.coordinator import store as coordinator  # noqa: PLC0415 - the coordinator reads this module

    return cast(dict[str, Any], _writable(coordinator.resumed(coordinator.stored_of(row[0]), now)))


def _writable(value: Any) -> Any:
    """The driver state `value` with None for each integer of more digits than Python writes
    (`sys.get_int_max_str_digits`), as `agent_hub.coordinator.store.stored_of` reads one of too many: a count at that
    limit gets a digit more when the round of a withdrawn job is taken back, and its JSON would undo the whole switch.
    `stored_of` bounds how deep the value is."""
    if isinstance(value, dict):
        return {key: _writable(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_writable(item) for item in value]
    if isinstance(value, int):
        try:
            str(value)
        except ValueError:
            return None
    return value


def _tell_went_on(connection: Connection, task: TaskRow, state: dict[str, Any], now: datetime) -> None:
    """The rows of a mode that goes on from the kept `state` (`_resumed`, `agent_hub.coordinator.store.went_on`)."""
    from agent_hub.coordinator import store as coordinator  # noqa: PLC0415 - the coordinator reads this module

    coordinator.went_on(connection, task, state, now)


def _end_rows(task: TaskRow, name: str, state: str | None, now: datetime) -> list[AuditRow]:
    """The hub's own rows of the end of the mode `coordinator` with the driver state `state`, its JSON text
    (`agent_hub.coordinator.store.stored_of`, `end_rows`); none for every other mode."""
    if name != COORDINATOR or state is None:
        return []
    from agent_hub.coordinator import store as coordinator  # noqa: PLC0415 - the coordinator reads this module

    return coordinator.end_rows(task, coordinator.stored_of(state), now)


def switch_on(
    connection: Connection,
    task: TaskRow,
    mode: Mode,
    choice: Choice,
    *,
    actor: Actor,
    now: datetime,
    also: Collection[str] = (),
    on_behalf_of: UUID | None = None,
) -> tuple[dict[str, Any], bool]:
    """Switch the mode on (module docstring); the record and whether it changed."""
    current = _current(connection, task.id, mode.name)
    if current is not None:
        unchanged()
        return current, False
    require_needs(connection, task.id, mode, also)
    resumed = _resumed(connection, task.id, mode.name, now)
    connection.execute(
        "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, op_id, origin_task, changed_at,"
        " changed_by, reason, driver_state) VALUES (%s, %s, %s, 'on', %s, %s, %s, %s, %s, %s, NULL, %s)"
        " ON CONFLICT (task_id, mode) DO UPDATE SET version = EXCLUDED.version, state = 'on',"
        " chosen_by = EXCLUDED.chosen_by, way = EXCLUDED.way, op_id = EXCLUDED.op_id,"
        " origin_task = EXCLUDED.origin_task, changed_at = EXCLUDED.changed_at, changed_by = EXCLUDED.changed_by,"
        " reason = NULL, driver_state = EXCLUDED.driver_state",
        (
            task.id,
            mode.name,
            mode.version,
            choice.chosen_by,
            choice.way,
            choice.operation_id,
            choice.origin_task,
            now,
            actor.id,
            None if resumed is None else Jsonb(resumed),
        ),
    )
    audit(
        connection,
        actor,
        "task.mode_on",
        task,
        now,
        detail={
            "mode": mode.name,
            "version": mode.version,
            "way": choice.way,
            "chosen_by": str(choice.chosen_by),
            "operation_id": None if choice.operation_id is None else str(choice.operation_id),
            "origin_task": None if choice.origin_task is None else str(choice.origin_task),
        },
        on_behalf_of=on_behalf_of,
    )
    if resumed:
        _tell_went_on(connection, task, resumed, now)
    return cast(dict[str, Any], _current(connection, task.id, mode.name)), True


def switch_off(
    connection: Connection,
    task: TaskRow,
    name: str,
    *,
    actor: Actor,
    now: datetime,
    reason: str,
    operation_id: UUID | None = None,
    on_behalf_of: UUID | None = None,
) -> bool:
    """Switch the mode off (module docstring); whether it changed."""
    current = _current(connection, task.id, name)
    if current is None:
        unchanged()
        return False
    kept = connection.execute(
        "UPDATE hub.task_mode SET state = 'off', reason = %s, changed_at = %s, changed_by = %s,"
        " op_id = COALESCE(%s, op_id) WHERE task_id = %s AND mode = %s RETURNING driver_state::text",
        (reason, now, actor.id, operation_id, task.id, name),
    ).fetchone()
    detail = {
        "mode": name,
        "reason": reason,
        "chosen_by": current["chosen_by"],
        "operation_id": None if operation_id is None else str(operation_id),
    }
    off = audit_row(actor, "task.mode_off", task, now, detail=detail, on_behalf_of=on_behalf_of)
    append_audits(connection, [*_end_rows(task, name, cast(tuple[Any], kept)[0], now), off])
    return True


def store_driver(
    connection: Connection, task: TaskRow, name: str, state: dict[str, Any], *, device: UUID, now: datetime
) -> bool:
    """Keep the driver state a device reported while the mode is on; whether the mode is on. A report older than the
    stored one changes nothing; a new step name is audited (`task.mode_driver`), a report within the same step only
    stored (the drivers' operations carry their own audit, ADR-098 section 4). Its only caller, the device route, takes
    no report of a mode without a device driver (`catalog.driven`, ADR-1417), so no device ever overwrites what the
    hub decided (rule E-76)."""
    row = connection.execute(
        "SELECT driver_state FROM hub.task_mode WHERE task_id = %s AND mode = %s AND state = 'on' FOR UPDATE NOWAIT",
        (task.id, name),
    ).fetchone()
    if row is None:
        unchanged()
        return False
    stored = row[0] or {}
    if str(stored.get("at", "")) > str(state["at"]):
        unchanged()
        return True
    connection.execute(
        "UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s AND mode = %s", (Jsonb(state), task.id, name)
    )
    if stored.get("step") == state["step"]:
        unchanged()
        return True
    audit(
        connection, Actor("device", device), "task.mode_driver", task, now, detail={"mode": name, "step": state["step"]}
    )
    return True


def keep_hub_driver(
    connection: Connection,
    task: TaskRow,
    name: str,
    state: dict[str, Any],
    *,
    now: datetime,
    delivered: tuple[UUID, Sequence[Mapping[str, str | int]]] | None = None,
) -> None:
    """Keep the driver state of a mode the hub runs itself (ADR-1417 section 2: `coordinator`) on the mode's row, which
    the caller holds `FOR UPDATE` while the mode is on. `delivered`: a device's report of the jobs it handed in one
    prompt, each audited `task.mode_driver {mode, **detail}` by that device (the detail: the step of the job's pull
    request and, for one besides the task's newest, its `number`). The hub's own rows of a decision (a new step, job
    or reason) are written by the decision itself, after this write and last in its transaction
    (`agent_hub.coordinator.store.step`)."""
    connection.execute(
        "UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s AND mode = %s", (Jsonb(state), task.id, name)
    )
    if delivered is not None:
        device, details = delivered
        for detail in details:
            audit(
                connection,
                Actor("device", device),
                "task.mode_driver",
                task,
                now,
                detail={"mode": name, **detail},
                device_id=device,
            )


def devices_of(connection: Connection, task_id: UUID) -> list[UUID]:
    """The devices of the task's live sessions (module docstring)."""
    rows = connection.execute(
        "SELECT DISTINCT device_id FROM hub.session WHERE task_id = %s AND device_id IS NOT NULL"
        " AND state NOT IN ('stopped', 'failed') ORDER BY device_id",
        (task_id,),
    ).fetchall()
    return [cast(UUID, row[0]) for row in rows]
