"""U-RUN-loki (ADR-775 sections 1, 3 and 4): the executor and pre-check of `loki.query` - the device checks the
rule of the permitted provider families and relays the attempt to the hub, which runs the query; the device holds no
login of the log store.

Unit runs against the credential rig's hub (contract-checked `POST /v1/device/loki/query`) and a real store."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from agent_runner.loki import access, executors, op_prechecks
from agent_runner.loki.executors import query
from agent_runner.loki.op_prechecks import PRECHECKS
from agent_runner.operations.extensions import CheckFailed, OperationFailed, PrecheckRequest
from agent_runner.operations.settings import DEFAULTS
from agent_runner.subscription_kinds import BY_KIND
from tests.platform.kind_cases import each_kind

from ..credentials.kit import Env, kit_env
from .kit import PARAMS, RESULT, OpEnv, add_session, operation, operation_context, serve, session


def run(dsn: str, body: Callable[[Env, OpEnv], Awaitable[None]]) -> None:
    async def main() -> None:
        async with kit_env(dsn) as env:
            await body(env, OpEnv(env))

    asyncio.run(main())


async def _fails(env: Env, op_env: OpEnv, **kw: Any) -> OperationFailed:
    with pytest.raises(OperationFailed) as failed:
        await query(operation_context(env, op_env, PARAMS, **kw))
    return failed.value


def test_the_hub_runs_the_query_and_the_device_relays_the_result(store_dsn: str) -> None:
    async def body(env: Env, op_env: OpEnv) -> None:
        seen = serve(env.hub, [(200, {"outcome": "ok", "result": RESULT})])
        ctx = operation_context(env, op_env, PARAMS, attempt=2)
        assert await query(ctx) == RESULT
        assert seen == [
            {
                "operation_id": ctx.operation.id,
                "session_id": ctx.operation.session_id,
                "attempt": 2,
                "params": PARAMS,
            }
        ]
        assert op_env.audits() == []  # the hub audits the read, not the device
        assert "first" not in env.log()

    run(store_dsn, body)


@pytest.mark.parametrize("retryable", [False, True])
def test_the_hubs_refusal_is_the_operations_failure(store_dsn: str, *, retryable: bool) -> None:
    async def body(env: Env, op_env: OpEnv) -> None:
        message = "Production logs are not released to this workgroup."
        serve(
            env.hub,
            [(200, {"outcome": "failed", "code": "limit_exceeded", "message": message, "retryable": retryable})],
        )
        failed = await _fails(env, op_env)
        assert (failed.code, failed.message, failed.retryable) == ("limit_exceeded", message, retryable)

    run(store_dsn, body)


@pytest.mark.parametrize(
    "answer",
    [
        {"outcome": "ok", "result": []},
        {"outcome": "ok"},
        {"outcome": "failed", "code": "forbidden", "message": "No.", "retryable": False},
        {"outcome": "failed", "code": "timeout", "message": "", "retryable": True},
        {"outcome": "failed", "code": "timeout", "message": "a\nb", "retryable": True},
        {"outcome": "failed", "code": "timeout", "message": "x" * 1201, "retryable": True},
        {"outcome": "failed", "code": "timeout", "message": 5, "retryable": True},
        {"outcome": "failed", "code": "timeout", "message": "slow", "retryable": "yes"},
        {},
    ],
)
def test_an_answer_outside_the_contract_is_an_upstream_error(answer: dict[str, Any]) -> None:
    with pytest.raises(OperationFailed) as failed:
        executors.outcome(answer)
    assert (failed.value.code, failed.value.message, failed.value.retryable) == (
        "upstream_error",
        executors.BROKEN,
        False,
    )


@pytest.mark.parametrize(
    ("status", "code"),
    [(404, "not_found"), (400, "request_invalid"), (403, "forbidden")],
)
def test_a_refusal_of_the_hub_is_not_retried(store_dsn: str, status: int, code: str) -> None:
    async def body(env: Env, op_env: OpEnv) -> None:
        serve(env.hub, [(status, {"error": code})])
        failed = await _fails(env, op_env)
        assert (failed.code, failed.message, failed.retryable) == (
            "upstream_error",
            executors.REFUSED.format(code=code),
            False,
        )

    run(store_dsn, body)


def test_a_hub_that_cannot_be_reached_is_retried(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(env: Env, op_env: OpEnv) -> None:
        serve(env.hub, [(503, {"error": "unavailable"}), (429, {"error": "rate_limited"})])
        for _busy in range(2):
            failed = await _fails(env, op_env)
            assert (failed.code, failed.message, failed.retryable) == ("hub_unreachable", executors.UNREACHABLE, True)
        env.hub.tamper.insert(0, "bad_signature")  # an answer that does not verify: a transport error
        serve(env.hub, [(200, {"outcome": "ok", "result": RESULT})])
        failed = await _fails(env, op_env)
        assert (failed.code, failed.retryable) == ("hub_unreachable", True)
        monkeypatch.setattr(executors, "runtime", lambda _context: None)  # not enrolled (yet)
        failed = await _fails(env, op_env)
        assert (failed.code, failed.retryable) == ("hub_unreachable", True)

    run(store_dsn, body)


def test_an_accepted_query_is_asked_for_until_its_answer_is_there(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191: the hub answers `pending` and runs the query after the request; the executor asks again with the same
    body, also after an ask the hub did not answer."""
    monkeypatch.setattr(executors, "ASK_SECONDS", 0.0)

    async def body(env: Env, op_env: OpEnv) -> None:
        answers = [(200, {"outcome": "pending"}), (503, {"error": "unavailable"}), (200, {"outcome": "pending"})]
        seen = serve(env.hub, [*answers, (200, {"outcome": "ok", "result": RESULT})])
        assert await query(operation_context(env, op_env, PARAMS)) == RESULT
        assert len(seen) == 4
        assert all(item == seen[0] for item in seen)
        serve(env.hub, [(200, {"outcome": "pending"}), (404, {"error": "not_found"})])
        failed = await _fails(env, op_env)
        assert (failed.code, failed.retryable) == ("upstream_error", False)

    run(store_dsn, body)


def test_an_accepted_query_without_an_answer_ends_in_a_timeout(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(executors, "ASK_SECONDS", 0.0)
    monkeypatch.setattr(executors, "WAIT_SECONDS", 0.0)

    async def body(env: Env, op_env: OpEnv) -> None:
        serve(env.hub, [(200, {"outcome": "pending"})])
        failed = await _fails(env, op_env)
        assert (failed.code, failed.message, failed.retryable) == ("timeout", executors.SLOW, True)

    run(store_dsn, body)


@pytest.mark.parametrize("waits_in", ["the ask", "the pause"])
def test_the_wait_for_an_answer_ends_in_time_wherever_it_waits(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, waits_in: str
) -> None:
    """The bound holds the whole wait: also an ask under way and the pause before the next one end with it."""
    monkeypatch.setattr(executors, "ASK_SECONDS", 0.0 if waits_in == "the ask" else 600.0)
    monkeypatch.setattr(executors, "WAIT_SECONDS", 0.05)
    asked: list[int] = []

    async def ask(_sync: Any, _body: Any) -> dict[str, Any]:
        asked.append(1)
        if len(asked) > 1:
            await asyncio.Event().wait()  # the hub never answers this ask
        return {"outcome": "pending"}

    monkeypatch.setattr(executors, "_ask", ask)

    async def body(env: Env, op_env: OpEnv) -> None:
        async with asyncio.timeout(20):
            failed = await _fails(env, op_env)
        assert (failed.code, failed.message, failed.retryable) == ("timeout", executors.SLOW, True)
        assert len(asked) == (2 if waits_in == "the ask" else 1)

    run(store_dsn, body)


def test_a_hub_that_no_longer_answers_after_the_admission_is_unreachable(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(executors, "ASK_SECONDS", 0.0)
    monkeypatch.setattr(executors, "WAIT_SECONDS", 0.05)
    asked: list[int] = []

    async def ask(_sync: Any, _body: Any) -> dict[str, Any]:
        asked.append(1)
        if len(asked) > 1:
            raise OperationFailed("hub_unreachable", retryable=True, message=executors.UNREACHABLE)
        return {"outcome": "pending"}

    monkeypatch.setattr(executors, "_ask", ask)

    async def body(env: Env, op_env: OpEnv) -> None:
        failed = await _fails(env, op_env)
        assert (failed.code, failed.message, failed.retryable) == ("hub_unreachable", executors.UNREACHABLE, True)

    run(store_dsn, body)


def test_only_sessions_on_a_permitted_access_read_logs(store_dsn: str) -> None:
    async def body(env: Env, op_env: OpEnv) -> None:
        seen = serve(env.hub, [(200, {"outcome": "ok", "result": RESULT})] * 2)
        failed = await _fails(env, op_env, model_access="platform")
        assert (failed.code, failed.message, failed.retryable) == ("rights_denied", access.NOT_PERMITTED, False)
        failed = await _fails(env, op_env, model_access=None)
        assert failed.message == access.NOT_PERMITTED
        await add_session(env, 2, state="stopped", model_access="platform")  # ended sessions do not count
        await add_session(env, 3, state="failed", model_access=None)
        await add_session(env, 4, model_access="api_key")
        assert await query(operation_context(env, op_env, PARAMS)) == RESULT
        await add_session(env, 5, state="idle", model_access="platform")  # e.g. a subagent on the platform access
        failed = await _fails(env, op_env)
        assert (failed.code, failed.message) == ("rights_denied", access.TASK_NOT_PERMITTED)
        assert len(seen) == 1  # nothing else reached the hub

    run(store_dsn, body)


@pytest.mark.parametrize(
    ("program", "access_kind"),
    [
        ("antigravity-cli", "api_key"),
        ("antigravity-cli", "subscription"),
        ("unknown-program", "api_key"),
        (None, "subscription"),
    ],
)
def test_a_session_of_a_program_outside_the_permitted_families_counts_as_outside_whatever_its_access_kind(
    store_dsn: str, program: str | None, access_kind: str
) -> None:
    """The access kinds of every family have the same names: a session of a program whose family is not permitted
    (`provision.LOG_PROGRAMS`: the relayed third program, an unknown one) never counts as inside, and a session whose
    program is not recorded yet fails closed."""

    async def body(env: Env, op_env: OpEnv) -> None:
        seen = serve(env.hub, [(200, {"outcome": "ok", "result": RESULT})])
        await add_session(env, 2, model_access=access_kind, agent_program=program)
        failed = await _fails(env, op_env)
        assert (failed.code, failed.message) == ("rights_denied", access.TASK_NOT_PERMITTED)
        assert seen == []

    run(store_dsn, body)


@pytest.mark.parametrize("access_kind", ["api_key", "subscription"])
def test_a_session_of_the_second_program_reads_logs_like_the_first(store_dsn: str, access_kind: str) -> None:
    """ADR-775 section 3 as amended on 2026-12-23 (the first and the second agent program's provider families are
    treated alike): a running session of the second
    program on its own access kind does not hold a read
    back; the query reaches the hub."""

    async def body(env: Env, op_env: OpEnv) -> None:
        seen = serve(env.hub, [(200, {"outcome": "ok", "result": RESULT})])
        await add_session(env, 2, model_access=access_kind, agent_program="codex-app-server")
        assert await query(operation_context(env, op_env, PARAMS)) == RESULT
        assert len(seen) == 1
        await add_session(env, 3, model_access="platform", agent_program="codex-app-server")  # DFX access: outside
        failed = await _fails(env, op_env)
        assert (failed.code, failed.message) == ("rights_denied", access.TASK_NOT_PERMITTED)

    run(store_dsn, body)


def test_the_first_programs_sessions_still_read_logs(store_dsn: str) -> None:
    async def body(env: Env, op_env: OpEnv) -> None:
        serve(env.hub, [(200, {"outcome": "ok", "result": RESULT})])
        await add_session(env, 2, model_access="api_key", agent_program="claude-code")
        await add_session(env, 3, state="stopped", model_access="api_key", agent_program="codex-app-server")
        assert await query(operation_context(env, op_env, PARAMS)) == RESULT  # an ended session does not count

    run(store_dsn, body)


def test_a_resuming_session_of_the_task_counts_as_outside(store_dsn: str) -> None:
    async def body(env: Env, op_env: OpEnv) -> None:
        await add_session(env, 2, state="resuming", model_access="subscription")
        failed = await _fails(env, op_env)
        assert failed.message == access.TASK_NOT_PERMITTED

    run(store_dsn, body)


def test_the_precheck(store_dsn: str) -> None:
    async def body(env: Env, _op_env: OpEnv) -> None:
        def request(model_access: str | None) -> PrecheckRequest:
            return PrecheckRequest(env.context, operation(), session(model_access=model_access), DEFAULTS, PARAMS)

        assert (await PRECHECKS["loki.query"](request("subscription"))).dedupe == {}
        with pytest.raises(CheckFailed) as refused:
            await PRECHECKS["loki.query"](request("platform"))
        assert (refused.value.code, refused.value.message) == ("rights_denied", access.NOT_PERMITTED)

    run(store_dsn, body)


def test_the_device_knows_no_login_and_no_log_store() -> None:
    for module in (access, executors, op_prechecks):
        source = inspect.getsource(module)
        assert "loki/api" not in source
        assert "password" not in source.lower()


@each_kind()
def test_the_refusals_name_every_permitted_provider(subscription_kind: str) -> None:
    name = BY_KIND[subscription_kind].company
    assert name in access.NOT_PERMITTED
    assert name in access.TASK_NOT_PERMITTED
