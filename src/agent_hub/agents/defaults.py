"""The default combination of a workgroup (ADR-1027; the owner's decision 7 of 2026-12-12).

Each workgroup has a default combination of agent program, provider family, access kind and model
(`agent_hub.agents.combinations`) that a new task takes at its creation and keeps (`agent_hub.agents.pinning`).

- `of(connection, wg)`: the stored default (`hub.wg_agent_default`), else the derived one (`DERIVED`) - the rule of the
  migration `20261212110500_agent_combinations`, which gave every workgroup that existed then its row: the first agent
  program on `claude` with `api_key` when an active user member of the organization holds an own API key record and none
  holds an own subscription record, else `subscription`; the model null. A workgroup created later takes the same rule
  until an admin stores a default; nothing writes a row for it on the side.
- `view(connection, wg)`: `agent_default` (the combination with `model_id`, `set_by` and `set_at` - both null for the
  derived default and the migration's row) and `agent_combinations` (the table, `combinations.published`) of
  `GET /v1/workgroups/{wg}`, only while the feature `multi_agent` is on (the route asks).
- `set_default(...)`: `PUT /v1/workgroups/{wg}/agent-default` in the caller's transaction - an admin of the workgroup's
  organization who also writes in the workgroup (`org:admin` and `wg:write`, ADR-1027 section 4: the hub has no
  workgroup admin of its own; the inherited read of an admin does not suffice), never on an archived workgroup
  (`403 forbidden`), an allowed combination (`400 request_invalid` with the pointers of `combinations.pointers`) and
  a model of it (`combinations.model_allowed`, pointer `/model_id`). The audit row `workgroup.agent_default` names
  the new values; the same values again change nothing (`unchanged`). A new default changes no existing task: each
  keeps the combination it was created with.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents import combinations
from agent_hub.agents.combinations import Combination
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.config import ModelCatalog
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.orgs import rights

Connection = psycopg.Connection[Any]
STORED = (
    "SELECT agent_program, provider_family, access_kind, model_id, set_by, set_at FROM hub.wg_agent_default"
    " WHERE wg_id = %s"
)
DERIVED = (
    "SELECT CASE WHEN EXISTS (SELECT 1 FROM hub.org_member m JOIN hub.credential c ON c.owner_id = m.principal_id"
    " WHERE m.org_id = w.org_id AND m.kind = 'user' AND m.removed_seq IS NULL AND c.kind = 'anthropic_api_key'"
    " AND c.is_primary) AND NOT EXISTS (SELECT 1 FROM hub.org_member m JOIN hub.credential c"
    " ON c.owner_id = m.principal_id WHERE m.org_id = w.org_id AND m.kind = 'user' AND m.removed_seq IS NULL"
    " AND c.kind = 'claude_subscription' AND c.is_primary) THEN 'api_key' ELSE 'subscription' END"
    " FROM hub.wg w WHERE w.id = %s"
)
"""The access kind of the derived default of a workgroup (module docstring): the rule of the migration."""


def of(connection: Connection, wg: UUID) -> tuple[Combination, str | None]:
    """The workgroup's default combination and model (module docstring); the derived one without a stored row."""
    row = connection.execute(STORED, (wg,)).fetchone()
    if row is not None:
        found = combinations.find(row[0], row[1], row[2])
        assert found is not None  # the table's check admits only allowed combinations
        return found, row[3]
    return claude(connection, wg), None


def claude(connection: Connection, wg: UUID) -> Combination:
    """The first agent program on `claude` with the access kind of the derived default (`DERIVED`): the default of a
    workgroup without a stored row, and the combination of a task of the first program only (`first_program`) when the
    workgroup's default names another program."""
    derived = connection.execute(DERIVED, (wg,)).fetchone()
    kind = combinations.SUBSCRIPTION if derived is None else derived[0]
    found = combinations.find(combinations.CLAUDE_CODE, combinations.CLAUDE, kind)
    assert found is not None  # both kinds of the rule are rows of the table
    return found


def first_program(connection: Connection, wg: UUID) -> tuple[Combination, str | None]:
    """The default of a task that runs only the first agent program (ADR-1027 section 13: a captured task, an analysis;
    `agent_hub.agents.pinning.for_new_task`): the workgroup's default while it names the first program, else the first
    program with the workgroup's `claude` access (`claude`) and the program's default model."""
    combination, model = of(connection, wg)
    if combination.program == combinations.CLAUDE_CODE:
        return combination, model
    return claude(connection, wg), None


def view(connection: Connection, wg: UUID) -> dict[str, Any]:
    """`agent_default` and `agent_combinations` of `GET /v1/workgroups/{wg}` (module docstring)."""
    row = connection.execute(STORED, (wg,)).fetchone()
    combination, model = of(connection, wg)
    set_by = None if row is None or row[4] is None else str(row[4])
    set_at = None if row is None or row[4] is None else format_time(row[5])
    return {
        "agent_default": {**combination.as_json(model), "set_by": set_by, "set_at": set_at},
        "agent_combinations": combinations.published(),
    }


def checked(catalog: ModelCatalog, values: dict[str, Any], prefix: str = "") -> tuple[Combination, str | None]:
    """The allowed combination and model of request values `{agent_program, provider_family, access_kind,
    model_id}` (`400 request_invalid` with the pointers otherwise, under `prefix`)."""
    program, family, kind = (values.get(name) for name in combinations.FIELDS)
    pointers = combinations.pointers(program, family, kind, prefix)
    if pointers:
        raise HubError("request_invalid", detail={"pointers": pointers})
    combination = combinations.find(program, family, kind)
    assert combination is not None  # no pointer: an allowed combination
    model = values.get("model_id")
    if not combinations.model_allowed(catalog, combination, model):
        raise HubError("request_invalid", detail={"pointers": [f"{prefix}/model_id"]})
    return combination, model


def set_default(
    connection: Connection,
    user: UUID,
    wg: UUID,
    combination: Combination,
    *,
    model: str | None,
    now: datetime,
) -> dict[str, Any]:
    """`PUT /v1/workgroups/{wg}/agent-default` (module docstring) inside the caller's transaction; the answer
    `{agent_default, agent_combinations}`. The caller checked the values (`checked`)."""
    org = rights.wg_org(connection, wg)
    if org is None:
        raise HubError("not_found")
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
    # `wg:write` holds on no archived workgroup (`rights.require` answers `403 forbidden` there)
    rights.require(connection, user, rights.WG_WRITE, wg_id=wg, write=True)
    current = connection.execute(
        "SELECT agent_program, provider_family, access_kind, model_id FROM hub.wg_agent_default WHERE wg_id = %s"
        " FOR UPDATE",
        (wg,),
    ).fetchone()
    wanted = (combination.program, combination.family, combination.kind, model)
    if current is not None and tuple(current) == wanted:
        unchanged()
        return view(connection, wg)
    connection.execute(
        "INSERT INTO hub.wg_agent_default (wg_id, org_id, agent_program, provider_family, access_kind, model_id,"
        " set_by, set_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (wg_id) DO UPDATE SET"
        " agent_program = EXCLUDED.agent_program, provider_family = EXCLUDED.provider_family,"
        " access_kind = EXCLUDED.access_kind, model_id = EXCLUDED.model_id, set_by = EXCLUDED.set_by,"
        " set_at = EXCLUDED.set_at",
        (wg, org, *wanted, user, now),
    )
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action="workgroup.agent_default",
            result="ok",
            org_id=org,
            wg_id=wg,
            target_kind="workgroup",
            target_id=str(wg),
            detail=combination.as_json(model),
        ),
    )
    return view(connection, wg)
