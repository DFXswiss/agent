"""The combination a task is pinned to for its whole life (ADR-1027; the owner's decision 6 of 2026-12-12).

- **At creation** (`for_new_task`, `POST /v1/tasks` while the feature `multi_agent` is on): the request names the
  combination with `agent_program`, `provider_family` and `access_kind` - all three or none - and optionally
  `model_id`; without them the task takes its workgroup's default with its model (`agent_hub.agents.defaults
  .for_creator`: an admin-set default, else the first agent program with the creator's current access, resolved now
  and stored) - a `model_id` the request names replaces the default's model. A combination that is not allowed is
  `400 request_invalid` with the pointers of `combinations.pointers` (all three fields or none), a model outside it
  the pointer `/model_id`; a combination whose use waits for the owner (`combinations.OPEN`) `409
  combination_unavailable` with the reason `owner_decision_open`. The hosted orchestrator (ADR-320) is never pinned:
  it runs on the subscriptions of an organization of its owner only (`agent_hub.models.access.pooled`), so a request
  that names a combination for it is refused at `/agent_program`. A captured task, an analysis and a window of the
  agent tool (`start`, KONZEPT E-56, ADR-544: the person types into the first program's terminal) run only the first
  agent program for now (ADR-1027 section 13; the orchestrator's second MCP server is wired for it only): another
  program they name is refused at `/agent_program`, and a workgroup default of another program gives them the first
  program with the creator's current access (`defaults.first_program`). A session of a task pinned to another program
  never becomes the main orchestrator (`agent_hub.agents.orchestrator`, reason `program`).
  `store` writes the row of `hub.task_combination` in the creating transaction; its trigger refuses every later
  change of program, family or kind.
- **While the feature is off** the fields are refused (`refused_fields`: `409 combination_unavailable` with the reason
  `feature_off` for another program than the first one, ADR-1027 section 8; else `400 request_invalid` at each named
  field), no row is written and the answer of such a task names no combination (`combination` is left out for a task
  without a row; `agent_default` of a workgroup answer too): everything runs as before. A task without a row -
  created before the migration or while the feature was off - is no pinned task: it runs on the first agent program
  with its owner's access settings, as it always did (`of_task` None).
- **What a pin means** (`effective`): every session of a pinned task - its first start, a resume, a restart, a
  re-placement, the successor after a device failure, a recovery attempt, a subagent here or on another device, the
  next main session - runs exactly the pinned program on the pinned family with the pinned access kind
  (`agent_hub.models.access` reads it with the session's facts, `agent_hub.scheduler.load` places by it); the owner's
  fallback settings and the task's consent never move it. While the feature is off a task pinned to the first agent
  program runs as before, and one pinned to another program fails `combination_unavailable` (`feature_off`).
- **The model** (`check_model`, `PUT /v1/tasks/{task}/model`): only a model of the pinned combination
  (`combinations.model_allowed`), else `409 combination_fixed`; clearing the model is always allowed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents import combinations, defaults
from agent_hub.agents.combinations import Combination
from agent_hub.config import ModelCatalog
from agent_hub.errors import HubError
from agent_hub.features import MULTI_AGENT, Switches

Connection = psycopg.Connection[Any]
PINNED = "SELECT agent_program, provider_family, access_kind FROM hub.task_combination WHERE task_id = %s"
COMBINATION_SQL = (
    "(SELECT jsonb_build_object('agent_program', c.agent_program, 'provider_family', c.provider_family,"
    " 'access_kind', c.access_kind, 'model_id', t.model_id) FROM hub.task_combination c WHERE c.task_id = t.id)"
)
"""SQL over a task `t`: `combination` of its answer, null for a task that is not pinned (`agent_hub.sessions.rows`)."""


@dataclass(frozen=True)
class Requested:
    """The combination fields a `POST /v1/tasks` named (`given` the names it named; a value may be any JSON)."""

    values: dict[str, Any]
    given: frozenset[str]

    @property
    def names_combination(self) -> bool:
        """The request names at least one of the three combination fields."""
        return any(name in self.given for name in combinations.FIELDS)


NONE = Requested({}, frozenset())


def refused_fields(requested: Requested, switches: Switches) -> None:
    """While the feature is off, a request that names a combination field is refused (module docstring): one that
    names another agent program than the first one `409 combination_unavailable` with the reason `feature_off`
    (ADR-1027 section 8: never silently changed to the first program), every other `400 request_invalid` with a
    pointer at each named field; `model_id` stays the field it always was."""
    if switches.enabled(MULTI_AGENT):
        return
    named = [f"/{name}" for name in combinations.FIELDS if name in requested.given]
    if not named:
        return
    program = requested.values.get("agent_program")
    if program in combinations.PROGRAMS and program != combinations.CLAUDE_CODE:
        raise combinations.unavailable(combinations.FEATURE_OFF)
    raise HubError("request_invalid", detail={"pointers": named})


@dataclass(frozen=True)
class Creator:
    """Who creates a task and what resolves their current access (`defaults.current_access`)."""

    user: UUID
    root_key: bytes


def for_new_task(
    connection: Connection,
    wg: UUID,
    requested: Requested,
    model_id: str | None,
    catalog: ModelCatalog,
    *,
    creator: Creator,
    orchestrator: bool = False,
    first_only: bool = False,
) -> tuple[Combination | None, str | None]:
    """The combination and model of a new task while the feature is on (module docstring): `(None, model_id)` for the
    hosted orchestrator, which is never pinned. `first_only`: a task that runs only the first agent program for now
    (ADR-1027 section 13: a captured task, an analysis, a window of the agent tool) - another program it names is
    `400 request_invalid` at `/agent_program`, and a workgroup default of another program does not apply to it
    (`defaults.first_program`). A combination whose use waits for the owner is `409 combination_unavailable`
    (`combinations.refuse_open`)."""
    if orchestrator:
        if requested.names_combination:
            raise HubError("request_invalid", detail={"pointers": ["/agent_program"]})
        return None, model_id
    if requested.names_combination:
        if first_only and requested.values.get("agent_program") != combinations.CLAUDE_CODE:
            raise HubError("request_invalid", detail={"pointers": ["/agent_program"]})
        # a field the request leaves out is no known value: `checked` names it among the pointers
        combination, chosen = defaults.checked(catalog, {**requested.values, "model_id": model_id})
    else:
        pick = defaults.first_program if first_only else defaults.for_creator
        combination, model = pick(connection, wg, creator.user, creator.root_key)
        chosen = model if model_id is None else model_id
        if not combinations.model_allowed(catalog, combination, chosen):
            raise HubError("request_invalid", detail={"pointers": ["/model_id"]})
    combinations.refuse_open(combination)
    return combination, chosen


def store(connection: Connection, task_id: UUID, combination: Combination, now: datetime) -> None:
    """Write the row of a new task's combination (in the transaction that creates the task)."""
    connection.execute(
        "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
        " VALUES (%s, %s, %s, %s, %s)",
        (task_id, combination.program, combination.family, combination.kind, now),
    )


def of_task(connection: Connection, task_id: UUID | str) -> Combination | None:
    """The combination a task is pinned to, None for a task that is not pinned (module docstring)."""
    row = connection.execute(PINNED, (task_id,)).fetchone()
    return None if row is None else combinations.find(row[0], row[1], row[2])


@dataclass(frozen=True)
class Effective:
    """What a pin means for a session now (`effective`): the combination its sessions run, or - while the feature is
    off for a task pinned to another program than the first one - the detail its sessions fail with."""

    combination: Combination | None = None
    unavailable: str | None = None


def effective(pinned: Combination | None, switches: Switches) -> Effective:
    """The pin as it holds now (module docstring): none without a pin; while the feature is off none for the first
    agent program (everything as before) and `feature_off` for any other; else the combination."""
    if pinned is None:
        return Effective()
    if not switches.enabled(MULTI_AGENT):
        if pinned.program == combinations.CLAUDE_CODE:
            return Effective()
        return Effective(unavailable=combinations.FEATURE_OFF)
    return Effective(combination=pinned)


def check_model(connection: Connection, task_id: UUID, catalog: ModelCatalog, model_id: str | None) -> None:
    """`PUT /v1/tasks/{task}/model` on a pinned task: only a model of its combination (`409 combination_fixed` with the
    pointer `/model_id`); a task that is not pinned and clearing the model always pass."""
    pinned = of_task(connection, task_id)
    if pinned is None:
        # a model of a further program's family only for a task pinned to it (`agent_hub.models.allowed.check_task`)
        if model_id is not None and not catalog.offered(model_id):
            raise HubError("params_invalid", detail={"pointers": ["/model_id"]})
        return
    if not combinations.model_allowed(catalog, pinned, model_id):
        raise HubError("combination_fixed", detail={"pointers": ["/model_id"]})
