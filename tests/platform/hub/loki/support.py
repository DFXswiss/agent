"""Test support of the production-logs suites (ADR-775): a double of the log store (`GET /loki/api/v1/query_range`
with Basic authentication, every request recorded) and `Logs`, the scene's helper for released workgroups, accepted
`loki.query` operations and the device's requests to the hub."""

from __future__ import annotations

import asyncio
import base64
import time
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import httpx

from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import Actor, new_id

Json = dict[str, Any]
URL = "https://logs.example.com/base"
USER = "agent-hub"
PASSWORD = "double-password-of-the-hub-login-7f3a"
PATH = "/base/loki/api/v1/query_range"
TARGET = "/v1/device/loki/query"
STREAMS: list[Json] = [
    {
        "stream": {"app": "api", "level": "info"},
        "values": [["1764670000000000003", "third"], ["1764670000000000001", "first"]],
    },
    {"stream": {"app": "api", "level": "error"}, "values": [["1764670000000000002", "second"]]},
]
QUERY = '{app="api"} |= "error"'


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
    seconds: float = 0.0
    """How long the store works on a request before it answers."""
    requests: list[tuple[str, str, dict[str, str], dict[str, str]]] = field(default_factory=list)
    """`(method, path, query, headers)` of every request."""

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, request.url.path, dict(request.url.params), dict(request.headers)))
        if self.raises is not None:
            raise self.raises
        expected = "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
        if request.headers.get("authorization") != expected:
            return httpx.Response(401, text="authentication required")
        if request.method != "GET" or request.url.path != PATH:
            return httpx.Response(404, text="404 page not found")
        body = streams_body() if self.body is None else self.body
        if isinstance(body, bytes):
            return httpx.Response(self.status, content=body, headers=self.headers)
        return httpx.Response(self.status, json=body, headers=self.headers)

    async def _answer(self, request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(self.seconds)
        return self.handle(request)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._answer)


@dataclass
class Logs:
    """The scene's helper (module docstring)."""

    ops: Ops
    store: LogStore

    @property
    def desk(self) -> Any:
        return self.ops.desk

    @property
    def scene(self) -> Any:
        return self.ops.scene

    def session(self, model_access: str | None = "subscription", device: Actor | None = None) -> tuple[str, str]:
        """A task of `writer` and its `working` main session on the device, on `model_access`."""
        task, session = self.ops.session(device)
        self.desk.execute("UPDATE hub.session SET model_access = %s WHERE id = %s", model_access, session)
        return task, session

    def accepted(self, session: str) -> str:
        """An accepted `loki.query` of the session; its ID."""
        operation, answer = self.ops.decide(session, "loki.query")
        assert answer["state"] == "accepted", answer
        return operation

    def release(self, enabled: bool = True, actor: Actor | None = None) -> httpx.Response:
        who = actor or self.scene.admin
        return who.browser.put(f"/v1/workgroups/{self.scene.wg}/logs", json={"enabled": enabled})

    def released(self) -> None:
        response = self.release()
        assert response.status_code == 200, response.text

    def ask(
        self,
        operation: str,
        session: str,
        params: Json | None = None,
        *,
        attempt: int = 1,
        device: Actor | None = None,
        **options: Any,
    ) -> httpx.Response:
        body = {
            "operation_id": operation,
            "session_id": session,
            "attempt": attempt,
            "params": {"query": QUERY, "since_minutes": 30, "limit": 50} if params is None else params,
        }
        self.ops.hub.clock.advance(0.3)
        return self.ops.fleet.client(device or self.ops.device).post(TARGET, json=body, **options)

    def answer(self, operation: str, session: str, params: Json | None = None, **options: Any) -> Json:
        response = self.ask(operation, session, params, **options)
        assert response.status_code == 200, response.text
        return dict(response.json())

    def announce(self, *tokens: str) -> None:
        """The device announces `tokens` beside what it announced."""
        self.desk.execute("UPDATE hub.device SET features = features || %s::text[]", list(tokens))

    def fetched(self, operation: str, session: str, params: Json | None = None, **options: Any) -> Json:
        """The answer of an accepted attempt: asked again as the runner does until it is there."""
        until = time.monotonic() + 20
        while time.monotonic() < until:
            answer = self.answer(operation, session, params, **options)
            if answer != {"outcome": "pending"}:
                return answer
            time.sleep(0.02)
        raise AssertionError("the accepted query never ended")

    def earlier(self, *, owner: str, task: str, count: int, finished: bool = False, age: float = 0) -> None:
        """`count` rows of hub.log_query as earlier queries left them, started `age` seconds ago."""
        at = self.ops.hub.clock() - timedelta(seconds=age)
        for _ in range(count):
            self.desk.execute(
                "INSERT INTO hub.log_query (operation_id, attempt, org_id, wg_id, task_id, session_id, owner_id,"
                " device_id, logql, range_start, range_end, row_limit, direction, outcome, entries, started_at,"
                " finished_at) VALUES (%s, 1, %s, %s, %s, %s, %s, %s, 'x', %s, %s, 1, 'backward', %s, %s, %s, %s)",
                new_id(),
                self.scene.org,
                self.scene.wg,
                task,
                new_id(),
                owner,
                self.ops.device.id,
                at - timedelta(hours=1),
                at,
                "ok" if finished else None,
                0 if finished else None,
                at,
                at if finished else None,
            )

    def queries(self) -> list[tuple[Any, ...]]:
        return [
            tuple(row)
            for row in self.desk.rows(
                "SELECT operation_id::text, attempt, logql, row_limit, direction, outcome, entries,"
                " finished_at IS NOT NULL FROM hub.log_query ORDER BY started_at, attempt"
            )
        ]

    def audits(self, action: str = "loki.read") -> list[tuple[Any, ...]]:
        return [
            tuple(row)
            for row in self.desk.rows(
                "SELECT result, actor_kind, actor_id::text, target_id, detail FROM hub.audit WHERE action = %s"
                " ORDER BY seq",
                action,
            )
        ]
