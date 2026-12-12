"""GST-monitor: a monitor's check in the session's VM (ADR-940 P2; `agent_guest.monitor`, its control routes and the
helper `agent_monitor.py`)."""

from __future__ import annotations

import base64
import io
import json
import os
import socket
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from agent_guest import files, monitor
from agent_guest.control import ControlContext
from agent_guest.control_routes import monitor as routes
from agent_guest.control_routes import pending
from agent_guest.monitorkit import agent_monitor
from agent_guest.sandbox import unit
from agent_guest.state import Session, StateError
from tests.platform.guest.conftest import ControlClient

SID = "01a1ee56-5e00-7003-8f1b-340691d99f07"
RUN = "01a1ee56-5e00-7003-8f1b-340691d99f08"
TASK = "01a1ee56-5e00-7003-8f1b-340691d99f09"
SALT = bytes(range(32))


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


@pytest.fixture
def ws(tmp_path: Path, context: ControlContext) -> Session:
    base = tmp_path / "sessions" / SID
    (base / "work" / "monitor").mkdir(parents=True)
    session = Session(
        id=SID,
        uid=os.getuid(),
        token_sha256="0" * 64,
        state="working",
        workspace=str(base / "work"),
        claude_session_id=None,
        created_at="2026-11-21T10:00:00.000Z",
    )
    context.state.save_session(session)
    return session


# -- the check's file ----------------------------------------------------------------------------------------------


def test_the_check_is_read_from_the_workspace(ws: Session) -> None:
    work = Path(ws.workspace)
    (work / "monitor" / "check.py").write_bytes(b"print(1)\n")
    assert monitor.read_check(ws, "monitor/check.py") == b"print(1)\n"
    for path, code in (("../x", "path_invalid"), ("monitor/none.py", "not_found"), ("none/check.py", "not_found")):
        with pytest.raises(files.FilesError) as refused:
            monitor.read_check(ws, path)
        assert refused.value.code == code
    (work / "empty.py").write_bytes(b"")
    (work / "big.py").write_bytes(b"x" * (monitor.SCRIPT_MAX + 1))
    os.symlink("/etc/hostname", work / "link.py")
    os.mkfifo(work / "fifo.py")
    for path, code in (("empty.py", "not_found"), ("big.py", "size_exceeded"), ("link.py", "path_invalid")):
        with pytest.raises(files.FilesError) as refused:
            monitor.read_check(ws, path)
        assert refused.value.code == code
    with pytest.raises(files.FilesError) as refused:
        monitor.read_check(ws, "fifo.py")
    assert refused.value.code == "path_invalid"
    (work / "dir.py").mkdir()
    with pytest.raises(files.FilesError) as refused:
        monitor.read_check(ws, "dir.py")
    assert refused.value.code == "path_invalid"


def test_the_check_route_answers_the_file(ws: Session, control_client: ControlClient, context: ControlContext) -> None:
    (Path(ws.workspace) / "monitor" / "check.py").write_bytes(b"print(1)\n")
    reply = control_client.request("POST", f"/v1/sessions/{SID}/monitor/check", {"path": "monitor/check.py"})
    assert reply.status == 200, reply.body
    assert reply.json() == {"script": _b64u(b"print(1)\n"), "size": 9}
    missing = control_client.request("POST", f"/v1/sessions/{SID}/monitor/check", {"path": "monitor/none.py"})
    assert (missing.status, missing.json()["error"]) == (404, "not_found")
    other = "01a1ee56-5e00-7003-8f1b-340691d99f0a"
    assert control_client.request("POST", f"/v1/sessions/{other}/monitor/check", {"path": "x"}).status == 404
    context.state.save_session(Session(**{**ws.__dict__, "state": "stopped"}))
    stopped = control_client.request("POST", f"/v1/sessions/{SID}/monitor/check", {"path": "monitor/check.py"})
    assert stopped.status == 409


# -- digests and bounds ----------------------------------------------------------------------------------------------


def test_digests_are_the_hmacs_of_the_key_salt() -> None:
    assert monitor.digest(SALT, "buy-1") != monitor.digest(SALT, "buy-2")
    assert monitor.digest(SALT, "buy-1") != monitor.digest(bytes(32), "buy-1")
    same = monitor.fingerprint(SALT, "buy-1", "warn", "hangs")
    assert same == monitor.fingerprint(SALT, "buy-1", "warn", "hangs")
    assert same != monitor.fingerprint(SALT, "buy-1", "critical", "hangs")
    assert len(monitor.digest(SALT, "buy-1")) == 43


@pytest.mark.parametrize(
    ("stdout", "code"),
    [
        ("no json", "output_invalid"),
        ("[]", "output_invalid"),
        ('{"state": 1}', "output_invalid"),
        ('{"hits": [], "other": 1}', "output_invalid"),
        ('{"hits": {}}', "output_invalid"),
        (json.dumps({"hits": [{"key": "a"}]}), "output_invalid"),
        (json.dumps({"hits": [{"key": "a", "severity": "warn", "text": "t", "x": 1}]}), "output_invalid"),
        (json.dumps({"hits": [{"key": "a", "severity": "warn", "text": "t"}] * 2}), "output_invalid"),
        (json.dumps({"hits": [{"key": str(n), "severity": "warn", "text": "t"} for n in range(51)]}), "bounds"),
        (json.dumps({"hits": [{"key": "", "severity": "warn", "text": "t"}]}), "bounds"),
        (json.dumps({"hits": [{"key": "a", "severity": "warn", "text": "t" * 501}]}), "bounds"),
        (json.dumps({"hits": [{"key": "a", "severity": "fatal", "text": "t"}]}), "bounds"),
        (json.dumps({"hits": [{"key": "a", "severity": "warn", "text": "t", "data": "x" * 9000}]}), "bounds"),
        (json.dumps({"hits": [], "note": "n" * 501}), "bounds"),
        (json.dumps({"hits": [], "note": 7}), "bounds"),
        (json.dumps({"hits": [], "state": "s" * 262_145}), "bounds"),
    ],
)
def test_output_outside_the_contract_is_an_error(stdout: str, code: str) -> None:
    with pytest.raises(monitor.RunError) as refused:
        monitor.checked(stdout)
    assert refused.value.code == code


def test_output_within_the_contract() -> None:
    hit = {"key": "a", "severity": "info", "text": "t", "data": {"n": 1}}
    assert monitor.checked(json.dumps({"hits": [hit], "state": {"k": 1}, "note": "n"})) == {
        "hits": [hit],
        "state": {"k": 1},
        "note": "n",
    }
    assert monitor.checked('{"hits": []}') == {"hits": [], "state": None, "note": None}


# -- the door --------------------------------------------------------------------------------------------------------


def test_the_door_lets_only_the_two_reads_through(short_tmp: Path) -> None:
    asked: list[tuple[str, dict[str, Any]]] = []

    def ask(op_type: str, params: dict[str, Any], seconds: float, became: Any) -> dict[str, Any]:
        asked.append((op_type, params))
        assert 0 < seconds <= 30
        if params.get("refused"):  # the local check refuses it: no operation, not counted
            return {"ok": False, "code": "params_invalid", "message": "m"}
        became()
        return {"ok": True, "result": {"rows": [[1]]}}

    door = monitor.Door(str(short_tmp / "door.sock"), ask, time.monotonic() + 30)
    door.start()
    try:
        path = str(short_tmp / "door.sock")
        time.sleep(0.3)  # an accept that waits in vain goes on waiting
        assert agent_monitor.request("dfx.debug", {"table": "asset"}, path) == {"rows": [[1]]}
        os.environ[agent_monitor.SOCKET_ENV] = path
        try:
            assert agent_monitor.loki_query(query='{app="api"}') == {"rows": [[1]]}
            assert agent_monitor.dfx_debug(table="asset", limit=1) == {"rows": [[1]]}
        finally:
            del os.environ[agent_monitor.SOCKET_ENV]
        with pytest.raises(agent_monitor.Refused) as refused:
            agent_monitor.request("github.merge", {}, path)
        assert refused.value.code == "rights_denied"
        with pytest.raises(agent_monitor.Refused) as refused:
            agent_monitor.request("dfx.debug", {"refused": True}, path)  # passed the door, refused before an operation
        assert refused.value.code == "params_invalid"
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as raw, raw.makefile("rwb") as stream:
            raw.connect(path)
            for line in (
                b"nonsense\n",
                b'{"type": "dfx.debug"}\n',
                b'{"type": "dfx.debug", "params": []}\n',
                b'{"type": 1, "params": {}}\n',  # a type that is no string is no request, not a crash
                b'{"type": ["dfx.debug"], "params": {}}\n',
                b'{"type": null, "params": {}}\n',
            ):
                stream.write(line)
                stream.flush()
                assert json.loads(stream.readline())["code"] == "params_invalid"
            stream.write(b"x" * (monitor.LINE_MAX + 1) + b"\n")
            stream.flush()
            assert stream.readline() == b""  # a line too long ends the connection
    finally:
        door.close()
    assert [item[0] for item in asked] == ["dfx.debug", "loki.query", "dfx.debug", "dfx.debug"]
    assert door.operations == 3  # the refused one never became an operation
    door.close()  # closing twice changes nothing


def test_the_door_serves_a_bounded_number_of_connections_at_once(
    short_tmp: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(monitor, "DOOR_CALLS", 1)
    entered, release = threading.Event(), threading.Event()

    def ask(op_type: str, params: dict[str, Any], seconds: float, became: Any) -> dict[str, Any]:
        became()
        entered.set()
        assert release.wait(10)
        return {"ok": True, "result": {"rows": []}}

    path = str(short_tmp / "door.sock")
    door = monitor.Door(path, ask, time.monotonic() + 30)
    door.start()
    answers: list[Any] = []
    try:
        first = threading.Thread(target=lambda: answers.append(agent_monitor.request("dfx.debug", {}, path)))
        first.start()
        assert entered.wait(10)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as raw, raw.makefile("rb") as stream:
            raw.connect(path)
            refused = json.loads(stream.readline())
            assert (refused["ok"], refused["code"]) == (False, "limit_exceeded")
            assert stream.readline() == b""  # then closed
        release.set()
        first.join(10)
        assert answers == [{"rows": []}]
        for _ in range(200):  # the place frees once the server has seen the first connection end
            if door._slots.acquire(blocking=False):
                door._slots.release()
                break
            time.sleep(0.05)
        assert agent_monitor.request("loki.query", {}, path) == {"rows": []}  # the place is free again
    finally:
        release.set()
        door.close()
    assert door.operations == 2


def test_a_refused_connection_that_is_gone_already() -> None:
    left, right = socket.socketpair()
    right.close()
    monitor.Door.refuse(left)  # the peer is gone: nothing to answer, no error
    assert left.fileno() == -1


def test_a_door_that_never_started_closes() -> None:
    monitor.Door("/nonexistent/door.sock", lambda *_: {}, 0.0).close()


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ({"status": "error", "error": {"error": "unavailable", "message": "down"}}, (False, "unavailable")),
        ({"status": "error"}, (False, "unavailable")),
        ({"status": "ok", "result": {"status": "succeeded", "result": {"a": 1}}}, (True, None)),
        ({"status": "ok", "result": {"status": "duplicate", "result": {"a": 1}}}, (True, None)),
        (
            {"status": "ok", "result": {"status": "failed", "error": {"code": "limit_exceeded", "message": "m"}}},
            (False, "limit_exceeded"),
        ),
        ({"status": "ok", "result": {"status": "pending"}}, (False, "pending")),
        ({"status": "ok", "result": {"status": "rejected"}}, (False, "upstream_error")),
        ({"status": "ok"}, (False, "upstream_error")),
    ],
)
def test_the_door_answers_as_the_session_would_be(answer: dict[str, Any], expected: tuple[bool, str | None]) -> None:
    found = monitor.outcome(answer)
    assert (found["ok"], found.get("code")) == expected


def test_the_door_asks_through_the_session_operations(
    ws: Session, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(monitor, "WAIT_STEP_SECONDS", 0.2)  # several waits before the answer comes
    journaled: list[dict[str, Any]] = []
    created = pending.created

    def spy(context_: Any, session_id: str, kind: pending.Kind, body: dict[str, Any]) -> dict[str, Any]:
        journaled.append(body)
        return created(context_, session_id, kind, body)

    monkeypatch.setattr(pending, "created", spy)
    ask = monitor.asker(context, SID)
    became: list[str] = []
    refused = ask("dfx.debug", {"nonsense": True}, 1.0, lambda: became.append("refused"))
    assert (refused["ok"], refused["code"]) == (False, "params_invalid")
    assert became == []  # the local check refused it: no pending call, so it is no operation
    assert journaled == []
    assert ask("loki.query", {"query": '{app="api"}'}, 0.0, lambda: became.append("timeout"))["code"] == "timeout"
    assert became == ["timeout"]  # it became an operation, so it counts although no answer came
    answered = threading.Event()

    def answer() -> None:
        for _ in range(200):
            with context.journal.transaction() as db:
                rows = db.execute("SELECT id FROM pending WHERE session_id = ? AND answer IS NULL", (SID,)).fetchall()
            if len(rows) == 2:  # the loki.query that timed out and the dfx.debug
                for (pending_id,) in rows:
                    result = {"operation_id": pending_id, "status": "succeeded", "result": {"rows": []}}
                    context.pending.answer(pending_id, {"status": "ok", "result": result})
                answered.set()
                return
            time.sleep(0.3)

    worker = threading.Thread(target=answer)
    worker.start()
    query = {"table": "asset", "select": [{"kind": "column", "column": "id"}], "limit": 1}
    got = ask("dfx.debug", query, 5.0, lambda: became.append("answered"))
    assert became == ["timeout", "answered"]
    worker.join()
    assert answered.is_set()
    assert got == {"ok": True, "result": {"rows": []}}
    assert [body["origin"] for body in journaled] == ["monitor", "monitor"]  # the runner names the mode's chooser


def test_a_session_s_tool_cannot_journal_a_door_request(ws: Session, context: ControlContext) -> None:
    body = {"operation_id": RUN, "type": "dfx.debug", "params": {}, "requested_at": "2026-12-11T10:00:00.000Z"}
    with pytest.raises(StateError) as refused:
        pending.create(context, {"session_id": SID, "kind": "operation", "body": {**body, "origin": "monitor"}})
    assert refused.value.code == "request_invalid"


# -- the sandbox and the run -----------------------------------------------------------------------------------------


def _order(script: str, interpreter: str = "python3", state: Any = None, timeout_s: int = 30) -> monitor.Order:
    return monitor.Order(
        run_id=RUN,
        task_id=TASK,
        interpreter=interpreter,
        script=script.encode(),
        salt=SALT,
        last_ok_at=None,
        state=state,
        timeout_s=timeout_s,
    )


class Local(monitor.Sandbox):
    """The sandbox without systemd: the check runs as this test's user, with the door and the helper, through the
    guest's own reading of its output (`Sandbox.execute`); `stopped` records the stops of the unit."""

    stopped: list[list[str]]

    def command(self, run_id: str, directory: str, interpreter: str, script: str, timeout_s: int) -> list[str]:
        return [sys.executable, script]

    def environment(self, directory: str) -> dict[str, str]:
        return {"AGENT_MONITOR_SOCKET": f"{directory}/{monitor.SOCKET_NAME}", "PYTHONPATH": monitor.HELPER_DIR}


def _local(short_tmp: Path) -> Local:
    stopped: list[list[str]] = []

    def run_command(argv: list[str], **_options: Any) -> subprocess.CompletedProcess[bytes]:
        stopped.append(argv)
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    sandbox = Local(root=str(short_tmp / "runs"), run_command=run_command)
    sandbox.stopped = stopped
    return sandbox


CHECK = """
import agent_monitor
run = agent_monitor.read_input()
rows = agent_monitor.dfx_debug(table="asset", limit=1)
seen = (run["state"] or {}).get("seen", 0) + 1
hit = {"key": "buy-1", "severity": "warn", "text": "hangs", "data": rows}
agent_monitor.emit([hit], state={"seen": seen}, note="ok")
"""


def test_a_run_reports_its_hits_with_digests(short_tmp: Path) -> None:
    def ask(op_type: str, params: dict[str, Any], seconds: float, became: Any) -> dict[str, Any]:
        became()
        return {"ok": True, "result": {"rows": [[op_type]]}}

    report = monitor.run(_order(CHECK, state={"seen": 2}), ask, _local(short_tmp))
    assert (report["outcome"], report["error_code"], report["operations"]) == ("ok", None, 1)
    [hit] = report["hits"]
    assert hit == {
        "key": "buy-1",
        "severity": "warn",
        "text": "hangs",
        "data": {"rows": [["dfx.debug"]]},
        "digest": monitor.digest(SALT, "buy-1"),
        "fingerprint": monitor.fingerprint(SALT, "buy-1", "warn", "hangs"),
    }
    assert (report["state"], report["note"]) == ({"seen": 3}, "ok")
    assert list((short_tmp / "runs").iterdir()) == []  # the run's directory is removed


STOP = ["systemctl", "stop", f"agent-monitor-{RUN}.service"]


@pytest.mark.parametrize(
    ("script", "code"),
    [
        ("import sys; sys.exit(3)", "exit_nonzero"),
        ("print('nothing')", "output_invalid"),
        ('import sys; sys.stdout.buffer.write(b\'{"hits": [], "note": "\\xff"}\')', "output_invalid"),  # no UTF-8
        ("print('x' * (4 * 1024 * 1024 + 1))", "bounds"),
        ("import sys\nwhile True: sys.stdout.write('x' * 65536)", "bounds"),  # endless: stopped, not read to the end
        ("import sys, os; os.close(0); sys.stderr.write('e' * 10_000_000); print('{\"hits\": []}')", "ok"),
    ],
)
def test_a_failed_run_is_reported_with_its_code(short_tmp: Path, script: str, code: str) -> None:
    sandbox = _local(short_tmp)
    report = monitor.run(_order(script), lambda *_: {}, sandbox)
    if code == "ok":  # stderr is discarded, an input never read is no error
        assert (report["outcome"], report["error_code"]) == ("ok", None)
    else:
        assert (report["outcome"], report["error_code"], report["hits"], report["state"]) == ("error", code, [], None)
    assert sandbox.stopped == [STOP]  # the unit is stopped after every run


def test_output_is_never_held_beyond_its_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(monitor, "OUTPUT_MAX", 10)
    reader, writer = os.pipe()
    os.write(writer, b"x" * 100)
    os.close(writer)
    with os.fdopen(reader, "rb", buffering=0) as stream:
        with pytest.raises(monitor.RunError) as refused:
            monitor._read(stream, time.monotonic() + 5)
        assert refused.value.code == "bounds"
        assert len(stream.read()) == 89  # only OUTPUT_MAX + 1 bytes were read
    reader, writer = os.pipe()
    os.write(writer, b"x" * 10)
    os.close(writer)
    with os.fdopen(reader, "rb", buffering=0) as stream:
        assert monitor._read(stream, time.monotonic() + 5) == b"x" * 10


def test_a_run_past_its_time_is_a_timeout(short_tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    times = iter([100.0, 200.0, 200.0])
    report = monitor.run(_order("print('{\"hits\": []}')"), lambda *_: {}, _local(short_tmp), clock=lambda: next(times))
    assert (report["outcome"], report["error_code"]) == ("timeout", "timeout")
    monkeypatch.setattr(monitor, "GRACE_SECONDS", 0.0)
    sandbox = _local(short_tmp)
    silent = monitor.run(_order("import time; time.sleep(30)", timeout_s=1), lambda *_: {}, sandbox)
    assert (silent["outcome"], silent["error_code"]) == ("timeout", "timeout")  # no output by the deadline
    assert sandbox.stopped == [STOP]
    closed = monitor.run(_order("import os, time; os.close(1); time.sleep(30)", timeout_s=1), lambda *_: {}, sandbox)
    assert closed["error_code"] == "timeout"  # its output ended, the unit did not


def _python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def test_the_unit_runs_as_a_user_of_its_own_without_network(short_tmp: Path) -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []
    stopped: list[list[str]] = []
    seen: list[tuple[int, int, int, int]] = []
    root = short_tmp / "runs"

    def spawn(argv: list[str], **options: Any) -> subprocess.Popen[bytes]:
        calls.append((argv, options))
        directory = Path(argv[argv.index("--") + 2]).parent
        modes = (root, directory, directory / "check.sh", directory / monitor.SOCKET_NAME)
        seen.append(tuple(stat.S_IMODE(path.stat().st_mode) for path in modes))  # type: ignore[arg-type]
        return subprocess.Popen(_python("import sys; sys.stdin.read(); print('{\"hits\": []}')"), **options)

    def run_command(argv: list[str], **_options: Any) -> subprocess.CompletedProcess[bytes]:
        stopped.append(argv)
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    sandbox = monitor.Sandbox(root=str(root), run_command=run_command, spawn=spawn)
    report = monitor.run(_order("echo", interpreter="bash", timeout_s=45), lambda *_: {}, sandbox)
    assert report["outcome"] == "ok"
    # the parent is root's alone; the run's directory, script and socket are open to its dynamic user
    assert seen == [(0o700, 0o755, 0o444, 0o666)]
    [(argv, options)] = calls
    assert argv[:6] == ["systemd-run", "--pipe", "--wait", "--collect", "--quiet", f"--unit=agent-monitor-{RUN}"]
    properties = [argv[i + 1] for i, item in enumerate(argv) if item == "-p"]
    directory = argv[-1].rsplit("/", 1)[0]
    for needed in (
        "DynamicUser=yes",
        f"User={monitor.user_name(RUN)}",
        # the session unit's empty read-only /run (ATS-03 / ADR-045): no transient unit file with a session's token,
        # no system bus, no resolver, no journal - the very constants of the session unit, and their values
        unit.EMPTY_RUN,
        "TemporaryFileSystem=/run:ro,nosuid,nodev,noexec,mode=0755",
        unit.HIDDEN_RUN_SOCKETS,  # SBX-02 no. 24
        "InaccessiblePaths=-/run/dbus/system_bus_socket -/run/systemd/private -/run/systemd/transient",
        f"TemporaryFileSystem={root}:ro",  # no other run's directory, also for a root outside /run
        f"BindReadOnlyPaths={directory}",  # only its own, read-only
        "ProtectProc=invisible",  # no other run's processes, environment or root
        "ProcSubset=pid",
        "ProtectKernelTunables=yes",
        "ProtectKernelModules=yes",
        "ProtectKernelLogs=yes",
        "ProtectControlGroups=yes",
        "ProtectClock=yes",
        "ProtectHostname=yes",
        "RestrictNamespaces=yes",
        "RestrictSUIDSGID=yes",
        "LockPersonality=yes",
        "RestrictRealtime=yes",
        "PrivateIPC=yes",
        "KeyringMode=private",
        "SystemCallArchitectures=native",
        "SystemCallFilter=@system-service",
        f"SystemCallFilter=~{unit.DENIED_SYSCALL_SETS}",
        f"SystemCallFilter=~{unit.REFUSED_SYSCALLS}",
        "PrivateDevices=yes",
        "TemporaryFileSystem=/dev/shm:rw,nosuid,nodev,noexec,mode=1777,size=64M",  # not the guest's /dev/shm
        "PrivateTmp=yes",
        "PrivateNetwork=yes",
        "RestrictAddressFamilies=AF_UNIX",
        "NoNewPrivileges=yes",
        "CapabilityBoundingSet=",
        "ProtectSystem=strict",
        "RuntimeMaxSec=45",
        "MemoryMax=4G",
        "ProtectHome=yes",
    ):
        assert needed in properties
    # every file system and kernel property of the session unit is the monitor's too, except what a check does not
    # need or must not have: the session's own paths, its writable /tmp, its network and its exec allow-list
    session_spec = unit.SessionSpec(
        session_id="0190a6c4-5b7e-7c3d-9f1a-2b3c4d5e6f70",
        token="A" * 43,
        python="/usr/bin/python3",
        lib_dynload="/usr/lib/python3/lib-dynload",
        exec_paths=(),
    )
    session_args = unit.properties(session_spec)
    session = {session_args[i + 1] for i, item in enumerate(session_args) if item == "-p"}
    not_for_a_check = (
        "User=",
        "Group=",
        "WorkingDirectory=",
        "PrivateTmp=no",  # a check has its private /tmp instead
        "TemporaryFileSystem=/tmp:",
        "TemporaryFileSystem=/srv/sessions",  # a check sees no session directory at all (InaccessiblePaths)
        "BindPaths=",
        "BindReadOnlyPaths=",  # the session's harness file; a check binds its own directory
        "InaccessiblePaths=/etc/agent-guest",  # the check's own line hides these and the whole /run/agent-guest
        "SystemCallFilter=@system-service landlock",  # no Landlock launcher in a check's unit
        "RestrictAddressFamilies=",  # a check has AF_UNIX only
        "IPAddressDeny=",  # no network at all (PrivateNetwork)
        "IPAddressAllow=",
        "NoExecPaths=",
        "ExecPaths=",
        "IOAccounting=",
        "RuntimeMaxSec=",
    )
    missing = sorted(item for item in session - set(properties) if not item.startswith(not_for_a_check))
    assert missing == []
    # the empty /run comes before the binds into it, as in the session unit
    assert properties.index(unit.EMPTY_RUN) < properties.index(f"BindReadOnlyPaths={directory}")
    assert not any(item.startswith(("ReadWritePaths=", "Group=")) for item in properties)
    assert any(item.startswith("InaccessiblePaths=/srv/sessions") for item in properties)
    assert "--setenv=HOME=/tmp" in argv
    assert argv[-2].endswith("/usr/bin/bash") or argv[-2] == "/usr/bin/bash"
    assert argv[-1].endswith("/check.sh")
    assert (options["stdout"], options["stderr"], options["env"]) == (
        subprocess.PIPE,
        subprocess.DEVNULL,
        monitor.SYSTEM_ENV,
    )
    assert "text" not in options  # bytes, read by the guest itself
    assert "capture_output" not in options
    assert any(item.startswith("--setenv=AGENT_MONITOR_SOCKET=") for item in argv)
    assert stopped == [STOP]


def test_a_unit_that_does_not_start_or_whose_stop_fails(short_tmp: Path) -> None:
    def missing(argv: list[str], **_options: Any) -> subprocess.Popen[bytes]:
        raise FileNotFoundError(argv[0])

    def no_systemctl(argv: list[str], **_options: Any) -> subprocess.CompletedProcess[bytes]:
        raise OSError("no systemctl")

    sandbox = monitor.Sandbox(root=str(short_tmp / "runs"), run_command=no_systemctl, spawn=missing)
    report = monitor.run(_order("x"), lambda *_: {}, sandbox)
    assert (report["outcome"], report["error_code"]) == ("error", "start_failed")


def test_every_run_gets_a_user_of_its_own(short_tmp: Path) -> None:
    """Two runs never share a UID (their dynamic users differ), and a second run's unit can neither see the first one's
    directory nor reach its socket (its command line binds only its own directory over an empty parent)."""
    other = RUN[:-1] + ("0" if RUN[-1] != "0" else "1")
    names = {monitor.user_name(RUN), monitor.user_name(other)}
    assert len(names) == 2
    assert all(len(name) == 31 and name.startswith("mon") and name.isalnum() for name in names)
    sandbox = monitor.Sandbox(root=str(short_tmp / "runs"))
    first, _script = sandbox.prepare(_order("x"))
    second, _script = sandbox.prepare(_order("x"))
    command = sandbox.command(other, second, "python3", f"{second}/check.py", 30)
    bound = [item for item in command if item.startswith(("BindReadOnlyPaths=", "BindPaths=", "ReadWritePaths="))]
    assert bound == [f"BindReadOnlyPaths={second}"]
    assert first != second
    assert all(first not in item for item in command)


# -- the run route ---------------------------------------------------------------------------------------------------


def test_the_run_route_runs_the_order(
    ws: Session, short_tmp: Path, control_client: ControlClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(routes, "sandbox", _local(short_tmp))
    body = {
        "run_id": RUN,
        "task_id": TASK,
        "interpreter": "python3",
        "script": _b64u(b"import agent_monitor\nagent_monitor.emit([])\n"),
        "salt": _b64u(SALT),
        "last_ok_at": None,
        "state": None,
        "timeout_s": 30,
    }
    reply = control_client.request("POST", f"/v1/sessions/{SID}/monitor/run", body)
    assert reply.status == 200, reply.body
    assert (reply.json()["outcome"], reply.json()["hits"]) == ("ok", [])
    short = control_client.request("POST", f"/v1/sessions/{SID}/monitor/run", {**body, "salt": _b64u(b"short")})
    assert short.status == 400
    empty = control_client.request("POST", f"/v1/sessions/{SID}/monitor/run", {**body, "script": ""})
    assert empty.status == 400


# -- the helper ------------------------------------------------------------------------------------------------------


def test_the_helper_reads_the_input_and_writes_the_output() -> None:
    assert agent_monitor.read_input(io.StringIO('{"run_id": "r"}')) == {"run_id": "r"}
    out = io.StringIO()
    agent_monitor.emit([], stream=out)
    agent_monitor.emit([], state={"a": 1}, note="n", stream=out)
    assert [json.loads(line) for line in out.getvalue().splitlines()] == [
        {"hits": []},
        {"hits": [], "state": {"a": 1}, "note": "n"},
    ]
