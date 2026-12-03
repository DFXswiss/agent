"""U-RUN-loki-pipeline (ADR-440 sections 3 to 5): `loki.query` through the real operation pipeline - journaled request,
formal checks, pre-check, registration with the sealed `operation.params` event, execution, the sealed
`operation.result` event, the audit item and the answer to the guest.

- the owner's session on an Anthropic model in a released workgroup gets the entries;
- a session on the platform model, one whose owner did not release the login to the workgroup, or one of a task with
  another session that has not ended and runs outside Anthropic (or on no known access yet, or is resuming), is
  rejected (`rights_denied`) and the log store sees no request; a task whose running sessions are all on Anthropic
  reads;
- the queries of one owner are bounded at once and per minute (the shared admission of `credentials.owner_bounds`,
  counted per type: `dfx.debug` queries do not count for `loki.query`);
- the user and the password are in no event, outbox item, answer or log line of the device;
- a time range that breaks a rule is `params_invalid` with pointers; there is no other path: `loki.tail` is
  `unknown_type`.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from agent_runner.loki import access, client, limits
from agent_runner.loki.executors import EXECUTORS
from agent_runner.loki.op_prechecks import PRECHECKS
from agent_runner.orgs.db import session
from agent_runner.orgs.keys import store_scope_key

from ..credentials.kit import ck, make_record
from ..operations.kit import OWNER, WG, OKit, setup
from ..reconcile.rig import Rig, standard_world
from .kit import PASSWORD, USER, LogStore, login_body

QUERY: dict[str, Any] = {"query": '{app="api"}', "since_minutes": 5, "limit": 10}


def with_kit(
    dsn: str, monkeypatch: pytest.MonkeyPatch, body: Callable[[OKit, LogStore, dict[str, Any]], Awaitable[None]]
) -> None:
    """A pipeline with the executor and pre-check of `loki.query`, the owner's `CK` on the device and the hub serving
    the owner's `loki` record put into the returned mapping (`404` while absent)."""
    logs = LogStore()
    monkeypatch.setattr(client, "transport", logs.transport())

    async def main() -> None:
        async with Rig(dsn).env(standard_world()) as env:
            found = await setup(env, executors=EXECUTORS, prechecks=PRECHECKS)
            async with session(env.pool) as conn:
                await store_scope_key(conn, env.sync.storage_key, ("cred", OWNER, 1), ck(OWNER), source="wrap")
            served: dict[str, Any] = {}
            original = env.hub.route

            def route(method: str, target: str, data: Any) -> tuple[int, dict[str, Any]]:
                if (method, target) == ("GET", f"/v1/device/credentials/{OWNER}/loki"):
                    return (200, {"record": served["record"]}) if served else (404, {"error": "not_found"})
                return original(method, target, data)

            env.hub.route = route  # type: ignore[method-assign,assignment]
            await body(found, logs, served)

    asyncio.run(main())


def release(served: dict[str, Any], wgs: list[str]) -> None:
    served["record"] = make_record(login_body(wgs=wgs), owner=OWNER, kind="loki", author="alice")


async def _everything(kit: OKit) -> str:
    events = [(item["body"] if kind == "event" else item) for kind, item in await kit.outbox()]
    registrations = [
        kit.hub.params_event(index) for index, sent in enumerate(kit.hub.requests) if "params_event" in sent
    ]
    return json.dumps([events, registrations, kit.guest.answers(), kit.hub.requests]) + "\n".join(kit.lines)


async def _sql(kit: OKit, statement: str, *params: object) -> None:
    async with kit.env.pool.connection() as conn:
        await conn.execute(statement, params or None)


async def _rejected(kit: OKit, sid: str, params: dict[str, Any], code: str) -> Any:
    kit.hub.decisions.append({"state": "rejected", "error_code": code})
    op = await kit.run(sid, "loki.query", params)
    assert op.state == "rejected"
    assert op.answer is not None
    assert op.answer["error"]["code"] == code
    return op.answer["error"]


def test_the_owners_session_gets_the_entries_and_the_login_stays_on_the_device(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(kit: OKit, logs: LogStore, served: dict[str, Any]) -> None:
        release(served, [WG])
        sid = await kit.session(model_access="subscription")
        op = await kit.run(sid, "loki.query", QUERY)
        assert op.state == "succeeded", (op.error_code, op.answer)
        assert op.answer is not None
        assert [entry["line"] for entry in op.answer["result"]["entries"]] == ["third", "second", "first"]
        _header, params = kit.hub.params_event()
        assert (params["type"], params["params"]) == ("loki.query", QUERY)
        audits = [item for kind, item in await kit.outbox() if kind == "audit"]
        assert [(row["action"], row["detail"]["range_seconds"], row["detail"]["entries"]) for row in audits] == [
            ("loki.read", 300, 3)
        ]
        trace = await _everything(kit)
        for secret in (PASSWORD, USER):
            assert secret not in trace
        assert len(logs.requests) == 1

    with_kit(store_dsn, monkeypatch, body)


def test_another_model_or_a_missing_release_is_rejected_and_nothing_is_read(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(kit: OKit, logs: LogStore, served: dict[str, Any]) -> None:
        release(served, [WG])
        platform = await kit.session(model_access="platform")
        error = await _rejected(kit, platform, QUERY, "rights_denied")
        assert error["message"] == access.NOT_ANTHROPIC
        await _sql(kit, "UPDATE runner.session SET state = 'stopped' WHERE id = %s", platform)
        release(served, [])
        own = await kit.session(2, model_access="api_key")
        error = await _rejected(kit, own, QUERY, "rights_denied")
        assert "not released to this workgroup" in error["message"]
        bad = {"query": "q", "since_minutes": 5, "start": "2026-12-01T10:00:00.000Z"}
        error = await _rejected(kit, own, bad, "params_invalid")
        assert error["pointers"] == ["/params/since_minutes", "/params/start"]
        kit.hub.decisions.append({"state": "rejected", "error_code": "unknown_type"})
        tail = await kit.run(own, "loki.tail", {"query": "q"})
        assert (tail.state, tail.answer and tail.answer["error"]["code"]) == ("rejected", "unknown_type")
        assert logs.requests == []
        assert [item for kind, item in await kit.outbox() if kind == "audit"] == []

    with_kit(store_dsn, monkeypatch, body)


@pytest.mark.parametrize(
    ("other", "state", "allowed"),
    [
        pytest.param("platform", "working", False, id="subagent-on-the-platform"),
        pytest.param("platform", "suspended", False, id="suspended-on-the-platform"),
        pytest.param(None, "requested", False, id="access-not-known-yet"),
        pytest.param("subscription", "resuming", False, id="resuming-on-the-subscription"),
        pytest.param("deepseek", "idle", False, id="another-access"),
        pytest.param("api_key", "working", True, id="all-anthropic"),
        pytest.param("subscription", "idle", True, id="all-on-the-subscription"),
        pytest.param("platform", "stopped", True, id="stopped-on-the-platform"),
        pytest.param("platform", "failed", True, id="failed-on-the-platform"),
    ],
)
def test_a_read_needs_every_running_session_of_the_task_on_anthropic(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, other: str | None, state: str, *, allowed: bool
) -> None:
    async def body(kit: OKit, logs: LogStore, served: dict[str, Any]) -> None:
        release(served, [WG])
        sid = await kit.session(model_access="subscription")
        sibling = await kit.session(2, depth=1, model_access=other)
        await _sql(kit, "UPDATE runner.session SET state = %s WHERE id = %s", state, sibling)
        if allowed:
            op = await kit.run(sid, "loki.query", QUERY)
            assert op.state == "succeeded", (op.error_code, op.answer)
            assert len(logs.requests) == 1
            return
        error = await _rejected(kit, sid, QUERY, "rights_denied")
        assert error["message"] == access.TASK_NOT_ANTHROPIC
        assert logs.requests == []
        assert [item for kind, item in await kit.outbox() if kind == "audit"] == []

    with_kit(store_dsn, monkeypatch, body)


def test_the_queries_of_one_owner_are_bounded(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(kit: OKit, logs: LogStore, served: dict[str, Any]) -> None:
        release(served, [WG])
        sid = await kit.session(model_access="subscription")
        for n in range(limits.MAX_PER_MINUTE):
            assert (await kit.run(sid, "loki.query", QUERY)).state == "succeeded", n
        error = await _rejected(kit, sid, QUERY, "limit_exceeded")
        assert error["message"] == limits.TOO_MANY
        assert len(logs.requests) == limits.MAX_PER_MINUTE
        # the admissions of another type are not counted for this one
        await _sql(kit, "UPDATE runner.operation SET type = 'dfx.debug' WHERE dfx_admitted_at IS NOT NULL")
        assert (await kit.run(sid, "loki.query", QUERY)).state == "succeeded"
        # two open queries: the third is refused
        await _sql(kit, "UPDATE runner.operation SET dfx_admitted_at = NULL")
        for _ in range(limits.MAX_RUNNING):
            op_id = await kit.request(sid, "loki.query", QUERY)
            found = await kit.pipeline._checks(await kit.op(op_id))
            assert found is not None
            assert "error" not in found[2]  # admitted, still open
        error = await _rejected(kit, sid, QUERY, "limit_exceeded")
        assert error["message"] == limits.RUNNING

    with_kit(store_dsn, monkeypatch, body)
