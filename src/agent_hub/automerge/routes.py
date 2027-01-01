"""Routes of auto-merge (ADR-695 section 10 point 1; 03-api.md sections 4.5 and 4.6):

- `GET /v1/workgroups/{wg}/auto-merge` (`wg:read`) and `PUT /v1/workgroups/{wg}/auto-merge` (`org:admin`): the
  workgroup switch and its merge account (`store.release`, `store.set_release`).
- `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge` (`wg:write`, or `org:admin` while the workgroup is not
  archived): a person sets auto-merge of one link (`store.set_link`); an agent that acts as a session
  (`modes.choice.session_agent`) may only set `off` without conditions (ADR-695 section 1), anything else is
  `403 mode_needs_instruction`; the user's hosted orchestrator sets it for its user (ADR-1528).
- `GET /v1/workgroups/{wg}/merge-orders` (`wg:read`), `POST /v1/workgroups/{wg}/merge-orders` and
  `POST /v1/workgroups/{wg}/merge-orders/{order}/end` (`org:admin`, never a session: `403 mode_needs_instruction`;
  the user's hosted orchestrator for its user, ADR-1528): the merge orders of a person, set centrally and carried out
  by the hub (ADR-1433, `orders`).
- `GET /v1/orgs/{org}/merge-rules` (`org:member`) and `PUT /v1/orgs/{org}/merge-rules` (`org:admin`, never a session:
  `403 mode_needs_instruction`; the user's hosted orchestrator for its user): when the hub merges, per repository and
  base (ADR-1153, amendment of 2026-12-26, `mergerules`).
- `GET /v1/orgs/{org}/merge-owners` (`org:member`) and `PUT /v1/orgs/{org}/merge-owners` (`org:admin`, never a session:
  `403 mode_needs_instruction`; the user's hosted orchestrator for its user): whose finished pull requests the hub
  merges at once (ADR-695, addendum of 2026-12-28, `owners`).
- `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/merge-release` (`org:member`) and `PUT` of it (`org:admin`), and
  `GET /v1/tasks/{task}/merge-release` (`task:read`) and `PUT` of it (`org:admin`), never a session:
  `403 mode_needs_instruction`; the user's hosted orchestrator for its user: whether one pull request, or every pull
  request of one task, merges after a clean Review 1 (ADR-1153, amendment of 2026-12-30, `mergereleases`).

A changed rule, person or release of a task concerns many pull requests, whose pages read a stored answer (KONZEPT
E-101). The request writes the setting and its audit row alone; after its commit the job `automerge.merge_after` stores
the answers at once and then sends the frame `pulls` (`asked`, `mergestore`), so a page that reads again finds the new
one. The release of one pull request stores its one answer itself and sends the frame after its commit.

After the commit of a setting, the switch, a merge order, a rule or a person whose pull requests the hub merges at once
the hub decides the waiting links and pull requests again at once (`hubdecide.again`), without waiting for a new build
of their facts or for `hubdecide.TRIED_SECONDS`.

The device's part - the assignment and the report of `GET`/`POST /v1/device/pr-watch` - goes through the watch of
linked pull requests (`agent_hub.contexts.watch`).
"""

from __future__ import annotations

import asyncio
import functools
from typing import Any, cast
from uuid import UUID

from agent_hub import repo_names
from agent_hub.auth.keys import Principal
from agent_hub.automerge import asked, hubdecide, mergereleases, mergerules, orders, owners, store
from agent_hub.automerge.conditions import Conditions
from agent_hub.automerge.models import (
    LinkRequest,
    MergeOwnerRequest,
    MergeReleaseRequest,
    MergeRuleRequest,
    OrderRequest,
    ReleaseRequest,
)
from agent_hub.contexts import linkstates
from agent_hub.contexts.routes import EPOCH_RE, MAX_EPOCH, TAG_RE
from agent_hub.crypto.encoding import parse_time
from agent_hub.errors import HubError
from agent_hub.events.routes import parse_count
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.modes.choice import session_agent
from agent_hub.orgs import rights
from agent_hub.pulls import frames
from agent_hub.pulls.routes import NAME_RE, NUMBER_MAX, NUMBER_RE, OWNER_RE
from agent_hub.records import outside_hold
from agent_hub.sessions.effects import Effects
from agent_hub.workgroups.routes import path_id

router = HubRouter()


def _get(context: HubContext, user: UUID, wg: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return store.release(connection, user, wg)


def _put(context: HubContext, user: UUID, wg: UUID, body: ReleaseRequest) -> dict[str, Any]:
    identity = None if body.identity_id is None else UUID(body.identity_id)
    effects = Effects()
    with context.pool.connection() as connection, connection.transaction():
        now = context.clock()
        answer = store.set_release(
            connection, user, wg, enabled=body.enabled, identity_id=identity, now=now, effects=effects
        )
    effects.flush()
    hubdecide.again(wg=wg)  # after the commit: a link the switch held is decided again at once
    linkstates.wake()  # for the links beyond those the change stored itself (`linkstates.SWITCHED`)
    return answer


@router.get("/v1/workgroups/{wg}/auto-merge", auth="browser", right="wg:read", read_resource="workgroup.auto_merge")
async def get_auto_merge(context: Context, principal: CurrentPrincipal, wg: str) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_get, context, user, path_id(wg))


@router.put("/v1/workgroups/{wg}/auto-merge", auth="browser", right="org:admin")
async def put_auto_merge(
    context: Context, principal: CurrentPrincipal, wg: str, body: ReleaseRequest
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_put, context, user, path_id(wg), body)


def _link_path(wg: str, epoch: str, tag: str) -> tuple[UUID, int, str]:
    """The link a path names, as the link routes read it (`agent_hub.contexts.routes`); anything else names nothing."""
    wg_id = path_id(wg)
    if EPOCH_RE.fullmatch(epoch) is None or int(epoch) > MAX_EPOCH or TAG_RE.fullmatch(tag) is None:
        raise HubError("not_found")
    return wg_id, int(epoch), tag


def _set_link(
    context: HubContext,
    principal: Principal,
    link: tuple[UUID, int, str],
    *,
    setting: str,
    conditions: Conditions | None,
) -> dict[str, Any]:
    wg, epoch, tag = link
    user = cast(UUID, principal.principal_id)
    now, touched = context.clock(), list[tuple[int, str]]()
    with context.pool.connection() as connection, connection.transaction():
        # an agent that acts as a session is a session (as for a working mode, `modes.choice.session_agent`)
        session = session_agent(connection, principal)
        answer = store.set_link(
            connection,
            user,
            wg,
            epoch,
            tag,
            setting=setting,
            conditions=conditions,
            now=now,
            session=session,
            touched=touched,
        )
        held = outside_hold.moved(connection)
    # after the commit: the open page of a pull request outside the core list whose hold the setting ended (E-105)
    frames.send(held)
    # the holds the setting did not write itself: beyond its rows, or of a row another transaction held, so it says
    # nothing when none moved (Review 2 of #4956)
    outside_hold.wake()
    # the lists show the stored auto-merge of the links (`agent_hub.contexts.linkstates`): stored before the answer,
    # that of the pull request's other links, of every workgroup, in the pass it wakes
    online = context.config.device_online_seconds
    linkstates.store_later(context.pool, wg, touched, now=now, online=online, setting=True)
    # after the commit: a taken-back `off`, new conditions or the end of a wait for a person (`personwaits.end`) let
    # the links be decided again at once - of every workgroup, since an `off` and a person's wait hold the pull request
    # for the links of every workgroup (`store.PULL_OFF`, `personwaits`)
    hubdecide.again(every=True)
    return answer


def _orders(context: HubContext, user: UUID, wg: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return orders.list_orders(connection, user, wg)


@router.get("/v1/workgroups/{wg}/merge-orders", auth="browser", right="wg:read", read_resource="workgroup.merge_orders")
async def get_merge_orders(context: Context, principal: CurrentPrincipal, wg: str) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_orders, context, user, path_id(wg))


def _create_order(context: HubContext, principal: Principal, wg: UUID, body: OrderRequest) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    with context.pool.connection() as connection, connection.transaction():
        answer = orders.create(
            connection,
            user,
            wg,
            person=UUID(body.person_id),
            repo=body.repo,
            base=body.base,
            until=None if body.until is None else parse_time(body.until),
            now=context.clock(),
            session=session_agent(connection, principal),
        )
    hubdecide.again(every=True)  # after the commit: the order may cover links of every workgroup of its repository
    linkstates.wake()  # and the row of each link it covers shows it
    return answer


@router.post("/v1/workgroups/{wg}/merge-orders", auth="browser", right="org:admin")
async def post_merge_order(
    context: Context, principal: CurrentPrincipal, wg: str, body: OrderRequest
) -> dict[str, Any]:
    return await asyncio.to_thread(_create_order, context, principal, path_id(wg), body)


def _end_order(context: HubContext, principal: Principal, wg: UUID, order: UUID) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    with context.pool.connection() as connection, connection.transaction():
        session = session_agent(connection, principal)
        answer = orders.end(connection, user, wg, order, now=context.clock(), session=session)
    hubdecide.again(every=True)  # after the commit: the hub's stop of the order's attempts is taken at once
    linkstates.wake()  # and no row shows the order any more
    return answer


@router.post("/v1/workgroups/{wg}/merge-orders/{order}/end", auth="browser", right="org:admin")
async def post_merge_order_end(context: Context, principal: CurrentPrincipal, wg: str, order: str) -> dict[str, Any]:
    return await asyncio.to_thread(_end_order, context, principal, path_id(wg), path_id(order))


def _rules(context: HubContext, user: UUID, org: UUID, limit: int) -> dict[str, Any]:
    with context.pool.connection() as connection:
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
        return mergerules.answer(connection, org, limit)


@router.get("/v1/orgs/{org}/merge-rules", auth="browser", right="org:member", read_resource="org.merge_rules")
async def get_merge_rules(
    context: Context, principal: CurrentPrincipal, org: str, *, limit: str | None = None
) -> dict[str, Any]:
    if limit is not None and len(limit) > len(str(mergerules.RULES_MAX)):
        raise HubError("request_invalid", detail={"pointers": ["/limit"]})  # no conversion of thousands of digits
    # without `limit` every stored rule, also those a migration seeded beyond an admin's `RULES_MAX` (`STORED_MAX`)
    size = parse_count(limit, mergerules.STORED_MAX, 1, mergerules.RULES_MAX)
    return await asyncio.to_thread(_rules, context, cast(UUID, principal.principal_id), path_id(org), size)


def _put_rule(
    context: HubContext, principal: Principal, org: UUID, body: MergeRuleRequest
) -> tuple[dict[str, Any], bool]:
    user = cast(UUID, principal.principal_id)
    rule = mergerules.Rule(
        repo_names.present(body.repo),
        body.base,
        body.merge_after,
        body.pulls,
        body.repair_ignores,
        verified_rows=body.verified_rows,
        database_notice=body.database_notice,
    )
    with context.pool.connection() as connection, connection.transaction():
        rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
        if session_agent(connection, principal):
            raise HubError("mode_needs_instruction")  # a session reads the rules and never changes one
        changed = mergerules.put(connection, org, user, rule, now=context.clock())
        return mergerules.answer(connection, org), changed


@router.put("/v1/orgs/{org}/merge-rules", auth="browser", right="org:admin")
async def put_merge_rule(
    context: Context, principal: CurrentPrincipal, org: str, body: MergeRuleRequest
) -> dict[str, Any]:
    org_id = path_id(org)
    answer, changed = await asyncio.to_thread(_put_rule, context, principal, org_id, body)
    if changed:
        # after the commit: what the pull request pages say of a waiting merge is stored anew, then they are told
        asked.org(org_id, tell=True)
        hubdecide.again(every=True)  # and a link the rule held is decided again at once
    return answer


def _owners(context: HubContext, user: UUID, org: UUID, limit: int) -> dict[str, Any]:
    with context.pool.connection() as connection:
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
        return owners.answer(connection, org, limit)


@router.get("/v1/orgs/{org}/merge-owners", auth="browser", right="org:member", read_resource="org.merge_owners")
async def get_merge_owners(
    context: Context, principal: CurrentPrincipal, org: str, *, limit: str | None = None
) -> dict[str, Any]:
    if limit is not None and len(limit) > len(str(owners.OWNERS_MAX)):
        raise HubError("request_invalid", detail={"pointers": ["/limit"]})  # no conversion of thousands of digits
    size = parse_count(limit, owners.OWNERS_MAX, 1, owners.OWNERS_MAX)
    return await asyncio.to_thread(_owners, context, cast(UUID, principal.principal_id), path_id(org), size)


def _put_owner(
    context: HubContext, principal: Principal, org: UUID, body: MergeOwnerRequest
) -> tuple[dict[str, Any], bool]:
    user = cast(UUID, principal.principal_id)
    owner = owners.Owner(UUID(body.person_id), body.merges)
    with context.pool.connection() as connection, connection.transaction():
        rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
        if session_agent(connection, principal):
            raise HubError("mode_needs_instruction")  # a session never changes whose pull requests the hub merges
        changed = owners.put(connection, org, user, owner, now=context.clock())
        return owners.answer(connection, org), changed


@router.put("/v1/orgs/{org}/merge-owners", auth="browser", right="org:admin")
async def put_merge_owner(
    context: Context, principal: CurrentPrincipal, org: str, body: MergeOwnerRequest
) -> dict[str, Any]:
    org_id = path_id(org)
    answer, changed = await asyncio.to_thread(_put_owner, context, principal, org_id, body)
    if changed:
        # after the commit: what the pull request pages say of a waiting merge is stored anew, then they are told
        asked.org(org_id, tell=True)
        hubdecide.again(every=True)  # and what waited for the person's setting is decided again at once
        outside_hold.wake()  # who can merge a held pull request of the person outside the core list
    return answer


def _pull_ref(owner: str, name: str, number: str) -> tuple[str, int]:
    """The pull request a path names, as the pull request routes read it; anything else names nothing."""
    if not (OWNER_RE.fullmatch(owner) and NAME_RE.fullmatch(name) and NUMBER_RE.fullmatch(number)):
        raise HubError("not_found")
    if int(number) > NUMBER_MAX:
        raise HubError("not_found")
    return repo_names.present(f"{owner}/{name}"), int(number)


def _released() -> None:
    """After the commit of a changed release: what waited for Review 2 is decided again at once. The stored decisions,
    which name the release, follow from the ask of the release (`asked`, `mergestore`)."""
    hubdecide.again(every=True)


def _pull_release(context: HubContext, user: UUID, org: UUID, ref: tuple[str, int]) -> dict[str, Any]:
    with context.pool.connection() as connection:
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
        return mergereleases.pull(connection, org, user, ref)


@router.get(
    "/v1/orgs/{org}/pulls/{owner}/{name}/{number}/merge-release",
    auth="browser",
    right="org:member",
    read_resource="org.pull_merge_release",
)
async def get_pull_merge_release(  # noqa: PLR0917 - the path names a pull request
    context: Context, principal: CurrentPrincipal, org: str, owner: str, name: str, number: str
) -> dict[str, Any]:
    ref, user = _pull_ref(owner, name, number), cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_pull_release, context, user, path_id(org), ref)


def _put_pull_release(
    context: HubContext, principal: Principal, org: UUID, ref: tuple[str, int], wanted: str
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    with context.pool.connection() as connection, connection.transaction():
        rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
        if session_agent(connection, principal):
            raise HubError("mode_needs_instruction")  # a session never releases a pull request
        changed = mergereleases.put_pull(connection, org, user, ref, wanted, context.clock())
        answer = mergereleases.pull(connection, org, user, ref)
    if changed:
        frames.send([org])  # the save stored the answer of its pull request
        asked.linked(*ref)  # a pass that read before this commit never has the last word
        _released()
    return answer


@router.put("/v1/orgs/{org}/pulls/{owner}/{name}/{number}/merge-release", auth="browser", right="org:admin")
async def put_pull_merge_release(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    owner: str,
    name: str,
    number: str,
    body: MergeReleaseRequest,
) -> dict[str, Any]:
    ref = _pull_ref(owner, name, number)
    return await asyncio.to_thread(_put_pull_release, context, principal, path_id(org), ref, body.merge_after)


def _task_release(context: HubContext, user: UUID, task: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection:
        rights.require(connection, user, rights.TASK_READ, wg_id=mergereleases.scope(connection, task)[1])
        return mergereleases.task_answer(connection, task)


@router.get("/v1/tasks/{task}/merge-release", auth="browser", right="task:read", read_resource="task.merge_release")
async def get_task_merge_release(context: Context, principal: CurrentPrincipal, task: str) -> dict[str, Any]:
    return await asyncio.to_thread(_task_release, context, cast(UUID, principal.principal_id), path_id(task))


def _put_task_release(context: HubContext, principal: Principal, task: UUID, wanted: str) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    with context.pool.connection() as connection, connection.transaction():
        org, wg = mergereleases.scope(connection, task)
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org)  # a stranger never learns that it exists
        rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
        if session_agent(connection, principal):
            raise HubError("mode_needs_instruction")  # a session never releases a task, its own included
        changed = mergereleases.put_task(connection, (org, wg), user, task, wanted, context.clock())
        answer = mergereleases.task_answer(connection, task)
    if changed:
        asked.task(task, org)  # the answers of its pull requests, however many, then the frame
        _released()
    return answer


@router.put("/v1/tasks/{task}/merge-release", auth="browser", right="org:admin")
async def put_task_merge_release(
    context: Context, principal: CurrentPrincipal, task: str, body: MergeReleaseRequest
) -> dict[str, Any]:
    return await asyncio.to_thread(_put_task_release, context, principal, path_id(task), body.merge_after)


@router.put("/v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge", auth="browser", right=("wg:write", "org:admin"))
async def put_link_auto_merge(
    context: Context, principal: CurrentPrincipal, wg: str, epoch: str, tag: str, *, body: LinkRequest
) -> dict[str, Any]:
    link = _link_path(wg, epoch, tag)
    # absent: the stored conditions stay (the agent tool sends none without a condition option); `{}` clears them
    conditions = None if body.conditions is None else body.conditions.conditions()
    return await asyncio.to_thread(
        functools.partial(_set_link, setting=body.setting, conditions=conditions), context, principal, link
    )
