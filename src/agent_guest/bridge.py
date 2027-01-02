"""The bridge of the hosted orchestrator's own computer: where its commands run (ADR-5552; 05-runner.md section 17).

The orchestrator's agent tool takes the requests of its person's bridge and answers them (account ``agent-orch``,
which holds the agent's key). It never carries a request out itself. Every operation runs in a transient unit of its
own under the account ``agent-bridge``:

* **Account.** ``agent-bridge``, a system account without login that is neither the tool's nor a session's. The
  control process creates it when the guest has none.
* **One work directory.** ``WORK_DIR``, a file system of its own of ``WORK_BYTES`` (an image file beside it, mounted
  by the control process), so it is limited in size, stays between the operations and is the only place an operation
  writes apart from a small ``/tmp`` in memory. It is also the unit's working and home directory.
* **Nothing else of the guest.** The rest of the file system is read-only (``ProtectSystem=strict``); the tool's
  state with the key, the tool itself, the sessions' directories, the guest's own directories and every socket below
  ``/run`` are not there (``hidden``, ``EMPTY_RUN``); other accounts' processes are not listed and cannot be traced;
  no shared IPC, no capability, no new privilege.
* **No network.** A network namespace of its own without an interface, and no socket family but UNIX. Network for the
  bridge is open work (ADR-4749 section 4).
* **Bounds.** Memory, tasks, CPU and a runtime a little above the operation's own timeout; the unit's end stops
  everything the operation started.

``LinuxBridge.run`` carries one operation out and returns its result or ``{"reason": ...}``
(``agent_guest.bridge_exec``, passed to the unit's interpreter as source, so the account needs no file of the guest).
``serve`` and ``stop`` start and end the tool's own polling (unit ``SERVE_UNIT``, account ``agent-orch``, without any
of the above opened to it); ``stop`` also ends every operation still running.
"""

from __future__ import annotations

import json
import os
import pwd
import subprocess
import threading
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_guest.sandbox import unit

ACCOUNT = "agent-bridge"
ROOT = "/var/lib/agent-bridge"
WORK_DIR = f"{ROOT}/work"
IMAGE = f"{ROOT}/work.img"
WORK_BYTES = 1024 * 1024 * 1024
"""The size of the work directory's file system: what the bridge's operations can keep at most."""
UNIT_PREFIX = "agent-bridge-"
SERVE_UNIT = "agent-orch-bridge"
TOOL_ACCOUNT = "agent-orch"
TOOL = "/opt/agent-orch/bin/agent-platform"
TOOL_STATE = "/var/lib/agent-orch"
PYTHON = "/usr/bin/python3"
NOLOGIN = "/usr/sbin/nologin"
SYSTEM_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"}
UNIT_ENV = (("LANG", "C.UTF-8"), ("PATH", "/usr/local/bin:/usr/bin:/bin"), ("TERM", "dumb"))
HIDDEN = (
    TOOL_STATE,
    "/opt/agent-orch",
    "/run/agent-orch",
    "/run/agent-guest",
    "/etc/agent-guest",
    "/var/lib/agent-guest",
)
"""What no operation of the bridge sees, beside the image of its work directory: the tool's state with the agent's
key, the tool, its sockets, and the guest's sockets, secrets and journal."""
TMP = "TemporaryFileSystem=/tmp:rw,noexec,nosuid,nodev,mode=1777,size=64M"
RESOURCES = ("MemoryMax=1G", "MemorySwapMax=256M", "CPUQuota=100%", "TasksMax=128")
MAX_TIMEOUT = 600
GRACE_SECONDS = 15
"""What the unit may run longer than the operation's timeout, and the call longer than the unit."""
MAX_ANSWER = 1024 * 1024
TYPES = ("host.exec", "host.file")
SOURCE = Path(__file__).with_name("bridge_exec.py")


class BridgeError(Exception):
    """The operation could not be carried out (``code`` of the control protocol: ``unavailable``,
    ``request_invalid``)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def unit_name(operation_id: str, prefix: str = UNIT_PREFIX) -> str:
    """The unit of one operation; ``request_invalid`` for anything but a canonical UUID."""
    try:
        parsed = uuid.UUID(operation_id)
    except (ValueError, TypeError, AttributeError):
        raise BridgeError("request_invalid") from None
    if str(parsed) != operation_id:
        raise BridgeError("request_invalid")
    return prefix + parsed.hex


def properties(
    timeout: int, *, account: str = ACCOUNT, work_dir: str = WORK_DIR, hidden: tuple[str, ...] = (*HIDDEN, IMAGE)
) -> list[str]:
    """The properties of an operation's unit (module docstring), in the order of ``sandbox.unit.properties``."""
    return [
        # Identity
        f"User={account}",
        f"Group={account}",
        f"WorkingDirectory={work_dir}",
        "UMask=0077",
        # Filesystem
        "NoNewPrivileges=yes",
        "ProtectSystem=strict",
        "ProtectHome=yes",
        "PrivateDevices=yes",
        "PrivateTmp=no",
        TMP,
        "TemporaryFileSystem=/var/tmp:ro,noexec,nosuid,nodev,mode=0755",
        f"TemporaryFileSystem={unit.SESSIONS_ROOT}:ro",
        unit.EMPTY_RUN,
        f"BindPaths={work_dir}",
        "InaccessiblePaths=" + " ".join(f"-{path}" for path in hidden),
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
        # Network: none
        "PrivateNetwork=yes",
        "RestrictAddressFamilies=AF_UNIX",
        "IPAddressDeny=any",
        # Resources
        *RESOURCES,
        f"RuntimeMaxSec={timeout + GRACE_SECONDS}",
    ]


def command(
    name: str,
    timeout: int,
    source: str,
    *,
    account: str = ACCOUNT,
    work_dir: str = WORK_DIR,
    hidden: tuple[str, ...] = (*HIDDEN, IMAGE),
) -> list[str]:
    """``systemd-run`` of one operation: the unit ``name`` (``unit_name``) with ``properties`` around the interpreter
    that runs ``source``."""
    argv = ["systemd-run", "--quiet", "--collect", "--pipe", "--wait", f"--unit={name}"]
    argv.append("--description=agent bridge operation")
    for prop in properties(timeout, account=account, work_dir=work_dir, hidden=hidden):
        argv += ["-p", prop]
    argv += [f"--setenv={key}={value}" for key, value in (*UNIT_ENV, ("HOME", work_dir))]
    return [*argv, "--", PYTHON, "-I", "-c", source]


def checked(document: Mapping[str, Any]) -> int:
    """The timeout of a well-formed operation document; ``request_invalid`` otherwise. The unit checks the rest."""
    if document.get("type") not in TYPES:
        raise BridgeError("request_invalid")
    if document["type"] == "host.file":
        return 30
    timeout = document.get("timeout_seconds")
    if type(timeout) is not int or not 1 <= timeout <= MAX_TIMEOUT:
        raise BridgeError("request_invalid")
    return timeout


@dataclass
class LinuxBridge:
    """The bridge's account, work directory and units on this guest (module docstring)."""

    relay_socket: str
    account: str = ACCOUNT
    root: str = ROOT
    work_bytes: int = WORK_BYTES
    hidden: tuple[str, ...] = HIDDEN
    tool: str = TOOL
    tool_account: str = TOOL_ACCOUNT
    tool_state: str = f"{TOOL_STATE}/state"
    unit_prefix: str = UNIT_PREFIX
    serve_unit: str = SERVE_UNIT
    run_command: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run
    _making: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    """Held while the account and the work directory are made: two operations never make them at once."""

    @property
    def work_dir(self) -> str:
        return f"{self.root}/work"

    @property
    def image(self) -> str:
        return f"{self.root}/work.img"

    def _call(self, argv: list[str]) -> int:
        try:
            done = self.run_command(argv, capture_output=True, text=True, check=False, env=SYSTEM_ENV)
        except (OSError, subprocess.SubprocessError):
            return -1
        return done.returncode

    def ensure(self) -> None:
        """The account and the mounted work directory; ``unavailable`` when either cannot be made."""
        try:
            pwd.getpwnam(self.account)
        except KeyError:
            self._call(["groupadd", "--system", self.account])
            made = ["useradd", "--system", "--gid", self.account, "--no-create-home", "--home-dir", self.work_dir]
            if self._call([*made, "--shell", NOLOGIN, self.account]) != 0:
                raise BridgeError("unavailable") from None
        try:
            os.makedirs(self.work_dir, mode=0o755, exist_ok=True)
            os.chmod(self.root, 0o755)
            if not os.path.ismount(self.work_dir):
                if not os.path.exists(self.image):
                    descriptor = os.open(self.image, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    try:
                        os.ftruncate(descriptor, self.work_bytes)
                    finally:
                        os.close(descriptor)
                    if self._call(["mkfs.ext4", "-q", "-F", "-m", "0", self.image]) != 0:
                        os.unlink(self.image)
                        raise BridgeError("unavailable")
                if self._call(["mount", "-o", "loop,nosuid,nodev", self.image, self.work_dir]) != 0:
                    raise BridgeError("unavailable")
            owner = pwd.getpwnam(self.account)
            os.chown(self.work_dir, owner.pw_uid, owner.pw_gid)
            os.chmod(self.work_dir, 0o700)
        except (OSError, KeyError):
            raise BridgeError("unavailable") from None

    def argv(self, operation_id: str, timeout: int) -> list[str]:
        return command(
            unit_name(operation_id, self.unit_prefix),
            timeout,
            SOURCE.read_text(encoding="utf-8"),
            account=self.account,
            work_dir=self.work_dir,
            hidden=(*self.hidden, self.image),
        )

    def run(self, operation_id: str, document: Mapping[str, Any]) -> dict[str, Any]:
        """One operation in its unit: the result or ``{"reason": ...}`` of ``bridge_exec``; ``unavailable`` when the
        unit could not run or answered nothing usable. The document goes in on standard input and is never an
        argument."""
        timeout = checked(document)
        argv = self.argv(operation_id, timeout)
        with self._making:
            self.ensure()
        try:
            done = self.run_command(
                argv,
                input=json.dumps(dict(document)),
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout + 2 * GRACE_SECONDS,
                env=SYSTEM_ENV,
            )
        except subprocess.TimeoutExpired:
            self._call(["systemctl", "stop", f"{unit_name(operation_id, self.unit_prefix)}.service"])
            raise BridgeError("unavailable") from None
        except (OSError, subprocess.SubprocessError):
            raise BridgeError("unavailable") from None
        if done.returncode != 0 or len(done.stdout) > MAX_ANSWER:
            raise BridgeError("unavailable")
        try:
            answer = json.loads(done.stdout)
        except ValueError:
            raise BridgeError("unavailable") from None
        if not isinstance(answer, dict):
            raise BridgeError("unavailable")
        return answer

    def serve(self) -> None:
        """Start the tool's polling (``agent-platform host on --respect-off``) as the tool's account: it serves while
        the hub holds the bridge on and ends by itself when it is switched off."""
        env = {**SYSTEM_ENV, "AGENT_PLATFORM_HOME": self.tool_state, "AGENT_PLATFORM_RELAY": self.relay_socket}
        argv = [
            "systemd-run",
            "--quiet",
            "--collect",
            f"--unit={self.serve_unit}",
            f"--uid={self.tool_account}",
            f"--gid={self.tool_account}",
            "--property=NoNewPrivileges=yes",
            "--property=UMask=0077",
            "--property=Restart=on-failure",
            *(f"--setenv={key}={value}" for key, value in env.items()),
            "--",
            self.tool,
            "host",
            "on",
            "--respect-off",
        ]
        with self._making:
            self.ensure()
        self._call(["systemctl", "stop", f"{self.serve_unit}.service"])
        if self._call(argv) != 0:
            raise BridgeError("unavailable")

    def stop(self) -> None:
        """End the polling and every operation still running; the work directory stays."""
        self._call(["systemctl", "stop", f"{self.serve_unit}.service", f"{self.unit_prefix}*.service"])
