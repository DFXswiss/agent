"""Routes of the agent vault (03-api.md sections 4.8 and 6.1; ADR-101, ADR-904 stage S1a).

| Route | Right |
|---|---|
| `GET /v1/vault/items?scope=&scope_id=&before=&limit=` | `user`: one page of a collection the caller reads |
| `GET /v1/vault/items/{id}` | `user`: one item the caller reads |
| `PUT /v1/vault/items/{id}` | `user`: a version of an item in a collection the caller writes (`store.put_item`) |
| `PUT /v1/vault/items/{id}/policy` | `user`: the policy of an item the caller writes (`store.set_policy`) |
| `POST /v1/vault/items/{id}/revoke` | `user`: the revocation of an item the caller writes (`store.revoke`) |
| `POST /v1/vault/items/{id}/reveal` | `user`: before the tool gives out a value of an own item (`reveal.reveal`) |
| `PUT /v1/vault/items/{id}/vm` | `user`: an item the caller writes into the VMs of an own task (`store.set_vm`) |
| `PUT /v1/vault/items/{id}/vm/sessions/{session}` | `user`: a session confirmed for SSH (`store.confirm_session`) |
| `POST /v1/device/vault/items/{id}/use` | `device:session`: the record for a session's task and tool (`store.use`) |
| `PUT /v1/vault/items/{id}/send` | `user`: a writer switches the confirmation per message (`telegram.set_send`) |
| `GET /v1/me/vault-confirmations` | `user`: the sends held for the caller, both subjects (`hold.confirmations_for`) |
| `PUT /v1/vault/items/{id}/confirmations/{operation}` | `user`: confirm or decline a held send (`hold.confirm`) |

The last three and the tool `telegram` of the use are those of ADR-904 stage S2b (`agent_hub.vault.telegram`); the use
answer of the tool `telegram` carries `held_until` and `retry_after_seconds` (both null: act now). The last two serve
the one hold of a send (`agent_hub.vault.hold`): a `telegram.send` with a vault item and, since stage S2a, a
`mail.send` with a mailbox record, whose `{id}` is then the mailbox (the caller must own it).

`device:session` of the use follows rule E-62 (`store.session`): for a session on a platform device the central
executor that serves its workgroup asks, never the runner device; for one on a device of an organization that device,
and for the items of a placed `test.run` also the target of its running attempt (`agent_hub.runplace.store.opens_item`,
ADR-1776, amendment of 2026-12-28).

Every answer carries only ciphertext and routing metadata (ADR-003). A refused use is audited before the refusal
(`403 forbidden` with `detail.reason`), so the audit keeps it although the answer is an error.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from agent_hub.credentials.routes import user_author
from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.device.access import device_view
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.events import paging
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import EVENT_BATCH_BYTES, HubRouter
from agent_hub.mailboxes import store as mailbox_store
from agent_hub.notifications.rules import Notification, publish_rows_async
from agent_hub.orgs.routes import parse_id, user_id
from agent_hub.sessions.effects import Effects
from agent_hub.vault import hold, reveal, store, telegram

router = HubRouter()
MAX_SAFE_INTEGER = 2**53 - 1
UUID7 = r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
Uuid = Annotated[str, Field(pattern=UUID7)]
Version = Annotated[int, Field(strict=True, ge=0, le=MAX_SAFE_INTEGER)]
Tool = Literal["browser", "mail", "web_request", "ssh", "totp", "test_env", "work_env", "vm_file", "telegram"]


class PutBody(BaseModel):
    """Body of `PUT /v1/vault/items/{id}` (the record form is checked by `store`)."""

    model_config = ConfigDict(extra="forbid")
    record: dict[str, Any]
    expected_version: Version
    expires_at: str | None = None


class PolicyFields(BaseModel):
    """`policy` of `PUT /v1/vault/items/{id}/policy`."""

    model_config = ConfigDict(extra="forbid")
    wgs: list[Uuid] = Field(max_length=store.MAX_POLICY_WGS)
    tasks: list[Uuid] | None = Field(max_length=store.MAX_POLICY_TASKS)
    tools: list[Tool] | None = Field(max_length=len(store.TOOLS))


class PolicyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    policy: PolicyFields


class EmptyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OwnProofBody(BaseModel):
    """The proof of an agent with full access (ADR-4880): the ID of the statement the hub answered and the agent's
    signature over it."""

    model_config = ConfigDict(extra="forbid")
    proof_id: Uuid
    signature: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{86}$")]


class RevealBody(BaseModel):
    """Body of `POST /v1/vault/items/{id}/reveal`: the version of the item the tool opened and the name of the field
    it is about to give out, never its value; `proof` only from an agent, on its second request."""

    model_config = ConfigDict(extra="forbid")
    version: Annotated[int, Field(strict=True, ge=1, le=MAX_SAFE_INTEGER)]
    field: Annotated[str, Field(pattern=reveal.FIELD)]
    proof: OwnProofBody | None = None


class VmBody(BaseModel):
    """Body of `PUT /v1/vault/items/{id}/vm`: the task the item is released into the VMs of (null: the release ends)
    and for how many minutes (ADR-904 decision 3)."""

    model_config = ConfigDict(extra="forbid")
    task_id: Uuid | None
    minutes: int = Field(default=store.MAX_VM_MINUTES, strict=True, ge=1, le=store.MAX_VM_MINUTES)
    confirm: bool = Field(default=False, strict=True)
    """The owner's confirmation per session of the tool `ssh` (ADR-904 decision 9): off unless the owner sets it."""


class UseBody(BaseModel):
    """Body of `POST /v1/device/vault/items/{id}/use`."""

    model_config = ConfigDict(extra="forbid")
    session_id: Uuid
    tool: Tool
    operation_id: Uuid | None = None
    """The operation of the tool `telegram` (ADR-904 stage S2b; required there, `store.use`)."""


async def _in_transaction[T](context: HubContext, work: Callable[[Any], T]) -> T:
    def run() -> T:
        with context.pool.connection() as connection, connection.transaction():
            return work(connection)

    return await asyncio.to_thread(run)


def _path(text: str, *, write: bool = False) -> UUID:
    found = parse_id(text)
    if found is None:
        raise HubError("forbidden" if write else "not_found")
    return found


def _expiry(text: str | None) -> Any:
    if text is None:
        return None
    try:
        return parse_time(text)
    except CryptoError:
        raise HubError("request_invalid", detail={"pointers": ["/expires_at"]}) from None


@router.get("/v1/vault/items", auth="browser", right="user", read_resource="vault.items")
async def get_items(
    context: Context,
    principal: CurrentPrincipal,
    *,
    scope: str = "",
    scope_id: str = "",
    before: str | None = None,
    limit: str | None = None,
) -> dict[str, Any]:
    user, found_id = user_id(principal), _path(scope_id)
    if scope not in store.SCOPES:
        raise HubError("not_found")
    # always one page: a collection has no fixed count (KONZEPT A5), so there is no capped mode
    window = paging.page(before, limit, UUID)

    def work(connection: Any) -> dict[str, Any]:
        found = store.collection(connection, scope, found_id)
        store.require(connection, user, found, write=False)
        return store.items_of(connection, found, window)

    return await _in_transaction(context, work)


@router.get("/v1/vault/items/{id}", auth="browser", right="user", read_resource="vault.item")
async def get_item(context: Context, principal: CurrentPrincipal, id: str) -> dict[str, Any]:
    user, item_id = user_id(principal), _path(id)
    return await _in_transaction(context, lambda c: store.readable(c, user, item_id).meta())


@router.put("/v1/vault/items/{id}", auth="browser", right="user", max_body=EVENT_BATCH_BYTES)
async def put_item(context: Context, principal: CurrentPrincipal, id: str, body: PutBody) -> dict[str, Any]:
    user, item_id, now = user_id(principal), _path(id, write=True), context.clock()
    write = store.Write(body.record, body.expected_version, _expiry(body.expires_at))

    def work(connection: Any) -> int:
        author = user_author(connection, principal)
        return store.put_item(connection, item_id=item_id, write=write, author=author, user=user, now=now)

    return {"version": await _in_transaction(context, work)}


@router.put("/v1/vault/items/{id}/policy", auth="browser", right="user")
async def put_policy(context: Context, principal: CurrentPrincipal, id: str, body: PolicyBody) -> dict[str, Any]:
    user, item_id, now = user_id(principal), _path(id, write=True), context.clock()
    fields = body.policy
    policy = store.Policy(
        tuple(fields.wgs),
        None if fields.tasks is None else tuple(fields.tasks),
        None if fields.tools is None else tuple(fields.tools),
    )

    def work(connection: Any) -> dict[str, Any]:
        item = store.writable(connection, user, item_id)
        store.set_policy(connection, item, policy, ("user", user), now)
        return policy.json()

    return {"policy": await _in_transaction(context, work)}


@router.post("/v1/vault/items/{id}/revoke", auth="browser", right="user")
async def post_revoke(context: Context, principal: CurrentPrincipal, id: str, body: EmptyBody) -> dict[str, Any]:
    user, item_id, now = user_id(principal), _path(id, write=True), context.clock()

    def work(connection: Any) -> str:
        item = store.writable(connection, user, item_id)
        return format_time(store.revoke(connection, item, ("user", user), now))

    return {"revoked_at": await _in_transaction(context, work)}


@router.post("/v1/vault/items/{id}/reveal", auth="browser", right="user")
async def post_reveal(context: Context, principal: CurrentPrincipal, id: str, body: RevealBody) -> dict[str, Any]:
    """Before the agent tool gives out one value of an item of the caller's own personal collection
    (`agent_hub.vault.reveal`): the person's own identity with its request alone, the person's agent with full access
    with the proof of its own key - its first request answers the statement to sign (`proof`), its second carries the
    signature. The agent of an ordinary session, and every agent without full access, is `403 forbidden`
    `human_only`. No request and no answer carries a value."""
    user, now = user_id(principal), context.clock()
    shown = reveal.Shown(_path(id), body.version, body.field)
    signed = None if body.proof is None else (UUID(body.proof.proof_id), body.proof.signature)

    def work(connection: Any) -> tuple[dict[str, Any], list[Notification]]:
        return reveal.reveal(connection, user=user, caller=principal, shown=shown, signed=signed, now=now)

    answer, told = await _in_transaction(context, work)
    await publish_rows_async(context, told)  # after the commit: telling the person never holds the act
    return answer


@router.put("/v1/vault/items/{id}/vm", auth="browser", right="user")
async def put_vm(context: Context, principal: CurrentPrincipal, id: str, body: VmBody) -> dict[str, Any]:
    user, item_id, now = user_id(principal), _path(id, write=True), context.clock()
    task_id = None if body.task_id is None else UUID(body.task_id)

    def work(connection: Any) -> dict[str, Any] | None:
        item = store.writable(connection, user, item_id)
        release = store.set_vm(
            connection, item, task_id, minutes=body.minutes, user=user, now=now, confirm=body.confirm
        )
        return None if release is None else release.json()

    return {"vm": await _in_transaction(context, work)}


@router.put("/v1/vault/items/{id}/vm/sessions/{session}", auth="browser", right="user")
async def put_vm_session(
    context: Context, principal: CurrentPrincipal, id: str, session: str, body: EmptyBody
) -> dict[str, Any]:
    user, item_id, now = user_id(principal), _path(id, write=True), context.clock()
    session_id = _path(session)

    def work(connection: Any) -> dict[str, Any]:
        item = store.writable(connection, user, item_id)
        return store.confirm_session(connection, item, session_id, user=user, now=now).json()

    return {"vm": await _in_transaction(context, work)}


@router.post("/v1/device/vault/items/{id}/use", auth="device", right="device:session")
async def post_use(context: Context, principal: ActiveDevice, id: str, body: UseBody) -> dict[str, Any]:
    device, item_id, now = device_id(principal), _path(id), context.clock()
    root_key, effects = context.config.platform_root_key, Effects()

    def work(connection: Any) -> store.Use:
        return store.use(
            connection,
            item_id,
            view=device_view(connection, device, root_key),
            device=device,
            session_id=body.session_id,
            tool=body.tool,
            now=now,
            root_key=root_key,
            operation_id=body.operation_id,
            effects=effects,
        )

    found = await _in_transaction(context, work)
    effects.flush()
    if found.reason is not None:
        raise HubError("forbidden", detail={"reason": found.reason})
    item = found.item
    meta = item.meta()
    answer = {key: meta[key] for key in ("id", "scope", "scope_id", "kind", "version", "record")}
    if body.tool == store.SSH_TOOL:  # ADR-904 decision 9: a confirmed key serves only a VM of the session alone
        answer["session_vm_only"] = store.session_vm_only(item)
        answer["valid_seconds"] = store.SSH_VALID_SECONDS
    if body.tool == store.TELEGRAM_TOOL:  # ADR-904 decision 8: a send held for the owner's confirmation
        held = found.held_until
        answer["held_until"] = None if held is None else format_time(held)
        answer["retry_after_seconds"] = None if held is None else telegram.ASK_AGAIN_SECONDS
    return answer


# --- the owner's Telegram account (ADR-904 stage S2b) ---


class SendBody(BaseModel):
    """Body of `PUT /v1/vault/items/{id}/send`."""

    model_config = ConfigDict(extra="forbid")
    confirm: bool = Field(strict=True)


class ConfirmBody(BaseModel):
    """Body of `PUT /v1/vault/items/{id}/confirmations/{operation}`."""

    model_config = ConfigDict(extra="forbid")
    allow: bool = Field(strict=True)


@router.put("/v1/vault/items/{id}/send", auth="browser", right="user")
async def put_send(context: Context, principal: CurrentPrincipal, id: str, body: SendBody) -> dict[str, Any]:
    user, item_id, now = user_id(principal), _path(id, write=True), context.clock()

    def work(connection: Any) -> dict[str, Any]:
        item = store.writable(connection, user, item_id)
        return store.send_json(telegram.set_send(connection, item, body.confirm, user=user, now=now))

    return {"send": await _in_transaction(context, work)}


@router.get("/v1/me/vault-confirmations", auth="browser", right="user", read_resource="me.vault_confirmations")
async def get_confirmations(context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    user, now = user_id(principal), context.clock()
    return {"confirmations": await _in_transaction(context, lambda c: hold.confirmations_for(c, user, now))}


@router.put("/v1/vault/items/{id}/confirmations/{operation}", auth="browser", right="user")
async def put_confirmation(
    context: Context, principal: CurrentPrincipal, id: str, operation: str, body: ConfirmBody
) -> dict[str, Any]:
    """`{id}` is the subject of the hold (`agent_hub.vault.hold`): a vault item the caller writes, or an own mailbox
    record for a held `mail.send` (ADR-904 stage S2a)."""
    user, subject_id, now = user_id(principal), _path(id, write=True), context.clock()
    operation_id, effects = _path(operation), Effects()

    def work(connection: Any) -> dict[str, Any]:
        if hold.subject_of(connection, subject_id, operation_id) == hold.MAILBOX:
            mailbox_store.own(connection, subject_id, user)
        else:
            store.writable(connection, user, subject_id)
        return hold.confirm(connection, subject_id, operation_id, user=user, allow=body.allow, now=now, effects=effects)

    confirmation = await _in_transaction(context, work)
    effects.flush()
    return {"confirmation": confirmation}
