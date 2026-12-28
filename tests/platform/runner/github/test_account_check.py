"""U-RUN-github: `credential.check` of the kind `github` (ADR-3819) through the real request frame: the central executor
asks GitHub whose token the person's own record holds, once, and hands the hub that account with the signature of the
record; the number in the record, which the person writes themselves, plays no part.

Red on the old state: the kind was refused, and the hub took the number of the record for the person's account."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_runner.github.client import GitHubOptions
from agent_runner.model import gateways
from agent_runner.requests.service import service_for
from agent_runner.sync.http import HubTransportError

from ..central.kit import DEVICE, central
from ..credentials.kit import ALICE, WALL, Env, github_body, kit_env, make_record, seal_request
from ..reconcile.rig import HUB_URL
from ..requests.test_agents import agent_world
from ..settle import settle

Json = dict[str, Any]
KIND = "credential.check"
ACCOUNT = 4711
"""The account GitHub names; the record names another one."""


class GitHub:
    """api.github.com: every call in order, answered with `answer`."""

    def __init__(self, answer: httpx.Response | Exception | None = None) -> None:
        self.calls: list[tuple[str, str]] = []
        self.answer = httpx.Response(200, json={"id": ACCOUNT, "login": "octo-user"}) if answer is None else answer

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.method, request.url.path))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def run(
    dsn: str,
    github: GitHub,
    asked: list[Any],
    *,
    record: Json | None = None,
    envelope: Json | None = None,
    hub: Callable[[], tuple[int, Json]] = lambda: (200, {}),
    desired: Callable[[Env], Json | None] = lambda env: central(env, DEVICE),
    **request: Any,
) -> Json:
    """Process one check on a central executor; its one answer. `asked` collects what the hub was told."""
    found: list[Json] = []

    async def main() -> None:
        async with kit_env(dsn, agent_world(), github_url="https://github.mock") as env:
            sessions = SimpleNamespace(env=SimpleNamespace(desired=desired(env)))
            patch.setattr(gateways, "running_service", lambda _context: sessions)
            env.context.config.hub_url = HUB_URL
            env.context.github_options = GitHubOptions(wall=lambda: WALL, transport=httpx.MockTransport(github))
            await env.add_ck()
            if record != {}:
                sealed = make_record(record or github_body()) if envelope is None else envelope
                env.hub.records[(ALICE, "github")] = sealed
            env.hub.judge = hub
            service = service_for(env.context)
            assert service is not None
            service.sync.wall = lambda: WALL
            ask = env.hub.asked

            def asks(kind: str, request_id: str, sent: Any) -> Any:
                asked.append((kind, sent))
                return ask(kind, request_id, sent)

            patch.setattr(env.hub, "asked", asks)
            request_id = env.hub.add_request(seal_request(KIND, {"kind": "github"}, **request))
            await service.process(request_id)
            await settle(lambda: [flow.task for flow in service.flows.values()], "the request flows")
            [sent] = env.hub.bodies(request_id, user=request.get("signer") or "alice")
            found.append(sent)

    with pytest.MonkeyPatch.context() as patch:
        asyncio.run(main())
    return found[0]


@pytest.mark.parametrize("request_of", [{}, {"user": "bot", "signer": "bot"}], ids=["the person", "their agent"])
def test_the_account_github_names_goes_to_the_hub(store_dsn: str, request_of: Json) -> None:
    github, asked = GitHub(), list[Any]()
    assert github_body()["user_id"] != ACCOUNT
    envelope = make_record(github_body())
    assert run(store_dsn, github, asked, envelope=envelope, **request_of) == {"step": "done", "valid": True}
    assert github.calls == [("GET", "/user")]
    assert asked == [("github-account", {"account_id": ACCOUNT, "record_sig": envelope["sig"]})]


def test_a_token_github_refuses_proves_nothing(store_dsn: str) -> None:
    github, asked = GitHub(httpx.Response(401, json={"message": "Bad credentials"})), list[Any]()
    assert run(store_dsn, github, asked) == {"step": "done", "valid": False}
    assert (github.calls, asked) == ([("GET", "/user")], [])


def test_a_device_that_is_no_central_executor_refuses(store_dsn: str) -> None:
    github, asked = GitHub(), list[Any]()
    assert run(store_dsn, github, asked, desired=central) == {"step": "failed", "code": "forbidden"}
    assert (github.calls, asked) == ([], [])


@pytest.mark.parametrize("record", [{}, {**github_body(), "source": "operator"}], ids=["no record", "the operator's"])
def test_without_the_persons_own_record_nothing_is_asked(store_dsn: str, record: Json) -> None:
    github, asked = GitHub(), list[Any]()
    assert run(store_dsn, github, asked, record=record) == {"step": "failed", "code": "credential_missing"}
    assert (github.calls, asked) == ([], [])


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (httpx.ConnectError("lost"), "upstream_unreachable"),
        (httpx.Response(200, json={"login": "octo-user"}), "upstream_unreachable"),
        (httpx.Response(200, json={"id": "4711"}), "upstream_unreachable"),
        (httpx.Response(404, json={}), "upstream_error"),
    ],
    ids=["a lost connection", "no number", "a number of no form", "not found"],
)
def test_an_answer_that_names_nobody_proves_nothing(
    store_dsn: str, answer: httpx.Response | Exception, code: str
) -> None:
    asked = list[Any]()
    assert run(store_dsn, GitHub(answer), asked) == {"step": "failed", "code": code}
    assert asked == []


def _unreachable() -> tuple[int, Json]:
    raise HubTransportError("connection")


@pytest.mark.parametrize(
    ("hub", "code"),
    [
        (lambda: (403, {"error": "forbidden"}), "upstream_error"),
        (lambda: (409, {"error": "conflict", "detail": {"reason": "credential_changed"}}), "upstream_error"),
        (_unreachable, "upstream_unreachable"),
    ],
    ids=["refused", "the record was replaced meanwhile", "unreachable"],
)
def test_an_account_the_hub_did_not_take_is_no_success(
    store_dsn: str, hub: Callable[[], tuple[int, Json]], code: str
) -> None:
    assert run(store_dsn, GitHub(), list[Any](), hub=hub) == {"step": "failed", "code": code}
