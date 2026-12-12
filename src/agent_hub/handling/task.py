"""The handling of a task (ADR-1012 section 1): `todo`, `session` or `orchestrator`, stored as `hub.task.handling`.

- `requested(handling, captured=..., special=..., switches=...)`: the form check of `handling` in `POST /v1/tasks`
  before the database: refused at `/handling` while the feature `task_handling` is off, for a captured task anything
  but `todo`, for a task with its prompt or `start` `todo`, and for the hosted orchestrator's task or an analysis
  (`special`) anything but `session`.
- `for_new_task(connection, org, requested, captured=...)`: the handling a new task is stored with: the requested one,
  else `todo` for a captured task, else the organization's `default_handling` (`session` when that is `todo`).
- `start_model(connection, org, handling, model_id, ...)`: the model a new or first started task is stored with when
  the person chose none - the organization's role model while the feature is on and the organization passes the gate
  `task.model` (ADR-641 section 1); otherwise none and no error.
- `on_first_start(connection, task, ...)`: the first agent of a `todo` task makes it `session` (audit `task.handling`)
  and stores its role model when it has no model; called under the task lock before its main session is created.
- `change(connection, user, task, handling, ...)`: `PUT /v1/tasks/{task}/handling` on a locked writable task.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.recorder import unchanged
from agent_hub.errors import HubError
from agent_hub.features import TASK_HANDLING, Switches
from agent_hub.handling.settings import HANDLINGS, SESSION, TODO, current, role_model
from agent_hub.models.allowed import require_feature
from agent_hub.profiles.model import ORCHESTRATOR as HOSTED
from agent_hub.sessions import rows
from agent_hub.sessions.derive import CLOSED, FINAL
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import Actor, TaskRow, audit

Connection = psycopg.Connection[Any]
POINTER = "/handling"
AUDIT = "task.handling"


def _invalid() -> HubError:
    return HubError("request_invalid", detail={"pointers": [POINTER]})


def requested(handling: str | None, *, captured: bool, special: bool, switches: Switches) -> str | None:
    """The form check of `handling` in `POST /v1/tasks` (module docstring); the named value, None without one."""
    if handling is None:
        return None
    if not switches.enabled(TASK_HANDLING) or handling not in HANDLINGS:
        raise _invalid()
    if captured != (handling == TODO) or (special and handling != SESSION):
        raise _invalid()
    return handling


def for_new_task(connection: Connection, org_id: UUID, named: str | None, *, captured: bool, special: bool) -> str:
    """The handling a new task is stored with (module docstring); the hosted orchestrator's task and an analysis
    (`special`) are always `session`."""
    if named is not None:
        return named
    if captured:
        return TODO
    if special:
        return SESSION
    preselected = current(connection, org_id)["default_handling"]
    return SESSION if preselected == TODO else preselected


def _gate_passes(connection: Connection, org_id: UUID, root_key: bytes) -> bool:
    """Whether the organization passes the feature gate of a task's model (ADR-641 section 1)."""
    try:
        require_feature(connection, org_id, root_key)  # its one refusal is `409 peer_outdated`
    except HubError:
        return False
    return True


def start_model(
    connection: Connection,
    org_id: UUID,
    handling: str,
    model_id: str | None,
    *,
    switches: Switches,
    root_key: bytes,
) -> str | None:
    """The model a task starts with (module docstring): the chosen one, else the role model where it applies."""
    if model_id is not None or not switches.enabled(TASK_HANDLING):
        return model_id
    found = role_model(connection, org_id, handling)
    if found is None or not _gate_passes(connection, org_id, root_key):
        return None
    return found


def on_first_start(
    connection: Connection,
    task: TaskRow,
    *,
    actor: Actor,
    now: datetime,
    switches: Switches,
    root_key: bytes,
) -> None:
    """The first agent of a task starts (module docstring): a `todo` becomes `session` (no person chose it, so no role
    model applies); a handling a person chose before the start gives a task without a model its role model."""
    stored = cast(
        tuple[str, str | None],
        connection.execute("SELECT handling, model_id FROM hub.task WHERE id = %s", (task.id,)).fetchone(),
    )
    if stored[0] == TODO:
        connection.execute("UPDATE hub.task SET handling = %s WHERE id = %s", (SESSION, task.id))
        audit(connection, actor, AUDIT, task, now, detail={"handling": SESSION})
        return
    model = start_model(connection, task.org_id, stored[0], stored[1], switches=switches, root_key=root_key)
    if model != stored[1]:
        connection.execute("UPDATE hub.task SET model_id = %s WHERE id = %s", (model, task.id))


def _refusal(connection: Connection, task: TaskRow, handling: str) -> HubError | None:
    """Why the handling of the task may not change to `handling` now (03-api.md section 4.15a), None when it may."""
    if task.state == CLOSED:
        return HubError("conflict", detail={"reason": "closed"})
    kind = cast(
        tuple[bool, bool],
        connection.execute(
            "SELECT analysis IS NOT NULL, agent_profile->>'name' = %s FROM hub.task WHERE id = %s",
            (HOSTED, task.id),
        ).fetchone(),
    )
    if kind[1] and handling != SESSION:
        return HubError("forbidden", detail={"reason": "orchestrator"})
    if kind[0] and handling != SESSION:
        return HubError("forbidden", detail={"reason": "analysis"})
    running = connection.execute(
        "SELECT 1 FROM hub.session WHERE task_id = %s AND depth = 0 AND state <> ALL(%s) LIMIT 1",
        (task.id, sorted(FINAL)),
    ).fetchone()
    return None if running is None else HubError("conflict", detail={"reason": "running"})


def change(
    connection: Connection, task: TaskRow, handling: str, *, actor: Actor, now: datetime, effects: Effects
) -> dict[str, Any]:
    """`PUT /v1/tasks/{task}/handling` on a locked writable task (module docstring; the route's body allows only the
    three values); the answer `{task}`."""
    stored = cast(tuple[str], connection.execute("SELECT handling FROM hub.task WHERE id = %s", (task.id,)).fetchone())
    if stored[0] == handling:
        unchanged()
        return {"task": rows.task_json(connection, task.id)}
    refused = _refusal(connection, task, handling)
    if refused is not None:
        raise refused
    connection.execute("UPDATE hub.task SET handling = %s WHERE id = %s", (handling, task.id))
    audit(connection, actor, AUDIT, task, now, detail={"handling": handling})
    row = rows.task_json(connection, task.id) or {}
    effects.org_frame(task.org_id, "task", row)
    return {"task": row}
