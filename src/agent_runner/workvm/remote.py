"""A work VM on another device than its session's: the calls of the session reach it as sealed records (ML-18 of
docs/platform/runner-host-inventory.md, ADR-1774 V1 and V4, ADR-2020 D-2020-13 and D-2020-14).

The hub places a work start of kind `work` on any eligible device with room (`agent_hub.workplace.store`). The VM then
runs on the target, while the session, its workspace and the records of its VM stay on the session's device (the
source). Every call the manager makes through `shell(...)` (`Deps.shell_for`) - `jobs.start_argv` of `workvm_exec`,
`wait`, `kill` and `list`, the `HELPER apply` of `push`, the `HELPER pack` of `workvm_sync` and `pack_into`, `packfile`
of `fetch_file`, the helper's `version`, `memory`, `disk` and `crypt`, the browser helper's `call` and `selftest`, the
copy of `browser_upload`, and the start and stop of the screen's server (`agent_runner.vnc.screen`) - goes through
`RemoteShell` instead of `limactl shell` and returns the same `jobs.ShellResult`; the manager does not see the
difference (one device or two makes none, rule E-92).

**Transport.** The module is independent of the transport: one paired stream of the placement, an abstract `Link`
that sends and receives whole records, carries the calls of both directions, multiplexed by a call ID. The stream
between two devices that implements it is `agent_runner.workvm.calls`: the phase `calls` of the frames `run.*` on the
device sockets or over the hub's relay process (ADR-4674), opened on demand and closed `IDLE_SECONDS` after the last
answer. The runner's wiring is `placed_source` and `placed_target`; both stay idle while the hub's switch
`work_vm_anywhere` is off.

**Records.** A record is sealed for the placement (`RecordSeal`) and, inside, one kind byte, a JSON header line and a
body:

- `o` call.open (source to target): `{call, kind, argv, timeout, limit, input}`; `input` tells whether input follows.
- `i` call.data (source to target): `{call, more}` and up to `CHUNK` bytes of the call's input; the last one
  (`more` false) closes the input with `count`, the number of its call.data records.
- `k` call.end (source to target): `{call}` in place of the rest of the input, the call's last record: its caller was
  cancelled or could not read the input. The target drops what came of it, and this input starts nothing; a call that
  already runs from an earlier stream runs on.
- `u` call.out (target to source): `{call, more}` and up to `CHUNK` bytes of the call's output.
- `c` call.close (target to source): `{call, returncode, truncated, count}` after the last `call.out`; `count` is the
  number of its call.out records.
- `x` call refused (target to source): `{call, error}`, `call_refused` for a call outside the closed list,
  `call_expired` for a call ID whose kept result was given up, or `call_failed` with `detail`, the name of the error's
  type, for a call whose run raised in the target's shell, whose input the target could not store or whose kept output
  it cannot read (the source raises `CallFailed` at once; a repetition under the same ID gets the same answer, the
  failure is kept like a result). Only `call_failed` may also come after call.out records, when the output broke off.

**Contents the target holds** (`agent_runner.workvm.pieces`). The `HELPER apply` of a large push is not sent whole: the
source asks which contents of it the target already keeps for the task (`have`), sends the missing ones compressed, in
batches that are calls of their own (`put`), and then the recipe of the archive (`apply`), from which the target builds
the same archive and runs the helper with it. The target answers the first two itself. One that refuses these calls gets
the whole archive as before.

**Numbered records.** Each record of a call carries its number in its direction on one stream: the source's `o` is 0
and its call.data records 1, 2, ...; the target's call.out records are 0, 1, ... and its `c` or `x` the next. The call
ID and the number travel before the sealed part and are bound into its associated data, so a record can only be read
under the call and the number it was sealed with. A receiver accepts each record of a call only at the next number it
expects and only while the call is open in that direction: a gap (a record dropped), a repeat (a record replayed), a
reordering, a record after the call's last one, or a count that does not match the records received counts the stream
as broken - the target ends it, the source fails every open call on it and repeats them on a new stream under their
IDs (below). The hub that hands the records on sees ciphertext, lengths, call IDs and numbers, never a kind, a command,
an input or an output.

**Long-lived processes.** Three processes of a work VM run as long as someone uses them and talk both ways meanwhile
(`PROCESSES`): the browser's screencast (`browser_helper.stream_argv`), the relay of a job's SSH agent
(`jobs.agent_argv`) and the connection of a person to the browser's screen (`workvm-vnc connect`,
`agent_runner.vnc.screen`). `RemoteShell.spawn` starts one and returns a `RemoteProcess` with the part of
`asyncio.subprocess.Process` their users read (`stdin`, `stdout`, `kill`, `wait`, `returncode`), so `browser_live`,
`sshagent` and `agent_runner.vnc` do not see the difference. Its records carry its call ID and are sealed and numbered
like those of a call; the source's records of all kinds share one count, and so do the target's:

- `o` call.open: `{call, kind, argv}`; the target starts the process at once, without waiting for any input.
- `s` call.started (target to source, always number 0): the process runs. `x` in its place: it does not.
- `i` call.data: `{call, more}`, up to `PIECE_BYTES` of its stdin while `more` is true; `more` false closes its stdin.
- `u` call.out: `{call, more}`, up to `PIECE_BYTES` of its stdout while `more` is true; `more` false is its end.
- `g` call.grant (both ways): `{call, n}`, the sender took `n` bytes and the other end may send as many more.
- `k` call.end (source to target, its last record): kill the process, or give up its start.
- `c` call.close (target to source, its last record): `{call, returncode}`, the process ended.

*Bounds.* Each direction of each process has a window of `WINDOW_BYTES`: a sender never has more than that on its way
or waiting at the other end, and gets room back only for what the other end's reader took. A viewer that reads slowly
therefore stops only its own process: neither device holds more than the window and what asyncio buffers of one local
pipe for it, the stream's reader never waits for a viewer, and since a piece is one fragment of the stream, a `kill` or
`wait` of the VM waits in the sender for at most one piece of each process. No byte is dropped or reordered. Frames of a
screencast are dropped where that is whole and safe: the helper in the VM sends none while its output is blocked, and
`browser_live` keeps only the newest it read. A target runs at most `OPEN_PROCESSES` processes per placement.

*A broken stream* ends its processes, and none is repeated, because what it had said and heard is gone: the target kills
it, and at the source `stdout` raises `ConnectionResetError`, `stdin.drain()` too, and `wait` answers `LOST`. An end of
the process itself is the end of `stdout` instead, so a cut frame of a screencast is never taken for a helper that broke
its protocol. The screencast is started again by the next hint of its watcher. The connection of a person to the screen
ends like one the server closed, and the person opens the next one. The relay of a job is not started again: its
forwarding ends as when the relay's channel to the VM breaks on one device (`sshagent`: `stopped`, every key dropped),
the job runs on, its open agent connections are closed and later ones find no agent. A request the source answered is
never answered again. The target runs each call ID of a process once as long as it serves the placement, so a stream
of the past handed on again by the hub meanwhile starts no relay; the IDs are in the memory of its runner only. Of a
process that ended the target keeps nothing else but, while its stream lasts, the number of the source's next record: a
record the source sent before it heard of the end is counted and dropped, one out of its number ends the stream.

*How long a stream lasts.* As long as its placement runs: the hub ends it by no age, only when its check (hourly, on
the relay process every minute) finds that the placement no longer runs (`agent_hub.runplace.stream`, "The phase
`calls`"). So a relay is never cut because of the time it or an earlier one on the same stream started.

*The SSH agent (ADR-904 decision 9, ADR-101).* Only messages of the agent protocol pass, sealed; the private key stays
in the memory of the source, which answers them (`vaultuse.ssh.Agent`). A target can answer or send only under a call ID
the source opened and has not ended, so it opens no agent connection for a job the source did not open one for.

**Zero trust on the target (ADR-820 section 3).** `RemoteServer` runs a `call.open` only when its argv has one of the
shapes of `KINDS` (the helpers' commands and the one upload script through `sudo -n`) and its timeout and limit stay
within `TIMEOUT_MAX` and `LIMIT_MAX`; anything else is refused `call_refused` before the VM is touched. The argv goes to
the target's own `jobs.Shell` of the VM (`limactl shell` there), never to a host shell. A process is started only for
one of the shapes of `PROCESSES`, through `RemoteServer.spawn` (`browser_live.spawn_process` of the same shell).

**Each call once.** The target runs a call ID once for the life of the placement: it keeps the result of the last
`KEPT_CALLS` calls (returncode, truncation and output in a scratch file), fewer when their outputs pass `KEPT_BYTES`,
and answers a repeated `call.open` of a known ID from it, so a lost answer or a broken stream never runs a command
twice; the IDs of every call it ever ran stay known, and a repeated ID whose result was given up is refused
`call_expired`, never run again. The source, on a broken stream, opens the stream again and repeats the call under the
same ID (`RemoteShell`, at most `ATTEMPTS` times).
The IDs are in the memory of the target's runner only, so after its restart it takes no placement up again
(`placed_target`) and a repetition finds nobody: no call runs twice. What the source still knows of such a call is in
`Sent`: it did not run (its last record was never begun), it ran (a record of its result came), or neither is known.
`call_expired` proves nothing: an input that could not be stored uses up its call ID as well, and nothing ran then.

**The target's scratch files** - the input of a call until it ran, its kept output - are sealed with the key of the
placement's task (`agent_runner.sealfile`, ADR-776 section 2b): the target binds the scratch directory to the task,
opens each file it writes with the seal itself, and the VM's shell reads the input through the same seal. A crash
leaves ciphertext only, and none of it opens once the task's wipe destroyed the key. While the directory is bound to no
task - the wipe dropped the binding before the placement ended - every call is refused `call_refused`, so
nothing is ever written in plaintext; a call taken before the wipe is refused too, once its input came or its kept
output would be read. Kept outputs beyond `KEPT_BYTES` go, the oldest first, but never the newest nor one that is being
sent: that one goes once its answer is over. A call cancelled with its placement leaves no file.

**Sealed end to end (rule E-67).** Each record is AES-256-GCM sealed with the placement's call key (`RecordSeal`, a
fresh random nonce per record, the placement, the direction, the call ID and the number in the associated data). The
call key is the key pair per relay of D-2020-13: the source makes it (`new_key`) and hands it to the target sealed to
the target's device key, with the wiring that follows #1776. Nothing is kept at the hub, and the session's workspace
never leaves its device except as the input of `HELPER apply`.

Nothing new runs on macOS (D-2020-14): the records are meant to travel as frames on the device socket the runner
already holds.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import re
import secrets
import struct
import tempfile
import time
from collections import Counter, OrderedDict
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO, Protocol

from agent_runner import bulkio, sealfile, spawner
from agent_runner.crypto import aead
from agent_runner.crypto.errors import CryptoError
from agent_runner.vnc import screen
from agent_runner.workvm import browser_helper, jobs, pieces
from agent_runner.workvm.jobs import ShellResult

PHASE = "calls"
"""The phase of the placement's stream that carries the calls (beside `workspace` and `result` of a placed run)."""
CHUNK = 64 * 1024
"""The most bytes of input or output in one record: a sealed record stays far below the stream's record bound."""
OPEN, DATA, OUT, CLOSE, REFUSED = b"o", b"i", b"u", b"c", b"x"
STARTED, GRANT, END = b"s", b"g", b"k"
"""The further records of a long-lived process (module docstring, "Long-lived processes"); `END` also gives up a call
whose input goes on ("Records")."""
PIECE_BYTES = 32 * 1024
"""The most bytes of a process's input or output in one record: sealed, it is one fragment of the stream (40 KiB), so a
record of another call waits for at most one fragment of a process ahead of it."""
WINDOW_BYTES = 4 * PIECE_BYTES
"""The bytes of one direction of one process that may be on their way or wait for its reader (module docstring)."""
REGRANT_BYTES = WINDOW_BYTES // 2
"""The bytes a reader took before its end grants them again: a sender always has at least the other half."""
OPEN_PROCESSES = 16
"""The processes of one placement that run at once on the target, a bound of the device's own processes like
`shell.LINGER_LIMIT`: the relays of one VM (`sshagent.MAX_PER_VM`, 8), its one screencast, the connections of a person
to its screen, and those just ending."""
START_SECONDS = 30.0
"""How long `RemoteShell.spawn` waits for the stream and the process's `call.started`. A stopped VM that takes longer to
start goes on starting on its device (`placed_target.PlacedTarget._running`), so a later try finds it running."""
END_SECONDS = 5.0
"""How long a killed process of the source waits for its `call.close` before it counts as ended here."""
KILLED = -9
"""The return code of a process the source killed, as asyncio names SIGKILL."""
LOST = 255
"""The return code of a process whose stream broke, as `ssh` answers a connection that broke."""
KEPT_CALLS = 1024
"""The results the target keeps for repeated call IDs (the newest; module docstring, "Each call once")."""
KEPT_BYTES = 1024 * 1024 * 1024
"""The bytes the kept results of one placement may take on the target's disk; the newest one and one being answered stay
beyond it (module docstring, "The target's scratch files")."""
ATTEMPTS = 3
"""How often the source repeats one call over a new stream after the stream broke."""
TIMEOUT_MAX = 3600.0
"""The longest timeout a call may name (a `wait` names its wait plus a margin, a sync `SYNC_TIMEOUT`)."""
LIMIT_MAX = 8 * 1024 * 1024 * 1024
"""The most output bytes a call may ask for (a `pack` of `workvm_sync` names `SYNC_LIMIT`)."""
MARGIN = 30.0
"""What the source waits beyond a call's own timeout for the next record of its answer before it counts the stream as
broken: from the end of the call's input, then from each record, since a long output may travel longer than it ran."""
IDLE_SECONDS = 30.0
"""How long the source keeps the stream open after the last open call answered: the calls of one tool call (an exec and
its waits, a sync's apply) share one stream, and a session that calls nothing holds no place of a device socket."""
CALL_ID = re.compile(r"[0-9a-f]{32}")
JOB_ID = jobs.JOB_ID_RE
_DIGITS = re.compile(r"(0|[1-9][0-9]{0,15})")
_OFFSET = re.compile(r"(-1|0|[1-9][0-9]{0,15})")
_WAIT = re.compile(r"[0-9]{1,6}(\.[0-9]{1,6})?")
_REASON = re.compile(r"[A-Za-z0-9_]{1,64}")
_PREFIX = ("sudo", "-n")


class CallRefused(Exception):
    """The argv of a call has none of the shapes of `KINDS` (`call_refused`)."""


class CallFailed(RuntimeError):
    """The target's shell of the VM raised while it ran the call, or a scratch file of the call failed there
    (`call_failed`): the source raises it at once, as the VM's own shell would raise on one device; its text is the name
    of the error's type, never its content."""


class SpawnFailed(OSError):
    """A long-lived process of a placed work VM did not start; its text is a code or the name of an error's type, never
    content (`_reason`), so it may be logged. An `OSError` like a local start that fails, so its callers handle both
    alike."""


FAILED = "call_failed"
"""The error of a `call refused` record whose call raised on the target (`CallFailed`)."""


def _reason(header: dict[str, Any]) -> str:
    """Why the target refused a process: one word of its `x` record. Anything else it wrote there is not passed on."""
    found = header.get("detail") or header.get("error")
    return found if isinstance(found, str) and _REASON.fullmatch(found) else FAILED


def _root(value: str) -> bool:
    """A directory of the workspace relative to `/workspace` (`.` or `a/b`): no absolute path, no `..`, no control."""
    if not value or value.startswith("/") or len(value) > 4096 or any(ord(char) < 32 for char in value):
        return False
    return all(part not in ("", "..") for part in value.split("/")) or value == "."


def _absolute(value: str) -> bool:
    return value.startswith("/") and len(value) <= 4096 and not any(ord(char) < 32 for char in value)


def _name(value: str) -> bool:
    return 0 < len(value) <= 255 and "/" not in value and value not in (".", "..") and value.isprintable()


def _job_shape(args: Sequence[str]) -> str | None:
    """The kind of a call of the job helper (`jobs.HELPER`) by its arguments after the helper; None: another shape."""
    command, rest = args[0], list(args[1:])
    checks: dict[str, Callable[[list[str]], bool]] = {
        "start": lambda a: (
            len(a) == 3 and bool(JOB_ID.fullmatch(a[0])) and _absolute(a[1]) and _DIGITS.fullmatch(a[2]) is not None
        ),
        "wait": lambda a: (
            len(a) == 4
            and bool(JOB_ID.fullmatch(a[0]))
            and _OFFSET.fullmatch(a[1]) is not None
            and _DIGITS.fullmatch(a[2]) is not None
            and _WAIT.fullmatch(a[3]) is not None
        ),
        "kill": lambda a: len(a) == 2 and bool(JOB_ID.fullmatch(a[0])) and a[1] in jobs.SIGNALS,
        "list": lambda a: not a,
        "version": lambda a: not a,
        "memory": lambda a: len(a) == 1 and bool(JOB_ID.fullmatch(a[0])),
        "disk": lambda a: len(a) == 1 and bool(JOB_ID.fullmatch(a[0])),
        "crypt": lambda a: len(a) == 1 and _DIGITS.fullmatch(a[0]) is not None,
        "apply": lambda a: len(a) == 1 and _root(a[0]),
        "pack": lambda a: len(a) == 1 and _root(a[0]),
        "packfile": lambda a: len(a) == 2 and _absolute(a[0]) and _name(a[1]),
        "collect": lambda a: len(a) == 2 and all(_DIGITS.fullmatch(item) is not None for item in a),
    }
    check = checks.get(command)
    return command if check is not None and check(rest) else None


KINDS = (
    "start",
    "wait",
    "kill",
    "list",
    "version",
    "memory",
    "disk",
    "crypt",
    "apply",
    "pack",
    "packfile",
    "collect",
    "browser.call",
    "browser.selftest",
    "browser.upload",
    "vnc.start",
    "vnc.stop",
)
"""The closed list of call kinds (module docstring, "Zero trust"): the commands of the job helper, of the browser helper
and of the screen's helper (`agent_runner.vnc.screen`) the runner runs in a work VM through `shell(...)`, and the one
script that unpacks the files of `browser_upload`, only as it is and only into a directory of its own below
`browser_helper.UPLOADS`. The long-lived processes of `spawn` are not in it: they are the second closed list,
`PROCESSES`."""
PROCESSES = ("agent", "browser.stream", "vnc.connect")
"""The closed list of long-lived processes (module docstring): the relay of a job's SSH agent, the screencast and the
connection of a person to the browser's screen."""


def classify_process(argv: Sequence[str]) -> str:
    """The kind of the long-lived process `argv` (`PROCESSES`), `CallRefused` for any other shape."""
    items = list(argv)
    if items == browser_helper.stream_argv():
        return "browser.stream"
    if items[:4] == [*_PREFIX, jobs.HELPER, "agent"] and len(items) == 5 and JOB_ID.fullmatch(items[4]):
        return "agent"
    if items == screen.argv("connect"):
        return "vnc.connect"
    raise CallRefused("shape")


def classify(argv: Sequence[str]) -> str:
    """The kind of `argv` (`KINDS`, or `pieces.KINDS` for the calls the target answers from the contents it keeps),
    `CallRefused` for any other shape."""
    items = list(argv)
    if items in ([pieces.NAME, "have"], [pieces.NAME, "put"]):
        return f"pieces.{items[1]}"
    if len(items) == 3 and items[:2] == [pieces.NAME, "apply"] and isinstance(items[2], str) and _root(items[2]):
        return "pieces.apply"
    if len(items) < 4 or tuple(items[:2]) != _PREFIX or not all(isinstance(item, str) for item in items):
        raise CallRefused("shape")
    helper, args = items[2], items[3:]
    if helper == jobs.HELPER:
        found = _job_shape(args)
        if found is not None:
            return found
    if helper == browser_helper.HELPER and args in (["call"], ["selftest"]):
        return f"browser.{args[0]}"
    if browser_helper.is_upload(items):
        return "browser.upload"
    if items in (screen.argv("start"), screen.argv("stop")):
        return f"vnc.{args[0]}"
    raise CallRefused("shape")


_ROUTE = struct.Struct("!16sI")
"""What travels before the sealed part of a record: the call ID (16 bytes) and the record's number in its call and
direction (module docstring, "Numbered records"); both are bound into the associated data."""


@dataclass(frozen=True)
class RecordSeal:
    """AES-256-GCM of the records of one placement's calls (module docstring, "Sealed end to end"): a random nonce per
    record, and in the associated data the placement, the direction (`source` or `target`, the end that sends it), the
    call ID and the record's number, so a record can neither be read nor turned around, moved to another call or another
    place in its call by the hub that hands it on."""

    key: bytes
    placement: str

    def seal(self, sender: str, call: str, number: int, plain: bytes) -> bytes:
        route = _ROUTE.pack(bytes.fromhex(call), number)
        return route + aead.seal_blob(self.key, plain, self._aad(sender, route))

    def open(self, sender: str, blob: bytes) -> tuple[str, int, bytes]:
        """`(call, number, plain)` of a record `sender` sealed; `CryptoError` for anything else (another key, direction,
        placement, call or number)."""
        if len(blob) <= _ROUTE.size:
            raise CryptoError("decrypt_failed")
        route = blob[: _ROUTE.size]
        raw, number = _ROUTE.unpack(route)
        return raw.hex(), int(number), aead.open_blob(self.key, blob[_ROUTE.size :], self._aad(sender, route))

    def _aad(self, sender: str, route: bytes) -> bytes:
        return f"agent-platform/work-calls/v2|{self.placement}|{sender}|".encode() + route


def new_key() -> bytes:
    """A fresh call key of a placement (the source makes it; module docstring)."""
    return secrets.token_bytes(aead.KEY_BYTES)


def record(kind: bytes, header: dict[str, Any], body: bytes = b"") -> bytes:
    return kind + json.dumps(header, separators=(",", ":"), sort_keys=True).encode() + b"\n" + body


def parse_record(data: bytes) -> tuple[bytes, dict[str, Any], bytes]:
    """`(kind, header, body)` of an opened record; `ValueError` for another form."""
    newline = data.find(b"\n", 1, 1 + 8192)
    if len(data) < 2 or newline < 0:
        raise ValueError("record")
    header = json.loads(data[1:newline])
    if not isinstance(header, dict) or not isinstance(header.get("call"), str) or not CALL_ID.fullmatch(header["call"]):
        raise ValueError("record")
    return data[:1], header, data[newline + 1 :]


def sealed(
    seal: RecordSeal, sender: str, number: int, kind: bytes, header: dict[str, Any], *, body: bytes = b""
) -> bytes:
    """The record `kind` with `header` and `body`, sealed by `sender` as the record `number` of its call."""
    return seal.seal(sender, str(header["call"]), number, record(kind, header, body))


def opened(seal: RecordSeal, sender: str, blob: bytes) -> tuple[bytes, dict[str, Any], bytes, int]:
    """`(kind, header, body, number)` of a record `sender` sealed; `CryptoError` when it does not open, `ValueError` for
    another form or a header whose call is not the one the record was sealed under."""
    call, number, plain = seal.open(sender, blob)
    kind, header, body = parse_record(plain)
    if header["call"] != call:
        raise ValueError("record")
    return kind, header, body, number


def _count(header: dict[str, Any]) -> int | None:
    found = header.get("count")
    return found if type(found) is int else None


class Link(Protocol):
    """One paired end of the placement's stream, the abstract interface a transport implements (module docstring,
    "Transport"): whole records each way, in order; an error of `send` or `recv` means the stream broke."""

    async def send(self, message: bytes | str) -> None: ...

    async def recv(self) -> bytes | str: ...


Opener = Callable[[], contextlib.AbstractAsyncContextManager[Link]]
"""Opens the source's end of the placement's stream, paired with the target's `RemoteServer.serve` (any error when it
cannot)."""


class LinkBroken(Exception):
    """The stream of the calls ended; the source opens it again and repeats its open calls under their IDs."""


# -- the session's device ----------------------------------------------------------------------------------------------


class _Sink(Protocol):
    def write(self, data: bytes, /) -> int: ...

    def flush(self) -> None: ...

    def close(self) -> None: ...


@dataclass
class Sent:
    """What the source knows of one call over all its attempts, for a caller that has to say what became of a call
    without an answer (module docstring, "Each call once")."""

    linked: bool = False
    """The current attempt has a stream that did not break yet."""
    whole: bool = False
    """The call's last record was begun once: the target may have all of it, and only then it runs the call."""
    heard: bool = False
    """A record of the call's result came: it ran."""
    refused: str | None = None
    """The word of the target's `x` record that refused the call. None of them says whether it ran: `call_expired` is
    also the word for a call whose input could not be stored, the others also for one whose kept answer the target may
    not read any more (module docstring, "Each call once" and "The target's scratch files")."""
    carried: int = 0
    """The input records the furthest attempt sent whole."""
    told: int = 0
    """The output records the furthest attempt received."""
    moved: float | None = None
    """When the call's input or output last came further than any attempt before (the loop's clock); None: not yet."""
    of: Sent | None = None
    """The call this one is a step of (`RemoteShell._by_pieces`): it has a stream and moves on while its steps do."""

    def link(self, linked: bool) -> None:
        self.linked = linked
        if self.of is not None:
            self.of.linked = linked

    def travelled(self, *, carried: int = 0, told: int = 0) -> None:
        """An attempt sent its input record `carried`, or received its output record `told`. One an earlier attempt
        reached as well is no progress, so repetitions alone never lengthen a call."""
        if carried > self.carried or told > self.told:
            self.carried, self.told = max(carried, self.carried), max(told, self.told)
            self.moved = asyncio.get_running_loop().time()
            if self.of is not None:
                self.of.moved = self.moved

    @property
    def ran(self) -> bool | None:
        """Whether the target ran the call; None: that is not known."""
        if self.heard:
            return True
        return None if self.whole else False


@dataclass
class _Pending:
    out: Path | BinaryIO | None
    limit: int
    sent: Sent = field(default_factory=Sent)
    kept: bytearray = field(default_factory=bytearray)
    size: int = 0
    truncated: bool = False
    done: asyncio.Future[ShellResult] | None = None
    sink: _Sink | None = None
    link: Link | None = None
    """The stream this attempt of the call was sent on: a broken stream fails just its calls (`RemoteShell._fail`)."""
    next: int = 0
    """The number of the answer record this attempt expects next (module docstring, "Numbered records")."""
    outs: int = 0
    """How many call.out records this attempt received (its `call.close` names their count)."""
    heard: float = 0.0
    """When the last record of the answer came, at first when the input was sent (the loop's clock; `MARGIN`)."""
    begun: int = 0
    """The number of the source's next record: every one before it was begun, so it is sent whole (`_put`)."""
    last: int | None = None
    """The number of the source's last record, None while the call's input goes on (`RemoteShell._give_up`)."""


class _Reading(asyncio.ReadTransport):
    """What `asyncio.StreamReader` asks to pause and resume: a paused reader grants the target no further output."""

    def __init__(self, process: RemoteProcess) -> None:
        super().__init__()
        self.process = process

    def pause_reading(self) -> None:
        self.process.pause(True)

    def resume_reading(self) -> None:
        self.process.pause(False)


class RemoteStdin:
    """The stdin of a `RemoteProcess`: the part of `asyncio.StreamWriter` its users write with. `drain` returns once
    everything written is on its way within the target's window, so a writer that drains holds no more than it wrote."""

    def __init__(self, wake: Callable[[], None]) -> None:
        self._wake = wake
        self._waiting = bytearray()
        self._room = WINDOW_BYTES
        self._sent = asyncio.Event()
        self._sent.set()
        self._closed = False
        self._over = False

    def write(self, data: bytes) -> None:
        if self._closed or self._over or not data:
            return
        self._waiting += data
        self._sent.clear()
        self._wake()

    async def drain(self) -> None:
        """`ConnectionResetError` once the process ended, as asyncio raises it for a closed pipe."""
        await self._sent.wait()
        if self._over:
            raise ConnectionResetError("process ended")

    def close(self) -> None:
        """Close the process's stdin once what was written is sent (half close: its output goes on)."""
        self._closed = True
        self._wake()

    @property
    def finished(self) -> bool:
        """Closed, and everything written was sent."""
        return self._closed and not self._waiting

    def granted(self, amount: object) -> None:
        if type(amount) is not int or not 0 < amount <= WINDOW_BYTES - self._room:
            raise LinkBroken("record_invalid")
        self._room += amount
        self._wake()

    def piece(self) -> bytes:
        """The next piece the window has room for, empty when there is none."""
        found = bytes(self._waiting[: min(PIECE_BYTES, self._room)])
        del self._waiting[: len(found)]
        self._room -= len(found)
        if not self._waiting:
            self._sent.set()
        return found

    def end(self) -> None:
        """The process ended: what was not sent goes, and a writer waiting in `drain` hears it."""
        self._over = True
        self._waiting.clear()
        self._sent.set()


class RemoteProcess:
    """A long-lived process of a placed work VM on the session's device (module docstring, "Long-lived processes"), with
    the interface `browser_live` and `sshagent` use of `asyncio.subprocess.Process`. One task sends all its records, so
    their numbers are in order whatever comes first: an answer, a grant or the kill."""

    def __init__(self, shell: RemoteShell, link: Link, header: dict[str, Any]) -> None:
        loop = asyncio.get_running_loop()
        self.shell, self.link, self.header = shell, link, header
        self.call = str(header["call"])
        self.returncode: int | None = None
        self._wake = asyncio.Event()
        self.stdin = RemoteStdin(self._wake.set)
        self.stdout = asyncio.StreamReader(limit=browser_helper.HEADER_LIMIT + 2)  # as `browser_live.spawn_process`
        self.stdout.set_transport(_Reading(self))
        self.started: asyncio.Future[None] = loop.create_future()
        self._over = asyncio.Event()
        self._next = 0
        self._room = WINDOW_BYTES
        self._taken = 0
        self._paused = False
        self._output_ended = False
        self._killed = False
        self._timer: asyncio.TimerHandle | None = None
        self._sender = asyncio.ensure_future(self._send())

    # -- the interface of a local process --

    def kill(self) -> None:
        """End the process in the VM. It has ended here with the target's `call.close`, or `END_SECONDS` later."""
        if self.returncode is not None or self._killed:
            return
        self._killed = True
        self._timer = asyncio.get_running_loop().call_later(END_SECONDS, self._finish, KILLED)
        self._wake.set()

    async def wait(self) -> int:
        await self._over.wait()
        assert self.returncode is not None
        return self.returncode

    # -- the target's records --

    def take(self, kind: bytes, header: dict[str, Any], body: bytes, number: int) -> None:
        """A record of the target (event loop, never waits); `LinkBroken` for one out of its number, form or window."""
        if number != self._next:
            raise LinkBroken("record_order")
        self._next += 1
        first = number == 0
        if first and kind == STARTED:
            self.started.set_result(None)  # the first record, and an ended process takes none: nobody set it before
        elif first and kind == REFUSED:
            self._finish(LOST, SpawnFailed(_reason(header)))
        elif not first and kind == OUT:
            self._output(header, body)
        elif not first and kind == GRANT:
            self.stdin.granted(header.get("n"))
        elif not first and kind == CLOSE and type(header.get("returncode")) is int:
            self._finish(header["returncode"])
        else:
            raise LinkBroken("record_invalid")

    def _output(self, header: dict[str, Any], body: bytes) -> None:
        if self._output_ended:
            raise LinkBroken("record_invalid")
        if header.get("more") is not True:
            self._output_ended = True
            self.stdout.feed_eof()
            return
        if not 0 < len(body) <= self._room:
            raise LinkBroken("record_invalid")  # beyond the window: this device holds no more than it granted
        self._room -= len(body)
        self._taken += len(body)
        self.stdout.feed_data(body)
        self._wake.set()

    def pause(self, paused: bool) -> None:
        """The reader holds enough unread (True) or reads again: only then the output it took is granted again."""
        self._paused = paused
        self._wake.set()

    def lost(self) -> None:
        """The stream broke (module docstring, "A broken stream")."""
        if not self._output_ended:
            self.stdout.set_exception(ConnectionResetError("stream"))
        self._finish(LOST)

    def _finish(self, code: int, error: SpawnFailed | None = None) -> None:
        """The process ended, once: this ends the timer of its kill and takes it out of the shell's processes, and only
        the timer, a record handed to one of those (`take`) and the end of their stream (`lost`) come here."""
        self.returncode = code
        if self._timer is not None:
            self._timer.cancel()
        if not self.started.done():
            self.started.set_exception(error or SpawnFailed("stream"))
            self.started.exception()  # retrieved: `spawn` may have given up already
        if not self._output_ended:
            self._output_ended = True
            self.stdout.feed_eof()
        self.stdin.end()
        self._over.set()
        self._wake.set()
        self.shell._ended(self)

    # -- the source's records --

    async def _send(self) -> None:
        """Every record of the source, numbered from 0, until the process ended or was killed."""
        numbers = iter(range(1 << 32))

        async def put(kind: bytes, header: dict[str, Any], body: bytes = b"") -> None:
            plain = record(kind, {"call": self.call, **header}, body)
            await self.shell._put(self.link, self.call, next(numbers), plain)

        input_ended = False
        try:
            await put(OPEN, self.header)
            while True:
                self._wake.clear()
                if self._killed:
                    await put(END, {})
                    return
                if self.returncode is not None:
                    return
                if self._taken >= REGRANT_BYTES and not self._paused:
                    taken, self._taken = self._taken, 0
                    self._room += taken
                    await put(GRANT, {"n": taken})
                elif piece := self.stdin.piece():
                    await put(DATA, {"more": True}, piece)
                elif self.stdin.finished and not input_ended:
                    input_ended = True
                    await put(DATA, {"more": False})
                else:
                    await self._wake.wait()
        except LinkBroken:
            await self.shell._drop(self.link)


class RemoteShell:
    """The `jobs.Shell` of a placed work VM on the session's device (module docstring): every call is sealed, sent over
    the placement's stream and answered by the target's `RemoteServer`. A call outside `KINDS` is refused here already
    with `EXIT_REFUSED` (the target would refuse it as well). Calls run side by side over one stream (a `wait` of 30 s
    holds no `kill`); a broken stream - a send or a receive that fails, a record out of its number or count - fails
    every open call on it at once, and each is repeated under its ID on a new stream, which the target runs once. The
    stream closes `idle` seconds after the last open call answered (None: it stays until `close`), and never while a
    long-lived process of `spawn` runs on it."""

    def __init__(
        self,
        opener: Opener,
        seal: RecordSeal,
        *,
        refused: int = 125,
        idle: float | None = IDLE_SECONDS,
    ) -> None:
        self.opener = opener
        self.seal = seal
        self.refused = refused
        self.idle = idle
        self._idle: asyncio.TimerHandle | None = None
        self._link: Link | None = None
        self._manager: contextlib.AbstractAsyncContextManager[Link] | None = None
        self._reader: asyncio.Task[None] | None = None
        self._pending: dict[str, _Pending] = {}
        self._processes: dict[str, RemoteProcess] = {}
        """The long-lived processes of `spawn` that have not ended, by their call ID."""
        self._finished: set[str] = set()
        """The calls whose last answer record came on the current stream: a record of one of them is a repeat."""
        self._whole = False
        """The target refused the calls of `pieces`: every push goes whole."""
        self._closing: asyncio.Future[None] | None = None
        self._lock = asyncio.Lock()
        self._send = asyncio.Lock()
        self._sending: asyncio.Future[None] | None = None
        """The record on its way, held so that it is sent whole also when its call was cancelled (`_put`)."""
        self._given_up: set[asyncio.Task[None]] = set()
        """The `call.end` records of calls given up that are still to be sent (`_give_up`)."""

    async def __call__(
        self,
        argv: Sequence[str],
        *,
        stdin: bytes | Path | None,
        timeout: float,
        limit: int,
        out: Path | BinaryIO | None = None,
        sent: Sent | None = None,
    ) -> ShellResult:
        """`sent`: filled with what is known of the call while it goes on, for a caller that gets no answer."""
        try:
            kind = classify(argv)
        except CallRefused:
            return ShellResult(self.refused, b"", False)
        known = Sent() if sent is None else sent
        if kind == "apply" and stdin is not None and not isinstance(stdin, bytes) and not self._whole:
            answer = await self._by_pieces(argv[-1], stdin, timeout=timeout, limit=limit, out=out, known=known)
            if answer is not None:
                return answer
        call = secrets.token_hex(16)
        header = {
            "call": call,
            "kind": kind,
            "argv": list(argv),
            "timeout": float(min(timeout, TIMEOUT_MAX)),
            "limit": int(min(limit, LIMIT_MAX)),
            "input": stdin is not None,
        }
        start = out.tell() if out is not None and not isinstance(out, Path) and out.seekable() else None
        attempt = 0
        while True:  # each attempt returns its answer or fails; the last failure is raised (`ATTEMPTS`)
            attempt += 1
            self._rest()
            if attempt > 1 and start is not None and out is not None and not isinstance(out, Path):
                out.seek(start)  # the repetition answers the whole output again: what the broken one wrote goes
                out.truncate()
            pending = self._pending[call] = _Pending(out, limit, known, last=0 if stdin is None else None)
            pending.done = asyncio.get_running_loop().create_future()
            link: Link | None = None
            try:
                link = pending.link = await self._connected()
                known.link(True)
                await self._put(link, call, 0, record(OPEN, header))
                await self._input(link, call, stdin)
                return await self._answer_of(pending, pending.done, timeout + MARGIN)
            except (LinkBroken, TimeoutError):
                known.link(False)
                if link is not None:
                    # only the stream this attempt was sent on; an opener that failed opened none, so the current
                    # stream (another call's, reopened meanwhile) is left as it is
                    await self._drop(link)
                if attempt >= ATTEMPTS:
                    raise
            except BaseException:
                self._give_up(pending, call)
                raise
            finally:
                found = self._pending.pop(call, None)
                if found is not None and found.sink is not None:
                    found.sink.close()
                if found is not None and found.done is not None and found.done.done() and not found.done.cancelled():
                    found.done.exception()  # retrieved: a failure that ended this attempt is no unhandled error
                self._arm()

    async def _by_pieces(
        self, root: str, tar: Path, *, timeout: float, limit: int, out: Path | BinaryIO | None, known: Sent
    ) -> ShellResult | None:
        """The `HELPER apply root` of the push tar `tar` with only the contents the target lacks (`pieces`); None: the
        VM saw nothing of it, and the tar is to be sent whole."""
        plan = await bulkio.run(pieces.plan, tar)
        if plan is None or not await self._filled(plan, tar, known):
            return None
        argv = [pieces.NAME, "apply", root]
        try:
            return await self(argv, stdin=plan.recipe, timeout=timeout, limit=limit, out=out, sent=known)
        except CallFailed as error:
            if str(error) != pieces.PieceMissing.__name__:
                raise
            known.whole, known.carried = False, 0  # nothing ran, and the tar starts from its first record
            return None

    async def _filled(self, plan: pieces.Plan, tar: Path, known: Sent) -> bool:
        """Send the target the contents of `plan` it lacks; False when it does not keep them (`_whole`: it never does),
        or cannot: a full disk, or the task's contents went."""

        async def step(name: str, stdin: bytes, answer: int) -> ShellResult:
            argv = [pieces.NAME, name]
            return await self(argv, stdin=stdin, timeout=pieces.STEP_SECONDS, limit=answer, sent=Sent(of=known))

        try:
            held = await step("have", plan.digests(), len(plan.contents))
            self._whole = held.returncode == self.refused
            if held.returncode != 0 or len(held.stdout) != len(plan.contents):
                return False
            for batch in plan.batches(held.stdout):
                put = await step("put", await bulkio.run(pieces.pack, tar, batch), 0)
                if put.returncode != 0:
                    return False
        except CallFailed:
            return False
        return True

    def _give_up(self, pending: _Pending, call: str) -> None:
        """The call ends here before its whole input was sent (cancelled, or the input cannot be read): tell the target,
        which would wait for the rest as long as the stream lasts. A stream that ends tells it as well."""
        link, number = pending.link, pending.begun
        if link is None or number == 0 or number - 1 == pending.last:
            return  # the target knows nothing of the call, or has all of it

        async def send() -> None:
            with contextlib.suppress(LinkBroken):
                await self._put(link, call, number, record(END, {"call": call}))

        task = asyncio.ensure_future(send())
        self._given_up.add(task)
        task.add_done_callback(self._given_up.discard)

    async def _answer_of(self, pending: _Pending, done: asyncio.Future[ShellResult], seconds: float) -> ShellResult:
        """The call's answer; `TimeoutError` once no record of it came for `seconds` (`MARGIN`)."""
        loop = asyncio.get_running_loop()
        pending.heard = loop.time()
        while not done.done():
            left = pending.heard + seconds - loop.time()
            if left <= 0:
                raise TimeoutError
            await asyncio.wait([done], timeout=left)
        return done.result()

    async def spawn(self, argv: Sequence[str]) -> RemoteProcess:
        """Start a long-lived process of the VM (`PROCESSES`), the counterpart of `browser_live.spawn_process` on one
        device; `SpawnFailed` when it did not start within `START_SECONDS`. Only the opening of the stream is tried
        again, never the start itself (module docstring, "A broken stream")."""
        try:
            kind = classify_process(argv)
        except CallRefused:
            raise SpawnFailed("call_refused") from None
        process: RemoteProcess | None = None
        self._rest()
        try:
            async with asyncio.timeout(START_SECONDS):
                link = await self._stream()
                call = secrets.token_hex(16)
                process = RemoteProcess(self, link, {"call": call, "kind": kind, "argv": list(argv)})
                self._processes[call] = process
                await asyncio.shield(process.started)
                return process
        except BaseException as error:
            if process is not None:
                process.kill()  # given up: what may have started meanwhile ends
            if isinstance(error, TimeoutError):
                raise SpawnFailed("timeout") from None
            raise
        finally:
            self._arm()

    async def _stream(self) -> Link:
        """The open stream for a new process, opened at most `ATTEMPTS` times; `SpawnFailed` when it cannot be."""
        for _attempt in range(ATTEMPTS):
            with contextlib.suppress(LinkBroken):
                return await self._connected()
        raise SpawnFailed("stream")

    def _ended(self, process: RemoteProcess) -> None:
        """The process ended: its place in the stream goes, and the stream may close when nothing else runs."""
        self._processes.pop(process.call, None)
        self._arm()

    def _rest(self) -> None:
        """A call begins: the stream stays open (no idle close while it runs)."""
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None

    def _arm(self) -> None:
        """No call and no process is open any more: the stream closes after `idle` seconds unless another comes."""
        self._rest()
        if self.idle is None or self._pending or self._processes or self._link is None:
            return
        self._idle = asyncio.get_running_loop().call_later(self.idle, self._idle_close, self._link)

    def _idle_close(self, link: Link) -> None:
        self._idle = None
        if not self._pending and not self._processes and self._link is link:
            self._closing = asyncio.ensure_future(self._drop(link))

    async def _connected(self) -> Link:
        async with self._lock:
            if self._link is not None:
                return self._link
            manager = self.opener()
            try:
                link = await manager.__aenter__()
            except Exception as error:
                raise LinkBroken(type(error).__name__) from None
            self._manager, self._link = manager, link
            self._finished = set()
            self._reader = asyncio.ensure_future(self._read(link))
            return link

    async def _drop(self, broken: Link | None = None) -> None:
        """End the stream `broken` (the current one when None) and fail every call still open on it with `LinkBroken`
        at once, so a call that waits on it - a long `wait` while another call's send broke - is repeated on the next
        stream now, not after its own timeout. A stream dropped already (another call reopened a newer one meanwhile)
        is left as it is."""
        async with self._lock:
            if broken is not None and self._link is not broken:
                return
            link, manager, reader = self._link, self._manager, self._reader
            self._link = self._manager = self._reader = None
        if reader is not None:
            reader.cancel()
            with contextlib.suppress(BaseException):
                await reader
        self._fail(link)
        if manager is not None and link is not None:
            with contextlib.suppress(Exception):
                await manager.__aexit__(None, None, None)

    def _fail(self, link: Link | None) -> None:
        """Every call sent on `link` whose answer is still open ends with `LinkBroken` (its caller repeats it), and
        every process on it is lost (never repeated)."""
        for pending in list(self._pending.values()):
            if pending.link is link and pending.done is not None and not pending.done.done():
                pending.done.set_exception(LinkBroken("stream"))
        for process in list(self._processes.values()):
            if process.link is link:
                process.lost()

    async def close(self) -> None:
        """End the stream (the VM's release or the end of its session)."""
        self._rest()
        await self._drop()

    async def _put(self, link: Link, call: str, number: int, plain: bytes) -> None:
        """Send one record. A call cancelled before its turn sends nothing; once begun the record is sent whole, also
        when its call is cancelled meanwhile, because half a record would break the stream for every other call. The
        next record waits for it; it ends at the latest when the stream does (`link.send` then raises)."""
        sealed = self.seal.seal("source", call, number, plain)
        await self._send.acquire()
        pending = self._pending.get(call)
        if pending is not None:
            pending.begun = number + 1
            pending.sent.whole |= number == pending.last
        sending = self._sending = asyncio.ensure_future(link.send(sealed))
        sending.add_done_callback(self._sent)
        try:
            await asyncio.shield(sending)
        except Exception as error:
            raise LinkBroken(type(error).__name__) from None

    def _sent(self, sending: asyncio.Future[None]) -> None:
        self._sending = None
        self._send.release()
        if not sending.cancelled():
            sending.exception()  # retrieved: a cancelled call no longer hears it, the stream's reader ends the stream

    async def _input(self, link: Link, call: str, stdin: bytes | Path | None) -> None:
        """The call's input as call.data records 1, 2, ...; the last one closes it with their count."""
        if stdin is None:
            return
        number, pending = 0, self._pending[call]
        async for piece, more in _chunks(stdin):
            number += 1
            header: dict[str, Any] = {"call": call, "more": more}
            if not more:
                header["count"] = pending.last = number
            await self._put(link, call, number, record(DATA, header, piece))
            pending.sent.travelled(carried=number)

    async def _read(self, link: Link) -> None:
        """Hand each answer record to its call at the number it expects (module docstring, "Numbered records"); a
        broken stream - also a record out of its number, a repeat or a wrong count - fails every open call on it (they
        are repeated)."""
        try:
            while True:
                message = await link.recv()
                if not isinstance(message, bytes):
                    raise LinkBroken("record_invalid")
                kind, header, body, number = opened(self.seal, "target", message)
                call = str(header["call"])
                if call in self._finished:
                    raise LinkBroken("record_repeated")  # a record after the call's last one
                process = self._processes.get(call)
                if process is not None:
                    process.take(kind, header, body, number)
                    if process.returncode is not None:
                        self._finished.add(call)
                    continue
                pending = self._pending.get(call)
                if pending is None or pending.link is not link or pending.done is None or pending.done.done():
                    continue  # the answer of a call that was given up, or of an attempt on another stream
                if number != pending.next:
                    raise LinkBroken("record_order")  # a record dropped, repeated or out of order
                pending.next += 1
                pending.heard = asyncio.get_running_loop().time()
                self._answer(pending, kind, header, body, number)
                if pending.done.done():
                    self._finished.add(call)
        except asyncio.CancelledError:
            raise
        except Exception:
            self._fail(link)
            # no new call is sent on this stream: it is dropped as soon as this reader has ended
            self._closing = asyncio.ensure_future(self._drop(link))

    def _answer(self, pending: _Pending, kind: bytes, header: dict[str, Any], body: bytes, number: int) -> None:
        assert pending.done is not None
        pending.sent.heard |= kind in (OUT, CLOSE)
        if kind == OUT:
            pending.outs += 1
            pending.sent.travelled(told=pending.outs)
            self._take(pending, body)
        elif kind == CLOSE:
            code, truncated = header.get("returncode"), header.get("truncated")
            if type(code) is not int or not isinstance(truncated, bool) or _count(header) != pending.outs:
                raise LinkBroken("record_invalid")  # the count of its call.out records closes the answer
            stdout = bytes(pending.kept) if pending.out is None else b""
            if pending.sink is None and isinstance(pending.out, Path):
                pending.sink = pending.out.open("wb")  # an empty output is an empty file, as `limactl shell` writes it
            if pending.sink is not None:
                pending.sink.flush()
            pending.done.set_result(ShellResult(code, stdout, truncated or pending.truncated))
        elif kind == REFUSED and header.get("error") == FAILED:
            # the call failed on the target: an error here at once, not after the call's timeout; after call.out records
            # when the kept output could not be read to its end (module docstring)
            pending.done.set_exception(CallFailed(str(header.get("detail") or "")))
        elif kind == REFUSED and number == 0:
            pending.sent.refused = str(header.get("error"))
            pending.done.set_result(ShellResult(self.refused, b"", False))
        else:
            raise LinkBroken("record_invalid")

    def _take(self, pending: _Pending, body: bytes) -> None:
        room = pending.limit - pending.size
        piece = body[: max(room, 0)]
        pending.size += len(body)
        if len(body) > len(piece):
            pending.truncated = True
        if pending.out is None:
            pending.kept += piece
            return
        if pending.sink is None:
            pending.sink = pending.out.open("wb") if isinstance(pending.out, Path) else _Borrowed(pending.out)
        pending.sink.write(piece)


class _Borrowed:
    """A caller's open file written to and flushed, never closed here."""

    def __init__(self, raw: BinaryIO) -> None:
        self.raw = raw

    def write(self, data: bytes) -> int:
        return self.raw.write(data)

    def flush(self) -> None:
        self.raw.flush()

    def close(self) -> None:
        self.raw.flush()


async def _chunks(stdin: bytes | Path) -> AsyncIterator[tuple[bytes, bool]]:
    """The input in pieces of `CHUNK` with `more` while it goes on (an empty input is one empty last piece)."""
    if isinstance(stdin, bytes):
        pieces = [stdin[start : start + CHUNK] for start in range(0, len(stdin), CHUNK)] or [b""]
        for index, piece in enumerate(pieces):
            yield piece, index < len(pieces) - 1
        return
    handle = await asyncio.to_thread(stdin.open, "rb")
    try:
        piece = await asyncio.to_thread(handle.read, CHUNK)
        while True:
            following = await asyncio.to_thread(handle.read, CHUNK) if piece else b""
            yield piece, bool(following)
            if not following:
                return
            piece = following
    finally:
        handle.close()


# -- the target device -------------------------------------------------------------------------------------------------


Put = Callable[[str, int, bytes], Awaitable[None]]
"""Sends one answer record of a call with its number on the target's stream (`RemoteServer.serve`)."""
Spawn = Callable[[Sequence[str]], Awaitable[Any]]
"""Starts a long-lived process in the VM on the target: `browser_live.spawn_process` of the VM's own shell, a process of
`agent_runner.spawner` with stdin and stdout pipes."""

Hold = Callable[[], contextlib.AbstractAsyncContextManager[None]]
"""Entered before a long-lived process starts on the target and left once it ended: the VM is in use meanwhile."""


Input = asyncio.Queue[tuple[bytes, bool] | None]
"""The input of a call as it comes, `(piece, more)`; None: the source gave the call up."""


def _fed(
    expected: dict[str, int | None],
    inputs: dict[str, Input],
    header: dict[str, Any],
    body: bytes | None,
    number: int,
) -> bool:
    """Hand a call.data record, or the call.end in its place (`body` None), to its call; False when it ends the stream
    (`RemoteServer.serve`)."""
    call = str(header["call"])
    if expected.get(call) is None or number != expected[call]:
        return False  # an unknown call, a closed input, a record dropped, repeated or out of order
    more = body is not None and header.get("more") is True
    if body is not None and not more and _count(header) != number:
        return False  # the count of its call.data records closes the input
    expected[call] = number + 1 if more else None
    queue = inputs.get(call)
    if queue is not None:
        queue.put_nowait(None if body is None else (body, more))
    return True


class _Served:
    """One long-lived process on the target, for the one stream it was opened on (module docstring, "Long-lived
    processes"). `take` gets the source's records from the stream's reader and never waits; `run` is a task of the
    server that starts the process, carries its bytes and ends it. `stop` - the source's `call.end` or the end of the
    stream - ends the process, whatever it was doing."""

    def __init__(self, server: RemoteServer, header: dict[str, Any], put: Put) -> None:
        self.server, self.header, self.put = server, header, put
        self.call = str(header["call"])
        self._expected = 1
        self._number = 0
        self._sending = asyncio.Lock()
        self._input: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._input_room = WINDOW_BYTES
        self._input_ended = False
        self._room = WINDOW_BYTES
        self._roomy = asyncio.Event()
        self._stopped = asyncio.Event()
        self._killed = False
        self._over = False

    def take(self, kind: bytes, header: dict[str, Any], body: bytes, number: int) -> bool:
        """A record of the source; False when it ends the stream (out of its number, form or window). Input that comes
        after the process ended - the source had not heard it yet - counts like any other and is not kept."""
        if number != self._expected or self._killed:
            return False
        self._expected += 1
        if kind == END:
            self._killed = True
            self.stop()
            return True
        if kind == GRANT:
            return self._granted(header.get("n"))
        if kind != DATA or self._input_ended:
            return False
        if header.get("more") is not True:
            self._input_ended = True
            self._input.put_nowait(None)
            return True
        self._input_room -= len(body)
        if not self._over:
            self._input.put_nowait(body)
        return bool(body) and self._input_room >= 0  # beyond the window: this device holds no more than it granted

    @property
    def following(self) -> int | None:
        """The number of the source's next record, None after its `call.end`: what stays of an ended process."""
        return None if self._killed else self._expected

    def _granted(self, amount: object) -> bool:
        if type(amount) is not int or not 0 < amount <= WINDOW_BYTES - self._room:
            return False
        self._room += amount
        self._roomy.set()
        return True

    def stop(self) -> None:
        self._stopped.set()

    async def run(self) -> None:
        """The process from its `call.open` to its `call.close`; a stream that ends meanwhile ends only its answers."""
        with contextlib.suppress(Exception):
            error = self.server.refusal(self.header)
            if error is not None:
                self._drop_input()
                await self._send(REFUSED, error)
                return
            self.server.served = self.server.clock()
            self.server.ran.add(self.call)
            self.server.processes += 1
            try:
                async with self.server.hold():
                    code = await self._process()
            finally:
                self.server.processes -= 1
                self._drop_input()
            if code is not None:
                await self._send(CLOSE, {"returncode": code})

    def _drop_input(self) -> None:
        """No process reads it any more: what waits goes now, not with the stream, and `take` keeps nothing further."""
        self._over = True
        self._input = asyncio.Queue()

    async def _start(self) -> Any:
        """The started process; None once `stop` came first: nothing is started then, and a start in progress is
        cancelled. One that starts all the same is ended (`_unwanted`), also when this task is cancelled meanwhile."""
        assert self.server.spawn is not None  # `RemoteServer.refusal`
        if self._stopped.is_set():
            return None
        starting = asyncio.ensure_future(self.server.spawn(self.header["argv"]))
        stopped = asyncio.ensure_future(self._stopped.wait())
        try:
            await asyncio.wait({starting, stopped}, return_when=asyncio.FIRST_COMPLETED)
            if starting.done():
                return starting.result()
        except asyncio.CancelledError:
            starting.add_done_callback(_unwanted)
            starting.cancel()
            raise
        finally:
            stopped.cancel()
        starting.add_done_callback(_unwanted)
        starting.cancel()
        await asyncio.wait({starting})
        return None

    async def _process(self) -> int | None:
        """Run the process to its end; its return code, None when it did not start (the source has its refusal)."""
        try:
            process = await self._start()
        except Exception as error:
            await self._send(REFUSED, {"error": FAILED, "detail": type(error).__name__})
            return None
        if process is None:
            await self._send(REFUSED, {"error": FAILED, "detail": "stopped"})
            return None
        over = asyncio.Event()
        tasks: list[asyncio.Future[Any]] = [
            asyncio.ensure_future(self._work(process)),
            asyncio.ensure_future(self._stopped.wait()),
            asyncio.ensure_future(self._feed(process.stdin)),
        ]
        try:
            await asyncio.wait(tasks[:2], return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            spawner.end(process, over.set)  # a process that ended already is only reaped
        with contextlib.suppress(TimeoutError):  # a descendant may hold its pipes: its place is free again anyway
            await asyncio.wait_for(over.wait(), END_SECONDS)
        return KILLED if process.returncode is None else int(process.returncode)

    async def _work(self, process: Any) -> None:
        """The `call.started`, the process's stdout within the source's window, then its exit."""
        await self._send(STARTED, {})
        while True:
            while self._room == 0:
                self._roomy.clear()
                await self._roomy.wait()
            piece = await process.stdout.read(min(PIECE_BYTES, self._room))
            if not piece:
                break
            self._room -= len(piece)
            await self._send(OUT, {"more": True}, piece)
        await self._send(OUT, {"more": False})
        await process.wait()

    async def _feed(self, stdin: Any) -> None:
        """The source's input into the process's stdin; what the process took is granted again. A process that closed
        its stdin takes the rest without reading it, as a local pipe's writer drops it."""
        taken = 0
        while (piece := await self._input.get()) is not None:
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                stdin.write(piece)
                await stdin.drain()
            taken += len(piece)
            if taken >= REGRANT_BYTES:
                self._input_room += taken
                await self._send(GRANT, {"n": taken})
                taken = 0
        stdin.close()

    async def _send(self, kind: bytes, header: dict[str, Any], body: bytes = b"") -> None:
        """One record at the next number. Shielded: a task cancelled meanwhile never leaves a number unsent, which
        would break the stream for every other call."""
        await asyncio.shield(asyncio.ensure_future(self._numbered(kind, header, body)))

    async def _numbered(self, kind: bytes, header: dict[str, Any], body: bytes) -> None:
        async with self._sending:
            number, self._number = self._number, self._number + 1
            await self.put(self.call, number, record(kind, {"call": self.call, **header}, body))


def _unwanted(starting: asyncio.Future[Any]) -> None:
    """A start given up (`_Served._start`) is over: a process it started all the same ends."""
    if not starting.cancelled() and starting.exception() is None:
        spawner.end(starting.result())


def _forget(inputs: dict[str, Any], call: str, _done: object) -> None:
    """The input queue of a call goes with the call's answer task (a repeated `call.data` then finds none)."""
    inputs.pop(call, None)


def _over(processes: dict[str, _Served], ended: dict[str, int | None], call: str, _done: object) -> None:
    """A long-lived process ended or was refused: only the number of the source's next record stays with its stream."""
    ended[call] = processes.pop(call).following


def _late(ended: dict[str, int | None], call: str, kind: bytes, number: int) -> bool:
    """Count a record of a process that ended, which the source sent before it heard so, and drop it; False when it ends
    the stream: out of its number, after the `call.end`, or the call opened again."""
    if kind not in (DATA, GRANT, END) or number != ended[call]:
        return False
    ended[call] = None if kind == END else number + 1
    return True


def _leave(tasks: Iterable[asyncio.Task[None]], processes: Iterable[_Served]) -> None:
    """A stream ended: its answers are given up (a call that runs goes on) and its long-lived processes end."""
    for task in tasks:
        task.cancel()
    for process in processes:
        process.stop()


@dataclass
class _Kept:
    returncode: int
    truncated: bool
    output: Path
    failed: str | None = None
    """The name of the error's type when the call raised in the target's shell or one of its scratch files failed
    (answered `call_failed`)."""
    size: int = 0
    """The bytes of the output's file (`KEPT_BYTES`)."""


class _Unreadable(Exception):
    """A kept output cannot be opened or read to its end; its text is the name of the error's type."""


async def _pieces(output: Path, seal: sealfile.Seal) -> AsyncGenerator[tuple[bytes, bool]]:
    """A kept output in pieces of `CHUNK` with `more` while it goes on, none for an empty one; `_Unreadable` for any
    error of the file. File work: in the pool. `seal` is dropped once the file is open (as in `RemoteServer._run`): a
    source that takes its answer slowly keeps no key of a wiped task here."""
    try:
        handle = await bulkio.run(sealfile.open_read, output, seal)
        del seal
        try:
            piece = await bulkio.run(handle.read, CHUNK)
            while piece:
                following = await bulkio.run(handle.read, CHUNK)
                yield piece, bool(following)
                piece = following
        finally:
            await bulkio.run(handle.close)
    except Exception as error:
        raise _Unreadable(type(error).__name__) from None


def _remove(*paths: Path) -> None:
    """Remove scratch files and the directory of each, unless that holds another one. What cannot be removed stays until
    the placement's directory goes: a cleanup that fails never takes a call its answer. File work: in the pool."""
    for path in paths:
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)
            path.parent.rmdir()


def _input_file(scratch: Path, seal: sealfile.Seal) -> tuple[Path, BinaryIO]:
    """A new sealed file for a call's input in a directory of its own; none of it stays when it cannot be opened. File
    work: in the pool."""
    return _sealed_file(Path(tempfile.mkdtemp(dir=scratch)) / "in", seal)


def _output_file(scratch: Path, stdin: Path | None, seal: sealfile.Seal) -> tuple[Path, BinaryIO]:
    """A new sealed file for a call's output beside its input, without one in a directory of its own; as `_input_file`.
    File work: in the pool."""
    directory = Path(tempfile.mkdtemp(dir=scratch)) if stdin is None else stdin.parent
    return _sealed_file(directory / "out", seal)


def _sealed_file(path: Path, seal: sealfile.Seal) -> tuple[Path, BinaryIO]:
    try:
        return path, sealfile.open_write(path, seal)
    except BaseException:
        _remove(path)
        raise


def _drop(path: Path, file: BinaryIO) -> None:
    """Close a scratch file that is given up, after a write of it that still runs, and remove it. File work."""
    with contextlib.suppress(Exception):  # a full disk: the file goes anyway
        file.close()
    _remove(path)


async def _new_file(make: Callable[..., tuple[Path, BinaryIO]], *args: Any) -> tuple[Path, BinaryIO]:
    """`make` in the pool. Cancelled, it waits for the step, which goes on in its thread, and removes what it made."""
    opening = asyncio.ensure_future(bulkio.run(make, *args))
    try:
        return await asyncio.shield(opening)
    except asyncio.CancelledError:
        with contextlib.suppress(Exception):
            await bulkio.run(_drop, *await opening)
        raise


class RemoteServer:
    """The target's side of one placed work VM (module docstring): it runs the calls of the placement's stream in the
    VM through `shell` (the target's own `jobs.Shell` of the VM, `limactl shell` there) once each and answers them.
    `served` is the time of the last call it served.

    A call runs only once its whole input arrived, as a task of the server, not of the stream: a stream that breaks
    while the input comes ran nothing (the repetition sends the input again), and one that breaks while the call runs
    leaves it running - the repetition under the same ID waits for it and gets its kept answer.

    A long-lived process (`PROCESSES`) is started through `spawn` (None: each is refused) and belongs to its stream
    (`_Served`): it ends with it. `hold` surrounds each of them from before its start to its end.

    `moved` is called at every piece of a call's input that arrived and of its output that was sent: nothing of the call
    runs in the VM meanwhile, and a large workspace may travel longer than an unused VM stays up.

    The shell of a call finds in `jobs.CAME` when its `call.open` came, by `now`: opening the call's scratch files may
    take long, and a start of a job must not take effect once its source has forgotten it (`placed_target`).

    `scratch` is a directory bound to the placement's task (`bulkio.make_scratch`); bound to none, no call runs
    (module docstring, "The target's scratch files")."""

    def __init__(
        self,
        shell: jobs.Shell,
        seal: RecordSeal,
        *,
        scratch: Path,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = jobs.utc_now,
        spawn: Spawn | None = None,
        hold: Hold = contextlib.nullcontext,
        moved: Callable[[], None] = lambda: None,
        contents: pieces.Task | None = None,
    ) -> None:
        self.shell = shell
        self.contents = contents
        """What this device keeps of the task's contents; None: the calls of `pieces` are refused."""
        self.seal = seal
        self.scratch = scratch
        self.clock = clock
        self.now = now
        self.spawn = spawn
        self.hold = hold
        self.moved = moved
        self.processes = 0
        """The long-lived processes that run now (`OPEN_PROCESSES`)."""
        self._served_tasks: set[asyncio.Task[None]] = set()
        self.served: float | None = None
        self.ran: set[str] = set()
        """Every call ID this placement ever ran (module docstring: a known ID is never run again)."""
        self.kept: OrderedDict[str, _Kept] = OrderedDict()
        self.running: dict[str, asyncio.Task[_Kept]] = {}
        self.answering: Counter[str] = Counter()
        """The streams that take each call now (`_call`): `KEPT_BYTES` leaves its kept answer alone meanwhile."""
        self.executions = 0
        """How many calls reached the VM (a measure of "each call once" for the device's own checks and tests)."""

    async def serve(self, link: Link) -> None:
        """Serve one stream of the placement until it ends: its calls run side by side, each answer is sent whole. A
        record that does not open or read, or that is out of its call's numbers (module docstring, "Numbered
        records": a gap, a repeat, a reordering, a record after the input closed, a wrong count) ends the stream; the
        source opens a new one and repeats its open calls."""
        inputs: dict[str, Input] = {}
        expected: dict[str, int | None] = {}
        """Per call seen on this stream the number of its next call.data record, None once its input is closed."""
        processes: dict[str, _Served] = {}
        ended: dict[str, int | None] = {}
        """Per long-lived process of this stream that ended the number of its next record (`_over`), like `expected`."""
        tasks: set[asyncio.Task[None]] = set()
        send = asyncio.Lock()

        async def put(call: str, number: int, plain: bytes) -> None:
            async with send:
                await link.send(self.seal.seal("target", call, number, plain))

        try:
            while True:
                message = await link.recv()
                if not isinstance(message, bytes):
                    return
                try:
                    kind, header, body, number = opened(self.seal, "source", message)
                except (CryptoError, ValueError):
                    return
                call = str(header["call"])
                served = processes.get(call)
                if served is not None or call in ended:
                    if not (served.take(kind, header, body, number) if served else _late(ended, call, kind, number)):
                        return
                    continue
                if kind in (DATA, END):
                    if not _fed(expected, inputs, header, None if kind == END else body, number):
                        return
                    continue
                if kind != OPEN or call in expected or number != 0:
                    return  # a call opens once per stream, with the first number
                if header.get("kind") in PROCESSES:
                    processes[call] = self._opened(header, put, functools.partial(_over, processes, ended, call))
                    continue
                expected[call] = 1 if header.get("input") is True else None
                queue = inputs[call] = asyncio.Queue()
                jobs.CAME.set(self.now())  # the task of the call, and the one that runs it, keep this value
                task = asyncio.ensure_future(self._answered(header, queue, put))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
                task.add_done_callback(functools.partial(_forget, inputs, call))
        finally:
            _leave(tasks, processes.values())

    def _opened(self, header: dict[str, Any], put: Put, over: Callable[[object], None]) -> _Served:
        """A long-lived process, run as a task of the server: it ends its process also after its stream has gone.
        `over` is called once it ended, with every record of it sent."""
        served = _Served(self, header, put)
        task = asyncio.ensure_future(served.run())
        self._served_tasks.add(task)
        task.add_done_callback(self._served_tasks.discard)
        task.add_done_callback(over)
        return served

    def refusal(self, header: dict[str, Any]) -> dict[str, Any] | None:
        """Why the long-lived process of a `call.open` is not started (the fields of its `x` record), None: it is."""
        argv = header.get("argv")
        try:
            if not isinstance(argv, list) or not all(isinstance(item, str) for item in argv):
                raise CallRefused("argv")
            if classify_process(argv) != header["kind"] or self.spawn is None:
                raise CallRefused("kind")
        except CallRefused:
            return {"error": "call_refused"}
        if str(header["call"]) in self.ran:
            return {"error": "call_expired"}  # each ID once: a stream of the past starts nothing
        if self.processes >= OPEN_PROCESSES:
            return {"error": FAILED, "detail": "process_limit"}
        return None

    async def _answered(
        self,
        header: dict[str, Any],
        queue: Input,
        put: Put,
    ) -> None:
        """`_call` as a task of one stream: a stream that ends while it answers ends only this answer (the call itself
        runs on as a task of the server, and the source's repetition under the same ID gets its kept answer)."""
        with contextlib.suppress(Exception):
            await self._call(header, queue, put)

    async def _call(
        self,
        header: dict[str, Any],
        queue: Input,
        put: Put,
    ) -> None:
        """Answer one call. `CallRefused` comes before the first record of an answer, also when the wipe came after the
        call was taken (`_files`), so its record is always number 0."""
        call = str(header["call"])
        self.answering[call] += 1
        try:
            await self._taken(call, header, queue, put)
        except CallRefused:
            await put(call, 0, record(REFUSED, {"call": call, "error": "call_refused"}))
        finally:
            self.answering -= Counter({call: 1})  # drops the entry at zero
            if dropped := self._beyond_bytes():  # what this answer held back
                await bulkio.run(_remove, *dropped)

    async def _taken(self, call: str, header: dict[str, Any], queue: Input, put: Put) -> None:
        argv, timeout, limit, has_input = self._checked(header)
        self._files()
        self.served = self.clock()
        found = self.kept.get(call)
        task = self.running.get(call)
        if found is None and task is None:
            if call in self.ran:
                await put(call, 0, record(REFUSED, {"call": call, "error": "call_expired"}))
                return
            # the whole input first, per stream: a stream that breaks now ran nothing (class docstring)
            stdin, failure = await self._stored(queue) if has_input else (None, None)
            try:
                found, task = self.kept.get(call), self.running.get(call)  # another stream may have run it meanwhile
                if found is None and task is None:
                    if call in self.ran:
                        await put(call, 0, record(REFUSED, {"call": call, "error": "call_expired"}))
                        return
                    if failure is not None:
                        # kept as if it had run, so a repetition gets this answer too; the output's name is never made
                        self.ran.add(call)
                        found = await self._keep(call, _Kept(-1, False, self.scratch / call / "out", failure))
                    else:
                        run = self._run(call, argv, timeout, limit, stdin, seal=self._files())
                        self.ran.add(call)
                        task = self.running[call] = asyncio.ensure_future(run)
                        stdin = None  # the run removes it
            finally:
                if stdin is not None:
                    await bulkio.run(_remove, stdin)
        if found is None:
            assert task is not None
            found = await asyncio.shield(task)
        await self._answer(call, found, put)

    def _files(self) -> sealfile.Seal:
        """The seal of the scratch files, read anew at each use and never kept here, so the task's wipe ends it."""
        seal = sealfile.seal_for(self.scratch)
        if seal is None:
            raise CallRefused("scratch")
        return seal

    async def _stored(self, queue: Input) -> tuple[Path | None, str | None]:
        """The file of the call's whole input, or the name of the error's type when it cannot be stored (a full disk):
        the call is answered at once then, and the rest of its input is dropped as it comes (`_fed`)."""
        try:
            return await self._collect(queue), None
        except (CallRefused, EOFError):
            raise  # refused, or given up by the source, which waits for no answer
        except Exception as error:
            return None, type(error).__name__

    async def _collect(self, queue: Input) -> Path:
        """The call's whole input in a sealed scratch file of its own. A stream that ends while the input comes cancels
        this, and a call the source gave up raises `EOFError`: the partial input and its scratch directory go with it,
        so a repetition that never comes leaves nothing."""
        # opened with the seal itself, not by the path: a wipe between the two never makes it a plain file
        path, file = await _new_file(_input_file, self.scratch, self._files())
        try:
            async with bulkio.FileSink(file) as sink:
                more = True
                while more:
                    found = await queue.get()
                    if found is None:
                        raise EOFError("call_end")
                    piece, more = found
                    self.moved()
                    await sink.write(piece)
            await bulkio.run(file.close)
        except BaseException:
            await bulkio.run(_drop, path, file)
            raise
        return path

    def _checked(self, header: dict[str, Any]) -> tuple[list[str], float, int, bool]:
        argv, timeout, limit, has_input = (
            header.get("argv"),
            header.get("timeout"),
            header.get("limit"),
            header.get("input"),
        )
        if not isinstance(argv, list) or not all(isinstance(item, str) for item in argv):
            raise CallRefused("argv")
        kind = classify(argv)
        if kind != header.get("kind") or (kind in pieces.KINDS and (self.contents is None or has_input is not True)):
            raise CallRefused("kind")
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 0 < timeout <= TIMEOUT_MAX:
            raise CallRefused("timeout")
        if type(limit) is not int or not 0 <= limit <= LIMIT_MAX or not isinstance(has_input, bool):
            raise CallRefused("limit")
        return argv, float(timeout), limit, has_input

    async def _run(
        self, call: str, argv: list[str], timeout: float, limit: int, stdin: Path | None, *, seal: sealfile.Seal
    ) -> _Kept:
        """Run the call in the VM once and keep its answer (`_keep`). `seal` seals its output and is dropped before
        the VM runs, so no key of a wiped task stays here for the length of a call. Cancelled (the placement ends), it
        leaves no file."""
        # beside the input; without one this name is never made, and stands for the output whose directory failed
        output = (self.scratch / call if stdin is None else stdin.parent) / "out"
        try:
            self.executions += 1
            try:
                # opened here with the seal, as the input (`_collect`), not later by the shell by its path
                output, file = await _new_file(_output_file, self.scratch, stdin, seal)
                del seal
                try:
                    result = await self._ran(argv, stdin=stdin, timeout=timeout, limit=limit, out=file)
                    if result.stdout:  # a shell that returns its output instead
                        await bulkio.run(file.write, result.stdout)
                finally:
                    # after a time-out a write may still run in its thread: the close waits for it (`sealfile._Writer`)
                    await bulkio.run(file.close)
                size = (await bulkio.run(output.stat)).st_size
            except Exception as error:
                # kept like a result: this answer and every repetition under the ID say `call_failed` at once
                await bulkio.run(_remove, output)
                kept = _Kept(-1, False, output, type(error).__name__)
            except BaseException:
                await bulkio.run(_remove, output)
                raise
            else:
                kept = _Kept(result.returncode, result.truncated, output, size=size)
            return await self._keep(call, kept)
        finally:
            # running until its files are gone: the end of the placement waits for it, and a repetition finds it kept
            try:
                if stdin is not None:
                    await bulkio.run(_remove, stdin)  # its directory stays while it holds the output
            finally:
                self.running.pop(call, None)

    async def _ran(
        self, argv: list[str], *, stdin: Path | None, timeout: float, limit: int, out: BinaryIO
    ) -> ShellResult:
        """Run the call: in the VM, or for a call of `pieces` with what this device keeps of the task's contents."""
        if argv[0] != pieces.NAME:
            return await self.shell(argv, stdin=stdin, timeout=timeout, limit=limit, out=out)
        assert self.contents is not None  # `_checked`: refused without them, as without an input
        assert stdin is not None
        if argv[1] == "have":
            held = await self.contents.have(stdin)
            return ShellResult(0, held[:limit], len(held) > limit)
        if argv[1] == "put":
            await self.contents.put(stdin)
            return ShellResult(0, b"", False)
        tar = stdin.with_name("tar")
        try:
            await self.contents.build(stdin, tar, self._files())
            whole = ["sudo", "-n", jobs.HELPER, "apply", argv[2]]
            return await self.shell(whole, stdin=tar, timeout=timeout, limit=limit, out=out)
        finally:
            await bulkio.run(functools.partial(tar.unlink, missing_ok=True))

    async def _keep(self, call: str, kept: _Kept) -> _Kept:
        """Keep the answer of a call; beyond `KEPT_CALLS` and `KEPT_BYTES` the oldest go. The table is changed before
        the first wait, so no other call sees an answer whose file is being removed."""
        self.kept[call] = kept
        dropped: list[Path] = []
        while len(self.kept) > KEPT_CALLS:
            dropped.append(self.kept.popitem(last=False)[1].output)
        dropped += self._beyond_bytes()
        if dropped:
            await bulkio.run(_remove, *dropped)
        return kept

    def _beyond_bytes(self) -> list[Path]:
        """Take the oldest answers beyond `KEPT_BYTES` out of the table, never the newest nor one being answered
        (`answering`); their files, which the caller removes."""
        total = sum(kept.size for kept in self.kept.values())
        dropped: list[Path] = []
        for call in list(self.kept)[:-1]:
            if total <= KEPT_BYTES:
                break
            if self.kept[call].size and call not in self.answering:
                total -= self.kept[call].size
                dropped.append(self.kept.pop(call).output)
        return dropped

    async def _answer(self, call: str, kept: _Kept, put: Put) -> None:
        """The kept answer as call.out records 0, 1, ... and the `call.close` with their count as the next number; a
        call that failed is the one record `call_failed` (number 0). An output that cannot be read ends with
        `call_failed` as the next number, and is kept as failed from then on."""
        number, failed = 0, kept.failed
        if failed is None:
            try:
                async with contextlib.aclosing(_pieces(kept.output, self._files())) as pieces:
                    async for piece, more in pieces:
                        await put(call, number, record(OUT, {"call": call, "more": more}, piece))
                        self.moved()
                        number += 1
            except _Unreadable as error:
                failed = str(error)
                if self.kept.get(call) is kept:  # not given up meanwhile (`_keep`)
                    self.kept[call] = _Kept(-1, False, kept.output, failed)
                    await bulkio.run(_remove, kept.output)
        if failed is not None:
            await put(call, number, record(REFUSED, {"call": call, "error": FAILED, "detail": failed}))
            return
        closing = {"call": call, "returncode": kept.returncode, "truncated": kept.truncated, "count": number}
        await put(call, number, record(CLOSE, closing))

    async def close(self) -> None:
        """The placement ended and no stream serves it any more: the calls that still run in the VM end, as do its
        long-lived processes, which the end of their stream already told so (`_leave`) and which get `END_SECONDS` for
        it. Then every kept answer goes."""
        running, processes = list(self.running.values()), list(self._served_tasks)
        for task in running:
            task.cancel()
        if processes:
            _ended, late = await asyncio.wait(processes, timeout=END_SECONDS)
            for process in late:
                process.cancel()
        await asyncio.gather(*running, *processes, return_exceptions=True)
        await self.forget()

    async def forget(self) -> None:
        """Every kept output goes (the VM is deleted with its placement)."""
        dropped = [kept.output for kept in self.kept.values()]
        self.kept.clear()
        await bulkio.run(_remove, *dropped)
