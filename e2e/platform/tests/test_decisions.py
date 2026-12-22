"""The hub's decisions of the run's devices (ADR-820, WP-00; `orchestrator.decisions`): the run writes them with the
hub's Python and `agent_hub.device.decisions.write`, never as variables of a runner."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from orchestrator import decisions
from orchestrator.config import RunConfig
from orchestrator.context import Context
from orchestrator.control import discover, dispatch
from orchestrator.node import Node
from orchestrator.services import Hub, Runner, ServiceError
from support import CORE

DEVICE = "01a29a69-f646-78c2-ad90-ae73cca4d8d5"
HOME = "/scratch/runner-1"


class DecisionNode(Node):
    """Records every `run`; answers `cat <home>/device.json` while `enrolled`, the hub's write with `write_rc`."""

    def __init__(self) -> None:
        self.name = "decisions"
        self.runs: list[tuple[list[str], dict[str, str] | None]] = []
        self.alive_names: set[str] = set()
        self.enrolled = False
        self.write_rc = 0
        self.stops: list[str] = []

    def call(self, op: str, /, **args: Any) -> Any:  # noqa: PLR0911 - one answer per device method
        if op == "run":
            argv = args["argv"]
            self.runs.append((argv, args.get("env")))
            if argv[:2] == ["cat", f"{HOME}/device.json"]:
                if not self.enrolled:
                    return {"rc": 1, "stdout": "", "stderr": "no such file"}
                return {"rc": 0, "stdout": json.dumps({"device_id": DEVICE, "kind": "platform"}), "stderr": ""}
            if argv[:2] == ["/hub/python", "-c"]:
                return {"rc": self.write_rc, "stdout": "", "stderr": "decision invalid" if self.write_rc else ""}
            return {"rc": 0, "stdout": "", "stderr": ""}
        if op == "alive":
            return args["name"] in self.alive_names
        if op == "log_tail":
            return "runner.run tasks=2 enrolled=yes"
        if op == "stop":
            self.stops.append(args["name"])
            self.alive_names.discard(args["name"])
            return -15
        if op == "spawn":
            self.alive_names.add(args["name"])
            return 1
        if op == "wait_line":
            return "runner.run enrolled=yes"
        raise AssertionError(op)

    def writes(self) -> list[tuple[dict[str, Any], str]]:
        return [(json.loads(argv[3]), argv[4]) for argv, _ in self.runs if argv[:2] == ["/hub/python", "-c"]]


@pytest.fixture
def ctx(tmp_path: Path) -> Context:
    config = RunConfig(
        topology="t1", core_src=CORE, agent_src=tmp_path, artifacts=tmp_path / "a", port_base=21000, vm_prefix="wp-t-"
    )
    node = DecisionNode()
    context = Context(config, node, node, "/agent/python", scratch=str(tmp_path), runner_scratch="/scratch")
    context.hub = Hub(node, "/hub/python", {"AGENT_HUB_DATABASE": "postgresql://writer@127.0.0.1/agent_hub"}, "h", 1)
    context.runners["runner-1"] = Runner(node, "runner-1", "/agent/python", {"AGENT_RUNNER_HOME": HOME})
    node.alive_names.add("runner-1")
    return context


def node_of(ctx: Context) -> DecisionNode:
    assert isinstance(ctx.runner_node, DecisionNode)
    return ctx.runner_node


def test_the_write_is_the_hubs_own_decisions_write() -> None:
    compile(decisions.WRITE, "decisions-write", "exec")  # a valid script for the hub's Python
    assert "from agent_hub.device import decisions" in decisions.WRITE
    assert "decisions.write(conn, field, value" in decisions.WRITE
    assert decisions.WRITE.startswith(decisions.MARK)
    assert [decisions.cpus_of(mib) for mib in (2048, 8192, 24576)] == [1, 4, 12]
    for mib in (1024, 6143, 9000, 65536):
        with pytest.raises(ValueError, match="no size"):
            decisions.cpus_of(mib)


def test_platform_defaults_are_written_with_the_hubs_environment(ctx: Context) -> None:
    decisions.platform(ctx, {"pool.session": 0, "vm_size.cpus": 4})
    argv, env = node_of(ctx).runs[-1]
    assert argv[:3] == ["/hub/python", "-c", decisions.WRITE]
    assert (json.loads(argv[3]), argv[4]) == ({"pool.session": 0, "vm_size.cpus": 4}, "")
    assert ctx.hub is not None
    assert env == ctx.hub.env
    node_of(ctx).write_rc = 1
    with pytest.raises(ServiceError, match="decisions not written: decision invalid"):
        decisions.platform(ctx, {"vm_size.cpus": 99})
    ctx.hub = None
    with pytest.raises(ServiceError, match="no hub"):
        decisions.platform(ctx, {"pool.session": 1})


def test_an_override_waits_for_the_enrollment_and_is_written_then(ctx: Context) -> None:
    node, runner = node_of(ctx), ctx.runners["runner-1"]
    assert decisions.override(ctx, runner, {"idle.session_s": 60, "idle.vm_s": None}) is True
    assert runner.decisions == {"idle.session_s": 60}
    assert node.writes() == []  # not enrolled: no device at the hub yet
    assert decisions.override(ctx, runner, {"idle.session_s": 60}) is False
    node.enrolled = True
    node.runs.clear()
    status, _answer = dispatch(discover(), ctx, "POST", "/runners/runner-1/enroll", {"code": "ABCD"})
    assert status == 200
    assert node.writes() == [({"idle.session_s": 60}, DEVICE)]
    # enrolled: a change is written at once, a withdrawn override as null
    node.runs.clear()
    assert decisions.override(ctx, runner, {"idle.session_s": None, "pool.session": 0}) is True
    assert node.writes() == [({"idle.session_s": None, "pool.session": 0}, DEVICE)]
    assert runner.decisions == {"pool.session": 0}


def test_restart_forgets_the_values_the_runner_kept(ctx: Context) -> None:
    node, runner = node_of(ctx), ctx.runners["runner-1"]
    decisions.restart(runner)
    argvs = [argv for argv, _ in node.runs]
    assert argvs == [["rm", "-f", f"{HOME}/decisions.json"]]
    assert runner.state() == "running"
    assert node.stops == ["runner-1"]  # a running runner is stopped first
    # a runner that is stopped already is not stopped again: forgotten and started
    node.alive_names.clear()
    node.runs.clear()
    decisions.restart(runner)
    assert [argv for argv, _ in node.runs] == [["rm", "-f", f"{HOME}/decisions.json"]]
    assert (node.stops, runner.state()) == (["runner-1"], "running")
    node.alive_names.clear()  # a stopped runner forgets them with the change itself
    node.runs.clear()
    decisions.override(ctx, runner, {"pool.session": 1})
    assert ["rm", "-f", f"{HOME}/decisions.json"] in [argv for argv, _ in node.runs]
