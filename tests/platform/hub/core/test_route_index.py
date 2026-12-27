"""The route search of the hub (`agent_hub.http.routing.RouteIndex`, `RouteDispatch`; ADR-1191): every request finds the
route a walk over all routes finds, and is answered by it without a second search."""

from __future__ import annotations

import asyncio
import re
import threading
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import APIRouter
from fastapi.dependencies import utils
from fastapi.routing import APIRoute, APIWebSocketRoute
from psycopg_pool import ConnectionPool
from starlette.routing import Mount
from starlette.types import Message, Receive, Scope, Send

from agent_hub.app import discovered_routers
from agent_hub.config import HubConfig
from agent_hub.device.keys import AnyDevice
from agent_hub.http.routing import MATCH_KEY, HubRouter, RouteDispatch, RouteIndex, match_route
from tests.platform.hub.conftest import FixedClock, HubHarness, start_hub

PARAMETER = re.compile(r"\{[^}]*\}")
METHODS = ("GET", "HEAD", "POST", "PUT", "DELETE", "PATCH")

router = HubRouter()


@router.get("/v1/test/things/{thing}", auth="anon", right="anon")
async def thing(thing: str) -> dict[str, Any]:
    return {"thing": thing}


@router.get("/v1/test/device/thread", auth="device", right="device:any", read_resource="device.state")
async def thread(device: AnyDevice) -> dict[str, Any]:
    return {"loop": threading.current_thread().name}


@pytest.fixture
def hub(hub_config: HubConfig, hub_pool: ConnectionPool[Any], clock: FixedClock) -> Iterator[HubHarness]:
    yield from start_hub(hub_config, hub_pool, clock, routers=[("test", router)])


def scope_of(path: str, method: str = "GET", kind: str = "http") -> Scope:
    return {"type": kind, "path": path, "root_path": "", "method": method, "headers": [], "query_string": b""}


def paths_of(path: str) -> list[str]:
    """Texts the pattern `path` matches or nearly matches: its parameters filled in, a segment more or less, a slash or
    a line break at the end."""
    filled = [PARAMETER.sub(text, path) for text in ("x", "0193002d-0000-7000-8000-000000000042", "a.b-c", "a/b", "7")]
    return [*filled, *(filled[0] + end for end in ("/", "\n", "/more")), path.rsplit("/", 1)[0] or "/"]


def test_every_served_path_finds_the_route_of_a_walk_over_all_routes() -> None:
    routes = [route for _, area in discovered_routers() for route in area.routes]
    index = RouteIndex(routes)
    found = 0
    for path in sorted({text for route in routes for text in paths_of(getattr(route, "path", "/"))}):
        assert len(index.candidates(path)) < 40, path
        for scope in [*(scope_of(path, method) for method in METHODS), scope_of(path, kind="websocket")]:
            expected, actual = match_route(routes, scope), index.match(scope)
            assert actual.route is expected.route, (path, scope["type"], scope["method"])
            assert actual.path_params == expected.path_params
            found += expected.route is not None
    assert found > len(routes)  # the paths reach routes, they are not all unknown


def test_the_order_of_the_routes_decides_between_two_that_match() -> None:
    area = APIRouter()

    async def endpoint() -> None:
        return None

    for path in ("/a/{x}", "/a/b", "/{rest:path}", "/a/{x}/c", "/a/pre-{x}"):
        area.add_api_route(path, endpoint, methods=["GET"])
    first, _, rest, longer, _ = area.routes
    index = RouteIndex(area.routes)
    assert index.match(scope_of("/a/b")).route is first
    assert index.match(scope_of("/a/pre-1")).route is first
    assert index.match(scope_of("/a/b/c")).route is rest  # registered before the exact one
    assert longer in index.candidates("/a/b/c")
    assert index.match(scope_of("/")).route is rest
    assert index.match(scope_of("/a/b", "POST")).route is None


def test_a_route_added_later_is_found_and_one_without_a_path_is_always_asked() -> None:
    area = APIRouter()
    index = RouteIndex(area.routes)
    assert index.match(scope_of("/late")).route is None

    async def endpoint() -> None:
        return None

    area.add_api_route("/late", endpoint, methods=["GET"])
    assert index.match(scope_of("/late")).route is area.routes[0]
    mount = Mount("/files", routes=[])
    area.routes.append(mount)
    assert mount in index.candidates("/anything")
    assert index.match(scope_of("/files/x")).route is None  # as `match_route`: only declared routes are found


def test_the_app_calls_the_route_the_pipeline_found_and_searches_no_second_time(
    hub: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []
    for kind in (APIRoute, APIWebSocketRoute):
        matches = kind.matches

        def counted(self: Any, scope: Scope, matches: Any = matches) -> Any:
            asked.append(self.path)
            return matches(self, scope)

        monkeypatch.setattr(kind, "matches", counted)
    answer = hub.anon.get("/v1/test/things/one")
    assert (answer.status_code, answer.json()) == (200, {"thing": "one"})
    assert asked == ["/v1/test/things/{thing}"]


def test_unknown_paths_and_methods_get_the_answers_of_the_router(hub: HubHarness) -> None:
    unknown = hub.anon.get("/v1/test/nothing")
    assert (unknown.status_code, unknown.json()["error"]) == (404, "not_found")
    other = hub.anon.post("/v1/test/things/one")  # the router's 405, which the hub sends as an unknown route
    assert (other.status_code, other.json()["error"]) == (404, "not_found")


@pytest.mark.parametrize("match", [None, "no match"])
def test_a_request_the_pipeline_did_not_match_goes_to_the_router(match: Any) -> None:
    passed: list[Scope] = []

    async def following(scope: Scope, receive: Receive, send: Send) -> None:
        passed.append(scope)

    async def receive() -> Message:
        return {"type": "http.request"}

    async def send(message: Message) -> None:
        raise AssertionError(message)

    scope = scope_of("/x")
    if match is not None:
        scope[MATCH_KEY] = match
    asyncio.run(RouteDispatch(APIRouter(), following)(scope, receive, send))
    assert passed == [scope]
    assert MATCH_KEY not in scope


def test_the_gate_dependencies_of_a_device_route_take_no_worker_thread(
    hub: HubHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FastAPI hands every dependency that is no coroutine to a worker thread: three per device request before."""

    async def refused(function: Any, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"{function} ran in a worker thread")

    monkeypatch.setattr(utils, "run_in_threadpool", refused)
    assert hub.device().get("/v1/test/device/thread").status_code == 200
