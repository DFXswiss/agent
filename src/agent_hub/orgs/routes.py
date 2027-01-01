"""Routes of the orgs area (03-api.md section 4.3).

`POST /v1/orgs`, `GET /v1/orgs/{org}`, `GET /v1/orgs/{org}/log`, `POST /v1/orgs/{org}/log` and, for admins,
`GET /v1/orgs/{org}/access` (the accounts and access of the members, `agent_hub.orgs.access`, read-logged as
`read.org.access`), `GET /v1/orgs/{org}/access/{user}/entries` (one kind of a member's access page by page,
`agent_hub.orgs.access_entries`) and `PUT /v1/orgs/{org}/unique-name` (the name links carry in place of the ID,
ADR-2813, `agent_hub.orgs.unique_name`; its frame `org` tells the org's browsers to read `GET /v1/me` again).
`GET /v1/orgs/{org}/members/count` tells every member how many members there are (`agent_hub.orgs.member_count`).

A request that creates a workgroup - the genesis of `POST /v1/orgs`, a `wg_create` of `POST /v1/orgs/{org}/log` - names
the size of its session VM (`session_vm_cpus`, `agent_hub.workgroups.session_vm`), stored in the same transaction.

After a committed change the route publishes, through `agent_hub.stream.publish` only (ADR-027): the `log` frame
`{org_id, head}` to the org's browsers and the `log` hint `{org_id, seq}` to every active device of the org, the
`wraps` frame/hint `{}` to every recipient of a new wrap, and the announcement of every stored event
(`agent_hub.events.notify.announce`: `event` frame, `events` hints, signal `event.appended`), the frame `pulls` when
another admin changed who can merge a held pull request (`AppendResult.holds_moved`); and it emits the signal
`log.appended` (`org_id`, `seq`) for the other areas (e.g. the scheduler after a `device_assign`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any, cast
from uuid import UUID

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr

from agent_hub import signals
from agent_hub.agents import orchestrator
from agent_hub.agents.identity import actor
from agent_hub.agents.keys import key_id_of as agent_key_id
from agent_hub.agents.scope import session_paired, steps_confirmable
from agent_hub.auth.keys import Principal
from agent_hub.automerge import asked
from agent_hub.db import snapshot
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.events import chosen, ordered
from agent_hub.events.notify import announce
from agent_hub.features import STEP_CONFIRMATION
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import EVENT_BATCH_BYTES, HubRouter
from agent_hub.log.state import DEVICE
from agent_hub.models import candidate_rows
from agent_hub.notifications.rules import publish_rows, publish_rows_async
from agent_hub.orgs import access, access_entries, access_totals, appoint, logs, member_count, rights, unique_name
from agent_hub.orgs.append import (
    Appender,
    AppendResult,
    append_batch,
    browser_refuses,
    require_alongside,
    trust_entry,
)
from agent_hub.orgs.genesis import Created, create_org
from agent_hub.pulls import frames
from agent_hub.records import outside_hold
from agent_hub.stepconfirm.gate import BODY_KEY, Outcome, Step, admit, raw_path
from agent_hub.stream.publish import Audience, AudienceKind, close_keys, publish
from agent_hub.workgroups import session_vm

router = HubRouter()
LOG_PAGE_DEFAULT = 200
LOG_PAGE_MAX = 1000


class CreateOrgRequest(BaseModel):
    """Body of `POST /v1/orgs`; entries, wraps and events are checked by the crypto layer, `session_vm_cpus` (the size
    of the default workgroup's session VM) by `agent_hub.workgroups.session_vm.requested`."""

    model_config = ConfigDict(extra="forbid")
    genesis: dict[str, Any]
    wraps: list[dict[str, Any]] = Field(min_length=1, max_length=1000)
    events: list[dict[str, Any]] = Field(min_length=3, max_length=100)
    platform_invite_id: str | None = None
    session_vm_cpus: Any = None


class AppendRequest(BaseModel):
    """Body of `POST /v1/orgs/{org}/log`; `session_vm_cpus` only with a `wg_create`
    (`agent_hub.workgroups.session_vm.for_batch`)."""

    model_config = ConfigDict(extra="forbid")
    expected_seq: StrictInt = Field(ge=0)
    entries: list[dict[str, Any]] = Field(min_length=1, max_length=1000)
    wraps: list[dict[str, Any]] = Field(max_length=10000)
    events: list[dict[str, Any]] = Field(max_length=100)
    session_vm_cpus: Any = None


class UniqueNameRequest(BaseModel):
    """Body of `PUT /v1/orgs/{org}/unique-name`: the name (`agent_hub.orgs.unique_name.normalized`), or null to remove
    the current one."""

    model_config = ConfigDict(extra="forbid")
    unique_name: StrictStr | None


def parse_id(text: str) -> UUID | None:
    """A path ID in canonical UUID form, None otherwise."""
    try:
        value = UUID(text)
    except ValueError:
        return None
    return value if str(value) == text else None


def user_id(principal: CurrentPrincipal) -> UUID:
    """The user of a browser request (the pipeline admits only browser sessions to these routes)."""
    return cast(UUID, principal.principal_id)


def user_of(principal: CurrentPrincipal) -> Appender:
    """The cryptographic actor of a browser request: the user, or the user's own-identity agent (ADR-082)."""
    return actor(principal)


def publish_append(result: AppendResult, pool: Any) -> None:
    """The live frames and the signal of a committed append (module docstring); the verified log after the append
    is cached only now, after the commit (`logs.remember`). The notifications of the append read their recipients'
    unread counts (`agent_hub.notifications.rules.publish_rows`): call it off the event loop, from a request handler
    `publish_append_async`."""
    _publish_log(result)
    publish_rows(result.notices, pool)
    _publish_after_rows(result)


async def publish_append_async(context: HubContext, result: AppendResult) -> None:
    """`publish_append` from a request handler: the notifications on a worker thread (`publish_rows_async`)."""
    _publish_log(result)
    await publish_rows_async(context, result.notices)
    _publish_after_rows(result)


def _publish_log(result: AppendResult) -> None:
    logs.remember(result.org_id, result.log)
    # committed: the prepared candidate lists the entries moved are built right after the answer (ADR-1963)
    candidate_rows.moved(org=result.org_id)
    # and a member who came, went or changed the role: a rule for the pull requests of admins asks for it (ADR-1153)
    asked.org(result.org_id)
    head = result.head
    publish(Audience("org", result.org_id), "log", {"org_id": str(result.org_id), "head": head.to_json()})
    for device in sorted(result.devices):
        publish(Audience("device", UUID(device)), "log", {"org_id": str(result.org_id), "seq": head.seq})
    state = result.log.state
    for recipient in sorted({slot.recipient for slot in result.batch.wraps}):
        principal = state.principals.get(recipient)
        if principal is None:  # a support person (ADR-096): a user outside the org log
            publish(Audience("user", UUID(recipient)), "wraps", {})
            continue
        kind: AudienceKind = "device" if principal.kind == DEVICE else "user"
        # an agent receives on its user's channel (ADR-082)
        publish(Audience(kind, UUID(principal.parent or recipient)), "wraps", {})
    announce(result.events)


def _publish_after_rows(result: AppendResult) -> None:
    if result.holds_moved:
        frames.send([result.org_id])
    if result.admins_changed:
        outside_hold.wake()  # the held pull requests the append did not write itself, and those held for the role
    for user, agent in result.revoked:
        close_keys(user, [agent_key_id(agent)])
    orchestrator.publish_hints(result.hints)
    signals.emit("log.appended", org_id=result.org_id, seq=result.head.seq)


def _create(context: HubContext, appender: Appender, body: CreateOrgRequest) -> Created:
    require_alongside([body.genesis])  # ADR-432: an agent member never supersedes the user's other agents
    cpus = session_vm.requested(body.session_vm_cpus)  # before anything is stored
    with context.pool.connection() as connection, connection.transaction():
        created = create_org(
            connection,
            appender=appender,
            genesis=body.genesis,
            wraps=body.wraps,
            events=body.events,
            platform_invite_id=body.platform_invite_id,
            now=context.clock(),
            root_key=context.config.platform_root_key,
        )
        if not created.replayed:
            session_vm.store(connection, [created.default_wg], cpus)
        return created


@router.post("/v1/orgs", auth="browser", right="user", max_body=EVENT_BATCH_BYTES)
async def post_orgs(context: Context, principal: CurrentPrincipal, body: CreateOrgRequest) -> dict[str, Any]:
    created = await asyncio.to_thread(_create, context, user_of(principal), body)
    if created.result is not None:
        await publish_append_async(context, created.result)
    answer: dict[str, Any] = {"org_id": str(created.org_id), "default_wg": str(created.default_wg)}
    if created.replayed:
        answer["replayed"] = True
    return answer


def org_view(context: HubContext, org_id: UUID, user: UUID) -> dict[str, Any]:
    """The body of `GET /v1/orgs/{org}` from the projections."""
    with context.pool.connection() as connection:
        if not rights.can(connection, user, rights.ORG_MEMBER, org_id=org_id):
            # a support person verifies a released workgroup against the org's log (ADR-096 section 4)
            rights.require(connection, user, rights.ORG_SUPPORT, org_id=org_id)
        org = cast(logs.OrgRow, logs.org_row(connection, org_id))  # a member or a release implies the org
        devices: dict[UUID, list[str]] = {}
        for wg_id, device_id in connection.execute(
            "SELECT d.wg_id, d.device_id FROM hub.wg_device d JOIN hub.wg w ON w.id = d.wg_id"
            " JOIN hub.org_member m ON m.org_id = w.org_id AND m.principal_id = d.device_id AND m.removed_seq IS NULL"
            " WHERE w.org_id = %s AND d.unassigned_seq IS NULL ORDER BY d.assigned_seq DESC, d.device_id DESC",
            (org_id,),
        ):
            devices.setdefault(wg_id, []).append(str(device_id))
        workgroups = [
            {
                "wg_id": str(row[0]),
                "is_default": row[1],
                "archived": row[2],
                "my_access": row[3],
                "devices": devices.get(row[0], []),
                "epoch": row[4],
            }
            for row in connection.execute(
                "SELECT w.id, w.is_default, w.archived_seq IS NOT NULL, a.access,"
                " (SELECT max(e.epoch) FROM hub.scope_epoch e WHERE e.scope = 'wg' AND e.scope_id = w.id)"
                " FROM hub.wg w LEFT JOIN hub.wg_access a ON a.wg_id = w.id AND a.user_id = %s"
                " AND a.revoked_seq IS NULL WHERE w.org_id = %s ORDER BY w.created_seq DESC, w.id DESC",
                (user, org_id),
            )
        ]
        members = [
            {"principal_id": str(row[0]), "kind": row[1], "role": row[2], "joined_seq": row[3]}
            for row in connection.execute(
                "SELECT principal_id, kind, role, joined_seq FROM hub.org_member WHERE org_id = %s"
                " AND removed_seq IS NULL ORDER BY joined_seq DESC, principal_id DESC",
                (org_id,),
            )
        ]
    return {
        "org_id": str(org.id),
        "private": org.private,
        "platform_access": org.platform_access,
        "default_wg": str(org.default_wg),
        "log_head": {"seq": org.head_seq, "hash": org.head_hash},
        "workgroups": workgroups,
        "members": members,
        "rotation_pending": [{"scope": scope, "scope_id": scope_id} for scope, scope_id in org.rotation_pending],
    }


def _org_id(org: str) -> UUID:
    found = parse_id(org)
    if found is None:
        raise HubError("not_found")
    return found


@router.get("/v1/orgs/{org}", auth="browser", right="org:member", read_resource="org")
async def get_org(context: Context, principal: CurrentPrincipal, org: str) -> dict[str, Any]:
    org_id = _org_id(org)
    return await asyncio.to_thread(org_view, context, org_id, user_id(principal))


def _page(text: str | None, default: int, minimum: int, maximum: int) -> int:
    if text is None:
        return default
    if not (text.isascii() and text.isdigit()) or text != str(int(text)) or not minimum <= int(text) <= maximum:
        raise HubError("request_invalid")
    return int(text)


def log_page(context: HubContext, org_id: UUID, user: UUID, after: int, limit: int) -> dict[str, Any]:
    """The body of `GET /v1/orgs/{org}/log`: head and entries from one snapshot (an append committed between the two
    reads would otherwise serve entries beyond the head, which the browser refuses as a broken chain)."""
    with context.pool.connection() as connection, connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        if not rights.can(connection, user, rights.ORG_MEMBER, org_id=org_id):
            # a support person verifies a released workgroup against the org's log (ADR-096 section 4)
            rights.require(connection, user, rights.ORG_SUPPORT, org_id=org_id)
        org = cast(logs.OrgRow, logs.org_row(connection, org_id))  # a member or a release implies the org
        found = logs.entries(connection, org_id, after, limit + 1)
    page = found[:limit]
    items = [{"seq": entry["body"]["seq"], "entry": entry} for entry in page]
    more = len(found) > limit
    return {
        "entries": items,
        "head": {"seq": org.head_seq, "hash": org.head_hash},
        "next_after": items[-1]["seq"] if more else None,
    }


@router.get("/v1/orgs/{org}/log", auth="browser", right="org:member", read_resource="org.log")
async def get_log(
    context: Context, principal: CurrentPrincipal, org: str, after: str | None = None, limit: str | None = None
) -> dict[str, Any]:
    org_id = _org_id(org)
    after_seq = _page(after, -1, 0, 2**53 - 1)
    size = _page(limit, LOG_PAGE_DEFAULT, 1, LOG_PAGE_MAX)
    return await asyncio.to_thread(log_page, context, org_id, user_id(principal), after_seq, size)


@router.get("/v1/orgs/{org}/members/count", auth="browser", right="org:member", read_resource="org.members_count")
async def get_member_count(context: Context, principal: CurrentPrincipal, org: str) -> dict[str, Any]:
    org_id = _org_id(org)

    def count() -> dict[str, Any]:
        with transaction(context.pool) as connection:
            return member_count.read(connection, org_id, user_id(principal))

    return await asyncio.to_thread(count)


def access_page(
    context: HubContext,
    org_id: UUID,
    user: UUID,
    after: UUID | None,
    limit: int,
    *,
    members: Sequence[UUID] | None = None,
    detail: bool = True,
    counted: bool = False,
) -> dict[str, Any]:
    """The body of `GET /v1/orgs/{org}/access` (`agent_hub.orgs.access`): the right and every read from one snapshot,
    so a member removed or demoted meanwhile is either read with the right or refused, never half. The first page first
    asks the hub's job for the organization's totals (`access_totals.request`), in a transaction of its own, so the
    snapshot of the read never conflicts with the job's write of the row."""
    now = context.clock()
    with context.pool.connection() as connection:
        if after is None:
            with connection.transaction():
                rights.require(connection, user, rights.ORG_ADMIN, org_id=org_id)
                access_totals.request(connection, org_id, now)
        with connection.transaction():
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            rights.require(connection, user, rights.ORG_ADMIN, org_id=org_id)
            return access.overview(
                connection,
                org_id,
                user,
                now,
                after=after,
                limit=limit,
                chosen=members,
                detail=detail,
                counted_all=counted,
            )


def _after(text: str | None) -> UUID | None:
    if text is None:
        return None
    found = parse_id(text)
    if found is None:
        raise HubError("request_invalid", detail={"pointers": ["/after"]})
    return found


@router.get("/v1/orgs/{org}/access", auth="browser", right="org:admin", read_resource="org.access")
async def get_access(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    after: str | None = None,
    limit: str | None = None,
    members: str | None = None,
    detail: str | None = None,
) -> dict[str, Any]:
    """`members`: only these members, without `after` and `limit`; `detail=false`: their figures without the items,
    a page of at most `access.FIGURES_MAX` (`agent_hub.orgs.access`). A request for a page or for named members also
    gets `total`."""
    org_id = _org_id(org)
    start = _after(after)
    if detail is None:
        size = _page(limit, access.PAGE_DEFAULT, 1, access.PAGE_MAX)
    else:
        size = _page(limit, access.FIGURES_MAX, 1, access.FIGURES_MAX)
    shown = chosen.ids(members, "/members")
    if shown is not None and (after is not None or limit is not None):
        raise HubError("request_invalid", detail={"pointers": ["/members"]})
    if detail not in (None, "false"):
        raise HubError("request_invalid", detail={"pointers": ["/detail"]})
    return await asyncio.to_thread(
        access_page,
        context,
        org_id,
        user_id(principal),
        start,
        size,
        members=shown,
        detail=detail is None,
        counted=(after, limit, members) != (None, None, None),
    )


def access_entries_page(
    context: HubContext, org_id: UUID, viewer: UUID, user: UUID, *, kind: str, sort: str, after: int | None, limit: int
) -> dict[str, Any]:
    """The body of `GET /v1/orgs/{org}/access/{user}/entries` (`agent_hub.orgs.access_entries`): the right and every
    read from one snapshot, as `access_page`."""
    now = context.clock()

    def work(connection: Any) -> dict[str, Any]:
        rights.require(connection, viewer, rights.ORG_ADMIN, org_id=org_id)
        return access_entries.page(
            connection, org_id, viewer, user, now, kind=kind, sort=sort, after=after, limit=limit
        )

    return snapshot.read(context.pool, work)


@router.get(
    "/v1/orgs/{org}/access/{user}/entries", auth="browser", right="org:admin", read_resource="org.access_entries"
)
async def get_access_entries(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    user: str,
    *,
    kind: str | None = None,
    before: str | None = None,
    limit: str | None = None,
    sort: str | None = None,
) -> dict[str, Any]:
    """One kind of the member's access (`kind`: `passkey`, `agent` or `session`), page by page."""
    org_id, member = _org_id(org), _org_id(user)
    listed = access_entries.kind_of(kind)
    order = access_entries.order_of(sort, listed)
    return await asyncio.to_thread(
        access_entries_page,
        context,
        org_id,
        user_id(principal),
        member,
        kind=listed,
        sort=order,
        after=access_entries.place_of(before, listed, order),
        limit=ordered.size(limit),
    )


def _put_unique_name(
    context: HubContext, org_id: UUID, user: UUID, body: UniqueNameRequest
) -> tuple[dict[str, Any], bool]:
    """The answer of `PUT /v1/orgs/{org}/unique-name` and whether the name changed. The right is checked here before any
    lock, so nobody without it holds up a change, and again by `unique_name.put` once the name's row is locked."""
    with transaction(context.pool) as connection:
        rights.require(connection, user, rights.ORG_ADMIN, org_id=org_id, write=True)
        changed = unique_name.put(connection, org_id, user, body.unique_name, now=context.clock())
        return unique_name.answer(connection, org_id), changed


@router.put("/v1/orgs/{org}/unique-name", auth="browser", right="org:admin")
async def put_unique_name(
    context: Context, principal: CurrentPrincipal, org: str, body: UniqueNameRequest
) -> dict[str, Any]:
    org_id = _org_id(org)
    answer, changed = await asyncio.to_thread(_put_unique_name, context, org_id, user_id(principal), body)
    if changed:
        unique_name.announce(org_id)  # after the commit
    return answer


def _append(context: HubContext, org_id: UUID, appender: Appender, body: AppendRequest) -> AppendResult:
    require_alongside(body.entries)  # ADR-432
    cpus = session_vm.for_batch(body.entries, body.session_vm_cpus, "session_vm_cpus" in body.model_fields_set)
    with context.pool.connection() as connection, connection.transaction():
        result = append_batch(
            connection,
            org_id=org_id,
            appender=appender,
            expected_seq=body.expected_seq,
            entries=body.entries,
            wraps=body.wraps,
            events=body.events,
            now=context.clock(),
            root_key=context.config.platform_root_key,
        )
        if cpus is not None:
            session_vm.store(connection, session_vm.created(body.entries), cpus)
        return result


LOG_ROUTE = "/v1/orgs/{org}/log"


async def _confirmed(
    context: HubContext, principal: Principal, request: Request, route: str, shown: Mapping[str, Any]
) -> bool:
    """Whether the person's step confirmation of exactly this request was consumed (`agent_hub.stepconfirm.gate`): for
    an active agent of its user - a local agent or the hosted orchestrator - while the feature `step_confirmation` is
    on; without one the gate refuses (`403 confirmation_required`). False where no confirmation is possible: the
    feature off, an account without a passkey, another agent paired to a session. `shown` are the fields the person
    sees beside those of the body."""
    if not (
        principal.kind == "agent"
        and principal.attributes.get("state") == "active"
        and context.config.features.enabled(STEP_CONFIRMATION)
        and steps_confirmable(principal)
    ):
        return False
    raw = bytes(request.scope.get(BODY_KEY) or b"")
    step = Step.of("POST", route, raw_path(request.scope), request.scope.get("query_string", b""), raw)
    step = replace(step, fields={**step.fields, **shown})
    agent = cast(UUID, principal.attributes.get("agent_id"))
    return await asyncio.to_thread(admit, context, user_id(principal), agent, step) is Outcome.ADMITTED


async def admin_gate(
    context: HubContext, principal: Principal, request: Request, route: str, entries: Sequence[Mapping[str, Any]]
) -> None:
    """A new admin is the person's decision (`agent_hub.orgs.appoint`, ADR-1528 section 3): an agent paired to a
    session appends an entry that makes one only with the person's step confirmation of exactly this request, and gets
    `403 forbidden` with reason `human_only` where none is possible. A browser session and a local agent make one as
    before."""
    if not session_paired(principal):
        return
    shown = appoint.shown([entry.get("body") for entry in entries])
    if shown is not None and not await _confirmed(context, principal, request, route, shown):
        raise HubError("forbidden", detail={"reason": "human_only"})


async def _trust_gate(context: HubContext, principal: Principal, request: Request) -> None:
    """The person's confirmation of an organization (ADR-082 section 9.1, a `trust` entry): while the feature
    `step_confirmation` is on, an active agent of its user - a local agent or the hosted orchestrator - writes it only
    with the person's step confirmation of exactly this request, as every step of the person (ADR-1750 gap G1,
    `agent_hub.stepconfirm.gate`); an account without a passkey and the feature off keep the rule before it: an agent
    paired to a session is refused (ADR-1528 section 3), a local agent writes it."""
    if not await _confirmed(context, principal, request, LOG_ROUTE, {}) and session_paired(principal):
        raise HubError("forbidden")


@router.post(LOG_ROUTE, auth="browser", right="per_entry_type", max_body=EVENT_BATCH_BYTES)
async def post_log(
    context: Context, principal: CurrentPrincipal, org: str, body: AppendRequest, request: Request
) -> dict[str, Any]:
    org_id = _org_id(org)
    for index, entry in enumerate(body.entries):
        if browser_refuses(entry.get("body")):
            raise HubError("request_invalid", detail={"pointers": [f"/entries/{index}"]})
    await admin_gate(context, principal, request, LOG_ROUTE, body.entries)
    if any(trust_entry(entry.get("body")) for entry in body.entries):
        await _trust_gate(context, principal, request)
    result = await asyncio.to_thread(_append, context, org_id, user_of(principal), body)
    await publish_append_async(context, result)
    return {"head": result.head.to_json()}
