"""Routes of direct messages between members (ADR-1050 C4, 03-api.md section 4.12a; feature `direct_messages`).

Every route is a signed request of a browser session or of the user's agent (`auth="browser"`, KOR-24), right `user`,
and exists only while the feature `direct_messages` is on in the hub's environment (`agent_hub.features`): otherwise
its path is answered like any unknown one. The membership the reads and the read position need is the hub's rights API
(`agent_hub.orgs.rights.require` with `org:member`: an active admin or member, never a device): a read answers `404
not_found` when refused (03-api.md section 1), `PUT /v1/direct-messages/read` `403 forbidden` on a known org. Request
bodies are closed (`extra="forbid"`, strict types). The person of a request is its user (`principal_id`; an agent acts
for its user, ADR-082); the cryptographic actor - who must be the author of a sent message - is
`agent_hub.agents.identity.actor`. Database work runs in a worker thread inside one transaction
(`agent_hub.community.routes.in_transaction`); the notification row and the frame `direct_message` go out after the
commit.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any, cast
from uuid import UUID

from fastapi import Query, Request
from pydantic import Field

from agent_hub.agents.identity import actor
from agent_hub.audit.recorder import unchanged
from agent_hub.auth.fields import Strict, Uuid7
from agent_hub.auth.keys import Principal
from agent_hub.community.limits import PostLimiter
from agent_hub.community.routes import in_transaction
from agent_hub.crypto.ids import is_uuid7
from agent_hub.directmessages import store
from agent_hub.errors import HubError
from agent_hub.events.routes import parse_count
from agent_hub.features import DIRECT_MESSAGES
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.notifications.rules import publish_rows_async
from agent_hub.orgs import rights
from agent_hub.stream.publish import Audience, publish
from agent_hub.workgroups.routes import path_id

router = HubRouter()
LOG = logging.getLogger("agent_hub.directmessages")
DEFAULT_PAGE = 50
MAX_PAGE = 100
BURST = 20
REFILL_SECONDS = 3.0
FRAME = "direct_message"


class MessagePost(Strict):
    message: dict[str, Any]


class ReadPut(Strict):
    org: Uuid7
    with_: Uuid7 = Field(alias="with")
    until: Uuid7


def person_of(principal: Principal) -> UUID:
    """The person of a request: the user (an agent's request carries its user, ADR-082)."""
    return cast(UUID, principal.principal_id)


def query_id(text: str | None, *, required: bool = True) -> UUID | None:
    """A UUIDv7 query parameter (`400 request_invalid` for another form or a missing required one)."""
    if text is None and not required:
        return None
    if not is_uuid7(text):
        raise HubError("request_invalid")
    return UUID(cast(str, text))


def limiter_of(request: Request, context: HubContext) -> PostLimiter:
    """The send limiter of this hub app (created on first use)."""
    limiter: PostLimiter | None = getattr(request.app.state, "direct_message_limiter", None)
    if limiter is None:
        limiter = PostLimiter(context.clock, burst=BURST, refill_seconds=REFILL_SECONDS)
        request.app.state.direct_message_limiter = limiter
    return limiter


def announce(sent: store.Sent) -> None:
    """The frame `direct_message` to both persons after the commit; a failing fan-out never fails the stored send."""
    for person, other in ((sent.sender, sent.recipient), (sent.recipient, sent.sender)):
        try:
            publish(Audience("user", person), FRAME, {"org": str(sent.org), "id": str(sent.id), "with": str(other)})
        except Exception:
            LOG.error("direct messages: the frame could not be published", exc_info=True)


@router.post("/v1/direct-messages", auth="browser", right="user", feature=DIRECT_MESSAGES)
async def post_message(
    body: MessagePost, request: Request, context: Context, principal: CurrentPrincipal
) -> dict[str, Any]:
    signer, now = actor(principal), context.clock()
    limiter = limiter_of(request, context)
    root_key = context.config.platform_root_key

    def work(connection: Any) -> store.Sent:
        # an identical repeat (a retry) is answered before the membership and reader checks, so a retry after a change
        # of the members still finds its stored message; it neither needs nor takes a token
        repeat = store.repeat(connection, signer, body.message)
        if repeat is not None:
            unchanged()
            return repeat
        checked = store.check(connection, signer, body.message, root_key)
        sent = store.store(connection, checked, now)
        if sent.replayed:  # a concurrent identical send won the insert: a repeat, which takes no token either
            unchanged()
            return sent
        # the token is taken for a new row only; a refusal rolls the whole transaction back (row, audit, notification)
        wait = limiter.acquire(str(checked.sender))  # per person: an agent shares its user's limit
        if wait is not None:
            raise HubError("rate_limited", headers={"Retry-After": str(wait)})
        return sent

    sent = await in_transaction(context, work)
    if not sent.replayed:
        await publish_rows_async(context, sent.notices)
        announce(sent)
    return sent.to_json()


@router.get(
    "/v1/direct-messages/conversations",
    auth="browser",
    right="user",
    read_resource="direct_messages.conversations",
    feature=DIRECT_MESSAGES,
)
async def get_conversations(
    context: Context,
    principal: CurrentPrincipal,
    org: Annotated[str | None, Query()] = None,
    before: Annotated[str | None, Query()] = None,
    limit: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    org_id, person = cast(UUID, query_id(org)), person_of(principal)
    start = query_id(before, required=False)
    count = parse_count(limit, DEFAULT_PAGE, 1, MAX_PAGE)

    def work(connection: Any) -> dict[str, Any]:
        rights.require(connection, person, rights.ORG_MEMBER, org_id=org_id)
        return store.conversations(connection, org_id, person, before=start, limit=count)

    return await in_transaction(context, work)


@router.get(
    "/v1/direct-messages", auth="browser", right="user", read_resource="direct_messages.list", feature=DIRECT_MESSAGES
)
async def get_messages(
    context: Context,
    principal: CurrentPrincipal,
    *,
    org: Annotated[str | None, Query()] = None,
    with_: Annotated[str | None, Query(alias="with")] = None,
    before: Annotated[str | None, Query()] = None,
    limit: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    org_id, other, person = cast(UUID, query_id(org)), cast(UUID, query_id(with_)), person_of(principal)
    start = query_id(before, required=False)
    count = parse_count(limit, DEFAULT_PAGE, 1, MAX_PAGE)

    def work(connection: Any) -> dict[str, Any]:
        rights.require(connection, person, rights.ORG_MEMBER, org_id=org_id)
        return store.messages(connection, org_id, person, other, before=start, limit=count)

    return await in_transaction(context, work)


@router.get(
    "/v1/direct-messages/{id}",
    auth="browser",
    right="user",
    read_resource="direct_messages.message",
    feature=DIRECT_MESSAGES,
)
async def get_message(id: str, context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    message_id, person = path_id(id), person_of(principal)
    return await in_transaction(context, lambda c: store.message(c, person, message_id))


@router.put("/v1/direct-messages/read", auth="browser", right="user", feature=DIRECT_MESSAGES)
async def put_read(body: ReadPut, context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    person, now = person_of(principal), context.clock()
    org, other, until = UUID(body.org), UUID(body.with_), UUID(body.until)

    def work(connection: Any) -> dict[str, Any]:
        rights.require(connection, person, rights.ORG_MEMBER, org_id=org, write=True)
        return store.mark_read(connection, org, person, other, until=until, now=now)

    return await in_transaction(context, work)
