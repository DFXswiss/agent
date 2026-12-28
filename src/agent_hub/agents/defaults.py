"""The default combination of a workgroup (ADR-1027; the owner's decision 7 of 2026-12-12).

Each workgroup has a default combination of agent program, provider family, access kind and model
(`agent_hub.agents.combinations`) that a new task takes at its creation and keeps (`agent_hub.agents.pinning`).

- `of(connection, wg)`: the stored default (`hub.wg_agent_default`, set by an admin), else None - the **migrated
  default**: the first agent program with **the creator's current access** (ADR-1027 section 5, the main session's
  reading of the owner's "their current access": no member loses the access they run on today). The migration
  `20261212110500_agent_combinations` writes no row, so every workgroup that has no admin-set default has this one.
- `current_access(connection, user, org, root_key)`: the creator's current access, resolved at the task's creation
  with the rules of ADR-818 section 2 (`agent_hub.models.access.plan`) - the kind the walk of the creator's access
  preference (`hub.user_settings.model_access`, default `auto`) starts on now: `platform` is DFX access (family
  `openrouter`), `subscription` and `api_key` themselves; `auto` the own subscription when the creator holds one, else
  the own API key when they hold one, else the organization's subscriptions when the one rule releases one for the
  organization or the verified platform log grants it the operator's (`subscriptions.shared.released_in`), else DFX
  access when the organization holds a live DFX key (`hub.dfx_key`), else `subscription`. The task stores that kind
  and keeps it (the owner's decision 6 holds per task); a DFX access user's task is `claude-code`/`openrouter`/
  `platform`.
- `for_creator(...)`: the combination and model a new task of the creator takes (`of`, the migrated default resolved
  by `current_access`); `within(..., programs)` the same for a task that runs only some programs (ADR-1027 section
  13 and the owner's decision of 2026-12-14: a captured task and an analysis the first and the second program, a window
  of the agent tool only the first): an admin-set default of one of them as it is, else the creator's current access.
- `view(connection, wg)`: `agent_default` (the combination with `model_id`, `set_by` and `set_at`; for the migrated
  default `provider_family` and `access_kind` null - "the creator's current access" - and `model_id`, `set_by` and
  `set_at` null) and `agent_combinations` (the table, `combinations.published`) of `GET /v1/workgroups/{wg}`, only
  while the feature `multi_agent` is on (the route asks).
- `set_default(...)`: `PUT /v1/workgroups/{wg}/agent-default` in the caller's transaction - an admin of the workgroup's
  organization who also writes in the workgroup (`org:admin` and `wg:write`, ADR-1027 section 4: the hub has no
  workgroup admin of its own; the inherited read of an admin does not suffice), never on an archived workgroup
  (`403 forbidden`), an allowed combination (`400 request_invalid` with the pointers of `combinations.pointers`) with
  an explicit access kind, a model of it (`combinations.model_allowed`, pointer `/model_id`), and none whose use waits
  for the owner (`combinations.refuse_open`, `409 combination_unavailable`). The audit row `workgroup.agent_default`
  names the new values; the same values again change nothing (`unchanged`). A new default changes no existing task:
  each keeps the combination it was created with.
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
from agent_hub.orgs.logs import platform_state
from agent_hub.subscriptions.shared import FIRST_PROGRAM, released_in, serving

Connection = psycopg.Connection[Any]
STORED = (
    "SELECT agent_program, provider_family, access_kind, model_id, set_by, set_at FROM hub.wg_agent_default"
    " WHERE wg_id = %s"
)
CREATOR = (
    "SELECT COALESCE((SELECT u.model_access FROM hub.user_settings u WHERE u.user_id = %(user)s), 'auto'),"
    " EXISTS (SELECT 1 FROM hub.subscription_own_use o WHERE o.owner_id = %(user)s"
    " AND o.kind = 'claude_subscription'),"
    " EXISTS (SELECT 1 FROM hub.credential c WHERE c.owner_id = %(user)s AND c.kind = 'anthropic_api_key'"
    " AND c.is_primary),"
    " EXISTS (SELECT 1 FROM hub.dfx_key k WHERE k.org_id = %(org)s AND k.revoked_at IS NULL)"
)
"""The facts of the creator's current access (module docstring): the preference, a subscription for the creator's own
sessions, an own API key record, and a live DFX key of the organization."""


def of(connection: Connection, wg: UUID) -> tuple[Combination | None, str | None]:
    """The workgroup's admin-set combination and model; `(None, None)` for the migrated default - the first agent
    program with the creator's current access (module docstring)."""
    row = connection.execute(STORED, (wg,)).fetchone()
    if row is None:
        return None, None
    found = combinations.find(row[0], row[1], row[2])
    assert found is not None  # the table's check admits only allowed combinations
    return found, row[3]


def _pooled(connection: Connection, org: UUID, user: UUID, root_key: bytes, *, admin_on: bool) -> bool:
    """The organization's subscriptions serve its sessions now: the one rule releases one for it, or the verified
    platform log grants it the operator's (ADR-818 section 3, the candidates of `agent_hub.models.access`) - for an
    admin's private organization also through the organizations its owner `user` is an active admin of (ADR-1907,
    `shared.serving`), as the decision places its sessions; `admin_on`: the switch `admin_private_accesses` of the
    caller's configuration."""
    platform = platform_state(connection, root_key)
    served = serving(connection, org, user, on=admin_on)
    if platform is not None and any(platform.operator_subscribed(found) for found in served):
        return True
    # the read holds the volume bound itself for an admin's private organization (ADR-1907 section 7a)
    private = str(org) if len(served) > 1 else None
    return bool(released_in(connection, served, platform, kinds=FIRST_PROGRAM, private=private))


def _kind(connection: Connection, user: UUID, org: UUID, root_key: bytes, *, admin_on: bool) -> str:
    """The access kind the walk of the creator's preference starts on now (module docstring)."""
    row = connection.execute(CREATOR, {"user": user, "org": org}).fetchone()
    assert row is not None  # a query without FROM answers one row
    preference, own_subscription, own_key, dfx_key = row
    if preference != "auto":
        return str(preference)
    if own_subscription:
        return combinations.SUBSCRIPTION
    if own_key:
        return combinations.API_KEY
    if not _pooled(connection, org, user, root_key, admin_on=admin_on) and dfx_key:
        return combinations.PLATFORM
    return combinations.SUBSCRIPTION


def current_access(
    connection: Connection, user: UUID, org: UUID, root_key: bytes, *, admin_on: bool = False
) -> Combination:
    """The first agent program with the creator's current access (module docstring); `admin_on`: the switch
    `admin_private_accesses` of the caller's configuration (ADR-1907)."""
    kind = _kind(connection, user, org, root_key, admin_on=admin_on)
    family = combinations.OPENROUTER if kind == combinations.PLATFORM else combinations.CLAUDE
    found = combinations.find(combinations.CLAUDE_CODE, family, kind)
    assert found is not None  # each kind of the first program is a row of the table
    return found


def for_creator(connection: Connection, wg: UUID, user: UUID, root_key: bytes) -> tuple[Combination, str | None]:
    """The combination and model a new task of `user` in `wg` takes without a choice of its own (module docstring)."""
    combination, model = of(connection, wg)
    if combination is not None:
        return combination, model
    org = rights.wg_org(connection, wg)
    assert org is not None  # the caller checked the creator's write in the workgroup
    return current_access(connection, user, org, root_key), None


def within(
    connection: Connection,
    wg: UUID,
    user: UUID,
    root_key: bytes,
    programs: frozenset[str] | None,
    *,
    admin_on: bool = False,
) -> tuple[Combination, str | None]:
    """The combination and model of a new task that runs only `programs` (None: every program, `for_creator`): an
    admin-set default of one of them as it is, else the creator's current access with the first program's default
    model (module docstring) - a captured task and an analysis run the first and the second program
    (`combinations.FULL_PROGRAMS`), a window of the agent tool only the first (`pinning.WINDOW_PROGRAMS`)."""
    combination, model = of(connection, wg)
    if combination is not None and (programs is None or combination.program in programs):
        return combination, model
    org = rights.wg_org(connection, wg)
    assert org is not None  # the caller checked the creator's write in the workgroup
    return current_access(connection, user, org, root_key, admin_on=admin_on), None


MIGRATED = {
    "agent_program": combinations.CLAUDE_CODE,
    "provider_family": None,
    "access_kind": None,
    "model_id": None,
}
"""`agent_default` of the migrated default without `set_by` and `set_at` (module docstring)."""


def view(connection: Connection, wg: UUID) -> dict[str, Any]:
    """`agent_default` and `agent_combinations` of `GET /v1/workgroups/{wg}` (module docstring)."""
    row = connection.execute(STORED, (wg,)).fetchone()
    combination, model = of(connection, wg)
    found = dict(MIGRATED) if combination is None else combination.as_json(model)
    set_by = None if row is None else str(row[4])  # only an admin writes a row (`set_default`)
    set_at = None if row is None else format_time(row[5])
    return {
        "agent_default": {**found, "set_by": set_by, "set_at": set_at},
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
    combinations.refuse_open(combination)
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
