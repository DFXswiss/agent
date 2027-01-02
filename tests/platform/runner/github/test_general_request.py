"""U-RUN-github: `github.request` (ADR-5867) through the real request frame: the central executor sends exactly the one
request the person's agent with full access signed, once, through that person's own account, and hands GitHub's answer
back to the agent alone.

Red on the old state: no device took this kind, so what the named operations lack was out of the agent's reach.

Attacks: the person's own request, an agent whose log names no kind of access, an agent of a session, a revocation
before and after the permission, a device that is no central executor, a hub that permits nothing, a token of another
account, a lost answer."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_runner.github import general_request
from agent_runner.github.client import GitHubOptions
from agent_runner.model import gateways
from agent_runner.requests.service import service_for
from agent_runner.sync.http import HubTransportError

from ..central.kit import DEVICE, central
from ..credentials.kit import ALICE, WALL, Env, World, github_body, kit_env, make_record, pid, seal_request
from ..reconcile.rig import HUB_URL
from ..requests.test_agents import agent_world
from ..settle import settle
from .test_person_act import GitHub, user

Json = dict[str, Any]
CANCEL = "/repos/dfxswiss/services/actions/runs/7/cancel"
SEND: Json = {"state": "send", "reason": None}
FORBIDDEN = [({"step": "failed", "code": "forbidden"}, None)]
Answers = list[tuple[Json, str | None]]


def access(kind: str) -> Callable[[Any], object]:
    return lambda log: log.add("agent_access", "alice", subject=pid("bot"), access=kind)


def full_world() -> World:
    """Alice's organization, whose log says that her agent `bot` has full access."""
    return agent_world(access("full"))


def asks(method: str = "POST", path: str = CANCEL, **more: Any) -> Json:
    return {"method": method, "path": path, **more}


def run(
    dsn: str,
    github: Callable[[httpx.Request], httpx.Response],
    body: Json,
    answer: Json | Callable[[], tuple[int, Json]] = SEND,
    *,
    world: World | None = None,
    sender: str = "bot",
    record: Json | None = None,
    desired: Callable[[Env], Json | None] = lambda env: central(env, DEVICE),
    asked: list[Any] | None = None,
) -> Answers:
    """Process one request on a central executor: every answer with the plain outcome posted beside it."""
    found: Answers = []

    async def main() -> None:
        async with kit_env(dsn, world or full_world(), github_url="https://github.mock") as env:
            sessions = SimpleNamespace(env=SimpleNamespace(desired=desired(env)))
            patch.setattr(gateways, "running_service", lambda _context: sessions)
            env.context.config.hub_url = HUB_URL
            env.context.github_options = GitHubOptions(wall=lambda: WALL, transport=httpx.MockTransport(github))
            await env.add_ck()
            if record != {}:
                env.hub.records[(ALICE, "github")] = record or make_record(github_body())
            env.hub.judge = answer if callable(answer) else lambda: (200, answer)
            service = service_for(env.context)
            assert service is not None
            service.sync.wall = lambda: WALL
            posted: list[str | None] = []
            response, ask = env.hub.response, env.hub.asked

            def responds(request_id: str, sent: Any) -> Any:
                posted.append(sent.get("outcome"))
                return response(request_id, sent)

            def asking(kind: str, request_id: str, sent: Any) -> Any:
                if asked is not None:
                    asked.append(sent)
                return ask(kind, request_id, sent)

            env.hub.response = responds  # type: ignore[method-assign, assignment]
            env.hub.asked = asking  # type: ignore[method-assign, assignment]
            request_id = env.hub.add_request(seal_request(general_request.KIND, body, user=sender))
            await service.process(request_id)
            await settle(lambda: [flow.task for flow in service.flows.values()], "the request flows")
            found.extend(zip(env.hub.bodies(request_id, user=sender), posted, strict=True))

    with pytest.MonkeyPatch.context() as patch:
        asyncio.run(main())
    return found


def whole(answers: Answers) -> bytes:
    """GitHub's body from its parts, which come in order and before the last answer."""
    parts = [body for body, _outcome in answers[:-1]]
    assert [part["index"] for part in parts] == list(range(len(parts)))
    assert answers[-1][0]["parts"] == len(parts)
    return b"".join(base64.b64decode(part["data"]) for part in parts)


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", CANCEL, None),
        ("PATCH", "/repos/dfxswiss/services/pulls/7", {"base": "develop"}),
        ("PUT", "/repos/dfxswiss/services/issues/7/lock", {"lock_reason": "resolved"}),
        ("DELETE", "/repos/dfxswiss/services/git/refs/heads/old", None),
        ("DELETE", "/repos/dfxswiss/services/issues/comments/9", None),
        ("POST", "/repos/dfxswiss/services/releases", {"tag_name": "v1"}),
    ],
)
def test_what_github_offers_goes_to_github_as_asked(store_dsn: str, method: str, path: str, body: Any) -> None:
    """Every one of these had no operation of its own."""
    github, asked = GitHub(httpx.Response(201, json={"id": 9}, headers={"x-github-request-id": "A1"})), list[Any]()
    record = make_record(github_body())
    sent = asks(method, path) if body is None else asks(method, path, body=body)
    answers = run(store_dsn, github, sent, record=record, asked=asked)
    assert github.calls == [(method, path, body)]
    assert asked == [{"method": method, "path": path, "account_id": 101, "record_sig": record["sig"]}]
    last, outcome = answers[-1]
    assert (last["step"], last["status"], last["outcome"], outcome) == ("done", 201, "done", "done")
    assert last["headers"]["x-github-request-id"] == "A1"
    assert json.loads(whole(answers)) == {"id": 9}


def test_the_hub_learns_the_path_without_its_query(store_dsn: str) -> None:
    seen: list[httpx.URL] = []
    asked: list[Any] = []

    def github(request: httpx.Request) -> httpx.Response:
        seen.append(request.url)
        return httpx.Response(200, json=[])

    answers = run(store_dsn, github, asks("GET", "/search/issues?q=text%20a&page=2"), asked=asked)
    assert answers[-1][0]["status"] == 200
    assert [url.raw_path for url in seen] == [b"/search/issues?q=text%20a&page=2"]
    assert [item["path"] for item in asked] == ["/search/issues"]


@pytest.mark.parametrize(
    ("status", "outcome"),
    [
        (401, "act_not_connected"),
        (403, "act_no_access"),
        (404, "act_no_access"),
        (409, "act_stale"),
        (422, "act_refused"),
        (502, "act_unclear"),
        (302, "done"),
    ],
)
def test_githubs_own_word_is_the_answer(store_dsn: str, status: int, outcome: str) -> None:
    github = GitHub(httpx.Response(status, json={"message": "said"}, headers={"location": "https://other.example"}))
    answers = run(store_dsn, github, asks())
    assert (answers[-1][0]["status"], answers[-1][1]) == (status, outcome)
    assert json.loads(whole(answers)) == {"message": "said"}
    assert len(github.calls) == 1  # never repeated, and a redirect is not followed


def test_a_long_answer_comes_in_parts_and_ends_at_the_limit(store_dsn: str) -> None:
    raw = bytes(range(256)) * 1024  # 256 KiB: two parts
    answers = run(store_dsn, GitHub(httpx.Response(200, content=raw)), asks("GET", "/x"))
    assert (len(answers), whole(answers), answers[-1][0]["truncated"]) == (3, raw, False)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(general_request, "ANSWER_BYTES", 1000)
        cut = run(store_dsn, GitHub(httpx.Response(200, content=raw)), asks("GET", "/x"))
    assert (whole(cut), cut[-1][0]["bytes"], cut[-1][0]["truncated"]) == (raw[:1000], 1000, True)


def test_no_header_outside_the_list_reaches_the_agent(store_dsn: str) -> None:
    github = GitHub(httpx.Response(200, json={}, headers={"set-cookie": "a=b", "etag": "W/1"}))
    headers = run(store_dsn, github, asks("GET", "/user"))[-1][0]["headers"]
    assert "set-cookie" not in headers
    assert headers["etag"] == "W/1"


# --- who gains nothing ------------------------------------------------------------------------------------------------


def refused(dsn: str, **options: Any) -> None:
    github, asked = GitHub(), list[Any]()
    assert run(dsn, github, asks(), asked=asked, **options) == FORBIDDEN
    assert (github.calls, asked) == ([], [])


def test_the_persons_own_request_is_refused(store_dsn: str) -> None:
    refused(store_dsn, sender="alice")


def test_an_agent_whose_log_names_no_access_is_refused(store_dsn: str) -> None:
    """The hub's word alone is not enough: it would permit this one."""
    refused(store_dsn, world=agent_world())


def test_an_agent_of_a_session_is_refused(store_dsn: str) -> None:
    refused(store_dsn, world=agent_world(access("session")))


def test_a_device_that_is_no_central_executor_refuses(store_dsn: str) -> None:
    refused(store_dsn, desired=central)


def test_an_access_that_ends_after_the_permission_sends_nothing(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The device reads the revocation between the hub's permission and the sending."""
    original, looks = general_request._full_access, list[int]()

    async def looked(flow: Any) -> None:
        looks.append(1)
        if len(looks) > 1:
            raise general_request.Forbidden
        await original(flow)

    monkeypatch.setattr(general_request, "_full_access", looked)
    github = GitHub()
    answers = run(store_dsn, github, asks())
    assert answers == [({"step": "done", "outcome": "act_invalid"}, "act_invalid")]
    assert github.calls == []


@pytest.mark.parametrize("status", [403, 404])
def test_a_hub_that_refuses_gets_nothing_sent(store_dsn: str, status: int) -> None:
    github = GitHub()
    error = {"error": "forbidden" if status == 403 else "not_found"}
    assert run(store_dsn, github, asks(), lambda: (status, error)) == FORBIDDEN
    assert github.calls == []


def test_a_second_permission_is_none(store_dsn: str) -> None:
    github = GitHub()
    answers = run(store_dsn, github, asks(), {"state": "ended", "reason": "permitted"})
    assert answers == [({"step": "done", "outcome": "act_unclear"}, None)]
    assert github.calls == []


# --- the account ------------------------------------------------------------------------------------------------------


def test_an_unproven_account_is_named_by_github_first(store_dsn: str) -> None:
    unproven = {"state": "ended", "reason": "account_unconfirmed"}
    github, words = GitHub(user(101)), [unproven, {}, SEND]
    answers = run(store_dsn, github, asks(), lambda: (200, words.pop(0)))
    assert [call[:2] for call in github.calls] == [("GET", "/user"), ("POST", CANCEL)]
    assert answers[-1][1] == "done"


def test_a_token_of_another_account_sends_nothing(store_dsn: str) -> None:
    github = GitHub(user(4711))
    answers = run(store_dsn, github, asks(), {"state": "ended", "reason": "account_unconfirmed"})
    assert answers == [({"step": "done", "outcome": "act_not_connected"}, None)]
    assert [call[:2] for call in github.calls] == [("GET", "/user")]


def test_without_an_account_nothing_is_sent(store_dsn: str) -> None:
    github = GitHub()
    assert run(store_dsn, github, asks(), record={}) == [({"step": "done", "outcome": "act_not_connected"}, None)]
    assert github.calls == []


# --- a lost answer ----------------------------------------------------------------------------------------------------


def test_a_lost_answer_is_unclear_and_sent_once(store_dsn: str) -> None:
    github = GitHub(httpx.ReadError("lost"))
    assert run(store_dsn, github, asks()) == [({"step": "done", "outcome": "act_unclear"}, "act_unclear")]
    assert len(github.calls) == 1


def test_a_hub_that_does_not_answer_gets_nothing_sent(store_dsn: str) -> None:
    def lost() -> tuple[int, Json]:
        raise HubTransportError("lost")

    github = GitHub()
    assert run(store_dsn, github, asks(), lost) == [({"step": "failed", "code": "upstream_unreachable"}, None)]
    assert github.calls == []


# --- the form and the acts with their own way -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (asks("TRACE"), "method"),
        (asks(path="/repos/../user"), "path"),
        (asks(path="/graphql"), "graphql"),
        (asks(header="x"), "field"),
        (asks("GET", "/user", body={}), "body"),
        (asks("GET", "/user", accept="text/html"), "accept"),
        (asks("PUT", "/repos/o/r/contents/a", body={"message": "m"}), "branch_unnamed"),
    ],
)
def test_a_request_out_of_form_is_named_and_not_sent(store_dsn: str, body: Json, reason: str) -> None:
    github, asked = GitHub(), list[Any]()
    answers = run(store_dsn, github, body, asked=asked)
    assert answers == [({"step": "done", "outcome": "act_invalid", "reason": reason}, None)]
    assert (github.calls, asked) == ([], [])


@pytest.mark.parametrize(
    ("body", "act", "named"),
    [
        (
            asks("PUT", "/repos/DFXswiss/services/pulls/7/merge", body={"merge_method": "squash"}),
            "merge",
            {"repo": "dfxswiss/services", "number": 7, "method": "squash"},
        ),
        (
            asks("POST", "/repos/DFXswiss/services/merges", body={"base": "main", "head": "x"}),
            "merge",
            {"repo": "dfxswiss/services", "base": "main"},
        ),
        (
            asks("POST", "/repos/DFXswiss/services/pulls/7/reviews", body={"event": "APPROVE"}),
            "approve",
            {"repo": "dfxswiss/services", "number": 7},
        ),
        (
            asks("PATCH", "/repos/DFXswiss/services/pulls/7", body={"draft": False}),
            "ready",
            {"repo": "dfxswiss/services"},
        ),
    ],
)
def test_an_act_with_its_own_way_is_named_and_not_sent(store_dsn: str, body: Json, act: str, named: Json) -> None:
    github, asked = GitHub(), list[Any]()
    answers = run(store_dsn, github, body, asked=asked)
    assert answers == [({"step": "redirect", "act": act, "parameters": named}, None)]
    assert (github.calls, asked) == ([], [])


def test_a_redirect_says_nothing_to_anybody_else(store_dsn: str) -> None:
    """The access is judged first."""
    body = asks("PUT", "/repos/DFXswiss/services/pulls/7/merge")
    assert run(store_dsn, GitHub(), body, world=agent_world()) == FORBIDDEN


def test_the_longest_answer_fits_the_contract() -> None:
    """`contracts/requests/github.request.response.json`: at most 32 parts of at most 218456 characters."""
    assert len(base64.b64encode(bytes(general_request.PART_BYTES))) <= 218456
    assert general_request.ANSWER_BYTES <= 32 * general_request.PART_BYTES
