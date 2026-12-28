"""A request without an answer (`agent_platform.hub.no_answer`): `hub_timeout` when the hub was reached and did not
answer in time, `hub_unreachable` for everything else, for reads and writes, signed and anonymous."""

from __future__ import annotations

import asyncio
import functools
import socket
import threading
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from agent_platform import hub as hub_client
from agent_platform import relay
from agent_platform.errors import NEXT, PlatformError, unanswered
from agent_platform.hub import AgentClient, anon_request, no_answer
from agent_runner.crypto import agent as agent_crypto
from agent_runner.crypto.ids import uuid7
from agent_runner.sync.http import HubClient

from .conftest import Tool
from .hubfake import HubFake, User
from .test_tasks import default_wg

UNREACHABLE: list[type[httpx.TransportError]] = [
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.PoolTimeout,
    httpx.WriteTimeout,
    httpx.WriteError,
    httpx.ReadError,
    httpx.RemoteProtocolError,
]
CALLS: list[tuple[str, object | None]] = [("GET", None), ("POST", {"a": 1})]


@pytest.fixture
def silent() -> Iterator[str]:
    """The origin of a server that takes connections and requests and never answers."""
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        yield f"http://127.0.0.1:{server.getsockname()[1]}"


@pytest.fixture
def closed() -> str:
    """The origin of a port nobody listens on."""
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{server.getsockname()[1]}"


def signed(origin: str, method: str, body: object | None) -> str:
    """The code of a signed request that fails."""
    client = AgentClient(origin, uuid7(), agent_crypto.new_agent(), bytes(32))
    try:
        with pytest.raises(PlatformError) as failed:
            client.call(method, "/v1/x", body)
    finally:
        client.close()
    assert unanswered(failed.value)
    assert hub_client.may_have_taken_effect(failed.value)
    return failed.value.code


def anonymous(origin: str, method: str, body: object | None) -> str:
    """The code of an anonymous request that fails."""
    with pytest.raises(PlatformError) as failed:
        anon_request(origin, method, "/v1/x", body)
    return failed.value.code


def impatient(monkeypatch: pytest.MonkeyPatch, **options: Any) -> None:
    """The signed client of the tool with other bounds."""
    monkeypatch.setattr(hub_client, "HubClient", functools.partial(HubClient, **options))


@pytest.mark.parametrize(("method", "body"), CALLS)
def test_a_hub_that_was_reached_and_does_not_answer_is_a_timeout(
    monkeypatch: pytest.MonkeyPatch, silent: str, method: str, body: object | None
) -> None:
    impatient(monkeypatch, timeout=0.2)
    assert signed(silent, method, body) == "hub_timeout"
    impatient(monkeypatch, deadlines={"control": 0.2})  # the bound of the whole attempt, after the request went out
    assert signed(silent, method, body) == "hub_timeout"
    monkeypatch.setattr(hub_client, "ANON_TIMEOUT_S", 0.2)
    assert anonymous(silent, method, body) == "hub_timeout"


@pytest.mark.parametrize(("method", "body"), CALLS)
def test_a_hub_nobody_connects_to_is_unreachable(closed: str, method: str, body: object | None) -> None:
    assert signed(closed, method, body) == "hub_unreachable"
    assert anonymous(closed, method, body) == "hub_unreachable"


class Failing(httpx.AsyncBaseTransport):
    """A transport that fails with `error`, or waits for ever without one."""

    def __init__(self, error: type[httpx.TransportError] | None) -> None:
        self.error = error

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if self.error is None:
            await asyncio.Event().wait()
        raise (self.error or httpx.ConnectError)("failed", request=request)


@pytest.mark.parametrize(("method", "body"), CALLS)
@pytest.mark.parametrize(
    ("error", "code"),
    [(httpx.ReadTimeout, "hub_timeout"), *((error, "hub_unreachable") for error in UNREACHABLE)],
)
def test_each_failure_of_the_transport_has_its_code(
    monkeypatch: pytest.MonkeyPatch,
    error: type[httpx.TransportError],
    code: str,
    method: str,
    body: object | None,
) -> None:
    monkeypatch.setattr(relay, "transport", lambda: Failing(error))
    assert signed("http://hub.example", method, body) == code

    def fail(*_args: object, **_kwargs: object) -> httpx.Response:
        raise error("failed")

    monkeypatch.setattr(httpx.Client, "request", fail)
    assert anonymous("http://hub.example", method, body) == code


@pytest.mark.parametrize("status", [200, 502])
def test_an_answer_that_is_no_json_is_an_answer(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    """An answer in time is refused for its form, never named late or unreachable."""
    monkeypatch.setattr(httpx.Client, "request", lambda *_args, **_kwargs: httpx.Response(status, content=b"<html>"))
    with pytest.raises(PlatformError) as failed:
        anon_request("http://hub.example", "GET", "/v1/x")
    assert (failed.value.code, failed.value.fields) == (
        "hub_refused",
        {"reason": "response_invalid", "status": status},
    )
    assert not unanswered(failed.value)


def test_a_deadline_before_the_request_went_out_is_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(relay, "transport", lambda: Failing(None))
    impatient(monkeypatch, deadlines={"control": 0.05})
    assert signed("http://hub.example", "GET", None) == "hub_unreachable"


def test_the_causes_of_the_signed_client() -> None:
    assert no_answer("DeadlineExceeded", True).code == "hub_timeout"
    assert no_answer("DeadlineExceeded", None).code == "hub_unreachable"
    assert no_answer("ClientRebuilt", True).code == "hub_unreachable"  # the pool of this computer was built anew
    assert no_answer(None).code == "hub_unreachable"
    assert not unanswered(PlatformError("hub_refused"))


def test_a_command_names_the_late_hub_and_a_write_may_have_taken_effect(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read that got no answer names the hub, not the network. A write whose answer came too late was carried out:
    the failure names its task, and the same command with `--id` finds it instead of creating a second one."""
    wg = default_wg(hub, account)
    handle = hub.handle
    release = threading.Event()

    def late(method: str, target: str, headers: dict[str, str], raw: bytes) -> tuple[Any, ...]:
        answer = handle(method, target, headers, raw)
        if target.startswith("/v1/me/audit") or (method, target) == ("POST", "/v1/tasks"):
            release.wait(20)
        return answer

    try:
        with monkeypatch.context() as patched:
            patched.setattr(hub, "handle", late)
            impatient(patched, timeout=2.0)
            read = tool.run("audit")
            written = tool.run("task", "create", "--wg", wg, "--text", "Hello")[1]
    finally:
        release.set()
    assert read == (1, {"ok": False, "error": "hub_timeout", "next": NEXT["hub_timeout"]})
    assert "network connection" not in NEXT["hub_timeout"]
    assert (written["error"], list(hub.tasks)) == ("hub_timeout", [written["task_id"]])
    again = tool.run("task", "create", "--wg", wg, "--text", "Hello", "--id", written["task_id"])[1]
    assert (again["task_id"], again["existing"]) == (written["task_id"], True), again
    assert list(hub.tasks) == [written["task_id"]]
