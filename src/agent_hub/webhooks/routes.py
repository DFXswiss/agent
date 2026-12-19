"""Routes of GitHub's webhooks (03-api.md sections 4.17 and 6.1, ADR-798 A1).

| Route | Right |
|---|---|
| `POST /v1/github/webhooks` | `anon`: verified by the hook's signature; rate class `webhook` |
| `GET /v1/device/github-events?after=` | `device`: platform devices only (the central executors, ADR-538) |
| `POST /v1/platform/github-hooks` | `platform:operator`: a new hook of a GitHub owner, its secret answered once |
| `GET /v1/platform/github-hooks` | `platform:admin`: every hook with its deliveries (never a secret) |
| `POST /v1/platform/github-hooks/{id}/retire` | `platform:operator` |

**A delivery** (`POST /v1/github/webhooks`, body at most `MAX_BODY`, its HMACs and parse off the event loop;
GitHub's headers `X-GitHub-Event`, `X-GitHub-Delivery`, `X-Hub-Signature-256`), checked in this order - the first
failure is refused, counted per reason (`store.count`, outcome `refused`) and nothing else is kept:

1. the three headers are present and well-formed, the content type is JSON (`headers`: `400 request_invalid`);
2. the signature verifies with the secret of an active hook (`deliveries.signature_valid`; `signature`: `401
   signature_invalid`);
3. the body is a JSON object (`body`: `400 request_invalid`);
4. the GitHub owner it speaks for is the hook's owner (`deliveries.owner_of`; `owner`: `403 forbidden`);
5. its delivery ID was not stored before (`replay`: `409 id_conflict`; GitHub's own redelivery of a delivery the hub
   kept is a replay as well: the hub has it already).

An event the platform does not subscribe to is answered `{status: "ignored"}` and not stored. Every other one is
stored (`store.record`, its routed fields only) and counted, in a transaction of its own that holds the delivery lock
only for that (ADR-1191, V50 of the hub call inventory). After its commit, in the next transaction, a delivery of a
listed core repository is handed to the hub's pull reader in memory (`agent_hub.pulls.handoff`, ADR-1137 section 3):
what its payload carries is written into the core pull tables at once, and after that commit the reads it needs go into
the reader's dirty queue; the stored delivery stays sealed. Then every active platform device gets the content-free
hint `github_events`; it reads the feed. The answer is `{status: "stored", seq}`; GitHub only looks at
the status code.

**The feed** (`GET /v1/device/github-events`): `store.feed` - the deliveries after `after` (none without it: a device
that starts reads from the current end), `next`, `more` and the owners of the active hooks with their last delivery.
The feed carries repositories, commits and pull request numbers of every hooked owner, so only platform devices read it
(`403 forbidden` for an organization's device): they run the GitHub steps of every organization (ADR-538). A malformed
`after` is `400 request_invalid`.

**Hooks**: `POST /v1/platform/github-hooks {owner}` creates one (`store.create_hook`) and answers `{id, owner, url,
content_type, events, secret, rotated}` - `secret` the 64 hex characters to paste into GitHub, never shown again -,
audited `github_hook.create {owner, rotated}`. The retire route ends one (`github_hook.retire {owner}`; an unknown or
ended hook is `404 not_found`).
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from typing import Annotated, Any, cast
from uuid import UUID

from fastapi import Query, Request
from pydantic import BaseModel, ConfigDict, Field

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.db.pool import transaction
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import REQUEST_BODY_BYTES, HubRouter
from agent_hub.models.dfx import platform_device
from agent_hub.platform.fleet import is_admin, require_admin
from agent_hub.pulls import handoff
from agent_hub.stream.publish import hint
from agent_hub.webhooks import deliveries, store

router = HubRouter()
PATH = "/v1/github/webhooks"
HINT = "github_events"
OPERATOR_ROLES = ("operator",)
CONTENT_TYPE = "application/json"
MAX_BODY = REQUEST_BODY_BYTES
"""The largest delivery the hub reads (1 MiB): a CI event's payload is a few KiB; GitHub caps payloads at 25 MiB and
sends the large ones for pushes of many commits, which the platform routes by the repository alone - a larger `push` is
refused `413` and the slow fallback covers it."""
_EVENT_RE = re.compile(r"^[a-z_]{1,32}$")
_AFTER_PATTERN = r"^(0|[1-9][0-9]{0,17})$"
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
REFUSALS = {
    "headers": ("request_invalid", 400),
    "signature": ("signature_invalid", 401),
    "body": ("request_invalid", 400),
    "owner": ("forbidden", 403),
    "replay": ("id_conflict", 409),
}


class HookRequest(BaseModel):
    """Body of `POST /v1/platform/github-hooks`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    owner: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}$")


class EmptyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


async def _in_transaction[T](context: HubContext, work: Callable[[Any], T]) -> T:
    def run() -> T:
        with transaction(context.pool) as connection:
            return work(connection)

    return await asyncio.to_thread(run)


async def _refuse(context: HubContext, reason: str) -> HubError:
    """Count the refusal in a transaction of its own (the error rolls back nothing it needs); its error."""
    now = context.clock()
    await _in_transaction(context, lambda c: store.count(c, "refused", reason, now))
    code, status = REFUSALS[reason]
    return HubError(code, status=status)


def _platform_devices(connection: Any) -> list[UUID]:
    rows = connection.execute("SELECT id FROM hub.device WHERE kind = 'platform' AND state = 'active'").fetchall()
    return [UUID(str(row[0])) for row in rows]


def _parse(body: bytes) -> object:
    """The JSON of a delivery's body, None when it is none."""
    try:
        return json.loads(body)
    except (ValueError, RecursionError):
        return None


@router.post(PATH, auth="anon", right="anon", max_body=MAX_BODY, anon_limit="webhook")
async def post_delivery(request: Request, context: Context) -> dict[str, Any]:
    event = request.headers.get("x-github-event")
    delivery_id = request.headers.get("x-github-delivery")
    signature = request.headers.get("x-hub-signature-256")
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if (
        event is None
        or _EVENT_RE.fullmatch(event) is None
        or delivery_id is None
        or deliveries.DELIVERY_RE.fullmatch(delivery_id) is None
        or content_type != CONTENT_TYPE
    ):
        raise await _refuse(context, "headers")
    body = await request.body()
    now = context.clock()
    hooks = await _in_transaction(context, lambda c: store.active_secrets(c, now))
    # the HMACs (one per active secret over up to MAX_BODY) and the parse run off the event loop; GitHub signs with the
    # text pasted into its form, which is the secret's hex (the create route answers `secret.hex()`), not its raw bytes
    keys = [deliveries.pasted_key(hook.secret) for hook in hooks]
    index = await asyncio.to_thread(deliveries.signature_valid, signature, body, keys)
    if index is None:
        raise await _refuse(context, "signature")
    hook = hooks[index]
    payload = await asyncio.to_thread(_parse, body)
    if not isinstance(payload, dict):
        raise await _refuse(context, "body")
    if deliveries.owner_of(payload) != hook.owner:
        raise await _refuse(context, "owner")
    if event not in deliveries.EVENTS:
        return {"status": "ignored"}
    found = deliveries.extract(event, payload)

    def keep(connection: Any) -> int | None:
        seq = store.record(connection, delivery_id, hook.id, found, now)
        if seq is not None:
            store.count(connection, "received", found.event, now)
        return seq

    # the delivery alone under `store.LOCK`, which every delivery takes until its commit; the hand-off follows in a
    # transaction of its own, so deliveries that arrive together never wait for each other's hand-off (V50 of
    # docs/platform/hub-call-inventory.md, ADR-1191)
    seq = await _in_transaction(context, keep)
    if seq is None:
        raise await _refuse(context, "replay")
    stored = seq

    def hand(connection: Any) -> tuple[list[handoff.Read], list[UUID]]:
        return handoff.hand_off_safely(connection, event, payload, stored, now), _platform_devices(connection)

    reads, devices = await _in_transaction(context, hand)
    handoff.enqueue(reads)
    for device in devices:
        hint(device, HINT)
    return {"status": "stored", "seq": seq}


@router.get(
    "/v1/device/github-events",
    auth="device",
    right="device",
    read_resource="device.github_events",
    read_cursor=("after",),
)
async def get_events(
    context: Context,
    principal: ActiveDevice,
    after: Annotated[str | None, Query(pattern=_AFTER_PATTERN)] = None,
) -> dict[str, Any]:
    device, now = device_id(principal), context.clock()

    def work(connection: Any) -> dict[str, Any]:
        if not platform_device(connection, device):
            raise HubError("forbidden")
        return store.feed(connection, None if after is None else int(after), now)

    return await _in_transaction(context, work)


def _user(principal: Any) -> UUID:
    return cast(UUID, principal.principal_id)


@router.post("/v1/platform/github-hooks", auth="browser", right="platform:operator")
async def post_hook(body: HookRequest, context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    user, now, owner = _user(principal), context.clock(), body.owner.lower()

    def work(connection: Any) -> tuple[UUID, bytes, list[UUID]]:
        if not is_admin(connection, user, OPERATOR_ROLES):
            raise HubError("forbidden")
        made = store.create_hook(connection, owner, user, now)
        append_audit(
            connection,
            AuditRow(
                at=now,
                actor_kind="user",
                actor_id=user,
                action="github_hook.create",
                result="ok",
                target_kind="github_hook",
                target_id=str(made[0]),
                detail={"owner": owner, "rotated": len(made[2])},
            ),
        )
        return made

    hook_id, secret, rotated = await _in_transaction(context, work)
    return {
        "id": str(hook_id),
        "owner": owner,
        "url": context.config.public.origin + PATH,
        "content_type": CONTENT_TYPE,
        "events": sorted(deliveries.EVENTS - {"ping"}),
        "secret": secret.hex(),
        "rotated": [str(item) for item in rotated],
    }


@router.get("/v1/platform/github-hooks", auth="browser", right="platform:admin", read_resource="platform.github_hooks")
async def get_hooks(context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    user, now = _user(principal), context.clock()

    def work(connection: Any) -> dict[str, Any]:
        require_admin(connection, user)
        listed, truncated = store.hooks(connection, now)
        return {"hooks": listed, "truncated": truncated}

    return await _in_transaction(context, work)


@router.post("/v1/platform/github-hooks/{id}/retire", auth="browser", right="platform:operator")
async def retire_hook(id: str, body: EmptyRequest, context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    user, now = _user(principal), context.clock()
    if _UUID_RE.fullmatch(id) is None:
        raise HubError("not_found")
    hook_id = UUID(id)

    def work(connection: Any) -> dict[str, Any]:
        if not is_admin(connection, user, OPERATOR_ROLES):
            raise HubError("forbidden")
        row = connection.execute("SELECT owner FROM hub.github_hook WHERE id = %s", (hook_id,)).fetchone()
        if row is None or not store.retire_hook(connection, hook_id, now):
            raise HubError("not_found")
        append_audit(
            connection,
            AuditRow(
                at=now,
                actor_kind="user",
                actor_id=user,
                action="github_hook.retire",
                result="ok",
                target_kind="github_hook",
                target_id=id,
                detail={"owner": str(row[0])},
            ),
        )
        return {"id": id, "retired": True}

    return await _in_transaction(context, work)
