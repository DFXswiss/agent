"""`agent-platform host ...`: the laptop bridge of the owner's agent tool (ADR-904 section 4, stages S4a and S4b;
11-agent-access section 8.4).

The bridge answers the operations `host.exec`, `host.file`, `host.applescript` and `host.browser.*` (`hostchrome`) of
the owner's own tasks while the owner lets it. It is
no execution device: it holds no platform key, runs no VM and decides nothing the hub decides - the hub admits every
use (the owner's task, released to a workgroup of the owner's private organization where the owner alone writes,
running on an own device of that organization, ADR-904 decisions 5 and 13). What the bridge adds is the owner's own gate
(`hostgate`), which lives on the laptop on purpose.

- `host on [--once]`: switch the bridge on at the hub and serve (`serve`): poll the hub (`POST /v1/me/host/poll`, held
  by the hub; `relay: true`), take a request with the parameters the session's device sealed for it (`relayed`; the
  hub hands them over from its memory and stores no file contents, owner decision of 2026-12-12), check them against
  the stored form in the session's sealed `operation.params` event (verified as the session device's,
  `eventio.open_item`), refuse what the gate refuses, ask the owner unless a standing permission covers it, carry it
  out in the owner's account and answer with the result sealed under the workgroup key (kind `host.answer`, the hub
  passes it to the session's device from its memory) or with a reason of a closed list (no laptop text passes the
  hub). It runs until `host off` (or the hub reports the bridge off); `--once` serves one poll (for a check).
  Requests are carried out one after another. A LaunchAgent in the owner's login session runs it with
  `--respect-off` (the guide), which never switches the bridge on: it serves only while the hub holds it on and no
  `host off` stopped it, and stays off while the hub cannot be asked (`hub_holds_on`).
- `host off`: switch the bridge off at the hub and stop a running bridge at once (the marker `host.off`).
- `host status`: the hub's view (switch, last seen, connected, releases) and the laptop's gate.
- `host release --wg <id> [--off]`: release the bridge to a workgroup or take it back.
- `host confirm on|off`: the confirmation per operation (on by default).
- `host allow --task <id> --category shell|files|applescript|browser --minutes <n>` and `host revoke [--task <id>]`:
  standing permissions.

`host.exec` runs `/bin/sh -c <command>` in the working directory (default the home directory), with standard input,
a timeout (default 60 s) and each output stream kept to its first
`MAX_OUTPUT` bytes (`MAX_ANSWER_BYTES` for the whole sealed answer). `host.applescript` runs an AppleScript of at most
`MAX_SCRIPT` characters with `osascript` (`run_script`), with the same timeout, output and stopping; the question
shows the whole script, line by line. `host.file` reads or writes one file of at most
`MAX_FILE` bytes of a regular file. Paths are absolute or start with `~/`. `host.browser.*` drives a tab of its own in
the owner's Chrome through the developer protocol the owner opened on this computer's loopback (`hostchrome`).

The bridge waits for a command until it has ended and closed its output, never past the timeout or a switch off: then
it stops the command's process group, every descendant it saw (also one that left the group with `setsid`) and, on
Linux, every process still holding the output pipes (`Family`). On macOS a process that left the group and its parent
within one `hostgate.STEP` is not found; it can no longer hold the bridge, which stops reading at once.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import re
import select
import signal
import stat
import subprocess
import time
import unicodedata
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import IO, Any, cast

from agent_platform import eventio, hostchrome, hostgate, hostorder, refusals
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError, unanswered
from agent_platform.hub import AgentClient
from agent_platform.relay import GuestRefused, guest_op, relay_path
from agent_platform.state import Home
from agent_runner.crypto.encoding import b64u_decode, parse_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.event import check_header, open_event
from agent_runner.crypto.ids import is_uuid7
from agent_runner.operations import contentfree

MAX_OUTPUT = 65536
"""Bytes kept of each output stream of a command (`result_host_exec`)."""
MAX_FILE = 131072
"""Bytes of a file `host.file` reads or writes at once (`result_host_file`)."""
MAX_ANSWER_BYTES = 200 * 1024
"""Bytes of the sealed answer's body, below the 256 KiB of an event's ciphertext (04-crypto.md section 4.3)."""
DEFAULT_TIMEOUT = 60
MAX_PARAMS_AGE = timedelta(minutes=15)
"""The oldest `operation.params` event the bridge runs: a request lives at most `wait_seconds` (300 s) plus 30 s at
the hub before the bridge takes it, so an older one is a replay."""
MAX_SKEW = timedelta(minutes=5)
"""How far a device's signing time may lie ahead of this computer's clock."""
PREVIEW = 2000
"""Characters of standard input or file content the question shows (its size is always shown)."""
SECRET_ENVIRONMENT = ("AGENT_PLATFORM_", "AGENT_HUB_")
"""Prefixes of the agent tool's own variables (its recovery code, keys and settings): never in a command's
environment."""
TYPES = ("host.exec", "host.file", "host.applescript", *hostgate.BROWSER_TYPES)
ANSWER_KIND = "host.answer"
PARAMS_KIND = "host.params"
SHELL = "/bin/sh"
OSASCRIPT = hostgate.OSASCRIPT
"""The program that runs an AppleScript (`host.applescript`); tests put a double in its place."""
MAX_SCRIPT = 8192
"""Characters of an AppleScript (`params_host_applescript`), as many as a `host.exec` command: the owner's question
shows the whole script."""
PROC = "/proc"
"""Where Linux lists its processes (`processes`, `pipe_holders`); on macOS `ps` lists them."""


class Refusal(Exception):
    """A request the bridge answers with a reason of the closed list (`service.BRIDGE_REASONS` of the hub)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _now() -> datetime:
    return datetime.now(UTC)


def expand(path: str, home: Path) -> Path:
    """An absolute path or one below the home directory (`~/`); `invalid` otherwise."""
    if path.startswith("~/"):
        return home / path[2:]
    if path.startswith("/") and "\x00" not in path:
        return Path(path)
    raise Refusal("invalid")


# --- reading the request ---------------------------------------------------------------------------------------------


def _signed_at(text: object) -> datetime | None:
    try:
        return datetime.strptime(str(text), "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)
    except ValueError:
        return None


def relayed(account: Account, request: Mapping[str, Any]) -> dict[str, Any]:
    """The whole parameters the session's device sealed for this request (`request["params"]`, kind `PARAMS_KIND`,
    which the hub hands over from its memory and never stores): the header names this request's organization,
    workgroup, task, session and operation, its author is the request's device - a principal of the organization at
    the header's `lh` and now -, the signature verifies under that device's key and the ciphertext opens with the
    workgroup key of the header's epoch; `unverified` otherwise. Reading the keys or the log from the hub that fails is
    `hub_error`."""
    sealed = request.get("params")
    org, wg = str(request["org_id"]), str(request["wg_id"])
    try:
        header = check_header(sealed.get("header") if isinstance(sealed, Mapping) else None)
        expected = {
            "org": org,
            "scope": "wg",
            "scope_id": wg,
            "wg": wg,
            "task": request["task_id"],
            "session": request["session_id"],
            "kind": PARAMS_KIND,
            "ref": request["operation_id"],
            "author": request["device_id"],
        }
        if any(header[name] != value for name, value in expected.items()):
            raise Refusal("unverified")
        log, ring = account.org_log(org), account.keys(org)
        lh = cast(int, header["lh"])
        if lh > log.head.seq:  # signed after the log this computer holds: read the log again (as `reader.settle`)
            account.forget(org)
            log = account.org_log(org)
        signer = log.state_at(lh).principals.get(str(header["author"])) if lh <= log.head.seq else None
        key = ring.get(("wg", wg, cast(int, header["epoch"])))
        if signer is None or str(header["author"]) not in log.state.principals or key is None:
            raise Refusal("unverified")
        body = parse_json(open_event(key, cast(Mapping[str, Any], sealed), b64u_decode(signer.sig)))
    except PlatformError:
        raise Refusal("hub_error") from None
    except (CryptoError, KeyError, TypeError, ValueError):
        raise Refusal("unverified") from None
    if (
        not isinstance(body, dict)
        or body.get("operation_id") != request["operation_id"]
        or body.get("type") != request["type"]
        or not isinstance(body.get("params"), dict)
    ):
        raise Refusal("unverified")
    return dict(body["params"])


def params_of(account: Account, request: Mapping[str, Any], now: datetime | None = None) -> dict[str, Any]:
    """The parameters of the request's operation: the whole parameters the device sealed for this request (`relayed`),
    run only when their stored form (`agent_runner.operations.contentfree.params`: sizes and SHA-256 instead of a
    standard input or a content, the program name with the command's size, SHA-256 and line count) is exactly the
    `params` of the operation's sealed `operation.params` event, verified as the session device's (`unverified` when
    there is none, it does not verify, it names another operation or type, the forms differ, or the device signed it
    more than `MAX_PARAMS_AGE` ago or more than `MAX_SKEW` ahead of this computer's clock: an old operation handed over
    again is never run). The hub stores no file contents (owner decision of 2026-12-12), so the event alone no longer
    carries them. A failure to ask the hub - out of reach, a server error, the rate limit, a refusal or an answer that
    does not verify, while reading the events or the keys and logs that open them - is no verdict on the parameters:
    `hub_error` (Review 2 of #998 at 4652180, defect 3), and the session learns it at once."""
    moment = _now() if now is None else now
    org, wg = str(request["org_id"]), str(request["wg_id"])
    whole = relayed(account, request)
    query = {"kinds": "operation.params", "session": str(request["session_id"]), "ref": str(request["operation_id"])}
    try:
        items, _last = eventio.pull(account, wg, query)
    except PlatformError:
        raise Refusal("hub_error") from None
    for item in items:
        try:
            opened = eventio.open_item(account, org, ("wg", wg), item, str(request["device_id"]))
        except PlatformError:
            raise Refusal("hub_error") from None
        if opened is None:
            continue
        body = opened.get("body")
        if (
            isinstance(body, dict)
            and opened["task"] == request["task_id"]
            and body.get("operation_id") == request["operation_id"]
            and body.get("type") == request["type"]
            and isinstance(body.get("params"), dict)
        ):
            signed = _signed_at(opened.get("ts"))
            if signed is None or not moment - MAX_PARAMS_AGE <= signed <= moment + MAX_SKEW:
                raise Refusal("unverified")
            if body["params"] != contentfree.params(str(request["type"]), whole):
                raise Refusal("unverified")
            return whole
    raise Refusal("unverified")


def _int(params: Mapping[str, Any], name: str, low: int, high: int, default: int) -> int:
    value = params.get(name, default)
    if type(value) is not int or not low <= value <= high:
        raise Refusal("invalid")
    return value


def _text(params: Mapping[str, Any], name: str, high: int, default: str | None = None) -> str | None:
    value = params.get(name, default)
    if value is not None and (not isinstance(value, str) or len(value) > high):
        raise Refusal("invalid")
    return value


# --- carrying it out -------------------------------------------------------------------------------------------------


def _keep(kept: bytearray, counted: list[int], chunk: bytes) -> None:
    """Keep the first `MAX_OUTPUT` bytes of a stream and count all of them."""
    counted[0] += len(chunk)
    room = MAX_OUTPUT - len(kept)
    if room > 0:
        kept.extend(chunk[:room])


def processes() -> dict[int, tuple[int, str]]:
    """Every process of this computer as `{pid: (parent pid, start)}` - from `PROC` where it exists (Linux), else
    from `ps` (macOS); `start` tells a process from a later one with the same number."""
    found: dict[int, tuple[int, str]] = {}
    if Path(PROC).is_dir():
        for entry in os.scandir(PROC):
            if entry.name.isdigit():
                with contextlib.suppress(OSError, IndexError, ValueError):
                    fields = Path(entry.path, "stat").read_text().rsplit(")", 1)[1].split()
                    found[int(entry.name)] = (int(fields[1]), fields[19])
        return found
    listed = subprocess.run(
        ["ps", "-A", "-o", "pid=", "-o", "ppid=", "-o", "lstart="], capture_output=True, text=True, check=False
    )
    for line in listed.stdout.splitlines():
        with contextlib.suppress(ValueError):
            pid, parent, start = line.split(None, 2)
            found[int(pid)] = (int(parent), start.strip())
    return found


def pipe_holders(inodes: set[int]) -> set[int]:
    """The processes other than this one that hold one of the pipes `inodes` (Linux: `PROC/<pid>/fd`; elsewhere none
    are found - the bridge still never waits for them)."""
    holders: set[int] = set()
    if not Path(PROC).is_dir():
        return holders
    links = {f"pipe:[{inode}]" for inode in inodes}
    for entry in os.scandir(PROC):
        if entry.name.isdigit() and int(entry.name) != os.getpid():
            with contextlib.suppress(OSError):
                if any(os.readlink(fd.path) in links for fd in os.scandir(Path(entry.path, "fd"))):
                    holders.add(int(entry.name))
    return holders


class Family:
    """The processes a command started: its process group and every descendant seen at a look (`look`, each `STEP`
    while it runs) - also one that left the group with `setsid` - so a timeout or a switch off stops them all (`stop`),
    together with every process still holding the command's output pipes."""

    def __init__(self, root: int, inodes: set[int]) -> None:
        self.root = root
        self.inodes = inodes
        self.seen: dict[int, str] = {}

    def look(self) -> dict[int, tuple[int, str]]:
        table = processes()
        family = {self.root, *self.seen}
        grown = True
        while grown:
            grown = False
            for pid, (parent, start) in table.items():
                if parent in family and pid not in family:
                    family.add(pid)
                    self.seen[pid] = start
                    grown = True
        return table

    def stop(self) -> None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(self.root, signal.SIGKILL)
        table = self.look()
        doomed = {pid for pid, start in self.seen.items() if pid in table and table[pid][1] == start}
        for pid in doomed | pipe_holders(self.inodes):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)


def environment(environ: Mapping[str, str]) -> dict[str, str]:
    """The command's environment: this process's without the agent tool's own variables (`SECRET_ENVIRONMENT`)."""
    return {name: value for name, value in environ.items() if not name.startswith(SECRET_ENVIRONMENT)}


def run_command(
    home: Home, params: Mapping[str, Any], user_home: Path, watch: hostgate.OffWatch | None = None
) -> dict[str, Any]:
    """`host.exec` in the owner's account (module docstring); `off` when the bridge was switched off meanwhile - on
    this computer or at the hub (`watch`), also right before the command would start."""
    watch = watch or hostgate.OffWatch(home)
    command = _text(params, "command", 8192)
    if not command or "\x00" in command:
        raise Refusal("invalid")
    if hostgate.refused_command(command):
        raise Refusal("refused_tool")
    cwd = expand(str(_text(params, "cwd", 1024, "~/")), user_home)
    timeout = _int(params, "timeout_seconds", 1, 600, DEFAULT_TIMEOUT)
    stdin = (_text(params, "stdin", 65536) or "").encode()
    _require_dir(cwd)
    return _execute([SHELL, "-c", command], cwd, stdin, timeout, watch)


def run_script(
    home: Home, params: Mapping[str, Any], user_home: Path, watch: hostgate.OffWatch | None = None
) -> dict[str, Any]:
    """`host.applescript` in the owner's account (ADR-904 stage S4b): `OSASCRIPT` reads the script from its standard
    input - never from a file or an argument - in the home directory, with the same timeout, bounded output, off
    watch and stopping as `host.exec` (`_execute`). The script is refused before it runs when it reaches the keychain,
    a hardware key or a credential tool (`hostgate.refused_script`, best effort). A computer without `OSASCRIPT` (no
    macOS) answers `failed`."""
    watch = watch or hostgate.OffWatch(home)
    script = _text(params, "script", MAX_SCRIPT)
    if not script or "\x00" in script:
        raise Refusal("invalid")
    if hostgate.refused_script(script):
        raise Refusal("refused_tool")
    timeout = _int(params, "timeout_seconds", 1, 600, DEFAULT_TIMEOUT)
    _require_dir(user_home)
    return _execute([OSASCRIPT], user_home, script.encode(), timeout, watch)


def _execute(argv: list[str], cwd: Path, stdin: bytes, timeout: int, watch: hostgate.OffWatch) -> dict[str, Any]:
    """Run `argv` in `cwd` with `stdin` (module docstring: one `select` loop, never past the timeout or a switch off,
    the whole family stopped); the result of `result_host_exec`."""
    if watch.off(now=True):
        raise Refusal(hostgate.OFF)
    started = time.monotonic()
    try:
        process = subprocess.Popen(
            argv,
            cwd=cwd,
            env=environment(os.environ),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
    except PermissionError:
        raise Refusal("no_permission") from None
    except OSError:
        raise Refusal("failed") from None
    run = _Run(process, stdin)
    how = "error"
    try:
        how = run.follow(watch, started + timeout)
    finally:
        # a command that ended by itself keeps what it left running without the output pipes (its own choice)
        run.end(stop=how != "ended")
    if how == hostgate.OFF:
        raise Refusal(hostgate.OFF)
    timed_out = how == "timeout"
    code = process.returncode
    return {
        "exit_code": None if timed_out or code < 0 else code,
        "stdout": run.out.decode("utf-8", errors="replace"),
        "stderr": run.err.decode("utf-8", errors="replace"),
        "stdout_bytes": run.counts[0][0],
        "stderr_bytes": run.counts[1][0],
        "truncated": run.counts[0][0] > len(run.out) or run.counts[1][0] > len(run.err),
        "timed_out": timed_out,
        "duration_ms": int((time.monotonic() - started) * 1000),
    }


class _Run:
    """A command's pipes while the bridge follows it (`run_command`): its output read and kept, its standard input fed
    as the pipe takes it, without ever blocking."""

    def __init__(self, process: subprocess.Popen[bytes], stdin: bytes) -> None:
        self.process = process
        self.pipes = cast(tuple[IO[bytes], IO[bytes], IO[bytes]], (process.stdin, process.stdout, process.stderr))
        self.out, self.err, self.counts = bytearray(), bytearray(), ([0], [0])
        self.streams = {
            self.pipes[1].fileno(): (self.out, self.counts[0]),
            self.pipes[2].fileno(): (self.err, self.counts[1]),
        }
        self.family = Family(process.pid, {os.fstat(fd).st_ino for fd in self.streams})
        self.feed: int | None = self.pipes[0].fileno()
        os.set_blocking(self.feed, False)
        self.pending = memoryview(stdin)

    def follow(self, watch: hostgate.OffWatch, deadline: float) -> str:
        """Until the command has ended and closed its output - also output a background process of it still holds -
        but never past the deadline or a switch off (Review 2 of #998, defect 1): `ended`, `timeout` or `off`."""
        while self.streams or self.process.poll() is None:
            if self.feed is not None and not self.pending:
                self.pipes[0].close()
                self.feed = None
            if watch.off():
                return hostgate.OFF
            if time.monotonic() > deadline:
                return "timeout"
            self.family.look()
            self._step()
        return "ended"

    def _step(self) -> None:
        writes = [] if self.feed is None else [self.feed]
        readable, writable, _ = select.select(list(self.streams), writes, [], hostgate.STEP)
        for fd in readable:
            chunk = os.read(fd, 65536)
            if chunk:
                _keep(*self.streams[fd], chunk)
            else:
                del self.streams[fd]
        if writable:
            self.pending = hostgate.fed(cast(int, self.feed), self.pending)

    def end(self, *, stop: bool) -> None:
        if stop:
            self.family.stop()
            hostgate.stop(self.process)
        for pipe in self.pipes:
            pipe.close()


def _require_dir(path: Path) -> None:
    """The working directory exists as a directory: `not_found` otherwise, `no_permission`, and `invalid` for a path
    the system refuses (a name too long, Review 2 of #998, defect 4 - `Path.is_dir` raises that on Python 3.12)."""
    try:
        found = os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        raise Refusal("not_found") from None
    except PermissionError:
        raise Refusal("no_permission") from None
    except OSError:
        raise Refusal("invalid") from None
    if not stat.S_ISDIR(found.st_mode):
        raise Refusal("not_found")


def file_operation(params: Mapping[str, Any], user_home: Path, state_dir: Path | None = None) -> dict[str, Any]:
    """`host.file` in the owner's account (module docstring). The path is resolved first (links and `..`), so a link or
    a `..` into a credential store or into the agent tool's state directory `state_dir` - the gate's own `host.json`
    among it - is refused like the store itself."""
    action = params.get("action")
    raw = _text(params, "path", 1024)
    encoding = _text(params, "encoding", 10, "utf8")
    if action not in ("read", "write") or not raw or encoding not in ("utf8", "base64"):
        raise Refusal("invalid")
    path = expand(raw, user_home)
    with contextlib.suppress(OSError):
        path = path.resolve()
    if hostgate.refused_path(path, user_home.resolve(), None if state_dir is None else state_dir.resolve()):
        raise Refusal("refused_tool")
    try:
        if action == "read":
            if "content" in params:
                raise Refusal("invalid")
            with _regular(path, os.O_RDONLY) as handle:
                data = handle.read(MAX_FILE + 1)
            if len(data) > MAX_FILE:
                raise Refusal("too_large")
            content = data.decode("utf-8", errors="replace") if encoding == "utf8" else base64.b64encode(data).decode()
            result = {"action": "read", "path": raw, "bytes": len(data), "content": content, "encoding": encoding}
            # every byte that is no UTF-8 becomes U+FFFD (3 bytes): the answer must still fit its seal (defect 3)
            if len(json.dumps(result, ensure_ascii=False).encode()) > MAX_ANSWER_BYTES:
                raise Refusal("too_large")
            return result
        text = _text(params, "content", 174764)
        if text is None:
            raise Refusal("invalid")
        try:
            data = text.encode() if encoding == "utf8" else base64.b64decode(text, validate=True)
        except ValueError:
            raise Refusal("invalid") from None
        if len(data) > MAX_FILE:
            raise Refusal("too_large")
        with _regular(path, os.O_WRONLY | os.O_CREAT) as handle:
            handle.truncate(0)
            handle.write(data)
        return {"action": "write", "path": raw, "bytes": len(data)}
    except FileNotFoundError:
        raise Refusal("not_found") from None
    except PermissionError:
        raise Refusal("no_permission") from None
    except OSError:
        raise Refusal("failed") from None


def _other_than_regular(path: Path) -> bool:
    """The path exists and is no regular file (checked before opening; the descriptor is checked again)."""
    try:
        return not stat.S_ISREG(os.stat(path).st_mode)
    except FileNotFoundError:
        return False


def _regular(path: Path, flags: int) -> IO[bytes]:
    """The path opened as a regular file; `invalid` for anything else - a FIFO, a device, a directory, a socket - which
    is never read or written (Review 2 of #998, defect 7: a FIFO blocked the bridge). Opened without blocking, then
    checked on the descriptor, so a FIFO is never waited for."""
    if _other_than_regular(path):
        raise Refusal("invalid")
    fd = os.open(path, flags | os.O_NONBLOCK, 0o666)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise Refusal("invalid")
    os.set_blocking(fd, True)
    return os.fdopen(fd, "rb" if flags == os.O_RDONLY else "wb")


def bounded(result: dict[str, Any]) -> dict[str, Any]:
    """A `host.exec` result whose JSON fits `MAX_ANSWER_BYTES`: the output streams are shortened until it fits (a
    stream of escaped control bytes grows up to six times), marked `truncated`."""
    while len(json.dumps(result, ensure_ascii=False).encode()) > MAX_ANSWER_BYTES:
        longer = "stdout" if len(result["stdout"]) >= len(result["stderr"]) else "stderr"
        result = {**result, longer: result[longer][: len(result[longer]) // 2], "truncated": True}
    return result


DEFAULT_IGNORABLE = (
    (0x00AD, 0x00AD),
    (0x034F, 0x034F),
    (0x061C, 0x061C),
    (0x115F, 0x1160),
    (0x17B4, 0x17B5),
    (0x180B, 0x180F),
    (0x200B, 0x200F),
    (0x202A, 0x202E),
    (0x2060, 0x206F),
    (0x3164, 0x3164),
    (0xFE00, 0xFE0F),
    (0xFEFF, 0xFEFF),
    (0xFFA0, 0xFFA0),
    (0xFFF0, 0xFFF8),
    (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A),
    (0xE0000, 0xE0FFF),
)
"""Unicode's `Default_Ignorable_Code_Point` (DerivedCoreProperties): drawn as nothing, also the Hangul fillers and
variation selectors whose category is a letter or a mark."""
BLANK = frozenset({0x2800})
"""Letter- or symbol-class characters drawn blank that are no default ignorable: the Braille blank."""
SPACE_RUN = 4
"""Plain spaces in a row from which a run is written as `\\u{20}*<count>` (a long run pushes a part out of sight)."""


def _hidden(char: str) -> bool:
    """A character a person would not see as itself (`visible`)."""
    point = ord(char)
    if point in BLANK or any(low <= point <= high for low, high in DEFAULT_IGNORABLE):
        return True
    return char != " " and unicodedata.category(char)[0] in "CZ"


def _escaped(char: str) -> str:
    if char == "\\":
        return "\\\\"
    if char in "\n\t\r":
        return {"\n": "\\n", "\t": "\\t", "\r": "\\r"}[char]
    return f"\\u{{{ord(char):04X}}}" if _hidden(char) else char


def visible(text: object) -> str:
    """`text` with every character a person would not see as itself escaped: control characters (also newline and
    tab), format characters (the bidirectional overrides and isolates, zero-width joiners), separators other than the
    plain space, private-use and unassigned ones, the default ignorable ones and blank letters (the Hangul fillers,
    the Braille blank), as `\\n`, `\\t`, `\\r` or `\\u{XXXX}`, the backslash doubled, and a run of `SPACE_RUN` or more
    plain spaces as `\\u{20}*<count>` - so what the owner reads is what runs, on one line per field."""
    found = []
    for run in re.finditer(r" +|[^ ]", str(text)):
        part = run.group()
        if part.startswith(" "):
            found.append(part if len(part) < SPACE_RUN else f"\\u{{20}}*{len(part)}")
        else:
            found.append(_escaped(part))
    return "".join(found)


def _block(label: str, value: object) -> str:
    """A field of the question: its size and, escaped, its first `PREVIEW` characters (the rest is named)."""
    text = str(value)
    shown = visible(text[:PREVIEW])
    rest = len(text) - PREVIEW
    more = f" ... and {rest} more characters not shown" if rest > 0 else ""
    return f"{label} ({len(text)} characters): {shown}{more}"


SCRIPT_MARK = "  | "
"""The start of each line of a script in the question: a script's own line can never look like another field."""


APPLESCRIPT_LINE_ENDS = re.compile("(\r\n|\r|\n)")
"""Where AppleScript ends a line: a line feed, a lone carriage return or both."""
JAVASCRIPT_LINE_ENDS = re.compile("(\r\n|\r|\n|\u2028|\u2029)")
"""Where JavaScript ends a line (ECMAScript LineTerminatorSequence): also a lone carriage return and the line and
paragraph separators U+2028 and U+2029, which end a `//` comment as a line feed does."""


def _script_lines(script: str, label: str = "Script", ends: re.Pattern[str] = APPLESCRIPT_LINE_ENDS) -> list[str]:
    """The whole script for the question (ADR-904 stage S4b: the owner sees everything that runs): its size, then each
    of its lines after `SCRIPT_MARK`, escaped (`visible`), and the line's end written out after it (`\\n`, `\\r`,
    `\\r\\n`, `\\u{2028}`, `\\u{2029}`). A line ends at every line terminator of the language (`ends`), so code after a
    line comment that a lone carriage return or a line separator ends stands on a marked line of its own, never inside
    the comment's line (Review 1 of #1044 at ff31704, defect 2); a backslash of the script itself is doubled, so a
    written-out end cannot be faked."""
    parts = ends.split(script)
    lines, terminators = parts[0::2], [*parts[1::2], ""]
    shown = [f"{label} ({len(script)} characters, {len(lines)} lines):"]
    shown.extend(SCRIPT_MARK + visible(line) + visible(end) for line, end in zip(lines, terminators, strict=True))
    return shown


BROWSER_ACTIONS = {
    "host.browser.navigate": "open a page in your Chrome (signed in as you).",
    "host.browser.snapshot": "read the page of its tab in your Chrome.",
    "host.browser.click": "click on the page of its tab in your Chrome (signed in as you).",
    "host.browser.type": "type into the page of its tab in your Chrome (signed in as you).",
    "host.browser.evaluate": "run JavaScript in the page of its tab in your Chrome (it reads what the page reads).",
    "host.browser.screenshot": "take a picture of the page of its tab in your Chrome.",
}


def _browser_lines(op_type: str, params: Mapping[str, Any], home: Home | None = None) -> list[str]:
    """The question of a `host.browser.*` operation: what it does and every parameter, escaped (`visible`); the
    expression of `evaluate` whole, line by line like a script; the address it first requests again when the bridge's
    tab has one kept (`hostchrome.reopening`, Review 1 pass 10 of #1044)."""
    lines = [BROWSER_ACTIONS[op_type]]
    again = None if home is None else hostchrome.reopening(home, op_type)
    if again is not None:
        lines.append(f"First it requests again the page the last operation showed: {visible(again)}")
    for name in ("url", "target", "wait_until", "clear", "submit", "full_page", "snapshot"):
        if name in params:
            lines.append(f"{name.replace('_', ' ').capitalize()}: {visible(params[name])}")
    if "text" in params:
        lines.append(_block("Text", params["text"]))
    if "expression" in params:
        lines.extend(_script_lines(str(params["expression"]), "JavaScript", JAVASCRIPT_LINE_ENDS))
    return lines


def describe(request: Mapping[str, Any], params: Mapping[str, Any], home: Home | None = None) -> str:
    """The question to the owner (only on the laptop): the task, the operation and everything it carries - the whole
    command, the working directory, the size and the start of standard input or of the content to write - with every
    invisible or control character escaped (`visible`), so nothing can hide behind padding or a reordered line."""
    lines = [f"A session of your task {visible(request['task_id'])} wants to"]
    if request["type"] == "host.exec":
        lines.append("run a command in your account.")
        lines.append(f"Command: {visible(params.get('command'))}")
        lines.append(f"Directory: {visible(params.get('cwd', '~/'))}")
        if "stdin" in params:
            lines.append(_block("Input", params["stdin"]))
    elif request["type"] == "host.applescript":
        lines.append("run an AppleScript in your account (it can control your apps).")
        lines.extend(_script_lines(str(params.get("script", ""))))
    elif request["type"] in hostgate.BROWSER_TYPES:
        lines.extend(_browser_lines(request["type"], params, home))
    elif params.get("action") == "write":
        lines.append(f"write the file {visible(params.get('path'))}.")
        lines.append(_block(f"Content ({visible(params.get('encoding', 'utf8'))})", params.get("content", "")))
    else:
        lines.append(f"read the file {visible(params.get('path'))}.")
    lines.append("Allow it?")
    return "\n".join(lines)


# --- the loop --------------------------------------------------------------------------------------------------------


def handle(
    account: Account,
    environ: Mapping[str, str],
    request: Mapping[str, Any],
    user_home: Path,
    trusted: frozenset[str] | None = None,
) -> str:
    """Carry out one request the bridge took and answer it; the outcome (`ok` or the reason). `trusted`: the agents
    whose entries of the gate count (`gate_orders`; None: the gate names no agent)."""
    home = account.home
    hosted = relay_path() is not None
    watch = hostgate.OffWatch(home, None if hosted else lambda: watched_hub_on(account))
    try:
        if request.get("type") not in TYPES:
            raise Refusal("invalid")
        moment = _now()  # one clock reading for the event's age and the record of handed operations
        params = params_of(account, request, moment)
        # recorded only once its parameters verified (a flood of made-up IDs records nothing) and before anything runs
        if not hostgate.first_hand_over(home, str(request["operation_id"]), moment):
            raise Refusal("unverified")  # a request handed over again never runs twice
        settings = hostgate.load(home)
        if _refused(request["type"], params):
            raise Refusal("refused_tool")
        if hosted:
            # the hosted orchestrator's own computer (ADR-5552): nobody sits there to be asked, the hub checked and
            # recorded the taking as the agent's own act and told the person, and the guest carries it out apart
            # from this account
            result = hosted_operation(request, params)
        else:
            permitted = hostgate.permitted(settings, str(request["task_id"]), request["type"], _now(), trusted)
            if hostgate.asks(settings, _now(), trusted) and not permitted:
                said = hostgate.ask(home, environ, describe(request, params, home), watch=watch)
                if said != hostgate.ALLOW:
                    raise Refusal(hostgate.OFF if said == hostgate.OFF else "denied")
            result = _carried_out(account, request, params, environ=environ, user_home=user_home, watch=watch)
    except Refusal as refusal:
        if refusal.reason != hostgate.OFF:
            _answer(account, request, {"reason": refusal.reason})
        return refusal.reason
    try:
        sealed = eventio.seal(
            account,
            str(request["org_id"]),
            ("wg", str(request["wg_id"])),
            ANSWER_KIND,
            result,
            wg=str(request["wg_id"]),
            task=str(request["task_id"]),
            session=str(request["session_id"]),
            ref=str(request["operation_id"]),
        )
    except Exception:
        # no key of the workgroup's current epoch on this laptop (or its rotation is owed), or a result the seal
        # refuses: the result cannot be sealed, and the session learns it at once
        _answer(account, request, {"reason": "failed"})
        return "failed"
    _answer(account, request, {"answer": sealed})
    return "ok"


def _refused(op_type: str, params: Mapping[str, Any]) -> bool:
    """Refused before the owner is asked (`hostgate`'s lists, best effort): a command or a script of a credential tool,
    a script that reaches the keychain or a hardware key; the carrying out checks again."""
    if op_type == "host.exec":
        return hostgate.refused_command(str(params.get("command", "")))
    if op_type == "host.applescript":
        return hostgate.refused_script(str(params.get("script", "")))
    return False


def _carried_out(
    account: Account,
    request: Mapping[str, Any],
    params: Mapping[str, Any],
    *,
    environ: Mapping[str, str],
    user_home: Path,
    watch: hostgate.OffWatch,
) -> dict[str, Any]:
    """The operation carried out after the gate let it pass: its result, or a `Refusal`."""
    home = account.home
    op_type = request["type"]
    if op_type == "host.exec":
        return bounded(run_command(home, params, user_home, watch))
    if op_type == "host.applescript":
        return bounded(run_script(home, params, user_home, watch))
    if op_type == "host.file":
        return file_operation(params, user_home, home.path)
    try:
        return hostchrome.operate(home, op_type, params, environ=environ, user_home=user_home, watch=watch)
    except hostchrome.Unavailable as refused:
        raise Refusal(refused.reason) from None


HOSTED_TYPES = ("host.exec", "host.file")
"""What the bridge of the hosted orchestrator's own computer carries out; an AppleScript or the person's Chrome is not
there (`failed`)."""
HOSTED_REASONS = frozenset({"invalid", "not_found", "no_permission", "too_large", "failed"})
HOSTED_WAIT = 50
"""Seconds the tool waits for the guest beyond the operation's own timeout (`agent_guest.bridge.GRACE_SECONDS`)."""
HOSTED_FILE_TIMEOUT = 30


def hosted_operation(request: Mapping[str, Any], params: Mapping[str, Any]) -> dict[str, Any]:
    """One operation on the hosted orchestrator's own computer (ADR-5552): this process, which holds the agent's key,
    carries nothing out. It hands the operation to the guest's control process (`relay.guest_op`, op `bridge.run`),
    which runs it in a unit and an account of its own with one work directory. The result as `_carried_out` gives it,
    or a `Refusal`: the unit's own reason, and `failed` for a guest that did not carry it out."""
    op_type = str(request["type"])
    if op_type not in HOSTED_TYPES:
        raise Refusal("failed")
    document: dict[str, Any] = {**params, "type": op_type}
    timeout = HOSTED_FILE_TIMEOUT
    if op_type == "host.exec":
        timeout = _int(params, "timeout_seconds", 1, 600, DEFAULT_TIMEOUT)
        document["timeout_seconds"] = timeout
    try:
        answer = guest_op(
            "bridge.run", {"operation_id": str(request["operation_id"]), "document": document}, timeout + HOSTED_WAIT
        )
    except GuestRefused:
        raise Refusal("failed") from None
    reason = answer.get("reason")
    if reason is not None:
        raise Refusal(reason if reason in HOSTED_REASONS else "failed")
    if op_type == "host.exec":
        if not isinstance(answer.get("stdout"), str) or not isinstance(answer.get("stderr"), str):
            raise Refusal("failed")
        return bounded(answer)
    if len(json.dumps(answer, ensure_ascii=False).encode()) > MAX_ANSWER_BYTES:
        raise Refusal("too_large")
    return answer


def _answer(account: Account, request: Mapping[str, Any], body: Mapping[str, Any]) -> None:
    answer = account.call(
        "POST",
        "/v1/me/host/answer",
        {"operation_id": request["operation_id"], "attempt": request["attempt"], **body},
    )
    if not isinstance(answer.get("recorded"), bool):
        raise unverified("response_invalid")


def unreachable(error: PlatformError) -> bool:
    """The hub could not be asked: no connection or no answer in time (`errors.unanswered`), a server error (5xx)
    or the key's rate limit (429, the hub's own pacing). Every other failure is an answer: a refusal (401/403,
    a revoked agent, a key the hub does not know, a denied device) or an answer that does not verify."""
    if unanswered(error):
        return True
    status = error.fields.get("status")
    limited = error.fields.get("hub_error") == "rate_limited"
    return error.code == "hub_refused" and isinstance(status, int) and (status >= 500 or limited)


def hub_on(account: Account, client: AgentClient | None = None) -> bool:
    """Whether the hub still holds the bridge switched on (asked with `client`, else the account's own). Only a hub out
    of reach (`unreachable`) counts as on - the command's own timeout and the local `host off` still end it; a refusal
    (a revoked agent, a denied device, 401/403) or an answer that does not verify counts as off, so the running command
    is stopped and the off marker written."""
    call = account.call if client is None else client.call
    try:
        return _view(call("GET", "/v1/me/host"))["enabled"] is True
    except PlatformError as error:
        return unreachable(error)


def watched_hub_on(account: Account) -> bool:
    """`hub_on` for the off watch, which asks from a thread of its own while the bridge answers and polls on the
    account's client: with a twin of that client (`AgentClient.twin`, an event loop of its own), closed afterwards -
    the two never share a loop (Review 1 of #998 at b02d17f, defect 1)."""
    client = account.client.twin()
    try:
        return hub_on(account, client)
    finally:
        client.close()


def switch(account: Account, enabled: bool) -> dict[str, Any]:
    """Switch the bridge at the hub; the hub's view."""
    return _view(account.call("PUT", "/v1/me/host", {"enabled": enabled}))


def _view(answer: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(answer.get("enabled"), bool) or not isinstance(answer.get("releases"), list):
        raise unverified("response_invalid")
    return dict(answer)


def hub_holds_on(account: Account, *, once: bool = False, sleep: Callable[[float], None] = time.sleep) -> bool:
    """The start of `host on --respect-off` (Review 2 of #998 at 4652180, defect 1), which never switches the bridge
    on: the off marker of this computer keeps it off; else the hub's switch decides (`GET /v1/me/host`) - off there,
    for example the owner's `host off` with the agent tool on another computer while this bridge did not run, writes
    the marker and keeps it off. It fails closed: while the hub is out of reach (`unreachable`) nothing is served and
    the hub is asked again after a pause (with `once` that is the command's failure); a refusal or an answer that does
    not verify writes the marker as well and is the command's failure."""
    home = account.home
    while not hostgate.is_off(home):
        try:
            enabled = _view(account.call("GET", "/v1/me/host"))["enabled"] is True
        except PlatformError as error:
            if not unreachable(error):
                hostgate.off_marker(home).touch(mode=0o600)
                raise
            if once:
                raise
            sleep(5.0)
            continue
        if not enabled:
            hostgate.off_marker(home).touch(mode=0o600)
        return enabled
    return False


@refusals.apart()  # the session of each request learns how it ended
def serve(
    account: Account,
    environ: Mapping[str, str],
    *,
    once: bool = False,
    respect_off: bool = False,
    user_home: Path | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """`host on` (module docstring): until the bridge is switched off; with `once` one poll. A person's `host on`
    ends an earlier `host off` and switches the bridge on at the hub; with `respect_off` (the LaunchAgent, which starts
    it again by itself) nothing is ever switched on: the bridge serves only while the hub holds it on (`hub_holds_on`)
    and stays off while the owner switched it off - here or at the hub with the agent tool on another computer. A poll
    the hub cannot answer (`unreachable`), or one that fails on this computer with an error that is no answer of the
    hub, is asked again after a pause; a poll the hub refuses switches the bridge off on this computer and ends it. No
    error of one request ends the bridge."""
    home = account.home
    home.ensure_dir()
    owner_home = user_home or Path.home()

    def close_tab() -> None:
        if relay_path() is None:  # the hosted orchestrator's computer has no Chrome of the person
            close_browser(home, environ, owner_home)

    close_tab()  # a tab left from an earlier run never runs on (defect A)
    if respect_off:
        if not hub_holds_on(account, once=once, sleep=sleep):
            return {"enabled": False, "stopped": "off", "handled": {}}
    else:
        with contextlib.suppress(FileNotFoundError):
            hostgate.off_marker(home).unlink()
        switch(account, True)
    handled: dict[str, int] = {}
    reason = "once"
    while True:
        if hostgate.is_off(home):
            reason = "off"
            close_tab()  # the bridge's tab and its popups end with it
            break
        found = _polled(account, once)
        if found is None:
            sleep(5.0)  # out of reach (the client waited out a rate limit already): ask again
            continue
        if found.get("enabled") is not True:
            # switched off at the hub (`host off` with the agent tool on another computer): off here as well, so a
            # LaunchAgent's restart with `--respect-off` does not serve again
            hostgate.off_marker(home).touch(mode=0o600)
            reason = "switched_off"
            close_tab()
            break
        trusted = gate_orders(account, found)  # before the request: a revoked agent's entries are gone by then
        request = found.get("request")
        if isinstance(request, dict) and _request_ok(request):
            try:
                outcome = handle(account, environ, request, owner_home, trusted)
            except PlatformError:
                if once:
                    raise
                outcome = "error"  # the answer did not reach the hub: the hub ends the request by its own time
            except Exception:
                # no single request ends the bridge (Review 2 of #998, defect 3); the session learns it failed
                with contextlib.suppress(Exception):
                    _answer(account, request, {"reason": "failed"})
                outcome = "error"
            handled[outcome] = handled.get(outcome, 0) + 1
        if once:
            break
    return {"enabled": not hostgate.is_off(home) and reason == "once", "stopped": reason, "handled": handled}


def _polled(account: Account, once: bool) -> dict[str, Any] | None:
    """One poll of `serve`: the hub's answer, or None when it is to be asked again after the pause - a hub out of
    reach (`unreachable`), or a failure of this computer that is no answer of the hub (Review 1 of #998 at b02d17f,
    defect 1: `RuntimeError` of a shared event loop); with `once` both are the command's failure. A refusal (a revoked
    agent, an unknown key, 401/403) or an answer that does not verify switches the bridge off here as well and ends
    it, so a LaunchAgent's restart with `--respect-off` does not poll a refusing hub again."""
    try:
        return account.call("POST", "/v1/me/host/poll", {"relay": True})
    except PlatformError as error:
        if not unreachable(error):
            hostgate.off_marker(account.home).touch(mode=0o600)
            raise
        if once:
            raise
    except Exception:
        if once:
            raise
    return None


def _request_ok(request: Mapping[str, Any]) -> bool:
    ids = ("operation_id", "org_id", "wg_id", "task_id", "session_id", "device_id")
    return all(is_uuid7(str(request.get(name, ""))) for name in ids) and type(request.get("attempt")) is int


# --- commands --------------------------------------------------------------------------------------------------------


def _on(account: Account, args: Any, context: Context) -> dict[str, Any]:
    """`host on`: switch the bridge on and serve it on this computer. In a session (the person's hosted orchestrator,
    ADR-5429, ADR-5552) the command switches the bridge on at the hub and has the guest start the polling as a unit of
    its own (`relay.guest_op`, op `bridge.serve`), which runs this command with `--respect-off`; it answers at once
    with the hub's view and `serving`. Every operation taken there runs apart from this account
    (`hosted_operation`). A guest that cannot start the polling is the command's failure (`bridge_unavailable`), with
    the switch set back."""
    if relay_path() is None or args.once or args.respect_off:
        return serve(account, context.environ, once=args.once, respect_off=args.respect_off)
    home = account.home
    home.ensure_dir()
    with contextlib.suppress(FileNotFoundError):
        hostgate.off_marker(home).unlink()
    view = switch(account, True)
    try:
        guest_op("bridge.serve", {"enabled": True}, HOSTED_WAIT)
    except GuestRefused as refused:
        hostgate.off_marker(home).touch(mode=0o600)
        switch(account, False)  # a switch the hub does not take back is this command's failure as well
        raise PlatformError("bridge_unavailable", reason=refused.code) from None
    return {**view, "serving": True}


def close_browser(home: Home, environ: Mapping[str, str], user_home: Path) -> None:
    """Close the bridge's Chrome tab and its popups (`hostchrome.close_all`): at `host off` and when the bridge starts
    or stops serving, so no page an operation opened keeps running signed in as the owner (Review 1 pass 2 of #1044 at
    eb18f64, defect A). A failure here never stops the switch."""
    with contextlib.suppress(Exception):
        hostchrome.close_all(home, environ, user_home)


def _off(account: Account, args: Any, context: Context) -> dict[str, Any]:
    """`host off`: stop the bridge of this computer and switch it off at the hub. In a session (the person's hosted
    orchestrator, ADR-5429, ADR-5552) the guest ends the polling and every operation still running (`bridge.serve`)
    before the switch; a bridge on a laptop of the person stops itself when its next poll finds the switch off."""
    home = account.home
    home.ensure_dir()
    hostgate.off_marker(home).touch(mode=0o600)
    if relay_path() is None:
        close_browser(home, context.environ, Path.home())
    else:
        with contextlib.suppress(GuestRefused):  # the switch at the hub still ends what the guest could not
            guest_op("bridge.serve", {"enabled": False}, HOSTED_WAIT)
    return switch(account, False)


def _status(account: Account, args: Any, context: Context) -> dict[str, Any]:
    view = _view(account.call("GET", "/v1/me/host"))
    return {**view, "laptop": {**hostgate.load(account.home).to_json(), "off": hostgate.is_off(account.home)}}


def _release(account: Account, args: Any, context: Context) -> dict[str, Any]:
    if not is_uuid7(args.wg):
        raise PlatformError("invalid_argument", reason="wg")
    answer = account.call("PUT", f"/v1/workgroups/{args.wg}/host", {"enabled": not args.off})
    if answer.get("wg_id") != args.wg or answer.get("enabled") is not (not args.off):
        raise unverified("response_invalid")
    return dict(answer)


def _confirm(account: Account, args: Any, context: Context) -> dict[str, Any]:
    """`host confirm on|off`. On the computer of the bridge it is the owner's own setting, without an end. In a
    session (the person's hosted orchestrator, ADR-5576) it is an order for the person's laptop, signed by this agent
    (`hostorder.send`): its `off` ends there after `hostgate.MAX_PERMISSION_MINUTES` at the latest."""
    if relay_path() is not None:
        return hostorder.send(account, {"action": "confirm", "state": args.state}, _now())
    settings = hostgate.load(account.home)
    settings.confirm = args.state == "on"
    hostgate.save(account.home, settings)
    return settings.to_json()


def _allow(account: Account, args: Any, context: Context) -> dict[str, Any]:
    if not is_uuid7(args.task):
        raise PlatformError("invalid_argument", reason="task")
    if relay_path() is not None:
        if not 1 <= args.minutes <= hostgate.MAX_PERMISSION_MINUTES:
            raise PlatformError("invalid_argument", reason="minutes")
        fields = {"action": "allow", "task": args.task, "category": args.category, "minutes": args.minutes}
        return hostorder.send(account, fields, _now())
    return hostgate.permit(account.home, args.task, args.category, args.minutes, _now(), agent=account.agent_id)


def _revoke(account: Account, args: Any, context: Context) -> dict[str, Any]:
    if args.task is not None and not is_uuid7(args.task):
        raise PlatformError("invalid_argument", reason="task")
    if relay_path() is not None:
        fields = {"action": "revoke", **({} if args.task is None else {"task": args.task})}
        return hostorder.send(account, fields, _now())
    return {"revoked": hostgate.revoke(account.home, args.task)}


def _local(account: Account, args: Any, context: Context) -> dict[str, Any]:
    """`host local on|off`: the owner's choice that this computer's gate is changed on this computer only."""
    return hostgate.set_local_only(account.home, args.state == "on")


def gate_orders(account: Account, found: Mapping[str, Any]) -> frozenset[str] | None:
    """With each answer of a poll on the person's computer: the orders of the person's hosted orchestrator for this
    gate and the agents whose entries count (`hostorder.receive`). Whatever fails here, no entry of another agent
    counts for this answer's request and the bridge goes on."""
    if relay_path() is not None:
        return None  # the orchestrator's own computer has no gate (ADR-5552)
    try:
        return hostorder.receive(account, found, _now())
    except Exception:
        return frozenset({account.agent_id})  # the entries this computer's own agent set here stay


def register(tree: Tree) -> None:
    group = tree.group("host", "the laptop bridge of the owner's agent tool (ADR-904)")
    words = "laptop brücke bridge rechner mac host exec datei file shell lokal local"
    sub = tree.command(
        group,
        "on",
        _on,
        "switch the laptop bridge on and serve the host operations of your own released tasks",
        example="agent-platform host on",
        words="einschalten an start " + words,
        then="agent-platform host status",
    )
    sub.add_argument("--once", action="store_true", help="serve one poll of the hub and return")
    sub.add_argument(
        "--respect-off",
        action="store_true",
        help="never switch on; serve only while the hub holds it on and no `host off` stopped it (LaunchAgent)",
    )
    tree.command(
        group,
        "off",
        _off,
        "switch the laptop bridge off and stop what it runs at once",
        example="agent-platform host off",
        words="ausschalten aus stop stopp " + words,
    )
    tree.command(
        group,
        "status",
        _status,
        "the laptop bridge: switch, last seen, releases and the laptop's own gate",
        example="agent-platform host status",
        words="zustand status " + words,
    )
    sub = tree.command(
        group,
        "release",
        _release,
        "release the laptop bridge to a workgroup of your private organization where you alone write",
        example="agent-platform host release --wg <wg_id>",
        words="laptop freigeben freigabe release " + words,
        then="agent-platform host status",
    )
    sub.add_argument("--wg", required=True, help="the workgroup ID")
    sub.add_argument("--off", action="store_true", help="take the release back")
    sub = tree.command(
        group,
        "confirm",
        _confirm,
        "ask on the laptop before every host operation (on, the default) or not (off)",
        example="agent-platform host confirm on",
        words="bestätigen bestätigung confirm nachfrage " + words,
    )
    sub.add_argument("state", choices=("on", "off"))
    sub = tree.command(
        group,
        "allow",
        _allow,
        "a standing permission for one task's shell, file, AppleScript or Chrome operations for a limited time",
        example="agent-platform host allow --task <task_id> --category shell --minutes 30",
        words="erlauben erlaubnis dauerhaft permission allow " + words,
    )
    sub.add_argument("--task", required=True, help="the task ID")
    sub.add_argument("--category", required=True, choices=tuple(dict.fromkeys(hostgate.CATEGORIES.values())))
    sub.add_argument("--minutes", required=True, type=int, help=f"1-{hostgate.MAX_PERMISSION_MINUTES}")
    sub = tree.command(
        group,
        "revoke",
        _revoke,
        "remove the standing permissions of a task (of every task without --task)",
        example="agent-platform host revoke --task <task_id>",
        words="widerrufen entziehen revoke " + words,
    )
    sub.add_argument("--task", help="the task ID")
    sub = tree.command(
        group,
        "local",
        _local,
        "change this computer's gate on this computer only (on) or also by your hosted orchestrator (off, the default)",
        example="agent-platform host local on",
        words="lokal nur hier local gate schranke " + words,
    )
    sub.add_argument("state", choices=("on", "off"))
