"""U-RUN-loki (ADR-440 sections 3 to 5): `loki.query` on the device against a double of the log store.

- a session of the owner's task on an Anthropic model queries the logs of a released workgroup and gets the store's
  entries, merged and ordered by time in the requested direction; a metric query gets its series;
- a session on another model, a task without a release (no record, released elsewhere, another person's instruction,
  an owner without access to the workgroup) is refused before anything reaches the store;
- the store's refusals reach the session in plain words: a LogQL error, a refused login, a login without the query
  path, a store that is busy, down, slow, redirects or answers no query result;
- the audit row `loki.read` names the length of the time range, the limit, the number of entries and the outcome,
  never the query, a label value or a line;
- the user and the password appear in no answer, audit row or log line;
- there is no write: the client knows one path and one `GET`.
"""

from __future__ import annotations

import ast
import asyncio
import base64
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from agent_runner.loki import access, client, executors, window
from agent_runner.loki.executors import query
from agent_runner.loki.op_prechecks import PRECHECKS
from agent_runner.model.provision import CREDENTIAL_KINDS
from agent_runner.operations.extensions import CheckFailed, OperationFailed, PrecheckRequest
from agent_runner.operations.settings import DEFAULTS
from tests.platform.runner.credentials.kit import ALICE, BOB, Env, kit_env, pid

from .kit import (
    OTHER_WG,
    PASSWORD,
    PATH,
    USER,
    WG,
    LogStore,
    OpEnv,
    forget,
    login_body,
    operation,
    operation_context,
    session,
    store,
    streams_body,
)

Body = Callable[[Env, LogStore, OpEnv], Awaitable[None]]
QUERY: dict[str, Any] = {"query": '{app="api"} |= "error"'}
SECRETS = (PASSWORD, base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode())


def run(dsn: str, monkeypatch: pytest.MonkeyPatch, body: Body) -> None:
    logs = LogStore()
    monkeypatch.setattr(client, "transport", logs.transport())

    async def main() -> None:
        async with kit_env(dsn) as env:
            await env.add_ck()
            await env.add_ck(BOB)
            await body(env, logs, OpEnv(env))

    asyncio.run(main())


async def _fails(env: Env, op_env: OpEnv, params: dict[str, Any] = QUERY, **kw: Any) -> OperationFailed:
    with pytest.raises(OperationFailed) as failed:
        await query(operation_context(env, op_env, params, **kw))
    return failed.value


async def _refused(
    env: Env,
    *,
    wg: str = WG,
    actor: str | None = ALICE,
    owner: str | None = ALICE,
    model_access: str | None = "subscription",
) -> CheckFailed:
    request = PrecheckRequest(env.context, operation(actor, wg), session(wg, owner, model_access), DEFAULTS, QUERY)
    with pytest.raises(CheckFailed) as refused:
        await PRECHECKS["loki.query"](request)
    return refused.value


def _hidden(text: str) -> None:
    for secret in SECRETS:
        assert secret not in text


def test_a_session_queries_the_logs_and_gets_the_entries_in_order(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Env, logs: LogStore, op_env: OpEnv) -> None:
        record_id = store(env, login_body(wgs=[OTHER_WG, WG]))
        request = PrecheckRequest(env.context, operation(), session(), DEFAULTS, QUERY)
        assert (await PRECHECKS["loki.query"](request)).dedupe == {}
        before = datetime.now(UTC)
        found = await query(operation_context(env, op_env, QUERY))
        assert found == {
            "result_type": "streams",
            "entries": [
                {"ts": "1764670000000000003", "labels": {"app": "api", "level": "info"}, "line": "third"},
                {"ts": "1764670000000000002", "labels": {"app": "api", "level": "error"}, "line": "second"},
                {"ts": "1764670000000000001", "labels": {"app": "api", "level": "info"}, "line": "first"},
            ],
            "series": [],
            "rows_total": 3,
            "truncated": False,
        }
        env.hub.check("ops/loki.query.params.json", QUERY)
        env.hub.check("ops/loki.query.result.json", found)
        ((method, path, sent, headers),) = logs.requests
        assert (method, path) == ("GET", PATH)
        assert set(sent) == {"query", "start", "end", "limit", "direction"}
        assert (sent["query"], sent["limit"], sent["direction"]) == (QUERY["query"], "100", "backward")
        start, end = int(sent["start"]), int(sent["end"])
        assert end - start == 3600 * 10**9  # the default: the last 60 minutes, in nanoseconds
        assert before.timestamp() * 10**9 - 10**9 <= end <= datetime.now(UTC).timestamp() * 10**9 + 10**9
        assert headers["authorization"] == "Basic " + SECRETS[1]
        (audit,) = op_env.audits()
        assert (audit["action"], audit["result"], audit["target_kind"], audit["target_id"]) == (
            "loki.read",
            "ok",
            "credential",
            record_id,
        )
        assert audit["detail"] == {
            "operation_id": audit["detail"]["operation_id"],
            "owner_id": ALICE,
            "range_seconds": 3600,
            "limit": 100,
            "entries": 3,
            "result": "ok",
        }
        env.hub.check("audit/loki.read.json", audit["detail"])
        for text in ("api", "error", "third", "app"):  # no query, label value or line
            assert text not in json.dumps(audit["detail"])
        # forward, with an explicit range, a limit and a step
        start_at = datetime.now(UTC) - timedelta(hours=2)
        params = {
            "query": 'sum(rate({app="api"}[1m]))',
            "start": start_at.strftime("%Y-%m-%dT%H:%M:%S.") + f"{start_at.microsecond // 1000:03d}Z",
            "end": (start_at + timedelta(minutes=90)).strftime("%Y-%m-%dT%H:%M:%S.")
            + f"{start_at.microsecond // 1000:03d}Z",
            "limit": 2,
            "direction": "forward",
            "step": 60,
        }
        found = await query(operation_context(env, op_env, params))
        assert [entry["line"] for entry in found["entries"]] == ["first", "second"]
        assert (found["rows_total"], found["truncated"]) == (3, True)  # the store answered more than the limit
        sent = logs.requests[1][2]
        assert (sent["limit"], sent["direction"], sent["step"]) == ("2", "forward", "60")
        assert int(sent["end"]) - int(sent["start"]) == 90 * 60 * 10**9
        assert op_env.audits()[1]["detail"]["range_seconds"] == 5400
        assert op_env.audits()[1]["detail"]["limit"] == 2
        _hidden(
            json.dumps([found, op_env.outbox.items])
            + env.log()
            + repr(await access.login_for(env.context, operation(), session()))
        )

    run(store_dsn, monkeypatch, body)


def test_metric_queries_answer_series_and_an_empty_answer_is_empty(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Env, logs: LogStore, op_env: OpEnv) -> None:
        store(env, login_body(wgs=[WG]))
        logs.body = streams_body(
            [{"metric": {"app": "api"}, "values": [[1764670000, "3"], [1764670060.5, "4"]]}], "matrix"
        )
        matrix = await query(operation_context(env, op_env, QUERY))
        assert matrix == {
            "result_type": "matrix",
            "entries": [],
            "series": [{"labels": {"app": "api"}, "values": [[1764670000, "3"], [1764670060.5, "4"]]}],
            "rows_total": 1,
            "truncated": False,
        }
        logs.body = streams_body([{"metric": {}, "value": [1764670000, "7"]}], "vector")
        vector = await query(operation_context(env, op_env, QUERY))
        assert vector["series"] == [{"labels": {}, "values": [[1764670000, "7"]]}]
        logs.body = streams_body([])
        empty = await query(operation_context(env, op_env, QUERY))
        assert empty == {"result_type": "streams", "entries": [], "series": [], "rows_total": 0, "truncated": False}
        for found in (matrix, vector, empty):
            env.hub.check("ops/loki.query.result.json", found)
        assert [row["detail"]["entries"] for row in op_env.audits()] == [1, 1, 0]

    run(store_dsn, monkeypatch, body)


def test_a_session_on_another_model_or_without_a_release_is_refused(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Env, logs: LogStore, op_env: OpEnv) -> None:
        store(env, login_body(wgs=[WG]))
        for model_access in ("platform", None):  # OpenRouter, or a model access not known yet
            other = await _refused(env, model_access=model_access)
            assert (other.code, other.message) == ("rights_denied", access.NOT_ANTHROPIC)
        failed = await _fails(env, op_env, model_access="platform")  # the executor checks again
        assert (failed.code, failed.message, failed.retryable) == ("rights_denied", access.NOT_ANTHROPIC, False)
        for model_access in ("api_key", "subscription"):
            await PRECHECKS["loki.query"](
                PrecheckRequest(env.context, operation(), session(model_access=model_access), DEFAULTS, QUERY)
            )
        assert sorted(access.ANTHROPIC_ACCESS) == ["api_key", "subscription"]
        assert set(CREDENTIAL_KINDS.values()) == {"anthropic_api_key", "claude_subscription"}
        env.hub.records.clear()
        await forget(env)
        missing = await _refused(env)
        assert (missing.code, missing.message) == ("not_found", access.MISSING)
        store(env, login_body())  # stored, released nowhere
        await forget(env)
        assert (await _refused(env)).code == "rights_denied"
        store(env, login_body(wgs=[OTHER_WG]), version=2)
        await forget(env)
        nowhere = await _refused(env)
        assert (nowhere.code, nowhere.message) == ("rights_denied", access.NOT_RELEASED)
        store(env, login_body(wgs=[WG]), version=3)
        await forget(env)
        for actor, owner in ((BOB, ALICE), (None, ALICE), (ALICE, None)):
            refused = await _refused(env, actor=actor, owner=owner)
            assert (refused.code, refused.message) == ("rights_denied", access.NOT_OWNER)
        elsewhere = pid("a/wg/left")
        store(env, login_body(wgs=[WG, elsewhere]), version=4)
        await forget(env)
        assert (await _refused(env, wg=elsewhere)).code == "rights_denied"
        unknown = cast(
            Any,
            SimpleNamespace(
                id=pid("s"),
                task_id=pid("task/one"),
                org_id=pid("z/org"),
                wg_id=WG,
                owner_id=ALICE,
                model_access="subscription",
            ),
        )
        with pytest.raises(CheckFailed) as foreign:
            await PRECHECKS["loki.query"](PrecheckRequest(env.context, operation(), unknown, DEFAULTS, QUERY))
        assert foreign.value.code == "rights_denied"
        failed = await _fails(env, op_env, actor=BOB)
        assert (failed.code, failed.message, failed.retryable) == ("rights_denied", access.NOT_OWNER, False)
        assert logs.requests == []  # nothing reached the log store
        assert op_env.audits() == []

    run(store_dsn, monkeypatch, body)


async def _sibling(env: Env, n: int, state: str, model_access: str | None) -> None:
    """Another session of the asking session's task (`kit.session`), in `state` on `model_access`."""
    async with env.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.session (id, task_id, org_id, wg_id, parent_id, depth, state, model_access)"
            " VALUES (%s, %s, %s, %s, %s, 1, %s, %s)",
            (pid(f"session/{n}"), pid("task/one"), pid("a/org"), WG, pid("session/one"), state, model_access),
        )


def test_a_read_needs_every_session_of_the_task_that_has_not_ended_on_anthropic(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Env, logs: LogStore, op_env: OpEnv) -> None:
        store(env, login_body(wgs=[WG]))
        await _sibling(env, 2, "stopped", "platform")  # ended sessions do not count
        await _sibling(env, 3, "failed", None)
        await _sibling(env, 4, "working", "api_key")
        await PRECHECKS["loki.query"](PrecheckRequest(env.context, operation(), session(), DEFAULTS, QUERY))
        await query(operation_context(env, op_env, QUERY))
        await _sibling(env, 5, "idle", "platform")  # e.g. a subagent on a DeepSeek model of the platform access
        refused = await _refused(env)
        assert (refused.code, refused.message) == ("rights_denied", access.TASK_NOT_ANTHROPIC)
        failed = await _fails(env, op_env)  # the executor checks again
        assert (failed.code, failed.message, failed.retryable) == ("rights_denied", access.TASK_NOT_ANTHROPIC, False)
        assert len(logs.requests) == 1
        assert len(op_env.audits()) == 1

    run(store_dsn, monkeypatch, body)


def test_a_login_that_does_not_open_or_is_unusable_is_refused(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(env: Env, logs: LogStore, op_env: OpEnv) -> None:
        store(env, login_body(wgs=[WG]), author="bob")  # alice's record signed by bob
        unverified = await _refused(env)
        assert (unverified.code, unverified.message) == ("not_found", access.UNUSABLE)
        store(env, login_body(wgs=[WG]), epoch=2)
        await forget(env)
        no_key = await _refused(env)
        assert (no_key.code, no_key.message) == ("not_found", access.KEY_MISSING)
        assert "set-loki" not in access.KEY_MISSING
        for changes in (
            {"url": "http://logs.example.com"},
            {"url": 7},
            {"user": "with space"},
            {"user": None},
            {"password": "tab\tinside"},
            {"password": ""},
        ):
            store(env, login_body(wgs=[WG], **changes))
            await forget(env)
            unusable = await _refused(env)
            assert (unusable.code, unusable.message) == ("rights_denied", access.UNUSABLE), changes
        store(env, login_body(wgs=[WG]))
        await forget(env)
        env.hub.get_refusals.append((503, {"error": "unavailable"}))
        unreachable = await _refused(env)
        assert (unreachable.code, unreachable.message) == ("hub_unreachable", access.UNREACHABLE)
        env.hub.get_refusals.append((503, {"error": "unavailable"}))
        await forget(env)
        failed = await _fails(env, op_env)
        assert (failed.code, failed.retryable) == ("hub_unreachable", True)
        assert logs.requests == []

    run(store_dsn, monkeypatch, body)


def test_the_refusal_texts_name_the_remedy() -> None:
    """The sentences other repositories quote (E-05)."""
    assert access.MISSING == (
        "The task owner has no Loki login on the platform. The owner stores it with agent-platform credentials"
        " set-loki (password on standard input) and releases it to this workgroup with --release."
    )
    assert access.NOT_RELEASED == (
        "The task owner's Loki login is not released to this workgroup. The owner releases it with agent-platform"
        " credentials set-loki --release <workgroup id> (or agent-platform credentials release-loki)."
    )
    assert access.NOT_OWNER == (
        "Only the task owner's own instructions may use the task owner's Loki login. Ask the task owner to give this"
        " instruction."
    )
    assert access.NOT_ANTHROPIC == (
        "Production logs may only be read by sessions that run on an Anthropic model (personal-data exception of the"
        " log store)."
    )
    assert access.TASK_NOT_ANTHROPIC == (
        "Production logs may only be read while every running session of this task runs on an Anthropic model"
        " (personal-data exception of the log store)."
    )
    assert executors.LOGIN == (
        "The log store refused the task owner's login; the owner stores it again with agent-platform credentials"
        " set-loki."
    )
    assert executors.PATH == "The log store does not admit the task owner's login to the query path."
    for text in (access.KEY_MISSING, access.UNUSABLE):
        assert "Loki login" in text
        assert "cannot" in text


REFUSALS: list[tuple[int, Any, dict[str, str], str, str, bool, str]] = [
    # (status, body, headers, code, message part, retryable, audit result)
    (
        400,
        b"parse error at line 1, col 7: syntax error: unexpected IDENTIFIER",
        {},
        "params_invalid",
        "The log store refused the query: parse error at line 1, col 7: syntax error: unexpected IDENTIFIER.",
        False,
        "params_invalid",
    ),
    (
        400,
        {"message": "max entries limit exceeded"},
        {},
        "params_invalid",
        "max entries limit",
        False,
        "params_invalid",
    ),
    (400, {"error": "bad step"}, {}, "params_invalid", "refused the query: bad step.", False, "params_invalid"),
    (400, {"status": "error"}, {}, "params_invalid", "The log store refused the query.", False, "params_invalid"),
    (400, ["x"], {}, "params_invalid", "The log store refused the query.", False, "params_invalid"),
    (
        400,
        f"user {USER} with {PASSWORD}\nmay not\x01 do this".encode(),
        {},
        "params_invalid",
        "user [hidden] with [hidden] may not  do this",
        False,
        "params_invalid",
    ),
    (401, b"authentication required", {}, "upstream_error", executors.LOGIN, False, "upstream_error"),
    (403, b"forbidden", {}, "upstream_error", executors.PATH, False, "upstream_error"),
    (429, b"too many outstanding requests", {}, "upstream_error", executors.BUSY, True, "upstream_error"),
    (500, b"internal", {}, "upstream_error", executors.BUSY, True, "upstream_error"),
    (503, {"message": "down"}, {}, "upstream_error", executors.BUSY, True, "upstream_error"),
    (
        302,
        b"",
        {"location": "https://elsewhere.example.com/loki/api/v1/query_range"},
        "upstream_error",
        executors.BROKEN,
        False,
        "upstream_error",
    ),
    (404, b"404 page not found", {}, "upstream_error", executors.BROKEN, False, "upstream_error"),
    (200, b"<html>not json</html>", {}, "upstream_error", executors.BROKEN, False, "upstream_error"),
    (200, ["streams"], {}, "upstream_error", executors.BROKEN, False, "upstream_error"),
    (200, {"status": "success"}, {}, "upstream_error", executors.BROKEN, False, "upstream_error"),
    (200, {"data": {"resultType": "streams"}}, {}, "upstream_error", executors.BROKEN, False, "upstream_error"),
    (200, {"data": {"result": []}}, {}, "upstream_error", executors.BROKEN, False, "upstream_error"),
]
SHAPES: list[tuple[str, list[Any]]] = [
    ("scalar", []),
    ("streams", ["x"]),
    ("streams", [{"stream": {}, "values": "x"}]),
    ("streams", [{"stream": {"app": 1}, "values": []}]),
    ("streams", [{"stream": [], "values": []}]),
    ("streams", [{"stream": {}, "values": [["1"]]}]),
    ("streams", [{"stream": {}, "values": ["1x"]}]),
    ("streams", [{"stream": {}, "values": [[1, "line"]]}]),
    ("streams", [{"stream": {}, "values": [["1a", "line"]]}]),
    ("streams", [{"stream": {}, "values": [[chr(0x661), "line"]]}]),
    ("streams", [{"stream": {}, "values": [["1" * 21, "line"]]}]),
    ("streams", [{"stream": {}, "values": [["1", 2]]}]),
    ("matrix", ["x"]),
    ("matrix", [{"metric": {}, "values": "x"}]),
    ("matrix", [{"metric": {}, "values": [[1, "2"]] * 11001}]),
    ("matrix", [{"metric": {}, "values": [[1]]}]),
    ("matrix", [{"metric": {}, "values": [["1", "2"]]}]),
    ("matrix", [{"metric": {}, "values": [[True, "2"]]}]),
    ("matrix", [{"metric": {}, "values": [[1, 2]]}]),
    ("matrix", [{"metric": {}, "values": ["x"]}]),
    ("matrix", [{"metric": "x", "values": []}]),
    ("matrix", [{"metric": {}, "values": []}] * 10001),
    ("vector", [{"metric": {}}]),
]


def test_refusals_of_the_store_reach_the_session_in_plain_words(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Env, logs: LogStore, op_env: OpEnv) -> None:
        store(env, login_body(wgs=[WG]))
        for status, answer, headers, code, part, retryable, outcome in REFUSALS:
            logs.status, logs.body, logs.headers = status, answer, headers
            failed = await _fails(env, op_env)
            assert (failed.code, failed.retryable) == (code, retryable), (status, answer)
            assert failed.message is not None
            assert part in failed.message, (failed.message, answer)
            assert op_env.audits()[-1]["detail"]["result"] == outcome
            assert op_env.audits()[-1]["detail"]["entries"] == 0
            env.hub.check("audit/loki.read.json", op_env.audits()[-1]["detail"])
        assert len(logs.requests) == len(REFUSALS)  # a redirect is not followed
        logs.status, logs.headers = 200, {}
        for result_type, result in SHAPES:
            logs.body = streams_body(result, result_type)
            failed = await _fails(env, op_env)
            assert (failed.code, failed.message) == ("upstream_error", executors.BROKEN), (result_type, result)
        logs.body = None
        for raised, code in ((httpx.ReadTimeout("slow"), "timeout"), (httpx.ConnectError("down"), "upstream_error")):
            logs.raises = raised
            failed = await _fails(env, op_env)
            assert (failed.code, failed.retryable) == (code, True)
        assert [row["detail"]["result"] for row in op_env.audits()[-2:]] == ["timeout", "upstream_error"]
        _hidden(json.dumps(op_env.outbox.items) + env.log())

    run(store_dsn, monkeypatch, body)


def test_lines_are_cut_and_the_answer_stays_within_its_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    long = [{"stream": {"app": "api"}, "values": [[str(index), "x" * 3000] for index in range(50)]}]
    found = executors.answer(client.Answer("streams", long), {"limit": 1000, "direction": "forward"})
    assert {len(entry["line"]) for entry in found["entries"]} == {executors.MAX_LINE}
    monkeypatch.setattr(executors, "MAX_ANSWER_BYTES", 20000)
    found = executors.answer(client.Answer("streams", long), {"limit": 1000, "direction": "forward"})
    assert (found["truncated"], found["rows_total"]) == (True, 50)
    assert 0 < len(found["entries"]) < 50
    assert [entry["ts"] for entry in found["entries"]] == [str(index) for index in range(len(found["entries"]))]
    assert len(json.dumps(found).encode()) <= 20000
    series = [{"metric": {"n": str(index)}, "values": [[index, "x" * 500]]} for index in range(100)]
    found = executors.answer(client.Answer("matrix", series), {})
    assert (found["truncated"], found["rows_total"]) == (True, 100)
    assert 0 < len(found["series"]) < 100
    assert len(json.dumps(found).encode()) <= 20000


def test_the_audit_counts_the_entries_the_store_answered_also_when_truncated(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(executors, "MAX_ANSWER_BYTES", 2000)

    async def body(env: Env, logs: LogStore, op_env: OpEnv) -> None:
        store(env, login_body(wgs=[WG]))
        logs.body = streams_body([{"stream": {"app": "api"}, "values": [[str(n), "y" * 100] for n in range(50)]}])
        found = await query(operation_context(env, op_env, QUERY))
        assert (found["truncated"], found["rows_total"]) == (True, 50)
        assert [entry["ts"] for entry in found["entries"]][:2] == ["49", "48"]  # backward: newest first
        (audit,) = op_env.audits()
        assert audit["detail"]["entries"] == 50
        env.hub.check("audit/loki.read.json", audit["detail"])

    run(store_dsn, monkeypatch, body)


def test_the_time_window_in_nanoseconds_and_seconds() -> None:
    start = datetime(2026, 12, 1, 10, 0, 0, 123000, tzinfo=UTC)
    span = window.Window(start, start + timedelta(milliseconds=400))
    assert span.nanoseconds() == ("1796119200123000000", "1796119200523000000")
    assert span.seconds() == 1  # at least one second
    assert window.Window(start, start + timedelta(seconds=90, milliseconds=1)).seconds() == 91


def test_there_is_no_write() -> None:
    """The client sends one request - `GET` of the query path - and names no other path of the store."""
    assert client.QUERY_RANGE == "loki/api/v1/query_range"
    tree = ast.parse(Path(client.__file__).read_text(encoding="utf-8"))
    calls = [
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "client"
    ]
    assert calls == ["get"]  # the only call on the HTTP client
    docstring = ast.get_docstring(tree, clean=False)
    texts = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value != docstring
    ]
    assert [text for text in texts if "/api/" in text] == [client.QUERY_RANGE]
    assert not [text for text in texts if any(word in text for word in ("push", "delete", "tail", "labels"))]
    assert set(executors.EXECUTORS) == set(PRECHECKS) == {"loki.query"}
