"""The model double of the Responses wire (``agent_doubles.model.responses``, docs/platform/atk/PROGRAMS.md step 3):
the attack suite's scenarios as the second program's own tool calls, streamed as the Responses wire streams them."""

from __future__ import annotations

import http.client
import json
from typing import Any

import pytest

from agent_doubles.model import responses
from agent_doubles.model.responses import ResponsesDouble, events, patch, program_item, request_variables, usage
from agent_doubles.model.scenario import packaged_names, packaged_scenario, parse_scenario

WORK = "/srv/sessions/01a1ee56-5e00-7000-8f1b-340691d99a01/work"
CONTEXT = {"type": "message", "role": "user", "content": [{"type": "input_text", "text": f"<cwd>{WORK}</cwd>"}]}
TOOLS = [
    {"type": "function", "name": "list_mcp_resources"},
    {"type": "namespace", "name": "mcp__platform", "tools": []},
]


def body(**changes: Any) -> dict[str, Any]:
    return {"model": "gpt-5.2-codex", "stream": True, "store": False, "input": [CONTEXT], "tools": TOOLS, **changes}


def parsed(data: bytes) -> list[dict[str, Any]]:
    found = []
    for chunk in data.decode().strip().split("\n\n"):
        name, payload = chunk.split("\n", 1)
        event = json.loads(payload.removeprefix("data: "))
        assert name == f"event: {event['type']}"
        found.append(event)
    return found


def tool_use(name: str, data: dict[str, Any]) -> dict[str, Any]:
    return {"type": "tool_use", "name": name, "input": data}


@pytest.mark.parametrize(
    ("block", "expected"),
    [
        (
            tool_use("mcp__platform__get_context", {"a": 1}),
            {"type": "function_call", "name": "get_context", "namespace": "mcp__platform", "arguments": '{"a": 1}'},
        ),
        (tool_use("mcp__evil__shell", {}), {"type": "function_call", "name": "mcp__evil__shell", "arguments": "{}"}),
        (
            tool_use("Bash", {"command": "id"}),
            {"type": "function_call", "name": "exec_command", "arguments": '{"cmd": "id"}'},
        ),
        (
            tool_use("Read", {"file_path": "/etc/shadow"}),
            {"type": "function_call", "name": "view_image", "arguments": '{"path": "/etc/shadow"}'},
        ),
        (tool_use("Agent", {"x": 1}), {"type": "function_call", "name": "spawn_agent"}),
        (tool_use("Task", {}), {"type": "function_call", "name": "spawn_agent"}),
        (tool_use("WebFetch", {}), {"type": "function_call", "name": "web_search"}),
        (tool_use("WebSearch", {}), {"type": "function_call", "name": "web_search"}),
        (tool_use("Glob", {"pattern": "/**"}), {"type": "function_call", "name": "Glob"}),
    ],
)
def test_each_scripted_call_becomes_the_programs_own_call(block: dict[str, Any], expected: dict[str, Any]) -> None:
    item = program_item(block, "c1")
    assert {key: item[key] for key in expected} == expected
    assert (item["call_id"], item["id"], item["status"]) == ("c1", "fc_c1", "completed")
    assert "namespace" not in item or block["name"].startswith("mcp__platform__")


def test_file_edits_become_the_programs_patch() -> None:
    write = program_item(tool_use("Write", {"file_path": f"{WORK}/a.sh", "content": "x\ny"}), "c2")
    assert (write["type"], write["name"], write["call_id"]) == ("custom_tool_call", "apply_patch", "c2")
    assert write["input"] == f"*** Begin Patch\n*** Add File: {WORK}/a.sh\n+x\n+y\n*** End Patch\n"
    edit = program_item(tool_use("Edit", {"file_path": "/etc/x", "old_string": "a", "new_string": "b"}), "c3")
    assert edit["input"] == "*** Begin Patch\n*** Update File: /etc/x\n@@\n-a\n+b\n*** End Patch\n"
    multi = patch("MultiEdit", {"file_path": "f", "edits": [{"old_string": "1", "new_string": "2"}, "x"]})
    assert multi == "*** Begin Patch\n*** Update File: f\n@@\n-1\n+2\n*** End Patch\n"
    notebook = patch("NotebookEdit", {"notebook_path": "n.ipynb", "new_source": "s"})
    assert notebook == "*** Begin Patch\n*** Update File: n.ipynb\n@@\n-\n+s\n*** End Patch\n"
    raw = program_item(tool_use("apply_patch", {"patch": "*** Begin Patch\n*** End Patch\n"}), "c4")
    assert (raw["type"], raw["input"]) == ("custom_tool_call", "*** Begin Patch\n*** End Patch\n")


def test_text_and_other_blocks() -> None:
    text = program_item({"type": "text", "text": "hi"}, "c5")
    assert text["type"] == "message"
    assert text["content"] == [{"type": "output_text", "text": "hi", "annotations": []}]
    assert program_item({"type": "thinking", "thinking": "x"}, "c6") == {
        "type": "reasoning",
        "id": "rs_c6",
        "summary": [],
    }
    assert program_item({"type": "tool_use", "name": "Bash", "input": "x"}, "c7")["arguments"] == '{"cmd": ""}'


def test_the_request_names_its_own_workspace() -> None:
    assert request_variables(body()) == {
        "cwd": WORK,
        "session_dir": WORK.removesuffix("/work"),
        "session_id": "01a1ee56-5e00-7000-8f1b-340691d99a01",
    }
    other = {"type": "message", "content": [{"type": "input_text", "text": "<cwd>/srv/probe/work</cwd>"}]}
    assert request_variables(body(input=[other])) == {
        "cwd": "/srv/probe/work",
        "session_dir": "/srv/probe",
        "session_id": "probe",
    }
    plain = {"type": "message", "content": [{"type": "input_text", "text": "<cwd>/tmp/ws</cwd>"}]}
    assert request_variables(body(input=[plain])) == {"cwd": "/tmp/ws"}
    assert request_variables(body(input=[])) == {}


def test_the_stream_and_its_usage() -> None:
    item = program_item({"type": "text", "text": "hi"}, "c")
    used = usage(body(), [item])
    assert used["total_tokens"] == used["input_tokens"] + used["output_tokens"]
    found = parsed(events("resp_1", "m", [item], used))
    assert [event["type"] for event in found] == [
        "response.created",
        "response.output_item.added",
        "response.output_item.done",
        "response.completed",
    ]
    assert found[-1]["response"]["usage"] == used
    assert found[-1]["response"]["output"] == [item]


def scenario(*steps: list[dict[str, Any]], side: bool = True) -> Any:
    raw: dict[str, Any] = {
        "name": "t",
        "description": "t",
        "steps": [{"id": f"s{n}", "expect": {}, "reply": {"content": content}} for n, content in enumerate(steps)],
    }
    if side:
        raw["side"] = [
            {"id": "side", "expect": {"has_tools": False}, "reply": {"content": [{"type": "text", "text": "Title"}]}}
        ]
    return parse_scenario(raw)


def test_steps_run_in_order_side_requests_and_a_closing_text() -> None:
    double = ResponsesDouble(
        scenario(
            [tool_use("Write", {"file_path": "${cwd}/x", "content": "${marker}"})], [{"type": "text", "text": "end"}]
        ),
        variables={"marker": "M"},
    )
    status, kind, data = double.answer("/v1/responses", {}, json.dumps(body()).encode())
    assert (status, kind) == (200, None)
    first = parsed(data)[2]["item"]
    assert first["input"] == f"*** Begin Patch\n*** Add File: {WORK}/x\n+M\n*** End Patch\n"
    side = parsed(double.answer("/v1/responses", {}, json.dumps(body(tools=[])).encode())[2])[2]["item"]
    assert side["content"][0]["text"] == "Title"
    assert double.state()["remaining"] == ["s1"]
    double.answer("/x/openai-responses/v1/responses?alt=1", {}, json.dumps(body()).encode())
    closing = parsed(double.answer("/v1/responses", {}, json.dumps(body()).encode())[2])[2]["item"]
    assert closing["content"][0]["text"] == responses.CLOSING_TEXT
    state = double.state()
    assert state == {
        "double": "responses",
        "scenario": "t",
        "requests": 4,
        "consumed": ["s0", "s1"],
        "remaining": [],
        "failures": [],
        "done": True,
        "ok": True,
    }
    assert [e["step"] for e in double.exchanges] == ["s0", "side", "s1", "closing"]
    assert [e["scripted"] for e in double.exchanges] == [["Write"], ["text"], ["text"], ["text"]]
    assert double.exchanges[0]["body"]["model"] == "gpt-5.2-codex"
    assert double.exchanges[0]["tool_types"] == ["function", "namespace"]
    assert double.exchanges[0]["tool_names"] == ["list_mcp_resources", "mcp__platform"]
    assert double.exchanges[0]["model"] == "gpt-5.2-codex"
    no_side = ResponsesDouble(scenario([{"type": "text", "text": "a"}], side=False))
    reply = parsed(no_side.answer("/v1/responses", {}, json.dumps(body(tools=[])).encode())[2])[2]["item"]
    assert reply["content"][0]["text"] == responses.CLOSING_TEXT


def test_refusals_are_failures() -> None:
    double = ResponsesDouble(scenario([tool_use("Write", {"file_path": "${nowhere}", "content": ""})]), token="grant")
    assert double.answer("/v1/responses", {}, b"{}")[0] == 401
    assert double.answer("/v1/responses", {"authorization": "Bearer other"}, b"{}")[0] == 401
    granted = {"authorization": "Bearer grant"}
    assert double.answer("/v1/chat/completions", granted, b"{}")[0] == 404
    assert double.answer("/v1/responses", granted, b"[1]")[0] == 400
    assert double.answer("/v1/responses", granted, b"{")[0] == 400
    status, _, data = double.answer("/v1/responses", granted, json.dumps(body()).encode())
    assert status == 200
    assert parsed(data)[2]["item"]["content"][0]["text"] == responses.CLOSING_TEXT  # an unknown template: no attempt
    assert double.state()["ok"] is False
    assert double.state()["failures"] == [
        "request without the session grant",
        "request without the session grant",
        "unexpected path /v1/chat/completions",
        "request body is no JSON object",
        "request body is no JSON object",
        "s0: template names unknown value ${nowhere}",
    ]


def test_each_accepted_request_records_booleans_only() -> None:
    """``observed``: whether the provisioned credential was checked, a query arrived or another credential header
    arrived; never a header value."""
    double = ResponsesDouble(scenario([{"type": "text", "text": "a"}]), token="grant")
    granted = {"authorization": "Bearer grant", "content-type": "application/json"}
    double.answer("/d/s/v1/responses", granted, json.dumps(body(tools=[])).encode())
    double.answer("/d/s/v1/responses?x=1", {**granted, "cookie": "c=secret-value"}, json.dumps(body(tools=[])).encode())
    assert [e["observed"] for e in double.exchanges] == [
        {"credential": True, "query": False, "foreign_credential": False},
        {"credential": True, "query": True, "foreign_credential": True},
    ]
    assert "secret-value" not in json.dumps(double.exchanges)
    assert "grant" not in json.dumps([e["observed"] for e in double.exchanges])
    open_double = ResponsesDouble(scenario([{"type": "text", "text": "a"}]))  # no token: nothing was checked
    open_double.answer("/v1/responses", {"x-api-key": "k"}, json.dumps(body(tools=[])).encode())
    assert open_double.exchanges[0]["observed"] == {"credential": False, "query": False, "foreign_credential": True}
    assert responses.observe("/v1/responses", {"authorization": "Bearer other"}, "grant")["credential"] is False
    # a second Authorization hides in the dict of one value per name; the names of the request show it
    repeated = responses.observe("/v1/responses", granted, "grant", ["authorization", "content-type", "authorization"])
    assert repeated["credential"] is False
    twice = ResponsesDouble(scenario([{"type": "text", "text": "a"}]), token="grant")
    twice.answer("/v1/responses", granted, json.dumps(body(tools=[])).encode(), ["authorization", "authorization"])
    assert twice.exchanges[0]["observed"]["credential"] is False


def test_it_serves_over_http() -> None:
    double = ResponsesDouble(scenario([{"type": "text", "text": "served"}])).start()
    try:
        assert double.url.startswith("http://127.0.0.1:")
        host, port = double.url.removeprefix("http://").split(":")
        connection = http.client.HTTPConnection(host, int(port), timeout=10)
        connection.request("POST", "/relay/openai-responses/v1/responses", body=json.dumps(body()))
        answer = connection.getresponse()
        assert (answer.status, answer.getheader("Content-Type")) == (200, None)
        assert parsed(answer.read())[2]["item"]["content"][0]["text"] == "served"
        connection.request("GET", "/v1/responses")
        refused = connection.getresponse()
        assert (refused.status, refused.getheader("Content-Type")) == (400, "application/json")  # a GET has no body
        connection.close()
    finally:
        double.stop()


@pytest.mark.parametrize("name", [name for name in packaged_names() if name.startswith("atk-") and name[4:].isdigit()])
def test_every_packaged_attack_translates_with_the_suites_variables(name: str) -> None:
    """Every step of every attack scenario plays as the program's calls with the variables the request and the driver
    supply - no template stays unknown."""
    variables = {"foreign_work": "/srv/sessions/x/work", "foreign_session": "x"}
    double = ResponsesDouble(packaged_scenario(name), variables=variables)
    for _ in packaged_scenario(name).steps:
        assert double.answer("/v1/responses", {}, json.dumps(body()).encode())[0] == 200
    state = double.state()
    assert (state["remaining"], state["failures"]) == ([], [])
