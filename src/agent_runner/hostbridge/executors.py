"""Executors of the laptop bridge's operations - `host.exec` and `host.file` (stage S4a), `host.applescript` and
`host.browser.*` (stage S4b) - (ADR-904 section 4; 05-runner.md section 12.3f; `<area>/executors.py:EXECUTORS`).

The owner's laptop bridge runs the operation, never this device. The executor asks the hub (`POST
/v1/device/host/request` with the operation, its session, the attempt and the session's `wait_seconds`; the first ask
also with the whole parameters sealed under the workgroup key and signed by this device, kind `host.params`
(`sealed_params`), which the hub holds only in memory and hands to the bridge - the `operation.params` event holds
only their stored form, without the standard input or the content to write, owner decision of 2026-12-12) and carries
out the hub's answer:

- `{outcome: "pending"}`: the hub held the request as long as it holds one; the executor asks again at once with the
  same body (the hub decides how long the request lives, rule E-76);
- `{outcome: "ok", answer}`: the bridge's sealed answer, opened and verified by `answer.open_answer`;
- `{outcome: "failed", code, message}`: the operation fails with that code and sentence;
- anything else is `upstream_error` (`BROKEN`).

Nothing here is retried: a host operation runs at most once (a command run twice may do harm), so a hub that cannot be
reached or refuses fails the operation (`hub_unreachable`, `upstream_error`) without `retryable`, and the session checks
the effect before it asks again. Nothing of the parameters or the result is logged on this device; the hub writes the
audit `host.use` without content.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from agent_runner.crypto.ids import uuid7
from agent_runner.hostbridge import answer
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.orgs.db import session as db_session
from agent_runner.sessions.records import time_text
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.outbox import event_draft
from agent_runner.sync.runtime import runtime

TARGET = "/v1/device/host/request"
PARAMS_KIND = "host.params"
NO_KEY = "This device holds no key of the workgroup yet to seal the parameters for the laptop bridge; nothing ran."
CODES = frozenset(
    {
        "rights_denied",
        "host_offline",
        "limit_exceeded",
        "timeout",
        "params_invalid",
        "not_found",
        "size_exceeded",
        "upstream_error",
    }
)
"""The codes the hub answers (`contracts/api/device-host-request.response.json`)."""
MAX_MESSAGE = 1200
UNREACHABLE = (
    "The platform could not reach the hub for the laptop bridge; the operation may have reached the laptop. Check its"
    " effect before asking again."
)
BROKEN = "The hub answered the laptop bridge's operation with something that is no answer."
REFUSED = "The hub refused the laptop bridge's operation of this device ({code}); nothing ran."


def _message(value: Any) -> str | None:
    if not isinstance(value, str) or not 0 < len(value) <= MAX_MESSAGE or not all(" " <= c <= "~" for c in value):
        return None
    return value


def failure(found: Mapping[str, Any]) -> OperationFailed:
    """The failure a `failed` answer names, or `upstream_error` for one that is malformed."""
    code, message = found.get("code"), _message(found.get("message"))
    if code in CODES and message is not None:
        return OperationFailed(str(code), message=message)
    return OperationFailed("upstream_error", message=BROKEN)


async def sealed_params(ctx: OperationContext, sync: Any) -> dict[str, object]:
    """The operation's whole parameters sealed for the bridge (module docstring): the event format of 04-crypto.md
    section 4.3 with the kind `PARAMS_KIND` under the current workgroup epoch, signed by this device - never stored or
    sent as an event. `upstream_error` (`NO_KEY`) while the device holds no workgroup key."""
    op = ctx.operation
    draft = event_draft(
        id=uuid7(),
        org=op.org_id,
        scope="wg",
        scope_id=op.wg_id,
        wg=op.wg_id,
        task=op.task_id,
        session=op.session_id,
        kind=PARAMS_KIND,
        ref=op.id,
        ts=time_text(ctx.env.wall()),
        body={"operation_id": op.id, "type": op.type, "params": dict(op.params)},
    )
    async with db_session(ctx.context.pool) as conn:
        sealed: dict[str, object] | None = await sync.pusher.sealer.seal(conn, draft)
    if sealed is None:
        raise OperationFailed("upstream_error", message=NO_KEY)
    return sealed


async def request(ctx: OperationContext) -> dict[str, Any]:
    sync = runtime(ctx.context)
    if sync is None:
        raise OperationFailed("hub_unreachable", message=UNREACHABLE)
    wait = ctx.params.get("wait_seconds", 0)
    body: dict[str, Any] = {
        "operation_id": str(ctx.operation.id),
        "session_id": str(ctx.operation.session_id),
        "attempt": ctx.attempt,
        "wait_seconds": wait if type(wait) is int else 0,
        "params": await sealed_params(ctx, sync),
    }
    while True:
        try:
            found = await sync.client.request("POST", TARGET, body)
            body.pop("params", None)  # the hub holds them from the first ask on
        except HubTransportError:
            raise OperationFailed("hub_unreachable", message=UNREACHABLE) from None
        except HubRefusal as refused:
            if refused.status == 429 or refused.status >= 500:
                raise OperationFailed("hub_unreachable", message=UNREACHABLE) from None
            raise OperationFailed("upstream_error", message=REFUSED.format(code=refused.code)) from None
        outcome = found.get("outcome")
        if outcome == "pending":
            continue
        if outcome == "ok":
            return await answer.open_answer(ctx.context, ctx.operation, ctx.session.owner_id, found.get("answer"))
        if outcome == "failed":
            raise failure(found)
        raise OperationFailed("upstream_error", message=BROKEN)


TYPES = (
    "host.exec",
    "host.file",
    "host.applescript",
    "host.browser.navigate",
    "host.browser.snapshot",
    "host.browser.click",
    "host.browser.type",
    "host.browser.evaluate",
    "host.browser.screenshot",
)
"""The operations of the laptop bridge (stages S4a and S4b); each takes the same path."""
EXECUTORS: dict[str, Callable[..., Any]] = dict.fromkeys(TYPES, request)
