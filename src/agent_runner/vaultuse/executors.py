"""Executor of `web.request` (ADR-101 decision 2, ADR-904 stage S1b; 05-runner.md section 12.3b;
`<area>/executors.py:EXECUTORS`).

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

from collections.abc import Callable
from typing import Any

from agent_runner.operations.extensions import CheckFailed, OperationContext, OperationFailed
from agent_runner.vaultuse import item, web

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
    raise failed


EXECUTORS: dict[str, Callable[..., Any]] = {"web.request": web_request}
