"""A work VM on another device than its session's: the calls of the session reach it as sealed records (ML-18 of
docs/platform/runner-host-inventory.md, ADR-1774 V1 and V4, ADR-2020 D-2020-13 and D-2020-14).

The hub places a work start of kind `work` on any eligible device with room (`agent_hub.workplace.store`). The VM then
runs on the target, while the session, its workspace and the records of its VM stay on the session's device (the
source). Every call the manager makes through `shell(...)` (`Deps.shell_for`) - `jobs.start_argv` of `workvm_exec`,
`wait`, `kill` and `list`, the `HELPER apply` of `push`, the `HELPER pack` of `workvm_sync` and `pack_into`, `packfile`
of `fetch_file`, the helper's `version`, `memory` and `crypt`, and the browser helper's `call` and `selftest` - goes
through `RemoteShell` instead of `limactl shell` and returns the same `jobs.ShellResult`; the manager does not see the
difference (one device or two makes none, rule E-92).

**Records.** One paired stream of the placement (the phase `calls` of the stream of #1776,
`agent_runner.runplace.stream` on the device sockets) carries the calls of both directions, multiplexed by a call ID. A
record is sealed for the placement (`RecordSeal`) and, inside, one kind byte, a JSON header line and a body:

- `o` call.open (source to target): `{call, kind, argv, timeout, limit, input}`; `input` tells whether input follows.
- `i` call.data (source to target): `{call, more}` and up to `CHUNK` bytes of the call's input.
- `u` call.out (target to source): `{call, more}` and up to `CHUNK` bytes of the call's output.
- `c` call.close (target to source): `{call, returncode, truncated}` after the last `call.out`.
- `x` call refused (target to source): `{call, error}`, `call_refused` for a call outside the closed list or
  `call_expired` for a call ID whose kept result was given up.

**Zero trust on the target (ADR-820 section 3).** `RemoteServer` runs a `call.open` only when its argv has one of the
shapes of `KINDS` (the helper's commands through `sudo -n` and nothing else) and its timeout and limit stay within
`TIMEOUT_MAX` and `LIMIT_MAX`; anything else is refused `call_refused` before the VM is touched. The argv goes to the
target's own `jobs.Shell` of the VM (`limactl shell` there), never to a host shell.

**Each call once.** The target runs a call ID once for the life of the placement: it keeps the result of the last
`KEPT_CALLS` calls (returncode, truncation and output in a scratch file) and answers a repeated `call.open` of a known
ID from it, so a lost answer or a broken stream never runs a command twice; the IDs of every call it ever ran stay
known, and a repeated ID whose result was given up is refused `call_expired`, never run again. The source, on a broken
stream, opens the stream again and repeats the call under the same ID (`RemoteShell`, at most `ATTEMPTS` times).

**Sealed end to end (rule E-67).** Each record is AES-256-GCM sealed with the placement's call key (`RecordSeal`, a
fresh random nonce per record, the placement and the direction in the associated data), so the hub that hands the
frames on sees ciphertext and lengths only. The call key is the key pair per relay of D-2020-13: the source makes it and
sends it to the target inside the order sealed to the target's device key (`agent_runner.runplace.seal`, #1776). Nothing
is kept at the hub, and the session's workspace never leaves its device except as the input of `HELPER apply`.

Nothing new runs on macOS (D-2020-14): the records travel as frames on the device socket the runner already holds.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import re
import secrets
import tempfile
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO, Protocol

from agent_runner.crypto import aead
from agent_runner.crypto.errors import CryptoError
from agent_runner.workvm import browser_helper, jobs
from agent_runner.workvm.jobs import ShellResult

PHASE = "calls"
"""The phase of the placement's stream that carries the calls (beside `workspace` and `result` of a placed run)."""
CHUNK = 64 * 1024
"""The most bytes of input or output in one record: a sealed record stays far below the stream's record bound."""
OPEN, DATA, OUT, CLOSE, REFUSED = b"o", b"i", b"u", b"c", b"x"
KEPT_CALLS = 1024
"""The results the target keeps for repeated call IDs (the newest; module docstring, "Each call once")."""
ATTEMPTS = 3
"""How often the source repeats one call over a new stream after the stream broke."""
TIMEOUT_MAX = 3600.0
"""The longest timeout a call may name (a `wait` names its wait plus a margin, a sync `SYNC_TIMEOUT`)."""
LIMIT_MAX = 8 * 1024 * 1024 * 1024
"""The most output bytes a call may ask for (a `pack` of `workvm_sync` names `SYNC_LIMIT`)."""
MARGIN = 30.0
"""What the source waits beyond a call's own timeout for its `call.close` before it counts the stream as broken."""
CALL_ID = re.compile(r"[0-9a-f]{32}")
JOB_ID = jobs.JOB_ID_RE
_DIGITS = re.compile(r"(0|[1-9][0-9]{0,15})")
_OFFSET = re.compile(r"(-1|0|[1-9][0-9]{0,15})")
_WAIT = re.compile(r"[0-9]{1,6}(\.[0-9]{1,6})?")
_PREFIX = ("sudo", "-n")


class CallRefused(Exception):
    """The argv of a call has none of the shapes of `KINDS` (`call_refused`)."""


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
        "crypt": lambda a: len(a) == 1 and _DIGITS.fullmatch(a[0]) is not None,
        "apply": lambda a: len(a) == 1 and _root(a[0]),
        "pack": lambda a: len(a) == 1 and _root(a[0]),
        "packfile": lambda a: len(a) == 2 and _absolute(a[0]) and _name(a[1]),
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
    "crypt",
    "apply",
    "pack",
    "packfile",
    "browser.call",
    "browser.selftest",
)
"""The closed list of call kinds (module docstring, "Zero trust"): the commands of the job helper and of the browser
helper the manager runs in a work VM through `shell(...)`. Not in it: the long-lived processes of `spawn` (the relay of
a job's SSH agent, `jobs.agent_argv`) and the browser's screencast (`browser_helper.stream_argv`), which a placed VM
does not offer yet (ML-18, what is left)."""


def classify(argv: Sequence[str]) -> str:
    """The kind of `argv` (`KINDS`), `CallRefused` for any other shape."""
    items = list(argv)
    if len(items) < 4 or tuple(items[:2]) != _PREFIX or not all(isinstance(item, str) for item in items):
        raise CallRefused("shape")
    helper, args = items[2], items[3:]
    if helper == jobs.HELPER:
        found = _job_shape(args)
        if found is not None:
            return found
    if helper == browser_helper.HELPER and args in (["call"], ["selftest"]):
        return f"browser.{args[0]}"
    raise CallRefused("shape")


@dataclass(frozen=True)
class RecordSeal:
    """AES-256-GCM of the records of one placement's calls (module docstring, "Sealed end to end"): a random nonce per
    record, the placement and the direction (`source` sends `o`/`i`, `target` sends `u`/`c`/`x`) in the associated data,
    so a record can neither be read nor turned around by the hub that hands it on."""

    key: bytes
    placement: str

    def seal(self, sender: str, record: bytes) -> bytes:
        return aead.seal_blob(self.key, record, self._aad(sender))

    def open(self, sender: str, blob: bytes) -> bytes:
        """The record `sender` sealed; `CryptoError` for anything else (another key, direction or placement)."""
        return aead.open_blob(self.key, blob, self._aad(sender))

    def _aad(self, sender: str) -> bytes:
        return f"agent-platform/work-calls/v1|{self.placement}|{sender}".encode()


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


class Link(Protocol):
    """One paired end of the placement's stream (`agent_runner.runplace.stream.Guarded`): whole records each way."""

    async def send(self, message: bytes | str) -> None: ...

    async def recv(self) -> bytes | str: ...


Opener = Callable[[], contextlib.AbstractAsyncContextManager[Link]]
"""Opens the source's end of the placement's phase `calls`, paired (`StreamBroken`-like errors when it cannot)."""


class LinkBroken(Exception):
    """The stream of the calls ended; the source opens it again and repeats its open calls under their IDs."""


# -- the session's device ----------------------------------------------------------------------------------------------


class _Sink(Protocol):
    def write(self, data: bytes, /) -> int: ...

    def flush(self) -> None: ...

    def close(self) -> None: ...


@dataclass
class _Pending:
    out: Path | BinaryIO | None
    limit: int
    kept: bytearray = field(default_factory=bytearray)
    size: int = 0
    truncated: bool = False
    done: asyncio.Future[ShellResult] | None = None
    sink: _Sink | None = None


class RemoteShell:
    """The `jobs.Shell` of a placed work VM on the session's device (module docstring): every call is sealed, sent over
    the placement's stream and answered by the target's `RemoteServer`. A call outside `KINDS` is refused here already
    with `EXIT_REFUSED` (the target would refuse it as well). Calls run side by side over one stream (a `wait` of 30 s
    holds no `kill`); a broken stream is opened again and each open call repeated under its ID, which the target runs
    once."""

    def __init__(self, opener: Opener, seal: RecordSeal, *, refused: int = 125) -> None:
        self.opener = opener
        self.seal = seal
        self.refused = refused
        self._link: Link | None = None
        self._manager: contextlib.AbstractAsyncContextManager[Link] | None = None
        self._reader: asyncio.Task[None] | None = None
        self._pending: dict[str, _Pending] = {}
        self._lock = asyncio.Lock()
        self._send = asyncio.Lock()

    async def __call__(
        self,
        argv: Sequence[str],
        *,
        stdin: bytes | Path | None,
        timeout: float,
        limit: int,
        out: Path | BinaryIO | None = None,
    ) -> ShellResult:
        try:
            kind = classify(argv)
        except CallRefused:
            return ShellResult(self.refused, b"", False)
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
        for attempt in range(ATTEMPTS):
            if attempt and start is not None and out is not None and not isinstance(out, Path):
                out.seek(start)  # the repetition answers the whole output again: what the broken one wrote goes
                out.truncate()
            pending = self._pending[call] = _Pending(out, limit)
            pending.done = asyncio.get_running_loop().create_future()
            try:
                link = await self._connected()
                await self._put(link, record(OPEN, header))
                await self._input(link, call, stdin)
                return await asyncio.wait_for(asyncio.shield(pending.done), timeout + MARGIN)
            except (LinkBroken, TimeoutError):
                await self._drop()
                if attempt == ATTEMPTS - 1:
                    raise
            finally:
                found = self._pending.pop(call, None)
                if found is not None and found.sink is not None:
                    found.sink.close()
        raise LinkBroken("attempts")  # pragma: no cover - the loop returns or raises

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
            self._reader = asyncio.ensure_future(self._read(link))
            return link

    async def _drop(self) -> None:
        async with self._lock:
            link, manager, reader = self._link, self._manager, self._reader
            self._link = self._manager = self._reader = None
        if reader is not None:
            reader.cancel()
            with contextlib.suppress(BaseException):
                await reader
        if manager is not None and link is not None:
            with contextlib.suppress(Exception):
                await manager.__aexit__(None, None, None)

    async def close(self) -> None:
        """End the stream (the VM's release or the end of its session)."""
        await self._drop()

    async def _put(self, link: Link, plain: bytes) -> None:
        sealed = self.seal.seal("source", plain)
        async with self._send:
            try:
                await link.send(sealed)
            except Exception as error:
                raise LinkBroken(type(error).__name__) from None

    async def _input(self, link: Link, call: str, stdin: bytes | Path | None) -> None:
        if stdin is None:
            return
        async for piece, more in _chunks(stdin):
            await self._put(link, record(DATA, {"call": call, "more": more}, piece))

    async def _read(self, link: Link) -> None:
        """Hand each answer record to its call; a broken stream fails every open call (they are repeated)."""
        try:
            while True:
                message = await link.recv()
                if not isinstance(message, bytes):
                    raise LinkBroken("record_invalid")
                kind, header, body = parse_record(self.seal.open("target", message))
                pending = self._pending.get(header["call"])
                if pending is None or pending.done is None or pending.done.done():
                    continue  # the answer of a call that was given up or already answered
                self._answer(pending, kind, header, body)
        except asyncio.CancelledError:
            raise
        except Exception:
            for pending in self._pending.values():
                if pending.done is not None and not pending.done.done():
                    pending.done.set_exception(LinkBroken("stream"))

    def _answer(self, pending: _Pending, kind: bytes, header: dict[str, Any], body: bytes) -> None:
        assert pending.done is not None
        if kind == OUT:
            self._take(pending, body)
        elif kind == CLOSE:
            code, truncated = header.get("returncode"), header.get("truncated")
            if type(code) is not int or not isinstance(truncated, bool):
                pending.done.set_exception(LinkBroken("record_invalid"))
                return
            stdout = bytes(pending.kept) if pending.out is None else b""
            if pending.sink is None and isinstance(pending.out, Path):
                pending.sink = pending.out.open("wb")  # an empty output is an empty file, as `limactl shell` writes it
            if pending.sink is not None:
                pending.sink.flush()
            pending.done.set_result(ShellResult(code, stdout, truncated or pending.truncated))
        elif kind == REFUSED:
            pending.done.set_result(ShellResult(self.refused, b"", False))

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


def _forget(inputs: dict[str, Any], call: str, _done: object) -> None:
    """The input queue of a call goes with the call's answer task (a repeated `call.data` then finds none)."""
    inputs.pop(call, None)


@dataclass
class _Kept:
    returncode: int
    truncated: bool
    output: Path


class RemoteServer:
    """The target's side of one placed work VM (module docstring): it runs the calls of the placement's stream in the
    VM through `shell` (the target's own `jobs.Shell` of the VM, `limactl shell` there) once each and answers them.
    `served` is the time of the last call it served, which the target's idle pass reads like the last call of its own
    VMs.

    A call runs only once its whole input arrived, as a task of the server, not of the stream: a stream that breaks
    while the input comes ran nothing (the repetition sends the input again), and one that breaks while the call runs
    leaves it running - the repetition under the same ID waits for it and gets its kept answer."""

    def __init__(
        self,
        shell: jobs.Shell,
        seal: RecordSeal,
        *,
        scratch: Path,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.shell = shell
        self.seal = seal
        self.scratch = scratch
        self.clock = clock
        self.served: float | None = None
        self.ran: set[str] = set()
        """Every call ID this placement ever ran (module docstring: a known ID is never run again)."""
        self.kept: OrderedDict[str, _Kept] = OrderedDict()
        self.running: dict[str, asyncio.Task[_Kept]] = {}
        self.executions = 0
        """How many calls reached the VM (a measure of "each call once" for the device's own checks and tests)."""

    async def serve(self, link: Link) -> None:
        """Serve one stream of the placement until it ends: its calls run side by side, each answer is sent whole."""
        inputs: dict[str, asyncio.Queue[tuple[bytes, bool]]] = {}
        tasks: set[asyncio.Task[None]] = set()
        send = asyncio.Lock()

        async def put(plain: bytes) -> None:
            async with send:
                await link.send(self.seal.seal("target", plain))

        try:
            while True:
                message = await link.recv()
                if not isinstance(message, bytes):
                    return
                try:
                    kind, header, body = parse_record(self.seal.open("source", message))
                except (CryptoError, ValueError):
                    return  # a record that does not open or read: this stream ends, the source opens a new one
                call = header["call"]
                if kind == DATA:
                    queue = inputs.get(call)
                    if queue is not None:
                        queue.put_nowait((body, header.get("more") is True))
                    continue
                if kind != OPEN:
                    return
                queue = inputs[call] = asyncio.Queue()
                task = asyncio.ensure_future(self._answered(header, queue, put))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
                task.add_done_callback(functools.partial(_forget, inputs, call))
        finally:
            for task in list(tasks):
                task.cancel()

    async def _answered(
        self,
        header: dict[str, Any],
        queue: asyncio.Queue[tuple[bytes, bool]],
        put: Callable[[bytes], Awaitable[None]],
    ) -> None:
        """`_call` as a task of one stream: a stream that ends while it answers ends only this answer (the call itself
        runs on as a task of the server, and the source's repetition under the same ID gets its kept answer)."""
        with contextlib.suppress(Exception):
            await self._call(header, queue, put)

    async def _call(
        self,
        header: dict[str, Any],
        queue: asyncio.Queue[tuple[bytes, bool]],
        put: Callable[[bytes], Awaitable[None]],
    ) -> None:
        call = str(header["call"])
        try:
            argv, timeout, limit, has_input = self._checked(header)
        except CallRefused:
            await put(record(REFUSED, {"call": call, "error": "call_refused"}))
            return
        self.served = self.clock()
        found = self.kept.get(call)
        task = self.running.get(call)
        if found is None and task is None:
            if call in self.ran:
                await put(record(REFUSED, {"call": call, "error": "call_expired"}))
                return
            # the whole input first, per stream: a stream that breaks now ran nothing (class docstring)
            stdin = await self._collect(queue) if has_input else None
            found, task = self.kept.get(call), self.running.get(call)  # another stream may have run it meanwhile
            if found is None and task is None:
                if call in self.ran:
                    await put(record(REFUSED, {"call": call, "error": "call_expired"}))
                    return
                self.ran.add(call)
                task = self.running[call] = asyncio.ensure_future(self._run(call, argv, timeout, limit, stdin))
            elif stdin is not None:
                stdin.unlink(missing_ok=True)
        if found is None:
            assert task is not None
            found = await asyncio.shield(task)
        await self._answer(call, found, put)

    async def _collect(self, queue: asyncio.Queue[tuple[bytes, bool]]) -> Path:
        """The call's whole input in a scratch file of its own."""
        self.scratch.mkdir(parents=True, exist_ok=True)
        directory = Path(await asyncio.to_thread(tempfile.mkdtemp, dir=self.scratch))
        path = directory / "in"
        with path.open("wb") as handle:
            while True:
                piece, more = await queue.get()
                handle.write(piece)
                if not more:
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
        if classify(argv) != header.get("kind"):
            raise CallRefused("kind")
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 0 < timeout <= TIMEOUT_MAX:
            raise CallRefused("timeout")
        if type(limit) is not int or not 0 <= limit <= LIMIT_MAX or not isinstance(has_input, bool):
            raise CallRefused("limit")
        return argv, float(timeout), limit, has_input

    async def _run(self, call: str, argv: list[str], timeout: float, limit: int, stdin: Path | None) -> _Kept:
        """Run the call in the VM once and keep its answer (`KEPT_CALLS`)."""
        self.scratch.mkdir(parents=True, exist_ok=True)
        directory = (
            stdin.parent if stdin is not None else Path(await asyncio.to_thread(tempfile.mkdtemp, dir=self.scratch))
        )
        output = directory / "out"
        try:
            self.executions += 1
            result = await self.shell(argv, stdin=stdin, timeout=timeout, limit=limit, out=output)
            if not output.exists():
                output.write_bytes(result.stdout)
            kept = _Kept(result.returncode, result.truncated, output)
            self.kept[call] = kept
            while len(self.kept) > KEPT_CALLS:
                _old, dropped = self.kept.popitem(last=False)
                dropped.output.unlink(missing_ok=True)
                with contextlib.suppress(OSError):
                    dropped.output.parent.rmdir()
            return kept
        finally:
            if stdin is not None:
                stdin.unlink(missing_ok=True)
            self.running.pop(call, None)

    async def _answer(self, call: str, kept: _Kept, put: Callable[[bytes], Awaitable[None]]) -> None:
        handle = await asyncio.to_thread(kept.output.open, "rb")
        try:
            piece = await asyncio.to_thread(handle.read, CHUNK)
            while piece:
                following = await asyncio.to_thread(handle.read, CHUNK)
                await put(record(OUT, {"call": call, "more": bool(following)}, piece))
                piece = following
        finally:
            handle.close()
        await put(record(CLOSE, {"call": call, "returncode": kept.returncode, "truncated": kept.truncated}))

    def forget(self) -> None:
        """The placement ended: every kept output goes (the VM is deleted with it)."""
        for kept in self.kept.values():
            kept.output.unlink(missing_ok=True)
            with contextlib.suppress(OSError):
                kept.output.parent.rmdir()
        self.kept.clear()
