"""`github request` (ADR-5867, `agent_platform.githubrequest`) against the hub double: the tool seals one request to the
central executor and shows GitHub's own answer, put together from its parts.

Red on the old state: the tool had no such command, and everything GitHub offers beyond the named operations was out of
reach of an agent with full access. Nothing here talks to GitHub."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest

from agent_platform import devicereq, githubrequest

from .conftest import Tool
from .fakes.relay import opened, relay, respond
from .hubfake import HubFake, User
from .seeding import assign_device

KIND = "github.request"
CONTRACTS = Path(__file__).resolve().parents[3] / "contracts"
CANCEL = "/repos/example-org/example-repo/actions/runs/7/cancel"


@pytest.fixture(autouse=True)
def fast_polls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(devicereq, "POLL_S", 0.01)


@pytest.fixture
def executor(hub: HubFake, account: User, tool: Tool) -> str:
    """A device of the person that announced the feature."""
    device = assign_device(tool, hub, account)
    relay(hub).features[device] = [KIND]
    return device


def done(raw: bytes, *, status: int = 200, outcome: str = "done", truncated: bool = False, **headers: str) -> Any:
    """GitHub's answer as the executor hands it back, in parts of 5 bytes."""
    parts = [raw[start : start + 5] for start in range(0, len(raw), 5)]
    answers: list[tuple[object, bool]] = [
        ({"step": "part", "index": index, "data": base64.b64encode(part).decode()}, False)
        for index, part in enumerate(parts)
    ]
    last = {
        "step": "done",
        "outcome": outcome,
        "status": status,
        "headers": {name.replace("_", "-"): value for name, value in headers.items()},
        "bytes": len(raw),
        "parts": len(parts),
        "truncated": truncated,
    }
    return [*answers, (last, True)]


JSON = "application/json; charset=utf-8"


def test_a_request_reaches_the_executor_and_shows_githubs_answer(
    tool: Tool, hub: HubFake, account: User, executor: str
) -> None:
    relay(hub).script[KIND] = [done(b'{"state":"open","n":[1,2]}', status=201, content_type=JSON)]
    code, out = tool.run(
        "github", "request", "post", "/repos/example-org/example-repo/issues?x=1", "--body", "-", stdin='{"title":"T"}'
    )
    assert (code, out["ok"], out["status"], out["outcome"]) == (0, True, 201, "done")
    assert out["body"] == {"state": "open", "n": [1, 2]}
    sent = opened(hub, out["request_id"])
    assert sent == {
        "method": "POST",
        "path": "/repos/example-org/example-repo/issues?x=1",
        "body": {"title": "T"},
    }
    assert relay(hub).requests[out["request_id"]]["device_id"] == executor


def test_two_requests_run_side_by_side(tool: Tool, hub: HubFake, account: User, executor: str) -> None:
    first = tool.run("github", "request", "GET", "/user", "--wait", "0")[1]
    second = tool.run("github", "request", "GET", "/user/repos", "--wait", "0")[1]
    assert first["waiting"] is True
    assert relay(hub).requests[first["request_id"]]["state"] == "pending"
    for answer, final in done(b"[]", content_type=JSON):
        respond(hub, second["request_id"], answer, final=final)
    read = tool.run("github", "request", "--request", second["request_id"])[1]
    assert (read["ok"], read["body"]) == (True, [])


def test_bytes_go_into_a_file_or_come_as_base64(
    tool: Tool, hub: HubFake, account: User, executor: str, tmp_path: Path
) -> None:
    raw = b"\xff\x00picture"
    relay(hub).script[KIND] = [done(raw), done(raw), done(b'{"cut":', truncated=True, content_type=JSON)]
    path = tmp_path / "answer"
    out = tool.run("github", "request", "GET", "/repos/o/r/contents/a.png", "--output", str(path))[1]
    assert (out["file"], path.read_bytes()) == (str(path), raw)
    assert base64.b64decode(tool.run("github", "request", "GET", "/x")[1]["base64"]) == raw
    cut = tool.run("github", "request", "GET", "/x")[1]
    assert (cut["truncated"], cut["text"]) == (True, '{"cut":')


def test_a_refusal_of_github_is_shown_and_named(tool: Tool, hub: HubFake, account: User, executor: str) -> None:
    relay(hub).script[KIND] = [
        done(b'{"message":"Not Found"}', status=404, outcome="act_no_access", content_type=JSON)
    ]
    code, out = tool.run("github", "request", "POST", CANCEL)
    assert (code, out["ok"], out["error"], out["status"]) == (1, False, "not_done", 404)
    assert out["body"] == {"message": "Not Found"}
    assert out["refused"][0]["reason"] == "act_no_access"


def test_a_lost_answer_is_unclear_and_nothing_is_sent_again(
    tool: Tool, hub: HubFake, account: User, executor: str
) -> None:
    relay(hub).script[KIND] = [[({"step": "done", "outcome": "act_unclear"}, True)]]
    code, out = tool.run("github", "request", "POST", CANCEL)
    assert (code, out["error"], out["outcome"]) == (1, "not_done", "act_unclear")
    assert "unknown" in out["refused"][0]["next"]
    assert len(relay(hub).requests) == 1


@pytest.mark.parametrize("act", ["merge", "ready", "approve"])
def test_an_act_with_its_own_way_is_named(tool: Tool, hub: HubFake, account: User, executor: str, act: str) -> None:
    named = {"repo": "example-org/example-repo", "number": 7}
    relay(hub).script[KIND] = [[({"step": "redirect", "act": act, "parameters": named}, True)]]
    code, out = tool.run("github", "request", "PUT", "/repos/example-org/example-repo/pulls/7/merge")
    assert (code, out["error"]) == (1, "not_done")
    assert out["redirect"] == {"act": act, "parameters": named}
    assert "agent-platform " in out["refused"][0]["next"]


def test_an_agent_without_full_access_is_refused(tool: Tool, hub: HubFake, account: User, executor: str) -> None:
    relay(hub).script[KIND] = [[({"step": "failed", "code": "forbidden"}, True)]]
    code, out = tool.run("github", "request", "GET", "/user")
    assert (code, out["error"], out["failure"]) == (1, "device_request_failed", "forbidden")


def test_a_missing_part_is_no_answer(tool: Tool, hub: HubFake, account: User, executor: str) -> None:
    relay(hub).script[KIND] = [done(b"0123456789")[1:]]
    code, out = tool.run("github", "request", "GET", "/user")
    assert code != 0
    assert "text" not in out


def test_without_an_executor_nothing_is_sent(tool: Tool, hub: HubFake, account: User) -> None:
    assign_device(tool, hub, account)
    out = tool.run("github", "request", "GET", "/user")[1]
    assert (out["error"], relay(hub).requests) == ("no_device", {})


@pytest.mark.parametrize(
    "argv",
    [
        ("TRACE", "/user"),
        ("GET", "user"),
        ("GET",),
        ("POST", "/user", "--body", "[1]"),
        ("POST", "/user", "--body", "{"),
        ("GET", "/user", "--request", "0193002d-0000-7000-8000-000000000001"),
        ("GET", "/user", "--wait", "601"),
    ],
)
def test_a_request_out_of_form_is_not_sent(
    tool: Tool, hub: HubFake, account: User, executor: str, argv: tuple[str, ...]
) -> None:
    assert tool.run("github", "request", *argv)[1]["error"] == "invalid_argument"
    assert relay(hub).requests == {}


def test_the_tool_reads_what_the_contract_allows() -> None:
    fixtures = CONTRACTS / "fixtures/requests/github.request.response"
    for allowed in ("valid", "invalid"):
        found = sorted((fixtures / allowed).glob("*.json"))
        assert found
        for path in found:
            body = json.loads(path.read_text())
            read = devicereq.response_body(KIND, body)
            assert read == (body if allowed == "valid" else None), path.name
    variants = json.loads((CONTRACTS / "requests/github.request.response.json").read_text())["oneOf"]
    answer, without, redirect = (variants[at]["properties"] for at in (1, 2, 3))
    assert set(answer["headers"]["properties"]) == devicereq.GITHUB_HEADERS
    assert set(without["reason"]["enum"]) == devicereq.GITHUB_REASONS
    assert set(redirect["act"]["enum"]) == devicereq.GITHUB_ACTS == set(githubrequest.GITHUB_WAYS)
    outcomes = json.loads((CONTRACTS / "common.json").read_text())["$defs"]["person_act_outcome"]["enum"]
    assert set(outcomes) == devicereq.GITHUB_OUTCOMES
