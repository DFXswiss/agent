"""A monitor's check in the session's VM (ADR-940 sections 2, 3 and 5, P2); standard library only.

The runner hands the guest what the hub ordered; the guest executes it and reports (rule E-76, ADR-820). The bounds
are those of the contract ``contracts/monitor/run.json`` (ADR-820 section 3: a format check of a contract).

* ``read_check(session, path)``: the file of a check in the session's workspace - a regular file reached without a
  link, at most ``SCRIPT_MAX`` bytes (``FilesError``: ``path_invalid``, ``not_found``, ``size_exceeded``).
* ``run(context, session_id, order, sandbox)``: one run of the check (``order``: the run, its task, the opened check,
  its key salt, the state of the task's last successful run, the time limit):

  1. A fresh directory below ``RUN_ROOT`` (``0700`` of root, so no account of the VM reaches into it) holds the script
     and the door's socket; it is removed after the run.
  2. **The door** (``Door``): a Unix socket in that directory, its path in ``AGENT_MONITOR_SOCKET``, one JSON request
     per line ``{"type", "params"}``. Only ``dfx.debug`` and ``loki.query`` pass; any other type is answered
     ``rights_denied`` before it becomes an operation, a line that is no such object ``params_invalid``. A request that
     passes becomes an ordinary operation of the session (``control_routes.pending.create``, as the session's own
     ``request_operation``: the local contract check, the session's rights profile, then the runner's pipeline with the
     hub's checks, releases, limits and audit) and is answered as the session would be:
     ``{"ok": true, "result"}`` or ``{"ok": false, "code", "message"}``; no answer within the run's time is
     ``timeout``. Every request that became an operation counts (``operations`` of the report).
  3. **The check** runs in a transient unit (``Sandbox``) as a user of its own: a dynamic user of systemd
     (``DynamicUser``, named per run by ``user_name``), so two runs in the VM never share a UID - with
     ``ProtectProc=invisible`` no run sees another run's processes, their environment or their root. ``/run`` (and so
     ``RUN_ROOT``) is an empty read-only file system in the unit with only the run's own directory bound into it
     (read-only: the script and the door), the decision of the session unit (``sandbox.unit.EMPTY_RUN``, ATS-03 /
     ADR-045, with ``sandbox.unit.HIDDEN_RUN_SOCKETS``): no run sees another run's directory or socket, the transient
     unit files with the sessions' tokens, the system bus, the resolver or the journal. No network
     (``PrivateNetwork``), no workspace (the sessions' directories and the guest's sockets are inaccessible), its
     private ``/tmp`` as its only writable place (also its ``HOME``), the session's kernel and system-call hardening,
     the cgroup bounds of a session command (``sandbox.unit.RESOURCES``) and the
     run's time limit (``RuntimeMaxSec``). Its input on stdin is ``{run_id, task_id, started_at, last_ok_at, state}``.
  4. **Its output** (``checked``; stdout read in bytes and never held beyond ``OUTPUT_MAX + 1`` bytes - more stops
     the unit, ``bounds`` - and decoded as strict UTF-8; stderr is discarded; the unit is stopped after every run):
     one JSON object ``{"hits": [{key, severity, text, data?}], "state"?, "note"?}``
     within the bounds of the contract; anything else - a non-zero exit (``exit_nonzero``), output that is no such
     object (``output_invalid``), a bound broken (``bounds``), a unit that could not start (``start_failed``) - is an
     error of the run, and the time limit passed is ``timeout``.
  5. **The report**: outcome, error code, times, the operations, and for ``ok`` the hits with their ``digest`` and
     ``fingerprint`` (``digest``, ``fingerprint``: the HMACs of ADR-940 section 5 under the check's key salt), the new
     state and the note. The runner seals the content and carries the digests to the hub.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import os
import selectors
import shutil
import socket
import stat
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, cast

from agent_guest import files
from agent_guest.clock import iso_ms, uuid7
from agent_guest.sandbox import unit
from agent_guest.state import Session

USER_PREFIX = "mon"
"""The dynamic user of a run is ``mon`` and 28 hex digits of the run ID's SHA-256 (31 characters, a valid name)."""
RUN_ROOT = "/run/agent-monitor"
SHM = "TemporaryFileSystem=/dev/shm:rw,nosuid,nodev,noexec,mode=1777,size=64M"
"""The check's own ``/dev/shm``: without it ``PrivateDevices`` leaves the guest's ``/dev/shm`` (and every file any
account wrote there) visible in the unit."""
SCRIPT_MAX = 262_144
MAX_HITS = 50
KEY_MAX = 200
TEXT_MAX = 500
NOTE_MAX = 500
DATA_MAX = 8_192
STATE_MAX = 262_144
OUTPUT_MAX = 4 * 1024 * 1024
LINE_MAX = 1024 * 1024
SEVERITIES = ("info", "warn", "critical")
DOOR_TYPES = frozenset({"dfx.debug", "loki.query"})
WAIT_STEP_SECONDS = 25.0
GRACE_SECONDS = 10.0
"""How long past its time limit the guest waits for the unit to end before it stops it."""
SYSTEM_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"}
HELPER_DIR = str(Path(__file__).resolve().parent / "monitorkit")
"""The directory of ``agent_monitor.py``, the helper a Python check imports (on its ``PYTHONPATH``)."""
INTERPRETERS = {"python3": ("/usr/bin/python3", "check.py"), "node": ("/opt/node/bin/node", "check.js")}
INTERPRETERS["bash"] = ("/usr/bin/bash", "check.sh")
SOCKET_NAME = "door.sock"
NOT_ALLOWED = "Only dfx.debug and loki.query are open to a monitor's check."
NOT_A_REQUEST = 'A request is one JSON object per line: {"type": ..., "params": {...}}.'
NO_ANSWER = "The platform did not answer within the run's time."
DOOR_CALLS = 4
"""Connections the door serves at once; one more is answered `limit_exceeded` and closed (each is a thread of the
root guest process)."""
TOO_MANY = f"At most {DOOR_CALLS} connections to the door at once."
READ_CHUNK = 65_536


class RunError(Exception):
    """A run that is no success; ``code`` is its error code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# -- the check's file ----------------------------------------------------------------------------------------------


def read_check(session: Session, path: str) -> bytes:
    """The file of a check in the session's workspace (module docstring)."""
    parts = files.segments(path)
    root = files.open_workspace(session)
    try:
        parent = files.walk(root, parts[:-1])
    finally:
        os.close(root)
    try:
        try:
            fd = os.open(parts[-1], files.READ_FLAGS, dir_fd=parent)
        except FileNotFoundError:
            raise files.FilesError("not_found") from None
        except OSError:
            raise files.FilesError("path_invalid") from None
    finally:
        os.close(parent)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise files.FilesError("path_invalid")
    with os.fdopen(fd, "rb") as handle:
        data = handle.read(SCRIPT_MAX + 1)
    if not data:
        raise files.FilesError("not_found")
    if len(data) > SCRIPT_MAX:
        raise files.FilesError("size_exceeded")
    return data


# -- digests and bounds ----------------------------------------------------------------------------------------------


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def digest(salt: bytes, key: str) -> str:
    """``b64u(HMAC-SHA-256(salt, "monitor-key\\0" || key))`` (ADR-940 section 5)."""
    return _b64u(hmac.new(salt, b"monitor-key\x00" + key.encode("utf-8"), hashlib.sha256).digest())


def fingerprint(salt: bytes, key: str, severity: str, text: str) -> str:
    """``b64u(HMAC-SHA-256(salt, "monitor-hit\\0" || key || "\\0" || severity || "\\0" || text))``."""
    message = b"monitor-hit\x00" + b"\x00".join(part.encode("utf-8") for part in (key, severity, text))
    return _b64u(hmac.new(salt, message, hashlib.sha256).digest())


def _size(value: Any) -> int:
    return len(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


def _text(value: Any, low: int, high: int) -> bool:
    return isinstance(value, str) and low <= len(value) <= high


def _hit(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or not {"key", "severity", "text"} <= set(value) <= {
        "key",
        "severity",
        "text",
        "data",
    }:
        raise RunError("output_invalid")
    if not _text(value["key"], 1, KEY_MAX) or not _text(value["text"], 1, TEXT_MAX):
        raise RunError("bounds")
    if value["severity"] not in SEVERITIES or ("data" in value and _size(value["data"]) > DATA_MAX):
        raise RunError("bounds")
    return dict(value)


def checked(stdout: str) -> dict[str, Any]:
    """The check's output within the contract's bounds (module docstring, step 4)."""
    try:
        value = json.loads(stdout)
    except ValueError:
        raise RunError("output_invalid") from None
    if not isinstance(value, dict) or "hits" not in value or not set(value) <= {"hits", "state", "note"}:
        raise RunError("output_invalid")
    hits = value["hits"]
    if not isinstance(hits, list):
        raise RunError("output_invalid")
    if len(hits) > MAX_HITS:
        raise RunError("bounds")
    found = [_hit(item) for item in hits]
    if len({item["key"] for item in found}) != len(found):
        raise RunError("output_invalid")
    note = value.get("note")
    if note is not None and not _text(note, 0, NOTE_MAX):
        raise RunError("bounds")
    if _size(value.get("state")) > STATE_MAX:
        raise RunError("bounds")
    return {"hits": found, "state": value.get("state"), "note": note}


# -- the door --------------------------------------------------------------------------------------------------------

Ask = Callable[[str, dict[str, Any], float, Callable[[], None]], dict[str, Any]]
"""``ask(type, params, seconds, became)``: the session's answer to one operation, as the door hands it to the check;
``became()`` is called once the request is an operation of the session (a request the local check refuses never is,
so it is not counted)."""


def asker(context: Any, session_id: str, clock: Callable[[], float] = time.time) -> Ask:
    """The door's way into the session's operations (module docstring, step 2)."""
    from agent_guest.control_routes import pending  # noqa: PLC0415 - the routes import this module
    from agent_guest.mcp_tools.request_operation import local_check  # noqa: PLC0415 - as above

    def ask(op_type: str, params: dict[str, Any], seconds: float, became: Callable[[], None]) -> dict[str, Any]:
        refused = local_check(context.schemas, op_type, params)
        if refused is not None:
            return {"ok": False, "code": refused["code"], "message": refused["message"]}  # no operation: not counted
        now = clock()
        body = {
            "operation_id": uuid7(now),
            "type": op_type,
            "params": params,
            "requested_at": iso_ms(now),
            "local_check": "passed",
            pending.ORIGIN: "monitor",  # the runner names the mode's chooser as acting user (ADR-940 section 3)
        }
        created = pending.created(context, session_id, "operation", body)
        became()  # the request is an operation of the session now: it counts, whatever its answer
        deadline = time.monotonic() + seconds
        while True:
            step = min(max(deadline - time.monotonic(), 0.0), WAIT_STEP_SECONDS)
            answer = context.pending.wait(created["pending_id"], step, session_id)
            if answer is not None:
                return outcome(answer)
            if time.monotonic() >= deadline:
                return {"ok": False, "code": "timeout", "message": NO_ANSWER}

    return ask


def outcome(answer: Mapping[str, Any]) -> dict[str, Any]:
    """The door's answer of the runner's answer to an operation (as the session's tool reads it)."""
    if answer.get("status") == "error":
        error = answer.get("error") or {}
        return {"ok": False, "code": str(error.get("error", "unavailable")), "message": str(error.get("message", ""))}
    result = answer.get("result") or {}
    if result.get("status") in ("succeeded", "duplicate"):
        return {"ok": True, "result": result.get("result")}
    error = result.get("error") or {}
    code = error.get("code") or ("pending" if result.get("status") == "pending" else "upstream_error")
    return {"ok": False, "code": str(code), "message": str(error.get("message", ""))}


@dataclass
class Door:
    """The run's socket (module docstring, step 2): serves until ``close``."""

    path: str
    ask: Ask
    deadline: float
    operations: int = 0
    _server: socket.socket | None = None
    _threads: list[threading.Thread] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _slots: threading.BoundedSemaphore = field(default_factory=lambda: threading.BoundedSemaphore(DOOR_CALLS))

    def answer(self, line: bytes) -> dict[str, Any]:
        """The answer to one request line."""
        try:
            request = json.loads(line)
        except ValueError:
            request = None
        if (
            not isinstance(request, dict)
            or set(request) != {"type", "params"}
            or not isinstance(request["type"], str)
            or not isinstance(request["params"], dict)
        ):
            return {"ok": False, "code": "params_invalid", "message": NOT_A_REQUEST}
        if request["type"] not in DOOR_TYPES:
            return {"ok": False, "code": "rights_denied", "message": NOT_ALLOWED}
        return self.ask(request["type"], request["params"], max(self.deadline - time.monotonic(), 0.0), self._count)

    def _count(self) -> None:
        """One request became an operation of the session (the asker calls it once the pending call exists)."""
        with self._lock:
            self.operations += 1

    def serve(self, connection: socket.socket) -> None:
        """Answer the connection's requests until it ends; then its place is free again."""
        try:
            with connection, connection.makefile("rwb") as stream:
                while True:
                    line = stream.readline(LINE_MAX + 1)
                    if not line or len(line) > LINE_MAX:
                        return
                    stream.write(json.dumps(self.answer(line)).encode("utf-8") + b"\n")
                    stream.flush()
        finally:
            self._slots.release()

    @staticmethod
    def refuse(connection: socket.socket) -> None:
        """A connection beyond `DOOR_CALLS` at once: one answer `limit_exceeded`, then closed."""
        with connection, contextlib.suppress(OSError):
            connection.settimeout(1.0)
            connection.sendall(
                json.dumps({"ok": False, "code": "limit_exceeded", "message": TOO_MANY}).encode() + b"\n"
            )

    def start(self) -> None:
        """Listen on the socket; it is open to every user (the run's dynamic user is known only when its unit starts),
        and only the run's own unit reaches it: its directory is ``0755`` below the root-only ``RUN_ROOT``, bound into
        no other unit (module docstring, step 3)."""
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(self.path)
        os.chmod(self.path, 0o666)
        server.listen(8)
        server.settimeout(0.2)
        self._server = server
        thread = threading.Thread(target=self._accept, args=(server,), name="monitor-door", daemon=True)
        self._threads.append(thread)
        thread.start()

    def _accept(self, server: socket.socket) -> None:
        """Accept calls until the server is closed (`accept` then fails)."""
        while True:
            try:
                connection, _address = server.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            if not self._slots.acquire(blocking=False):
                self.refuse(connection)
                continue
            connection.settimeout(None)
            worker = threading.Thread(target=self.serve, args=(connection,), name="monitor-door-call", daemon=True)
            self._threads = [thread for thread in self._threads if thread.is_alive()]
            self._threads.append(worker)
            worker.start()

    def close(self) -> None:
        if self._server is not None:
            self._server.close()
        for thread in self._threads:
            thread.join(timeout=1.0)


# -- the sandbox -------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Order:
    """One run as the runner hands it over (``guest/session-monitor-run.request.json``)."""

    run_id: str
    task_id: str
    interpreter: str
    script: bytes
    salt: bytes
    last_ok_at: str | None
    state: Any
    timeout_s: int


def user_name(run_id: str) -> str:
    """The dynamic user of a run (``USER_PREFIX``): one per run, so no two runs share a UID."""
    return USER_PREFIX + hashlib.sha256(run_id.encode("utf-8")).hexdigest()[:28]


@dataclass(frozen=True)
class Finished:
    """A unit that ended by itself: its exit code and its output (at most ``OUTPUT_MAX`` bytes)."""

    returncode: int
    stdout: bytes


def _feed(stream: IO[bytes], data: bytes) -> None:
    """The run's input; a check that ends without reading it is no error."""
    with contextlib.suppress(OSError), stream:
        stream.write(data)


def _read(stream: IO[bytes], deadline: float) -> bytes:
    """The unit's output until it ends: ``RunError`` ``bounds`` beyond ``OUTPUT_MAX`` bytes, ``timeout`` at the
    deadline. Never more than ``OUTPUT_MAX + 1`` bytes are held."""
    found = bytearray()
    with selectors.DefaultSelector() as selector:
        selector.register(stream.fileno(), selectors.EVENT_READ)
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise RunError(TIMEOUT)
            if not selector.select(left):
                continue
            chunk = os.read(stream.fileno(), min(READ_CHUNK, OUTPUT_MAX + 1 - len(found)))
            if not chunk:
                return bytes(found)
            found += chunk
            if len(found) > OUTPUT_MAX:
                raise RunError("bounds")


@dataclass
class Sandbox:
    """The transient unit of a run (module docstring, step 3) and the place of its files."""

    root: str = RUN_ROOT
    run_command: Callable[..., subprocess.CompletedProcess[Any]] = subprocess.run
    spawn: Callable[..., subprocess.Popen[bytes]] = subprocess.Popen

    def environment(self, directory: str) -> dict[str, str]:
        """The environment of the program that starts the unit (the unit's own is in `command`)."""
        return dict(SYSTEM_ENV)

    def command(self, run_id: str, directory: str, interpreter: str, script: str, timeout_s: int) -> list[str]:
        """The ``systemd-run`` command line of a run's unit (module docstring, step 3). Its file system and kernel
        hardening is the session unit's wherever it applies (``sandbox.unit.properties``): the empty read-only ``/run``
        of ATS-03 / ADR-045 (``unit.EMPTY_RUN``) with only the run's own directory bound in - no transient unit file
        with another session's token, no system bus, no resolver, no journal - and the hidden sockets of SBX-02 no. 24
        (``unit.HIDDEN_RUN_SOCKETS``), the session's system-call filter, and in addition no network at all."""
        program, _name = INTERPRETERS[interpreter]
        properties = [
            "DynamicUser=yes",
            f"User={user_name(run_id)}",
            f"WorkingDirectory={directory}",
            "UMask=0077",
            # Filesystem
            "NoNewPrivileges=yes",
            "PrivateDevices=yes",
            # PrivateDevices binds the guest's own /dev/shm into the private /dev (measured on systemd 255): a check
            # gets one of its own instead, in RAM counted to its cgroup, as the transcription unit does (ADR-835).
            SHM,
            "PrivateTmp=yes",
            "ProtectSystem=strict",
            "ProtectHome=yes",
            unit.EMPTY_RUN,
            f"TemporaryFileSystem={self.root}:ro",
            f"BindReadOnlyPaths={directory}",
            f"InaccessiblePaths={unit.SESSIONS_ROOT} -/etc/agent-guest -/var/lib/agent-guest -/run/agent-guest",
            unit.HIDDEN_RUN_SOCKETS,
            # Kernel and processes
            "ProtectProc=invisible",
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
            "CapabilityBoundingSet=",
            "SystemCallArchitectures=native",
            # System calls
            "SystemCallFilter=@system-service",
            f"SystemCallFilter=~{unit.DENIED_SYSCALL_SETS}",
            f"SystemCallFilter=~{unit.REFUSED_SYSCALLS}",
            # Network: none (its own network namespace), Unix sockets only for the door
            "PrivateNetwork=yes",
            "RestrictAddressFamilies=AF_UNIX",
            *unit.RESOURCES,
            f"RuntimeMaxSec={timeout_s}",
        ]
        env = {
            **SYSTEM_ENV,
            "HOME": "/tmp",
            "AGENT_MONITOR_SOCKET": f"{directory}/{SOCKET_NAME}",
            "PYTHONPATH": HELPER_DIR,
        }
        argv = ["systemd-run", "--pipe", "--wait", "--collect", "--quiet", f"--unit=agent-monitor-{run_id}"]
        for prop in properties:
            argv += ["-p", prop]
        argv += [f"--setenv={key}={value}" for key, value in sorted(env.items())]
        return [*argv, "--", program, script]

    def prepare(self, order: Order) -> tuple[str, str]:
        """The run's directory and script, root's and readable (the run's user exists only in its unit), below the
        root-only ``RUN_ROOT`` (module docstring, steps 1 and 3)."""
        os.makedirs(self.root, mode=0o700, exist_ok=True)
        os.chmod(self.root, 0o700)
        directory = tempfile.mkdtemp(prefix=f"{order.run_id}-", dir=self.root)
        script = f"{directory}/{INTERPRETERS[order.interpreter][1]}"
        Path(script).write_bytes(order.script)
        os.chmod(script, 0o444)
        os.chmod(directory, 0o755)
        return directory, script

    def execute(self, order: Order, directory: str, script: str, stdin: bytes) -> Finished:
        """Start the unit, feed it its input and read its output in bytes, bounded in size and time (`_read`); the
        program that started it is killed whatever happens (`run` stops the unit itself)."""
        argv = self.command(order.run_id, directory, order.interpreter, script, order.timeout_s)
        deadline = time.monotonic() + order.timeout_s + GRACE_SECONDS
        process = self.spawn(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=self.environment(directory),
        )
        stdout = cast(IO[bytes], process.stdout)  # both are pipes (above)
        try:
            feeder = threading.Thread(
                target=_feed, args=(cast(IO[bytes], process.stdin), stdin), name="monitor-input", daemon=True
            )
            feeder.start()
            output = _read(stdout, deadline)
            try:
                code = process.wait(timeout=max(deadline - time.monotonic(), 0.0))
            except subprocess.TimeoutExpired:
                raise RunError(TIMEOUT) from None
            return Finished(code, output)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            stdout.close()

    def stop(self, run_id: str) -> None:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            self.run_command(["systemctl", "stop", f"agent-monitor-{run_id}.service"], capture_output=True, check=False)


# -- one run -----------------------------------------------------------------------------------------------------------


def _report(outcome_: str, code: str | None, started: float, ended: float, operations: int) -> dict[str, Any]:
    return {
        "outcome": outcome_,
        "error_code": code,
        "started_at": iso_ms(started),
        "ended_at": iso_ms(ended),
        "hits": [],
        "state": None,
        "note": None,
        "operations": operations,
    }


TIMEOUT = "timeout"


def _execute(order: Order, sandbox: Sandbox, directory: str, script: str, stdin: bytes) -> Finished:
    """The finished unit (`RunError` `timeout` when it outlasted its limit and the grace, `bounds` for output beyond
    `OUTPUT_MAX`, `start_failed`); the unit is stopped afterwards in every case (a no-op for one that ended)."""
    try:
        return sandbox.execute(order, directory, script, stdin)
    except (OSError, subprocess.SubprocessError):
        raise RunError("start_failed") from None
    finally:
        sandbox.stop(order.run_id)


def _evaluate(done: Finished, took: float, timeout_s: int) -> dict[str, Any]:
    """The checked output of a finished unit (module docstring, step 4); output that is no UTF-8 is
    `output_invalid`."""
    if took > timeout_s:
        raise RunError(TIMEOUT)
    if done.returncode != 0:
        raise RunError("exit_nonzero")
    try:
        text = done.stdout.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        raise RunError("output_invalid") from None
    return checked(text)


def run(order: Order, ask: Ask, sandbox: Sandbox, clock: Callable[[], float] = time.time) -> dict[str, Any]:
    """One run of the check (module docstring); the report."""
    started = clock()
    stdin = json.dumps(
        {
            "run_id": order.run_id,
            "task_id": order.task_id,
            "started_at": iso_ms(started),
            "last_ok_at": order.last_ok_at,
            "state": order.state,
        }
    ).encode("utf-8")
    directory, script = sandbox.prepare(order)
    door = Door(f"{directory}/{SOCKET_NAME}", ask, time.monotonic() + order.timeout_s)
    try:
        door.start()
        try:
            done = _execute(order, sandbox, directory, script, stdin)
            ended = clock()
            output = _evaluate(done, ended - started, order.timeout_s)
        except RunError as error:
            failed = TIMEOUT if error.code == TIMEOUT else "error"
            return _report(failed, error.code, started, clock(), door.operations)
    finally:
        door.close()
        shutil.rmtree(directory, ignore_errors=True)
    hits = [
        {
            **hit,
            "digest": digest(order.salt, hit["key"]),
            "fingerprint": fingerprint(order.salt, hit["key"], hit["severity"], hit["text"]),
        }
        for hit in output["hits"]
    ]
    report = _report("ok", None, started, ended, door.operations)
    report.update(hits=hits, state=output["state"], note=output["note"])
    return report
