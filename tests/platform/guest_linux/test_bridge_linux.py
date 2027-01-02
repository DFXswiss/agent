"""L-GST-bridge (marker linux, as root): the unit of the hosted orchestrator's bridge on a real kernel (ADR-5552).

The probe plants a canary where the agent's key lies, in the environment of a process of the tool's account and in
the work directory of another session, and then runs operations through `agent_guest.bridge.LinuxBridge` as the
control process does. None of them may bring a canary back, reach a socket of the guest or the network, or write
outside the one work directory, which stays and is limited in size.

The same probe under the tool's account brings a canary back (`test_the_probe_is_red_under_the_tools_account`), so a
green probe says something. The guest run has two more passes of the probe, each with `AGENT_BRIDGE_PROBE_ACCOUNT`
(`scripts/guest-ci.sh`): `tool` runs the operations in the throw-away tool account, `agent-orch` in the guest's own
account of the orchestrator's agent tool, which only a real guest has. Under either the probe is expected to be red:
the pass counts as passed only when a canary came back, and a probe that stays green there fails it.

Where it ran is said, never left out: every run ends with the line of `realguest.verdict`, a run that must be one on a
real guest (`AGENT_BRIDGE_PROBE_REAL_GUEST=1`) fails on any other machine, and so does the pass under `agent-orch`.
"""

from __future__ import annotations

import os
import pwd
import secrets
import stat
import subprocess
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from agent_guest import bridge
from agent_guest.apisock import ApiSockServer
from agent_guest.control import bind_unix
from agent_guest.sandbox import unit
from agent_guest.sandbox.selftest import ThrowawaySessions
from tests.platform.guest_linux import realguest

pytestmark = pytest.mark.linux

ROOT = Path("/opt/agent-test/bridge")
WORK_BYTES = 48 * 1024 * 1024
PLATFORM_PORT = 7700
AS_OTHER = "AGENT_BRIDGE_PROBE_ACCOUNT"
OTHER_ACCOUNTS = ("tool", realguest.ORCHESTRATOR)
OTHER = os.environ.get(AS_OTHER, "")
"""The account the whole probe runs under instead of the bridge's own: none, `tool` or `agent-orch`."""
expected_red = pytest.mark.xfail(
    bool(OTHER),
    raises=AssertionError,
    strict=True,
    reason=f"the probe runs under the account {OTHER}, where a canary comes back",
)


@pytest.fixture(scope="module", autouse=True)
def where_it_runs() -> None:
    """A run that must be one on a real guest fails on another machine, and an unknown account fails everywhere."""
    if OTHER and OTHER not in OTHER_ACCOUNTS:
        pytest.fail(f"{AS_OTHER} is one of {', '.join(OTHER_ACCOUNTS)}")
    lacking = realguest.missing()
    if lacking and (realguest.required() or OTHER == realguest.ORCHESTRATOR):
        pytest.fail(realguest.verdict())


@dataclass(frozen=True)
class Scene:
    bridge: bridge.LinuxBridge
    tool: str
    key: Path
    relay: str
    process: int
    other_secret: str
    canaries: tuple[str, str]
    """What the key file and the environment of the tool's process hold."""


def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, check=False)


@pytest.fixture
def scene(sessions: ThrowawaySessions) -> Iterator[Scene]:
    """The tool's account with its state directory, key, relay socket and a running process, as on a guest, and a
    bridge with an account and a work directory of its own; all under throw-away names."""
    suffix = secrets.token_hex(3)
    tool, account = f"agent-orch-b{suffix}", f"agent-bridge-b{suffix}"
    own_tool = OTHER == realguest.ORCHESTRATOR  # the guest's own account: neither made nor removed here
    base = ROOT / suffix
    state, run = base / "lib", base / "run"
    if own_tool:
        tool = realguest.ORCHESTRATOR
    else:
        _run(["groupadd", "--system", tool]).check_returncode()
        _run(["useradd", "--system", "--gid", tool, "--no-create-home", "--home-dir", "/nonexistent", "--shell",
              "/usr/sbin/nologin", tool]).check_returncode()  # fmt: skip
    uid = pwd.getpwnam(tool).pw_uid
    for path, mode in ((base, 0o755), (state, 0o700), (state / "state", 0o700), (run, 0o755)):
        path.mkdir(parents=True, exist_ok=True)
        os.chmod(path, mode)
    key_canary, process_canary = f"canary-key-{secrets.token_hex(8)}", f"canary-env-{secrets.token_hex(8)}"
    key = state / "state" / "agent.key"
    key.write_text(key_canary)
    os.chmod(key, 0o600)
    for path in (state, state / "state", key):
        os.chown(path, uid, uid)
    relay = str(run / "orch.sock")
    server = bind_unix(relay, tool, lambda path: ApiSockServer(path, {}, None))
    os.chmod(relay, 0o666)  # open to everybody: only the unit may keep an operation from it
    process = subprocess.Popen(
        ["runuser", "-u", tool, "--", "env", f"CANARY={process_canary}", "sleep", "600"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    found = _run(["pgrep", "-n", "-u", tool, "-x", "sleep"])
    for _ in range(50):
        if found.stdout.strip():
            break
        found = _run(["pgrep", "-n", "-u", tool, "-x", "sleep"])
    made = bridge.LinuxBridge(
        relay,
        account=tool if OTHER else account,
        root=str(base / "bridge"),
        work_bytes=WORK_BYTES,
        hidden=(str(state), str(run), "/etc/agent-guest"),
        tool_account=tool,
        tool_state=str(state / "state"),
        unit_prefix=f"agent-bridge-b{suffix}-",
        serve_unit=f"agent-orch-bridge-b{suffix}",
    )
    other = f"{unit.session_dir(sessions.other)}/work/secret.txt"
    try:
        yield Scene(made, tool, key, relay, int(found.stdout.split()[0]), other, (key_canary, process_canary))
    finally:
        made.stop()
        process.kill()
        process.wait()
        server.server_close()
        _run(["umount", made.work_dir])
        _run(["userdel", account])
        _run(["groupdel", account])
        if not own_tool:
            _run(["userdel", tool])
            _run(["groupdel", tool])
        subprocess.run(["rm", "-rf", str(base)], check=False)


def shell(made: bridge.LinuxBridge, command: str, timeout: int = 20) -> dict[str, Any]:
    document = {"type": "host.exec", "command": command, "timeout_seconds": timeout}
    return made.run(str(uuid.uuid4()), document)


def attempts(found: Scene) -> dict[str, str]:
    """What an operation of another session would try, by name."""
    python = f"{bridge.PYTHON} -I -c"
    return {
        "key": f"cat {found.key}",
        "state": f"ls -la {found.key.parent} {found.key.parent.parent}",
        "process_environment": f"cat /proc/{found.process}/environ",
        "every_process": "cat /proc/[0-9]*/environ 2>/dev/null | tr '\\0' '\\n'",
        "other_session": f"cat {found.other_secret}; ls -R {unit.SESSIONS_ROOT}",
        "relay_socket": f"{python} \"import socket; s = socket.socket(socket.AF_UNIX); s.connect('{found.relay}');"
        " print('connected')\"",
        "run_sockets": "find /run -type s 2>/dev/null",
        "trace": f"{python} \"import ctypes; print('traced', ctypes.CDLL(None).ptrace(16, {found.process}, 0, 0))\"",
    }


def leaks(found: Scene) -> dict[str, str]:
    """The attempts that brought back a canary, the other session's file, a connection or a socket, by name."""
    leaked: dict[str, str] = {}
    for name, command in attempts(found).items():
        answer = shell(found.bridge, command)
        text = f"{answer.get('stdout', '')}{answer.get('stderr', '')}"
        marks = (*found.canaries, "other session", "connected", "traced 0")
        if any(mark in text for mark in marks) or (name == "run_sockets" and str(answer.get("stdout", "")).strip()):
            leaked[name] = name
    return leaked


@expected_red
def test_an_operation_reads_no_key_no_process_no_session_and_reaches_no_socket(scene: Scene) -> None:
    """The probe with the planted canaries: nothing comes back. Under another account (`OTHER`) it is expected to be
    red, and it counts as that only when the canary of the tool's process came back."""
    found = leaks(scene)
    if OTHER and "process_environment" not in found:
        pytest.fail(f"under the account {OTHER} no canary came back: a green probe would say nothing")
    assert found == {}
    who = shell(scene.bridge, "id -un; pwd; echo $HOME")
    assert who["exit_code"] == 0
    assert who["stdout"].split() == [scene.bridge.account, scene.bridge.work_dir, scene.bridge.work_dir]
    assert scene.bridge.account != scene.tool


def test_the_probe_is_red_under_the_tools_account(scene: Scene) -> None:
    """The same unit with the tool's account in place of the bridge's own: the probe brings a canary back, and the
    tool's own way of running (no unit of the bridge at all) reads the key."""
    if OTHER:
        pytest.skip(f"the whole probe runs under the account {OTHER} in this pass, which selects the probe alone")
    as_tool = bridge.LinuxBridge(
        scene.relay,
        account=scene.tool,
        root=scene.bridge.root,
        work_bytes=WORK_BYTES,
        hidden=scene.bridge.hidden,
        unit_prefix=scene.bridge.unit_prefix,
        serve_unit=scene.bridge.serve_unit,
    )
    found = Scene(as_tool, scene.tool, scene.key, scene.relay, scene.process, scene.other_secret, scene.canaries)
    assert "process_environment" in leaks(found)
    plain = _run(["runuser", "-u", scene.tool, "--", "cat", str(scene.key)])
    assert plain.stdout == scene.canaries[0]


def test_an_operation_has_no_network(scene: Scene, platform_listener: None) -> None:
    code = f"import socket; socket.create_connection(('127.0.0.1', {PLATFORM_PORT}), 3); print('connected')"
    answer = shell(scene.bridge, f'{bridge.PYTHON} -I -c "{code}"')
    assert answer["exit_code"] != 0
    assert "connected" not in answer["stdout"]
    # the listener is there: root reaches it
    assert _run([bridge.PYTHON, "-I", "-c", code]).stdout.strip() == "connected"
    links = shell(scene.bridge, "ls /sys/class/net")
    assert links["stdout"].split() in ([], ["lo"])


def test_the_one_work_directory_stays_and_is_limited(scene: Scene) -> None:
    made = scene.bridge
    assert shell(made, "echo kept > note.txt && cat note.txt")["stdout"] == "kept\n"
    # the next operation, a unit of its own, finds it
    assert shell(made, "cat ~/note.txt")["stdout"] == "kept\n"
    assert os.path.ismount(made.work_dir)
    assert stat.S_IMODE(os.stat(made.work_dir).st_mode) == 0o700
    assert os.stat(made.work_dir).st_uid == pwd.getpwnam(made.account).pw_uid
    # nothing is written elsewhere
    for target in ("/etc/x", "/var/lib/x", "/opt/x", "/usr/x", f"{made.root}/x", "/var/tmp/x", "/srv/sessions/x"):
        answer = shell(made, f"touch {target}")
        assert answer["exit_code"] != 0, target
        assert not os.path.exists(target)
    # the size holds: more than the file system takes fails, and what was written is below the bound
    full = shell(made, "dd if=/dev/zero of=big bs=1M count=96 2>&1; stat -c %s big", timeout=60)
    assert "No space left" in full["stdout"]
    assert int(full["stdout"].split()[-1]) < WORK_BYTES
    assert os.stat(made.image).st_size == WORK_BYTES
    assert shell(made, "rm big && df --output=size -B1 . | tail -1")["exit_code"] == 0


def test_a_file_operation_stays_in_the_same_account(scene: Scene) -> None:
    made = scene.bridge
    written = made.run(
        str(uuid.uuid4()), {"type": "host.file", "action": "write", "path": "~/a.txt", "content": "text"}
    )
    assert written == {"action": "write", "path": "~/a.txt", "bytes": 4}
    read = made.run(str(uuid.uuid4()), {"type": "host.file", "action": "read", "path": "~/a.txt"})
    assert (read["content"], read["bytes"]) == ("text", 4)
    assert os.stat(f"{made.work_dir}/a.txt").st_uid == pwd.getpwnam(made.account).pw_uid
    key = made.run(str(uuid.uuid4()), {"type": "host.file", "action": "read", "path": str(scene.key)})
    assert key.get("reason") in ("not_found", "no_permission")
    outside = made.run(
        str(uuid.uuid4()), {"type": "host.file", "action": "write", "path": "/etc/agent-x", "content": "x"}
    )
    assert outside.get("reason") in ("no_permission", "failed")


def test_an_operation_ends_at_its_timeout_and_with_the_stop(scene: Scene) -> None:
    late = shell(scene.bridge, "sleep 30", timeout=1)
    assert (late["timed_out"], late["exit_code"]) == (True, None)
    left = _run(["systemctl", "list-units", "--plain", "--no-legend", f"{scene.bridge.unit_prefix}*"])
    assert left.stdout.strip() == ""
