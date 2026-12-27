"""Executors of `web.request` (ADR-101 decision 2, ADR-904 stage S1b; 05-runner.md section 12.3b) and of
`telegram.find` and `telegram.send` (ADR-904 stage S2b; 05-runner.md section 12.3e) (`<area>/executors.py:EXECUTORS`).

**Telegram**: the device asks the hub for the `telegram_account` item with the tool `telegram` and the operation; the
hub decides (rule E-76) and may hold a `telegram.send` for the owner's confirmation - the device then sends nothing and
asks again after the seconds the hub names. The item is opened and its account checked at the first answer
(`telegramform.account`), so a send that could never leave fails before anything is waited for. The client code
(`telegram`, with the client library) is imported only when such an operation runs: a device without the library
loads every other executor and fails a Telegram operation visibly (`NO_LIBRARY`); only the central executor runs them
for sessions on platform devices (rule E-62), and it installs the library with the package. A failure before the
message left (no connection, the session refused, the chat unknown) says nothing was sent and may be retried when it was
the connection; once it left, a broken connection says it may have been sent and is never retried, and a `telegram.send`
found running after a restart is never run again (`pipeline.INTERRUPTED_TEXTS`). After the item was opened every
outcome writes `vault.telegram` through the outbox (operation, scope, find or send, count, outcome) - never a chat, a
name or a text.

The device that executes the operation - the one rule E-62 names, which the hub checks again at the use (`item`) - asks
the hub for the vault item for the session and the tool `web_request`, opens it in memory, puts the secret in place
(`web.prepare`), sends the one HTTPS request itself (`web.send`) and returns the answer with every occurrence of the
secret masked. No work VM, no slot, nothing in the session: the session names the item by its ID and never gets the
secret. A refusal of the hub or of the item reaches the session with its reason (E-05).

**Audit**: the hub writes `vault.use` for every use it decides. After the item was opened, every attempt writes
`vault.web_request` through the outbox (target the item) with the operation, the item's collection scope, the method,
the host, the HTTP status (null without an answer), the bytes read and the outcome - never the secret, a header, the
path, the query or the body.
"""

from __future__ import annotations

import asyncio
import importlib
from collections.abc import Callable
from types import ModuleType
from typing import Any

from agent_runner.operations.extensions import CheckFailed, OperationContext, OperationFailed
from agent_runner.vaultuse import item, telegramform, web

TOOL = "web_request"
"""The tool of the item's policy (`agent_hub.vault.store.TOOLS`)."""
KINDS = frozenset({"api_key", "login"})


async def _audit(ctx: OperationContext, found: item.Opened, status: int | None, read: int, outcome: str) -> None:
    op, env = ctx.operation, ctx.env
    wanted = web.target(ctx.params["url"])
    row = {
        "action": "vault.web_request",
        "result": "ok" if outcome == "ok" else "failed",
        "task_id": op.task_id,
        "session_id": op.session_id,
        "target_kind": "vault_item",
        "target_id": found.item_id,
        "detail": {
            "operation_id": op.id,
            "scope": found.scope,
            "method": str(ctx.params.get("method", "GET")),
            "host": "" if wanted is None else wanted.host,
            "status": status,
            "bytes": read,
            "result": outcome,
        },
    }
    async with env.transaction() as conn:
        await env.outbox.enqueue(conn, "audit", row)


async def web_request(ctx: OperationContext) -> dict[str, Any]:
    params = ctx.params
    try:
        found = await item.use(ctx.context, str(ctx.operation.session_id), str(params["item"]), TOOL, KINDS)
    except CheckFailed as refused:
        retryable = refused.code == "hub_unreachable"
        raise OperationFailed(refused.code, retryable=retryable, message=refused.message) from None
    retried = params.get("method", "GET") in web.RETRIED
    try:
        result = await web.send(web.prepare(params, found))
    except CheckFailed as refused:
        outcome, failed = refused.code, OperationFailed(refused.code, message=refused.message)
    except web.Failed as broken:
        retryable = retried and broken.retryable
        outcome, failed = broken.code, OperationFailed(broken.code, retryable=retryable, message=broken.message)
    else:
        await _audit(ctx, found, int(result["status"]), int(result["body_bytes"]), "ok")
        return result
    await _audit(ctx, found, None, 0, outcome)
    try:
        raise failed
    finally:  # no cycle with its traceback (`GitHubClient._ask`)
        del failed


# --- the owner's Telegram account (ADR-904 stage S2b) ---

TELEGRAM_TOOL = "telegram"
TELEGRAM_KINDS = frozenset({telegramform.KIND})
TELEGRAM_WORDS = item.Words(
    reasons={
        **item.REASONS,
        "tool": (
            "The vault item's policy does not allow Telegram; nothing was read or sent. The owner allows it with"
            " agent-platform vault policy --tool telegram (or --any-tool)."
        ),
        "kind": "The vault item is no Telegram account (kind telegram_account); nothing was read or sent.",
        "declined": "The owner of the Telegram account declined this message; nothing was sent.",
        "unconfirmed": "The owner of the Telegram account did not confirm this message in time; nothing was sent.",
        "rate": (
            "The hub allows only a few messages a minute with one Telegram account; nothing was sent. Send it in a"
            " minute, and do not send in a loop."
        ),
    },
    central=item.CENTRAL.replace("vault items", "the Telegram account").replace("nothing was sent", "nothing was done"),
    kind="A vault item of kind {kind} is no Telegram account; use an item of kind telegram_account.",
    codes={"rate": "limit_exceeded"},
)


NO_LIBRARY = (
    "This device has no Telegram client library (telethon), so it reads and sends nothing with a Telegram account;"
    " the central executor of the platform has it. Nothing was read or sent."
)


def _library() -> ModuleType:
    """The client code of `telegram`, imported only when a Telegram operation runs, so a device without the library
    loads every other executor (`agent_runner.registry`); without it the operation fails visibly (`NO_LIBRARY`)."""
    try:
        return importlib.import_module("agent_runner.vaultuse.telegram")
    except ImportError:
        raise OperationFailed("upstream_error", message=NO_LIBRARY) from None


async def _telegram_audit(
    ctx: OperationContext, found: telegramform.Account, action: str, count: int, result: str
) -> None:
    op, env = ctx.operation, ctx.env
    row = {
        "action": "vault.telegram",
        "result": "ok" if result == "ok" else "failed",
        "task_id": op.task_id,
        "session_id": op.session_id,
        "target_kind": "vault_item",
        "target_id": found.item_id,
        "detail": {"operation_id": op.id, "scope": found.scope, "action": action, "count": count, "result": result},
    }
    async with env.transaction() as conn:
        await env.outbox.enqueue(conn, "audit", row)


def _failed(refused: CheckFailed, *, retryable: bool = False) -> OperationFailed:
    return OperationFailed(refused.code, retryable=retryable, message=refused.message)


async def _telegram_account(ctx: OperationContext) -> telegramform.Account:
    """The account for the operation once the hub allows it (`telegram` module docstring): the item is opened and
    checked at the first answer - before a hold is waited for -, and while the hub holds a `telegram.send` the device
    asks again after the seconds the hub names (rule E-76)."""
    op = ctx.operation
    while True:
        try:
            found, answer = await item.use_answer(
                ctx.context,
                str(op.session_id),
                str(ctx.params["item"]),
                TELEGRAM_TOOL,
                TELEGRAM_KINDS,
                words=TELEGRAM_WORDS,
                operation_id=str(op.id),
            )
            account = telegramform.account(found)
            again = telegramform.held(answer)
        except CheckFailed as refused:
            raise _failed(refused, retryable=refused.code == "hub_unreachable") from None
        if again is None:
            return account
        await asyncio.sleep(again)


async def _telegram(ctx: OperationContext, action: str) -> dict[str, Any]:
    """One Telegram operation: the library, the account once the hub allows it, the run, and `vault.telegram` for
    every outcome after the item was opened (`telegram` module docstring)."""
    library = _library()
    found = await _telegram_account(ctx)
    run = library.run_find if action == "find" else library.run_send
    try:
        result: dict[str, Any] = await run(found, ctx.params)
    except library.Failed as broken:
        await _telegram_audit(ctx, found, action, 0, broken.code)
        raise OperationFailed(broken.code, retryable=broken.retryable, message=broken.message) from None
    count = len(result["chats"]) + len(result["messages"]) if action == "find" else 1
    await _telegram_audit(ctx, found, action, count, "ok")
    return result


async def telegram_find(ctx: OperationContext) -> dict[str, Any]:
    """`telegram.find`: the owner's dialogs, or the messages of one chat (`telegram` module docstring)."""
    return await _telegram(ctx, "find")


async def telegram_send(ctx: OperationContext) -> dict[str, Any]:
    """`telegram.send`: one plain-text message to a chat as the owner (`telegram` module docstring); never retried
    once the request may have left the device."""
    return await _telegram(ctx, "send")


EXECUTORS: dict[str, Callable[..., Any]] = {
    "web.request": web_request,
    "telegram.find": telegram_find,
    "telegram.send": telegram_send,
}
