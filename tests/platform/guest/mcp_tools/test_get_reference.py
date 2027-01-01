"""The platform tool `get_reference` (03-api.md section 8.1, ADR-2944): the guest answers it alone from the installed
files of the rules, filtered with who the session is and the switches of its start; the caller's text is only a key of
the loaded index. And the refusals of `request_operation` that use the same files: the session reads an example or the
closest types and what to do next, the runner gets the plain error it always got."""

from __future__ import annotations

import contextlib
import json
import re
import socket
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_guest import harness, reference, sessions
from agent_guest import mcp as mcp_core
from agent_guest.api_routes import mcp as mcp_routes
from agent_guest.apisock import ApiClient, ApiSockError, encode
from agent_guest.control import ControlContext
from agent_guest.mcp_tools import get_reference, request_operation
from agent_guest.schema import SchemaError, SchemaSet
from agent_guest.server import ApiHttpServer
from agent_guest.state import Session
from agent_hub.http import maximum
from tests.platform import harness_text
from tests.platform.guest.conftest import SESSION_ID
from tests.platform.guest.mcp.conftest import McpClient
from tests.platform.guest.mcp_tools.conftest import FakeRunner, contract_fixtures, forwarded

Meta = Callable[..., None]
OUTPUT = "mcp/tools/get_reference.output.json"
RECURSIVE = "dfx.debug"
READER = {"name": "read_only", "operations": ["github.get_issue"], "reads": "all"}
UNAVAILABLE = {"error": "unavailable", "message": "The reference cannot be read right now. Try again later."}
HOSTILE = [
    "../RULES",
    "../../../../etc/passwd",
    "/etc/passwd",
    "github.commit/../github.push",
    "github.commit.md",
    "github.commit\n",
    "GitHub.commit",
    "%2e%2e%2fRULES",
    "\u202e",
    "x" * 128,
]


def tool_json(result: dict[str, Any]) -> Any:
    [item] = result["content"]
    assert item["type"] == "text"
    return json.loads(item["text"])


def records(context: ControlContext) -> list[dict[str, Any]]:
    found, _ = context.journal.read(0, 1000)
    return found


@pytest.fixture
def image(repo_root: Path, monkeypatch: pytest.MonkeyPatch) -> harness.Rules:
    """The rules of the checkout in the place of the installed ones."""
    monkeypatch.setattr(harness, "RULES_FILE", str(repo_root / "images" / "harness" / "RULES.md"))
    return reference.installed()


@pytest.fixture
def start(session: Session, image: harness.Rules, monkeypatch: pytest.MonkeyPatch) -> Meta:
    """`start(depth, profile, switches)`: the meta the session's start left, a main session without a profile first."""

    def write(depth: int = 0, profile: dict[str, Any] | None = None, switches: tuple[str, ...] = ()) -> None:
        meta = {"identity": {"depth": depth}, "profile": profile, "rule_switches": list(switches)}
        monkeypatch.setattr(sessions.SessionManager, "_meta", lambda self, session_id: meta)

    write()
    return write


@pytest.fixture
def many_reads(api_server: ApiHttpServer) -> None:
    mcp_routes.server_for(api_server.context).limiter = mcp_core.ReadLimiter(burst=100_000)


# ------------------------------------------------------------------------------------------------------------- answers


@pytest.mark.usefixtures("many_reads", "start")
def test_every_operation_type_is_answered_with_its_entry_and_its_parameters(
    mcp: McpClient, schemas: SchemaSet, image: harness.Rules
) -> None:
    for name, entry in image.operations.items():
        if name.startswith("task.todo_"):
            continue  # behind a switch, below
        result = mcp.tool("get_reference", {"operation": name})
        assert result["isError"] is False, name
        value = tool_json(result)
        assert schemas.errors(OUTPUT, value) == [], name
        assert (value["found"], value["name"], value["allowed"]) == (True, name, True)
        assert value["text"] == harness.selected(entry.text, harness.Audience()).strip("\n")
        assert "<!--" not in value["text"]
        if name == RECURSIVE:
            continue
        contract = mcp_core.dereference(schemas, f"ops/{name}.params.json")
        assert {row["name"]: row["required"] for row in value["parameters"]} == {
            field: field in contract.get("required", ()) for field in contract.get("properties", {})
        }
        needed = [row["required"] for row in value["parameters"]]
        assert needed == sorted(needed, reverse=True), name


ANSWER = 10_000
"""The most bytes of one answer, far below the contract's bound of a text (65 536 characters): what a session reads in
one step beside its work."""


@pytest.mark.usefixtures("many_reads")
def test_every_answer_stays_short_enough_to_be_read_at_once(mcp: McpClient, start: Meta, image: harness.Rules) -> None:
    """The text as it reaches the session, with every switch on: entries with their parameters, topics, and the list an
    unknown name is answered with."""
    start(switches=tuple(sorted(harness.RULE_SWITCHES)))
    asked = [{"operation": name} for name in image.operations] + [{"topic": name} for name in image.topics]
    for arguments in [*asked, {"operation": "zzzz"}, {"topic": "zzzz"}]:
        [item] = mcp.tool("get_reference", arguments)["content"]
        assert len(item["text"].encode()) <= ANSWER, arguments


@pytest.mark.usefixtures("start")
def test_the_parameters_say_type_and_meaning(mcp: McpClient) -> None:
    rows = tool_json(mcp.tool("get_reference", {"operation": "github.list_issues"}))["parameters"]
    found = {row["name"]: row for row in rows}
    assert found["repo"]["required"] is True
    assert found["state"]["type"] == '"open" | "closed" | "all"'
    assert found["per_page"]["type"] == "integer 1-100"
    assert found["labels"]["type"] == "array of string"
    assert all(len(row.get("description", "")) <= reference.MAX_DESCRIPTION for row in rows)


@pytest.mark.parametrize(
    ("schema", "words"),
    [
        ({"const": True}, "true"),
        ({"const": None}, "null"),
        ({"enum": list(range(30))}, " | ".join([*map(str, range(24)), "..."])),
        ({"oneOf": [{"type": "string"}, {"type": "null"}]}, "string | null"),
        ({"anyOf": [{"type": "string"}, {"type": "string", "maxLength": 3}]}, "string"),
        ({"type": ["string", "null"]}, "string | null"),
        ({"type": "integer", "minimum": 1}, "integer"),
        ({"type": "array", "items": {"type": "object"}}, "array of object"),
        ({"type": "array"}, "array"),
        ({}, "any"),
    ],
)
def test_the_type_of_a_parameter_in_words(schemas: SchemaSet, schema: dict[str, Any], words: str) -> None:
    assert reference.type_of(reference.Node.of(schemas, "ops/objects.json", schema)) == words


def test_a_property_beside_a_reference_keeps_what_the_reference_says(schemas: SchemaSet) -> None:
    """The contract of ``test.run`` names its fields once more beside the ``$ref`` that describes them, most of them
    empty and ``timeout_seconds`` with its own maximum."""
    rows = {row["name"]: row["type"] for row in reference.parameters(schemas, "test.run")}
    assert "any" not in rows.values()
    assert (rows["command"], rows["timeout_seconds"]) == ("string", "integer 1-5280")


def test_a_contract_that_refers_to_itself_has_its_parameters(schemas: SchemaSet) -> None:
    """The condition tree of ``dfx.debug`` holds itself, so it cannot be written out whole."""
    with pytest.raises(SchemaError):
        mcp_core.dereference(schemas, f"ops/{RECURSIVE}.params.json")
    rows = {row["name"]: (row["type"], row["required"]) for row in reference.parameters(schemas, RECURSIVE)}
    assert rows == {
        "table": ("string", True),
        "select": ("array of object", True),
        "limit": ("integer 1-10000", True),
        "where": ("object", False),
        "groupBy": ("array of string", False),
        "orderBy": ("array of object", False),
        "offset": ("integer 0-1000000", False),
    }


def test_a_topic_is_answered_with_its_text(
    mcp: McpClient, start: Meta, schemas: SchemaSet, image: harness.Rules
) -> None:
    value = tool_json(mcp.tool("get_reference", {"topic": "tests"}))
    text = harness.selected(image.topics["tests"].text, harness.Audience()).strip("\n")
    assert value == {"found": True, "name": "tests", "text": text}
    assert schemas.errors(OUTPUT, value) == []


@pytest.mark.parametrize("name", ["no-such-topic", *HOSTILE])
def test_an_unknown_topic_is_answered_with_the_topics(
    mcp: McpClient, start: Meta, schemas: SchemaSet, image: harness.Rules, name: str
) -> None:
    result = mcp.tool("get_reference", {"topic": name})
    value = tool_json(result)
    # a topic of one role is named to that role alone: the session here is a main session without a profile
    read = [e for e in image.topics.values() if harness.selected(e.text, harness.Audience()).strip()]
    entries = [{"name": e.name, "when": e.when} for e in read]
    assert result["isError"] is False
    assert value == {"found": False, "entries": entries}
    assert schemas.errors(OUTPUT, value) == []


@pytest.mark.parametrize(
    ("name", "first"), [("github.comit", "github.commit"), ("create_pull_request", "github.create_pull_request")]
)
def test_an_unknown_type_is_answered_with_the_closest_ones(mcp: McpClient, start: Meta, name: str, first: str) -> None:
    value = tool_json(mcp.tool("get_reference", {"operation": name}))
    assert value["found"] is False
    assert value["entries"][0]["name"] == first
    assert len(value["entries"]) <= reference.CLOSEST


@pytest.mark.parametrize("name", ["zzzz", *HOSTILE])
def test_no_text_of_the_caller_opens_a_file_or_comes_back(
    mcp: McpClient, start: Meta, schemas: SchemaSet, image: harness.Rules, name: str
) -> None:
    """The name is looked up in the index the guest loaded: no path, no file outside the reference, no echo."""
    result = mcp.tool("get_reference", {"operation": name})
    value = tool_json(result)
    assert value["found"] is False
    assert {entry["name"] for entry in value["entries"]} <= set(image.operations)
    assert schemas.errors(OUTPUT, value) == []
    text = result["content"][0]["text"]
    assert "root:" not in text
    assert "RULES" not in text
    assert "/opt/" not in text
    assert "images/" not in text


# ------------------------------------------------------------------------------------------------------ who reads what


def test_the_answer_says_whether_the_session_may_request_the_type(mcp: McpClient, start: Meta) -> None:
    start(1, READER)
    assert tool_json(mcp.tool("get_reference", {"operation": "github.get_issue"}))["allowed"] is True
    value = tool_json(mcp.tool("get_reference", {"operation": "github.commit"}))
    assert (value["found"], value["allowed"]) == (True, False)


def test_an_entry_behind_a_switch_is_known_only_while_it_is_on(mcp: McpClient, start: Meta) -> None:
    value = tool_json(mcp.tool("get_reference", {"operation": "task.todo_add"}))
    assert value["found"] is False
    assert not any(entry["name"].startswith("task.todo_") for entry in value["entries"])
    assert value["entries"]
    start(switches=("task_todos",))
    value = tool_json(mcp.tool("get_reference", {"operation": "task.todo_add"}))
    assert (value["found"], value["name"]) == (True, "task.todo_add")


def test_an_entry_is_filtered_like_the_rules(
    *, mcp: McpClient, start: Meta, image: harness.Rules, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = "\n".join(
        [
            "All.",
            "<!-- for: !op:github.commit -->",
            "No commit.",
            "<!-- for end -->",
            "<!-- for: main op:github.commit -->",
            "Main.",
            "<!-- switch: records_decide -->",
            "Record.",
            "<!-- switch end -->",
            "<!-- for end -->",
        ]
    )
    hidden = harness.Entry("own", "for a subagent", "<!-- for: subagent -->\nChild.\n<!-- for end -->\n")
    topics = {"reviews": harness.Entry("reviews", "to review", text), "own": hidden}
    rules = harness.Rules(image.text, image.version, topics, image.operations)
    monkeypatch.setattr(reference, "installed", lambda path=None: rules)

    def read(name: str) -> Any:
        return tool_json(mcp.tool("get_reference", {"topic": name}))

    assert read("reviews")["text"] == "All.\nMain."
    assert read("own") == {"found": False, "entries": [{"name": "reviews", "when": "to review"}]}
    start(switches=("records_decide",))
    assert read("reviews")["text"] == "All.\nMain.\nRecord."
    start(1, READER)
    assert read("reviews")["text"] == "All.\nNo commit."
    assert read("own")["text"] == "Child."


# --------------------------------------------------------------------------------------- refusals, journal, read limit


def test_the_contract_has_fixtures_of_the_tool(contracts_dir: Path) -> None:
    for part in ("input", "output"):
        for validity in ("valid", "invalid"):
            assert contract_fixtures(contracts_dir, f"get_reference.{part}", validity), (part, validity)


def test_exactly_one_kind_is_asked_for(mcp: McpClient, start: Meta, contracts_dir: Path) -> None:
    for arguments in ({}, {"operation": "github.commit", "topic": "tests"}):
        result = mcp.tool("get_reference", arguments)
        assert result["isError"] is True
        assert tool_json(result) == {
            "error": "params_invalid",
            "message": "Give exactly one of operation and topic.",
        }
    for stem, document in contract_fixtures(contracts_dir, "get_reference.input", "invalid"):
        result = mcp.tool("get_reference", document)
        assert tool_json(result) == {
            "error": "params_invalid",
            "message": "The arguments do not match the tool.",
        }, stem


def test_nothing_is_journaled_and_nobody_is_asked(mcp: McpClient, start: Meta, context: ControlContext) -> None:
    """The answer is text of the image: no record, so a runner or hub without the change meets nothing new."""
    before = len(records(context))
    for arguments in ({"operation": "github.commit"}, {"topic": "none"}, {}, {"operation": 1}, {"skill": "x"}):
        mcp.tool("get_reference", arguments)
    assert len(records(context)) == before


def test_the_reference_has_a_read_limit_of_its_own(
    mcp: McpClient, start: Meta, api_server: ApiHttpServer, context: ControlContext
) -> None:
    mcp_routes.server_for(api_server.context).limiter = mcp_core.ReadLimiter(burst=2, rate=0.0001)
    ask = {"topic": "tests"}
    assert [mcp.tool("get_reference", ask)["isError"] for _ in range(4)] == [False, False, True, True]
    assert tool_json(mcp.tool("get_reference", ask))["error"] == "rate_limited"
    assert records(context) == [] or all(row["kind"] != "platform.refused" for row in records(context))
    # the platform reads still have their own
    result = tool_json(mcp.tool("get_whiteboard", {"level": "task"}))
    assert result["error"] == "params_invalid"


def test_an_unreadable_reference_or_an_unknown_session_is_unavailable(
    mcp: McpClient, session: Session, image: harness.Rules, start: Meta, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(harness, "RULES_FILE", "/nonexistent/RULES.md")
        result = mcp.tool("get_reference", {"topic": "tests"})
        assert (result["isError"], tool_json(result)) == (True, UNAVAILABLE)
    assert tool_json(mcp.tool("get_reference", {"topic": "tests"}))["found"] is True
    monkeypatch.setattr(sessions.SessionManager, "_meta", lambda self, session_id: {})
    result = mcp.tool("get_reference", {"topic": "tests"})
    assert (result["isError"], tool_json(result)) == (True, UNAVAILABLE)


@pytest.mark.timing
def test_a_control_process_that_is_away_is_answered_within_the_maximum(tmp_path: Path) -> None:
    client = ApiClient(str(tmp_path / "absent.sock"))
    started = time.perf_counter()
    with pytest.raises(ApiSockError):
        client.call("reference.reader", {"session_id": SESSION_ID}, get_reference.READER_SECONDS)
    assert time.perf_counter() - started < maximum.DEFAULT_SECONDS


def test_a_control_process_that_does_not_answer_is_not_waited_for(tmp_path: Path) -> None:
    """The control process takes the request and answers only once the call has ended, or after 10 s: a call that waited
    past its `READER_SECONDS` would get that answer instead of the error."""
    path, ended = str(tmp_path / "silent.sock"), threading.Event()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as silent:
        silent.bind(path)
        silent.listen()
        silent.settimeout(10)

        def answer_late() -> None:
            with contextlib.suppress(OSError):  # the caller is gone, or never came
                connection, _ = silent.accept()
                with connection:
                    asked = connection.recv(65536)
                    ended.wait(10)
                    if asked:
                        connection.sendall(encode({"id": json.loads(asked)["id"], "ok": True, "result": {}}))

        control = threading.Thread(target=answer_late, daemon=True)
        control.start()
        try:
            with pytest.raises(ApiSockError):
                ApiClient(path).call("reference.reader", {"session_id": SESSION_ID}, get_reference.READER_SECONDS)
        finally:
            ended.set()
            control.join()


def test_a_control_process_that_comes_back_too_late_gets_no_second_limit(tmp_path: Path) -> None:
    path, now = str(tmp_path / "late.sock"), 0.0
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as late:

        def sleep(seconds: float) -> None:
            nonlocal now
            now += seconds
            late.bind(path)
            late.listen()

        client = ApiClient(path, clock=lambda: now, sleep=sleep)
        with pytest.raises(ApiSockError):
            client.call("reference.reader", {"session_id": SESSION_ID}, get_reference.READER_SECONDS)
        assert now == get_reference.READER_SECONDS
        late.setblocking(False)
        with pytest.raises(BlockingIOError):
            late.accept()


@pytest.mark.parametrize("args", [{}, {"session_id": 1}, {"session_id": SESSION_ID, "more": 1}])
def test_the_control_op_checks_its_arguments(api_client: ApiClient, start: Meta, args: dict[str, Any]) -> None:
    with pytest.raises(ApiSockError):
        api_client.call("reference.reader", args)
    found = api_client.call("reference.reader", {"session_id": SESSION_ID})
    assert found == {"depth": 0, "profile": None, "switches": []}


def test_the_switches_of_a_start_before_the_guest_kept_them_are_none(
    api_client: ApiClient, session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sessions.SessionManager, "_meta", lambda self, session_id: {"identity": {"depth": 1}})
    found = api_client.call("reference.reader", {"session_id": SESSION_ID})
    assert found == {"depth": 1, "profile": None, "switches": []}


# --------------------------------------------------------------------------------- the refusals of `request_operation`


def refused(
    mcp: McpClient, context: ControlContext, arguments: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """The error the session reads and the one the runner gets of a request the guest refuses."""
    value = tool_json(mcp.tool("request_operation", arguments))
    assert value["status"] == "rejected"
    record = forwarded(context)[-1]
    assert record["kind"] == "operation.request"
    assert record["body"]["local_check"] == "rejected"
    return value["error"], record["body"]["local_error"]


@pytest.mark.usefixtures("start")
def test_invalid_parameters_are_answered_with_the_example_and_the_next_step(
    mcp: McpClient, context: ControlContext, schemas: SchemaSet, fake_runner: Callable[..., FakeRunner]
) -> None:
    fake_runner(lambda kind, body, session_id: None)
    told, sent = refused(mcp, context, {"type": "task.set_title", "params": {}})
    plain = {"code": "params_invalid", "message": reference.PARAMS_INVALID, "pointers": ["/params/title"]}
    assert sent == plain
    assert {key: value for key, value in told.items() if key != "message"} == {
        key: value for key, value in plain.items() if key != "message"
    }
    assert told["message"] == (
        "The parameters do not match the operation type. Example: "
        '{"type": "task.set_title", "params": {"title": "Fix the README typo"}}. '
        'Correct the parameters and request it again; get_reference {"operation": "task.set_title"} explains each of'
        " them."
    )
    assert schemas.errors("ops/objects.json#/$defs/error", told) == []


@pytest.mark.usefixtures("start")
@pytest.mark.parametrize("said", ["comment_rules=summary: Write one summary sentence.", None])
def test_a_refusal_of_the_platform_keeps_its_words_and_gets_the_example(
    mcp: McpClient, fake_runner: Callable[..., FakeRunner], said: str | None
) -> None:

    def answer(kind: str, body: dict[str, Any], session_id: str) -> dict[str, Any]:
        error = {"code": "params_invalid", **({} if said is None else {"message": said})}
        result = {"operation_id": body["operation_id"], "status": "rejected", "error": error}
        return {"status": "ok", "result": result}

    fake_runner(answer)
    value = tool_json(mcp.tool("request_operation", {"type": "task.set_title", "params": {"title": "x"}}))
    kept = said or reference.PARAMS_INVALID
    assert value["error"]["message"].startswith(f'{kept} Example: {{"type": "task.set_title"')
    assert "Unless this refusal says otherwise, correct the parameters" in value["error"]["message"]
    assert 'get_reference {"operation": "task.set_title"}' in value["error"]["message"]


@pytest.mark.usefixtures("start")
@pytest.mark.parametrize("kind", ["cloudflare.pages_deploy", "cloudflare.pages_rollback"])
def test_each_entry_of_a_deployment_leads_to_the_rule_on_an_unclear_failure(mcp: McpClient, kind: str) -> None:
    entry = " ".join(tool_json(mcp.tool("get_reference", {"operation": kind}))["text"].split())
    assert "Read the topic `cloudflare` first" in entry
    text = " ".join(tool_json(mcp.tool("get_reference", {"topic": "cloudflare"}))["text"].split())
    assert "A failure of either type that says to check the project's deployments first" in text
    assert "check them before you request it again" in text


def test_no_example_cuts_what_was_said_or_passes_the_length(image: harness.Rules, schemas: SchemaSet) -> None:
    reader = reference.Reader(image, schemas)
    for said in ("x" * 900, "x" * 1000, "x" * 1024):
        for who in (reader, None):
            told = reference.params_invalid("github.commit", who, said)
            assert told.startswith(said)
            assert len(told) <= reference.MAX_MESSAGE


def test_an_entry_without_an_example_names_the_entry(image: harness.Rules, schemas: SchemaSet) -> None:
    bare = harness.Entry("task.set_title", "to set the title", "Set the title.")
    rules = harness.Rules(image.text, image.version, image.topics, {bare.name: bare})
    told = reference.params_invalid(bare.name, reference.Reader(rules, schemas))
    assert "Example" not in told
    assert 'get_reference {"operation": "task.set_title"}' in told


@pytest.mark.usefixtures("start")
def test_an_unknown_type_is_answered_with_the_closest_types(
    mcp: McpClient, context: ControlContext, schemas: SchemaSet, fake_runner: Callable[..., FakeRunner]
) -> None:
    fake_runner(lambda kind, body, session_id: None)
    told, sent = refused(mcp, context, {"type": "github.commits", "params": {}})
    assert sent == {"code": "unknown_type", "message": reference.UNKNOWN_TYPE}
    assert told["message"].startswith("The operation type is not known. The closest known types: github.commit")
    assert 'get_reference {"operation": "github.commit"}' in told["message"]
    assert schemas.errors("ops/objects.json#/$defs/error", told) == []
    told, _ = refused(mcp, context, {"type": "zz.qqqq", "params": {}})
    assert told["message"].endswith("lists every type; request one of those.")


def test_a_refusal_names_no_entry_the_session_cannot_read(
    *, mcp: McpClient, start: Meta, context: ControlContext, fake_runner: Callable[..., FakeRunner]
) -> None:
    """The to-do types are known to the contract while their entries stand behind a switch: with the switch off
    `get_reference` answers `found: false` for them, so no refusal points there."""
    fake_runner(lambda kind, body, session_id: None)
    invalid = {"type": "task.todo_add", "params": {}}
    unknown = {"type": "task.todo_ad", "params": {}}
    told, _ = refused(mcp, context, invalid)
    assert told["message"] == f"{reference.PARAMS_INVALID} Correct the parameters and request it again."
    told, _ = refused(mcp, context, unknown)
    assert "task.todo_" not in told["message"]
    start(switches=("task_todos",))
    told, _ = refused(mcp, context, invalid)
    assert 'get_reference {"operation": "task.todo_add"}' in told["message"]
    told, _ = refused(mcp, context, unknown)
    assert "The closest known types: task.todo_add" in told["message"]


def test_every_refusal_fits_the_contract(image: harness.Rules, schemas: SchemaSet) -> None:
    reader = reference.Reader(image, schemas, switches=harness.RULE_SWITCHES)
    offered = request_operation.known_types(schemas) - set(harness_text.REFUSED)
    assert set(reader.operations()) == offered
    for kind in offered:
        error = {"code": "params_invalid", "message": reference.params_invalid(kind, reader)}
        assert schemas.errors("ops/objects.json#/$defs/error", error) == [], kind
        shown = re.search(r"Example: (\{.*\})\. Correct", error["message"])
        assert shown is not None or len(json.dumps(reference.example(image.operations[kind]))) > 700, kind
        misspelt = reference.unknown_type(kind + "x", reader)
        assert kind in misspelt
        assert schemas.errors("ops/objects.json#/$defs/error", {"code": "unknown_type", "message": misspelt}) == []


@pytest.mark.usefixtures("start")
def test_without_the_files_the_refusal_still_says_what_to_do(
    *,
    mcp: McpClient,
    context: ControlContext,
    fake_runner: Callable[..., FakeRunner],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without the reference no message points into it, and the refusal itself is the same."""
    monkeypatch.setattr(harness, "RULES_FILE", "/nonexistent/RULES.md")
    fake_runner(lambda kind, body, session_id: None)
    told, _ = refused(mcp, context, {"type": "github.commit", "params": {}})
    assert (told["code"], told["message"]) == (
        "params_invalid",
        f"{reference.PARAMS_INVALID} Correct the parameters and request it again.",
    )
    told, _ = refused(mcp, context, {"type": "github.commits", "params": {}})
    assert told["message"].endswith("lists every type; request one of those.")


# ------------------------------------------------------------------------------------------------------ the answer time


@pytest.mark.timing
@pytest.mark.usefixtures("many_reads", "start")
def test_every_answer_comes_within_the_maximum(
    mcp: McpClient, image: harness.Rules, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The largest entry through the real server and the real control socket, each single call within the bound, also
    the first one of the process, which reads the files."""
    largest = max(image.operations.values(), key=lambda entry: len(entry.text)).name
    monkeypatch.setattr(reference, "_rules", {})
    started = time.perf_counter()
    result = mcp.tool("get_reference", {"operation": largest})
    first = time.perf_counter() - started
    assert tool_json(result)["found"] is True
    assert list(reference._rules) == [harness.RULES_FILE], "the first call read the files"
    taken: list[float] = []
    for _ in range(500):
        started = time.perf_counter()
        result = mcp.tool("get_reference", {"operation": largest})
        taken.append(time.perf_counter() - started)
        assert result["isError"] is False
    taken.sort()
    median, high, most = (f"{taken[place] * 1000:.2f} ms" for place in (250, 495, -1))
    figures = (
        f"{largest}: first {first * 1000:.2f} ms, then median {median}, 99th percentile {high}, most {most}"
        f" of {len(taken)} calls"
    )
    print(figures)
    assert max(first, taken[-1]) < maximum.DEFAULT_SECONDS, figures
