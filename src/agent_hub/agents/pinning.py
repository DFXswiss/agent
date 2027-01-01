"""The combination a task is pinned to for its whole life (ADR-1027; the owner's decision 6 of 2026-12-12). One case
chooses it again: a task whose program the hub chose and that failed for want of an access before any session of it
worked (`agent_hub.sessions.rechoice`, amendment of 2026-12-29).

- **At creation** (`for_new_task`, `POST /v1/tasks` while the feature `multi_agent` is on): the request names the
  combination with `agent_program`, `provider_family` and `access_kind` - all three or none - and optionally
  `model_id`; without them the task takes its workgroup's default with its model (`agent_hub.agents.defaults
  .for_creator`: an admin-set default, else the creator's current access among those of the first and the second agent
  program, chosen now (`agent_hub.agents.choice`) and stored with `by_hub`, so that a subagent takes part in the same
  choice) - a `model_id` the request names replaces the default's model and decides the program chosen; where the
  default it got does not run that model, an admin-set default included, the model's family decides the program with
  the default's access kind, exactly as a request naming that combination would get it (`of_model`, for both programs
  alike); a model of the family `openrouter`, which has DFX access as its one access kind, decides the whole row, so
  the task is pinned to `claude-code`/`openrouter`/`platform` whatever the default's access kind is. A combination
  that is not allowed is `400 request_invalid` with the pointers of `combinations.pointers` (all
  three fields or none), a model no row of its family with that access kind runs the pointer `/model_id`; a
  combination whose use waits for the owner (`combinations.OPEN`) `409 combination_unavailable` with the reason
  `owner_decision_open`. Every session type runs the first and the second agent program
  (`combinations.FULL_PROGRAMS`): an ordinary task, a captured one, an analysis, a task handled by an orchestrator
  session, a window of the agent tool (`start`, KONZEPT E-56, ADR-544: both programs have a terminal) and
  the hosted orchestrator (ADR-320). All of them but an ordinary task do not run the third program: naming it is refused
  at `/agent_program` - for a window, which that program gives no terminal, `409 combination_unavailable` with the
  reason `terminal_window` -, and a workgroup default of the third program gives them the creator's current access
  (`defaults.within`). The hosted orchestrator runs on the subscriptions of an organization of
  its owner only (`agent_hub.models.access`), so another access kind it names is refused at `/access_kind`; without a
  named combination it takes its workgroup's default when that is a subscription of either program, else the program of
  the model it names, else the one with the freer subscription there, else the one of its owner's own access
  (`_hosted`); without any it gets the first program and is chosen again as well (`agent_hub.sessions.rechoice`). A
  session of a task pinned to the third program never becomes the main orchestrator (`agent_hub.agents.orchestrator`,
  reason `program`).
  `store` writes the row of `hub.task_combination` in the creating transaction; its trigger refuses every later
  change of program, family or kind but the one case above.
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
  (`combinations.model_allowed`), else `409 combination_fixed`; clearing the model is always allowed. This holds for
  a task of either program, also one whose sessions never ran a turn: no person's write changes the pin (the trigger
  `task_combination_fixed`), so a model of another program needs a new task (the refusal's `next` of the agent tool
  and the web's text say so).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents import combinations, defaults, programs
from agent_hub.agents.combinations import Combination
from agent_hub.config import ModelCatalog
from agent_hub.db import kept
from agent_hub.errors import HubError
from agent_hub.features import MULTI_AGENT, Switches
from agent_hub.orgs import rights

Connection = psycopg.Connection[Any]
PINNED = (
    "SELECT agent_program, provider_family, access_kind, by_hub, model_by_default FROM hub.task_combination"
    " WHERE task_id = %s"
)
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
TERMINAL_WINDOW = "terminal_window"
"""The reason of `409 combination_unavailable` for a window of the agent tool that names a program without a
terminal: the third one."""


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


def family_of(catalog: ModelCatalog, model: str) -> str | None:
    """The provider family of a model a request names: a further program's family by its table
    (`programs.FAMILY_MODELS`), `claude` for a model the catalog allows for a Claude access, `openrouter` for one it
    allows for DFX access only; None for any other."""
    further = next((family for family in programs.FAMILY_MODELS if programs.allows(family, model)), None)
    if further is not None:
        return further
    if any(model in catalog.allowed.get(kind, ()) for kind in (combinations.SUBSCRIPTION, combinations.API_KEY)):
        return combinations.CLAUDE
    return combinations.OPENROUTER if model in catalog.allowed.get(combinations.PLATFORM, ()) else None


def of_model(
    catalog: ModelCatalog,
    default: Combination,
    model: str | None,
    among: frozenset[str] | None,
    *,
    strict: bool = False,
) -> Combination:
    """The combination of a new task whose request names `model` and no combination, where the default it got
    (`default`: its workgroup's admin-set default, or the creator's current access) does not run that model: the row of
    the model's family with the default's access kind, as a request that names that combination gets it - the model
    decides the program for both programs alike (ADR-1027 section 5, amendment of 2026-12-28). A family that has one
    access kind only - `openrouter`, whose models run on DFX access alone - has no row of another kind to look for: its
    model decides the whole row, whatever access kind the default has, so a person with a subscription or an API key,
    and a workgroup whose admin set a default of another family, get a task pinned to DFX access by choosing such a
    model (amendment of 2026-12-31). `strict`: the caller keeps the default's access kind (the hosted orchestrator,
    which runs on subscriptions only), so that family is refused like any model without a row. `among`: the programs
    the task may run (None: every one). `400 request_invalid` at `/model_id` when the model has no such row, the task
    may not run its program, or the access kind does not run the model."""
    family = None if model is None else family_of(catalog, model)
    rows = [row for row in combinations.ALLOWED if row.family == family]
    found = next((row for row in rows if row.kind == default.kind), None)
    if found is None and len(rows) == 1 and not strict:
        # a family with one access kind (`openrouter`: DFX access): the model decides the whole row
        found = rows[0]
    if found is None or (among is not None and found.program not in among):
        raise HubError("request_invalid", detail={"pointers": ["/model_id"]})
    if not combinations.model_allowed(catalog, found, model):
        raise HubError("request_invalid", detail={"pointers": ["/model_id"]})
    return found


@dataclass(frozen=True)
class Creator:
    """Who creates a task and what resolves their current access (`defaults.within`)."""

    user: UUID
    root_key: bytes
    admin_on: bool = False
    """The switch `admin_private_accesses` of the request's configuration (ADR-1907, `defaults.within`)."""
    now: datetime | None = None
    """The hub's time of the request, by which the hub judges the accesses it chooses among (`agents.choice`)."""
    handling: str | None = None
    """How the task is handled, whose role model it gets (`choice.Asked.handling`); None: it gets none."""
    starts: bool = False
    """The task starts with its creation (`choice.Asked.starts`)."""


def for_new_task(
    connection: Connection,
    wg: UUID,
    requested: Requested,
    model_id: str | None,
    catalog: ModelCatalog,
    *,
    creator: Creator,
    orchestrator: bool = False,
    limited: bool = False,
    window: bool = False,
) -> tuple[Combination | None, str | None]:
    """The combination and model of a new task while the feature is on (module docstring). `limited`: a captured task,
    an analysis or a task handled by an orchestrator session, `window`: a window of the agent tool, `orchestrator`: the
    hosted orchestrator - each runs the first and the second program (`combinations.FULL_PROGRAMS`). The third one it
    names, and an unknown one, is `400 request_invalid` at `/agent_program`, the third one named by a window `409
    combination_unavailable` with the reason `terminal_window`. The hosted orchestrator takes only the access kind
    `subscription` (`400 request_invalid` at `/access_kind`) and is pinned as `_hosted` says. A workgroup default of a
    program such a task does not run does not apply to it (`defaults.within`). A combination whose use waits for the
    owner is `409 combination_unavailable` (`combinations.refuse_open`)."""
    if orchestrator and not requested.names_combination:
        return _hosted(connection, wg, model_id, catalog, creator)
    programs = combinations.FULL_PROGRAMS if window or limited or orchestrator else None
    if requested.names_combination:
        program = requested.values.get("agent_program")
        if programs is not None and program not in programs:
            if window and program in combinations.PROGRAMS:
                raise combinations.unavailable(TERMINAL_WINDOW)
            raise HubError("request_invalid", detail={"pointers": ["/agent_program"]})
        # a field the request leaves out is no known value: `checked` names it among the pointers
        combination, chosen = defaults.checked(catalog, {**requested.values, "model_id": model_id})
        defaulted = False
        if orchestrator and combination.kind != combinations.SUBSCRIPTION:
            raise HubError("request_invalid", detail={"pointers": ["/access_kind"]})
    else:
        combination, model = defaults.within(
            connection,
            wg,
            creator.user,
            creator.root_key,
            programs,
            admin_on=creator.admin_on,
            now=creator.now,
            model=model_id,
            window=window,
            handling=creator.handling,
            starts=creator.starts,
        )
        model = _running(catalog, combination, model)
        chosen = model if model_id is None else model_id
        defaulted = model_id is None and model is not None
        if not combinations.model_allowed(catalog, combination, chosen):
            combination = of_model(catalog, combination, chosen, programs)
    combinations.refuse_open(combination)
    return replace(combination, defaulted=defaulted), chosen


def _running(catalog: ModelCatalog, combination: Combination, model: str | None) -> str | None:
    """The model of a stored workgroup default, none once its provider retired it for the combination
    (`agent_hub.agents.retirement`, `programs.FamilyModel.runs`): a new task then takes the default of its program
    instead of being refused. A model the catalog lost for another reason stays and is refused as before."""
    if model is None or combinations.model_allowed(catalog, combination, model):
        return model
    return None if (programs.known(model) if combination.further else catalog.retired(model)) else model


FIRST = Combination(combinations.CLAUDE_CODE, combinations.CLAUDE, combinations.SUBSCRIPTION)
SECOND = Combination(combinations.CODEX, combinations.OPENAI, combinations.SUBSCRIPTION)
"""The first and the second agent program on a subscription."""


def _hosted(
    connection: Connection, wg: UUID, model_id: str | None, catalog: ModelCatalog, creator: Creator
) -> tuple[Combination | None, str | None]:
    """The combination and model of a hosted orchestrator whose request names no combination: the admin-set default of
    its workgroup when that is a subscription of the first or the second program; else the program of the model the
    request names; else the one with the freer subscription, or the one of its owner's own access while no organization
    has a subscription (`agent_hub.agents.hosted_choice`). The second program is pinned, chosen by the hub with
    `by_hub`; the first one, chosen like this, needs no pin: an unpinned hosted orchestrator walks its subscriptions.
    Only while it waits for a login of the second program, because an organization has a logged-out subscription of it,
    is the first one pinned as well (`Combination.gated`): without the pin its walk would take an own API key or DFX
    access.
    Either choice stays open while the orchestrator found no access and never worked (`agent_hub.sessions.rechoice`). A
    model outside the pinned combination is `400 request_invalid` at `/model_id`, as for every task."""
    from agent_hub.agents import choice, hosted_choice  # noqa: PLC0415 - their rules import this module

    combination, model = defaults.of(connection, wg)
    if combination in (FIRST, SECOND) and model_id is not None:
        # a model of the other program decides it here as for every new task (`of_model`)
        combination = (
            combination
            if combinations.model_allowed(catalog, combination, model_id)
            else of_model(catalog, combination, model_id, combinations.FULL_PROGRAMS, strict=True)
        )
    if combination not in (FIRST, SECOND):
        if model_id is not None:
            combination = SECOND if programs.allows(combinations.OPENAI, model_id) else None
        else:
            org = rights.wg_org(connection, wg)
            assert org is not None  # the caller checked the creator's write in the workgroup
            asked = choice.Asked(
                creator.user,
                org,
                wg,
                creator.root_key,
                datetime.now(UTC) if creator.now is None else creator.now,
                admin_on=creator.admin_on,
                starts=creator.starts,
            )
            found = hosted_choice.combination(connection, asked)
            combination = found if found.further or found.gated else None
        model = None
    if combination is None:
        return None, model_id
    model = _running(catalog, combination, model)
    chosen = model if model_id is None else model_id
    if not combinations.model_allowed(catalog, combination, chosen):
        raise HubError("request_invalid", detail={"pointers": ["/model_id"]})
    return replace(combination, defaulted=model_id is None and model is not None), chosen


def store(connection: Connection, task_id: UUID, combination: Combination, now: datetime) -> None:
    """Write the row of a new task's combination (in the transaction that creates the task)."""
    connection.execute(
        "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at, by_hub,"
        " access_key, model_by_default) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (
            task_id,
            combination.program,
            combination.family,
            combination.kind,
            now,
            combination.by_hub,
            combination.access,
            combination.defaulted,
        ),
    )


def of_task(connection: Connection, task_id: UUID | str) -> Combination | None:
    """The combination a task is pinned to, None for a task that is not pinned (module docstring); read once in the
    registration of a `subagent.request` (`kept.once_registered`)."""
    row = kept.once_registered(
        connection, (PINNED, str(task_id)), lambda: connection.execute(PINNED, (task_id,)).fetchone()
    )
    found = None if row is None else combinations.find(row[0], row[1], row[2])
    return None if row is None or found is None else replace(found, by_hub=bool(row[3]), defaulted=row[4])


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
