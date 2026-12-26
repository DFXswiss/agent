"""Routes of the measuring runs (ADR-2852; 03-api.md section 4.22). No feature switch: a repository can be measured once
`repositories.json` names it (`agent_hub.measuring.repositories`).

| Route | Right |
|---|---|
| `GET /v1/orgs/{org}/measuring-runs?before` | `org:member`: read resource `org.measuring_runs` |
| `POST /v1/orgs/{org}/measuring-runs` | `org:admin`: audit `measuring_run.start` per run that began |
| `POST /v1/orgs/{org}/measuring-runs/{id}/stop` | `org:admin`: audit `measuring_run.stop` |

A start only writes the run; the job `measuring.plan` plans its VMs. A repository that is not measured or not listed by
the organization, an unknown run and one that ended already are `404 not_found`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictStr

from agent_hub.audit import recorder
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.measuring import plan, read, store
from agent_hub.orgs import rights
from agent_hub.pulls.routes import ALIAS_RE, REPO_RE
from agent_hub.workgroups.routes import path_id

router = HubRouter()


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class StartRequest(Closed):
    repo: Annotated[StrictStr, Field(pattern=f"^(?:{REPO_RE.pattern}|{ALIAS_RE.pattern})$")] | None
    """`owner/name` (in any case) or the alias; null for every measured repository."""


class EmptyRequest(Closed):
    pass


async def _run[T](context: HubContext, work: Callable[[Any], T]) -> T:
    def run() -> T:
        with transaction(context.pool) as connection:
            return work(connection)

    return await asyncio.to_thread(run)


def _audit(connection: Any, *, user: UUID, action: str, org: UUID, run: UUID, now: datetime) -> None:
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=action,
            result="ok",
            org_id=org,
            target_kind="measuring_run",
            target_id=str(run),
            detail={},
        ),
    )


@router.get("/v1/orgs/{org}/measuring-runs", auth="browser", right="org:member", read_resource="org.measuring_runs")
async def get_runs(
    context: Context, principal: CurrentPrincipal, org: str, *, before: str | None = None
) -> dict[str, Any]:
    user, org_id = cast(UUID, principal.principal_id), path_id(org)
    try:
        cursor = None if before is None else path_id(before)
    except HubError:
        raise HubError("request_invalid", detail={"pointers": ["/before"]}) from None

    def work(connection: Any) -> dict[str, Any]:
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org_id)
        runs, following = read.runs(connection, org_id, cursor)
        measured = [repo.named for repo in plan.repositories(connection, org_id)]
        return {"runs": runs, "next_before": following, "repositories": measured}

    return await _run(context, work)


@router.post("/v1/orgs/{org}/measuring-runs", auth="browser", right="org:admin")
async def start_run(body: StartRequest, context: Context, principal: CurrentPrincipal, org: str) -> dict[str, Any]:
    user, org_id, now = cast(UUID, principal.principal_id), path_id(org), context.clock()

    def work(connection: Any) -> dict[str, Any]:
        rights.require(connection, user, rights.ORG_ADMIN, org_id=org_id, write=True)
        outcomes = plan.begin(connection, org_id, body.repo, user, now)
        if body.repo is not None and not outcomes:
            raise HubError("not_found")
        begun = [outcome.started.run_id for outcome in outcomes if outcome.started and not outcome.started.joined]
        for run in begun:
            _audit(connection, user=user, action="measuring_run.start", org=org_id, run=run, now=now)
        if not begun:
            recorder.unchanged()  # every run was under way already, or none could begin
        return {"runs": [outcome.described for outcome in outcomes]}

    return await _run(context, work)


@router.post("/v1/orgs/{org}/measuring-runs/{id}/stop", auth="browser", right="org:admin")
async def stop_run(
    id: str, body: EmptyRequest, context: Context, principal: CurrentPrincipal, org: str
) -> dict[str, Any]:
    user, org_id, now, run = cast(UUID, principal.principal_id), path_id(org), context.clock(), path_id(id)

    def work(connection: Any) -> dict[str, Any]:
        rights.require(connection, user, rights.ORG_ADMIN, org_id=org_id, write=True)
        if not store.stop(connection, run, user, now, org_id=org_id):
            raise HubError("not_found")
        _audit(connection, user=user, action="measuring_run.stop", org=org_id, run=run, now=now)
        return {"id": str(run), "stopped": True}

    return await _run(context, work)
