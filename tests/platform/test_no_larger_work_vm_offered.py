"""No surface offers a work VM above 1 core (ADR-2054, KONZEPT E-97).

The owner's decision of 2026-12-22, in the owner's words: "es sollen nur 1 core arbeits vm erlaubt sein, grössere
arbeits vm dürfen gar nicht angeboten werden". This test reads what a session, a person and a repository see of the
work VMs - every tool description and input schema of the guest, the harness rules, the guide and the help of the agent
tool, the operation contracts and every refusal sentence of a work VM size on the guest, the runner and the hub - and
fails on any that names a work VM above 1 core as something one can get. The session VM of a workgroup, the VM of a CI
check and the test VM of `test.run` are no work VMs: this rule does not touch them, which the last tests keep. The test
VM was counted in by a wrong reading of the owner's words, corrected on 2026-12-24 (#2481).
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import pytest

from agent_guest import mcp, vmsize
from agent_guest.schema import SchemaSet
from agent_hub import vm_size as hub_vm_size
from agent_hub.features import WORK_VM_ONE_CORE, WORK_VM_ONE_CORE_ALL, Switches
from agent_hub.sessions import work_cap as hub_work_cap
from agent_platform import cli
from agent_runner import vm_size as runner_vm_size
from agent_runner.workvm import resources, work_cap
from agent_runner.workvm.session_request import harness_line

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = REPO_ROOT / "contracts"
WORK = re.compile(r"work VM|workvm", re.IGNORECASE)
"""A sentence about a work VM."""
OFFER = re.compile(
    r"\b1, 2, 4, 8\b|\bcpus=(?:[2-9]|1[0-9])\b|\"cpus\": ?(?:[2-9]|1[0-9])\b|\bcpus (?:[2-9]|1[0-9])\b(?! asks)"
    r"|keeps its sizes|keep their sizes|need more cores|name more cores"
    r"|(?<![\u2013-])\b(?:2|4|8|12|16)(?: CPU)? cores\b|largest work VM",
)
"""A size above 1 core named as something to get (a refusal that quotes what was asked says `cpus N asks for N`; a
range such as the host's reserve of about 1 to 2 cores, written with a dash, is no size)."""
SPECS = ("13-work-vm.md", "03-api.md", "05-runner.md")
"""The specs that describe the work-VM requests; the CI spec (16-ci-runners.md) describes CI VMs, which keep their
cores."""
SENTENCE_END = re.compile(r"(?<=[.;])\s+")
WORK_TOOLS = ("workvm_exec", "workvm_browse")
LARGER = (2, 4, 8, 12, 16)


def offers(text: str) -> list[str]:
    """The sentences of `text` that are about a work VM and offer a size above 1 core."""
    flat = " ".join(text.split())
    return [part for part in SENTENCE_END.split(flat) if WORK.search(part) and OFFER.search(part)]


def help_texts(parser: argparse.ArgumentParser) -> list[str]:
    """Every help text of the agent tool's parser and its subcommands."""
    found = [parser.description or "", parser.epilog or ""]
    for action in parser._actions:
        found.append(action.help or "")
        if isinstance(action, argparse._SubParsersAction):
            for choice in action.choices.values():
                found.extend(help_texts(choice))
    return found


@pytest.fixture(scope="module")
def schemas() -> SchemaSet:
    return SchemaSet(CONTRACTS)


def test_no_guest_tool_offers_a_larger_work_vm(schemas: SchemaSet) -> None:
    """Every tool description, and the advertised input schema of the work VM tools, which takes `cpus` 1 only."""
    tools = mcp.load_tools()
    for name, tool in tools.items():
        assert offers(tool.description) == [], name
    for name in WORK_TOOLS:
        advertised = mcp.dereference(schemas, tools[name].input_schema)
        assert advertised["properties"]["cpus"]["enum"] == [1], name
        assert "command" in advertised["properties"] or "url" in advertised["properties"], name
        assert offers(json.dumps(advertised)) == [], name
        base = {"command": "ls"} if name == "workvm_exec" else {"url": "https://x.test"}
        assert schemas.errors(tools[name].input_schema, base) == [], name
        assert schemas.errors(tools[name].input_schema, {**base, "cpus": 1}) == [], name
        for cpus in LARGER:
            assert schemas.errors(tools[name].input_schema, {**base, "cpus": cpus}), (name, cpus)


def test_the_operation_contract_of_a_work_vm_takes_one_core_only(schemas: SchemaSet) -> None:
    rel = "ops/workvm.request.params.json"
    assert schemas.errors(rel, {"cpus": 1}) == []
    assert schemas.errors(rel, {}) == []
    for cpus in LARGER:
        assert schemas.errors(rel, {"cpus": cpus}), cpus
    common = json.loads((CONTRACTS / "common.json").read_text(encoding="utf-8"))["$defs"]
    assert common["work_vm_cpus"]["enum"] == [1]


def test_the_tool_call_takes_the_narrowed_input(schemas: SchemaSet) -> None:
    for name in WORK_TOOLS:
        arguments: dict[str, object] = {"command": "ls"} if name == "workvm_exec" else {"url": "https://x.test"}
        assert schemas.errors("mcp/tools-call.params.json", {"name": name, "arguments": arguments}) == []
        larger = {"name": name, "arguments": {**arguments, "cpus": 4}}
        assert schemas.errors("mcp/tools-call.params.json", larger), name


def test_the_harness_rules_and_the_agent_tool_offer_no_larger_work_vm() -> None:
    rules = (REPO_ROOT / "images" / "harness" / "RULES.md").read_text(encoding="utf-8")
    guide = (REPO_ROOT / "src" / "agent_platform" / "guide.md").read_text(encoding="utf-8")
    assert offers(rules) == []
    assert offers(guide) == []
    assert offers("\n".join(help_texts(cli.build_parser()))) == []


@pytest.mark.parametrize("name", SPECS)
def test_the_specs_offer_no_larger_work_vm(name: str) -> None:
    """The specs of the work-VM requests: their sentences about a work VM name 1 core only; the session VM of a
    workgroup, the CI VMs and history are named in sentences without a work VM and stay as they are."""
    text = (REPO_ROOT / "docs" / "platform" / "spec" / name).read_text(encoding="utf-8")
    assert offers(text) == [], name


def test_no_refusal_of_a_work_vm_size_offers_a_larger_one() -> None:
    """The sentences a session reads when a work VM size is refused, on the guest, the runner and the hub."""
    sentences = [
        vmsize.SENTENCE,
        vmsize.message("cores not offered: 4"),
        runner_vm_size.WORK_SENTENCE,
        runner_vm_size.work_message("cores not offered: 4"),
        work_cap.refusal(1, "cpus 4 asks for 4"),
        work_cap.drain(1, "wvm-0123abcd", 4),
        harness_line(1),
        hub_work_cap.start_refused(4, 1)["message"],
        str(resources.DeclarationError("ci.sh", 2, "cores not offered: 3", code=runner_vm_size.CODE)),
        hub_vm_size.WORK_SENTENCE,
    ]
    with pytest.raises(runner_vm_size.VmSizeInvalid) as caught:
        runner_vm_size.cpus(3, "M6")
    sentences.append(caught.value.work_message)
    with pytest.raises(resources.TooLarge) as large:
        resources.choose(None, 12, max_cpus=8)
    sentences.append(str(large.value))
    for text in sentences:
        assert offers(text) == [], text
        assert offers(f"{text} work VM") == [], text  # judged as a sentence about a work VM even where it names none
        assert runner_vm_size.SENTENCE not in text, text
    assert caught.value.message.startswith(runner_vm_size.SENTENCE)  # a session or CI VM: the class sentence


def test_the_scan_finds_an_offer() -> None:
    """The scan itself: it finds the texts the owner's decision removed, and leaves a session VM sentence alone."""
    assert offers("A VM is N packages, N one of 1, 2, 4, 8 or 12, for a work VM.")
    assert offers("A work VM keeps its sizes for tests that need more cores.")
    assert offers("A script for a work VM states agent-resources: cpus=8 in its header.")
    assert offers('{"type": "workvm.request", "params": {"cpus": 4}}')
    assert offers('{"type": "test.run", "params": {"kind": "unit", "cpus": 4}}') == []
    assert offers("The session VM of a workgroup has one of 1, 2, 4, 8 or 12 cores.") == []
    assert offers("A work VM has exactly 1 CPU core; cpus 4 asks for 4.") == []
    assert offers("A work VM waits above the host's reserve of about 1\N{EN DASH}2 cores.") == []
    assert offers("The work VM pool starts clones of 4 cores.")


# -- the rule does not touch the session VM, the CI checks and the test VM ---------------------------------------------


def test_the_session_vm_and_ci_keep_their_sizes() -> None:
    """ADR-2054 point 5: the session VM of a workgroup and the VM of a CI check are no work VMs."""
    assert hub_vm_size.SIZES == (1, 2, 4, 8, 12)
    assert hub_vm_size.check_cpus(4) == 4
    assert runner_vm_size.cpus(8, "M6") == 8
    assert runner_vm_size.cpus(16, "M5") == 16
    common = json.loads((CONTRACTS / "common.json").read_text(encoding="utf-8"))["$defs"]
    assert common["vm_cpus"]["enum"] == [1, 2, 4, 8, 12, 16]
    assert common["vm_cpus_sold"]["enum"] == [1, 2, 4, 8, 12]
    # the CI path is uncapped with both switches on: the hub admits a larger start of the kind `ci`, names no scope
    # `ci`, and the runner's cap, read from that device state, holds no CI VM
    every = Switches("local", frozenset({WORK_VM_ONE_CORE, WORK_VM_ONE_CORE_ALL}))
    assert hub_work_cap.start_cap(every, "ci") is None
    assert "ci" not in (hub_work_cap.work_cap_scopes(every) or [])
    cap = work_cap.of(
        {"work_max_cpus": hub_work_cap.work_max_cpus(every), "work_cap_scopes": hub_work_cap.work_cap_scopes(every)}
    )
    assert cap is not None
    assert not cap.holds("run")
    assert not cap.holds("ci")
    assert "1, 2, 4, 8, 12" in cli.SESSION_VM_CPUS_HELP


def test_a_test_run_takes_the_sizes_of_the_class_tables(schemas: SchemaSet) -> None:
    """#2481: the test VM of `test.run` is no work VM; without `cpus` it gets the hub's default of 1 core."""
    params = {"kind": "unit", "command": "make"}
    for given in ({}, *({"cpus": cpus} for cpus in (1, *LARGER))):
        assert schemas.errors("ops/test.run.params.json", {**params, **given}) == [], given
    for cpus in (0, 3, 17):
        assert schemas.errors("ops/test.run.params.json", {**params, "cpus": cpus}), cpus
