"""Test kit of the LOKI-01 runner suites: the hub's end of `POST /v1/device/loki/query` on the credential rig's hub
(every request checked against its contract and recorded, the answers queued by the test, each checked against the
response contract when it is a `200`), sessions in the runner's store and the collaborators an executor gets."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast
from urllib.parse import urlsplit

from agent_runner.crypto.ids import uuid7
from agent_runner.operations.extensions import OperationContext
from agent_runner.sessions.records import LocalSession
from tests.platform.runner.credentials.kit import ALICE, Env, pid
from tests.platform.runner.mail.kit import OpEnv
from tests.platform.runner.reconcile.rig import PlatformHub

Json = dict[str, Any]
ORG = pid("a/org")
WG = pid("a/wg/default")
TASK = pid("task/one")
SESSION = pid("session/one")
TARGET = "/v1/device/loki/query"
PARAMS: Json = {"query": '{app="api"} |= "error"', "since_minutes": 30, "limit": 50}
RESULT: Json = {
    "result_type": "streams",
    "entries": [{"ts": "1764670000000000001", "labels": {"app": "api"}, "line": "first"}],
    "series": [],
    "rows_total": 1,
    "truncated": False,
}

__all__ = ["ALICE", "OpEnv"]


def serve(hub: PlatformHub, answers: list[tuple[int, Json]]) -> list[Json]:
    """Let the hub answer `POST /v1/device/loki/query` with `answers` in order; the request bodies it received."""
    seen: list[Json] = []
    original = hub.route

    def route(method: str, target: str, body: Any) -> tuple[int, dict[str, Any]]:
        if method == "POST" and urlsplit(target).path == TARGET:
            hub.check("api/device-loki-query.request.json", body)
            seen.append(body)
            status, answer = answers.pop(0)
            if status == 200:
                hub.check("api/device-loki-query.response.json", answer)
            return status, answer
        return original(method, target, body)

    hub.route = route  # type: ignore[method-assign]
    return seen


async def add_session(
    env: Env,
    n: int,
    *,
    state: str = "working",
    model_access: str | None = "subscription",
    agent_program: str | None = "claude-code",
) -> None:
    """A subagent session of the task in the runner's store (the columns the rule of the permitted provider families
    reads)."""
    async with env.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.session (id, task_id, org_id, wg_id, parent_id, depth, state, model_access,"
            " agent_program) VALUES (%s, %s, %s, %s, %s, 1, %s, %s, %s)",
            (pid(f"session/{n}"), TASK, ORG, WG, SESSION, state, model_access, agent_program),
        )


def session(wg: str = WG, owner: str | None = ALICE, model_access: str | None = "subscription") -> LocalSession:
    return cast(
        LocalSession,
        SimpleNamespace(
            id=SESSION, task_id=TASK, org_id=ORG, wg_id=wg, owner_id=owner, depth=0, model_access=model_access
        ),
    )


def operation(actor: str | None = ALICE, wg: str = WG) -> Any:
    return SimpleNamespace(id=uuid7(), task_id=TASK, session_id=SESSION, org_id=ORG, wg_id=wg, actor_id=actor)


def operation_context(
    env: Env, op_env: OpEnv, params: Json, *, model_access: str | None = "subscription", attempt: int = 1
) -> OperationContext:
    return OperationContext(
        context=env.context,
        operation=operation(),
        session=session(model_access=model_access),
        params=params,
        data={},
        attempt=attempt,
        env=op_env,
    )
