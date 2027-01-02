"""Routes of the orchestrators of a user (`user`): who runs the passes, who leads what, which tasks are watched.

- `GET /v1/me/orchestration`: the live claim, the live leads and the watched tasks, with the caller's own holder; with
  `repo` and `number` the lead that decides for this pull request (`gate.lead_of_pull`). `full_access` says whether
  the agent that asks has full access: no lead holds back its writes (`gate`, ADR-5431), so its tool holds back none.
- `POST /v1/me/orchestration/claim`: `take`, `renew`, `handover` or `release` the claim on the passes.
- `POST /v1/me/orchestration/leads`: `set`, `handover` or `end` the lead of a task or a pull request. `force` is the
  user's word against another orchestrator's lead, and is audited as such.
- `POST /v1/me/orchestration/watched`: `add` or `remove` a watched task.
- `GET /v1/me/orchestration/passes`: where the passes of the user's hosted orchestrator stand (`passes.view`).
- `POST /v1/me/orchestration/passes`: `pause` or `resume` them; `409 conflict` (reason `no_orchestrator`) without one.

A write on a claim, a lead, a watched task or the passes takes the global audit lock before its row, as the sweep of the
passes and the writer of the events do.

They serve every local agent of the user and the hosted orchestrator alike, each for its own user; a person in the web
reads them and may end or hand over a lead with `force`. The agent of an ordinary session is refused every one of them
(`modes.choice.session_agent`): it works on its task and leads nothing. A claim and a lead need a holder, so a caller
without a name is refused `lead_name_missing`.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal, cast
from uuid import UUID

import psycopg
from fastapi import Query, Request
from pydantic import Field, StringConstraints, model_validator

from agent_hub.agents.fullaccess import has_full
from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK, AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.auth.fields import Strict, Uuid7
from agent_hub.auth.keys import Principal
from agent_hub.automerge.models import Repo, Time
from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.modes.choice import session_agent
from agent_hub.monitorops.messages import has_orchestrator
from agent_hub.orchestration import passes, store
from agent_hub.orchestration.gate import NUMBER_MAX, REPO_RE, lead_of_pull
from agent_hub.orchestration.holder import HOSTED, HOSTED_NAME, Holder, holder_of
from agent_hub.orchestration.store import Target
from agent_hub.orgs import rights
from agent_hub.pulls.routes import NUMBER_RE

router = HubRouter()
PATH = "/v1/me/orchestration"
CLAIM_AUDIT, LEAD_AUDIT, WATCH_AUDIT = "orchestration.claim", "orchestration.lead", "orchestration.watch"
CLAIM_SECONDS = 2700
"""How long a claim holds without a renewal: longer than the longest time between two passes, so a holder that works
keeps it, and short enough that another orchestrator soon takes over from one that is gone."""
CLAIM_SECONDS_MIN, CLAIM_SECONDS_MAX = 300, 7200
LEAD_MAX = timedelta(days=14)
"""The latest end of a lead: a forgotten one ends by itself; its holder may set a later end again at any time."""


class HolderName(Strict):
    """An orchestrator a claim or a lead is handed to: a local agent and the name of its session, or `hosted` alone."""

    agent_id: Uuid7 | None = None
    name: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,31}$")]


class ClaimRequest(Strict):
    """Body of `POST /v1/me/orchestration/claim`."""

    action: Literal["take", "renew", "handover", "release"]
    seconds: Annotated[int, Field(ge=CLAIM_SECONDS_MIN, le=CLAIM_SECONDS_MAX)] = CLAIM_SECONDS
    to: HolderName | None = None

    @model_validator(mode="after")
    def _to(self) -> ClaimRequest:
        if (self.to is not None) != (self.action == "handover"):
            raise ValueError("`to` belongs to a handover")
        return self


class TargetModel(Strict):
    """A task, or a pull request by its repository and number."""

    task_id: Uuid7 | None = None
    repo: Repo | None = None
    number: Annotated[int, Field(ge=1, le=NUMBER_MAX)] | None = None

    @model_validator(mode="after")
    def _one(self) -> TargetModel:
        if (self.task_id is None) != (self.repo is not None) or (self.repo is None) != (self.number is None):
            raise ValueError("a task or a pull request")
        return self


class LeadRequest(Strict):
    """Body of `POST /v1/me/orchestration/leads`."""

    action: Literal["set", "handover", "end"]
    target: TargetModel
    until: Time | None = None
    to: HolderName | None = None
    force: bool = False

    @model_validator(mode="after")
    def _fields(self) -> LeadRequest:
        if (self.to is not None) != (self.action == "handover"):
            raise ValueError("`to` belongs to a handover")
        if self.until is None if self.action == "set" else self.action == "end" and self.until is not None:
            raise ValueError("a lead is set with its end")
        return self


class WatchRequest(Strict):
    """Body of `POST /v1/me/orchestration/watched`."""

    action: Literal["add", "remove"]
    task_id: Uuid7


class PassesRequest(Strict):
    """Body of `POST /v1/me/orchestration/passes`."""

    action: Literal["pause", "resume"]


def _admitted(connection: psycopg.Connection[Any], principal: Principal) -> UUID:
    """The user; an agent of an ordinary session is refused."""
    if session_agent(connection, principal):
        raise HubError("mode_needs_instruction")
    return cast(UUID, principal.principal_id)


def _receiver(connection: psycopg.Connection[Any], user: UUID, to: HolderName) -> Holder:
    """The orchestrator a handover names; `404 not_found` for an agent that is no active local agent of the user."""
    if to.name == HOSTED_NAME:
        if to.agent_id is not None:
            raise HubError("request_invalid", detail={"pointers": ["/to/agent_id"]})
        return HOSTED
    if to.agent_id is None:
        raise HubError("request_invalid", detail={"pointers": ["/to/agent_id"]})
    agent = UUID(to.agent_id)
    if not store.local_agent(connection, user, agent):
        raise HubError("not_found")
    return Holder(agent, to.name)


def _named(holder: Holder | None) -> Holder:
    if holder is None:
        raise HubError("conflict", detail={"reason": "lead_name_missing"})
    return holder


def _readable(connection: psycopg.Connection[Any], user: UUID, task: UUID) -> None:
    """`404 not_found` unless the user reads the task."""
    row = connection.execute("SELECT wg_id FROM hub.task WHERE id = %s", (task,)).fetchone()
    if row is None:
        raise HubError("not_found")
    rights.require(connection, user, rights.TASK_READ, wg_id=row[0])


def _audit(  # noqa: PLR0917 - the parts of one audit row
    connection: psycopg.Connection[Any],
    user: UUID,
    now: datetime,
    action: str,
    target: tuple[str, str],
    detail: dict[str, Any],
) -> None:
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=action,
            result="ok",
            target_kind=target[0],
            target_id=target[1],
            detail=detail,
        ),
    )


def _who(prefix: str, holder: Holder | None) -> dict[str, Any]:
    """A holder in an audit row: its name and its agent."""
    if holder is None:
        return {}
    return {prefix: holder.name, f"{prefix}_agent": None if holder.agent is None else str(holder.agent)}


def _read(context: HubContext, principal: Principal, holder: Holder | None, pull: Target | None) -> dict[str, Any]:
    now = context.clock()
    with context.pool.connection() as connection:
        user = _admitted(connection, principal)
        claim = store.claim(connection, user, now)
        if pull is None:
            leads, cut = store.leads(connection, user, now)
            tasks, tasks_cut = store.watched(connection, user)
        else:
            lead = lead_of_pull(connection, user, pull, now)
            leads, cut, tasks, tasks_cut = [] if lead is None else [lead], False, [], False
        agent = principal.attributes.get("agent_id") if principal.kind == "agent" else None
        full = isinstance(agent, UUID) and has_full(connection, agent, user)
    return {
        "caller": None if holder is None else holder.view(),
        "full_access": full,
        "claim": None if claim is None else claim.view(holder),
        "leads": [lead.view(holder) for lead in leads],
        "leads_cut": cut,
        "watched": tasks,
        "watched_cut": tasks_cut,
    }


def _asked(repo: str | None, number: str | None) -> Target | None:
    if repo is None and number is None:
        return None
    if repo is None or REPO_RE.fullmatch(repo) is None:
        raise HubError("request_invalid", detail={"pointers": ["/repo"]})
    if number is None or not NUMBER_RE.fullmatch(number) or not 0 < int(number) <= NUMBER_MAX:
        raise HubError("request_invalid", detail={"pointers": ["/number"]})
    return Target.pull(repo, int(number))


@router.get(PATH, auth="browser", right="user", read_resource="me.orchestration")
async def get_orchestration(
    context: Context,
    principal: CurrentPrincipal,
    request: Request,
    *,
    repo: Annotated[str | None, Query()] = None,
    number: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    holder = holder_of(principal, request.scope["headers"])
    return await asyncio.to_thread(_read, context, principal, holder, _asked(repo, number))


def _claim(context: HubContext, principal: Principal, caller: Holder | None, body: ClaimRequest) -> dict[str, Any]:
    now = context.clock()
    until = now + timedelta(seconds=body.seconds)
    with transaction(context.pool) as connection:
        user = _admitted(connection, principal)
        holder, to = _named(caller), None
        connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
        if body.action == "take":
            store.take_claim(connection, user, holder, until, now)
        elif body.action == "renew":
            store.renew_claim(connection, user, holder, until, now)
        elif body.to is not None:
            to = _receiver(connection, user, body.to)
            store.hand_claim(connection, user, holder, to, until, now)
        else:
            store.release_claim(connection, user, holder, now)
        detail = {"step": body.action, **_who("holder", holder), **_who("to", to)}
        if body.action != "release":
            detail["until"] = format_time(until)
        _audit(connection, user, now, CLAIM_AUDIT, ("user", str(user)), detail)
        claim = store.claim(connection, user, now)
    return {"claim": None if claim is None else claim.view(holder)}


@router.post(PATH + "/claim", auth="browser", right="user")
async def post_orchestration_claim(
    context: Context, principal: CurrentPrincipal, request: Request, body: ClaimRequest
) -> dict[str, Any]:
    holder = holder_of(principal, request.scope["headers"])
    return await asyncio.to_thread(_claim, context, principal, holder, body)


def _end(text: str | None, now: datetime) -> datetime | None:
    """The end a lead names: after now, at most `LEAD_MAX` ahead."""
    if text is None:
        return None
    refused = HubError("request_invalid", detail={"pointers": ["/until"]})
    try:
        until = parse_time(text)
    except CryptoError:  # a day the calendar does not have
        raise refused from None
    if not now < until <= now + LEAD_MAX:
        raise refused
    return until


def _lead(context: HubContext, principal: Principal, caller: Holder | None, body: LeadRequest) -> dict[str, Any]:
    now = context.clock()
    until, named = _end(body.until, now), body.target
    with transaction(context.pool) as connection:
        user, to = _admitted(connection, principal), None
        if named.task_id is None:
            target = Target.pull(cast(str, named.repo), cast(int, named.number))
        else:
            target = Target(task=UUID(named.task_id))
            if body.action != "end":
                _readable(connection, user, cast(UUID, target.task))
        # with the user's word a lead ends or changes hands without the caller being an orchestrator itself
        holder = caller if caller is None and body.force and body.action != "set" else _named(caller)
        # before the lead is read: the row of the audit names the lead this change really replaced
        connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
        if body.action == "set":
            before = store.set_lead(
                connection, user, target, _named(holder), cast(datetime, until), now, force=body.force
            )
        elif body.to is not None:
            to = _receiver(connection, user, body.to)
            before = store.hand_lead(connection, user, target, holder, to, until, now, force=body.force)
        else:
            before = store.end_lead(connection, user, target, holder, now, force=body.force)
        lead = store.leads_of(connection, user, [target], now).get(target.key)
        detail: dict[str, Any] = {"step": body.action, "forced": before is not None and before.holder != holder}
        detail |= {**_who("holder", holder), **_who("before", None if before is None else before.holder)}
        detail |= {**_who("to", to), **({} if lead is None else {"until": format_time(lead.until)})}
        kind = "pull" if target.task is None else "task"
        _audit(connection, user, now, LEAD_AUDIT, (kind, target.key), detail)
    return {"lead": None if lead is None else lead.view(caller)}


@router.post(PATH + "/leads", auth="browser", right="user")
async def post_orchestration_lead(
    context: Context, principal: CurrentPrincipal, request: Request, body: LeadRequest
) -> dict[str, Any]:
    holder = holder_of(principal, request.scope["headers"])
    return await asyncio.to_thread(_lead, context, principal, holder, body)


def _watch(context: HubContext, principal: Principal, caller: Holder | None, body: WatchRequest) -> dict[str, Any]:
    now, task = context.clock(), UUID(body.task_id)
    with transaction(context.pool) as connection:
        user = _admitted(connection, principal)
        if body.action == "add":
            _readable(connection, user, task)
        connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
        if body.action == "add":
            changed = store.watch(connection, user, task, now)
        else:
            changed = store.unwatch(connection, user, task, now)
        if changed:
            detail = {"step": body.action, **_who("holder", caller)}
            _audit(connection, user, now, WATCH_AUDIT, ("task", str(task)), detail)
        else:
            unchanged()
    return {"task_id": str(task), "watched": body.action == "add", "changed": changed}


@router.post(PATH + "/watched", auth="browser", right="user")
async def post_orchestration_watched(
    context: Context, principal: CurrentPrincipal, request: Request, body: WatchRequest
) -> dict[str, Any]:
    holder = holder_of(principal, request.scope["headers"])
    return await asyncio.to_thread(_watch, context, principal, holder, body)


def _passes(context: HubContext, principal: Principal) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return passes.view(connection, _admitted(connection, principal), context.clock())


@router.get(PATH + "/passes", auth="browser", right="user", read_resource="me.orchestration_passes")
async def get_orchestration_passes(context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    return await asyncio.to_thread(_passes, context, principal)


def _steer(context: HubContext, principal: Principal, body: PassesRequest) -> dict[str, Any]:
    now = context.clock()
    with transaction(context.pool) as connection:
        user = _admitted(connection, principal)
        if not has_orchestrator(connection, user):
            raise HubError("conflict", detail={"reason": "no_orchestrator"})
        connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
        if not (passes.pause if body.action == "pause" else passes.resume)(connection, user, now):
            unchanged()
        return passes.view(connection, user, now)


@router.post(PATH + "/passes", auth="browser", right="user")
async def post_orchestration_passes(
    context: Context, principal: CurrentPrincipal, body: PassesRequest
) -> dict[str, Any]:
    return await asyncio.to_thread(_steer, context, principal, body)
