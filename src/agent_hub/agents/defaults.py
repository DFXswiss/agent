"""The default combination of a workgroup (ADR-1027; the owner's decision 7 of 2026-12-12).

Each workgroup has a default combination of agent program, provider family, access kind and model
(`agent_hub.agents.combinations`) that a new task takes at its creation and keeps (`agent_hub.agents.pinning`).

- `of(connection, wg)`: the stored default (`hub.wg_agent_default`, set by an admin), else None - the **migrated
  default**: **the creator's current access**, of the first or of the second agent program as the hub chooses for each
  task (ADR-1027 section 5). The migration `20261212110500_agent_combinations` writes no row, so every workgroup that
  has no admin-set default has this one.
- **The creator's current access** is resolved at the task's creation over the accesses of both programs by the rules
  of ADR-818 (`agent_hub.agents.choice.decide`): the access preference of the creator, their crossing rules and the one
  ranking of the subscriptions. The task stores the program, the family and the kind and keeps them (the owner's
  decision 6 holds per task); a DFX access user's task is `claude-code`/`openrouter`/`platform`.
- `for_creator(...)`: the combination and model a new task of the creator takes (`of`, else the creator's current
  access); `within(..., programs)` the same for a task that runs only some programs (ADR-1027 section 13 and the
  owner's decision of 2026-12-14: a captured task, an analysis and a window of the agent tool the first and the
  second program): an admin-set default of one of them as it is, else the creator's current access chosen
  among them. A model the request names decides the program by its family (`choice.programs_for`).
- `view(connection, wg)`: `agent_default` (the combination with `model_id`, `set_by` and `set_at`; for the migrated
  default `agent_program` `auto` - the hub chooses it for each task -, `provider_family` and `access_kind` null - "the
  creator's current access" - and `model_id`, `set_by` and `set_at` null), `agent_combinations` (the table,
  `combinations.published`) and `agent_program_choice` (true: this hub chooses the program of a task that names no
  combination among the first and the second one, and a model of either decides it) of `GET /v1/workgroups/{wg}`, only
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

from datetime import UTC, datetime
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
from agent_hub.log.platform import PlatformState
from agent_hub.orgs import rights
from agent_hub.orgs.logs import platform_state
from agent_hub.subscriptions.shared import released_in, serving, startable, taking_further, walk_kinds

Connection = psycopg.Connection[Any]
STORED = (
    "SELECT agent_program, provider_family, access_kind, model_id, set_by, set_at FROM hub.wg_agent_default"
    " WHERE wg_id = %s"
)
AUTO = "auto"
"""`agent_program` of the migrated default: the hub chooses the program for each task (module docstring)."""


def of(connection: Connection, wg: UUID) -> tuple[Combination | None, str | None]:
    """The workgroup's admin-set combination and model; `(None, None)` for the migrated default - the creator's
    current access (module docstring)."""
    row = connection.execute(STORED, (wg,)).fetchone()
    if row is None:
        return None, None
    found = combinations.find(row[0], row[1], row[2])
    assert found is not None  # the table's check admits only allowed combinations
    return found, row[3]


def _pooled(
    connection: Connection, org: UUID, user: UUID, root_key: bytes, *, admin_on: bool, wg: UUID | None = None
) -> bool:
    """The organization's subscriptions serve its sessions now: the one rule releases one for it whose record holds a
    login (`agent_hub.credentials.records.with_login`) and the hub's verdict verifies, as the access decision asks
    (`agent_hub.subscriptions.verdict.of_records`), the operator's pool included while the verified platform log grants
    it (ADR-818 section 3, the candidates of `agent_hub.models.access`) and a platform device, with `wg` one of that
    workgroup, is there to run the session (`shared.startable`). A platform device judges the record with the platform
    state and every other one without it, so it counts only with a device of the kind it verifies for, as
    `verdict.where` tells them apart, and without any device by name. For an admin's private organization the
    subscriptions count also through the organizations its owner `user` is an active admin of (ADR-1907,
    `shared.serving`), as the decision places its sessions; `admin_on`: the switch `admin_private_accesses` of the
    caller's configuration."""
    from agent_hub.credentials import records  # noqa: PLC0415 - its imports reach this module
    from agent_hub.subscriptions import verdict  # noqa: PLC0415 - the records it reads import this module

    platform = platform_state(connection, root_key)
    served = serving(connection, org, user, on=admin_on)
    # the read holds the volume bound itself for an admin's private organization (ADR-1907 section 7a)
    private = str(org) if len(served) > 1 else None

    def serves(state: PlatformState | None, there: bool | None) -> bool:
        releases = released_in(connection, served, state, kinds=walk_kinds(), private=private)
        given = [(item.id, item.owner) for item in startable(connection, org, releases, wg=wg, platform=there)]
        held = records.with_login(connection, [record for record, _owner in given])
        given = [(record, owner) for record, owner in given if record in held]
        return bool(given) and verdict.VERIFIED in verdict.of_records(connection, given, state).values()

    if platform is None:
        return serves(None, None)
    if serves(platform, True) or serves(None, False):
        return True
    return not taking_further(connection, [org], None, wg=wg) and serves(None, None)


def for_creator(connection: Connection, wg: UUID, user: UUID, root_key: bytes) -> tuple[Combination, str | None]:
    """The combination and model a new task of `user` in `wg` takes without a choice of its own (module docstring)."""
    return within(connection, wg, user, root_key, None)


def within(
    connection: Connection,
    wg: UUID,
    user: UUID,
    root_key: bytes,
    programs: frozenset[str] | None,
    *,
    admin_on: bool = False,
    now: datetime | None = None,
    model: str | None = None,
    window: bool = False,
    handling: str | None = None,
    starts: bool = False,
) -> tuple[Combination, str | None]:
    """The combination and model of a new task that runs only `programs` (None: every program, `for_creator`): an
    admin-set default of one of them as it is, else the creator's current access (`agent_hub.agents.choice`) with the
    program's default model (module docstring) - a captured task, an analysis, a window of the agent tool and a task
    handled by an orchestrator session run the first and the second program (`combinations.FULL_PROGRAMS`). `model`: the
    model the request names, which decides the program; `now`: the hub's time of the request; `window`: the task is a
    window, which the second program runs only on a device with its terminal (`choice.Asked.window`); `admin_on`: the
    switch `admin_private_accesses` of the caller's configuration (ADR-1907); `handling` and `starts`: whose role model
    the task gets and whether it starts now (`choice.Asked`)."""
    from agent_hub.agents import choice  # noqa: PLC0415 - the choice reads the access decision, which imports this one

    combination, stored = of(connection, wg)
    if combination is not None and (programs is None or combination.program in programs):
        return combination, stored
    org = rights.wg_org(connection, wg)
    assert org is not None  # the caller checked the creator's write in the workgroup
    asked = choice.Asked(
        user,
        org,
        wg,
        root_key,
        now or datetime.now(UTC),
        admin_on=admin_on,
        window=window,
        handling=handling,
        starts=starts,
    )
    return choice.decide(connection, asked, choice.programs_for(model, programs)), None


MIGRATED = {
    "agent_program": AUTO,
    "provider_family": None,
    "access_kind": None,
    "model_id": None,
}
"""`agent_default` of the migrated default without `set_by` and `set_at` (module docstring)."""


def view(connection: Connection, wg: UUID) -> dict[str, Any]:
    """`agent_default`, `agent_combinations` and `agent_program_choice` of `GET /v1/workgroups/{wg}` (module
    docstring)."""
    row = connection.execute(STORED, (wg,)).fetchone()
    combination, model = of(connection, wg)
    found = dict(MIGRATED) if combination is None else combination.as_json(model)
    set_by = None if row is None else str(row[4])  # only an admin writes a row (`set_default`)
    set_at = None if row is None else format_time(row[5])
    return {
        "agent_default": {**found, "set_by": set_by, "set_at": set_at},
        "agent_combinations": combinations.published(),
        "agent_program_choice": True,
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
    `{agent_default, agent_combinations, agent_program_choice}`. The caller checked the values (`checked`)."""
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
