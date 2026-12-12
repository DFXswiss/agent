"""Test kit of the ADR-940 P2 runner suites: the hub's device routes of a monitor (every request and every `200` answer
checked against its contract, a body above the route's own limit of the hub refused `413 size_exceeded` as the hub's
pipeline does, refusals as the hub sends them), a store with the workgroup's key, sessions and the mode, and a guest
of the session's VM."""

from __future__ import annotations

import asyncio
import os
import re
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from fastapi.routing import APIRoute

from agent_hub.http.routing import SPEC_ATTRIBUTE
from agent_hub.monitor import routes as monitor_routes
from agent_hub.monitorops import routes as monitorops_routes
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.modes import state as mode_state
from agent_runner.monitor import seal
from agent_runner.orgs.db import session as store_session
from agent_runner.orgs.keys import store_scope_key
from agent_runner.store.pool import open_pool
from agent_runner.sync.http import HubRefusal, HubTransportError, encode_body
from tests.platform.contracts.harness import Contracts
from tests.platform.runner.modes.support import CHOOSER, MAIN, TASK, WG, entry
from tests.platform.runner.modes.support import session as add_session

Json = dict[str, Any]
STORAGE_KEY = bytes(range(32))
WG_KEY = bytes(range(32, 64))
SALT = bytes(range(64, 96))
RUN = "0193000c-0000-7000-8000-0000000000d1"
LAST = "0193000c-0000-7000-8000-0000000000d2"
WAKE = "0193000c-0000-7000-8000-0000000000e1"
CONTRACTS = Contracts.load()
ROUTES = [
    (re.compile(r"PUT /v1/device/tasks/[^/]+/monitor/check"), "device-monitor-check-put"),
    (re.compile(r"GET /v1/device/tasks/[^/]+/monitor/check/[0-9]+"), "device-monitor-check-get"),
    (re.compile(r"GET /v1/device/tasks/[^/]+/monitor/runs/[^/]+/sealed"), "device-monitor-run-sealed"),
    (re.compile(r"PUT /v1/device/tasks/[^/]+/monitor/mutes/[^/]+"), "device-monitor-mute-put"),
    (re.compile(r"PUT /v1/device/tasks/[^/]+/monitor/interval"), "device-monitor-interval-put"),
    (re.compile(r"PUT /v1/device/tasks/[^/]+/monitor/runs/[^/]+"), "device-monitor-run-put"),
    (re.compile(r"PUT /v1/device/tasks/[^/]+/monitor/wakes/[^/]+"), "device-monitor-wake-put"),
    (re.compile(r"PUT /v1/device/tasks/[^/]+/monitor/turns/[^/]+"), "device-monitor-turn-put"),
    (re.compile(r"PUT /v1/device/monitor/notices/[^/]+"), "device-monitor-notice-put"),
]


def _body_limits() -> list[tuple[re.Pattern[str], int]]:
    """`(method and path, max_body)` of every device route of the hub's monitor areas, from their declarations."""
    found: list[tuple[re.Pattern[str], int]] = []
    for router in (monitor_routes.router, monitorops_routes.router):
        for route in router.routes:
            assert isinstance(route, APIRoute)
            spec = getattr(route, SPEC_ATTRIBUTE)
            path = re.sub(r"\{[^}]+\}", "[^/]+", route.path)
            for method in sorted((route.methods or set()) - {"HEAD"}):
                found.append((re.compile(f"{method} {path}"), spec.max_body))
    return found


BODY_LIMITS = _body_limits()


def body_limit(method: str, target: str) -> int:
    """The hub's body limit of a device route of a monitor."""
    return next(limit for pattern, limit in BODY_LIMITS if pattern.fullmatch(f"{method} {target}"))


Answer = Json | Exception
"""A `200` answer, or the refusal or transport failure the hub's client raises."""


@dataclass
class Hub:
    """The hub's end of the device routes of a monitor: answers queued per route name (`answers`), or by a handler."""

    answers: dict[str, list[Answer]] = field(default_factory=dict)
    calls: list[tuple[str, str, Any]] = field(default_factory=list)

    def name(self, method: str, target: str) -> str:
        for pattern, name in ROUTES:
            if pattern.fullmatch(f"{method} {target}"):
                return name
        raise AssertionError(f"no route {method} {target}")

    async def request(self, method: str, target: str, body: object | None = None) -> dict[str, object]:
        name = self.name(method, target)
        self.calls.append((method, target, body))
        if body is not None and len(encode_body(body)) > body_limit(method, target):
            raise HubRefusal(413, "size_exceeded")
        CONTRACTS.validate(f"api/{name}.request.json", {} if body is None else body)
        answer = self.answers[name].pop(0)
        if isinstance(answer, Exception):
            raise answer
        CONTRACTS.validate(f"api/{name}.response.json", answer)
        return answer

    def queue(self, name: str, *answers: Answer) -> None:
        self.answers.setdefault(name, []).extend(answers)


def refused(status: int, code: str, **detail: Any) -> HubRefusal:
    return HubRefusal(status, code, detail or None)


UNREACHABLE = HubTransportError("unreachable")


def sync(hub: Hub) -> Any:
    return SimpleNamespace(client=hub, storage_key=STORAGE_KEY)


@asynccontextmanager
async def store(dsn: str, *, key: bool = True) -> AsyncIterator[SimpleNamespace]:
    """A daemon context over the store: the workgroup's key (epoch 1), the task's main session and the mode."""
    pool = await open_pool(dsn, max_size=4)
    try:
        async with store_session(pool) as conn:
            if key:
                await store_scope_key(conn, STORAGE_KEY, ("wg", WG, 1), WG_KEY, source="wrap")
            await add_session(conn)
            await mode_state.store(conn, {"task_modes": {"api": 1, "tasks": {TASK: [entry("monitor")]}}})
        yield SimpleNamespace(pool=pool)
    finally:
        await pool.close()


def sealed(value: Any, *, kind: str, ref: str = "", epoch: int = 1, key: bytes = WG_KEY) -> str:
    return b64u_encode(seal.seal(key, epoch, value, kind=kind, wg_id=WG, task_id=TASK, ref=ref))


def check_answer(version: int = 1, script: bytes = b"print(1)\n", interpreter: str = "python3") -> Json:
    body = sealed(seal.check_plain(interpreter, SALT, script), kind="check")
    return {"version": version, "sealed": body, "sha256": "0" * 64, "size": len(script)}


def run_answer(
    run: str = RUN, *, state: str = "ok", result: Any = None, kept: Any = None, code: str | None = None
) -> Json:
    return {
        "run_id": run,
        "state": state,
        "error_code": code,
        "check_version": 1,
        "result_sealed": None if result is None else sealed(result, kind="result", ref=run),
        "state_sealed": None if kept is None else sealed(kept, kind="state", ref=run),
    }


@dataclass
class Guest:
    """The guest of the session's VM: its answers to the two monitor calls (or a failure)."""

    check: Json | Exception = field(default_factory=lambda: {"script": b64u_encode(b"print(1)\n"), "size": 9})
    run: Json | Exception = field(default_factory=dict)
    calls: list[tuple[str, Any]] = field(default_factory=list)

    async def __aenter__(self) -> Guest:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    async def monitor_check(self, session_id: str, path: str) -> Json:
        self.calls.append(("check", (session_id, path)))
        if isinstance(self.check, Exception):
            raise self.check
        return self.check

    async def monitor_run(self, session_id: str, request: Json, timeout_s: int) -> Json:
        self.calls.append(("run", (session_id, request, timeout_s)))
        if isinstance(self.run, Exception):
            raise self.run
        return self.run


def run_async(body: Callable[[], Coroutine[Any, Any, None]]) -> None:
    asyncio.run(body())


__all__ = ["CHOOSER", "MAIN", "TASK", "WG", "os"]
