"""The organization's setting of task handling (ADR-1012 section 4): the models of the three roles, the handling the
clients preselect, and the working modes they preselect for a new task (`default_modes`, ADR-1417 addendum "The default
is a setting"). The hub itself switches no mode on by it: a client shows or names it and the person may leave it out.

- `hub.org_task_handling` holds at most one row per organization; without one the hub applies `DEFAULTS`, DFX's own
  setting, which is also what a new organization starts with.
- `answer(connection, org)`: `{settings, defaults, stored, set_at}` of `GET /v1/orgs/{org}/task-handling`.
- `put(connection, org, user, values, ...)`: `PUT /v1/orgs/{org}/task-handling` (an admin of the organization): every
  model must be one the catalog allows for some access kind (`400 params_invalid` at the field, the rule of ADR-641
  section 1); an unchanged setting writes nothing; a change writes the row (the trigger keeps the old one in
  `hub.row_history`, E-66) and the audit row `org.task_handling` with the changed values. A request without
  `default_modes`, as a client of before sends it, keeps the stored modes.
- `role_model(connection, org, handling)`: the model of a task handled by `session` or `orchestrator` that is started
  without a model the person chose; `child_model(connection, org, parent, requested)`: the model of a subagent - its
  own, else in an orchestrator task the executor model at any depth below the orchestrator session (unless its parent
  runs on a model its own request named: then none, and it follows that parent, unless a person chose the task's
  model, which it then runs on - `agent_hub.models.access.CHOSEN_MODEL`), else none.
- With the agent programs of ADR-1027 (the owner's decisions of 2026-12-13): a model the hub chooses - a role model or
  the executor model - is stored only where the task's combination allows it (`fits`, `combinations.model_allowed`);
  otherwise none is stored and the task runs as it would without one (#1027's own default). A workgroup default
  combination that names a model gives the task that model at its creation, a choice (`agent_hub.agents.pinning`), so
  no role model replaces it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from types import MappingProxyType
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents import combinations, pinning
from agent_hub.agents.combinations import Combination
from agent_hub.audit.chain import AUDIT_LOCK, AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.config import ModelCatalog
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.features import Switches
from agent_hub.profiles.store import orchestrating

Connection = psycopg.Connection[Any]
AUDIT = "org.task_handling"
TODO, SESSION, ORCHESTRATOR = "todo", "session", "orchestrator"
HANDLINGS = (TODO, SESSION, ORCHESTRATOR)
MODELS = ("orchestrator_model", "executor_model", "session_model")
FIELDS = (*MODELS, "default_handling")
DEFAULTS: Mapping[str, str] = MappingProxyType(
    {
        "orchestrator_model": "claude-fable-5-2",
        "executor_model": "claude-opus-5-6",
        "session_model": "claude-opus-5-6",
        "default_handling": SESSION,
    }
)
"""DFX's setting, the defaults for every organization without a row of its own (ADR-1012 section 4); the executor and
single-session model are the 5.6 Opus model since the rollout (decisions/CLI-355.md decision 9, amendments). A row an
organization stored keeps its own values, and a task keeps the role model it was stored with
(`hub.task.model_by_role`)."""
MODES_FIELD = "default_modes"
DEFAULT_MODES: tuple[str, ...] = ()
"""DFX's default of `default_modes`: no working mode is preselected (ADR-1417 addendum "The default is a setting")."""
NO_MODES = "none"
"""How the audit row names an empty `default_modes`: its values are flat."""
ROLE_OF: Mapping[str, str] = MappingProxyType({SESSION: "session_model", ORCHESTRATOR: "orchestrator_model"})
"""The field of the model of a task's main session by its handling."""


def _row(connection: Connection, org_id: UUID) -> tuple[Any, ...] | None:
    return connection.execute(
        "SELECT orchestrator_model, executor_model, session_model, default_handling, default_modes, set_at"
        " FROM hub.org_task_handling WHERE org_id = %s",
        (org_id,),
    ).fetchone()


def current(connection: Connection, org_id: UUID) -> dict[str, str]:
    """The role models and the preselected handling in effect for the organization: its row, else `DEFAULTS`."""
    row = _row(connection, org_id)
    return dict(DEFAULTS) if row is None else dict(zip(FIELDS, row[:4], strict=True))


def answer(connection: Connection, org_id: UUID) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/task-handling` (module docstring)."""
    row = _row(connection, org_id)
    defaults = {**DEFAULTS, MODES_FIELD: list(DEFAULT_MODES)}
    return {
        "settings": defaults if row is None else dict(zip((*FIELDS, MODES_FIELD), row[:5], strict=True)),
        "defaults": defaults,
        "stored": row is not None,
        "set_at": None if row is None else format_time(row[5]),
    }


def check(catalog: ModelCatalog, values: Mapping[str, str]) -> None:
    """`400 params_invalid` with the pointer of every model the catalog allows for no access kind."""
    wrong = [f"/{name}" for name in MODELS if not catalog.offered(values[name])]
    if wrong:
        raise HubError("params_invalid", detail={"pointers": wrong})


def put(
    connection: Connection,
    org_id: UUID,
    user: UUID,
    values: Mapping[str, str],
    modes: Sequence[str] | None = None,
    *,
    now: datetime,
    catalog: ModelCatalog,
) -> dict[str, Any]:
    """`PUT /v1/orgs/{org}/task-handling` in the caller's transaction, after the caller checked the admin right and the
    form (module docstring); `modes` None keeps the stored `default_modes`; the answer of `GET`."""
    check(catalog, values)
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))  # the audit lock before the row
    row = connection.execute(
        "SELECT orchestrator_model, executor_model, session_model, default_handling, default_modes"
        " FROM hub.org_task_handling WHERE org_id = %s FOR UPDATE",
        (org_id,),
    ).fetchone()
    # the first row records every value, a change of a row the changed ones
    before = {} if row is None else dict(zip(FIELDS, row[:4], strict=True))
    changed = {name: values[name] for name in FIELDS if values[name] != before.get(name)}
    before_modes = None if row is None else list(row[4])
    chosen = list(modes) if modes is not None else before_modes or list(DEFAULT_MODES)
    if chosen != before_modes:
        changed[MODES_FIELD] = ",".join(chosen) or NO_MODES
    if not changed:
        unchanged()
        return answer(connection, org_id)
    connection.execute(
        "INSERT INTO hub.org_task_handling (org_id, orchestrator_model, executor_model, session_model,"
        " default_handling, default_modes, set_by, set_at) VALUES (%s, %s, %s, %s, %s, %s::text[], %s, %s)"
        " ON CONFLICT (org_id) DO UPDATE SET"
        " orchestrator_model = EXCLUDED.orchestrator_model, executor_model = EXCLUDED.executor_model,"
        " session_model = EXCLUDED.session_model, default_handling = EXCLUDED.default_handling,"
        " default_modes = EXCLUDED.default_modes, set_by = EXCLUDED.set_by, set_at = EXCLUDED.set_at",
        (org_id, *(values[name] for name in FIELDS), chosen, user, now),
    )
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=AUDIT,
            result="ok",
            org_id=org_id,
            target_kind="org",
            target_id=str(org_id),
            detail=changed,
        ),
    )
    return answer(connection, org_id)


def role_model(connection: Connection, org_id: UUID, handling: str) -> str | None:
    """The model of the main session of a task handled by `handling` that starts without a chosen model: the
    organization's `session_model` or `orchestrator_model`; None for `todo`."""
    field = ROLE_OF.get(handling)
    return None if field is None else current(connection, org_id)[field]


def fits(catalog: ModelCatalog | None, pinned: Combination | None, model: str | None) -> str | None:
    """`model`, a model the hub chooses (a role model, the executor model), where the task's combination allows it
    (module docstring; ADR-1027 `combinations.model_allowed`), else None; a task whose pin does not hold, and a caller
    without the catalog, take it unchecked."""
    if model is None or pinned is None or catalog is None:
        return model
    return model if combinations.model_allowed(catalog, pinned, model) else None


def pin_of(connection: Connection, task_id: UUID, switches: Switches | None) -> Combination | None:
    """The combination the sessions of the task run now (`pinning.effective`), None for a task that is not pinned, whose
    pin does not hold, and for a caller without the hub's switches."""
    if switches is None:
        return None
    return pinning.effective(pinning.of_task(connection, task_id), switches).combination


def child_model(
    connection: Connection,
    org_id: UUID,
    parent: UUID,
    requested: str | None,
    *,
    catalog: ModelCatalog | None = None,
    switches: Switches | None = None,
) -> tuple[str | None, bool]:
    """The model a subagent is started for (module docstring) and whether the hub chose it: its request's own (a
    required model); else, in a task handled by `orchestrator`, the organization's executor model at any depth
    (ADR-1012 section 4; a preference, like a role model: `hub.session.requested_by_role`) - for a child of the
    orchestrator session and for a child of a subagent that itself runs on the executor model - where the task's
    combination allows it (`fits`); else none: a child of a subagent whose request named its own model inherits that
    model's binding as before (ADR-791), unless a person chose the task's model, which it then runs on
    (`access.CHOSEN_MODEL`), and outside an orchestrator task the task's model or the owner's default applies as
    before."""
    if requested is not None:
        return requested, False
    if orchestrating(connection, parent) or _on_executor_model(connection, parent):
        task = connection.execute("SELECT task_id FROM hub.session WHERE id = %s", (parent,)).fetchone()
        pinned = None if task is None else pin_of(connection, task[0], switches)
        executor = fits(catalog, pinned, current(connection, org_id)["executor_model"])
        return executor, executor is not None
    return None, False


def _on_executor_model(connection: Connection, session: UUID) -> bool:
    """Whether `session` is a subagent of a task handled by `orchestrator` that runs on the executor model the hub
    chose for it (`requested_by_role`), so its own children default to the executor model too."""
    row = connection.execute(
        "SELECT s.requested_by_role AND t.handling = 'orchestrator' FROM hub.session s"
        " JOIN hub.task t ON t.id = s.task_id WHERE s.id = %s",
        (session,),
    ).fetchone()
    return row is not None and bool(row[0])
