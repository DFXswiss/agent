"""Test kit of the LOKI-01 runner suites: a double of the log store (`GET /loki/api/v1/query_range` over an httpx
transport, every request recorded), Loki login records sealed in their owner's `cred` scope and served by the
credential rig's hub, and the collaborators an executor gets."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import httpx

from agent_runner.crypto.ids import uuid7
from agent_runner.operations.extensions import OperationContext
from agent_runner.sessions.records import LocalSession
from tests.platform.runner.credentials.kit import ALICE, Env, make_record, pid
from tests.platform.runner.mail.kit import OpEnv

Json = dict[str, Any]
KIND = "loki"
ORG = pid("a/org")
WG = pid("a/wg/default")
OTHER_WG = pid("a/wg/one")
URL = "https://logs.example.com/base"
USER = "someone-platform"
PASSWORD = "double-password-of-the-login-9c1e"
PATH = "/base/loki/api/v1/query_range"
STREAMS: list[Json] = [
    {
        "stream": {"app": "api", "level": "info"},
        "values": [["1764670000000000003", "third"], ["1764670000000000001", "first"]],
    },
    {"stream": {"app": "api", "level": "error"}, "values": [["1764670000000000002", "second"]]},
]

__all__ = ["ALICE", "OpEnv"]


def login_body(*, wgs: list[str] | None = None, **changes: Any) -> Json:
    body: Json = {"url": URL, "user": USER, "password": PASSWORD}
    if wgs is not None:
        body["use"] = {"wgs": wgs}
    body.update(changes)
    return body


def store(env: Env, body: Json, *, owner: str = ALICE, author: str = "alice", version: int = 1, epoch: int = 1) -> str:
    """Put a sealed `loki` record of `owner` on the rig's hub (under the owner's `CK` of `epoch`); its record ID."""
    record_id = uuid7()
    env.hub.records[(owner, KIND)] = make_record(
        body, owner=owner, kind=KIND, author=author, record_id=record_id, version=version, epoch=epoch
    )
    return record_id


async def forget(env: Env) -> None:
    """Empty the device's credential cache (the hub's hint after a change makes the device read the record again)."""
    async with env.pool.connection() as conn:
        await conn.execute("DELETE FROM runner.credential_cache")


def streams_body(result: list[Any] | None = None, result_type: str = "streams") -> Json:
    return {
        "status": "success",
        "data": {"resultType": result_type, "result": STREAMS if result is None else result, "stats": {}},
    }


@dataclass
class LogStore:
    """The log store as far as `loki.query` uses it: `GET /loki/api/v1/query_range` with Basic authentication."""

    body: Any = None
    """The answer's body (None: the streams of `STREAMS`)."""
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)
    raises: BaseException | None = None
    requests: list[tuple[str, str, dict[str, str], dict[str, str]]] = field(default_factory=list)
    """`(method, path, query, headers)` of every request."""

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, request.url.path, dict(request.url.params), dict(request.headers)))
        if self.raises is not None:
            raise self.raises
        expected = "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
        if request.headers.get("authorization") != expected:
            return httpx.Response(401, text="authentication required")
        if request.url.path != PATH:
            return httpx.Response(404, text="404 page not found")
        body = streams_body() if self.body is None else self.body
        if isinstance(body, bytes):
            return httpx.Response(self.status, content=body, headers=self.headers)
        return httpx.Response(self.status, json=body, headers=self.headers)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def paths(self) -> list[str]:
        return [path for _method, path, _query, _headers in self.requests]


def session(wg: str = WG, owner: str | None = ALICE, model_access: str | None = "subscription") -> LocalSession:
    return cast(
        LocalSession,
        SimpleNamespace(
            id=pid("session/one"),
            task_id=pid("task/one"),
            org_id=ORG,
            wg_id=wg,
            owner_id=owner,
            depth=0,
            model_access=model_access,
        ),
    )


def operation(actor: str | None = ALICE, wg: str = WG) -> Any:
    return SimpleNamespace(
        id=uuid7(),
        task_id=pid("task/one"),
        session_id=pid("session/one"),
        org_id=ORG,
        wg_id=wg,
        actor_id=actor,
        created_at=datetime.now(UTC),
    )


def operation_context(
    env: Env,
    op_env: OpEnv,
    params: Json,
    *,
    wg: str = WG,
    actor: str | None = ALICE,
    owner: str | None = ALICE,
    model_access: str | None = "subscription",
) -> OperationContext:
    return OperationContext(
        context=env.context,
        operation=operation(actor, wg),
        session=session(wg, owner, model_access),
        params=params,
        data={},
        attempt=1,
        env=op_env,
    )
