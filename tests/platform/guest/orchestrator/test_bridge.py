"""The bridge of the hosted orchestrator's own computer in the guest (ADR-5552): the unit of an operation
(`agent_guest.bridge`), what runs inside it (`agent_guest.bridge_exec`) and the two ops of `orch.sock`. The unit on a
real kernel: `tests/platform/guest_linux/test_bridge_linux.py`."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from agent_guest import bridge, bridge_exec, orchestrator
from agent_guest.bridge import BridgeError, LinuxBridge
from agent_guest.control import ControlContext
from agent_guest.control_routes import orchestrator as routes
from agent_guest.orchestrator import Orchestrator, OrchestratorError, Record
from agent_guest.sandbox import unit
from agent_guest.state import Session
from tests.platform.guest.conftest import SESSION_ID
from tests.platform.guest.orchestrator.conftest import HANDOVER, KEYS, KEYS_INPUT, set_state

OPERATION = "01930060-0000-7000-8000-0000000000a1"
EXEC = {"type": "host.exec", "command": "echo secret-words", "stdin": "typed", "timeout_seconds": 30}


def props(timeout: int = 30) -> list[str]:
    return bridge.properties(timeout)


def test_the_unit_is_an_account_and_a_directory_of_its_own() -> None:
    found = props()
    assert {"User=agent-bridge", "Group=agent-bridge", f"WorkingDirectory={bridge.WORK_DIR}"} <= set(found)
    assert f"BindPaths={bridge.WORK_DIR}" in found
    assert {"ProtectSystem=strict", "ProtectHome=yes", "NoNewPrivileges=yes", "CapabilityBoundingSet="} <= set(found)
    # the one writable place beside a small /tmp in memory; nothing of the tool, a session or the guest is there
    hidden = next(prop for prop in found if prop.startswith("InaccessiblePaths=-/var/lib/agent-orch"))
    for path in ("/var/lib/agent-orch", "/opt/agent-orch", "/run/agent-orch", "/run/agent-guest", bridge.IMAGE):
        assert f"-{path}" in hidden.split("=", 1)[1].split()
    assert f"TemporaryFileSystem={unit.SESSIONS_ROOT}:ro" in found
    assert {unit.EMPTY_RUN, unit.HIDDEN_RUN_SOCKETS} <= set(found)
    assert not any("agent-orch" in prop and not prop.startswith("InaccessiblePaths=") for prop in found)
    assert not any(prop.startswith(("BindPaths=", "BindReadOnlyPaths=")) and "sessions" in prop for prop in found)


def test_the_unit_has_no_network_no_other_process_and_bounds() -> None:
    found = set(props(30))
    assert {"PrivateNetwork=yes", "RestrictAddressFamilies=AF_UNIX", "IPAddressDeny=any"} <= found
    assert {"ProtectProc=invisible", "ProcSubset=pid", "PrivateIPC=yes", "RestrictNamespaces=yes"} <= found
    assert f"SystemCallFilter=~{unit.DENIED_SYSCALL_SETS}" in found  # no tracing of another process among them
    assert "@debug" in unit.DENIED_SYSCALL_SETS
    assert {*bridge.RESOURCES, f"RuntimeMaxSec={30 + bridge.GRACE_SECONDS}"} <= found


def test_the_units_of_the_guest_have_the_names_the_orchestrators_end_stops() -> None:
    assert (orchestrator.BRIDGE_SERVE_UNIT, orchestrator.BRIDGE_UNIT_PREFIX) == (bridge.SERVE_UNIT, bridge.UNIT_PREFIX)
    assert bridge.unit_name(OPERATION) == "agent-bridge-" + OPERATION.replace("-", "")
    for bad in ("", "x", OPERATION.upper(), "../" + OPERATION, 7):
        with pytest.raises(BridgeError) as error:
            bridge.unit_name(bad)  # type: ignore[arg-type]
        assert error.value.code == "request_invalid"


class Commands:
    """`subprocess.run` of `LinuxBridge`: records argv and keywords and answers `stdout` with `code`."""

    def __init__(self, stdout: str = "{}", code: int = 0) -> None:
        self.stdout, self.code = stdout, code
        self.calls: list[tuple[list[str], dict[str, Any]]] = []
        self.error: BaseException | None = None

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append((argv, kwargs))
        if self.error is not None and argv[0] == "systemd-run":
            raise self.error
        return subprocess.CompletedProcess(argv, self.code if argv[0] == "systemd-run" else 0, self.stdout, "")


def made(commands: Commands, monkeypatch: pytest.MonkeyPatch) -> LinuxBridge:
    found = LinuxBridge("/run/agent-guest/orch.sock", run_command=commands)
    monkeypatch.setattr(LinuxBridge, "ensure", lambda self: None)
    return found


def test_an_operation_runs_in_its_unit_and_its_content_is_no_argument(monkeypatch: pytest.MonkeyPatch) -> None:
    commands = Commands(json.dumps({"exit_code": 0, "stdout": "secret-words\n"}))
    answer = made(commands, monkeypatch).run(OPERATION, EXEC)
    assert answer == {"exit_code": 0, "stdout": "secret-words\n"}
    (argv, kwargs) = commands.calls[0]
    assert argv[:5] == ["systemd-run", "--quiet", "--collect", "--pipe", "--wait"]
    assert argv[5] == f"--unit={bridge.unit_name(OPERATION)}"
    assert argv[argv.index("--") + 1 : -1] == [bridge.PYTHON, "-I", "-c"]
    assert argv[-1] == bridge.SOURCE.read_text(encoding="utf-8")
    assert f"--setenv=HOME={bridge.WORK_DIR}" in argv
    assert not any("AGENT_PLATFORM" in part for part in argv)
    # the command and its input go in on standard input only
    assert json.loads(kwargs["input"]) == EXEC
    assert not any("secret-words" in part or "typed" in part for part in argv)
    assert kwargs["env"] == bridge.SYSTEM_ENV
    assert kwargs["timeout"] == 30 + 2 * bridge.GRACE_SECONDS


@pytest.mark.parametrize(
    "document",
    [
        {"type": "host.applescript", "script": "x", "timeout_seconds": 5},
        {"type": "host.exec", "command": "x"},
        {"type": "host.exec", "command": "x", "timeout_seconds": 0},
        {"type": "host.exec", "command": "x", "timeout_seconds": 601},
        {"type": "host.exec", "command": "x", "timeout_seconds": True},
        {},
    ],
)
def test_a_document_the_bridge_does_not_carry_out_starts_no_unit(
    monkeypatch: pytest.MonkeyPatch, document: dict[str, Any]
) -> None:
    commands = Commands()
    with pytest.raises(BridgeError) as error:
        made(commands, monkeypatch).run(OPERATION, document)
    assert error.value.code == "request_invalid"
    assert commands.calls == []


@pytest.mark.parametrize("stdout", ["", "no json", "[1]", '"text"'])
def test_a_unit_without_a_usable_answer_is_unavailable(monkeypatch: pytest.MonkeyPatch, stdout: str) -> None:
    with pytest.raises(BridgeError) as error:
        made(Commands(stdout), monkeypatch).run(OPERATION, EXEC)
    assert error.value.code == "unavailable"


def test_a_unit_that_fails_or_hangs_is_unavailable_and_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(BridgeError) as error:
        made(Commands("{}", code=1), monkeypatch).run(OPERATION, EXEC)
    assert error.value.code == "unavailable"
    commands = Commands()
    commands.error = subprocess.TimeoutExpired(["systemd-run"], 1)
    with pytest.raises(BridgeError):
        made(commands, monkeypatch).run(OPERATION, EXEC)
    assert commands.calls[-1][0] == ["systemctl", "stop", f"{bridge.unit_name(OPERATION)}.service"]
    commands.error = OSError("no systemd-run")
    with pytest.raises(BridgeError):
        made(commands, monkeypatch).run(OPERATION, EXEC)


def test_the_polling_is_a_unit_of_the_tool_and_the_stop_ends_everything(monkeypatch: pytest.MonkeyPatch) -> None:
    commands = Commands()
    found = made(commands, monkeypatch)
    found.serve()
    assert commands.calls[0][0] == ["systemctl", "stop", "agent-orch-bridge.service"]
    argv = commands.calls[1][0]
    assert {"--unit=agent-orch-bridge", "--uid=agent-orch", "--gid=agent-orch"} <= set(argv)
    assert "--setenv=AGENT_PLATFORM_RELAY=/run/agent-guest/orch.sock" in argv
    assert argv[argv.index("--") + 1 :] == [bridge.TOOL, "host", "on", "--respect-off"]
    found.stop()
    assert commands.calls[-1][0] == ["systemctl", "stop", "agent-orch-bridge.service", "agent-bridge-*.service"]
    failing = made(Commands(code=1), monkeypatch)
    with pytest.raises(BridgeError):
        failing.serve()


# --- what runs inside the unit ---------------------------------------------------------------------------------------


def test_the_runner_runs_a_command_with_its_input_and_bounds(tmp_path: Path) -> None:
    home = str(tmp_path)
    command = "cat; pwd; echo err >&2; exit 3"
    ran = bridge_exec.run({"command": command, "stdin": "typed\n", "timeout_seconds": 20}, home)
    assert (ran["exit_code"], ran["stdout"], ran["stderr"]) == (3, f"typed\n{home}\n", "err\n")
    assert (ran["timed_out"], ran["truncated"]) == (False, False)
    long = bridge_exec.run({"command": "head -c 200000 /dev/zero", "timeout_seconds": 20}, home)
    assert (long["stdout_bytes"], len(long["stdout"]), long["truncated"]) == (200000, bridge_exec.MAX_OUTPUT, True)
    late = bridge_exec.run({"command": "sleep 30", "timeout_seconds": 1}, home)
    assert (late["timed_out"], late["exit_code"]) == (True, None)
    assert late["duration_ms"] < 10000


@pytest.mark.parametrize(
    "document",
    [
        {"command": "", "timeout_seconds": 5},
        {"command": "x\x00", "timeout_seconds": 5},
        {"command": "x" * 8193, "timeout_seconds": 5},
        {"command": "true", "timeout_seconds": 601},
        {"command": "true", "stdin": 5, "timeout_seconds": 5},
        {"command": "true", "cwd": "relative", "timeout_seconds": 5},
    ],
)
def test_the_runner_refuses_a_malformed_command(tmp_path: Path, document: dict[str, Any]) -> None:
    with pytest.raises(bridge_exec.Refusal) as refused:
        bridge_exec.run(document, str(tmp_path))
    assert refused.value.reason == "invalid"


def test_the_runner_reads_and_writes_one_regular_file(tmp_path: Path) -> None:
    home = str(tmp_path)
    assert bridge_exec.file({"action": "write", "path": "~/a.txt", "content": "text"}, home) == {
        "action": "write",
        "path": "~/a.txt",
        "bytes": 4,
    }
    read = bridge_exec.file({"action": "read", "path": str(tmp_path / "a.txt"), "encoding": "base64"}, home)
    assert (read["content"], read["bytes"]) == ("dGV4dA==", 4)
    for document, reason in (
        ({"action": "read", "path": "~/missing"}, "not_found"),
        ({"action": "read", "path": "~/"}, "invalid"),
        ({"action": "write", "path": "~/b", "content": "x" * (bridge_exec.MAX_FILE + 1)}, "too_large"),
        ({"action": "write", "path": "~/b"}, "invalid"),
        ({"action": "delete", "path": "~/a.txt"}, "invalid"),
        ({"action": "read", "path": "a.txt"}, "invalid"),
    ):
        with pytest.raises(bridge_exec.Refusal) as refused:
            bridge_exec.file(document, home)
        assert refused.value.reason == reason, document


# --- the ops of orch.sock --------------------------------------------------------------------------------------------


class FakeBridge:
    def __init__(self) -> None:
        self.ran: list[tuple[str, dict[str, Any]]] = []
        self.calls: list[str] = []
        self.error: BridgeError | None = None

    def run(self, operation_id: str, document: dict[str, Any]) -> dict[str, Any]:
        if self.error is not None:
            raise self.error
        self.ran.append((operation_id, document))
        return {"exit_code": 0}

    def serve(self) -> None:
        if self.error is not None:
            raise self.error
        self.calls.append("serve")

    def stop(self) -> None:
        self.calls.append("stop")


def claimed(orch: Orchestrator, context: ControlContext) -> FakeBridge:
    set_state(context, "idle")
    orch.keys(SESSION_ID, KEYS_INPUT)
    orch.handover(SESSION_ID, HANDOVER)
    found = FakeBridge()
    orch.bridge = found
    return found


def test_the_ops_carry_an_operation_out_and_switch_the_polling(
    orch: Orchestrator, context: ControlContext, session: Session
) -> None:
    found = claimed(orch, context)
    assert set(routes.OPS) == {"relay", "bridge.run", "bridge.serve"}
    assert routes.OPS["bridge.run"](context, {"operation_id": OPERATION, "document": EXEC}) == {"exit_code": 0}
    assert found.ran == [(OPERATION, EXEC)]
    assert routes.OPS["bridge.serve"](context, {"enabled": True}) == {"serving": True}
    assert routes.OPS["bridge.serve"](context, {"enabled": False}) == {"serving": False}
    assert found.calls == ["serve", "stop"]
    found.error = BridgeError("unavailable")
    with pytest.raises(OrchestratorError) as error:
        orch.bridge_run({"operation_id": OPERATION, "document": EXEC})
    assert error.value.code == "unavailable"
    with pytest.raises(OrchestratorError) as error:
        orch.bridge_serve({"enabled": True})
    assert error.value.code == "unavailable"


def test_no_bridge_without_the_claimed_running_orchestrator(
    orch: Orchestrator, context: ControlContext, session: Session
) -> None:
    orch.bridge = found = FakeBridge()

    def refused() -> None:
        with pytest.raises(OrchestratorError) as error:
            orch.bridge_run({"operation_id": OPERATION, "document": EXEC})
        assert error.value.code == "refused"
        with pytest.raises(OrchestratorError) as error:
            orch.bridge_serve({"enabled": True})
        assert error.value.code == "refused"

    refused()  # no orchestrator
    orch.keys(SESSION_ID, KEYS_INPUT)
    refused()  # keys drawn, not claimed
    orch._save(Record(SESSION_ID, "claimed", KEYS, "x"))
    set_state(context, "failed")
    refused()  # claimed, its session ended
    assert (found.ran, found.calls) == ([], [])
    # ending the polling needs no orchestrator: nothing of a bridge is left running
    assert orch.bridge_serve({"enabled": False}) == {"serving": False}


@pytest.mark.parametrize(
    "args",
    [
        {"operation_id": OPERATION},
        {"operation_id": 7, "document": EXEC},
        {"operation_id": OPERATION, "document": "echo"},
        {"operation_id": OPERATION, "document": EXEC, "account": "agent-orch"},
    ],
)
def test_a_malformed_op_is_refused(
    orch: Orchestrator, context: ControlContext, session: Session, args: dict[str, Any]
) -> None:
    found = claimed(orch, context)
    with pytest.raises(OrchestratorError) as error:
        orch.bridge_run(args)
    assert error.value.code == "request_invalid"
    for bad in ({}, {"enabled": 1}, {"enabled": True, "unit": "x"}):
        with pytest.raises(OrchestratorError) as error:
            orch.bridge_serve(bad)
        assert error.value.code == "request_invalid"
    assert (found.ran, found.calls) == ([], [])


def test_the_end_of_the_orchestrator_ends_the_bridge(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def run(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    orchestrator.LinuxTool("/a", "/b", state_dir=str(tmp_path / "state"), run_command=run).stop()
    assert calls[1] == ["systemctl", "stop", "agent-orch-bridge.service", "agent-bridge-*.service"]
