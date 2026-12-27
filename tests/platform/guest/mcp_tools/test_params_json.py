"""U-GST-request_operation (task #813): an object argument of free keys (`request_operation.params`,
`dfx_debug.where`) can also be given as the text of one JSON object (`params_json`, `where_json`).

On the platform model path a tool input that is an object without properties arrives empty: every
`request_operation` came as `{"params": {}}` and was refused `params_invalid`. A string field survives that path, so
the guest decodes the text before anything else and the local check, the journal and the runner see the same `params`
object as with the object form. Both forms with content, neither form and a text that is no JSON object are refused
like arguments that break the input schema: `params_invalid`, journaled `platform.refused`, nothing forwarded."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

import pytest

from agent_guest import mcp as mcp_core
from agent_guest.control import ControlContext
from agent_guest.mcp_tools import request_operation
from agent_guest.schema import SchemaSet
from agent_guest.state import Session
from tests.platform.guest.conftest import SESSION_ID
from tests.platform.guest.mcp.conftest import McpClient
from tests.platform.guest.mcp_tools.conftest import FakeRunner, forwarded

Runner = Callable[..., FakeRunner]
COMMENT = {"repo": "example-org/example-repo", "number": 12, "body": "LGTM"}
WHERE = {"kind": "leaf", "column": "amlCheck", "op": "=", "value": "Pass"}
QUERY: dict[str, Any] = {
    "table": "buy_crypto",
    "select": [{"kind": "aggregate", "column": "id", "aggregate": "count", "as": "n"}],
    "limit": 1,
}


def tool_json(result: dict[str, Any]) -> Any:
    [item] = result["content"]
    return json.loads(item["text"])


def refusals(context: ControlContext) -> list[dict[str, Any]]:
    records, _ = context.journal.read(0, 1000)
    return [record["body"] for record in records if record["kind"] == "platform.refused"]


def pending(kind: str, body: dict[str, Any], session_id: str) -> None:
    return None


@pytest.mark.parametrize(
    "arguments",
    [
        {"type": "github.comment", "params": COMMENT},
        {"type": "github.comment", "params_json": json.dumps(COMMENT)},
        # the platform path sends the empty object next to the text: the text wins
        {"type": "github.comment", "params": {}, "params_json": json.dumps(COMMENT)},
    ],
)
def test_the_object_and_its_json_text_are_the_same_request(
    *,
    mcp: McpClient,
    session: Session,
    context: ControlContext,
    schemas: SchemaSet,
    fake_runner: Runner,
    arguments: Any,
) -> None:
    def answer(kind: str, body: dict[str, Any], session_id: str) -> dict[str, Any]:
        return {"status": "ok", "result": {"operation_id": body["operation_id"], "status": "pending"}}

    fake_runner(answer)
    value = tool_json(mcp.tool("request_operation", {**arguments, "idempotency_key": "k-1"}))
    [record] = forwarded(context)
    body = record["body"]
    assert (record["kind"], record["session_id"]) == ("operation.request", SESSION_ID)
    assert (body["type"], body["params"], body["idempotency_key"], body["local_check"]) == (
        "github.comment",
        COMMENT,
        "k-1",
        "passed",
    )
    assert "params_json" not in body
    assert schemas.errors("guest/journal/operation.request.json", body) == []
    assert value["operation_id"] == body["operation_id"]


def test_the_text_is_checked_like_the_object(
    mcp: McpClient, session: Session, context: ControlContext, fake_runner: Runner
) -> None:
    fake_runner(pending)
    value = tool_json(mcp.tool("request_operation", {"type": "task.set_title", "params_json": "{}"}))
    error = {
        "code": "params_invalid",
        "message": "The parameters do not match the operation type.",
        "pointers": ["/params/title"],
    }
    told = request_operation.explained("task.set_title", error, None)
    assert value == {"operation_id": value["operation_id"], "status": "rejected", "error": told}
    [record] = forwarded(context)
    assert (record["body"]["params"], record["body"]["local_check"], record["body"]["local_error"]) == (
        {},
        "rejected",
        error,
    )


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"params_json": '{"title": '}, "params_json is not the text of one JSON object (/params_json)."),
        ({"params_json": '[{"title": "x"}]'}, "params_json is not the text of one JSON object (/params_json)."),
        ({"params_json": '"x"'}, "params_json is not the text of one JSON object (/params_json)."),
        ({"params_json": "[" * 100_000}, "params_json is not the text of one JSON object (/params_json)."),
        ({"params": {"title": "x"}, "params_json": '{"title": "y"}'}, "Give params or params_json, not both."),
        ({}, "The arguments need params (an object) or params_json (that object as JSON text)."),
    ],
)
def test_a_text_that_is_no_object_and_two_or_no_forms_are_refused(
    *,
    mcp: McpClient,
    session: Session,
    context: ControlContext,
    fake_runner: Runner,
    arguments: dict[str, Any],
    message: str,
) -> None:
    runner = fake_runner(pending)
    result = mcp.tool("request_operation", {"type": "task.set_title", **arguments})
    assert result["isError"] is True
    value = tool_json(result)
    assert value["error"] == "params_invalid"
    assert value["message"].startswith(message)
    assert "Correct the parameters and request it again" in value["message"]
    time.sleep(0.1)
    assert forwarded(context) == []
    assert runner.seen == []
    assert refusals(context) == [{"code": "params_invalid", "tool": "request_operation"}]


@pytest.mark.parametrize(
    "arguments", [{"params": "s3cret"}, {"params": ["s3cret"]}, {"params_json": "x"}, {"params": {}, "s3cret": 1}]
)
def test_arguments_the_tool_does_not_take_get_the_help_and_are_not_repeated(
    *, mcp: McpClient, session: Session, context: ControlContext, fake_runner: Runner, arguments: dict[str, Any]
) -> None:
    runner = fake_runner(pending)
    result = mcp.tool("request_operation", {"type": "task.set_title", **arguments})
    value = tool_json(result)
    assert (result["isError"], value["error"]) == (True, "params_invalid")
    assert value["message"].startswith("The arguments do not match the tool. ")
    assert "orrect the parameters and request it again" in value["message"]
    assert "s3cret" not in value["message"]
    time.sleep(0.1)
    assert forwarded(context) == []
    assert runner.seen == []
    assert refusals(context) == [{"code": "params_invalid", "tool": "request_operation"}]


DEEP = '{"a":' * 64 + "1" + "}" * 64
"""64 levels inside the text: 65 among the arguments, one more than the runner stores (`_forward.MAX_DEPTH`)."""


@pytest.mark.parametrize("tool", ["request_operation", "dfx_debug"])
@pytest.mark.parametrize(
    "text",
    [
        '{"title": "a\\u0000b"}',
        '{"title": "a\\ud800b"}',
        '{"title": "a\ud800b"}',
        '{"title": NaN}',
        '{"title": Infinity}',
        '{"title": "x", "title": "y"}',
        DEEP,
    ],
    ids=["nul", "escaped-surrogate", "lone-surrogate", "nan", "infinity", "duplicate-key", "too-deep"],
)
def test_the_text_gets_the_checks_of_the_object_form(
    *, mcp: McpClient, session: Session, context: ControlContext, fake_runner: Runner, tool: str, text: str
) -> None:
    """Strict JSON as `/mcp` parses the object form, and the runner's storable rule (KOR-09)."""
    runner = fake_runner(pending)
    name = "params_json" if tool == "request_operation" else "where_json"
    arguments = {"type": "task.set_title", name: text} if tool == "request_operation" else {**QUERY, name: text}
    result = mcp.tool(tool, arguments)
    value = tool_json(result)
    assert value["error"] == "params_invalid"
    assert value["message"].startswith(f"{name} is not the text of one JSON object (/{name}).")
    time.sleep(0.1)
    assert forwarded(context) == []
    assert runner.seen == []
    assert refusals(context) == [{"code": "params_invalid", "tool": tool}]


def test_a_text_just_within_the_depth_is_forwarded(
    mcp: McpClient, session: Session, context: ControlContext, fake_runner: Runner
) -> None:
    fake_runner(pending)
    within = '{"a":' * 63 + "1" + "}" * 63
    tool_json(mcp.tool("request_operation", {"type": "task.set_title", "params_json": within}))
    [record] = forwarded(context)
    assert record["body"]["local_check"] == "rejected"  # forwarded, and refused by the operation's own schema


@pytest.mark.parametrize(
    "arguments",
    [
        {**QUERY, "where": WHERE},
        {**QUERY, "where_json": json.dumps(WHERE)},
        {**QUERY, "where": {}, "where_json": json.dumps(WHERE)},
    ],
)
def test_dfx_debug_takes_its_where_as_text_as_well(
    mcp: McpClient, session: Session, context: ControlContext, fake_runner: Runner, arguments: dict[str, Any]
) -> None:
    fake_runner(pending)
    tool_json(mcp.tool("dfx_debug", arguments))
    [record] = forwarded(context)
    assert record["body"]["params"] == {**QUERY, "where": WHERE}
    assert record["body"]["local_check"] == "passed"


def test_dfx_debug_without_where_and_with_a_bad_where_text(
    mcp: McpClient, session: Session, context: ControlContext, fake_runner: Runner
) -> None:
    fake_runner(pending)
    tool_json(mcp.tool("dfx_debug", QUERY))
    [record] = forwarded(context)
    assert record["body"]["params"] == QUERY
    refused = mcp.tool("dfx_debug", {**QUERY, "where_json": "leaf"})
    assert tool_json(refused) == {
        "error": "params_invalid",
        "message": "where_json is not the text of one JSON object (/where_json).",
    }
    assert len(forwarded(context)) == 1


def objects_without_properties(node: Any, path: str = "") -> list[tuple[str, dict[str, Any]]]:
    """`(path, parent properties)` of every object schema without `properties` below an input schema's properties."""
    found: list[tuple[str, dict[str, Any]]] = []
    if isinstance(node, dict):
        properties = node.get("properties")
        if isinstance(properties, dict):
            for name, child in properties.items():
                if isinstance(child, dict) and child.get("type") == "object" and "properties" not in child:
                    found.append((f"{path}/{name}", properties))
                found += objects_without_properties(child, f"{path}/{name}")
        for key in ("items", "additionalProperties"):
            if isinstance(node.get(key), dict):
                found += objects_without_properties(node[key], f"{path}/{key}")
        for key in ("oneOf", "anyOf", "allOf"):
            for index, child in enumerate(node.get(key) or []):
                found += objects_without_properties(child, f"{path}/{key}/{index}")
    return found


def test_no_tool_input_has_an_object_of_free_keys_as_its_only_form(schemas: SchemaSet) -> None:
    """Every object argument without properties that `tools/list` serves has a sibling `<name>_json` string, so a
    model path that sends such an object empty can still say what it means (task #813)."""
    seen: list[str] = []
    for tool in mcp_core.load_tools().values():
        schema = mcp_core.dereference(schemas, tool.input_schema)
        for path, siblings in objects_without_properties(schema):
            name = path.rsplit("/", 1)[1]
            seen.append(f"{tool.name}{path}")
            assert siblings.get(f"{name}_json", {}).get("type") == "string", f"{tool.name}{path}"
            assert name not in schema.get("required", []), f"{tool.name}{path}"
    assert sorted(seen) == ["dfx_debug/where", "request_operation/params"]


def test_the_tool_texts_name_the_text_form() -> None:
    tools = mcp_core.load_tools()
    assert "params_json" in tools["request_operation"].description
    assert "where_json" in tools["dfx_debug"].description
    assert request_operation.object_argument({"where": {"a": 1}}, "where") == {"a": 1}
    assert request_operation.object_argument({}, "where") is None
