"""Routes of the context checkpoints and pull-request links (03-api.md sections 4.6 and 6.1, ADR-072).

| Route | Right |
|---|---|
| `PUT /v1/device/contexts/{object}/chunks/{index}`, `POST /v1/device/contexts/{object}/commit` | `device:session` |
| `GET /v1/device/contexts/{object}`, `GET /v1/device/contexts/{object}/chunks/{index}` | `device:wg` |
| `POST /v1/device/pr-links` | `device:session` |
| `GET /v1/device/pr-links/{wg}/{epoch}/{tag}` (spec 16 section 18.6) | `device:wg` |
| `GET /v1/device/pr-watch`, `POST /v1/device/pr-watch` (ADR-608, `agent_hub.contexts.watch`) | `device:wg` |
| `POST /v1/device/auto-merge-attempts` (ADR-695 section 10, `agent_hub.automerge.store.settled`) | `device:wg` |
| `GET /v1/tasks/{task}/contexts` | `task:read` |
| `GET /v1/tasks/{task}/logs/{object}`, `GET /v1/tasks/{task}/logs/{object}/chunks/{index}` (KOR-43) | `task:read` |
| `GET /v1/workgroups/{wg}/pr-links/{epoch}/{tag}`, `GET /v1/workgroups/{wg}/pr-links` | `wg:read` |
| `POST /v1/workgroups/{wg}/pr-links`, `DELETE /v1/workgroups/{wg}/pr-links/{epoch}/{tag}` | `wg:write` |
| `POST /v1/workgroups/{wg}/pr-links/same` (`agent_hub.contexts.same`) | `wg:write` |
| `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/assignee` (`store.set_assignee`) | `task:write` |
| `POST /v1/workgroups/{wg}/pr-links/pulls` (ADR-1316 D-2, `agent_hub.pulls.linked.named_by_member`) | `wg:write` |
| `POST /v1/device/pr-involvement` (ADR-650, `agent_hub.contexts.involvement`) | `device:session` |
| `GET /v1/device/core-local-ci/{owner}/{name}/{number}` (records, `agent_hub.records.device_local_ci`) | `device:wg` |
| `GET /v1/device/core-repos` (ADR-1137 section 6, ADR-1316 D-2, `agent_hub.pulls.tasks.device_list`) | `device:wg` |
| `GET /v1/device/core-pulls/{owner}/{name}/{number}` (ADR-1417 addendum, `agent_hub.pulls.device_pull`) | `device:wg` |
| `GET /v1/device/core-reviews/{owner}/{name}/{head}` (records, `agent_hub.pulls.device_reviews`) | `device:wg` |
| `GET /v1/device/core-writer/{owner}/{name}` (HOT-33 addendum, `agent_hub.pulls.device_writer`) | `device:wg` |
| `GET /v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}` (ADR-650) | `wg:read` |
| `POST /v1/workgroups/{wg}/pr-involvement` (ADR-650) | `wg:write` |
| `GET /v1/me/pr-involvement` (ADR-930, `agent_hub.contexts.who`) | `user` (and `wg:read` per named workgroup) |
| `POST /v1/me/pr-involvement` (LISTS-TOOK-PART-MADE, the same) | `user` (and `wg:read` per named workgroup) |

The rules live in `agent_hub.contexts.store`; a chunk refused for a quota is audited (`session.context_refused`) in a
transaction of its own after the refused one was rolled back. A malformed path ID, index, epoch or tag names nothing
(`404 not_found`); a malformed query parameter of the list is `400 request_invalid` with its pointer. A new link of a
person answers `201`, one that exists already `200`. Browser routes are open to the user's agent like every browser
route (ADR-056, `agent_hub.agents.scope`). The three routes that change links send, after the commit, the `task` frame
of the task with its link counts and "no PR" mark (`store.mark_frame`, contracts/changes/PR-LINKS.md, DRAFT-PR.md).
A chunk upload carries up to 2 MiB of ciphertext as b64u, so it may use the batch body limit (4 MiB). Device routes
read the device's view from the verified logs (`agent_hub.device.access`) in their transaction.
"""

from __future__ import annotations

import asyncio
import functools
import re
from collections.abc import Callable
from contextlib import nullcontext
from datetime import datetime
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from fastapi import Query, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from agent_hub import features, github_access
from agent_hub.audit import turns
from agent_hub.audit.chain import StoredAudit
from agent_hub.audit.readwait import Waiting
from agent_hub.audit.recorder import unchanged
from agent_hub.automerge import asked as merge_asked
from agent_hub.automerge import hubdecide, metrics
from agent_hub.automerge import store as automerge
from agent_hub.automerge.models import ReportModel
from agent_hub.cicontrol import waits
from agent_hub.contexts import ci_runs, involvement, linkstates, same, store, took_part, watch, who
from agent_hub.crypto.encoding import b64u_decode, parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.db import snapshot
from agent_hub.db.pool import transaction
from agent_hub.db.whole import whole_results
from agent_hub.device.access import DeviceView, device_view, device_view_read
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.events import paging, views
from agent_hub.events.routes import parse_count
from agent_hub.http import writelog
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import EVENT_BATCH_BYTES, HubRouter
from agent_hub.orgs import rights
from agent_hub.pulls import age as pull_age
from agent_hub.pulls import core_repos, device_pull, device_reviews, device_writer, linked, tasks
from agent_hub.pulls import routes as pull_routes
from agent_hub.pulls.covered import created as created_pulls
from agent_hub.records import contained, device_local_ci, kinds, outside, outside_hold
from agent_hub.scheduler import settings as scheduler_settings
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.sessions.effects import Effects
from agent_hub.workgroups.routes import path_id

router = HubRouter()
INDEX_RE = re.compile(r"0|[1-9][0-9]{0,5}")
EPOCH_RE = re.compile(r"[1-9][0-9]{0,9}")
TAG_RE = re.compile(r"[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]")
MAX_EPOCH = 2**31 - 1
MAX_SAFE = 2**53 - 1
LIST_MAX = 1000
UUID7_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
CURSOR_RE = re.compile(r"[A-Za-z0-9_-]{1,256}")
STATE_RE = re.compile("open|obligation|unknown")
"""`state` of `GET /v1/workgroups/{wg}/pr-links`: `open` and `unknown` list the links with that stored state
(`agent_hub.contexts.linkstates`; without `task` the counted link of each pull request only), `obligation` the links
whose merge left an obligation open (ADR-1153); absent lists every link."""
Uuid7 = Annotated[str, StringConstraints(pattern=f"^{UUID7_RE.pattern}$")]
Tag = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]$")]
Sealed = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{378}[AEIMQUYcgkosw048]$")]
"""b64u of the 284 bytes of a sealed link body (04-crypto.md section 4.11a)."""
Notice = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,24000}$")]
"""b64u of a sealed conflict notice (04-crypto.md section 4.11b; its exact length is the device's)."""


class ChunkRequest(BaseModel):
    """Body of `PUT /v1/device/contexts/{object}/chunks/{index}`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    session_id: Uuid7
    ct: str
    kind: Literal["context"] = "context"
    """Only a checkpoint: the hub stores no log and no workspace copy (owner decision of 2026-12-12, ADR-080 and
    ADR-631 addenda); `log` and `workspace` are refused `400 request_invalid` at `/kind`."""
    size: int | None = Field(default=None, ge=1, le=MAX_SAFE)
    """The sealed bytes of the whole object (its manifest's `size`): an object declared above its limit is refused at
    its first chunk (`store.put_chunk`)."""


class CommitRequest(BaseModel):
    """Body of `POST /v1/device/contexts/{object}/commit` (the manifest is checked by the crypto layer)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    manifest: dict[str, Any]
    sig: str = Field(max_length=128)


class Place(BaseModel):
    """One tag of a pull request under one epoch of the workgroup (`aliases`, `POST .../pr-links/same`)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    epoch: int = Field(ge=1, le=MAX_EPOCH)
    tag: Tag


Aliases = Annotated[list[Place], Field(max_length=same.ALIASES_MAX)]
"""The tags of the same pull request under the workgroup's other epochs the device holds (`same.record`,
contracts/changes/PR-LINK-SAME.md)."""


def _tags(places: list[Place] | None, pointer: str, *, epoch: int | None = None) -> list[tuple[int, str]]:
    """The tags of one pull request: at most one per epoch, since a pull request has one tag under each key (`400
    request_invalid` at `pointer` otherwise; `epoch` the epoch of the request's own tag)."""
    found = [(place.epoch, place.tag) for place in places or ()]
    epochs = [found_epoch for found_epoch, _tag in found] + ([] if epoch is None else [epoch])
    if len(set(epochs)) != len(epochs):
        raise HubError("request_invalid", detail={"pointers": [pointer]})
    return found


class PrLinkRequest(BaseModel):
    """Body of `POST /v1/device/pr-links`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    session_id: Uuid7
    epoch: int = Field(ge=1, le=MAX_EPOCH)
    tag: Tag
    sealed: Sealed | None = None
    aliases: Aliases | None = None


class SameRequest(BaseModel):
    """Body of `POST /v1/workgroups/{wg}/pr-links/same`: the tags of one pull request under the workgroup's epochs."""

    model_config = ConfigDict(extra="forbid", strict=True)
    places: list[Place] = Field(min_length=2, max_length=same.PLACES_MAX)


class WatchPull(BaseModel):
    """`pull` of an item of `POST /v1/device/pr-watch`: the link's pull request of a core repository in the clear
    (`agent_hub.contexts.watch`, "The state from the hub's reader"; ADR-1137 section 6)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    repo: Annotated[str, StringConstraints(pattern=f"^{core_repos.REPO_RE.pattern}$")]
    number: int = Field(ge=1, le=MAX_EPOCH)
    text_mark: Annotated[str, StringConstraints(pattern="^[0-9a-f]{64}$")] | None = None
    head_sha: Annotated[str, StringConstraints(pattern="^[0-9a-f]{40}$")] | None = None
    """The head the device read the state on, named once the assignment says `pull_heads`."""


class WatchItem(BaseModel):
    """One item of `POST /v1/device/pr-watch` (`agent_hub.contexts.watch`)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    wg_id: Uuid7
    epoch: int = Field(ge=1, le=MAX_EPOCH)
    tag: Tag
    state: Literal["clean", "conflict", "checking", "merged", "closed"]
    conflict_key: Tag | None = None
    told_session_id: Uuid7 | None = None
    notice: Notice | None = None
    auto_merge: ReportModel | None = None
    reason: watch.DeviceReason | None = None
    text: list[watch.TextCode] | None = Field(default=None, max_length=len(watch.TEXT_CODES))
    pull: WatchPull | None = None
    reminded: str | None = None
    """The time the assignment's `remind` named (`agent_hub.crypto.encoding.format_time`)."""


class WatchRequest(BaseModel):
    """Body of `POST /v1/device/pr-watch`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    items: list[WatchItem] = Field(min_length=1, max_length=watch.ITEMS_MAX)


class AttemptsRequest(BaseModel):
    """Body of `POST /v1/device/auto-merge-attempts` (`agent_hub.automerge.store.settled`)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    ids: list[Uuid7] = Field(min_length=1, max_length=watch.ITEMS_MAX)


class LinkRequest(BaseModel):
    """Body of `POST /v1/workgroups/{wg}/pr-links`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    epoch: int = Field(ge=1, le=MAX_EPOCH)
    tag: Tag
    sealed: Sealed
    task_id: Uuid7


class AssigneeRequest(BaseModel):
    """Body of `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/assignee`: the responsible person of the link, null for
    the responsible person of its task (`store.set_assignee`)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    assignee_id: Uuid7 | None


class NamingItem(BaseModel):
    """One item of `POST /v1/workgroups/{wg}/pr-links/pulls`: a link's key and its pull request in the clear."""

    model_config = ConfigDict(extra="forbid", strict=True)
    epoch: int = Field(ge=1, le=MAX_EPOCH)
    tag: Tag
    repo: Annotated[str, StringConstraints(pattern=f"^{core_repos.REPO_RE.pattern}$")]
    number: int = Field(ge=1, le=MAX_EPOCH)


class NamingRequest(BaseModel):
    """Body of `POST /v1/workgroups/{wg}/pr-links/pulls` (ADR-1316 D-2, `agent_hub.pulls.linked.named_by_member`)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    items: list[NamingItem] = Field(min_length=1, max_length=linked.NAMES_MAX)


DeviceRole = Literal[
    "created",
    "adopted",
    "pushed",
    "rebased",
    "resolved_conflicts",
    "commented",
    "reviewed",
    "updated",
    "merged",
    "read",
]


class PullRef(BaseModel):
    """`pull` of `POST /v1/device/pr-involvement`: the pull request of a core repository in the clear (ADR-1137
    section 6)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    repo: Annotated[str, StringConstraints(pattern=f"^{core_repos.REPO_RE.pattern}$")]
    number: int = Field(ge=1, le=MAX_EPOCH)
    head_sha: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}([0-9a-f]{24})?$")] | None = None
    """The head of a pull request outside the core repositories, for `created`, `adopted`, `pushed` and `rebased` only
    (another role is refused at `/pull/head_sha`), while the hub publishes `all_repositories`
    (`agent_hub.records.outside`; with the switch off again the route drops such a `pull`)."""
    id: int | None = Field(default=None, ge=1, le=MAX_SAFE)
    """GitHub's ID of the pull request a creation or adoption created or took over (`result.id` of
    `github.create_pull_request`), for `created` and `adopted` only (another role is refused at `/pull/id`): kept with
    the task link of a core repository, so a later incarnation of the repository under the same name does not inherit
    the creation by that ID while the hub holds the present pull request's ID
    (`agent_hub.automerge.admins.creation_counts`, ADR-695 addenda of 2026-12-31 and 2027-01-02); absent from an older
    device."""


class InvolvementRequest(BaseModel):
    """Body of `POST /v1/device/pr-involvement` (ADR-650; `pull` ADR-1137 section 6)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    session_id: Uuid7
    operation_id: Uuid7
    epoch: int = Field(ge=1, le=MAX_EPOCH)
    tag: Tag
    role: DeviceRole
    sealed: Sealed
    pull: PullRef | None = None
    aliases: Aliases | None = None
    release: bool = False
    """The device's CI controller opened the pull request (ADR-4675): only with the role `created` and a `pull` with
    its head, and only while the hub keeps pull requests outside the core repositories (`_release`)."""


class AskRequest(BaseModel):
    """Body of `POST /v1/workgroups/{wg}/pr-involvement` (ADR-650)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    id: Uuid7
    epoch: int = Field(ge=1, le=MAX_EPOCH)
    tag: Tag
    sealed: Sealed
    task_id: Uuid7
    role: Literal["asked"]


class WhoRequest(BaseModel):
    """Body of `POST /v1/me/pr-involvement` (LISTS-TOOK-PART-MADE; `sort` and `limit` 0 LISTS-TOOK-PART-SORT)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    at: list[str] = Field(min_length=1, max_length=who.PLACES_POSTED)
    before: str | None = None
    limit: int = Field(default=took_part.PAGE_DEFAULT, ge=0, le=took_part.PAGE_MAX)
    made: bool = False
    sort: Literal["newest", "oldest"] = "newest"


def _number(text: str, pattern: re.Pattern[str]) -> int:
    """A path number; anything else names nothing (`404 not_found`)."""
    if pattern.fullmatch(text) is None:
        raise HubError("not_found")
    return int(text)


def _limits(context: HubContext) -> store.Limits:
    config = context.config
    return store.Limits(
        max_object_bytes=config.context_max_object_bytes,
        org_bytes=config.context_org_bytes,
        keep=config.context_keep,
    )


async def _device_work[T](
    context: HubContext,
    principal: Any,
    work: Callable[[Any, DeviceView, UUID], T],
    *,
    read: bool = False,
    audits: bool = False,
    then: Callable[[T], None] | None = None,
) -> T:
    """`work(connection, view, device)` in one transaction of a worker thread (repeatable read for reads). Work that
    takes the audit lock (`audits`) waits for its turn first, without a thread and a connection
    (`agent_hub.audit.turns.WRITERS`). `then(answer)` is what follows its commit, such as its frames and wakes: that
    work runs to its end also when its request is cancelled, even while it still waits for its turn, and so does
    `then` with it (`agent_hub.audit.turns.kept`)."""
    device = device_id(principal)
    root = context.config.platform_root_key

    def run() -> T:
        with context.pool.connection() as connection, connection.transaction():
            if read:
                connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            return work(connection, device_view(connection, device, root), device)

    if not audits and then is None:
        return await asyncio.to_thread(run)

    async def whole() -> T:
        answer = await (turns.WRITERS.run(run) if audits else asyncio.to_thread(run))
        if then is not None:
            then(answer)
        return answer

    return await turns.kept(whole())


async def _device_read[T](
    context: HubContext, principal: Any, work: Callable[[Any, DeviceView, UUID], T], *, whole: bool = False
) -> T:
    """`work(connection, view, device)` of a device's read of the pull request records (core-pulls, core-reviews) and of
    its conflict watch (pr-watch) in one worker thread, each statement on its own (autocommit), ADR-1191: no `BEGIN`,
    isolation level and `COMMIT` around statements that each read one consistent snapshot - the view in one statement
    (`access.device_view_read`), then the work's own. Those of the records read their facts in one statement; the
    conflict watch adds to the links of its first statement what its later ones find for each of them (the auto-merge
    state, a running fix) and the waiting notices, each true at its own moment, as the device's next read finds it.
    Three round trips fewer than `_device_work`, each of which waited for the database and then for the process's
    interpreter again under the hub's load. `whole`: every answer is received in one call (`db.whole.whole_results`),
    for a work whose statements answer many rows."""
    device = device_id(principal)
    root = context.config.platform_root_key

    def run() -> T:
        with context.pool.connection() as connection:
            connection.autocommit = True
            try:
                with whole_results(connection) if whole else nullcontext():
                    return work(connection, device_view_read(connection, device, root), device)
            finally:
                if not connection.closed:
                    connection.autocommit = False

    return await asyncio.to_thread(run)


@router.put(
    "/v1/device/contexts/{object}/chunks/{index}", auth="device", right="device:session", max_body=EVENT_BATCH_BYTES
)
async def put_chunk(
    context: Context, principal: ActiveDevice, object: str, index: str, body: ChunkRequest
) -> dict[str, Any]:
    object_id, number = path_id(object), _number(index, INDEX_RE)
    try:
        ct = b64u_decode(body.ct)
    except CryptoError:
        raise HubError("request_invalid", detail={"pointers": ["/ct"]}) from None
    now, limits = context.clock(), _limits(context)
    try:
        replayed = await _device_work(
            context,
            principal,
            lambda connection, view, device: store.put_chunk(
                connection,
                view,
                device,
                object_id=object_id,
                index=number,
                session_id=body.session_id,
                ct=ct,
                now=now,
                limits=limits,
                size=body.size,
            ),
        )
    except store.QuotaRefused as refused:
        await asyncio.to_thread(_record_refusal, context, device_id(principal), refused, now)
        raise
    return {"replayed": replayed}


def _record_refusal(context: HubContext, device: UUID, refused: store.QuotaRefused, now: datetime) -> None:
    with transaction(context.pool) as connection:
        store.record_refusal(connection, device, refused, now)


@router.post("/v1/device/contexts/{object}/commit", auth="device", right="device:session")
async def post_commit(context: Context, principal: ActiveDevice, object: str, body: CommitRequest) -> dict[str, Any]:
    object_id = path_id(object)
    now, keep = context.clock(), context.config.context_keep
    return await _device_work(
        context,
        principal,
        lambda connection, view, device: store.commit(
            connection,
            view,
            device,
            object_id=object_id,
            manifest_value=body.manifest,
            sig=body.sig,
            now=now,
            keep=keep,
        ),
        audits=True,
    )


@router.get("/v1/device/contexts/{object}", auth="device", right="device:wg", read_resource="device.context")
async def get_object(context: Context, principal: ActiveDevice, object: str) -> dict[str, Any]:
    object_id = path_id(object)
    return await _device_work(
        context,
        principal,
        lambda connection, view, _device: store.get_object(connection, view, object_id),
        read=True,
    )


@router.get(
    "/v1/device/contexts/{object}/chunks/{index}",
    auth="device",
    right="device:wg",
    read_resource="device.context.chunk",
)
async def get_chunk(context: Context, principal: ActiveDevice, object: str, index: str) -> dict[str, Any]:
    object_id, number = path_id(object), _number(index, INDEX_RE)
    return await _device_work(
        context,
        principal,
        lambda connection, view, _device: store.get_chunk(connection, view, object_id, number),
        read=True,
    )


@router.post("/v1/device/pr-links", auth="device", right="device:session")
async def post_pr_link(context: Context, principal: ActiveDevice, body: PrLinkRequest) -> dict[str, Any]:
    now, aliases = context.clock(), _tags(body.aliases, "/aliases", epoch=body.epoch)
    effects = Effects()

    def announce(replayed: bool) -> None:
        effects.flush()
        if not replayed:
            linkstates.wake()  # the new link's state and the total of its task's list
            outside_hold.wake()  # its aliases may have marked links same

    replayed = await _device_work(
        context,
        principal,
        lambda connection, view, device: store.link_pr(
            connection,
            view,
            device,
            session_id=body.session_id,
            epoch=body.epoch,
            tag=body.tag,
            sealed=body.sealed,
            now=now,
            effects=effects,
            aliases=aliases,
        ),
        audits=True,
        then=announce,
    )
    return {"replayed": replayed}


@router.get("/v1/device/pr-links/{wg}/{epoch}/{tag}", auth="device", right="device:wg", read_resource="device.pr_link")
async def get_device_pr_link(
    context: Context, principal: ActiveDevice, wg: str, epoch: str, tag: str
) -> dict[str, Any]:
    wg_id, number, found = _link_path(wg, epoch, tag)
    return await _device_work(
        context,
        principal,
        lambda connection, view, _device: store.device_pr_link(connection, view, wg_id, number, found),
        read=True,
    )


@router.get("/v1/device/pr-watch", auth="device", right="device:wg", read_resource="device.pr_watch")
async def get_pr_watch(context: Context, principal: ActiveDevice) -> dict[str, Any]:
    now, switches, core_org = context.clock(), context.config.features, context.config.core_repos_org
    return await _device_read(
        context,
        principal,
        lambda connection, view, device: watch.assigned(
            connection, view, device, now=now, switches=switches, core_org=core_org
        ),
        whole=True,
    )


def _reminded(index: int, named: str | None) -> datetime | None:
    """The time the item `index` of `POST /v1/device/pr-watch` names as the reminder a session took; any other form than
    the assignment's is refused with its pointer."""
    try:
        return None if named is None else parse_time(named)
    except CryptoError:
        raise HubError("request_invalid", detail={"pointers": [f"/items/{index}/reminded"]}) from None


# 100 items with a sealed notice of 21883 characters each are about 2.2 MB: the batch limit, not the default 1 MiB
@router.post("/v1/device/pr-watch", auth="device", right="device:wg", max_body=EVENT_BATCH_BYTES)
async def post_pr_watch(context: Context, principal: ActiveDevice, body: WatchRequest) -> dict[str, Any]:
    now, effects, online = context.clock(), Effects(), context.config.device_online_seconds
    items = [
        watch.Item(
            item.wg_id,
            item.epoch,
            item.tag,
            item.state,
            item.conflict_key,
            item.told_session_id,
            item.notice,
            None if item.auto_merge is None else item.auto_merge.report(),
            item.reason,
            None if item.text is None else tuple(item.text),
            None if item.pull is None else (item.pull.repo, item.pull.number),
            None if item.pull is None else item.pull.text_mark,
            _reminded(index, item.reminded),
            head=None if item.pull is None else item.pull.head_sha,
        )
        for index, item in enumerate(body.items)
    ]
    core_org = context.config.core_repos_org
    counted: list[str] = []
    acted: list[tuple[tuple[UUID, int], list[str]]] = []
    renamed: set[tuple[UUID, UUID]] = set()
    moved: list[tuple[str, int, str]] = []
    for index, item in enumerate(items):
        if (item.state == "conflict") != (item.conflict_key is not None):
            raise HubError("request_invalid", detail={"pointers": [f"/items/{index}/conflict_key"]})
        if item.state != "conflict" and (item.notice is not None or item.told_session_id is not None):
            raise HubError("request_invalid", detail={"pointers": [f"/items/{index}/state"]})
        if item.reason is not None and item.state not in ("conflict", "checking"):
            raise HubError("request_invalid", detail={"pointers": [f"/items/{index}/reason"]})
        if item.reminded is not None and item.state != "conflict":
            raise HubError("request_invalid", detail={"pointers": [f"/items/{index}/reminded"]})
    # the sessions the report starts are placed by the scheduler's worker right after the answer (`watch._start` with
    # `later`, ADR-2431), with this hub's context as `PUT /v1/tasks/{task}/placement` binds it
    scheduler_signals.bind(context)
    scheduler_settings.bind(context.config)
    row = writelog.guard_row(
        principal,
        method="POST",
        route="/v1/device/pr-watch",
        status=200,
        code="ok",
        path_params={},
        query={},
        at=now,
    )

    def work(connection: Any, view: DeviceView, device: UUID) -> tuple[dict[str, Any], StoredAudit | Waiting | None]:
        found = watch.report(
            connection,
            view,
            device,
            items,
            now=now,
            online_seconds=online,
            effects=effects,
            counted=counted,
            acted=acted,
            renamed=renamed,
            moved=moved,
            core_org=core_org,
            records=kinds.level(context.config.features, "notice"),
        )
        return found, writelog.append_first(connection, context.read_log, row)

    def announce(done: tuple[dict[str, Any], StoredAudit | Waiting | None]) -> None:
        _answer, first = done
        if first is not None:
            context.read_log.opened(first)  # after the commit: a report that is rolled back opens no window
        if renamed or counted or moved or any(frame == watch.FRAME for _to, frame, _data, _wg in effects.frames):
            # what the report changed of a link is in the lists after the next pass: begin it now; the lists' pages
            # learn of a new reason, event or not. A link that moved may show its `off` on a link of any pull request
            named = None if moved else [(UUID(item.wg_id), (item.epoch, item.tag)) for item in items]
            linkstates.wake_to_tell(renamed, named)
        if moved:
            outside_hold.wake()  # an `off` of a link without a name holds only the pull request its watch row says now
        effects.flush()
        for result in counted:
            metrics.count(result)  # after the commit (agent_hub.automerge.metrics)
        hubdecide.wake_writers(counted)
        for pull, events in acted:
            hubdecide.note_end(pull, events)

    answer, _first = await _device_work(context, principal, work, audits=True, then=announce)
    return answer


@router.post("/v1/device/auto-merge-attempts", auth="device", right="device:wg")
async def post_auto_merge_attempts(context: Context, principal: ActiveDevice, body: AttemptsRequest) -> dict[str, Any]:
    """The attempts the hub no longer awaits (`agent_hub.automerge.store.settled`): a read that changes nothing."""
    unchanged()
    ids = [UUID(ident) for ident in body.ids]
    found = await _device_work(context, principal, lambda connection, _view, _dev: automerge.settled(connection, ids))
    return {"settled": found}


def _task_contexts(context: HubContext, user: UUID, task: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection:
        found = connection.execute("SELECT wg_id FROM hub.task WHERE id = %s", (task,)).fetchone()
        if found is None:
            raise HubError("not_found")
        rights.require(connection, user, rights.TASK_READ, wg_id=found[0])
        return store.task_contexts(connection, task, LIST_MAX)


@router.get("/v1/tasks/{task}/contexts", auth="browser", right="task:read", read_resource="task.contexts")
async def get_task_contexts(context: Context, principal: CurrentPrincipal, task: str) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_task_contexts, context, user, path_id(task))


def _named_count(text: str | None, name: str, default: int, maximum: int) -> int:
    """The number of the parameter `name`, 1 to `maximum` (`_count`), else `400 request_invalid` at its pointer."""
    try:
        return _count(text, default, maximum)
    except HubError:
        raise HubError("request_invalid", detail={"pointers": [f"/{name}"]}) from None


def _named_id(text: str | None, name: str) -> UUID | None:
    """The ID of the parameter `name`, else `400 request_invalid` at its pointer."""
    if text is not None and UUID7_RE.fullmatch(text) is None:
        raise HubError("request_invalid", detail={"pointers": [f"/{name}"]})
    return None if text is None else UUID(text)


def _run_place(before: str | None) -> UUID | None:
    """The run a page newest first goes on behind: its ID alone (`400 request_invalid` at `/before` for other text)."""
    return _named_id(before, "before")


def _task_ci_runs(
    context: HubContext,
    user: UUID,
    task: UUID,
    before: str | None,
    *,
    limit: int,
    events: int,
    asked: views.View,
    waiting: waits.Asked,
) -> dict[str, Any]:
    after, oldest = views.id_after(asked, before, _run_place), asked.sort == views.OLDEST

    def work(connection: Any) -> dict[str, Any]:
        found = connection.execute("SELECT wg_id FROM hub.task WHERE id = %s", (task,)).fetchone()
        if found is None:
            raise HubError("not_found")
        rights.require(connection, user, rights.TASK_READ, wg_id=found[0])
        page = ci_runs.task_runs(
            connection, task, found[0], before=after, limit=limit, events=events, oldest=oldest, waiting=waiting
        )
        return {**page, "next_before": asked.id_cursor(page["next_before"])}

    return snapshot.read(context.pool, work)


@router.get("/v1/tasks/{task}/ci-runs", auth="browser", right="task:read", read_resource="task.ci_runs")
async def get_task_ci_runs(
    context: Context,
    principal: CurrentPrincipal,
    task: str,
    *,
    before: str | None = None,
    limit: str | None = None,
    events: str | None = None,
    sort: str | None = None,
    waiting_run: str | None = None,
    waiting_before: str | None = None,
) -> dict[str, Any]:
    """One page of the runs of the platform's own CI of a task (`agent_hub.contexts.ci_runs`), and one of its checks
    that wait for a device (`agent_hub.cicontrol.waits`)."""
    return await asyncio.to_thread(
        _task_ci_runs,
        context,
        cast(UUID, principal.principal_id),
        path_id(task),
        before,
        asked=views.view(sort),
        limit=_named_count(limit, "limit", ci_runs.PAGE_DEFAULT, ci_runs.PAGE_MAX),
        events=_named_count(events, "events", ci_runs.EVENTS_DEFAULT, ci_runs.EVENTS_MAX),
        waiting=waits.Asked(
            run=_named_id(waiting_run, "waiting_run"), before=_named_id(waiting_before, "waiting_before")
        ),
    )


def _task_log(context: HubContext, user: UUID, task: UUID, read: Callable[[Any], dict[str, Any]]) -> dict[str, Any]:
    with context.pool.connection() as connection:
        found = connection.execute("SELECT wg_id FROM hub.task WHERE id = %s", (task,)).fetchone()
        if found is None:
            raise HubError("not_found")
        rights.require(connection, user, rights.TASK_READ, wg_id=found[0])
        return read(connection)


@router.get("/v1/tasks/{task}/logs/{object}", auth="browser", right="task:read", read_resource="task.log")
async def get_task_log(context: Context, principal: CurrentPrincipal, task: str, object: str) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    task_id, object_id = path_id(task), path_id(object)
    return await asyncio.to_thread(
        _task_log, context, user, task_id, lambda connection: store.task_log(connection, task_id, object_id)
    )


@router.get(
    "/v1/tasks/{task}/logs/{object}/chunks/{index}", auth="browser", right="task:read", read_resource="task.log.chunk"
)
async def get_task_log_chunk(
    context: Context, principal: CurrentPrincipal, task: str, object: str, index: str
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    task_id, object_id, number = path_id(task), path_id(object), _number(index, INDEX_RE)
    return await asyncio.to_thread(
        _task_log,
        context,
        user,
        task_id,
        lambda connection: store.task_log_chunk(connection, task_id, object_id, number),
    )


def _pr_link(context: HubContext, user: UUID, wg: UUID, epoch: int, tag: str) -> dict[str, Any]:
    def work(connection: Any) -> dict[str, Any]:
        rights.require(connection, user, rights.WG_READ, wg_id=wg)
        found = store.pr_link(connection, wg, epoch, tag)
        # the stored state and what the platform keeps of the link; the device route of CI-02 answers the row without it
        found.update(store.states(connection, wg, [(epoch, tag)])[(epoch, tag)])
        return found

    return snapshot.read(context.pool, work)  # a link removed between the two reads is not_found, not half a row


def _link_path(wg: str, epoch: str, tag: str) -> tuple[UUID, int, str]:
    wg_id, number = path_id(wg), _number(epoch, EPOCH_RE)
    if number > MAX_EPOCH or TAG_RE.fullmatch(tag) is None:
        raise HubError("not_found")
    return wg_id, number, tag


@router.get(
    "/v1/workgroups/{wg}/pr-links/{epoch}/{tag}", auth="browser", right="wg:read", read_resource="workgroup.pr_link"
)
async def get_pr_link(context: Context, principal: CurrentPrincipal, wg: str, epoch: str, tag: str) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_pr_link, context, user, *_link_path(wg, epoch, tag))


def _query(name: str, value: str | None, pattern: re.Pattern[str]) -> str | None:
    if value is not None and pattern.fullmatch(value) is None:
        raise HubError("request_invalid", detail={"pointers": [f"/{name}"]})
    return value


def _pr_links(
    context: HubContext,
    user: UUID,
    wg: UUID,
    *,
    task: str | None,
    cursor: str | None,
    limit: int,
    choice: store.Choice,
    total: bool,
    people: int | None,
) -> dict[str, Any]:
    def work(connection: Any) -> dict[str, Any]:
        rights.require(connection, user, rights.WG_READ, wg_id=wg)
        return store.list_links(
            connection,
            wg,
            task_id=None if task is None else UUID(task),
            cursor=cursor,
            limit=limit,
            choice=choice,
            by_person=_by_person(context),
            open_people_too=context.config.features.enabled(features.PULLS_ONE_PAGE),
            total=total,
            first_people=people,
        )

    return snapshot.read(context.pool, work)  # the rows and the figures of one pass of the job


def _one_of(name: str, value: str | None, allowed: tuple[str, ...]) -> str | None:
    """A query parameter that takes one of `allowed`; any other value is `400 request_invalid` at its name."""
    if value is not None and value not in allowed:
        raise HubError("request_invalid", detail={"pointers": [f"/{name}"]})
    return value


def _count(text: str | None, default: int, maximum: int) -> int:
    """A count of a query from 1 to `maximum` (`parse_count`), with its length bounded first: Python does not convert a
    text of thousands of digits."""
    if text is not None and len(text) > len(str(maximum)):
        raise HubError("request_invalid")
    return parse_count(text, default, 1, maximum)


def _people(value: str | None) -> int | None:
    """The query `people`, from 1 to `store.PEOPLE_MAX`, else `400 request_invalid` at `/people`; None without it."""
    if value is None:
        return None
    return _named_count(value, "people", store.PEOPLE_MAX, store.PEOPLE_MAX)


def _by_person(context: HubContext) -> bool:
    """Whether the responsible person of the links and `stale_people` are answered (the feature
    `pulls_stale_by_person`, contracts/changes/PR-STALE-BY-PERSON.md); off, the hub answers as before."""
    return context.config.features.enabled(features.PULLS_STALE_BY_PERSON)


@router.get(
    "/v1/workgroups/{wg}/pr-links",
    auth="browser",
    right="wg:read",
    read_resource="workgroup.pr_links",
    query_features={"person": features.PULLS_ONE_PAGE, "age": features.PULLS_AGE_FILTER},
)
async def get_pr_links(
    context: Context,
    principal: CurrentPrincipal,
    wg: str,
    *,
    task: str | None = None,
    cursor: str | None = None,
    limit: str | None = None,
    state: str | None = None,
    person: str | None = None,
    age: str | None = None,
    sort: str | None = None,
    kept: str | None = None,
    auto: str | None = None,
    reason: str | None = None,
    total: str | None = None,
    people: str | None = None,
) -> dict[str, Any]:
    """The links of a workgroup (03-api.md, contracts/changes/PULLS-LINK-STATES.md); `person` (the feature
    `pulls_one_page`, a parameter of the route only while it is on: off, the pipeline refuses it like any unknown one)
    keeps the links of one responsible person; `age` (the feature `pulls_age_filter`, likewise, one of
    `agent_hub.pulls.age.AGES`) those whose pull request is open for longer than that (ADR-1516 section 11). Both and
    `sort` belong to a workgroup's lists by state, `need`, `kept`, `auto` and `people` to its open list, `reason` to its
    list of unknown links, `total` to every list; `sort` by time also belongs to the list of every link of a task
    (contracts/changes/LISTS-VIEWS-TIMES.md)."""
    user, wg_id = cast(UUID, principal.principal_id), path_id(wg)
    found_task, found_cursor = _query("task", task, UUID7_RE), _query("cursor", cursor, CURSOR_RE)
    found_state, found_person = _query("state", state, STATE_RE), _query("person", person, UUID7_RE)
    choice = store.Choice(
        state=found_state,
        sort=_one_of("sort", sort, store.SORTS) or store.NEWEST,
        kept=_one_of("kept", kept, store.KEPT),
        auto=_one_of("auto", auto, store.AUTO),
        reason=_one_of("reason", reason, store.REASONS),
        person=None if found_person is None else UUID(found_person),
        older=_one_of("age", age, tuple(pull_age.AGES)),
    )
    found_people, counted = _people(people), _one_of("total", total, ("true",)) is not None
    belongs = {
        "person": store.LISTED,
        "age": store.LISTED,
        "sort": store.LISTED if sort in store.TIME_SORTS else ("open",),
        "kept": ("open",),
        "auto": ("open",),
        "people": ("open",),
        "reason": ("unknown",),
    }
    given = {
        "person": person,
        "age": age,
        "sort": sort,
        "kept": kept,
        "auto": auto,
        "people": people,
        "reason": reason,
    }
    if found_task is not None and found_state is None and sort in store.TIME_SORTS:
        del given["sort"]  # every link of a task stands by the time of the link, in either order
    for name, value in given.items():
        if value is not None and (found_task is not None or found_state not in belongs[name]):
            raise HubError("request_invalid", detail={"pointers": [f"/{name}"]})
    count = _count(limit, store.LIST_DEFAULT, store.LIST_MAX)
    work = functools.partial(
        _pr_links,
        context,
        user,
        wg_id,
        task=found_task,
        cursor=found_cursor,
        limit=count,
        choice=choice,
        total=counted,
        people=found_people,
    )
    return await asyncio.to_thread(work)


def _link(context: HubContext, user: UUID, wg: UUID, body: LinkRequest, now: datetime) -> tuple[bool, dict[str, Any]]:
    effects = Effects()
    with transaction(context.pool) as connection:
        rights.require(connection, user, rights.WG_WRITE, wg_id=wg, write=True)
        found = store.link_by_user(
            connection,
            user,
            wg,
            epoch=body.epoch,
            tag=body.tag,
            sealed=body.sealed,
            task_id=body.task_id,
            now=now,
            effects=effects,
            by_person=_by_person(context),
            online_seconds=context.config.device_online_seconds,
        )
    effects.flush()
    linkstates.wake()
    return found


@router.post("/v1/workgroups/{wg}/pr-links", auth="browser", right="wg:write")
async def post_pr_links(
    context: Context, principal: CurrentPrincipal, response: Response, wg: str, body: LinkRequest
) -> dict[str, Any]:
    user, wg_id = cast(UUID, principal.principal_id), path_id(wg)
    created, link = await asyncio.to_thread(_link, context, user, wg_id, body, context.clock())
    if created:
        response.status_code = 201
    return {"created": created, "link": link}


def _same(context: HubContext, user: UUID, wg: UUID, places: list[tuple[int, str]], now: datetime) -> int:
    effects = Effects()
    with transaction(context.pool) as connection:
        rights.require(connection, user, rights.WG_WRITE, wg_id=wg, write=True)
        actor = same.Actor("user", user, store.org_of(connection, wg))
        online = context.config.device_online_seconds
        changed = same.mark(connection, wg, actor, places, now=now, online_seconds=online)
        if changed:
            linkstates.tell(connection, wg, effects)
        else:
            unchanged()
    effects.flush()
    return changed


@router.post("/v1/workgroups/{wg}/pr-links/same", auth="browser", right="wg:write")
async def post_pr_links_same(
    context: Context, principal: CurrentPrincipal, wg: str, body: SameRequest
) -> dict[str, Any]:
    """A member names the tags of one pull request under the workgroup's epochs, which a client that holds the keys
    computed (`agent-platform pr same`, contracts/changes/PR-LINK-SAME.md): its links are marked with the oldest one
    (`same.record`), so the workgroup's open list counts it once; `changed` the number of links marked."""
    user, wg_id = cast(UUID, principal.principal_id), path_id(wg)
    places = _tags(body.places, "/places")
    changed = await asyncio.to_thread(_same, context, user, wg_id, places, context.clock())
    linkstates.wake()
    outside_hold.wake()  # an `off` of a link marked same holds the pull request of the others
    return {"changed": changed}


def _unlink(context: HubContext, user: UUID, link: tuple[UUID, int, str], now: datetime) -> None:
    wg, epoch, tag = link
    effects = Effects()
    with transaction(context.pool) as connection:
        rights.require(connection, user, rights.WG_WRITE, wg_id=wg, write=True)
        online = context.config.device_online_seconds
        store.unlink(connection, user, wg, epoch=epoch, tag=tag, now=now, effects=effects, online_seconds=online)
        linkstates.tell(connection, wg, effects)
    effects.flush()


@router.delete("/v1/workgroups/{wg}/pr-links/{epoch}/{tag}", auth="browser", right="wg:write")
async def delete_pr_link(
    context: Context, principal: CurrentPrincipal, wg: str, epoch: str, tag: str
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    await asyncio.to_thread(_unlink, context, user, _link_path(wg, epoch, tag), context.clock())
    linkstates.wake()
    outside_hold.wake()  # an `off` of the link went with it
    return {"deleted": True}


def _assign(
    context: HubContext, user: UUID, link: tuple[UUID, int, str], assignee: UUID | None, now: datetime
) -> dict[str, Any]:
    wg, epoch, tag = link
    effects = Effects()
    with transaction(context.pool) as connection:
        # the right a task's person is changed with (`PUT /v1/tasks/{task}/fields`): `task:write` in its workgroup
        rights.require(connection, user, rights.TASK_WRITE, wg_id=wg, write=True)
        answer = store.set_assignee(
            connection,
            user,
            wg,
            epoch=epoch,
            tag=tag,
            assignee=assignee,
            now=now,
            by_person=_by_person(context),
            online_seconds=context.config.device_online_seconds,
            effects=effects,
        )
    effects.flush()
    return answer


@router.put("/v1/workgroups/{wg}/pr-links/{epoch}/{tag}/assignee", auth="browser", right="task:write")
async def put_pr_link_assignee(
    context: Context, principal: CurrentPrincipal, wg: str, epoch: str, tag: str, *, body: AssigneeRequest
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    assignee = None if body.assignee_id is None else UUID(body.assignee_id)
    answer = await asyncio.to_thread(_assign, context, user, _link_path(wg, epoch, tag), assignee, context.clock())
    linkstates.wake()
    return answer


def _name_pulls(context: HubContext, user: UUID, wg: UUID, body: NamingRequest, now: datetime) -> dict[str, int]:
    items = [linked.Naming(item.epoch, item.tag, item.repo, item.number) for item in body.items]
    effects, online, named = Effects(), context.config.device_online_seconds, list[tuple[int, str]]()
    left: list[linked.End] = []
    with transaction(context.pool) as connection:
        rights.require(connection, user, rights.WG_WRITE, wg_id=wg, write=True)
        found = linked.named_by_member(
            connection, user, wg, items, now=now, effects=effects, online_seconds=online, named=named, left=left
        )
        if found["named"] == 0:
            unchanged()
    linked.LEFT.add(left)  # after the commit, before the pass `store_later` wakes
    linkstates.store_later(context.pool, wg, named, now=now, online=online)
    effects.flush()  # the frames of renamed links, after the commit and once the lists hold what they say
    outside_hold.wake()  # an `off` of a named link holds the pull request it is named as, and no other one any more
    return found


@router.post("/v1/workgroups/{wg}/pr-links/pulls", auth="browser", right="wg:write")
async def post_pr_link_pulls(
    context: Context, principal: CurrentPrincipal, wg: str, body: NamingRequest
) -> dict[str, int]:
    """A member names the pull requests of the workgroup's links in the clear (ADR-1316 D-2,
    `agent_hub.pulls.linked.named_by_member`): `{named, unchanged, kept, no_link}`."""
    user, wg_id = cast(UUID, principal.principal_id), path_id(wg)
    return await asyncio.to_thread(_name_pulls, context, user, wg_id, body, context.clock())


# --- who took part in a pull request (ADR-650, `agent_hub.contexts.involvement`) -----------------------------------


async def _release(context: HubContext, principal: Any, body: InvolvementRequest, now: datetime) -> bool:
    """A release pull request the device's CI controller opened (`involvement.register_release`); True for a replay.
    Refused at `/release` without the role `created` and a `pull` with its head, and while the hub keeps no pull request
    outside the core repositories (the switch went off after the device read `all_repositories`): the device asks again
    later, and an opaque row in its place would tell it that the hub has the pull request."""
    head = None if body.pull is None else body.pull.head_sha
    if body.pull is None or head is None or body.role != "created" or not outside.on(context.config.features):
        raise HubError("request_invalid", detail={"pointers": ["/release"]})
    pull, scope = (body.pull.repo, body.pull.number), github_access.process_scope()
    return await _device_work(
        context,
        principal,
        lambda connection, view, device: involvement.register_release(
            connection,
            view,
            device,
            session_id=body.session_id,
            operation_id=body.operation_id,
            epoch=body.epoch,
            tag=body.tag,
            pull=pull,
            head=head,
            now=now,
            home=None if scope is None else scope.org_id,
        ),
        audits=True,
        then=lambda replayed: None if replayed else created_pulls.wake_kept(),
    )


@router.post("/v1/device/pr-involvement", auth="device", right="device:session")
async def post_pr_involvement(context: Context, principal: ActiveDevice, body: InvolvementRequest) -> dict[str, Any]:
    now, effects, core_org = context.clock(), Effects(), context.config.core_repos_org
    aliases = _tags(body.aliases, "/aliases", epoch=body.epoch)
    pull = None if body.pull is None else (body.pull.repo, body.pull.number)
    head = None if body.pull is None else body.pull.head_sha
    pull_id = None if body.pull is None else body.pull.id
    if head is not None and body.role not in outside.NOTED:
        raise HubError("request_invalid", detail={"pointers": ["/pull/head_sha"]})
    if pull_id is not None and body.role not in tasks.CREATION_ROLES:
        raise HubError("request_invalid", detail={"pointers": ["/pull/id"]})
    if body.release:
        return {"replayed": await _release(context, principal, body, now)}
    if head is not None and not outside.on(context.config.features):
        pull = head = pull_id = None  # switched off since the device read `all_repositories`: the row stays opaque
    counted = contained.on(context.config.features)

    def announce(replayed: bool) -> None:
        effects.flush()  # the frames of a link the row made (`store.new_link`), and the pass of its state
        if not replayed:
            outside_hold.wake()  # and its task worked on it
            if pull is not None:
                merge_asked.linked(*pull)  # the task's release and its person count for the pull request from now on
            if body.role in created_pulls.ROLES:
                created_pulls.wake()  # the hub keeps the state of a pull request the platform created, everywhere

    replayed = await _device_work(
        context,
        principal,
        lambda connection, view, device: involvement.register(
            connection,
            view,
            device,
            session_id=body.session_id,
            operation_id=body.operation_id,
            epoch=body.epoch,
            tag=body.tag,
            role=body.role,
            sealed=body.sealed,
            now=now,
            effects=effects,
            pull=pull,
            core_org=core_org,
            aliases=aliases,
            head=head,
            count_contained=counted,
            pull_id=pull_id,
        ),
        audits=True,
        then=announce,
    )
    return {"replayed": replayed}


@router.get("/v1/device/core-repos", auth="device", right="device:wg", read_resource="device.core_repos")
async def get_core_repos(context: Context, principal: ActiveDevice) -> dict[str, Any]:
    """The core repositories whose involvement rows carry `pull` (ADR-1137 section 6, `pulls.tasks.device_list`), and
    every repository the core organization's installation reaches (ADR-1316 D-2, as the hub's synchronizer last kept
    it in `hub.installation_reach`), all from the database."""
    core_org, every = context.config.core_repos_org, outside.on(context.config.features)
    now = context.clock()
    return await _device_work(
        context,
        principal,
        lambda connection, view, _device: tasks.device_list(connection, view, core_org, now, all_repositories=every),
        read=True,
    )


@router.get(
    "/v1/device/core-local-ci/{owner}/{name}/{number}",
    auth="device",
    right="device:wg",
    read_resource="device.core_local_ci",
)
async def get_core_local_ci(
    context: Context, principal: ActiveDevice, owner: str, name: str, number: str, *, head: str | None = None
) -> dict[str, Any]:
    """The local CI records of the head `head` of a pull request of a core repository, the one read of a device that
    judges the local CI report while the records decide (`records.device_local_ci`, switch `records_decide`): a
    malformed owner, name or number names nothing (`404 not_found`), as for the device's pull route; a missing or
    malformed `head` is `400 request_invalid`."""
    if not (pull_routes.OWNER_RE.fullmatch(owner) and pull_routes.NAME_RE.fullmatch(name)):
        raise HubError("not_found")
    if not pull_routes.NUMBER_RE.fullmatch(number) or int(number) > pull_routes.NUMBER_MAX:
        raise HubError("not_found")
    if head is None or device_local_ci.SHA_RE.fullmatch(head) is None:
        raise HubError("request_invalid", detail={"pointers": ["/head"]})
    core_org, switches = context.config.core_repos_org, context.config.features
    asked = (f"{owner}/{name}", int(number), head)
    return await _device_work(
        context,
        principal,
        lambda connection, view, _device: device_local_ci.device_local_ci(
            connection, view, core_org, asked, switches=switches
        ),
        read=True,
    )


@router.get(
    "/v1/device/core-pulls/{owner}/{name}/{number}",
    auth="device",
    right="device:wg",
    read_resource="device.core_pull",
    query_features={"operation": features.HUB_PULL_FACTS},
)
async def get_core_pull(
    context: Context,
    principal: ActiveDevice,
    owner: str,
    name: str,
    number: str,
    *,
    session: str | None = None,
    operation: str | None = None,
) -> dict[str, Any]:
    """One pull request of a core repository as the hub's reader keeps it, for the device's session `session`
    (`pulls.device_pull`, ADR-1417 addendum of 2026-12-21): a malformed owner, name or number names nothing (`404
    not_found`), as for the org's pull route; a missing or malformed `session` is `400 request_invalid`. `operation`
    (only while the switch `hub_pull_facts` is on, ADR-2032 pull request B): the facts of that operation's write; a
    malformed one is `400 request_invalid`."""
    if not (pull_routes.OWNER_RE.fullmatch(owner) and pull_routes.NAME_RE.fullmatch(name)):
        raise HubError("not_found")
    if not pull_routes.NUMBER_RE.fullmatch(number) or int(number) > pull_routes.NUMBER_MAX:
        raise HubError("not_found")
    if session is None or UUID7_RE.fullmatch(session) is None:
        raise HubError("request_invalid", detail={"pointers": ["/session"]})
    if operation is not None and UUID7_RE.fullmatch(operation) is None:
        raise HubError("request_invalid", detail={"pointers": ["/operation"]})
    core_org, now = context.config.core_repos_org, context.clock()
    pull = (f"{owner}/{name}", int(number), UUID(session))
    asking = None if operation is None else UUID(operation)
    return await _device_read(
        context,
        principal,
        lambda connection, view, device: device_pull.device_pull(
            connection, view, device, core_org, pull, now=now, operation=asking
        ),
    )


@router.get(
    "/v1/device/core-writer/{owner}/{name}",
    auth="device",
    right="device:wg",
    read_resource="device.core_writer",
)
async def get_core_writer(
    context: Context,
    principal: ActiveDevice,
    *,
    owner: str,
    name: str,
    session: str | None = None,
    act: str | None = None,
    branch: str | None = None,
    number: str | None = None,
    fork: str | None = None,
    here: str | None = None,
    wrote: str | None = None,
    missing: str | None = None,
    chosen: str | None = None,
    named: str | None = None,
    login: str | None = None,
    opened: str | None = None,
) -> dict[str, Any]:
    """The company account that writes a repository in place of the acting account of the device's session
    `session`, which may only read it (`pulls.device_writer`, HOT-33 addendum of 2026-12-31): a malformed owner or name
    names nothing (`404 not_found`), as for the device's pull route. `act` is `branch`, `pull` or `change`; `pull` needs
    `branch` and `change` needs `number`. `fork`, `here`, `missing`, `chosen` and `named` are absent or `1`, `login` is
    a GitHub login, `wrote` the ID of an event and `opened` of a record. Anything else is `400 request_invalid` with
    its pointer."""
    if not (pull_routes.OWNER_RE.fullmatch(owner) and pull_routes.NAME_RE.fullmatch(name)):
        raise HubError("not_found")
    branched, numbered = act != device_writer.PULL, act != device_writer.CHANGE
    if branch is not None:
        branched = 1 <= len(branch) <= device_writer.BRANCH_MAX
    if number is not None:
        numbered = pull_routes.NUMBER_RE.fullmatch(number) is not None and int(number) <= pull_routes.NUMBER_MAX
    checks = {
        "/session": session is not None and UUID7_RE.fullmatch(session) is not None,
        "/act": act in device_writer.ACTS,
        "/branch": branched,
        "/number": numbered,
        "/fork": fork in (None, "1"),
        "/here": here in (None, "1"),
        "/wrote": wrote is None or UUID7_RE.fullmatch(wrote) is not None,
        "/missing": missing in (None, "1"),
        "/chosen": chosen in (None, "1"),
        "/named": named in (None, "1"),
        "/login": login is None or device_writer.LOGIN_RE.fullmatch(login) is not None,
        "/opened": opened is None or UUID7_RE.fullmatch(opened) is not None,
    }
    wrong = [pointer for pointer, valid in checks.items() if not valid]
    if wrong:
        raise HubError("request_invalid", detail={"pointers": wrong})
    asked = device_writer.Asked(
        session=UUID(str(session)),
        act=str(act),
        branch=branch,
        number=None if number is None else int(number),
        fork=fork is not None,
        here=here is not None,
        wrote=None if wrote is None else UUID(wrote),
        missing=missing is not None,
        chosen=chosen is not None,
        named=named is not None,
        login=login,
        opened=None if opened is None else UUID(opened),
    )
    return await _device_read(
        context,
        principal,
        lambda connection, view, device: device_writer.device_writer(
            connection, view, device, f"{owner}/{name}", asked=asked
        ),
    )


@router.get(
    "/v1/device/core-reviews/{owner}/{name}/{head}",
    auth="device",
    right="device:wg",
    read_resource="device.core_reviews",
)
async def get_core_reviews(
    context: Context,
    principal: ActiveDevice,
    *,
    owner: str,
    name: str,
    head: str,
    number: str | None = None,
    follows: str | None = None,
    base: str | None = None,
) -> dict[str, Any]:
    """The review facts of the head `head` of a pull request of a core repository as the hub counts them - while
    `pull_records_all_repositories` is on also of one outside the core list the hub keeps a row of -, the one read
    of every place of a device that waits for Review 1 or Review 2 (`pulls.device_reviews`, switch `records_decide`):
    a malformed owner, name or head names nothing (`404 not_found`), as for the device's pull route; a malformed
    `number` is `400 request_invalid`; without `number` the pull request whose current head is `head`. `follows=1` asks
    for `review2_follows` as well, any other value is `400 request_invalid`; `base` beside it is the base the device
    judges, 1 to 255 characters."""
    if not (pull_routes.OWNER_RE.fullmatch(owner) and pull_routes.NAME_RE.fullmatch(name)):
        raise HubError("not_found")
    if device_reviews.SHA_RE.fullmatch(head) is None:
        raise HubError("not_found")
    asked: int | None = None
    if number is not None:
        if not pull_routes.NUMBER_RE.fullmatch(number) or int(number) > pull_routes.NUMBER_MAX:
            raise HubError("request_invalid", detail={"pointers": ["/number"]})
        asked = int(number)
    if follows not in (None, "1"):
        raise HubError("request_invalid", detail={"pointers": ["/follows"]})
    if base is not None and not 1 <= len(base) <= device_reviews.BASE_MAX:
        raise HubError("request_invalid", detail={"pointers": ["/base"]})
    after = None if follows is None else device_reviews.Follows(base)
    core_org, switches = context.config.core_repos_org, context.config.features
    return await _device_read(
        context,
        principal,
        lambda connection, view, _device: device_reviews.device_reviews(
            connection, view, core_org, (f"{owner}/{name}", head, asked), switches=switches, follows=after
        ),
    )


def _involvement(
    context: HubContext, user: UUID, wg: UUID, epoch: int, tag: str, *, page: paging.Window | None
) -> dict[str, Any]:
    def work(connection: Any) -> dict[str, Any]:
        rights.require(connection, user, rights.WG_READ, wg_id=wg)
        now, online_seconds = context.clock(), context.config.device_online_seconds
        if page is None:
            return involvement.read(connection, wg, epoch, tag, now=now, online_seconds=online_seconds)
        place = (wg, epoch, tag)
        part = took_part.read(connection, [place], page, now=now, online_seconds=online_seconds)
        return {**part.answers.get(place, involvement.EMPTY), **part.extra()}

    if page is not None:  # one snapshot for the page and its total
        return snapshot.read(context.pool, work)
    with context.pool.connection() as connection:
        return work(connection)


@router.get(
    "/v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}",
    auth="browser",
    right="wg:read",
    read_resource="workgroup.pr_involvement",
)
async def get_pr_involvement(
    context: Context,
    principal: CurrentPrincipal,
    wg: str,
    epoch: str,
    tag: str,
    *,
    before: str | None = None,
    limit: str | None = None,
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    page = took_part.window(before, limit)
    return await asyncio.to_thread(_involvement, context, user, *_link_path(wg, epoch, tag), page=page)


def _ask(context: HubContext, user: UUID, wg: UUID, body: AskRequest, now: datetime) -> tuple[bool, dict[str, Any]]:
    with transaction(context.pool) as connection:
        rights.require(connection, user, rights.WG_WRITE, wg_id=wg, write=True)
        created, row = involvement.ask(
            connection,
            user,
            wg,
            row_id=body.id,
            epoch=body.epoch,
            tag=body.tag,
            sealed=body.sealed,
            task_id=body.task_id,
            role=body.role,
            now=now,
        )
    if created:
        linkstates.ASKED.add(wg, [(body.epoch, body.tag)])  # also a link that ended and owes an obligation
        linkstates.wake_named()  # after the commit: the asked task may watch the link of a closed task from now on
        outside_hold.wake()  # and it works on the pull request, so an `off` of its unnamed links holds it
    return created, row


@router.post("/v1/workgroups/{wg}/pr-involvement", auth="browser", right="wg:write")
async def post_workgroup_pr_involvement(
    context: Context, principal: CurrentPrincipal, response: Response, wg: str, body: AskRequest
) -> dict[str, Any]:
    user, wg_id = cast(UUID, principal.principal_id), path_id(wg)
    created, row = await asyncio.to_thread(_ask, context, user, wg_id, body, context.clock())
    if created:
        response.status_code = 201
    return {"created": created, "involvement": row}


# --- who made a pull request, in every readable workgroup at once (ADR-930, `agent_hub.contexts.who`) -------------

AT_RE = re.compile(rf"({UUID7_RE.pattern})\.({EPOCH_RE.pattern})\.({TAG_RE.pattern})")
"""One `at`: `<wg>.<epoch>.<tag>` (no part contains a dot)."""


def _places(at: list[str] | None, most: int) -> list[who.Place]:
    """The places of the repeated `at` (`400 request_invalid` at `/at` when absent, more than `most` or one is
    malformed)."""
    if not at or len(at) > most:
        raise HubError("request_invalid", detail={"pointers": ["/at"]})
    found: list[who.Place] = []
    for value in at:
        parts = AT_RE.fullmatch(value)
        if parts is None or int(parts.group(2)) > MAX_EPOCH:
            raise HubError("request_invalid", detail={"pointers": ["/at"]})
        found.append((UUID(parts.group(1)), int(parts.group(2)), parts.group(3)))
    return found


def _who(
    context: HubContext, user: UUID, places: list[who.Place], page: paging.Window | None, *, made: bool, oldest: bool
) -> dict[str, Any]:
    def work(connection: Any) -> dict[str, Any]:
        return who.lookup(
            connection,
            user,
            places,
            now=context.clock(),
            online_seconds=context.config.device_online_seconds,
            page=page,
            made=made,
            oldest=oldest,
        )

    if page is not None:  # one snapshot for the page and its total
        return snapshot.read(context.pool, work)
    with context.pool.connection() as connection:
        return work(connection)


@router.get("/v1/me/pr-involvement", auth="browser", right="user", read_resource="me.pr_involvement")
async def get_my_pr_involvement(
    context: Context,
    principal: CurrentPrincipal,
    *,
    at: Annotated[list[str] | None, Query()] = None,
    before: str | None = None,
    limit: str | None = None,
    made: str | None = None,
    sort: str | None = None,
) -> dict[str, Any]:
    user, wanted = cast(UUID, principal.principal_id), took_part.made_wanted(made)
    oldest = took_part.oldest_first(sort)
    # both ask for a page
    size = str(took_part.PAGE_DEFAULT) if (wanted or sort is not None) and limit is None else limit
    places, page = _places(at, who.PLACES_MAX), took_part.window(before, size, made=wanted)
    return await asyncio.to_thread(_who, context, user, places, page, made=wanted, oldest=oldest)


@router.post("/v1/me/pr-involvement", auth="browser", right="user")
async def post_my_pr_involvement(context: Context, principal: CurrentPrincipal, body: WhoRequest) -> dict[str, Any]:
    """The page of the `GET` for more tags than an address carries; it writes nothing but its audit row."""
    user, page = cast(UUID, principal.principal_id), took_part.window(body.before, str(body.limit), made=body.made)
    places, oldest = _places(body.at, who.PLACES_POSTED), took_part.oldest_first(body.sort)
    return await asyncio.to_thread(_who, context, user, places, page, made=body.made, oldest=oldest)
