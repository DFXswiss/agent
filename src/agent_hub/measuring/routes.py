"""Routes of the measuring runs (ADR-2852; 03-api.md section 4.22). No feature switch: a repository can be measured once
`repositories.json` names it (`agent_hub.measuring.repositories`).

| Route | Right |
|---|---|
| `GET /v1/orgs/{org}/measuring-runs?before&nights_before&nights_sort&given_from` | `org:member`: `org.measuring_runs` |
| `POST /v1/orgs/{org}/measuring-runs` | `org:admin`: audit `measuring_run.start` per run that began |
| `POST /v1/orgs/{org}/measuring-runs/{id}/stop` | `org:admin`: audit `measuring_run.stop` |
| `PUT /v1/orgs/{org}/measuring-setting` | `org:admin`: audit `measuring_setting.set` |
| `POST /v1/device/measuring-jobs/{id}/start` | the device the job is placed on |
| `POST /v1/device/measuring-jobs/{id}/end` | the device the job is placed on |

A start only writes the run; the job `measuring.plan` plans its VMs. A repository that is not measured or not listed by
the organization, an unknown run, one that ended already and a task that is none of the organization or has no main
session are `404 not_found`. A run whose pull request the hub writes (`publishing`) cannot be stopped: `409 conflict`.

A device starts a job before it obtains the VM and gets its order (`orders.order`), or null: then nothing may start.
Once the VM is there it repeats the start with `sources` until it gets the download links of the source, or `gone`
(`sources.ask`). It reports the end once: `done`, `lost` (the platform's fault, with the rows that were finished) or
`refused` (no VM ever existed). `taken` false says that the report does not fit the job any more; either way the device
is done with it. Both write only the job and its rows, which are their own record with every change in `hub.row_history`
(`agent_hub.audit.generic_routes`), and neither waits for the audit lock (`agent_hub.audit.readwait.MEASURING_ROUTES`).
A start, a stop and another setting tell the open pages after the commit and have the job `measuring.waits` derive the
rows that need a person (`agent_hub.measuring.told.run`): no request derives them or waits for it.
What moved a run, or ended it, is sent as the signal `measuring.moved` after the commit (`agent_hub.measuring.signals`).
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr

from agent_hub import signals
from agent_hub.audit import recorder
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.db.pool import transaction
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.events import views
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import EVENT_BATCH_BYTES, HubRouter
from agent_hub.measuring import orders, plan, read, renewal, settings, sources, store, told
from agent_hub.measuring.rules import MAX_ROWS, MOVED, NO_ORDER
from agent_hub.orgs import rights
from agent_hub.pulls.routes import ALIAS_RE, REPO_RE
from agent_hub.sessions.effects import Effects
from agent_hub.stream.publish import hint
from agent_hub.workgroups.routes import path_id

router = HubRouter()


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class StartRequest(Closed):
    repo: Annotated[StrictStr, Field(pattern=f"^(?:{REPO_RE.pattern}|{ALIAS_RE.pattern})$")] | None
    """`owner/name` (in any case) or the alias; null for every measured repository."""


class EmptyRequest(Closed):
    pass


class SettingRequest(Closed):
    """A number that is not named keeps its value, or gets the default here in a first setting; null names none and is
    refused."""

    task_id: StrictStr
    free_percent: Annotated[StrictInt, Field(ge=0, le=90)] = settings.FREE_PERCENT
    device_vms: Annotated[StrictInt, Field(ge=1, le=4)] = settings.Bounds.device_vms
    device_cores: Annotated[StrictInt, Field(ge=1, le=6)] = settings.Bounds.device_cores
    total_vms: Annotated[StrictInt, Field(ge=1, le=32)] = settings.Bounds.total_vms
    total_cores: Annotated[StrictInt, Field(ge=settings.LEAST_TOTAL_CORES, le=64)] = settings.Bounds.total_cores
    renew_hours: Annotated[StrictInt, Field(ge=4, le=48)] = settings.RENEW_HOURS


ListName = Literal["test-results", "response-times"]
Reason = Annotated[StrictStr, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")]


class JobStart(Closed):
    """`claim` is the ID the device gave this start; a repeated request carries the same one."""

    placement: Annotated[StrictInt, Field(ge=1)]
    claim: StrictStr
    sources: StrictBool = False
    """The VM of this start is there and waits for its source."""


class JobRow(Closed):
    """A finished row. Its line and verdict come from the repository's scripts, so the hub judges them row by row
    (`rules.fits`) and never refuses the report for them: the device would send it again for ever."""

    list: ListName
    entry: StrictStr
    line: StrictStr
    verdict: StrictStr
    milliseconds: StrictFloat | StrictInt | None = None


class JobChange(Closed):
    """A line of a list the VM changed when it entered the results: as it was at the commit, and as it is."""

    list: ListName
    entry: StrictStr
    was: StrictStr
    becomes: StrictStr


class JobEnd(Closed):
    placement: Annotated[StrictInt, Field(ge=1)]
    outcome: Literal["done", "refused", "lost"]
    reason: Reason | None = None
    rows: Annotated[list[JobRow], Field(max_length=MAX_ROWS)] = Field(default_factory=list)
    changes: Annotated[list[JobChange], Field(max_length=MAX_ROWS)] = Field(default_factory=list)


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


def _cursor(name: str, value: str | None) -> UUID | None:
    """The place a page begins after; the refusal of any other text names the parameter."""
    try:
        return None if value is None else path_id(value)
    except HubError:
        raise HubError("request_invalid", detail={"pointers": [f"/{name}"]}) from None


def _place(name: str, value: str | None) -> int:
    """The place in a stored list a page begins at, its beginning without one; any other text is refused."""
    if value is None:
        return 0
    if not re.fullmatch(r"[1-9][0-9]{0,5}", value):
        raise HubError("request_invalid", detail={"pointers": [f"/{name}"]})
    return int(value)


@router.get("/v1/orgs/{org}/measuring-runs", auth="browser", right="org:member", read_resource="org.measuring_runs")
async def get_runs(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    before: str | None = None,
    nights_before: str | None = None,
    nights_sort: str | None = None,
    given_from: str | None = None,
) -> dict[str, Any]:
    user, org_id = cast(UUID, principal.principal_id), path_id(org)
    run, night = _cursor("before", before), _cursor("nights_before", nights_before)
    begin = _place("given_from", given_from)
    if nights_sort is not None and nights_sort not in views.SORTS:
        raise HubError("request_invalid", detail={"pointers": ["/nights_sort"]})

    def work(connection: Any) -> dict[str, Any]:
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org_id)
        runs, following = read.runs(connection, org_id, run)
        nights, earlier = read.nights(connection, org_id, night, oldest=nights_sort == views.OLDEST)
        measured = [repo.named for repo in plan.repositories(connection, org_id)]
        setting = settings.read(connection, org_id)
        given_up, further = renewal.shown(connection, org_id, begin)
        return {
            "runs": runs,
            "next_before": following,
            "nights": nights,
            "next_nights_before": earlier,
            "given_up": given_up,
            "next_given_from": further,
            "repositories": measured,
            "setting": None if setting is None else setting.described,
        }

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
        else:
            told.run(effects, org_id)
        return {"runs": [outcome.described for outcome in outcomes]}

    effects = Effects()
    answer = await _run(context, work)
    effects.flush()
    return answer


@router.post("/v1/orgs/{org}/measuring-runs/{id}/stop", auth="browser", right="org:admin")
async def stop_run(
    id: str, body: EmptyRequest, context: Context, principal: CurrentPrincipal, org: str
) -> dict[str, Any]:
    user, org_id, now, run = cast(UUID, principal.principal_id), path_id(org), context.clock(), path_id(id)

    def work(connection: Any) -> dict[str, Any]:
        rights.require(connection, user, rights.ORG_ADMIN, org_id=org_id, write=True)
        try:
            devices = store.stop(connection, run, user, now, org_id=org_id)
        except store.Publishing as error:
            raise HubError("conflict") from error
        if devices is None:
            raise HubError("not_found")
        _audit(connection, user=user, action="measuring_run.stop", org=org_id, run=run, now=now)
        told.run(effects, org_id)
        ending.extend(devices)
        return {"id": str(run), "stopped": True}

    ending: list[UUID] = []
    effects = Effects()
    answer = await _run(context, work)
    effects.flush()
    for device in ending:
        hint(device, "reconcile")
    signals.emit(MOVED, run_id=run)
    return answer


@router.put("/v1/orgs/{org}/measuring-setting", auth="browser", right="org:admin")
async def put_setting(body: SettingRequest, context: Context, principal: CurrentPrincipal, org: str) -> dict[str, Any]:
    user, org_id, now = cast(UUID, principal.principal_id), path_id(org), context.clock()
    task_id = path_id(body.task_id)
    named = body.model_dump(exclude={"task_id"}, exclude_unset=True)

    def work(connection: Any) -> dict[str, Any]:
        rights.require(connection, user, rights.ORG_ADMIN, org_id=org_id, write=True)
        written = settings.write(connection, org_id, task_id, named, person=user, now=now)
        if written is None:
            raise HubError("not_found")
        setting, changed = written
        if not changed:
            recorder.unchanged()
            return setting.described
        append_audit(
            connection,
            AuditRow(
                at=now,
                actor_kind="user",
                actor_id=user,
                action="measuring_setting.set",
                result="ok",
                org_id=org_id,
                task_id=setting.task_id,
                detail=setting.shares,
            ),
        )
        told.run(effects, org_id)  # another lead time names other rows
        return setting.described

    effects = Effects()
    answer = await _run(context, work)
    effects.flush()
    return answer


@router.post("/v1/device/measuring-jobs/{id}/start", auth="device", right="device")
async def start_job(id: str, body: JobStart, context: Context, principal: ActiveDevice) -> dict[str, Any]:
    now = context.clock()
    placement = store.Placement(path_id(id), device_id(principal), body.placement)

    def work(connection: Any) -> dict[str, Any]:
        claim = path_id(body.claim)
        if body.sources:
            source = sources.ask(connection, placement, claim, now)
            moved.append(source["state"] == sources.WAITING)  # the first request of a VM is answered so
            return {"order": None, "sources": source}
        claimed = store.claim(connection, placement, claim, now)
        if claimed is None or claimed == "lost":
            moved.append(claimed == "lost")  # a runner that restarted lost its VM; a stale placement changed nothing
            return {"order": None}
        order = orders.order(connection, placement.job_id, first=claimed == "first")
        if order is None:
            store.refused(connection, placement, NO_ORDER, now)
        return {"order": order}

    moved: list[bool] = []
    answer = await _run(context, work)
    if any(moved):
        signals.emit(MOVED, job_id=placement.job_id)
    return answer


@router.post("/v1/device/measuring-jobs/{id}/end", auth="device", right="device", max_body=EVENT_BATCH_BYTES)
async def end_job(id: str, body: JobEnd, context: Context, principal: ActiveDevice) -> dict[str, Any]:
    now = context.clock()
    placement = store.Placement(path_id(id), device_id(principal), body.placement)
    rows = [store.Report(row.list, row.entry, row.line, row.verdict, row.milliseconds) for row in body.rows]
    changes = [store.Change(one.list, one.entry, one.was, one.becomes) for one in body.changes]

    def work(connection: Any) -> dict[str, Any]:
        if body.outcome == "refused":
            taken = store.refused(connection, placement, body.reason or "refused", now)
        elif body.outcome == "lost":
            taken = store.lost(connection, placement, body.reason or "vm_lost", now, rows)
        else:
            taken = store.finished(connection, placement, rows, now, changes)
        return {"taken": taken}

    answer = await _run(context, work)
    if answer["taken"] and body.outcome != "refused":
        signals.emit(MOVED, job_id=placement.job_id)
    return answer
