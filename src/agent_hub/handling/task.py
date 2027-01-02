"""The handling of a task (ADR-1012 section 1): `todo`, `session` or `orchestrator`, stored as `hub.task.handling`.

- `requested(handling, captured=..., special=..., switches=...)`: the form check of `handling` in `POST /v1/tasks`
  before the database: refused at `/handling` while the feature `task_handling` is off, for a captured task anything
  but `todo`, for a task with its prompt or `start` `todo`, and for the hosted orchestrator's task or an analysis
  (`special`) anything but `session`.
- `for_new_task(connection, org, requested, captured=..., special=..., switches=...)`: the handling a new task is
  stored with: the requested one, else `todo` for a captured task, else `session` for the hosted orchestrator's task,
  an analysis and every task while the feature is off, else the organization's `default_handling` (`session` when
  that is `todo`).
- `start_model(connection, org, handling, model_id, ...)`: the model a task is stored with when its first main
  session starts and the person chose none - the organization's role model while the feature is on; otherwise none.
  No device decides it, and it is a preference, not a choice (`model_by_role`, ADR-1012 section 4): the placement
  treats the task like one without a model (any eligible device, never `device_outdated`, no start ended
  `model_outdated`), and the session does not require it (`agent_hub.models.access.REQUIRED_MODEL`).
- `on_first_start(connection, task, ...)`: the first agent of a captured task: a `todo` becomes `session` (audit
  `task.handling`) and a task without a model gets its role model; called under the task lock before its first main
  session is created.
- `change(connection, user, task, handling, ...)`: `PUT /v1/tasks/{task}/handling` on a locked writable task; `todo`
  only for a task that never had a main session (`409 conflict`, reason `started`), so a task with an agent is never
  a to-do and `on_first_start` is the one place a to-do turns into a session.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents import combinations, pinning
from agent_hub.agents.combinations import Combination
from agent_hub.audit.recorder import unchanged
from agent_hub.config import ModelCatalog
from agent_hub.errors import HubError
from agent_hub.features import TASK_HANDLING, Switches
from agent_hub.handling.settings import HANDLINGS, ORCHESTRATOR, SESSION, TODO, current, fits, pin_of, role_model
from agent_hub.profiles.model import ORCHESTRATOR as HOSTED
from agent_hub.sessions import compaction_kept, rows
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


def for_new_task(
    connection: Connection, org_id: UUID, named: str | None, *, captured: bool, special: bool, switches: Switches
) -> str:
    """The handling a new task is stored with (module docstring); the hosted orchestrator's task, an analysis and a
    review of a release (`special`) are always `session`, and so is every task with a prompt while the feature is off
    (ADR-1012 section 6: no preselection of the organization applies then)."""
    if named is not None:
        return named
    if captured:
        return TODO
    if special or not switches.enabled(TASK_HANDLING):
        return SESSION
    preselected = current(connection, org_id)["default_handling"]
    return SESSION if preselected == TODO else preselected


def start_model(
    connection: Connection,
    org_id: UUID,
    handling: str,
    model_id: str | None,
    *,
    switches: Switches,
    catalog: ModelCatalog | None = None,
    pinned: Combination | None = None,
) -> str | None:
    """The model a task starts with (module docstring): the chosen one - the person's, or the model of a workgroup
    default combination (ADR-1027) -, else the role model while the feature is on and the task's combination `pinned`
    allows it (`settings.fits`), else none."""
    if model_id is not None or not switches.enabled(TASK_HANDLING):
        return model_id
    return fits(catalog, pinned, role_model(connection, org_id, handling))


def on_first_start(
    connection: Connection,
    task: TaskRow,
    *,
    actor: Actor,
    now: datetime,
    switches: Switches,
    catalog: ModelCatalog | None = None,
) -> None:
    """The first agent of a task starts (module docstring): a `todo` becomes `session`, and a task without a chosen
    model gets the role model of its handling where its combination allows it (ADR-1012 section 4)."""
    stored = cast(
        tuple[str, str | None],
        connection.execute("SELECT handling, model_id FROM hub.task WHERE id = %s", (task.id,)).fetchone(),
    )
    handling = stored[0]
    if handling == TODO:
        handling = SESSION
        connection.execute("UPDATE hub.task SET handling = %s WHERE id = %s", (handling, task.id))
        audit(connection, actor, AUDIT, task, now, detail={"handling": handling})
    pinned = pin_of(connection, task.id, switches)
    model = start_model(connection, task.org_id, handling, stored[1], switches=switches, catalog=catalog, pinned=pinned)
    if model != stored[1]:
        connection.execute("UPDATE hub.task SET model_id = %s, model_by_role = true WHERE id = %s", (model, task.id))
        compaction_kept.keep(connection, [task.id])  # what the task shows for its model (ADR-5798)


def _refusal(connection: Connection, task: TaskRow, handling: str) -> HubError | None:
    """Why the handling of the task may not change to `handling` now (03-api.md section 4.15a), None when it may."""
    if task.state == CLOSED:
        return HubError("conflict", detail={"reason": "closed"})
    fixed = _fixed(connection, task, handling)
    if fixed is not None:
        return fixed
    # NULL: the task never had a main session; true: one has not ended
    running = cast(
        tuple[bool | None],
        connection.execute(
            "SELECT bool_or(state <> ALL(%s)) FROM hub.session WHERE task_id = %s AND depth = 0",
            (sorted(FINAL), task.id),
        ).fetchone(),
    )[0]
    if running:
        return HubError("conflict", detail={"reason": "running"})
    if handling == TODO and running is not None:
        # a task that had an agent is no to-do any more: its next prompt starts a session (ADR-1012 section 1)
        return HubError("conflict", detail={"reason": "started"})
    return None


def _fixed(connection: Connection, task: TaskRow, handling: str) -> HubError | None:
    """Why the kind of the task keeps it from `handling` whatever its state: the hosted orchestrator's task and an
    analysis stay `session`, and a task pinned to the third agent program never becomes `orchestrator`; None when
    nothing does."""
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
    pinned = pinning.of_task(connection, task.id)
    if handling == ORCHESTRATOR and pinned is not None and pinned.program not in combinations.FULL_PROGRAMS:
        # an orchestrator session runs the first and the second agent program: its computed profile is a rights profile,
        # which the third one does not run (ADR-1027 section 13, detail `profile`)
        return combinations.unavailable(combinations.PROFILE)
    return None


def _role_switch(
    connection: Connection,
    task: TaskRow,
    handling: str,
    by_role: str | None,
    *,
    actor: Actor,
    now: datetime,
    switches: Switches,
    catalog: ModelCatalog | None,
) -> None:
    """A model the hub stored as the role model of the old handling (`by_role`, None for a model a person chose or
    none) becomes the new handling's role model (ADR-1012 section 4); a model a person chose, every model while the
    role model cannot apply (the feature off, no role model set, or one the task's combination does not allow), and a
    role model equal to the stored one stay, without a write or an audit row."""
    if by_role is None:
        return
    pinned = pin_of(connection, task.id, switches)
    model = start_model(connection, task.org_id, handling, None, switches=switches, catalog=catalog, pinned=pinned)
    if model is None or model == by_role:
        return
    connection.execute("UPDATE hub.task SET model_id = %s WHERE id = %s", (model, task.id))
    audit(connection, actor, "task.model", task, now, detail={"model_id": model})


def change(
    connection: Connection,
    task: TaskRow,
    handling: str,
    *,
    actor: Actor,
    now: datetime,
    effects: Effects,
    switches: Switches,
    catalog: ModelCatalog | None = None,
) -> dict[str, Any]:
    """`PUT /v1/tasks/{task}/handling` on a locked writable task (module docstring; the route's body allows only the
    three values); the answer `{task}`. A change between `session` and `orchestrator` of a task whose model the hub
    stored as a role model stores the new role's model (`_role_switch`); a task pinned to the third agent program
    never becomes `orchestrator` (`409 combination_unavailable`, reason `profile`, ADR-1027)."""
    stored = cast(
        tuple[str, str | None],
        connection.execute(
            "SELECT handling, CASE WHEN model_by_role THEN model_id END FROM hub.task WHERE id = %s", (task.id,)
        ).fetchone(),
    )
    if stored[0] == handling:
        unchanged()
        return {"task": rows.task_json(connection, task.id)}
    refused = _refusal(connection, task, handling)
    if refused is not None:
        raise refused
    connection.execute("UPDATE hub.task SET handling = %s WHERE id = %s", (handling, task.id))
    audit(connection, actor, AUDIT, task, now, detail={"handling": handling})
    _role_switch(connection, task, handling, stored[1], actor=actor, now=now, switches=switches, catalog=catalog)
    compaction_kept.keep(connection, [task.id])  # an orchestrator never compacts early (ADR-5798)
    row = rows.task_json(connection, task.id) or {}
    effects.org_frame(task.org_id, "task", row)
    return {"task": row}
