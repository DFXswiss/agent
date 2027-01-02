"""Routes of the tasks area (03-api.md section 4.6): `POST /v1/tasks`, `GET /v1/workgroups/{wg}/tasks`,
`GET /v1/tasks/{task}`, `POST /v1/tasks/{task}/prompts`, `POST /v1/tasks/{task}/close`, and the queue of a task's
prompts `GET /v1/tasks/{task}/queue` with `POST /v1/tasks/{task}/prompts/{event}/withdraw` (KOR-46).

The writes live in `agent_hub.tasks.service` and `agent_hub.tasks.queue` (one transaction each, effects sent after the
commit), the reads in `agent_hub.tasks.read` and `agent_hub.tasks.queue`. Reads answer `404 not_found` for unknown,
malformed and forbidden IDs alike; writes `403 forbidden` on a known task without `task:write` (03-api.md section 1).
There is no project level anywhere (R-2.10): organization → workgroup → task. The task's GitHub identity
(`github_identity` of `POST /v1/tasks`, ADR-078) is checked by the service; `PUT /v1/tasks/{task}/github-identity`
lives in `agent_hub.github.routes`. The task's model (`model_id` of `POST /v1/tasks`, KONZEPT E-65, ADR-641) is
checked by the service; `PUT /v1/tasks/{task}/model` lives in `agent_hub.models.routes`. The ticket fields (ADR-107,
E-41): `POST /v1/tasks` with only the `task.meta` captures a task without an agent, `PUT /v1/tasks/{task}/fields`
changes status, urgency, person and topic (`agent_hub.tasks.fields`, whose fields are an extension point), and the
task list filters by them. While the feature `work_management` is on (ADR-906 section 11), `GET /v1/tasks/{task}`
answers the caller's `reader` beside the row and `GET /v1/workgroups/{wg}/tasks` the `readers` of its rows
(`agent_hub.tasks.reader`). While the feature `urgency_quota_pause` is on (ADR-1148 section 7 point 2),
`GET /v1/tasks/{task}` also answers `urgency_hold`, the open hold of the task's main session by the urgency rule
(`read.urgency_hold`, null without one); switched off the field is absent and the rule is not asked.
`POST /v1/device/pr-outcomes` (`device:session`, HOT-53): the device reports what became of the pull requests its
sessions opened, and the system books a task whose pull requests all ended as completed (`agent_hub.tasks.completion`);
with `merged` it reports the review facts at the merged head, which may open an obligation (ADR-1153,
`agent_hub.tasks.obligations`).
Links between two tasks (ADR-455 section 4): `POST`/`GET /v1/tasks/{task}/links` and
`DELETE /v1/tasks/{task}/links/{link}` (`agent_hub.tasks.links`); a captured task may come from a bulk import
(`imported`, ADR-455 section 7). `GET /v1/orgs/{org}/tasks` lists the tasks of every workgroup of an org the caller
reads in one list by the latest activity, with the total of its filters (`_org_list`). Two lists of one task, page by
page with their total (contracts/changes/LISTS-HUB-PARTS.md): `GET /v1/tasks/{task}/history`
(`agent_hub.tasks.history`) and `GET /v1/tasks/{task}/people` (`agent_hub.tasks.persons`). The counters of the task
dashboard (ADR-108 section 1) come per org (`GET /v1/orgs/{org}/tasks/counts`) and over every org of the caller but the
ones it leaves out (`GET /v1/me/tasks/counts?exclude_org=…`) or over the workgroups it chose (`?wg=…`), rule E-58:
counted once by the hub; with `people=1` (while `work_management` is on) also the open tasks per responsible person
(`agent_hub.tasks.people`). The list and both counters take `mine=1` ("My tasks"): only the tasks the caller created
or is assigned to, the caller being the authenticated principal of the request (`_own`).
While the switch `task_todos` is on, `POST /v1/tasks` also takes `todos`, the sealed texts of the task's first to-dos
of origin `order` (`CreateTaskWithTodos`, `agent_hub.tasks.service.create_task`); while it is off the body is the form
without it, so the field is refused as every unknown field.
It takes `release_request`: the task is the canary of that release request (ADR-1821 section 13,
`agent_hub.release.canary`). It takes `release_review`: the task is this review of a release pull request, started by a
person or their agent with full access and never by a session's agent (`agent_hub.release.review_page`).
"""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from fastapi import Query
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints, ValidationError

from agent_hub.agents import combinations, pinning
from agent_hub.agents.identity import actor
from agent_hub.agents.store import acting_user
from agent_hub.attention.derive import OVERVIEW, SITUATIONS, WORK_STATES
from agent_hub.attention.read import readable_workgroups
from agent_hub.audit import turns
from agent_hub.auth.fields import ModelId
from agent_hub.consumption import figures
from agent_hub.contexts import linkstates
from agent_hub.contexts.routes import MAX_EPOCH, Tag, Uuid7
from agent_hub.crypto.ids import is_uuid7
from agent_hub.db import snapshot
from agent_hub.device.access import device_view_read
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.events import paging
from agent_hub.events.chosen import ids as chosen_ids
from agent_hub.events.routes import MAX_SEQ, parse_count, parse_uuid
from agent_hub.features import PR_OUTCOMES_BOOK, TASK_TODOS, URGENCY_QUOTA_PAUSE, WORK_MANAGEMENT, Switches
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.notifications.rules import publish_rows
from agent_hub.orgs import rights
from agent_hub.orgs.logs import member_orgs
from agent_hub.placement.service import AUTOMATIC, Requested
from agent_hub.pulls.covered import created as created_pulls
from agent_hub.records import lists, outside_hold
from agent_hub.release import review_page
from agent_hub.scheduler import settings as scheduler_settings
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.sessions.derive import TASK_STATES
from agent_hub.sessions.effects import Effects
from agent_hub.tasks import (
    completion,
    days,
    fields,
    history,
    kept,
    links,
    obligations,
    people,
    persons,
    queue,
    read,
    reader,
    service,
)
from agent_hub.tasks import query as task_query
from agent_hub.workgroups.routes import path_id

router = HubRouter()
VM_ID = re.compile(r"vm-[0-9a-f]{8}")
TIME_RE = re.compile(
    r"[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]\.[0-9]{3}Z"
)
"""A time of the API form (`contracts/common.json#/$defs/time`)."""


class Placement(BaseModel):
    """The chosen device and optionally one of its VMs (ADR-075 section 6)."""

    model_config = ConfigDict(extra="forbid")
    device_id: str
    vm_id: str | None = None


Sha = Annotated[str, StringConstraints(pattern=r"^([0-9a-f]{40}|[0-9a-f]{64})$")]


class ReleaseReview(BaseModel):
    """The review a person starts, exactly as `GET /v1/orgs/{org}/release-reviews` answered it."""

    model_config = ConfigDict(extra="forbid", strict=True)
    repo: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")]
    number: int = Field(ge=1, le=2**31 - 1)
    type: Literal["release_review", "security_review"]
    head_sha: Sha
    base_sha: Sha
    from_sha: Sha
    builds_on: str | None

    def asked(self) -> review_page.Asked:
        return review_page.Asked(
            repo=self.repo.lower(),
            number=self.number,
            type=self.type,
            head_sha=self.head_sha,
            base_sha=self.base_sha,
            from_sha=self.from_sha,
            builds_on=None if self.builds_on is None else body_id(self.builds_on, "/release_review/builds_on"),
        )


class CreateTaskRequest(BaseModel):
    """Body of `POST /v1/tasks`; the events are checked by the service and the crypto layer."""

    model_config = ConfigDict(extra="forbid")
    task_id: str
    wg_id: str
    events: list[dict[str, Any]] = Field(min_length=1, max_length=2)
    placement: Placement | Literal["automatic"] | None = None
    """A device (and VM), a platform operator's preference (rule E-78), or `"automatic"`: the scheduler chooses."""
    github_identity: str | None = None
    analysis: dict[str, Any] | None = None
    modes: list[Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,31}$")]] = Field(
        default_factory=list, max_length=16
    )
    urgency: str | None = None
    assignee_id: str | None = None
    topic_id: str | None = None
    orchestrator: StrictBool = False
    """The user's hosted orchestrator (ADR-320 section 1)."""
    start: StrictBool = False
    """Start the main session without a first prompt (only `task.meta`; KONZEPT E-56, ADR-544)."""
    model_id: ModelId | None = None
    """The task's model (KONZEPT E-65, ADR-641 section 1); omitted: the owner's default. Null is no model ID."""
    imported: StrictBool = False
    """A captured task from a bulk import (ADR-455 section 7)."""
    handling: str | None = None
    """How the task is handled (ADR-1012 section 1, feature `task_handling`); omitted: by the rule of the service.
    Null is no handling."""
    early_compaction: StrictBool | None = None
    """Whether the task's sessions compact their conversation early (ADR-5798, `agent_hub.sessions.compaction`);
    omitted: they do. Null is no choice."""
    agent_program: Any = None
    provider_family: Any = None
    access_kind: Any = None
    """The task's combination (ADR-1027, `agent_hub.agents.pinning`): all three or none, only while the feature
    `multi_agent` is on; checked by the service against the one table (`agent_hub.agents.combinations`)."""
    release_request: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")] | None = None
    """The release request whose canary the task is (ADR-1821 section 13). Null is no release request."""
    release_review: ReleaseReview | None = None
    """The review of a release pull request the task is (`agent_hub.release.review_page`). Null is no review."""

    def combination(self) -> pinning.Requested:
        """The combination fields the request named."""
        given = frozenset(name for name in combinations.FIELDS if name in self.model_fields_set)
        return pinning.Requested({name: getattr(self, name) for name in given}, given)

    def order_todos(self) -> list[dict[str, Any]]:
        """The sealed texts of the to-dos of origin `order` (`CreateTaskWithTodos`); none in this form."""
        return []


class CreateTaskWithTodos(CreateTaskRequest):
    """Body of `POST /v1/tasks` while the switch `task_todos` is on: `CreateTaskRequest` and the optional `todos`, the
    sealed `task.todo` events of the task's first to-dos, origin `order` (docs/platform/pull-request-records.md, "How
    the to-do list is built"; at most `lists.MAX_ORDER_TODOS`). While the switch is off the body is `CreateTaskRequest`
    alone, which refuses `todos` as every unknown field (`400 request_invalid`)."""

    todos: list[dict[str, Any]] = Field(default_factory=list, min_length=1, max_length=lists.MAX_ORDER_TODOS)

    def order_todos(self) -> list[dict[str, Any]]:
        return self.todos


def _create_body(body: dict[str, Any], switches: Switches) -> CreateTaskRequest:
    """The body of `POST /v1/tasks` in the form of the switch `task_todos` (`CreateTaskWithTodos` while it is on,
    `CreateTaskRequest` while it is off), its validation errors answered as FastAPI answers those of a body model
    (`agent_hub.http.handlers.validation_error`: `400 request_invalid` with their pointers)."""
    form = CreateTaskWithTodos if switches.enabled(TASK_TODOS) else CreateTaskRequest
    try:
        return form.model_validate(body)
    except ValidationError as error:
        raise RequestValidationError([{**item, "loc": ("body", *item["loc"])} for item in error.errors()]) from None


class LinkRequest(BaseModel):
    """Body of `POST /v1/tasks/{task}/links` (ADR-455 section 4, `agent_hub.tasks.links`)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    link_id: str
    to_task_id: str
    kind: str
    direction: str = links.OUT


class PromptRequest(BaseModel):
    """Body of `POST /v1/tasks/{task}/prompts` (`running_only`: `agent_hub.tasks.service` module docstring)."""

    model_config = ConfigDict(extra="forbid")
    event: dict[str, Any]
    running_only: StrictBool = False


class CloseRequest(BaseModel):
    """Body of `POST /v1/tasks/{task}/close` (`unprompted`: `agent_hub.tasks.service` module docstring)."""

    model_config = ConfigDict(extra="forbid")
    unprompted: StrictBool = False


class WithdrawRequest(BaseModel):
    """Body of `POST /v1/tasks/{task}/prompts/{event}/withdraw` (empty)."""

    model_config = ConfigDict(extra="forbid")


class ReviewFacts(BaseModel):
    """The review facts at a merged head (ADR-1153, `agent_hub.tasks.obligations`)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    review1: Literal["ok", "missing", "stale", "unread", "none"]
    review2: Literal["clean", "defects", "missing", "stale", "model", "unread", "none"]


class CorePull(BaseModel):
    """A merged pull request of a core repository in the clear (ADR-1153 with ADR-1137 section 6)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    repo: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")]
    number: int = Field(ge=1, le=2**31 - 1)


class Outcome(BaseModel):
    """One pull request of `POST /v1/device/pr-outcomes` (HOT-53, `agent_hub.tasks.completion`)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    session_id: Uuid7
    epoch: int = Field(ge=1, le=MAX_EPOCH)
    tag: Tag
    outcome: Literal["merged", "closed", "open"]
    at: str
    reviews: ReviewFacts | None = None
    instructed: Uuid7 | None = None
    pull: CorePull | None = None


class OutcomesRequest(BaseModel):
    """Body of `POST /v1/device/pr-outcomes`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    items: list[Outcome] = Field(min_length=1, max_length=completion.MAX_ITEMS)


def _outcome_time(text: str, index: int) -> datetime:
    """The `at` of an item: a time of the API form (`400 request_invalid` at its pointer otherwise)."""
    if TIME_RE.fullmatch(text) is None:
        raise HubError("request_invalid", detail={"pointers": [f"/items/{index}/at"]})
    return datetime.fromisoformat(text)


def body_id(text: str, pointer: str) -> UUID:
    """A body ID in canonical UUID form (`400 request_invalid` with the pointer otherwise)."""
    try:
        return cast(UUID, parse_uuid(text))
    except ValueError:
        raise HubError("request_invalid", detail={"pointers": [pointer]}) from None


def _run(context: HubContext, write: Any, *args: Any) -> dict[str, Any]:
    """Run a write of the service, then announce its effects and publish its notification rows with their recipients'
    unread counts (after the commit, on this worker thread: `agent_hub.notifications.rules.publish_rows`)."""
    scheduler_signals.bind(context)
    scheduler_settings.bind(context.config)
    outcome: service.Outcome = write(context, *args)
    outcome.announce()
    publish_rows(outcome.notices, context.pool)
    return outcome.body


@router.post("/v1/tasks", auth="browser", right="wg:write")
async def create_task(context: Context, principal: CurrentPrincipal, payload: dict[str, Any]) -> dict[str, Any]:
    """The body takes the form of the switch `task_todos` (`_create_body`)."""
    body = _create_body(payload, context.config.features)
    user = cast(UUID, principal.principal_id)
    task_id, wg_id = body_id(body.task_id, "/task_id"), body_id(body.wg_id, "/wg_id")
    requested: Requested = None
    if isinstance(body.placement, str):
        requested = AUTOMATIC
    elif body.placement is not None:
        vm = body.placement.vm_id
        if vm is not None and VM_ID.fullmatch(vm) is None:
            raise HubError("request_invalid", detail={"pointers": ["/placement/vm_id"]})
        requested = (body_id(body.placement.device_id, "/placement/device_id"), vm)
    identity = None if body.github_identity is None else body_id(body.github_identity, "/github_identity")
    for name in ("model_id", "handling", "early_compaction", "release_request", "release_review"):
        if name in body.model_fields_set and getattr(body, name) is None:
            raise HubError("request_invalid", detail={"pointers": [f"/{name}"]})
    combination = body.combination()
    pinning.refused_fields(combination, context.config.features)
    ticket = service.Ticket(
        urgency=fields.URGENCIES[1]
        if body.urgency is None
        else fields.check_code(body.urgency, fields.URGENCIES, "/urgency"),
        assignee_id=None if body.assignee_id is None else body_id(body.assignee_id, "/assignee_id"),
        topic_id=None if body.topic_id is None else body_id(body.topic_id, "/topic_id"),
    )
    write = functools.partial(
        service.create_task,
        requested=requested,
        github_identity=identity,
        author=actor(principal).id,
        analysis=body.analysis,
        modes=list(dict.fromkeys(body.modes)),
        principal=principal,
        ticket=ticket,
        orchestrator=body.orchestrator,
        start=body.start,
        model_id=body.model_id,
        imported=body.imported,
        handling=body.handling,
        early_compaction=body.early_compaction,
        combination=combination,
        todos=body.order_todos(),
        release_request=body.release_request,
        release_review=None if body.release_review is None else body.release_review.asked(),
    )
    return await asyncio.to_thread(_run, context, write, user, task_id, wg_id, body.events)


@router.put("/v1/tasks/{task}/fields", auth="browser", right="task:write")
async def put_fields(context: Context, principal: CurrentPrincipal, task: str, body: dict[str, Any]) -> dict[str, Any]:
    """Body (ADR-107 section 5): at least one field of the registered task fields (`agent_hub.tasks.fields`); null
    clears person or topic."""
    user = cast(UUID, principal.principal_id)
    changes = fields.requested(body, context.config.features)
    answer, effects = await asyncio.to_thread(fields.put_fields, context, user, path_id(task), changes)
    effects.flush()
    return answer


@router.post("/v1/tasks/{task}/links", auth="browser", right=("task:read", "task:write"))
async def post_link(context: Context, principal: CurrentPrincipal, task: str, body: LinkRequest) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    task_id = path_id(task)
    link_id, to_task_id = body_id(body.link_id, "/link_id"), body_id(body.to_task_id, "/to_task_id")
    if not is_uuid7(str(link_id)):  # the client draws a UUIDv7 (contracts/common.json#/$defs/uuid)
        raise HubError("request_invalid", detail={"pointers": ["/link_id"]})
    kind = fields.check_code(body.kind, links.KINDS, "/kind")
    direction = fields.check_code(body.direction, (links.OUT, links.IN), "/direction")
    write = functools.partial(links.create, link_id=link_id, to_task_id=to_task_id, kind=kind, direction=direction)
    return await asyncio.to_thread(write, context, user, task_id)


def _count(text: str | None, default: int, minimum: int, maximum: int) -> int:
    """A count of a query (`agent_hub.events.routes.parse_count`), with its length bounded first: a text longer than the
    largest number it may name is `400 request_invalid` like any other number out of bounds, before the conversion,
    which does not convert a text of thousands of digits."""
    if text is not None and len(text) > len(str(maximum)):
        raise HubError("request_invalid")
    return parse_count(text, default, minimum, maximum)


def _links(context: HubContext, user: UUID, task: UUID, before: str | None, limit: int | None) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return links.list_links(connection, user, task, before=before, limit=limit)


@router.get("/v1/tasks/{task}/links", auth="browser", right="task:read", read_resource="task.links")
async def get_links(
    context: Context, principal: CurrentPrincipal, task: str, *, before: str | None = None, limit: str | None = None
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    count = None if limit is None else _count(limit, links.PAGE_MAX, 1, links.PAGE_MAX)
    return await asyncio.to_thread(_links, context, user, path_id(task), before, count)


@router.delete("/v1/tasks/{task}/links/{link}", auth="browser", right=("task:read", "task:write"))
async def delete_link(context: Context, principal: CurrentPrincipal, task: str, link: str) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(links.delete, context, user, path_id(task), path_id(link))


MINE = {None: False, "0": False, "1": True}
"""The query `mine` of the task list and its counters ("My tasks"): `1` keeps the tasks the caller created or is
assigned to; the same form as the attention list's `mine`."""


def _mine(value: str | None) -> bool:
    """Whether the query asks for the caller's own tasks (`400 request_invalid` at `/mine` for another value)."""
    if value not in MINE:
        raise HubError("request_invalid", detail={"pointers": ["/mine"]})
    return MINE[value]


def _own(connection: Any, user: UUID, ticket: read.TicketFilter, mine: bool) -> read.TicketFilter:
    """The ticket filter with "My tasks" of the caller when asked for: the caller is the authenticated principal of the
    request, an agent its user (`acting_user`) - the query names no person, so it reads nobody else's selection."""
    return dataclasses.replace(ticket, mine=acting_user(connection, user)) if mine else ticket


@dataclass(frozen=True)
class Asked:
    """What a request asks with the query language (ADR-906 section 6, `agent_hub.tasks.query`): the hub part of a
    query, the time zone the request names (invariant 15 of its section 12) and the field the counters group by."""

    query: task_query.Query | None
    zone: tzinfo
    group: str | None = None

    def where(self, user: UUID, now: datetime, readable: Any) -> read.Condition:
        """The condition of the query for the caller `user` at `now`; `readable()` answers the workgroups the caller
        reads among those a function may look into. It is asked at most once per request, however many functions
        of the query name a task: one request has one answer to what its caller reads."""
        found: list[list[UUID]] = []

        def once() -> list[UUID]:
            if not found:
                found.append(readable())
            return found[0]

        return task_query.condition(self.query, task_query.Reader(user, now, self.zone, once))

    def joined(
        self, user: UUID, now: datetime, readable: list[UUID], lists: task_query.Lists | None = None
    ) -> read.JoinedCondition:
        """The same condition for a statement that joins the derived sources itself
        (`agent_hub.tasks.query.joined_condition`) - the counters', which holds the attention record of each task
        (`read.COUNTED_SOURCES`); `readable` the workgroups the caller reads, known already, and `lists` its
        lists of tasks where they are read already (`lists`)."""
        reader = task_query.Reader(user, now, self.zone, lambda: readable, lists)
        return task_query.joined_condition(self.query, reader, read.COUNTED_SOURCES)

    def required(
        self, user: UUID, now: datetime, readable: list[UUID], lists: task_query.Lists | None = None
    ) -> task_query.Required | None:
        """What the query requires of the attention record and of the task (`agent_hub.tasks.query.required_of`)."""
        reader = task_query.Reader(user, now, self.zone, lambda: readable, lists)
        return task_query.required_of(self.query, reader, read.COUNTED_SOURCES)

    def lists(self, connection: Any, user: UUID, now: datetime, readable: list[UUID]) -> task_query.Lists:
        """The query's lists of tasks, read once for `joined` and `required` (`agent_hub.tasks.query.lists_of`)."""
        reader = task_query.Reader(user, now, self.zone, lambda: readable)
        return task_query.lists_of(connection, self.query, reader)

    @property
    def sort(self) -> tuple[tuple[str, bool], ...]:
        return () if self.query is None else self.query.order


QUERY_PARAMETERS = {"query": WORK_MANAGEMENT, "tz": WORK_MANAGEMENT}
"""The query parameters of the task list that belong to the feature `work_management` (`HubRouter`,
`query_features`): while it is off they are no parameters of the route, and the pipeline refuses them before the route
runs, exactly like any name the route does not have (`agent_hub.http.pipeline.check_query`)."""
COUNT_PARAMETERS = {**QUERY_PARAMETERS, "group": WORK_MANAGEMENT, "people": WORK_MANAGEMENT}
"""The same for the two counter routes, which also take `group` and `people` (`agent_hub.tasks.people`)."""
ORG_COUNT_PARAMETERS = {**COUNT_PARAMETERS, "members": WORK_MANAGEMENT}
"""The same for the counters of one organization, whose `people` take `members`: the people a table shows."""
PEOPLE = {None: False, "1": True}
"""The query `people` of the two counter routes: `1` adds `people`, the open tasks per responsible person."""


def _people(value: str | None) -> bool:
    """Whether a counter request asks for `people` (`400 request_invalid` at `/people` for another value)."""
    if value not in PEOPLE:
        raise HubError("request_invalid", detail={"pointers": ["/people"]})
    return PEOPLE[value]


def _with_people(
    connection: Any,
    body: dict[str, Any],
    wgs: list[UUID],
    *,
    state: str | None,
    ticket: read.TicketFilter,
    more: Any,
    members: list[UUID] | None = None,
) -> dict[str, Any]:
    """`body`, the counters, with `people` over the same workgroups and filters (`agent_hub.tasks.people`): from the
    counts the hub keeps without a query, a person, a topic and "My tasks" (ADR-108 section 1b, part 2), else, or while
    they cannot answer exactly, by the present read. `wgs` are the workgroups the caller reads, in both. While they
    cannot answer exactly and the workgroups hold more than `kept.PRESENT_MAX` tasks, the answer is `counting` alone,
    as the counters' own (`read.count_tasks`; Review 2 of #2239 at b4948d6, finding 1). `members`: only these people."""
    if "counting" in body:
        return body
    where = more.get("where", read.NO_CONDITION)
    alone = not where[0] and ticket.assignee is None and ticket.topic is None and ticket.mine is None
    rows = kept.counted_people(connection, wgs, state=state, ticket=ticket) if alone else None
    if rows is not None:
        found = people.answer([(r.person, r.open, r.active, r.by_work_state) for r in rows], members)
        return {**body, "people": found}
    # a grouped request reads every task for its counters and groups (`read.count_tasks`): `counting` would drop the
    # groups it has, so its `people` take the present read beside them (Review 2 of #2239 at 3168418, finding 2)
    if alone and more.get("group") is None and not kept.present_fits(connection, wgs):
        return {"counting": kept.counting(connection, wgs, by=True)}
    found = people.count_people(connection, wgs, state=state, clauses=ticket.clauses(), where=where, chosen=members)
    return {**body, "people": found}


def _asked(query: str | None, tz: str | None, group: str | None = None) -> Asked | None:
    """The parameters `query`, `tz` and `group` of a request, None when it names none of them. A request reaches
    this only while the feature `work_management` is on (`QUERY_PARAMETERS`)."""
    if query is None and tz is None and group is None:
        return None
    zone = days.zone_of(tz)
    parsed = None if query is None else task_query.parse(query)
    return Asked(parsed, zone, None if group is None else task_query.group_field(group))


def _counting(asked: Asked | None) -> Asked | None:
    """`asked` of a counter route or of the org's list: a count has no order, and that list has its own
    (`400 request_invalid` at `/query/order`)."""
    if asked is not None and asked.sort:
        raise HubError("request_invalid", detail={"pointers": ["/query/order"]})
    return asked


def _list(
    context: HubContext, user: UUID, wg: UUID, asked: Asked | None, *, now: datetime, mine: bool = False, **options: Any
) -> dict[str, Any]:
    with context.pool.connection() as connection:
        rights.require(connection, user, rights.WG_READ, wg_id=wg)
        options = {**options, "ticket": _own(connection, user, options["ticket"], mine)}
        if asked is not None:

            def readable() -> list[UUID]:
                return readable_workgroups(connection, cast(UUID, rights.wg_org(connection, wg)), user)

            options = {**options, "where": asked.where(user, now, readable), "sort": asked.sort}
        with task_query.bounded(connection, asked is not None):
            body = read.list_tasks(connection, wg, **options)
            return _with_readers(context, connection, user, body, asked, now=now)


def _with_readers(
    context: HubContext, connection: Any, user: UUID, body: dict[str, Any], asked: Asked | None, *, now: datetime
) -> dict[str, Any]:
    """`body`, a task list, with the `readers` of its rows while `work_management` is on: what depends on the caller
    stands beside the rows, never in them (`agent_hub.tasks.reader`), for the reader's day of the request's `tz` (UTC
    without one)."""
    if context.config.features.enabled(WORK_MANAGEMENT):
        day = reader.Reading(UTC if asked is None else asked.zone, now)
        tasks = [UUID(row["task_id"]) for row in body["tasks"]]
        body["readers"] = reader.readers(connection, user, tasks, day)
    return body


def _filter_id(value: str | None, pointer: str) -> UUID | str | None:
    """A list filter naming an ID or `none` (ADR-107 section 5)."""
    if value is None or value == fields.NONE:
        return value
    return body_id(value, pointer)


@router.get(
    "/v1/workgroups/{wg}/tasks",
    auth="browser",
    right="wg:read",
    read_resource="workgroup.tasks",
    query_features=QUERY_PARAMETERS,
)
async def list_tasks(
    context: Context,
    principal: CurrentPrincipal,
    wg: str,
    *,
    state: str | None = None,
    before: str | None = None,
    limit: str | None = None,
    order: str | None = None,
    status: str | None = None,
    urgency: str | None = None,
    assignee: str | None = None,
    topic: str | None = None,
    overview: str | None = None,
    situation: str | None = None,
    work_state: str | None = None,
    done_today: str | None = None,
    mine: str | None = None,
    query: str | None = None,
    tz: str | None = None,
) -> dict[str, Any]:
    """`query` (while `work_management` is on): the hub part of a query, one more filter of the list beside the
    simple ones; its `order` replaces `order`, which a request then must not name. `tz`: the reader's time zone for
    the days of the query (`_asked`). `done_today` ("Finished today", contracts/changes/DFX-WORK-STATES.md): a time
    zone (`UTC` or a region's zone, as `tz`) - only the tasks closed at or after the start of the reader's day in it,
    the tasks `done_today` of the counters counts for the same zone (`_done_today`)."""
    if state is not None and state not in TASK_STATES:
        raise HubError("request_invalid", detail={"pointers": ["/state"]})
    # `rank` is a value of the route only while `work_management` is on (ADR-906 section 3); off, it is refused like
    # any value the route does not have
    ranked = (read.RANK,) if context.config.features.enabled(WORK_MANAGEMENT) else ()
    if order is not None and order not in (*read.ORDERS, read.URGENCY, *figures.ORDERS, *ranked):
        raise HubError("request_invalid", detail={"pointers": ["/order"]})
    asked = _asked(query, tz)
    if asked is not None and asked.sort and order is not None:
        raise HubError("request_invalid", detail={"pointers": ["/order"]})
    count = parse_count(limit, read.LIST_DEFAULT, 1, read.LIST_MAX)
    user = cast(UUID, principal.principal_id)
    work = functools.partial(_list, mine=_mine(mine))
    now = context.clock()
    ticket = _ticket_filter(
        status, urgency, assignee, topic, overview=overview, situation=situation, work_state=work_state
    )
    options = {
        "state": state,
        "before": before,
        "limit": count,
        "order": order or "created",
        "now": now,
        "ticket": dataclasses.replace(ticket, closed_since=_done_today(done_today, now)),
    }
    return await asyncio.to_thread(work, context, user, path_id(wg), asked, **options)


def _done_today(zone: str | None, now: datetime) -> datetime | None:
    """The list's `done_today`: the start of the reader's day in the zone it names (`days.start_of`, the instant from
    which the counters' `done_today` counts for the same zone; `400 request_invalid` at `/done_today` for a name the
    hub does not take), None without. It is no parameter of `work_management`: the counters' `done_today` is not
    either, and with the feature off they count the UTC day - so a client names `UTC` then."""
    return None if zone is None else days.start_of(days.DAY, now, days.zone_of(zone, "/done_today"))


def _ticket_filter(
    status: str | None,
    urgency: str | None,
    assignee: str | None,
    topic: str | None,
    *,
    overview: str | None,
    situation: str | None = None,
    work_state: str | None = None,
) -> read.TicketFilter:
    """The ticket filters of a query, the overview or situation of the open tasks and the task state of the design
    DFX Work (`400 request_invalid` with the pointer for a value outside its form)."""
    if status is not None:
        fields.check_code(status, fields.STATUSES, "/status")
    if urgency is not None:
        fields.check_code(urgency, fields.URGENCIES, "/urgency")
    if overview is not None:
        fields.check_code(overview, tuple(OVERVIEW), "/overview")
    if situation is not None:
        fields.check_code(situation, tuple(SITUATIONS), "/situation")
    if work_state is not None:
        fields.check_code(work_state, WORK_STATES, "/work_state")
    return read.TicketFilter(
        status=status,
        urgency=urgency,
        assignee=_filter_id(assignee, "/assignee"),
        topic=_filter_id(topic, "/topic"),
        overview=overview,
        situation=situation,
        work_state=work_state,
    )


def _asked_counts(context: HubContext, user: UUID, asked: Asked | None, readable: list[UUID]) -> dict[str, Any]:
    """The options of `read.count_tasks` for what a counter request asks with the query language (none without), and
    `today`, the start of the reader's day in the request's `tz` (UTC without one, `agent_hub.tasks.days`), from which
    `done_today` counts the closed tasks. The counters' statement reads the condition with its derived sources joined
    (`joined`); `where`, the same condition as plain clauses, is the one `people` reads."""
    now = context.clock()
    today = days.start_of(days.DAY, now, UTC if asked is None else asked.zone)
    if asked is None:
        return {"today": today}
    return {
        "where": asked.where(user, now, lambda: readable),
        "joined": asked.joined(user, now, readable),
        "group": asked.group,
        "today": today,
    }


def _counts(
    context: HubContext,
    user: UUID,
    org: UUID,
    *,
    wg: UUID | None,
    state: str | None,
    ticket: read.TicketFilter,
    asked: Asked | None = None,
    by_person: bool = False,
    members: list[UUID] | None = None,
    mine: bool = False,
) -> dict[str, Any]:
    with context.pool.connection() as connection:
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
        readable = readable_workgroups(connection, org, user)
        if wg is not None and wg not in readable:
            raise HubError("not_found")
        ticket = _own(connection, user, ticket, mine)
        more = _asked_counts(context, user, asked, readable)
        counted = readable if wg is None else [wg]
        with task_query.bounded(connection, asked is not None):
            body = read.count_tasks(connection, counted, state=state, ticket=ticket, **more)
            if not by_person:
                return body
            return _with_people(connection, body, counted, state=state, ticket=ticket, more=more, members=members)


@router.get(
    "/v1/orgs/{org}/tasks/counts",
    auth="browser",
    right="org:member",
    read_resource="org.tasks.counts",
    query_features=ORG_COUNT_PARAMETERS,
)
async def task_counts(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    wg: str | None = None,
    state: str | None = None,
    status: str | None = None,
    urgency: str | None = None,
    assignee: str | None = None,
    topic: str | None = None,
    overview: str | None = None,
    situation: str | None = None,
    work_state: str | None = None,
    mine: str | None = None,
    query: str | None = None,
    tz: str | None = None,
    group: str | None = None,
    people: str | None = None,
    members: str | None = None,
) -> dict[str, Any]:
    """The counters of the task dashboard (ADR-108 section 1) over the readable workgroups of the org. While
    `work_management` is on: `query` is the hub part of a query, one more filter of every counter; `tz` the reader's
    time zone for its days; `group` a hub field of the query language, and the answer then holds `groups`, the count
    of the result per value of it (`_asked`); `people=1` adds `people`, the open tasks per responsible person
    (`agent_hub.tasks.people`), with `members` only of these people."""
    if state is not None and state not in TASK_STATES:
        raise HubError("request_invalid", detail={"pointers": ["/state"]})
    ticket = _ticket_filter(
        status, urgency, assignee, topic, overview=overview, situation=situation, work_state=work_state
    )
    chosen = None if wg is None else body_id(wg, "/wg")
    user = cast(UUID, principal.principal_id)
    asked = _counting(_asked(query, tz, group))
    by_person, shown = _people(people), chosen_ids(members, "/members")
    if shown is not None and (not by_person or any((assignee, topic, mine, query, group))):
        # `members` chooses among `people`, and only where the kept counts answer them (`_with_people`): with one of
        # these the hub reads every task (inventory V67)
        raise HubError("request_invalid", detail={"pointers": ["/members"]})
    work = functools.partial(
        _counts,
        wg=chosen,
        state=state,
        ticket=ticket,
        asked=asked,
        by_person=by_person,
        members=shown,
        mine=_mine(mine),
    )
    return await asyncio.to_thread(work, context, user, path_id(org))


def _counts_status(context: HubContext, user: UUID, org: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection:
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
        return kept.status(connection, readable_workgroups(connection, org, user))


@router.get(
    "/v1/orgs/{org}/tasks/counts/status",
    auth="browser",
    right="org:member",
    read_resource="org.tasks.counts.status",
)
async def task_counts_status(context: Context, principal: CurrentPrincipal, org: str) -> dict[str, Any]:
    """The state of the counts the hub keeps for the counters (ADR-108 section 1b, `agent_hub.tasks.kept.status`): the
    job's, and that of each workgroup of the org the caller reads - `building` while the job counts it, `ready` after.
    Meanwhile a counter request the kept counts serve reads every task of its workgroups only while they hold at most
    `kept.PRESENT_MAX` tasks, and above that answers `counting` instead of figures (`read.count_tasks`)."""
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_counts_status, context, user, path_id(org))


EXCLUDED_MAX = 100
"""The organizations one `GET /v1/me/tasks/counts` leaves out at most (`exclude_org`, repeated): the ones a client
does not list (an unverified log, or one a saved view did not choose); a client that lists every org of the user
names none."""


def _excluded(exclude_org: list[str] | None) -> set[UUID]:
    """The organizations of the repeated `exclude_org` (`request_invalid` at `/exclude_org` for a malformed ID or more
    than `EXCLUDED_MAX`)."""
    found = exclude_org or []
    if len(found) > EXCLUDED_MAX:
        raise HubError("request_invalid", detail={"pointers": ["/exclude_org"]})
    return {body_id(value, "/exclude_org") for value in found}


WG_MAX = 100
"""The workgroups one `GET /v1/me/tasks/counts` counts and one `GET /v1/orgs/{org}/tasks` lists at most (`wg`,
repeated): the workgroups a dashboard view chose, of one or several orgs (ADR-455 section 6)."""


def _chosen(wg: list[str] | None, excluded: set[UUID]) -> set[UUID] | None:
    """The workgroups of the repeated `wg`, None without (`request_invalid` at `/wg` for a malformed ID, more than
    `WG_MAX` or together with `exclude_org`)."""
    if wg is None:
        return None
    if len(wg) > WG_MAX or excluded:
        raise HubError("request_invalid", detail={"pointers": ["/wg"]})
    return {body_id(value, "/wg") for value in wg}


def _org_list(
    context: HubContext,
    user: UUID,
    org: UUID,
    *,
    chosen: set[UUID] | None,
    ticket: read.TicketFilter,
    mine: bool,
    asked: Asked | None,
    now: datetime,
    **options: Any,
) -> dict[str, Any]:
    with context.pool.connection() as connection:
        # one snapshot for every page: the rights are read before the tasks, a query may read the records before the
        # list, and a later page may be a statement of its own beside the total (`read.list_org_tasks`)
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
        readable = readable_workgroups(connection, org, user)
        # a chosen workgroup the caller cannot read is not found, as on the counters' route of the org
        if chosen is not None and not chosen <= set(readable):
            raise HubError("not_found")
        listed = readable if chosen is None else [wg for wg in readable if wg in chosen]
        ticket = _own(connection, user, ticket, mine)
        with task_query.bounded(connection, asked is not None):
            joined, required = read.NO_JOINED_CONDITION, None
            if asked is not None:
                lists = asked.lists(connection, user, now, readable)
                joined = asked.joined(user, now, readable, lists)
                required = asked.required(user, now, readable, lists)
            body = read.list_org_tasks(
                connection, org, listed, ticket=ticket, joined=joined, required=required, **options
            )
            return _with_readers(context, connection, user, body, asked, now=now)


@router.get(
    "/v1/orgs/{org}/tasks",
    auth="browser",
    right="org:member",
    read_resource="org.tasks",
    query_features=QUERY_PARAMETERS,
)
async def list_org_tasks(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    wg: Annotated[list[str] | None, Query()] = None,
    state: str | None = None,
    before: str | None = None,
    limit: str | None = None,
    status: str | None = None,
    urgency: str | None = None,
    assignee: str | None = None,
    topic: str | None = None,
    overview: str | None = None,
    situation: str | None = None,
    work_state: str | None = None,
    done_today: str | None = None,
    mine: str | None = None,
    query: str | None = None,
    tz: str | None = None,
) -> dict[str, Any]:
    """The tasks of every workgroup of the org the caller reads, or of the readable ones `wg` names (repeated, at most
    `WG_MAX`), in one list by the latest activity with the bounded `total` of its filters (`read.list_org_tasks`): a
    client pages one list instead of merging one per workgroup. The filters are those of the list of one workgroup
    (`list_tasks`); the list has this one order, so a `query` with an order is refused (`_counting`)."""
    if state is not None and state not in TASK_STATES:
        raise HubError("request_invalid", detail={"pointers": ["/state"]})
    now = context.clock()
    ticket = _ticket_filter(
        status, urgency, assignee, topic, overview=overview, situation=situation, work_state=work_state
    )
    work = functools.partial(
        _org_list,
        chosen=_chosen(wg, set()),
        state=state,
        before=before,
        limit=_count(limit, read.LIST_DEFAULT, 1, read.LIST_MAX),
        ticket=dataclasses.replace(ticket, closed_since=_done_today(done_today, now)),
        mine=_mine(mine),
        asked=_counting(_asked(query, tz)),
        now=now,
    )
    return await asyncio.to_thread(work, context, cast(UUID, principal.principal_id), path_id(org))


def _counts_across(
    context: HubContext,
    user: UUID,
    *,
    excluded: set[UUID],
    chosen: set[UUID] | None,
    state: str | None,
    ticket: read.TicketFilter,
    asked: Asked | None = None,
    by_person: bool = False,
    mine: bool = False,
) -> dict[str, Any]:
    with context.pool.connection() as connection:
        ticket = _own(connection, user, ticket, mine)
        members = [found.id for found in member_orgs(connection, user) if found.id not in excluded]
        readable = [wg for org in members for wg in readable_workgroups(connection, org, user)]
        more = _asked_counts(context, user, asked, readable)
        # a chosen workgroup the caller cannot read (or of an org it is no member of) is not found, as on the org route
        if chosen is not None and not chosen <= set(readable):
            raise HubError("not_found")
        counted = readable if chosen is None else [wg for wg in readable if wg in chosen]
        with task_query.bounded(connection, asked is not None):
            body = read.count_tasks(connection, counted, state=state, ticket=ticket, **more)
            if not by_person:
                return body
            return _with_people(connection, body, counted, state=state, ticket=ticket, more=more)


@router.get(
    "/v1/me/tasks/counts",
    auth="browser",
    right="user",
    read_resource="me.tasks.counts",
    query_features=COUNT_PARAMETERS,
)
async def task_counts_across(
    context: Context,
    principal: CurrentPrincipal,
    *,
    exclude_org: Annotated[list[str] | None, Query()] = None,
    wg: Annotated[list[str] | None, Query()] = None,
    state: str | None = None,
    status: str | None = None,
    urgency: str | None = None,
    assignee: str | None = None,
    topic: str | None = None,
    overview: str | None = None,
    situation: str | None = None,
    work_state: str | None = None,
    mine: str | None = None,
    query: str | None = None,
    tz: str | None = None,
    group: str | None = None,
    people: str | None = None,
) -> dict[str, Any]:
    """The counters of the task dashboard over the readable workgroups of every org of the caller except those
    `exclude_org` names (the orgs a client does not list), or over the readable workgroups `wg` names (the ones a
    dashboard view chose) - E-58: the hub counts them once instead of each client summing one answer per org or
    workgroup. `query`, `tz`, `group` and `people` as on the org route (`task_counts`)."""
    excluded = _excluded(exclude_org)
    chosen = _chosen(wg, excluded)
    if state is not None and state not in TASK_STATES:
        raise HubError("request_invalid", detail={"pointers": ["/state"]})
    ticket = _ticket_filter(
        status, urgency, assignee, topic, overview=overview, situation=situation, work_state=work_state
    )
    user = cast(UUID, principal.principal_id)
    asked = _counting(_asked(query, tz, group))
    by_person = _people(people)
    work = functools.partial(
        _counts_across,
        excluded=excluded,
        chosen=chosen,
        state=state,
        ticket=ticket,
        asked=asked,
        by_person=by_person,
        mine=_mine(mine),
    )
    return await asyncio.to_thread(work, context, user)


def _task(context: HubContext, user: UUID, task: UUID, tz: str | None = None) -> dict[str, Any]:
    with context.pool.connection() as connection:
        found = connection.execute("SELECT wg_id FROM hub.task WHERE id = %s", (task,)).fetchone()
        if found is None:
            raise HubError("not_found")
        rights.require(connection, user, rights.TASK_READ, wg_id=found[0])
        body = read.get_task(connection, task, context.clock())
        if context.config.features.enabled(WORK_MANAGEMENT):
            body["reader"] = reader.readers(connection, user, [task], reader.reading(tz, context.clock()))[0]
        if context.config.features.enabled(URGENCY_QUOTA_PAUSE):
            body["urgency_hold"] = read.urgency_hold(connection, task, context.clock())
        return body


@router.get(
    "/v1/tasks/{task}", auth="browser", right="task:read", read_resource="task", query_features=reader.PARAMETERS
)
async def get_task(
    context: Context, principal: CurrentPrincipal, task: str, *, tz: str | None = None
) -> dict[str, Any]:
    """`tz` (while `work_management` is on): the reader's time zone for the day of `reader` (`agent_hub.tasks.reader`;
    checked before the task is looked up, so an unknown name is refused alike for every task)."""
    user = cast(UUID, principal.principal_id)
    if tz is not None:
        days.zone_of(tz)
    return await asyncio.to_thread(_task, context, user, path_id(task), tz)


def _part(
    context: HubContext, user: UUID, task: UUID, read_part: Callable[[Any, UUID], dict[str, Any]]
) -> dict[str, Any]:
    """`read_part(connection, wg)` of a task the user reads, from one snapshot with its total."""

    def work(connection: Any) -> dict[str, Any]:
        found = connection.execute("SELECT wg_id FROM hub.task WHERE id = %s", (task,)).fetchone()
        if found is None:
            raise HubError("not_found")
        rights.require(connection, user, rights.TASK_READ, wg_id=found[0])
        return read_part(connection, found[0])

    return snapshot.read(context.pool, work)


@router.get("/v1/tasks/{task}/history", auth="browser", right="task:read", read_resource="task.history")
async def get_task_history(
    context: Context, principal: CurrentPrincipal, task: str, *, before: str | None = None, limit: str | None = None
) -> dict[str, Any]:
    user, task_id = cast(UUID, principal.principal_id), path_id(task)
    window = paging.page(before, limit, history.entry_key)
    return await asyncio.to_thread(
        _part, context, user, task_id, lambda connection, wg: history.page(connection, task_id, wg, user, window)
    )


@router.get("/v1/tasks/{task}/people", auth="browser", right="task:read", read_resource="task.people")
async def get_task_people(
    context: Context, principal: CurrentPrincipal, task: str, *, before: str | None = None, limit: str | None = None
) -> dict[str, Any]:
    user, task_id = cast(UUID, principal.principal_id), path_id(task)
    window = paging.page(before, limit, persons.place_key)
    return await asyncio.to_thread(
        _part, context, user, task_id, lambda connection, _wg: persons.page(connection, task_id, window)
    )


@router.post("/v1/tasks/{task}/prompts", auth="browser", right="task:write")
async def post_prompt(context: Context, principal: CurrentPrincipal, task: str, body: PromptRequest) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    write = functools.partial(service.add_prompt, author=actor(principal).id, running_only=body.running_only)
    return await asyncio.to_thread(_run, context, write, user, path_id(task), body.event)


@router.post("/v1/tasks/{task}/close", auth="browser", right="task:write")
async def close_task(context: Context, principal: CurrentPrincipal, task: str, body: CloseRequest) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    close = functools.partial(service.close, unprompted=body.unprompted)
    return await asyncio.to_thread(_run, context, close, user, path_id(task))


def _outcomes(context: HubContext, device: UUID, items: list[completion.Item]) -> dict[str, Any]:
    """`POST /v1/device/pr-outcomes` in one transaction (`agent_hub.tasks.completion`); after its commit the states and
    figures of the links it changed (`linkstates.store_report`), then its effects, whose frames let a client read."""
    scheduler_signals.bind(context)
    scheduler_settings.bind(context.config)
    now, effects = context.clock(), Effects()
    reported: completion.Reported = {}
    with context.pool.connection() as connection, connection.transaction():
        view = device_view_read(connection, device, context.config.platform_root_key)
        body = completion.report(
            connection,
            view,
            device,
            items,
            now=now,
            effects=effects,
            root_key=context.config.platform_root_key,
            booking=context.config.features.enabled(PR_OUTCOMES_BOOK),
            reported=reported,
        )
    if reported:
        created_pulls.wake()  # where the hub cannot read the repository, the outcome ends the kept pull request
        outside_hold.wake()  # the `off` of a merged link holds nothing any more
    linkstates.store_report(context.pool, reported, now=now, online=context.config.device_online_seconds)
    effects.flush()
    for wg_id, outcomes in reported.items():
        for (epoch, tag), ended in outcomes.items():
            if ended:
                completion.link_ended(wg_id, epoch, tag)
    return body


@router.post("/v1/device/pr-outcomes", auth="device", right="device:session")
async def post_pr_outcomes(context: Context, principal: ActiveDevice, body: OutcomesRequest) -> dict[str, Any]:
    items = [
        completion.Item(
            item.session_id,
            item.epoch,
            item.tag,
            item.outcome,
            _outcome_time(item.at, index),
            None if item.reviews is None else obligations.Facts(item.reviews.review1, item.reviews.review2),
            None if item.instructed is None else body_id(item.instructed, f"/items/{index}/instructed"),
            None if item.pull is None else (item.pull.repo, item.pull.number),
        )
        for index, item in enumerate(body.items)
    ]
    device = device_id(principal)
    return await turns.WRITERS.run(lambda: _outcomes(context, device, items))  # it takes the audit lock


@router.get("/v1/tasks/{task}/queue", auth="browser", right="task:read", read_resource="task.queue")
async def get_queue(
    context: Context, principal: CurrentPrincipal, task: str, *, after: str | None = None, limit: str | None = None
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    behind = _count(after, 0, 0, MAX_SEQ)
    count = None if limit is None else _count(limit, queue.PAGE_MAX, 1, queue.PAGE_MAX)
    work = functools.partial(queue.read_queue, after=behind, limit=count)
    return await asyncio.to_thread(work, context, user, path_id(task))


@router.post("/v1/tasks/{task}/prompts/{event}/withdraw", auth="browser", right="task:write")
async def withdraw_prompt(
    context: Context, principal: CurrentPrincipal, task: str, event: str, body: WithdrawRequest
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_run, context, queue.withdraw, user, path_id(task), path_id(event))
