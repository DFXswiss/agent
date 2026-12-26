"""Executor of `loki.query` (ADR-775 sections 1 and 4; 05-runner.md section 12.3a; `<area>/executors.py:EXECUTORS`).

The hub runs the query, never this device (rule E-62, ADR-538: a runner device holds no credential and runs no
operation with one): the executor checks the rule of the permitted provider families again (`access.check`, the model
may have changed since
the pre-check) and sends the attempt to the hub (`POST /v1/device/loki/query` with the operation, its session, the
attempt and the checked parameters). The hub checks the workgroup's release, the model rule over its own records, the
parameters and its bounds, queries the log store with its own login and answers:

- `{outcome: "ok", result}`: the result (`contracts/ops/objects.json#/$defs/result_loki_query`) is the operation's
  result; it reaches the task's history sealed under the workgroup key like every result;
- `{outcome: "failed", code, message, retryable}`: the operation fails with that code, sentence and retry flag (the
  hub's refusals and the log store's, in plain words);
- `{outcome: "pending"}`: the hub admitted the query and runs it after the request (ADR-1191): the executor asks again
  with the same body every `ASK_SECONDS` until the answer is there. It ends `WAIT_SECONDS` after the admission's answer
  at the latest, also inside a wait or an ask the hub has not answered yet (`timeout`, retryable; `hub_unreachable`,
  retryable, when the hub answered no further ask). While it waits, an ask the hub does not answer is asked again.
  Only a hub that reads `loki.pending` of this runner's announcement answers it;
- anything else is `upstream_error` (`BROKEN`).

A hub that cannot be reached, or answers `429` or `5xx`, is `hub_unreachable`, retryable. Any other refusal of the hub
(`404 not_found`: the hub does not know this operation of this device's session; `400`, `403`) is `upstream_error`
naming the hub's code, not retried: a repetition would be refused the same way. Nothing of the result is logged on
this device; the hub writes the audit `loki.read`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from typing import Any, cast

from agent_runner.loki import access
from agent_runner.operations.extensions import CheckFailed, OperationContext, OperationFailed
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

TARGET = "/v1/device/loki/query"
CODES = frozenset({"rights_denied", "limit_exceeded", "params_invalid", "upstream_error", "timeout"})
"""The codes the hub answers (`contracts/api/device-loki-query.response.json`)."""
MAX_MESSAGE = 1200
UNREACHABLE = "The platform could not reach the hub for the log query; try again."
SLOW = "The hub has no answer of the log store yet; try again later."
ASK_SECONDS = 0.25
WAIT_SECONDS = 40.0
"""Longer than the hub works on one query: 20 s for the log store, then the shaping and the record."""
BROKEN = "The hub answered the log query with something that is no result."
REFUSED = "The hub refused the log query of this device ({code}); nothing was read."


def _message(value: Any) -> str | None:
    if not isinstance(value, str) or not 0 < len(value) <= MAX_MESSAGE or not all(" " <= c <= "~" for c in value):
        return None
    return value


def outcome(answer: Mapping[str, Any]) -> dict[str, Any]:
    """The result of the hub's answer, or the failure it names (module docstring)."""
    result = answer.get("result")
    if answer.get("outcome") == "ok" and isinstance(result, dict):
        return result
    code, message, retryable = answer.get("code"), _message(answer.get("message")), answer.get("retryable")
    if answer.get("outcome") == "failed" and code in CODES and message is not None and isinstance(retryable, bool):
        raise OperationFailed(str(code), retryable=retryable, message=message)
    raise OperationFailed("upstream_error", message=BROKEN)


async def _ask(sync: Any, body: Mapping[str, Any]) -> Mapping[str, Any]:
    """One request to the hub; its refusal as the operation's failure (module docstring)."""
    try:
        return cast(Mapping[str, Any], await sync.client.request("POST", TARGET, body))
    except HubTransportError:
        raise OperationFailed("hub_unreachable", retryable=True, message=UNREACHABLE) from None
    except HubRefusal as refused:
        if refused.status == 429 or refused.status >= 500:
            raise OperationFailed("hub_unreachable", retryable=True, message=UNREACHABLE) from None
        raise OperationFailed("upstream_error", message=REFUSED.format(code=refused.code)) from None


async def _asked_again(sync: Any, body: Mapping[str, Any]) -> Mapping[str, Any]:
    """The answer of an admitted query (module docstring)."""
    unreached: OperationFailed | None = None
    answered = False
    try:
        async with asyncio.timeout(WAIT_SECONDS):
            while True:
                await asyncio.sleep(ASK_SECONDS)
                try:
                    answer = await _ask(sync, body)
                except OperationFailed as unanswered:
                    if not unanswered.retryable:
                        raise
                    unreached = unanswered
                    continue
                if answer.get("outcome") != "pending":
                    return answer
                answered = True
    except TimeoutError:
        if unreached is not None and not answered:
            try:
                raise unreached from None
            finally:  # no cycle with its traceback (`GitHubClient._ask`)
                del unreached
        raise OperationFailed("timeout", retryable=True, message=SLOW) from None


async def query(ctx: OperationContext) -> dict[str, Any]:
    try:
        await access.check(ctx.context, ctx.session)
    except CheckFailed as refused:
        raise OperationFailed(refused.code, message=refused.message) from None
    sync = runtime(ctx.context)
    if sync is None:
        raise OperationFailed("hub_unreachable", retryable=True, message=UNREACHABLE)
    body = {
        "operation_id": str(ctx.operation.id),
        "session_id": str(ctx.operation.session_id),
        "attempt": ctx.attempt,
        "params": dict(ctx.params),
    }
    answer = await _ask(sync, body)
    if answer.get("outcome") == "pending":
        answer = await _asked_again(sync, body)
    return outcome(answer)


EXECUTORS: dict[str, Callable[..., Any]] = {"loki.query": query}
