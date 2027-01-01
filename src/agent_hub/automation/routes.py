"""Routes of the automation area (03-api.md section 4.6.15; ADR-906 section 8, work package WM-14). Every route belongs
to the feature `work_management`: while it is off the app is built without them (`agent_hub.http.routing.
served_routes`), so each path is answered like an unknown one.

| Route | Right | |
|---|---|---|
| `GET /v1/orgs/{org}/rule-catalog` | `org:member` | the catalogs and the three ready rules → `{catalog}` |
| `GET /v1/orgs/{org}/rules?topic&archived&before&limit` | `org:member` | → `{rules, next_before}` |
| `GET /v1/orgs/{org}/rules/{rule}` | `org:member` | → `{rule}` |
| `PUT /v1/orgs/{org}/rules/{rule}` | `org:admin` (write) | a whole rule, `expected_version` optional → `{rule}` |
| `POST /v1/orgs/{org}/rules/{rule}/archive` | `org:admin` (write) | `{}` → `{rule}` |
| `POST /v1/orgs/{org}/rules/{rule}/switch` | `org:admin` (write) | `{enabled, expected_version}` → `{rule}` |
| `GET /v1/orgs/{org}/rules/{rule}/runs?workgroup&before&limit` | `org:member` | → `{runs, next_before, total}` |
| `GET /v1/tasks/{task}/rule-runs?before&limit&sort` | `task:read` | → `{runs, next_before}` |
| `GET /v1/tasks/{task}/offers?before&limit` | `task:read` | → `{offers, next_before}` |
| `POST /v1/tasks/{task}/offers/{offer}/answer` | `task:write` | `{answer: taken \\| dismissed}` → `{offer}` |

The runs of a rule are those of one workgroup the caller reads as a member (`workgroup`, required; invariant 2), with
their bounded total on every page (`total`, at most `store.RUNS_TOTAL_MAX` + 1: more than `store.RUNS_TOTAL_MAX`).
Every list is newest first; the runs on a task with `sort=oldest` the other way round (`agent_hub.events.views`).

The routes of a task are for the people of its workgroup: a support person, who reads a released workgroup without
being a member, gets `404 not_found` on the two reads and `403 forbidden` on the answer (invariant 16: nothing of work
management is released to such a reader). A task the caller cannot read is `404 not_found` like an unknown one
(invariant 2). The rules are `agent_hub.automation.store` and `agent_hub.automation.catalog`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Annotated, Any, cast
from uuid import UUID

from pydantic import Field, StrictInt, field_validator

from agent_hub.auth.fields import Empty, Strict, not_null
from agent_hub.automation import catalog, store
from agent_hub.errors import HubError
from agent_hub.events import views
from agent_hub.events.routes import parse_count
from agent_hub.features import WORK_MANAGEMENT
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.orgs import rights
from agent_hub.tasks.links import readable_task
from agent_hub.tasks.service import task_for_write
from agent_hub.workgroups.routes import path_id

router = HubRouter()

VERSION_MAX = store.VERSION_MAX
"""The highest `expected_version` a request names: the highest version a rule holds (`store.VERSION_MAX`)."""


class RuleRequest(Strict):
    """Body of `PUT /v1/orgs/{org}/rules/{rule}`; its parts are checked by `agent_hub.automation.catalog`."""

    topic_id: Annotated[str, Field(max_length=36)] | None
    trigger: dict[str, Any]
    condition: dict[str, Any]
    actions: list[Any] = Field(max_length=catalog.ACTIONS_MAX)
    enabled: bool
    # the version the caller read (0: a new rule), as the workflows and boards take it; absent: no check (module
    # docstring of `agent_hub.automation.store`, "The version"); an explicit null is no version (`not_null`)
    expected_version: StrictInt | None = Field(default=None, ge=0, le=VERSION_MAX)

    @field_validator("expected_version", mode="before")
    @classmethod
    def _given(cls, value: Any) -> Any:
        return not_null(value)


class SwitchRequest(Strict):
    """Body of `POST /v1/orgs/{org}/rules/{rule}/switch`: the switch alone, under the version the caller read
    (required: no client of before the route sends it)."""

    enabled: bool
    expected_version: StrictInt = Field(ge=1, le=VERSION_MAX)


class AnswerRequest(Strict):
    """Body of `POST /v1/tasks/{task}/offers/{offer}/answer`."""

    answer: str = Field(max_length=16)


def _user(principal: Any) -> UUID:
    return cast(UUID, principal.principal_id)


def _count(text: str | None, default: int, maximum: int) -> int:
    """A count of a query, its length bounded first (a text of thousands of digits is refused before any conversion)."""
    if text is not None and len(text) > len(str(maximum)):
        raise HubError("request_invalid")
    return parse_count(text, default, 1, maximum)


def _cursor(text: str | None) -> UUID | None:
    """A page's cursor: an ID (`400 request_invalid` at `/before` for anything else)."""
    if text is None:
        return None
    try:
        return path_id(text)
    except HubError:
        raise HubError("request_invalid", detail={"pointers": ["/before"]}) from None


def _read(context: HubContext, work: Callable[..., dict[str, Any]], *args: Any, **options: Any) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return work(connection, *args, **options)


def _write(context: HubContext, work: Callable[..., dict[str, Any]], *args: Any, **options: Any) -> dict[str, Any]:
    with context.pool.connection() as connection, connection.transaction():
        return work(connection, *args, now=context.clock(), **options)


@router.get(
    "/v1/orgs/{org}/rule-catalog",
    auth="browser",
    right="org:member",
    read_resource="org.rule_catalog",
    feature=WORK_MANAGEMENT,
)
async def rule_catalog(context: Context, principal: CurrentPrincipal, org: str) -> dict[str, Any]:
    def work(connection: Any, user: UUID, org_id: UUID) -> dict[str, Any]:
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org_id)
        return {"catalog": catalog.described()}

    return await asyncio.to_thread(_read, context, work, _user(principal), path_id(org))


@router.get(
    "/v1/orgs/{org}/rules", auth="browser", right="org:member", read_resource="org.rules", feature=WORK_MANAGEMENT
)
async def list_rules(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    topic: str | None = None,
    archived: str | None = None,
    before: str | None = None,
    limit: str | None = None,
) -> dict[str, Any]:
    if archived not in (None, "true"):
        raise HubError("request_invalid", detail={"pointers": ["/archived"]})
    try:
        named = None if topic is None else path_id(topic)
    except HubError:
        raise HubError("request_invalid", detail={"pointers": ["/topic"]}) from None
    return await asyncio.to_thread(
        _read,
        context,
        store.list_rules,
        _user(principal),
        path_id(org),
        topic=named,
        archived=archived is not None,
        before=_cursor(before),
        limit=_count(limit, store.LIST_DEFAULT, store.LIST_MAX),
    )


@router.get(
    "/v1/orgs/{org}/rules/{rule}", auth="browser", right="org:member", read_resource="org.rule", feature=WORK_MANAGEMENT
)
async def get_rule(context: Context, principal: CurrentPrincipal, org: str, rule: str) -> dict[str, Any]:
    return await asyncio.to_thread(_read, context, store.get_rule, _user(principal), path_id(org), path_id(rule))


@router.put("/v1/orgs/{org}/rules/{rule}", auth="browser", right="org:admin", feature=WORK_MANAGEMENT)
async def put_rule(
    context: Context, principal: CurrentPrincipal, org: str, rule: str, body: RuleRequest
) -> dict[str, Any]:
    org_id, rule_id = path_id(org), path_id(rule)
    if rule_id.version != 7:
        raise HubError("not_found")
    spec = catalog.parse(body.model_dump())
    try:
        topic = None if body.topic_id is None else path_id(body.topic_id)
    except HubError:
        raise HubError("request_invalid", detail={"pointers": ["/topic_id"]}) from None
    return await asyncio.to_thread(
        _write,
        context,
        store.put_rule,
        _user(principal),
        org_id,
        rule_id,
        topic=topic,
        spec=spec,
        enabled=body.enabled,
        expected_version=body.expected_version,
    )


@router.post("/v1/orgs/{org}/rules/{rule}/archive", auth="browser", right="org:admin", feature=WORK_MANAGEMENT)
async def archive_rule(
    context: Context, principal: CurrentPrincipal, org: str, rule: str, _body: Empty
) -> dict[str, Any]:
    return await asyncio.to_thread(_write, context, store.archive_rule, _user(principal), path_id(org), path_id(rule))


@router.post("/v1/orgs/{org}/rules/{rule}/switch", auth="browser", right="org:admin", feature=WORK_MANAGEMENT)
async def switch_rule(
    context: Context, principal: CurrentPrincipal, org: str, rule: str, body: SwitchRequest
) -> dict[str, Any]:
    return await asyncio.to_thread(
        _write,
        context,
        store.switch_rule,
        _user(principal),
        path_id(org),
        path_id(rule),
        enabled=body.enabled,
        expected_version=body.expected_version,
    )


@router.get(
    "/v1/orgs/{org}/rules/{rule}/runs",
    auth="browser",
    right="org:member",
    read_resource="org.rule.runs",
    feature=WORK_MANAGEMENT,
)
async def rule_runs(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    rule: str,
    *,
    workgroup: str | None = None,
    before: str | None = None,
    limit: str | None = None,
) -> dict[str, Any]:
    try:
        named = path_id(workgroup or "")
    except HubError:
        raise HubError("request_invalid", detail={"pointers": ["/workgroup"]}) from None
    return await asyncio.to_thread(
        _read,
        context,
        store.rule_runs,
        _user(principal),
        path_id(org),
        path_id(rule),
        workgroup=named,
        before=_cursor(before),
        limit=_count(limit, store.RUNS_DEFAULT, store.RUNS_MAX),
    )


def _member_task(connection: Any, user: UUID, task_id: UUID) -> Any:
    """A task the caller reads as a member of its workgroup (module docstring), else `404 not_found`."""
    task = readable_task(connection, user, task_id)
    if rights.wg_access(connection, task.wg_id, user) is None:
        raise HubError("not_found")
    return task


@router.get(
    "/v1/tasks/{task}/rule-runs",
    auth="browser",
    right="task:read",
    read_resource="task.rule_runs",
    feature=WORK_MANAGEMENT,
)
async def task_runs(
    context: Context,
    principal: CurrentPrincipal,
    task: str,
    *,
    before: str | None = None,
    limit: str | None = None,
    sort: str | None = None,
) -> dict[str, Any]:
    asked, count = views.view(sort), _count(limit, store.RUNS_DEFAULT, store.RUNS_MAX)
    after, oldest = views.id_after(asked, before, _cursor), asked.sort == views.OLDEST

    def work(connection: Any, user: UUID, task_id: UUID) -> dict[str, Any]:
        found = _member_task(connection, user, task_id)
        page = store.task_runs(connection, found, before=after, limit=count, oldest=oldest)
        return {**page, "next_before": asked.id_cursor(page["next_before"])}

    return await asyncio.to_thread(_read, context, work, _user(principal), path_id(task))


@router.get(
    "/v1/tasks/{task}/offers", auth="browser", right="task:read", read_resource="task.offers", feature=WORK_MANAGEMENT
)
async def task_offers(
    context: Context, principal: CurrentPrincipal, task: str, *, before: str | None = None, limit: str | None = None
) -> dict[str, Any]:
    cursor, count = _cursor(before), _count(limit, store.OFFERS_DEFAULT, store.OFFERS_MAX)

    def work(connection: Any, user: UUID, task_id: UUID) -> dict[str, Any]:
        return store.task_offers(connection, _member_task(connection, user, task_id), before=cursor, limit=count)

    return await asyncio.to_thread(_read, context, work, _user(principal), path_id(task))


@router.post("/v1/tasks/{task}/offers/{offer}/answer", auth="browser", right="task:write", feature=WORK_MANAGEMENT)
async def answer_offer(
    context: Context, principal: CurrentPrincipal, task: str, offer: str, body: AnswerRequest
) -> dict[str, Any]:
    if body.answer not in store.ANSWERS:
        raise HubError("request_invalid", detail={"pointers": ["/answer"]})
    task_id, offer_id = path_id(task), path_id(offer)

    def work(connection: Any, user: UUID, *, now: Any) -> dict[str, Any]:
        readable_task(connection, user, task_id)  # `404` for a task the caller cannot read, before any `403`
        # `task:write` of a member: a support release gives no write here (`rights.require`, `support_write` off)
        task_for_write(connection, user, task_id)
        return store.answer_offer(connection, user, task_id, offer_id, body.answer, now=now)

    return await asyncio.to_thread(_write, context, work, _user(principal))
