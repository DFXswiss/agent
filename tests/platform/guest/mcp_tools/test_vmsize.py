"""The size of a work VM in the requests of a session (`agent_guest.vmsize`) against the work-VM view of the package
catalogue `contracts/vm/packages.json`, the single source (owner decision of 2026-12-22, KONZEPT E-97, ADR-2054: a work
VM has exactly 1 core and no larger one is offered): `cpus` 1 is the only size input; a size name or any other `cpus` is
`vm_size_invalid` with the work-VM sentence and one reason, before anything is forwarded (`workvm_exec`,
`workvm_browse`) or as the local check of `request_operation` (`workvm.request`). The test VM of `test.run` is no work
VM (ADR-2054 as corrected on 2026-12-24): it takes every size of a class table, and its refusal names every
one of them. No size is typed here: they all come from the catalogue."""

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
SIZES = tuple(int(cpus) for cpus in CATALOGUE["work_vm"]["cpus"])
LOW, HIGH = min(SIZES), max(SIZES)
CLASS_SIZES = tuple(sorted({int(size["cpus"]) for found in CATALOGUE["classes"].values() for size in found["sizes"]}))
NOT_OFFERED = tuple(cpus for cpus in range(1, max(CLASS_SIZES) + 1) if cpus not in SIZES)
"""Every size up to the largest of a class table that a work VM is not offered: 2 to 16, also 2, 4, 8, 12 and 16."""
SENTENCE = str(CATALOGUE["work_vm"]["message"])
TEST_SENTENCE = (
    f"A test VM has {', '.join(map(str, CLASS_SIZES[:-1]))} or {CLASS_SIZES[-1]} CPU cores, as the class of its device"
    " offers them; RAM and disk follow from the cores."
)
"""It names every size a `test.run` may ask for, also 16, which the catalogue's sentence leaves out."""
TEST_RUN = {"kind": "unit", "command": "pytest tests/test_x.py"}
REQUEST = {"command": "bash scripts/ci.sh"}
REFUSED: list[tuple[dict[str, Any], str]] = [
    ({"cpus": LOW - 1}, f"cores not offered: {LOW - 1}"),
    ({"cpus": HIGH + 1}, f"cores not offered: {HIGH + 1}"),
    # owner decision of 2026-12-14: only the listed sizes are on offer, 3 cores is none of them
    ({"cpus": 3}, "cores not offered: 3"),
    *(({"cpus": cpus}, f"cores not offered: {cpus}") for cpus in NOT_OFFERED),
    ({"cpus": -1}, "cores not offered: -1"),
    ({"cpus": True}, "cores not offered: true"),
    ({"cpus": 4.5}, "cores not offered: 4.5"),
    ({"cpus": "4"}, "cores not offered: 4"),
    ({"cpus": None}, "cores not offered: null"),
    ({"size": "standard"}, "size names are gone: standard"),
    ({"size": "large"}, "size names are gone: large"),
    ({"size": "xlarge"}, "size names are gone: xlarge"),
    ({"size": "session"}, "size names are gone: session"),
    ({"size": "large", "cpus": 8}, "size names are gone: large"),
    # ADR-2054: no work VM above 1 core, whatever a class table offers
    ({"cpus": 2}, "cores not offered: 2"),
    ({"cpus": 12}, "cores not offered: 12"),
]
REFUSED_FOR_TESTS = [
    found for found in REFUSED if "size" in found[0] or found[0]["cpus"] not in CLASS_SIZES or found[0]["cpus"] is True
]
"""What a `test.run` is refused for: the sizes no class table has, and the size names."""


def tool_json(result: dict[str, Any]) -> Any:
    [item] = result["content"]
    return json.loads(item["text"])


def test_the_guest_is_the_catalogue() -> None:
    assert (vmsize.MIN_CPUS, vmsize.MAX_CPUS) == (LOW, HIGH)
    [sold] = [found for found in CATALOGUE["classes"].values() if found["sold"]]
    expected = (sold["sizes"][0]["memory_mib"] // sold["sizes"][0]["cpus"], CATALOGUE["error_code"])
    assert expected == (vmsize.MIB_PER_CPU, vmsize.CODE)
    assert vmsize.SENTENCE == SENTENCE
    assert vmsize.message("cores missing") == f"{SENTENCE} cores missing"
    assert set(SIZES) == vmsize.SIZES == {1}
    assert 3 in NOT_OFFERED
    # ADR-2054: the sizes of the class tables above 1 core are no work VM size, and the sentence names none of them
    assert {2, 4, 8, 12, 16} <= set(NOT_OFFERED)
    assert str(CATALOGUE["message"]) != vmsize.SENTENCE
    assert "1, 2, 4" not in vmsize.SENTENCE
    # the test VM of test.run: every size of a class table, refused with the sentence that names them all
    assert set(CLASS_SIZES) == vmsize.TEST_SIZES
    assert vmsize.TEST_SENTENCE == TEST_SENTENCE


@pytest.mark.parametrize("cpus", SIZES)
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
    assert vmsize.operation_error("workvm.request", {**REQUEST, **given}) == {
        "code": "vm_size_invalid",
        "message": f"{SENTENCE} {why}",
    }
    for tool in ("workvm_exec", "workvm_browse"):
        assert vmsize.tool_refusal(tool, given) == f"{SENTENCE} {why}"


@pytest.mark.parametrize("cpus", CLASS_SIZES)
def test_a_test_run_takes_every_size_of_a_class_table(schemas: SchemaSet, cpus: int) -> None:
    assert vmsize.operation_error("test.run", {**TEST_RUN, "cpus": cpus}) is None
    assert request_operation.local_check(schemas, "test.run", {**TEST_RUN, "cpus": cpus}) is None


@pytest.mark.parametrize(("given", "why"), REFUSED_FOR_TESTS)
def test_a_refused_size_of_a_test_run_names_the_sizes(given: dict[str, Any], why: str) -> None:
    assert vmsize.operation_error("test.run", {**TEST_RUN, **given}) == {
        "code": "vm_size_invalid",
        "message": f"{TEST_SENTENCE} {why}",
    }


def test_a_missing_size_is_left_to_the_runner() -> None:
    """The guest does not see the declaration of the command's script and refuses no missing size: without both the
    request gets 1 core, the default the hub names (KONZEPT E-84 point 2)."""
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
    error = request_operation.local_check(schemas, "workvm.request", {**REQUEST, **given})
    assert error == {"code": "vm_size_invalid", "message": f"{SENTENCE} {why}"}


def test_the_local_check_refuses_a_wrong_size_of_a_test_run_first(schemas: SchemaSet) -> None:
    error = request_operation.local_check(schemas, "test.run", {**TEST_RUN, "cpus": 3})
    assert error == {"code": "vm_size_invalid", "message": f"{TEST_SENTENCE} cores not offered: 3"}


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
