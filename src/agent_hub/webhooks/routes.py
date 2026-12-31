"""Routes of GitHub's webhooks (03-api.md sections 4.17 and 6.1, ADR-798 A1, ADR-1937 W1).

| Route | Right |
|---|---|
| `POST /v1/github/webhooks` | `anon`: verified by the hook's signature; rate class `webhook` |
| `GET /v1/device/github-events?after=` | `device`: platform devices only (the central executors, ADR-538) |
| `POST /v1/platform/github-hooks` | `platform:operator`: a new hook of a GitHub owner, its secret answered once |
| `GET /v1/platform/github-hooks` | `platform:admin`: every hook with its kind and deliveries (never a secret) |
| `POST /v1/platform/github-hooks/{id}/retire` | `platform:operator` |

**A delivery** (`POST /v1/github/webhooks`, body at most `MAX_BODY`, its HMACs, parse and digest off the event loop;
GitHub's headers `X-GitHub-Event`, `X-GitHub-Delivery`, `X-Hub-Signature-256`), checked in this order - the first
failure is refused, counted per reason (`store.count`, outcome `refused`, `REFUSALS`) and nothing else is kept. The
body is parsed only after its signature verified, so a forged delivery costs its HMACs and nothing more:

1. the three headers are present and well-formed - the event any name of `deliveries.EVENT_RE`, so every event GitHub
   sends (ADR-1937 section 4.2) -, the content type is JSON (`headers`: `400 request_invalid`);
2. the signature verifies with the secret of an active hook (`deliveries.signature_valid`; `signature`: `401
   signature_invalid`);
3. the body is a JSON object (`body`: `400 request_invalid`);
4. the hook may speak for it (`_check`). A delivery whose owner cannot be read (`deliveries.owner_of`: a repository
   without a valid full name or with another owner login, an installation event without its account) is malformed, not
   another owner's (`owner_unread`: `400 request_invalid`, since 2026-12-27): it may be the hook's own, so the delivery
   ledger keeps it as `request`, a loss, and never as `owner`. One that names another owner, or an installation nobody
   bound, is refused `owner` or `installation` (`403 forbidden`): an `owner` hook speaks for the GitHub owner the
   delivery names, its own (`owner`); since 2026-12-22, while the switch
   `github_hook_kinds` is on (ADR-1937 W2, ADR-2032 S2), an `app` hook
   - for the App webhook's own `ping` when the App it names (`hook.app_id`, `deliveries.ping_app_of`) is the hook's;
     the stored row's owner is then the hook's, the account the App belongs to;
   - else for the App installation the delivery names (`deliveries.installation_of`; `installation` when it names
     none: `github_app_authorization`, `security_advisory`, a `ping` of another App, each only when it names an
     owner, which is checked first) when a public organization of the
     platform has bound it to the hook's App - checked after the signature, in the store transaction's first statement
     with the order's lock (`store.bound`, `store.BOUND_LOCK`, an unverified binding), and refused and counted
     `installation` in that same transaction when it is not. The owner it names is for the installation events
     (`deliveries.INSTALLATION_EVENTS`) the account of their installation, for every other event as for an `owner`
     hook;
   while the switch is off every hook is checked as an `owner` hook;
5. its delivery ID was not stored before (`replay`: `409 id_conflict`; GitHub's own redelivery of a delivery the hub
   kept is a replay as well: the hub has it already).

Store first, use afterwards (ADR-1937 section 4.5): a delivery of any event that passes is stored completely and in
the clear and counted by its event in one statement (`store.store_received`: `store.store_raw` - GitHub's headers,
the body byte for byte, its size and SHA-256 - with its count), and the answer is `{status: "stored", seq}` with
the `seq` of `hub.github_delivery_raw`; GitHub only looks at the status code. Nothing that uses the delivery runs in
the request: the store transaction announces the delivery with its commit (`store.announce`), which wakes the job
`webhooks.relay` (`agent_hub.webhooks.jobs`, `agent_hub.webhooks.relay`), and that hands it on - into the feed of the
platform devices with its routed fields sealed, to the hub's pull reader (`agent_hub.pulls.handoff`, ADR-1137 section
3; never a delivery of an `app` hook before ADR-2032 S5, `agent_hub.webhooks.relay.APP_HOOK_HANDOFF`) and as the hint
`github_events` to every active platform device - so a reader that fails or is slow neither refuses nor loses a
delivery, and the request holds no lock beyond its one insert. After the commit the body's size is added to its event
in memory (`agent_hub.webhooks.sizes`, ADR-2032 S0), without a statement.

**The feed** (`GET /v1/device/github-events`): `store.feed` - the deliveries after `after` (none without it: a device
that starts reads from the current end), `next`, `more` and the owners of the active hooks with their last delivery, in
one statement (`store.FEED`, ADR-1191). The feed carries repositories, commits and pull request numbers of every hooked
owner, so only platform devices read it (`403 forbidden` for an organization's device, decided on the device's kind the
key lookup read, `agent_hub.device.keys.resolve_device`, before the route takes a thread or a connection): they run the
GitHub steps of every organization (ADR-538). A malformed `after` is `400 request_invalid`.

**Hooks**: `POST /v1/platform/github-hooks {owner, kind?, app_id?}` creates one (`store.create_hook`) and answers
`{id, owner, kind, app_id?, url, content_type, events, secret, rotated}` - `secret` the 64 hex characters to paste into
GitHub, never shown again -, audited `github_hook.create {owner, rotated, kind, app_id?}`. `kind` is `owner` (the
default) or `app`, which needs `app_id` - the App's numeric ID, `owner` then the account the App belongs to - and the
switch `github_hook_kinds`; an `owner` hook with `app_id`, an `app` hook without it or while the switch is off is
`400 request_invalid`. The retire route ends one (`github_hook.retire {owner}`; an unknown or ended hook is `404
not_found`).
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from fastapi import Query, Request
from pydantic import BaseModel, ConfigDict, Field

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.crypto.encoding import MAX_SAFE_INTEGER
from agent_hub.db.pool import transaction
from agent_hub.device.keys import ActiveDevice
from agent_hub.errors import HubError
from agent_hub.features import GITHUB_HOOK_KINDS
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import REQUEST_BODY_BYTES, HubRouter
from agent_hub.models.dfx import PLATFORM
from agent_hub.platform.fleet import is_admin, require_admin
from agent_hub.webhooks import deliveries, sizes, store

router = HubRouter()
PATH = "/v1/github/webhooks"
OPERATOR_ROLES = ("operator",)
CONTENT_TYPE = "application/json"
MAX_BODY = REQUEST_BODY_BYTES
"""The largest delivery the hub reads (1 MiB): a CI event's payload is a few KiB; GitHub caps payloads at 25 MB and
sends the large ones for pushes of many commits - a larger one is refused `413`. ADR-1937 section 4.6 raises the bound
only on the measured times of receiving, verifying and storing a body (W1, `docs/platform/measurements/
github-webhooks.md`), never by a guess."""
_AFTER_PATTERN = r"^(0|[1-9][0-9]{0,17})$"
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
REFUSALS = {
    "headers": ("request_invalid", 400),
    "signature": ("signature_invalid", 401),
    "body": ("request_invalid", 400),
    "owner_unread": ("request_invalid", 400),
    "owner": ("forbidden", 403),
    "installation": ("forbidden", 403),
    "replay": ("id_conflict", 409),
}
"""The reasons a delivery is refused and counted by (`store.count`, outcome `refused`) with the error it answers;
`installation` since 2026-12-22 (ADR-2032 S2): an `app` hook's delivery without a bound installation; `owner_unread`
since 2026-12-27: no owner can be read, before that counted `owner` and answered `403`."""


class HookRequest(BaseModel):
    """Body of `POST /v1/platform/github-hooks`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    owner: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}$")
    kind: Literal["owner", "app"] = "owner"
    app_id: int | None = Field(default=None, gt=0, le=MAX_SAFE_INTEGER)
    """The App's numeric ID, at most 2^53-1: it reaches the audit chain and every JSON answer, which take only safe
    integers (`agent_hub.audit.chain`)."""


class EmptyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


async def _in_transaction[T](context: HubContext, work: Callable[[Any], T]) -> T:
    def run() -> T:
        with transaction(context.pool) as connection:
            return work(connection)

    return await asyncio.to_thread(run)


def _on_its_own[T](context: HubContext, statement: Callable[[Any], T]) -> T:
    """`statement(connection)`, one reading statement without a transaction around it (autocommit, ADR-1191): no
    `BEGIN` and `COMMIT`, each a round trip that waits for the process's interpreter again under load."""
    with context.pool.connection() as connection:
        connection.autocommit = True
        try:
            return statement(connection)
        finally:
            if not connection.closed:
                connection.autocommit = False


async def _refuse(context: HubContext, reason: str) -> HubError:
    """Count the refusal in a transaction of its own (the error rolls back nothing it needs); its error."""
    now = context.clock()
    await _in_transaction(context, lambda c: store.count(c, "refused", reason, now))
    code, status = REFUSALS[reason]
    return HubError(code, status=status)


def _app_path(hook: store.Hook, kinds: bool) -> bool:
    """Whether the delivery is checked as an `app` hook's (module docstring, step 4): only while the switch
    `github_hook_kinds` is on (`kinds`); while it is off every hook is checked as an `owner` hook."""
    return kinds and hook.kind == store.APP


def _check(hook: store.Hook, payload: dict[str, Any], event: str, owner: str | None, kinds: bool) -> str | int | None:
    """What the route checks of the hook whose secret verified the delivery before it stores it (module docstring,
    step 4): a refusal reason (`str`), the installation whose binding the store transaction checks (`int`), or None
    when the hook speaks for it. The App webhook's own `ping` that names its App (`hook.app_id`) is the `app` hook's;
    any other delivery whose owner cannot be read (`owner` None) is `owner_unread`. An `owner` hook - and every
    hook while the switch is off - speaks for its own owner (`owner`), an `app` hook only for an installation it names
    (`installation` when it names none) whose binding the store transaction checks."""
    app_path = _app_path(hook, kinds)
    if app_path and event == "ping" and deliveries.ping_app_of(payload) == hook.app_id:
        return None
    if owner is None:
        return "owner_unread"
    if not app_path:
        return None if owner == hook.owner else "owner"
    installation = deliveries.installation_of(payload)
    return "installation" if installation is None else installation


def _parse(body: bytes) -> tuple[object, bytes]:
    """The JSON of a delivery's body (None when it is none) and the body's SHA-256 (`store.body_digest`)."""
    try:
        payload: object = json.loads(body)
    except (ValueError, RecursionError):
        payload = None
    return payload, store.body_digest(body)


def _verified(
    context: HubContext, now: Any, signature: str | None, body: bytes
) -> tuple[store.Hook, object, bytes] | None:
    """The hook whose active secret verifies the delivery, its JSON (None when it is none) and its digest; None when no
    secret verifies it. One worker step off the event loop (ADR-1191: before, three - the secrets, the HMACs, the
    parse): the active secrets in one statement on its own (`store.ACTIVE_SECRETS`, no transaction around it), returned
    to the pool before the HMACs (one per active secret over up to `MAX_BODY`), then the parse and the digest only for
    a delivery a secret verified. GitHub signs with the text pasted into its form, which is the secret's hex (the
    create route answers `secret.hex()`)."""
    hooks = _on_its_own(context, lambda connection: store.active_secrets(connection, now))
    index = deliveries.signature_valid(signature, body, [deliveries.pasted_key(hook.secret) for hook in hooks])
    if index is None:
        return None
    payload, digest = _parse(body)
    return hooks[index], payload, digest


@router.post(PATH, auth="anon", right="anon", max_body=MAX_BODY, anon_limit="webhook")
async def post_delivery(request: Request, context: Context) -> dict[str, Any]:
    event = request.headers.get("x-github-event")
    delivery_id = request.headers.get("x-github-delivery")
    signature = request.headers.get("x-hub-signature-256")
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if (
        event is None
        or deliveries.EVENT_RE.fullmatch(event) is None
        or delivery_id is None
        or deliveries.DELIVERY_RE.fullmatch(delivery_id) is None
        or content_type != CONTENT_TYPE
    ):
        raise await _refuse(context, "headers")
    body = await request.body()
    now = context.clock()
    kinds = context.config.features.enabled(GITHUB_HOOK_KINDS)
    verified = await asyncio.to_thread(_verified, context, now, signature, body)
    if verified is None:
        raise await _refuse(context, "signature")
    hook, payload, digest = verified
    if not isinstance(payload, dict):
        raise await _refuse(context, "body")
    app_path = _app_path(hook, kinds)
    owner = deliveries.owner_of(payload, event if app_path else None)
    checked = _check(hook, payload, event, owner, kinds)
    if isinstance(checked, str):
        raise await _refuse(context, checked)
    if app_path and checked is None:  # the App webhook's own ping: its row is the App's account's, whatever it names
        owner = hook.owner
    raw = store.Raw(
        delivery_id,
        hook.id,
        event,
        deliveries.action_of(payload),
        owner,
        deliveries.repo_of(payload),
        deliveries.headers_of(request.headers.items()),
        body,
        digest,
    )

    def work(connection: Any) -> int | str | None:
        # an `app` hook's installation: its binding under the order's lock
        if checked is not None and not store.bound(connection, int(hook.app_id or 0), checked):
            store.count(connection, "refused", "installation", now)
            return "installation"
        stored = store.store_received(connection, raw, now, locked=checked is not None)
        if stored is not None:  # the relay hands it on at this commit, not at its next timed pass (`webhooks.jobs`)
            store.announce(connection)
        return stored

    seq = await _in_transaction(context, work)
    if isinstance(seq, str):  # counted in the store transaction
        code, status = REFUSALS[seq]
        raise HubError(code, status=status)
    if seq is None:
        raise await _refuse(context, "replay")
    sizes.SIZES.stored(event, len(body))  # in memory, after the commit: the bytes per day of W4 (ADR-2032 S0)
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
    if principal.attributes.get("kind") != PLATFORM:  # read with the key: no statement (`keys.resolve_device`)
        raise HubError("forbidden")
    now, position = context.clock(), None if after is None else int(after)
    return await asyncio.to_thread(_on_its_own, context, lambda connection: store.feed(connection, position, now))


def _user(principal: Any) -> UUID:
    return cast(UUID, principal.principal_id)


@router.post("/v1/platform/github-hooks", auth="browser", right="platform:operator")
async def post_hook(body: HookRequest, context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    user, now, owner = _user(principal), context.clock(), body.owner.lower()
    if (body.kind == store.APP) != (body.app_id is not None):
        raise HubError("request_invalid")  # an `app` hook names its App, an `owner` hook none
    if body.kind == store.APP and not context.config.features.enabled(GITHUB_HOOK_KINDS):
        raise HubError("request_invalid")  # the kind `app` exists only while the switch is on
    named = {} if body.app_id is None else {"app_id": body.app_id}

    def work(connection: Any) -> tuple[UUID, bytes, list[UUID]]:
        if not is_admin(connection, user, OPERATOR_ROLES):
            raise HubError("forbidden")
        made = store.create_hook(connection, owner, user, now, kind=body.kind, app_id=body.app_id)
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
                detail={"owner": owner, "rotated": len(made[2]), "kind": body.kind, **named},
            ),
        )
        return made

    hook_id, secret, rotated = await _in_transaction(context, work)
    return {
        "id": str(hook_id),
        "owner": owner,
        "kind": body.kind,
        **named,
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
