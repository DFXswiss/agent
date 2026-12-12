"""U-RUN-vault-executor (ADR-101 decision 2, ADR-904 stage S1b): the executor of `web.request`.

- the device asks the hub for the item, sends the request itself and returns the masked answer; the session never
  gets the secret;
- a refusal of the hub fails the operation with its reason, before anything is opened or sent, and writes no audit of
  the device (the hub audits `vault.use`);
- every attempt after the item was opened writes `vault.web_request` with method, host, status, bytes and outcome -
  never the secret, a header, the path or the body;
- a failure without an answer is retried only for `GET` and `HEAD`.

Unit runs against the credential rig's hub (contract-checked `POST /v1/device/vault/items/{id}/use`), the address
double and a real store."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest

from agent_hub.outbox.bodies import AuditBody
from agent_runner.operations.extensions import OperationFailed
from agent_runner.vaultuse import executors, item, web
from agent_runner.vaultuse.executors import web_request
from tests.platform.runner.credentials.kit import Env, kit_env
from tests.platform.runner.loki.kit import OpEnv, operation_context

from .kit import ITEM, KEY, ORIGIN, address, api_key_body, record, serve_use, use_answer

PARAMS = {"item": ITEM, "url": f"{ORIGIN}/v1/accounts?page=2"}


def run(dsn: str, body: Callable[[Env, OpEnv], Awaitable[None]]) -> None:
    async def main() -> None:
        async with kit_env(dsn) as env:
            await body(env, OpEnv(env))

    asyncio.run(main())


def _address(monkeypatch: pytest.MonkeyPatch, handler: Callable[[httpx.Request], httpx.Response]) -> list[Any]:
    return address(monkeypatch, handler)


async def _fails(env: Env, op_env: OpEnv, params: dict[str, Any]) -> OperationFailed:
    with pytest.raises(OperationFailed) as failed:
        await web_request(operation_context(env, op_env, params))
    return failed.value


def _audit(env: Env, op_env: OpEnv) -> dict[str, Any]:
    """The one audit row of the attempt, as the hub takes it from the outbox (`agent_hub.outbox.bodies.AuditBody`)."""
    [row] = op_env.audits()
    env.hub.check("audit/vault.web_request.json", row["detail"])
    AuditBody.model_validate(row)
    assert KEY not in json.dumps(row)
    return row


def test_the_device_sends_the_request_and_the_session_gets_the_masked_answer(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"token": request.headers["authorization"]})

    sent = _address(monkeypatch, handler)

    async def body(env: Env, op_env: OpEnv) -> None:
        seen = serve_use(env.hub, [(200, use_answer(record(api_key_body())))])
        ctx = operation_context(env, op_env, {**PARAMS, "method": "POST", "body": "{}"})
        result = await web_request(ctx)
        env.hub.check("ops/web.request.result.json", result)
        assert seen == [(ITEM, {"session_id": ctx.operation.session_id, "tool": "web_request"})]
        assert sent[0].headers["authorization"] == f"Bearer {KEY}"
        assert json.loads(result["body"]) == {"token": "Bearer [hidden]"}
        assert KEY not in json.dumps(result)
        assert KEY not in env.log()
        row = _audit(env, op_env)
        assert row == {
            "action": "vault.web_request",
            "result": "ok",
            "task_id": ctx.operation.task_id,
            "session_id": ctx.operation.session_id,
            "target_kind": "vault_item",
            "target_id": ITEM,
            "detail": {
                "operation_id": ctx.operation.id,
                "scope": "wg",
                "method": "POST",
                "host": "api.example.com",
                "status": 200,
                "bytes": result["body_bytes"],
                "result": "ok",
            },
        }

    run(store_dsn, body)


@pytest.mark.parametrize(
    ("status", "code", "retryable"), [(403, "rights_denied", False), (503, "hub_unreachable", True)]
)
def test_a_refusal_of_the_hub_sends_nothing(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, status: int, code: str, *, retryable: bool
) -> None:
    sent = _address(monkeypatch, lambda _request: httpx.Response(200))

    async def body(env: Env, op_env: OpEnv) -> None:
        serve_use(env.hub, [(status, {"error": "forbidden" if status == 403 else "unavailable"})])
        failed = await _fails(env, op_env, PARAMS)
        assert (failed.code, failed.retryable) == (code, retryable)
        assert failed.message in (item.CENTRAL, item.UNREACHABLE)
        assert (sent, op_env.audits()) == ([], [])

    run(store_dsn, body)


def test_an_item_that_does_not_fit_is_audited_and_never_sent(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    sent = _address(monkeypatch, lambda _request: httpx.Response(200))

    async def body(env: Env, op_env: OpEnv) -> None:
        serve_use(env.hub, [(200, use_answer(record(api_key_body({"key": KEY}))))])
        failed = await _fails(env, op_env, PARAMS)
        assert (failed.code, failed.message, failed.retryable) == ("rights_denied", web.NO_ORIGIN, False)
        assert sent == []
        detail = _audit(env, op_env)["detail"]
        assert (detail["status"], detail["bytes"], detail["result"]) == (None, 0, "rights_denied")

    run(store_dsn, body)


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_an_answer_in_another_encoding_is_never_retried(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    """Even for GET and HEAD: a retry would get the same answer and send the secret again."""
    sent = _address(monkeypatch, lambda _request: httpx.Response(200, headers={"Content-Encoding": "br"}, content=b"x"))

    async def body(env: Env, op_env: OpEnv) -> None:
        serve_use(env.hub, [(200, use_answer(record(api_key_body())))])
        failed = await _fails(env, op_env, {**PARAMS, "method": method})
        assert (failed.code, failed.message, failed.retryable) == ("upstream_error", web.ENCODED, False)
        assert len(sent) == 1
        detail = _audit(env, op_env)["detail"]
        assert (detail["status"], detail["result"]) == (None, "upstream_error")

    run(store_dsn, body)


def test_a_key_too_long_for_the_query_is_audited_and_never_sent(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent = _address(monkeypatch, lambda _request: httpx.Response(200))

    async def body(env: Env, op_env: OpEnv) -> None:
        fields = {"key": "é" * 1400, "url": ORIGIN, "query": "k"}
        serve_use(env.hub, [(200, use_answer(record(api_key_body(fields))))])
        failed = await _fails(env, op_env, PARAMS)
        assert (failed.code, failed.message, failed.retryable) == ("not_found", web.UNUSABLE_FIELD, False)
        assert sent == []
        detail = _audit(env, op_env)["detail"]
        assert (detail["status"], detail["result"]) == (None, "not_found")

    run(store_dsn, body)


@pytest.mark.parametrize(("method", "retryable"), [("GET", True), ("HEAD", True), ("POST", False), ("DELETE", False)])
def test_a_failure_without_an_answer_is_retried_only_when_repeating_changes_nothing(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, method: str, *, retryable: bool
) -> None:
    def slow(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    _address(monkeypatch, slow)

    async def body(env: Env, op_env: OpEnv) -> None:
        serve_use(env.hub, [(200, use_answer(record(api_key_body())))])
        failed = await _fails(env, op_env, {**PARAMS, "method": method})
        assert (failed.code, failed.message, failed.retryable) == ("timeout", web.SLOW, retryable)
        detail = _audit(env, op_env)["detail"]
        assert (detail["method"], detail["status"], detail["result"]) == (method, None, "timeout")

    run(store_dsn, body)


def test_the_executor_is_registered() -> None:
    assert {
        "web.request": web_request,
        "telegram.find": executors.telegram_find,
        "telegram.send": executors.telegram_send,
    } == executors.EXECUTORS
    assert (executors.TOOL, executors.TELEGRAM_TOOL) == ("web_request", "telegram")
