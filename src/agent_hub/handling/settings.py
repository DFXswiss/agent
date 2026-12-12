"""The organization's setting of task handling (ADR-1012 section 4): the models of the three roles and the handling the
clients preselect.

- `hub.org_task_handling` holds at most one row per organization; without one the hub applies `DEFAULTS`, DFX's own
  setting, which is also what a new organization starts with.
- `answer(connection, org)`: `{settings, defaults, stored, set_at}` of `GET /v1/orgs/{org}/task-handling`.
- `put(connection, org, user, values, ...)`: `PUT /v1/orgs/{org}/task-handling` (an admin of the organization): every
  model must be one the catalog allows for some access kind (`400 params_invalid` at the field, the rule of ADR-641
  section 1); an unchanged setting writes nothing; a change writes the row (the trigger keeps the old one in
  `hub.row_history`, E-66) and the audit row `org.task_handling` with the changed values.
- `role_model(connection, org, handling)`: the model of a task handled by `session` or `orchestrator` that is started
  without a model the person chose; `child_model(connection, org, parent, requested)`: the model of a subagent - its
  own, else in an orchestrator task the executor model at any depth below the orchestrator session (unless its parent
  runs on a model its own request named), else none.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from types import MappingProxyType
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AUDIT_LOCK, AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.config import ModelCatalog
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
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
        "executor_model": "claude-opus-5-5",
        "session_model": "claude-opus-5-5",
        "default_handling": SESSION,
    }
)
"""DFX's setting, the owner's defaults for every organization without a row of its own (ADR-1012 section 4)."""
ROLE_OF: Mapping[str, str] = MappingProxyType({SESSION: "session_model", ORCHESTRATOR: "orchestrator_model"})
"""The field of the model of a task's main session by its handling."""


def _row(connection: Connection, org_id: UUID) -> tuple[Any, ...] | None:
    return connection.execute(
        "SELECT orchestrator_model, executor_model, session_model, default_handling, set_at"
        " FROM hub.org_task_handling WHERE org_id = %s",
        (org_id,),
    ).fetchone()


def current(connection: Connection, org_id: UUID) -> dict[str, str]:
    """The setting in effect for the organization: its row, else `DEFAULTS`."""
    row = _row(connection, org_id)
    return dict(DEFAULTS) if row is None else dict(zip(FIELDS, row[:4], strict=True))


def answer(connection: Connection, org_id: UUID) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/task-handling` (module docstring)."""
    row = _row(connection, org_id)
    return {
        "settings": dict(DEFAULTS) if row is None else dict(zip(FIELDS, row[:4], strict=True)),
        "defaults": dict(DEFAULTS),
        "stored": row is not None,
        "set_at": None if row is None else format_time(row[4]),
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
    *,
    now: datetime,
    catalog: ModelCatalog,
) -> dict[str, Any]:
    """`PUT /v1/orgs/{org}/task-handling` in the caller's transaction, after the caller checked the admin right and the
    form (module docstring); the answer of `GET`."""
    check(catalog, values)
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))  # the audit lock before the row
    row = connection.execute(
        "SELECT orchestrator_model, executor_model, session_model, default_handling FROM hub.org_task_handling"
        " WHERE org_id = %s FOR UPDATE",
        (org_id,),
    ).fetchone()
    # the first row records every value, a change of a row the changed ones
    before = {} if row is None else dict(zip(FIELDS, row, strict=True))
    changed = {name: values[name] for name in FIELDS if values[name] != before.get(name)}
    if not changed:
        unchanged()
        return answer(connection, org_id)
    connection.execute(
        "INSERT INTO hub.org_task_handling (org_id, orchestrator_model, executor_model, session_model,"
        " default_handling, set_by, set_at) VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (org_id) DO UPDATE SET"
        " orchestrator_model = EXCLUDED.orchestrator_model, executor_model = EXCLUDED.executor_model,"
        " session_model = EXCLUDED.session_model, default_handling = EXCLUDED.default_handling,"
        " set_by = EXCLUDED.set_by, set_at = EXCLUDED.set_at",
        (org_id, *(values[name] for name in FIELDS), user, now),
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


def child_model(connection: Connection, org_id: UUID, parent: UUID, requested: str | None) -> tuple[str | None, bool]:
    """The model a subagent is started for (module docstring) and whether the hub chose it: its request's own (a
    required model); else, in a task handled by `orchestrator`, the organization's executor model at any depth
    (ADR-1012 section 4; a preference, like a role model: `hub.session.requested_by_role`) - for a child of the
    orchestrator session and for a child of a subagent that itself runs on the executor model -; else none: a child of
    a subagent whose request named its own model inherits that model's binding as before (ADR-791), and outside an
    orchestrator task the task's model or the owner's default applies as before."""
    if requested is not None:
        return requested, False
    if orchestrating(connection, parent) or _on_executor_model(connection, parent):
        return current(connection, org_id)["executor_model"], True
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
