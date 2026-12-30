"""Routes of the push area (03-api.md section 4.9; ADR-456).

| Route | Right |
|---|---|
| `GET /v1/push/key` | `user`: the hub's VAPID public key (`{public_key}`, b64u of the 65-byte point) |
| `GET /v1/me/push-subscriptions` | `user`: own push subscriptions (`store.rows_for`, a preview `store.short_for`) |
| `POST /v1/me/push-subscriptions` | `user`: store this browser's subscription `{endpoint, keys:{p256dh, auth}, lang}` |
| `DELETE /v1/me/push-subscriptions/{id}` | `user`: remove an own subscription |

The subscriptions live on the hub (rule E-50): every device of the user lists and removes every subscription of the
account; only the browser's consent is given on the device itself. An endpoint that is not `https` on a known push
service, or keys that are no P-256 point and 16-byte secret, are `400 request_invalid` (`webpush.check_subscription`):
the hub would send to that address. A delete of an unknown or foreign ID is `404 not_found`, so the answer never tells
whether a foreign ID exists. Writes are audited as `notification.push_subscribe {service, created}` and
`notification.push_unsubscribe {service}` with the subscription as target; the reads are logged by the pipeline
(`read.push.key`, `read.me.push_subscriptions`).
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from typing import Annotated, Any, Literal

from pydantic import Field

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.auth.fields import Strict
from agent_hub.errors import HubError
from agent_hub.events import views
from agent_hub.events.routes import parse_count
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.orgs.routes import parse_id, user_id
from agent_hub.push import store, webpush

router = HubRouter()
SUBSCRIBE_ACTION, UNSUBSCRIBE_ACTION = "notification.push_subscribe", "notification.push_unsubscribe"
TARGET = "push_subscription"
DIGEST = re.compile(r"[0-9a-f]{64}")
B64u = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+={0,2}$")]


class Keys(Strict):
    """`keys` of a subscription as `PushSubscription.toJSON()` gives them."""

    p256dh: B64u
    auth: B64u


class SubscribeBody(Strict):
    """Body of `POST /v1/me/push-subscriptions`."""

    endpoint: str = Field(min_length=1, max_length=webpush.MAX_ENDPOINT)
    keys: Keys
    lang: Literal["de", "en"]


async def _in_transaction[T](context: HubContext, work: Callable[[Any], T]) -> T:
    def run() -> T:
        with context.pool.connection() as connection, connection.transaction():
            return work(connection)

    return await asyncio.to_thread(run)


@router.get("/v1/push/key", auth="browser", right="user", read_resource="push.key")
async def get_key(context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    now = context.clock()
    _private, public = await _in_transaction(context, lambda c: store.key(c, now))
    return {"public_key": webpush.b64u(public)}


@router.get("/v1/me/push-subscriptions", auth="browser", right="user", read_resource="me.push_subscriptions")
async def get_subscriptions(
    context: Context,
    principal: CurrentPrincipal,
    *,
    limit: str | None = None,
    endpoint_sha256: str | None = None,
    sort: str | None = None,
) -> dict[str, Any]:
    """Without a parameter every subscription, oldest first; with one of them the newest `limit` (default and at most
    `store.PER_USER`), newest first, or with `sort=oldest` the oldest ones, oldest first (`agent_hub.events.views`), the
    total and the caller browser's own row (`store.short_for`)."""
    user, order = user_id(principal), views.order(sort)
    if limit is not None or endpoint_sha256 is not None or sort is not None:
        if endpoint_sha256 is not None and DIGEST.fullmatch(endpoint_sha256) is None:
            raise HubError("request_invalid", detail={"pointers": ["/endpoint_sha256"]})
        if limit is not None and len(limit) > len(str(store.PER_USER)):
            # before the conversion, which does not convert a text of thousands of digits
            raise HubError("request_invalid")
        count = parse_count(limit, store.PER_USER, 1, store.PER_USER)
        oldest = order == views.OLDEST
        return await _in_transaction(context, lambda c: store.short_for(c, user, count, endpoint_sha256, oldest=oldest))
    return {"subscriptions": await _in_transaction(context, lambda c: store.rows_for(c, user))}


@router.post("/v1/me/push-subscriptions", auth="browser", right="user")
async def post_subscription(context: Context, principal: CurrentPrincipal, body: SubscribeBody) -> dict[str, Any]:
    user, now = user_id(principal), context.clock()
    try:
        subscription = webpush.check_subscription(body.endpoint, body.keys.p256dh, body.keys.auth)
    except webpush.SubscriptionInvalid as error:
        pointer = "/endpoint" if str(error) == "endpoint" else "/keys"
        raise HubError("request_invalid", detail={"pointers": [pointer]}) from error

    def work(connection: Any) -> str:
        subscription_id, created = store.save(connection, user, subscription, body.lang, now)
        append_audit(
            connection,
            AuditRow(
                at=now,
                actor_kind="user",
                actor_id=user,
                action=SUBSCRIBE_ACTION,
                result="ok",
                target_kind=TARGET,
                target_id=str(subscription_id),
                detail={"service": subscription.service, "created": created},
            ),
        )
        return str(subscription_id)

    return {"subscription_id": await _in_transaction(context, work)}


@router.delete("/v1/me/push-subscriptions/{id}", auth="browser", right="user")
async def delete_subscription(context: Context, principal: CurrentPrincipal, id: str) -> dict[str, Any]:
    user, now, subscription_id = user_id(principal), context.clock(), parse_id(id)
    if subscription_id is None:
        raise HubError("not_found")

    def work(connection: Any) -> None:
        service = store.remove(connection, user, subscription_id)
        if service is None:
            raise HubError("not_found")
        append_audit(
            connection,
            AuditRow(
                at=now,
                actor_kind="user",
                actor_id=user,
                action=UNSUBSCRIBE_ACTION,
                result="ok",
                target_kind=TARGET,
                target_id=str(subscription_id),
                detail={"service": service},
            ),
        )

    await _in_transaction(context, work)
    return {}
