"""The size of a VM in the requests of a session (owner rules of 2026-12-14, `agent_guest.vmsize`) against the package
catalogue `contracts/vm/packages.json`, the single source: `cpus` within its bounds is the only size input; a size
name or `cpus` outside them is `vm_size_invalid` with its sentence and one reason, before anything is forwarded
(`workvm_exec`, `workvm_browse`) or as the local check of `request_operation` (`workvm.request`, `test.run`). No size
is typed here: they all come from the catalogue."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_guest import vmsize
from agent_guest.control import ControlContext
from agent_guest.mcp_tools import request_operation
from agent_guest.schema import SchemaSet
from agent_guest.state import Session
from tests.platform.guest.mcp.conftest import McpClient
from tests.platform.guest.mcp_tools.conftest import FakeRunner, forwarded

Runner = Callable[..., FakeRunner]

CATALOGUE: dict[str, Any] = json.loads(
    (Path(__file__).resolve().parents[4] / "contracts" / "vm" / "packages.json").read_text(encoding="utf-8")
)
LOW, HIGH = int(CATALOGUE["cores_min"]), int(CATALOGUE["cores_max"])
SENTENCE = str(CATALOGUE["message"])
TEST_RUN = {"kind": "unit", "command": "pytest tests/test_x.py"}
REQUEST = {"command": "bash scripts/ci.sh"}
REFUSED: list[tuple[dict[str, Any], str]] = [
    ({"cpus": LOW - 1}, f"cores out of range: {LOW - 1}"),
    ({"cpus": HIGH + 1}, f"cores out of range: {HIGH + 1}"),
    ({"cpus": -1}, "cores out of range: -1"),
    ({"cpus": True}, "cores out of range: true"),
    ({"cpus": 4.5}, "cores out of range: 4.5"),
    ({"cpus": "4"}, "cores out of range: 4"),
    ({"cpus": None}, "cores out of range: null"),
    ({"size": "standard"}, "size names are gone: standard"),
    ({"size": "large"}, "size names are gone: large"),
    ({"size": "xlarge"}, "size names are gone: xlarge"),
    ({"size": "session"}, "size names are gone: session"),
    ({"size": "large", "cpus": 8}, "size names are gone: large"),
]


def tool_json(result: dict[str, Any]) -> Any:
    [item] = result["content"]
    return json.loads(item["text"])


def test_the_guest_is_the_catalogue() -> None:
    assert (vmsize.MIN_CPUS, vmsize.MAX_CPUS) == (LOW, HIGH)
    expected = (CATALOGUE["memory_mib_per_core"], CATALOGUE["error_code"])
    assert expected == (vmsize.MIB_PER_CPU, vmsize.CODE)
    assert vmsize.SENTENCE == SENTENCE
    assert vmsize.message("cores missing") == f"{SENTENCE} cores missing"


@pytest.mark.parametrize("cpus", range(LOW, HIGH + 1))
def test_every_size_of_the_catalogue_is_accepted(cpus: int) -> None:
    assert vmsize.valid_cpus(cpus)
    assert vmsize.reason({"cpus": cpus}) is None
    for kind, params in (("test.run", TEST_RUN), ("workvm.request", REQUEST)):
        assert vmsize.operation_error(kind, {**params, "cpus": cpus}) is None
    for tool in ("workvm_exec", "workvm_browse"):
        assert vmsize.tool_refusal(tool, {"cpus": cpus}) is None


@pytest.mark.parametrize(("given", "why"), REFUSED)
def test_a_refused_size_names_its_reason(given: dict[str, Any], why: str) -> None:
    assert vmsize.reason(given) == why
    for kind, params in (("test.run", TEST_RUN), ("workvm.request", REQUEST)):
        assert vmsize.operation_error(kind, {**params, **given}) == {
            "code": "vm_size_invalid",
            "message": f"{SENTENCE} {why}",
        }
    for tool in ("workvm_exec", "workvm_browse"):
        assert vmsize.tool_refusal(tool, given) == f"{SENTENCE} {why}"


def test_a_missing_size_is_left_to_the_runner() -> None:
    """The guest does not see the declaration of the command's script: `cores missing` is the runner's refusal."""
    assert vmsize.operation_error("test.run", TEST_RUN) is None
    assert vmsize.tool_refusal("workvm_exec", {"command": "ls"}) is None


def test_other_operations_and_tools_are_not_checked() -> None:
    assert vmsize.operation_error("task.set_title", {"size": "large"}) is None
    assert vmsize.tool_refusal("workvm_status", {"size": "large"}) is None
    assert vmsize.tool_refusal("workvm_exec", ["not", "an", "object"]) is None


def test_a_long_value_is_cut() -> None:
    why = vmsize.reason({"size": "x" * 100})
    assert why == "size names are gone: " + "x" * 37 + "..."


@pytest.mark.parametrize(("given", "why"), REFUSED[:2] + REFUSED[7:8])
def test_the_local_check_refuses_a_wrong_size_first(schemas: SchemaSet, given: dict[str, Any], why: str) -> None:
    error = request_operation.local_check(schemas, "test.run", {**TEST_RUN, **given})
    assert error == {"code": "vm_size_invalid", "message": f"{SENTENCE} {why}"}


@pytest.mark.parametrize("cpus", [LOW, HIGH])
def test_the_local_check_passes_the_allowed_sizes(schemas: SchemaSet, cpus: int) -> None:
    assert request_operation.local_check(schemas, "test.run", {**TEST_RUN, "cpus": cpus}) is None
    assert request_operation.local_check(schemas, "workvm.request", {**REQUEST, "cpus": cpus}) is None


@pytest.mark.parametrize("tool", ["workvm_exec", "workvm_browse"])
@pytest.mark.parametrize(
    ("given", "why"),
    [REFUSED[1], ({"size": "xlarge"}, "size names are gone: xlarge")],
)
def test_a_work_vm_tool_with_a_wrong_size_is_refused_and_not_forwarded(
    *,
    mcp: McpClient,
    session: Session,
    context: ControlContext,
    fake_runner: Runner,
    tool: str,
    given: dict[str, Any],
    why: str,
) -> None:
    runner = fake_runner(lambda kind, body, session_id: None)
    arguments = {"command": "ls"} if tool == "workvm_exec" else {"url": "https://example.com/"}
    result = mcp.tool(tool, {**arguments, **given})
    assert result["isError"] is True
    assert tool_json(result) == {"error": "vm_size_invalid", "message": f"{SENTENCE} {why}"}
    time.sleep(0.1)
    assert forwarded(context) == []
    assert runner.seen == []
    records, _ = context.journal.read(0, 1000)
    refused = [record["body"] for record in records if record["kind"] == "platform.refused"]
    assert refused == [{"code": "vm_size_invalid", "tool": tool}]
