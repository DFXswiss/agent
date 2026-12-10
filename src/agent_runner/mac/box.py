"""How the runner reaches a box of the stock (ADR-325 sections 1, 3 and 7; 17-dedicated-mac.md sections 4 and 5).

The box holds no platform key. The runner reaches it over SSH on the controller's private link as the controller
account `agentctl`, with the runner's own key (`<home>/mac/id_ed25519`, created by `agent-runner mac key`; only its
public half is on the box) and the box's host key pinned in `<home>/mac/known_hosts/<box>` (written at each
verification, only with the key the box held before or a key whose fingerprint the operator confirmed). Strict
host-key checking, no agent, no forwarding, batch mode.

- `BoxShell` runs one argv on the box (the `jobs.Shell` protocol, so `agent_runner.workvm.jobs` and `.sync` work on it
  unchanged): `workvm-job` of the box's bootstrap package speaks the protocol of the work VM's helper and runs every
  command as the allocation's account (`/var/db/agent-mac/account`).
- `SshControl` uses the box helper `/usr/local/sbin/agent-mac`: `probe` (one JSON line: `generation`, `accounts`,
  `workspace`, `helper`, `screen_local`), `account-add NAME` (`{"ok":true}`: a fresh administrator, `/workspace`
  owned by it), and reads the host key with `ssh-keyscan`. Every answer is untrusted: bounded, one closed JSON
  object, anything else is `mac_answer_invalid`.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import re
import shlex
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Protocol

from agent_runner import sealfile, spawner
from agent_runner.errors import RunnerError
from agent_runner.mac.records import Box
from agent_runner.workvm.jobs import ShellResult

CONTROL_USER = "agentctl"
HELPER = "/usr/local/sbin/agent-mac"
ANSWER_LIMIT = 64 * 1024
PROBE_TIMEOUT = 30.0
ACCOUNT_TIMEOUT = 120.0
KEYSCAN_TIMEOUT = 15.0
EXIT_TIMEOUT = 124
ACCOUNT_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
GENERATION_RE = re.compile(r"^[0-9a-f-]{8,64}$")
HOST_KEY_RE = re.compile(r"^ssh-ed25519 [A-Za-z0-9+/]{68}$")
FINGERPRINT_RE = re.compile(r"^SHA256:[A-Za-z0-9+/]{43}$")
MAX_ACCOUNTS = 64
CHUNK = 65536


class MacError(RunnerError):
    """A box that did not answer as expected (`mac_*`)."""


@dataclass(frozen=True)
class Probe:
    """What the box helper reports about the installation (17-dedicated-mac.md section 5)."""

    generation: str
    accounts: tuple[str, ...]
    workspace: bool
    helper: bool
    screen_local: bool
    """Screen Sharing reachable on the box's loopback only: no listener on another address, or the screen anchor in
    force."""


def ssh_argv(box: Box, key: Path, known_hosts: Path, argv: Sequence[str]) -> list[str]:
    """The `ssh` argv that runs `argv` on the box as the controller account (module docstring)."""
    return [
        "ssh",
        "-i",
        str(key),
        "-p",
        str(box.ssh_port),
        "-o",
        "BatchMode=yes",
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        f"UserKnownHostsFile={known_hosts}",
        "-o",
        "ForwardAgent=no",
        "-o",
        "ClearAllForwardings=yes",
        "-o",
        "ConnectTimeout=10",
        f"{CONTROL_USER}@{box.host}",
        "--",
        shlex.join(argv),
    ]


Spawn = Callable[[Sequence[str]], Awaitable[Any]]


async def spawn_process(argv: Sequence[str]) -> Any:
    """`argv` with stdin and stdout pipes through `agent_runner.spawner` (`posix_spawn`)."""
    return await spawner.start(
        argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
    )


@dataclass(frozen=True)
class BoxShell:
    """One argv on the box over SSH with bounded output, optional stdin (bytes or a file) and optional output into a
    file (the `jobs.Shell` protocol)."""

    box: Box
    key: Path
    known_hosts: Path
    spawn: Spawn = spawn_process

    def argv(self, argv: Sequence[str]) -> list[str]:
        return ssh_argv(self.box, self.key, self.known_hosts, argv)

    async def __call__(
        self,
        argv: Sequence[str],
        *,
        stdin: bytes | Path | None,
        timeout: float,
        limit: int,
        out: Path | BinaryIO | None = None,
    ) -> ShellResult:
        process = await self.spawn(self.argv(argv))
        try:
            return await asyncio.wait_for(_talk(process, stdin, limit, out), timeout)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()
            return ShellResult(EXIT_TIMEOUT, b"", False)


async def _talk(process: Any, stdin: bytes | Path | None, limit: int, out: Path | BinaryIO | None) -> ShellResult:
    feeder = asyncio.ensure_future(_feed(process, stdin))
    kept = bytearray()
    size, truncated = 0, False
    # a file the caller opened (`jobs.Shell`) is written through and stays open; a path is opened here, sealed below
    # a task's scratch directory (`sealfile`, ADR-776 section 2b), and closed below
    owned = isinstance(out, Path)
    sink = sealfile.open_write(out) if isinstance(out, Path) else out
    try:
        while chunk := await process.stdout.read(CHUNK):
            size += len(chunk)
            if size > limit:
                truncated = True
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                break
            if sink is not None:
                sink.write(chunk)
            else:
                kept += chunk
    finally:
        if sink is not None and owned:
            sink.close()
    returncode = await process.wait()
    await feeder
    return ShellResult(returncode, bytes(kept), truncated)


async def _feed(process: Any, stdin: bytes | Path | None) -> None:
    try:
        if isinstance(stdin, Path):
            with sealfile.open_read(stdin) as source:
                while chunk := source.read(CHUNK):
                    process.stdin.write(chunk)
                    await process.stdin.drain()
        elif stdin is not None:
            process.stdin.write(stdin)
            await process.stdin.drain()
        process.stdin.close()
    except (BrokenPipeError, ConnectionResetError):
        return


class Control(Protocol):
    """What the manager needs of a box beyond running jobs (a double in the tests)."""

    async def host_key(self, box: Box) -> str: ...

    async def probe(self, box: Box, host_key: str) -> Probe: ...

    async def add_account(self, box: Box, account: str) -> None: ...


def _json_object(result: ShellResult) -> dict[str, Any]:
    if result.returncode != 0 or result.truncated:
        raise MacError("mac_answer_invalid")
    try:
        found = json.loads(result.stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise MacError("mac_answer_invalid") from None
    if not isinstance(found, dict):
        raise MacError("mac_answer_invalid")
    return found


def parse_probe(result: ShellResult) -> Probe:
    """The `agent-mac probe` answer, checked against its closed shape."""
    found = _json_object(result)
    if set(found) != {"generation", "accounts", "workspace", "helper", "screen_local"}:
        raise MacError("mac_answer_invalid")
    generation, accounts = found["generation"], found["accounts"]
    if not isinstance(generation, str) or GENERATION_RE.fullmatch(generation) is None:
        raise MacError("mac_answer_invalid")
    if not isinstance(accounts, list) or len(accounts) > MAX_ACCOUNTS:
        raise MacError("mac_answer_invalid")
    if not all(isinstance(name, str) and ACCOUNT_RE.fullmatch(name) for name in accounts):
        raise MacError("mac_answer_invalid")
    if not all(isinstance(found[key], bool) for key in ("workspace", "helper", "screen_local")):
        raise MacError("mac_answer_invalid")
    return Probe(generation, tuple(sorted(accounts)), found["workspace"], found["helper"], found["screen_local"])


def parse_host_key(text: str) -> str:
    """The box's ed25519 host key from `ssh-keyscan -t ed25519` output (`<host> ssh-ed25519 <key>`)."""
    keys = sorted(
        {" ".join(line.split()[1:3]) for line in text.splitlines() if line.strip() and not line.startswith("#")}
    )
    if len(keys) != 1 or HOST_KEY_RE.fullmatch(keys[0]) is None:
        raise MacError("mac_host_key_invalid")
    return keys[0]


def fingerprint(host_key: str) -> str:
    """The SHA256 fingerprint of a host key as `ssh-keygen -lf` prints it (`SHA256:<base64 without padding>`)."""
    blob = base64.b64decode(host_key.split()[1])
    return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode("ascii").rstrip("=")


Run = Callable[[Sequence[str], float], Awaitable[tuple[int, str]]]


async def run_command(argv: Sequence[str], timeout: float) -> tuple[int, str]:
    """Exit code and stdout of a local command (1 and nothing when it cannot run or runs too long), started through
    `agent_runner.spawner` (`posix_spawn`)."""
    try:
        process = await spawner.start(
            argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
        )
    except OSError:
        return 1, ""
    try:
        stdout, _ = await asyncio.wait_for(process.communicate(), timeout)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        await process.wait()
        return EXIT_TIMEOUT, ""
    return int(process.returncode or 0), stdout[:ANSWER_LIMIT].decode("utf-8", errors="replace")


class SshControl:
    """`Control` over SSH (module docstring). `directory` holds the runner's key and the pinned host keys."""

    def __init__(self, directory: Path, run: Run = run_command, spawn: Spawn = spawn_process) -> None:
        self.directory = directory
        self.run = run
        self.spawn = spawn

    @property
    def key(self) -> Path:
        return self.directory / "id_ed25519"

    def known_hosts(self, box: Box) -> Path:
        return self.directory / "known_hosts" / box.name

    def pin(self, box: Box, host_key: str) -> Path:
        """Write the box's pinned host key (the only key `ssh` accepts for it) and return its file."""
        path = self.known_hosts(box)
        path.parent.mkdir(parents=True, exist_ok=True)
        host = box.host if box.ssh_port == 22 else f"[{box.host}]:{box.ssh_port}"
        path.write_text(f"{host} {host_key}\n", encoding="utf-8")
        return path

    def shell(self, box: Box) -> BoxShell:
        return BoxShell(box, self.key, self.known_hosts(box), self.spawn)

    async def host_key(self, box: Box) -> str:
        code, out = await self.run(
            ["ssh-keyscan", "-T", "10", "-t", "ed25519", "-p", str(box.ssh_port), box.host], KEYSCAN_TIMEOUT
        )
        if code != 0:
            raise MacError("mac_unreachable")
        return parse_host_key(out)

    async def probe(self, box: Box, host_key: str) -> Probe:
        self.pin(box, host_key)
        shell = self.shell(box)
        return parse_probe(
            await shell(["sudo", "-n", HELPER, "probe"], stdin=None, timeout=PROBE_TIMEOUT, limit=ANSWER_LIMIT)
        )

    async def add_account(self, box: Box, account: str) -> None:
        if ACCOUNT_RE.fullmatch(account) is None:
            raise ValueError(account)
        shell = self.shell(box)
        result = await shell(
            ["sudo", "-n", HELPER, "account-add", account], stdin=None, timeout=ACCOUNT_TIMEOUT, limit=ANSWER_LIMIT
        )
        if _json_object(result) != {"ok": True}:
            raise MacError("mac_answer_invalid")
