"""U-RUN-loki (ADR-775): `loki.query` through the real operation pipeline - registration at the hub, the pre-check, the
hub's run of the query and the result in the session's answer; the device never holds the login of the log store.

The rig's hub answers the registration (`OpsHub`) and `POST /v1/device/loki/query`; a real store."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from agent_runner.loki import access
from agent_runner.loki.executors import EXECUTORS
from agent_runner.loki.op_prechecks import PRECHECKS

from ..operations.kit import OKit, setup
from ..reconcile.rig import Rig, standard_world
from .kit import PARAMS, RESULT, serve

Answers = list[tuple[int, dict[str, Any]]]


def with_kit(dsn: str, body: Callable[[OKit, Answers, list[dict[str, Any]]], Awaitable[None]]) -> None:
    async def main() -> None:
        async with Rig(dsn).env(standard_world()) as env:
            found = await setup(env, executors=EXECUTORS, prechecks=PRECHECKS)
            answers: Answers = []
            seen = serve(env.hub, answers)
            await body(found, answers, seen)

    asyncio.run(main())


def test_a_session_on_a_permitted_access_gets_the_result_from_the_hub(store_dsn: str) -> None:
    async def body(kit: OKit, answers: Answers, seen: list[dict[str, Any]]) -> None:
        answers.append((200, {"outcome": "ok", "result": RESULT}))
        sid = await kit.session(model_access="subscription")
        op = await kit.run(sid, "loki.query", PARAMS)
        assert op.state == "succeeded", (op.error_code, op.answer)
        assert op.answer is not None
        assert op.answer["result"] == RESULT
        _header, params = kit.hub.params_event()
        assert (params["type"], params["params"]) == ("loki.query", PARAMS)
        assert [(body["operation_id"], body["attempt"], body["params"]) for body in seen] == [(op.id, 1, PARAMS)]
        assert [item for kind, item in await kit.outbox() if kind == "audit"] == []
        assert "first" not in "\n".join(kit.lines)

    with_kit(store_dsn, body)


def test_the_hubs_refusal_fails_the_operation(store_dsn: str) -> None:
    async def body(kit: OKit, answers: Answers, _seen: list[dict[str, Any]]) -> None:
        message = "Production logs are not released to this workgroup."
        answers.append((200, {"outcome": "failed", "code": "rights_denied", "message": message, "retryable": False}))
        sid = await kit.session(model_access="api_key")
        op = await kit.run(sid, "loki.query", PARAMS)
        assert (op.state, op.error_code) == ("failed", "rights_denied")
        assert op.answer is not None
        assert json.dumps(op.answer).count(message) == 1

    with_kit(store_dsn, body)


@pytest.mark.parametrize(
    ("params", "pointers"),
    [
        (
            {"query": "q", "since_minutes": 5, "start": "2026-12-01T10:00:00.000Z"},
            ["/params/since_minutes", "/params/start"],
        ),
    ],
)
def test_a_session_off_the_permitted_families_or_a_bad_range_is_rejected_before_the_hub(
    store_dsn: str, params: dict[str, Any], pointers: list[str]
) -> None:
    async def body(kit: OKit, _answers: Answers, seen: list[dict[str, Any]]) -> None:
        platform = await kit.session(model_access="platform")
        kit.hub.decisions.append({"state": "rejected", "error_code": "rights_denied"})
        op = await kit.run(platform, "loki.query", PARAMS)
        assert op.state == "rejected"
        assert op.answer is not None
        assert op.answer["error"]["message"] == access.NOT_PERMITTED
        own = await kit.session(2, model_access="subscription")
        kit.hub.decisions.append({"state": "rejected", "error_code": "params_invalid"})
        bad = await kit.run(own, "loki.query", params)
        assert bad.answer is not None
        assert bad.answer["error"]["pointers"] == pointers
        assert seen == []

    with_kit(store_dsn, body)
