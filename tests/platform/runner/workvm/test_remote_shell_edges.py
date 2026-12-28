"""The edges of the calls of a placed work VM (ML-18, `agent_runner.workvm.remote`; Review 1 pass 3 and Review 2 pass 1
of #2142): every kind of the closed list, an input from a file, the time-out and the end of the attempts, an opener that
fails, a call that raises in the target's shell, a cancelled input, the target's checks of a call, its forgetting of the
kept answers, and records the source or the target cannot read.

`test_remote_shell.py` holds the acceptance (the same work on one device and on two); this file reuses its VM and its
stream stand-in (`SimVm`, `Hub`, `placed`) and adds a scripted target (`scripted`) for answers a real target never
sends.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import gc
import tempfile
import threading
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, BinaryIO

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from agent_runner import sealfile, taskkeys
from agent_runner.crypto.errors import CryptoError
from agent_runner.vm.lima import EXIT_TIMEOUT
from agent_runner.vnc import screen
from agent_runner.workvm import browser_helper, jobmemory, jobs, remote
from agent_runner.workvm.jobs import ShellResult
from agent_runner.workvm.shell import SlotCommand, VmShell
from tests.platform.runner.workvm.test_remote_shell import JOBS, TASK, SimVm, placed, seal

HELPER = jobs.HELPER
UPLOAD = browser_helper.UPLOADS + "/0123456789abcdef"


class Recorder:
    """A VM's shell that answers every call with its argv and the input it got, and never writes `out` (the target
    then keeps the returned output itself); `raises` names the commands that raise instead."""

    def __init__(self, raises: tuple[str, ...] = ()) -> None:
        self.calls: list[tuple[tuple[str, ...], bytes | None]] = []
        self.raises = raises

    async def __call__(
        self, argv: Any, *, stdin: bytes | Path | None, timeout: float, limit: int, out: Path | BinaryIO | None = None
    ) -> ShellResult:
        data = sealfile.read_bytes(stdin) if isinstance(stdin, Path) else stdin
        self.calls.append((tuple(argv), data))
        if argv[3] in self.raises:
            raise OSError("limactl went away")
        return ShellResult(0, " ".join(argv[2:]).encode() + b"|" + (data or b"")[:16], False)


async def until(condition: Callable[[], bool]) -> None:
    """Wait until `condition` holds, at most five seconds."""
    async with asyncio.timeout(5.0):
        while not condition():
            await asyncio.sleep(0.01)


def write_out(out: Path | BinaryIO | None, data: bytes) -> None:
    """Write a call's output as the real shell does (`bulkio.FileSink`): through an opened file, or by the path."""
    assert out is not None
    if isinstance(out, Path):
        sealfile.write_bytes(out, data)
    else:
        out.write(data)


class Pipe:
    """One end of a scripted stream: whole messages each way, `ConnectionError` once it ended."""

    def __init__(self, inbox: asyncio.Queue[bytes | str | None], outbox: asyncio.Queue[bytes | str | None]) -> None:
        self.inbox, self.outbox = inbox, outbox

    async def send(self, message: bytes | str) -> None:
        await self.outbox.put(message)

    async def recv(self) -> bytes | str:
        message = await self.inbox.get()
        if message is None:
            raise ConnectionError("ended")
        return message


Answer = Callable[[str], list[bytes | str]]
"""The scripted target's records for the call it was sent (by its ID)."""


def scripted(answer: Answer) -> tuple[remote.Opener, list[int]]:
    """An opener of streams to a scripted target: on each stream it reads the source's first record and sends what
    `answer` gives for its call, then nothing more. The list counts the streams opened."""
    opened = [0]

    @contextlib.asynccontextmanager
    async def opener() -> AsyncIterator[remote.Link]:
        opened[0] += 1
        to_target: asyncio.Queue[bytes | str | None] = asyncio.Queue()
        to_source: asyncio.Queue[bytes | str | None] = asyncio.Queue()

        async def target() -> None:
            message = await to_target.get()
            assert isinstance(message, bytes)
            call = message[:16].hex()
            for reply in answer(call):
                await to_source.put(reply)

        task = asyncio.ensure_future(target())
        try:
            yield Pipe(to_source, to_target)
        finally:
            task.cancel()
            to_source.put_nowait(None)

    return opener, opened


def argv_of(kind: str) -> list[str]:
    return {
        "memory": ["sudo", "-n", HELPER, "memory", JOBS[0]],
        "disk": jobmemory.disk_argv(JOBS[0]),
        "crypt": ["sudo", "-n", HELPER, "crypt", "3"],
        "packfile": ["sudo", "-n", HELPER, "packfile", "/workspace/out", "result.json"],
        "collect": jobs.collect_argv(20, 1024),
        "browser.call": ["sudo", "-n", browser_helper.HELPER, "call"],
        "browser.selftest": ["sudo", "-n", browser_helper.HELPER, "selftest"],
        "browser.upload": browser_helper.upload_argv(UPLOAD),
        "vnc.start": screen.argv("start"),
        "vnc.stop": screen.argv("stop"),
    }[kind]


def test_every_kind_of_the_list_reaches_the_vm_and_answers_alike(tmp_path: Path) -> None:
    """The kinds the work of `test_remote_shell.py` does not use, some with an input, run in the VM once each and answer
    what the VM's own shell answers; the VM writes no output file, so the target keeps the output the shell returned
    (`RemoteServer._run`)."""

    async def scene() -> None:
        own, vm = Recorder(), Recorder()
        shell, _hub = placed(vm, tmp_path)  # type: ignore[arg-type]
        inputs = {
            "browser.call": b'{"tool": "navigate"}',
            "collect": b'["out"]',
            "browser.upload": b"the packed files",
            "vnc.start": b"Abcd1234\n",
        }
        kinds = ("memory", "disk", "crypt", "packfile", "collect", *remote.KINDS[remote.KINDS.index("browser.call") :])
        assert set(inputs) < set(kinds)
        for kind in kinds:
            stdin = inputs.get(kind)
            expected = await own(argv_of(kind), stdin=stdin, timeout=5.0, limit=4096)
            assert remote.classify(argv_of(kind)) == kind
            assert await shell(argv_of(kind), stdin=stdin, timeout=5.0, limit=4096) == expected, kind
        assert vm.calls == own.calls
        await shell.close()

    asyncio.run(scene())


@pytest.mark.parametrize(
    "argv",
    [
        ["sudo", "-n", "/bin/sh", "-c", "id", "sh", UPLOAD],
        ["sudo", "-n", "/bin/sh", "-c", browser_helper.UPLOAD_SCRIPT + "; id", "sh", UPLOAD],
        [*browser_helper.upload_argv(UPLOAD), UPLOAD],
        browser_helper.upload_argv("/etc"),
        browser_helper.upload_argv(browser_helper.UPLOADS),
        browser_helper.upload_argv(UPLOAD + "\n"),
        browser_helper.upload_argv(UPLOAD + "/../../../../etc"),
        browser_helper.upload_argv(browser_helper.UPLOADS + "/../0123456789abcd"),
        screen.argv("connect"),  # a long-lived process, no call
        screen.argv("status"),
        [*screen.argv("start"), "more"],
    ],
)
def test_only_the_upload_script_and_the_screens_commands_pass(argv: list[str]) -> None:
    """The one shell script of the closed list passes only as it is and only into a directory `browser_upload` makes."""
    with pytest.raises(remote.CallRefused):
        remote.classify(argv)


def test_an_input_from_a_file_arrives_whole(tmp_path: Path) -> None:
    """An input given as a file (`_chunks`): several records of `CHUNK` and a short last one, and an empty file as one
    empty record; the VM gets each input byte for byte."""
    big = tmp_path / "big.in"
    big.write_bytes(bytes(range(256)) * ((2 * remote.CHUNK) // 256 + 3))
    empty = tmp_path / "empty.in"
    empty.write_bytes(b"")

    async def scene() -> None:
        vm = Recorder()
        shell, _hub = placed(vm, tmp_path)  # type: ignore[arg-type]
        for path in (big, empty):
            result = await shell(argv_of("browser.call"), stdin=path, timeout=5.0, limit=64)
            assert result.returncode == 0
        assert [data for _argv, data in vm.calls] == [big.read_bytes(), b""]
        await shell.close()

    asyncio.run(scene())


def test_a_call_without_an_answer_times_out_after_its_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    """A target that never answers: each attempt waits the call's time-out and `MARGIN`, drops its stream and opens a
    new one; after `ATTEMPTS` the call raises `TimeoutError`."""
    monkeypatch.setattr(remote, "MARGIN", 0.05)
    opener, opened = scripted(lambda _call: [])

    async def scene() -> None:
        shell = remote.RemoteShell(opener, seal())
        with pytest.raises(TimeoutError):
            await shell(jobs.version_argv(), stdin=None, timeout=0.05, limit=64)
        await shell.close()

    asyncio.run(scene())
    assert opened[0] == remote.ATTEMPTS


def test_an_unreadable_answer_ends_the_attempts_with_a_broken_stream() -> None:
    """A `call.close` without a whole number as its code, a record that is no bytes, a record sealed with another key, a
    record of a kind no target sends, and a refusal after a part of the output each count the stream as broken: every
    attempt opens a new stream, and after `ATTEMPTS` the call raises `LinkBroken`."""
    keys = seal()
    other = seal()
    answers: dict[str, Answer] = {
        "close without a code": lambda call: [
            remote.sealed(keys, "target", 0, remote.CLOSE, {"call": call, "returncode": "0", "truncated": False})
        ],
        "a text message": lambda _call: ["not a record"],
        "another key": lambda call: [
            remote.sealed(other, "target", 0, remote.CLOSE, {"call": call, "returncode": 0, "truncated": False})
        ],
        "a kind of the source": lambda call: [
            remote.sealed(keys, "target", 0, remote.DATA, {"call": call, "more": False, "count": 1})
        ],
        "a refusal after an output": lambda call: [
            remote.sealed(keys, "target", 0, remote.OUT, {"call": call}, body=b"part"),
            remote.sealed(keys, "target", 1, remote.REFUSED, {"call": call, "error": "call_refused"}),
        ],
    }

    async def one(answer: Answer) -> int:
        opener, opened = scripted(answer)
        shell = remote.RemoteShell(opener, keys)
        with pytest.raises(remote.LinkBroken):
            await shell(jobs.version_argv(), stdin=None, timeout=5.0, limit=64)
        await shell.close()
        return opened[0]

    for name, answer in answers.items():
        assert asyncio.run(one(answer)) == remote.ATTEMPTS, name


def test_an_empty_answer_leaves_an_empty_output_file(tmp_path: Path) -> None:
    """An answer without any output, for a caller that named a path: the file is there and empty, as the VM's own shell
    leaves it, and nothing of an older file at that path stays."""
    keys = seal()
    closing = {"returncode": 0, "truncated": False, "count": 0}
    opener, opened = scripted(lambda call: [remote.sealed(keys, "target", 0, remote.CLOSE, {"call": call, **closing})])
    out = tmp_path / "out"
    out.write_bytes(b"of an older call")

    async def scene() -> ShellResult:
        shell = remote.RemoteShell(opener, keys)
        try:
            return await shell(jobs.version_argv(), stdin=None, timeout=5.0, limit=64, out=out)
        finally:
            await shell.close()

    assert asyncio.run(scene()) == ShellResult(0, b"", False)
    assert out.read_bytes() == b""
    assert opened[0] == 1


def test_a_refusal_of_the_target_reaches_the_caller_as_the_refused_code() -> None:
    """A `call refused` record (`call_refused`, number 0) is answered as the source's own refusal: exit `refused`, no
    output, one stream."""
    keys = seal()
    opener, opened = scripted(
        lambda call: [remote.sealed(keys, "target", 0, remote.REFUSED, {"call": call, "error": "call_refused"})]
    )

    async def scene() -> ShellResult:
        shell = remote.RemoteShell(opener, keys, refused=125)
        try:
            return await shell(jobs.version_argv(), stdin=None, timeout=5.0, limit=64)
        finally:
            await shell.close()

    assert asyncio.run(scene()) == ShellResult(125, b"", False)
    assert opened[0] == 1


def test_an_opener_that_fails_drops_no_stream_of_another_call(tmp_path: Path) -> None:
    """Two calls at once; the opener of the first fails (the device socket was down for a moment) while the second
    opens a stream after it: the failed attempt drops nothing - the second call's stream stays and the second call is
    not repeated -, and the first call's next attempt goes over that stream. Two opens, one stream, each call once."""
    vm = SimVm(tmp_path / "vm")
    shell, hub = placed(vm, tmp_path)
    opens = [0]

    @contextlib.asynccontextmanager
    async def flaky() -> AsyncIterator[remote.Link]:
        opens[0] += 1
        if opens[0] == 1:
            # the first open takes a moment and fails: the second call waits for the lock meanwhile and opens the
            # stream before the failed attempt is handled, so dropping "the current stream" would end that one
            await asyncio.sleep(0.05)
            raise ConnectionError("device socket down")
        async with hub.opener() as link:
            yield link

    shell.opener = flaky

    async def scene() -> list[ShellResult]:
        try:
            return list(
                await asyncio.gather(
                    shell(jobs.version_argv(), stdin=None, timeout=10.0, limit=64),
                    shell(jobs.list_argv(), stdin=None, timeout=10.0, limit=jobs.LIST_LIMIT),
                )
            )
        finally:
            await shell.close()

    version, listed = asyncio.run(scene())
    assert jobs.helper_version(version) == jobs.HELPER_VERSION
    assert jobs.parse_list(listed) == []
    assert opens[0] == 2
    assert hub.streams == 1
    assert sorted(call[3] for call in vm.calls) == ["list", "version"]


def test_a_call_that_raises_in_the_target_fails_at_once(tmp_path: Path) -> None:
    """The target's shell raises: the source raises `CallFailed` at once (no wait for the call's time-out and
    `MARGIN`, no `call_expired`), the VM saw the call once, and a repetition of the same call ID on a new stream gets
    the same `call_failed` from the kept failure, not a second run."""
    vm = Recorder(raises=("crypt",))

    async def scene() -> None:
        shell, hub = placed(vm, tmp_path)  # type: ignore[arg-type]
        begun = time.monotonic()
        with pytest.raises(remote.CallFailed, match="OSError"):
            await shell(argv_of("crypt"), stdin=None, timeout=60.0, limit=64)
        assert time.monotonic() - begun < 5.0
        assert hub.streams == 1
        keys = hub.server.seal
        call = next(iter(hub.server.kept))
        header = {"call": call, "kind": "crypt", "argv": argv_of("crypt"), "timeout": 5.0, "limit": 64, "input": False}
        async with hub.opener() as link:
            await link.send(remote.sealed(keys, "source", 0, remote.OPEN, header))
            message = await link.recv()
            assert isinstance(message, bytes)
            kind, answer, _body, number = remote.opened(keys, "target", message)
        assert (kind, answer["error"], answer["detail"], number) == (remote.REFUSED, "call_failed", "OSError", 0)
        await shell.close()

    asyncio.run(scene())
    assert len(vm.calls) == 1


def test_an_input_cut_off_leaves_no_scratch_file(tmp_path: Path) -> None:
    """The stream ends while a call's input comes: the call never runs, and its partial input and scratch directory are
    removed (`_collect`)."""
    vm = Recorder()
    scratch = tmp_path / "kept"

    async def scene() -> None:
        shell, hub = placed(vm, tmp_path)  # type: ignore[arg-type]
        keys = hub.server.seal
        call = "4" * 32
        argv = argv_of("browser.call")
        header = {"call": call, "kind": "browser.call", "argv": argv, "timeout": 5.0, "limit": 64, "input": True}
        async with hub.opener() as link:
            await link.send(remote.sealed(keys, "source", 0, remote.OPEN, header))
            await link.send(remote.sealed(keys, "source", 1, remote.DATA, {"call": call, "more": True}, body=b"x" * 99))
            for _ in range(50):
                await asyncio.sleep(0.01)
                if any(scratch.rglob("in")):
                    break
            assert any(scratch.rglob("in")), "the partial input was being written"
        await asyncio.sleep(0.05)
        await shell.close()

    asyncio.run(scene())
    assert vm.calls == []
    assert list(scratch.rglob("*")) == []


@pytest.mark.parametrize("writes", [True, False], ids=["the-shell-writes-the-output", "the-shell-returns-it"])
def test_what_a_call_leaves_on_the_disk_opens_with_the_tasks_key_alone(tmp_path: Path, writes: bool) -> None:
    """The input while the call runs and the kept output are sealed on the target's disk (ADR-776 section 2b), the VM
    and the source get them plain; a copy of either (a freed block, what a crash left) opens no more once the task's
    key is destroyed."""
    pushed, answered = b"the pushed workspace " * 20_000, b"the command's answer " * 20_000
    stored: list[bytes] = []

    async def vm(
        _argv: Any, *, stdin: bytes | Path | None, out: Path | BinaryIO | None = None, **_options: Any
    ) -> ShellResult:
        assert isinstance(stdin, Path)
        stored.append(stdin.read_bytes())
        assert sealfile.read_bytes(stdin) == pushed
        if not writes:
            return ShellResult(0, answered, False)
        write_out(out, answered)
        return ShellResult(0, b"", False)

    async def scene() -> None:
        shell, _hub = placed(vm, tmp_path)  # type: ignore[arg-type]
        result = await shell(argv_of("browser.call"), stdin=pushed, timeout=5.0, limit=1 << 20)
        assert result == ShellResult(0, answered, False)
        await shell.close()

    asyncio.run(scene())
    [output] = [path for path in (tmp_path / "kept").rglob("*") if path.is_file()]  # the input went after the call
    stored.append(output.read_bytes())
    task = sealfile.task_seal(TASK)
    copies = [tmp_path / "copy-in", tmp_path / "copy-out"]
    for copy, raw, plain in zip(copies, stored, (pushed, answered), strict=True):
        assert raw.startswith(sealfile.MAGIC)
        assert plain[:20] not in raw
        copy.write_bytes(raw)
        assert sealfile.read_bytes(copy, task) == plain
    assert taskkeys.current().destroy(TASK)
    for copy in copies:
        with pytest.raises(CryptoError):
            sealfile.read_bytes(copy, sealfile.task_seal(TASK))  # a new key of the task, made here


def test_a_target_whose_task_was_wiped_takes_no_call(tmp_path: Path) -> None:
    """The wipe drops the seal of the scratch directory a moment before the placement ends (`sealfile.forget`): a call
    that still comes is refused, also one answered before, and writes nothing; without the refusal its input would lie
    on the disk in plaintext."""
    vm = Recorder()

    async def scene() -> None:
        shell, hub = placed(vm, tmp_path)  # type: ignore[arg-type]
        assert (await shell(argv_of("browser.call"), stdin=b"before", timeout=5.0, limit=64)).returncode == 0
        [answered] = hub.server.kept
        before = sorted((tmp_path / "kept").rglob("*"))
        sealfile.forget(TASK)
        late = await shell(argv_of("browser.call"), stdin=b"the late input", timeout=5.0, limit=64)
        assert late == ShellResult(125, b"", False)
        argv = argv_of("browser.call")
        header = {"call": answered, "kind": "browser.call", "argv": argv, "timeout": 5.0, "limit": 64, "input": True}
        async with hub.opener() as link:
            await link.send(remote.sealed(hub.server.seal, "source", 0, remote.OPEN, header))
            message = await asyncio.wait_for(link.recv(), 5.0)
            assert isinstance(message, bytes)
            kind, answer, _body, _number = remote.opened(hub.server.seal, "target", message)
        assert (kind, answer["error"]) == (remote.REFUSED, "call_refused")
        assert sorted((tmp_path / "kept").rglob("*")) == before
        await shell.close()

    asyncio.run(scene())
    assert [data for _argv, data in vm.calls] == [b"before"]


def test_a_wipe_during_a_call_leaves_its_output_sealed(tmp_path: Path) -> None:
    """The wipe drops the seal of the scratch directory while the VM runs the call: the output that comes after it is
    still sealed, because the target opened its file before the call and not the shell by its path. The target can read
    it no more, so the source hears `call_refused` instead of waiting for an answer."""
    answered = b"the command's answer " * 20_000

    async def vm(_argv: Any, *, out: Path | BinaryIO | None = None, **_options: Any) -> ShellResult:
        sealfile.forget(TASK)
        write_out(out, answered)
        return ShellResult(0, b"", False)

    async def scene() -> None:
        shell, hub = placed(vm, tmp_path)  # type: ignore[arg-type]
        call = shell(argv_of("browser.call"), stdin=b"in", timeout=5.0, limit=1 << 20)
        assert await asyncio.wait_for(call, 10.0) == ShellResult(125, b"", False)
        [kept] = hub.server.kept.values()
        raw = kept.output.read_bytes()
        assert raw.startswith(sealfile.MAGIC)
        assert answered[:20] not in raw
        await shell.close()

    asyncio.run(scene())


@pytest.mark.parametrize("stalled", ["input", "vm", "output"])
def test_a_wipe_during_a_stalled_call_leaves_no_key_of_the_task(tmp_path: Path, stalled: str) -> None:
    """The wipe comes while a call waits for the rest of its input, for the VM, or for a source that takes no more of
    its answer: nothing in this process holds the task's seal any more, however long the wait still is. An answer that
    began goes out whole, since its open file needs only the key of that file; the call is refused otherwise."""
    wiped = "0193002d-0000-7000-8000-0000000000b8"  # a task of this test alone: every seal of it is counted
    output = b"o" * (3 * remote.CHUNK)
    scratch = tmp_path / "kept"

    def seals() -> int:
        return sum(type(found) is sealfile.Seal and found.task_id == wiped for found in gc.get_objects())

    async def scene() -> list[bytes]:
        reached, go = asyncio.Event(), asyncio.Event()

        async def vm(_argv: Any, *, out: Path | BinaryIO | None = None, **_options: Any) -> ShellResult:
            reached.set()
            if stalled == "vm":
                await go.wait()
            write_out(out, output)
            return ShellResult(0, b"", False)

        shell, hub = placed(vm, tmp_path)  # type: ignore[arg-type]
        sealfile.bind(scratch, sealfile.task_seal(wiped))
        keys, call, argv = hub.server.seal, "a" * 32, argv_of("browser.call")
        inbox: asyncio.Queue[bytes | str | None] = asyncio.Queue()
        outbox: asyncio.Queue[bytes | str | None] = asyncio.Queue(maxsize=1)  # the second record waits for the source
        source = Pipe(outbox, inbox)
        serving = asyncio.ensure_future(hub.server.serve(Pipe(inbox, outbox)))
        header = {"call": call, "kind": "browser.call", "argv": argv, "timeout": 5.0, "limit": 1 << 20, "input": True}
        last = remote.sealed(keys, "source", 2, remote.DATA, {"call": call, "more": False, "count": 2}, body=b"put")
        await source.send(remote.sealed(keys, "source", 0, remote.OPEN, header))
        await source.send(remote.sealed(keys, "source", 1, remote.DATA, {"call": call, "more": True}, body=b"in"))
        if stalled != "input":
            await source.send(last)
        stages: dict[str, Callable[[], bool]] = {
            "input": lambda: any(scratch.rglob("in")),
            "vm": reached.is_set,
            "output": outbox.full,
        }
        await until(stages[stalled])
        assert seals() > 0
        sealfile.forget(wiped)
        await until(lambda: seals() == 0)
        if stalled == "input":
            await source.send(last)
        go.set()
        kinds: list[bytes] = []
        while not kinds or kinds[-1] == remote.OUT:
            kinds.append((await next_answer(source, keys))[0])
        serving.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await serving
        await shell.close()
        return kinds

    whole = [remote.OUT, remote.OUT, remote.OUT, remote.CLOSE]
    assert asyncio.run(scene()) == (whole if stalled == "output" else [remote.REFUSED])


async def next_answer(link: remote.Link, keys: remote.RecordSeal) -> tuple[bytes, Any, Any, int]:
    """The target's next record: its kind, error, detail and number."""
    message = await asyncio.wait_for(link.recv(), 5.0)
    assert isinstance(message, bytes)
    kind, header, _body, number = remote.opened(keys, "target", message)
    return kind, header.get("error"), header.get("detail"), number


FAILED = (remote.REFUSED, "call_failed", "OSError", 0)


@pytest.mark.parametrize("step", ["open", "write", "close"])
def test_an_input_file_that_cannot_be_opened_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """The disk is full once the input's file exists, at its open, at a write or at its close: the source hears
    `call_failed` at once, a repetition of the ID as well, the file and its directory go, and the VM sees nothing."""
    vm = Recorder()
    scratch = tmp_path / "kept"
    open_write = sealfile.open_write

    def no_space(*_args: Any) -> int:
        raise OSError(errno.ENOSPC, "No space left on device")

    def full(path: Path, seal: sealfile.Seal) -> BinaryIO:
        file = open_write(path, seal)
        assert path.exists()
        if step == "open":
            file.close()
            no_space()
        elif step == "write":
            monkeypatch.setattr(file, "write", no_space)
        else:
            monkeypatch.setattr(file, "_raw", Full(file._raw))  # type: ignore[attr-defined]
        return file

    async def scene() -> None:
        shell, hub = placed(vm, tmp_path)  # type: ignore[arg-type]
        monkeypatch.setattr(sealfile, "open_write", full)
        keys, call, argv = hub.server.seal, "7" * 32, argv_of("browser.call")
        header = {"call": call, "kind": "browser.call", "argv": argv, "timeout": 5.0, "limit": 64, "input": True}
        async with hub.opener() as link:
            await link.send(remote.sealed(keys, "source", 0, remote.OPEN, header))
            if step != "open":  # its answer comes before any input
                last = {"call": call, "more": False, "count": 1}
                await link.send(remote.sealed(keys, "source", 1, remote.DATA, last, body=b"input"))
            assert await next_answer(link, keys) == FAILED
        assert hub.server.running == {}
        assert list(scratch.iterdir()) == []
        async with hub.opener() as link:  # the repetition needs no input
            await link.send(remote.sealed(keys, "source", 0, remote.OPEN, header))
            assert await next_answer(link, keys) == FAILED
        await shell.close()

    asyncio.run(scene())
    assert vm.calls == []


class Full:
    """The raw file of a sealed one on a full disk."""

    def __init__(self, raw: BinaryIO) -> None:
        self.raw = raw

    def write(self, _data: bytes) -> int:
        raise OSError(errno.ENOSPC, "No space left on device")

    def close(self) -> None:
        self.raw.close()


@pytest.mark.parametrize("sent", [0, 1], ids=["before-the-first-record", "after-the-first-record"])
def test_a_kept_answer_that_cannot_be_read_is_answered_as_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sent: int
) -> None:
    """The disk fails while the target reads the kept output, before or after a first record of it went out: the source
    raises `CallFailed` at once on its one stream, a repetition of the ID hears `call_failed` as its first record, and
    the output goes."""
    output = b"o" * (3 * remote.CHUNK)
    open_read = sealfile.open_read

    async def vm(_argv: Any, *, out: Path | BinaryIO | None = None, **_options: Any) -> ShellResult:
        write_out(out, output)
        return ShellResult(0, b"", False)

    class Failing:
        """Reads two pieces: one record goes out only when the piece after it was read."""

        def __init__(self, file: BinaryIO) -> None:
            self.file, self.left = file, 2 * sent

        def read(self, size: int) -> bytes:
            if self.left == 0:
                raise OSError(errno.EIO, "Input/output error")
            self.left -= 1
            return self.file.read(size)

        def close(self) -> None:
            self.file.close()

    async def scene() -> None:
        shell, hub = placed(vm, tmp_path)  # type: ignore[arg-type]
        monkeypatch.setattr(sealfile, "open_read", lambda path, seal: Failing(open_read(path, seal)))
        with pytest.raises(remote.CallFailed, match="OSError"):
            await asyncio.wait_for(shell(argv_of("crypt"), stdin=None, timeout=60.0, limit=1 << 20), 5.0)
        assert (hub.streams, hub.sent["target"]) == (1, sent + 1)
        assert list((tmp_path / "kept").iterdir()) == []
        [call] = hub.server.kept
        header = {"call": call, "kind": "crypt", "argv": argv_of("crypt"), "timeout": 5.0, "limit": 64, "input": False}
        async with hub.opener() as link:
            await link.send(remote.sealed(hub.server.seal, "source", 0, remote.OPEN, header))
            assert await next_answer(link, hub.server.seal) == FAILED
        assert hub.server.executions == 1
        await shell.close()

    asyncio.run(scene())


@pytest.mark.parametrize("state", ["running", "kept", "expired"])
def test_an_input_another_stream_made_needless_goes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    """While the input of a call comes on a slow stream, a second stream brings the same call whole: when the slow input
    is complete, the call runs, was answered, or its answer was given up already. The VM runs it once, the slow stream
    gets the one answer or `call_expired`, and its input goes."""
    monkeypatch.setattr(remote, "KEPT_CALLS", 1)
    scratch = tmp_path / "kept"
    seen: list[str] = []

    async def scene() -> None:
        go = asyncio.Event()

        async def vm(argv: Any, **_options: Any) -> ShellResult:
            seen.append(argv[3])
            await go.wait()
            return ShellResult(0, b"once", False)

        shell, hub = placed(vm, tmp_path)  # type: ignore[arg-type]
        keys, call = hub.server.seal, "8" * 32
        common: dict[str, Any] = {"timeout": 5.0, "limit": 64}
        opening = {"call": call, "kind": "browser.call", "argv": argv_of("browser.call"), "input": True, **common}

        async def answered(link: remote.Link) -> list[bytes]:
            return [(await next_answer(link, keys))[0] for _ in range(2)]

        async with hub.opener() as slow, hub.opener() as fast:
            await slow.send(remote.sealed(keys, "source", 0, remote.OPEN, opening))
            await slow.send(remote.sealed(keys, "source", 1, remote.DATA, {"call": call, "more": True}, body=b"in"))
            await until(lambda: any(scratch.rglob("in")))
            await fast.send(remote.sealed(keys, "source", 0, remote.OPEN, opening))
            whole = {"call": call, "more": False, "count": 1}
            await fast.send(remote.sealed(keys, "source", 1, remote.DATA, whole, body=b"input"))
            await until(lambda: seen == ["call"])
            if state != "running":
                go.set()
                assert await answered(fast) == [remote.OUT, remote.CLOSE]
            if state == "expired":
                later = {"call": "9" * 32, "kind": "crypt", "argv": argv_of("crypt"), "input": False, **common}
                await fast.send(remote.sealed(keys, "source", 0, remote.OPEN, later))
                assert await answered(fast) == [remote.OUT, remote.CLOSE]
            last = {"call": call, "more": False, "count": 2}
            await slow.send(remote.sealed(keys, "source", 2, remote.DATA, last, body=b"put"))
            if state == "running":
                await until(lambda: len(list(scratch.iterdir())) == 1)  # the input of the call that runs stays
                go.set()
                assert await answered(fast) == [remote.OUT, remote.CLOSE]
            if state == "expired":
                assert await next_answer(slow, keys) == (remote.REFUSED, "call_expired", None, 0)
            else:
                assert await answered(slow) == [remote.OUT, remote.CLOSE]
            await until(lambda: len(list(scratch.iterdir())) == 1)
            assert not any(scratch.rglob("in"))
        await shell.close()

    asyncio.run(scene())
    assert seen == (["call", "crypt"] if state == "expired" else ["call"])


def test_a_kept_answer_given_up_while_it_is_read_is_answered_as_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another call's answer takes the place of a kept one (`KEPT_CALLS`) just before the target opens its file: the
    source hears `call_failed`, and the answer given up stays given up, so a repetition gets `call_expired`."""
    monkeypatch.setattr(remote, "KEPT_CALLS", 1)
    begun, go = threading.Event(), threading.Event()
    open_read = sealfile.open_read

    def slowed(path: Path, seal: sealfile.Seal) -> BinaryIO:
        if not begun.is_set():
            begun.set()
            go.wait(5.0)
        return open_read(path, seal)

    async def scene() -> None:
        shell, hub = placed(Recorder(), tmp_path)  # type: ignore[arg-type]
        monkeypatch.setattr(sealfile, "open_read", slowed)
        first = asyncio.ensure_future(shell(argv_of("crypt"), stdin=None, timeout=60.0, limit=1024))
        await until(begun.is_set)
        [given_up] = hub.server.kept
        second = shell(argv_of("memory"), stdin=None, timeout=60.0, limit=1024)
        assert (await asyncio.wait_for(second, 5.0)).returncode == 0
        go.set()
        with pytest.raises(remote.CallFailed, match="FileNotFoundError"):
            await asyncio.wait_for(first, 5.0)
        assert len(hub.server.kept) == 1
        assert given_up not in hub.server.kept
        common: dict[str, Any] = {"timeout": 5.0, "limit": 64, "input": False}
        header = {"call": given_up, "kind": "crypt", "argv": argv_of("crypt"), **common}
        async with hub.opener() as link:
            await link.send(remote.sealed(hub.server.seal, "source", 0, remote.OPEN, header))
            expired = (remote.REFUSED, "call_expired", None, 0)
            assert await next_answer(link, hub.server.seal) == expired
        await shell.close()

    asyncio.run(scene())


def sized(sizes: list[int]) -> Any:
    """A VM's shell whose calls write as many bytes as `sizes` names, one after the other."""

    async def vm(_argv: Any, *, out: Path | BinaryIO | None = None, **_options: Any) -> ShellResult:
        write_out(out, b"o" * sizes.pop(0))
        return ShellResult(0, b"", False)

    return vm


def test_the_kept_answers_stay_within_their_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Beyond `KEPT_BYTES` the oldest answers go with their files, and a repetition of such an ID is `call_expired`; an
    answer larger than the bound stays while it is the newest."""
    monkeypatch.setattr(remote, "KEPT_BYTES", 250_000)

    async def scene() -> None:
        shell, hub = placed(sized([100_000, 100_000, 100_000, 400_000]), tmp_path)
        kept: list[list[str]] = []
        for _ in range(4):
            assert (await shell(argv_of("crypt"), stdin=None, timeout=5.0, limit=1 << 20)).returncode == 0
            kept.append(list(hub.server.kept))
        first, second, third = kept[2][0], kept[1][1], kept[2][1]
        assert first == second
        assert [len(calls) for calls in kept] == [1, 2, 2, 1]
        assert third not in kept[3]
        assert len(list((tmp_path / "kept").rglob("out"))) == 1
        common: dict[str, Any] = {"timeout": 5.0, "limit": 64, "input": False}
        header = {"call": kept[0][0], "kind": "crypt", "argv": argv_of("crypt"), **common}
        async with hub.opener() as link:
            await link.send(remote.sealed(hub.server.seal, "source", 0, remote.OPEN, header))
            assert await next_answer(link, hub.server.seal) == (remote.REFUSED, "call_expired", None, 0)
        await shell.close()

    asyncio.run(scene())


def test_an_answer_being_sent_is_not_given_up_for_its_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A source takes a long answer slowly while a newer answer goes beyond `KEPT_BYTES`: the long one stays until its
    `call.close` was sent, reaches the source whole, and goes then."""
    monkeypatch.setattr(remote, "KEPT_BYTES", 1000)
    whole = 3 * remote.CHUNK

    async def scene() -> None:
        shell, hub = placed(sized([whole, 2000]), tmp_path)
        keys, call = hub.server.seal, "a" * 32
        inbox: asyncio.Queue[bytes | str | None] = asyncio.Queue()
        outbox: asyncio.Queue[bytes | str | None] = asyncio.Queue(maxsize=1)  # the second record waits for the source
        source = Pipe(outbox, inbox)
        serving = asyncio.ensure_future(hub.server.serve(Pipe(inbox, outbox)))
        common: dict[str, Any] = {"timeout": 5.0, "limit": 1 << 20, "input": False}
        header = {"call": call, "kind": "crypt", "argv": argv_of("crypt"), **common}
        await source.send(remote.sealed(keys, "source", 0, remote.OPEN, header))
        await until(outbox.full)
        assert (await shell(argv_of("memory"), stdin=None, timeout=5.0, limit=1 << 20)).returncode == 0
        assert next(iter(hub.server.kept)) == call
        assert len(hub.server.kept) == 2
        size, kind = 0, remote.OUT
        while kind == remote.OUT:
            message = await asyncio.wait_for(source.recv(), 5.0)
            assert isinstance(message, bytes)
            kind, _header, body, _number = remote.opened(keys, "target", message)
            size += len(body)
        assert (kind, size) == (remote.CLOSE, whole)
        await until(lambda: call not in hub.server.kept)
        await until(lambda: len(list((tmp_path / "kept").rglob("out"))) == 1)
        assert len(hub.server.kept) == 1  # the newest
        serving.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await serving
        await shell.close()

    asyncio.run(scene())


@pytest.mark.parametrize("step", ["open", "vm"])
def test_a_call_cancelled_with_its_placement_leaves_no_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """The placement ends while the output's file is made, which goes on in its thread, or while the VM runs the call:
    the cancelled call waits for that step, and its output and directory are gone before it ends."""
    scratch = tmp_path / "kept"
    begun, go = threading.Event(), threading.Event()
    files: list[BinaryIO] = []
    open_write = sealfile.open_write

    def slowed(path: Path, seal: sealfile.Seal) -> BinaryIO:
        files.append(open_write(path, seal))
        if step == "open":
            begun.set()
            go.wait(5.0)
        return files[-1]

    async def vm(_argv: Any, *, out: Path | BinaryIO | None = None, **_options: Any) -> ShellResult:
        write_out(out, b"a part of the output")
        begun.set()
        await asyncio.Event().wait()
        raise AssertionError("never set")

    async def scene() -> None:
        shell, hub = placed(vm, tmp_path)  # type: ignore[arg-type]
        monkeypatch.setattr(sealfile, "open_write", slowed)
        waiting = asyncio.ensure_future(shell(argv_of("crypt"), stdin=None, timeout=60.0, limit=1024))
        await until(begun.is_set)
        [running] = hub.server.running.values()
        running.cancel()
        if step == "open":
            await asyncio.sleep(0.05)
            assert not running.done()
            assert any(scratch.rglob("out"))
            go.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(asyncio.shield(running), 5.0)
        assert (hub.server.running, dict(hub.server.kept)) == ({}, {})
        assert list(scratch.iterdir()) == []
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)
        await shell.close()

    asyncio.run(scene())
    assert [file.closed for file in files] == [True]


def test_the_files_of_a_call_are_removed_off_the_event_loop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every removal runs in the pool: the input after the run, the output of a call that failed, an answer given up
    for a newer one, and the kept ones at the placement's end."""
    monkeypatch.setattr(remote, "KEPT_CALLS", 1)
    removing: list[threading.Thread] = []
    remove = remote._remove

    def noted(*paths: Path) -> None:
        removing.append(threading.current_thread())
        remove(*paths)

    async def scene() -> None:
        shell, hub = placed(Recorder(raises=("crypt",)), tmp_path)  # type: ignore[arg-type]
        monkeypatch.setattr(remote, "_remove", noted)
        assert (await shell(argv_of("browser.call"), stdin=b"in", timeout=5.0, limit=1024)).returncode == 0
        with pytest.raises(remote.CallFailed, match="OSError"):
            await shell(argv_of("crypt"), stdin=None, timeout=5.0, limit=64)
        await hub.server.forget()
        await shell.close()

    asyncio.run(scene())
    assert len(removing) == 4
    assert threading.current_thread() not in removing
    assert list((tmp_path / "kept").iterdir()) == []


def test_a_cleanup_that_fails_takes_no_call_its_answer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The input cannot be removed after the call ran: the source gets the call's answer, and nothing stays running."""
    vm = Recorder()

    def stuck(self: Path, missing_ok: bool = False) -> None:
        raise OSError(errno.EIO, "Input/output error")

    async def scene() -> None:
        shell, hub = placed(vm, tmp_path)  # type: ignore[arg-type]
        with monkeypatch.context() as patch:
            patch.setattr(Path, "unlink", stuck)
            call = shell(argv_of("browser.call"), stdin=b"in", timeout=60.0, limit=1024)
            assert (await asyncio.wait_for(call, 5.0)).returncode == 0
        assert hub.server.running == {}
        await shell.close()

    asyncio.run(scene())
    assert len(vm.calls) == 1


def test_a_call_whose_directory_cannot_be_made_is_answered_as_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The disk is full before a call without an input gets its scratch directory: the source hears `call_failed` at
    once, a repetition of the ID as well, and the call runs no more."""
    vm = Recorder()

    def full(**_options: Any) -> str:
        raise OSError(errno.ENOSPC, "No space left on device")

    async def scene() -> None:
        shell, hub = placed(vm, tmp_path)  # type: ignore[arg-type]
        monkeypatch.setattr(tempfile, "mkdtemp", full)
        with pytest.raises(remote.CallFailed, match="OSError"):
            await asyncio.wait_for(shell(argv_of("crypt"), stdin=None, timeout=5.0, limit=64), 5.0)
        assert hub.server.running == {}
        [call] = hub.server.kept
        header = {"call": call, "kind": "crypt", "argv": argv_of("crypt"), "timeout": 5.0, "limit": 64, "input": False}
        async with hub.opener() as link:
            await link.send(remote.sealed(hub.server.seal, "source", 0, remote.OPEN, header))
            message = await asyncio.wait_for(link.recv(), 5.0)
            assert isinstance(message, bytes)
            kind, answer, _body, number = remote.opened(hub.server.seal, "target", message)
        assert (kind, answer["error"], answer["detail"], number) == (remote.REFUSED, "call_failed", "OSError", 0)
        await hub.server.forget()
        assert (tmp_path / "kept").is_dir()  # the placement's own directory is not the call's
        await shell.close()

    asyncio.run(scene())
    assert vm.calls == []


def test_a_wipe_while_the_input_comes_refuses_the_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The wipe drops the seal of the scratch directory after the target took the call and before its input is whole:
    the call is refused `call_refused` as one that comes later, the VM sees nothing and no input stays; it is removed
    off the event loop."""
    vm = Recorder()
    scratch = tmp_path / "kept"
    removing: list[threading.Thread] = []
    remove = remote._remove

    def noted(path: Path) -> None:
        removing.append(threading.current_thread())
        remove(path)

    monkeypatch.setattr(remote, "_remove", noted)

    async def scene() -> None:
        shell, hub = placed(vm, tmp_path)  # type: ignore[arg-type]
        keys = hub.server.seal
        call = "5" * 32
        argv = argv_of("browser.call")
        header = {"call": call, "kind": "browser.call", "argv": argv, "timeout": 5.0, "limit": 64, "input": True}
        async with hub.opener() as link:
            await link.send(remote.sealed(keys, "source", 0, remote.OPEN, header))
            await link.send(remote.sealed(keys, "source", 1, remote.DATA, {"call": call, "more": True}, body=b"x" * 99))
            await until(lambda: any(scratch.rglob("in")))
            sealfile.forget(TASK)
            last = {"call": call, "more": False, "count": 2}
            await link.send(remote.sealed(keys, "source", 2, remote.DATA, last, body=b"y"))
            message = await asyncio.wait_for(link.recv(), 5.0)
            assert isinstance(message, bytes)
            kind, answer, _body, number = remote.opened(keys, "target", message)
        assert (kind, answer["error"], number) == (remote.REFUSED, "call_refused", 0)
        await shell.close()

    asyncio.run(scene())
    assert vm.calls == []
    assert list(scratch.rglob("*")) == []
    assert len(removing) == 1
    assert threading.current_thread() not in removing


def test_a_stream_that_ends_while_the_input_file_opens_leaves_no_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The open of the input's file runs on in its thread when the stream's end cancels the call: the target waits for
    it, then closes the file and removes it. A removal before the open ended could miss the file it makes."""
    vm = Recorder()
    scratch = tmp_path / "kept"
    begun, go = threading.Event(), threading.Event()
    files: list[BinaryIO] = []
    open_write = sealfile.open_write

    def slowed(path: Path, seal: sealfile.Seal) -> BinaryIO:
        files.append(open_write(path, seal))
        begun.set()
        go.wait(5.0)
        return files[-1]

    async def scene() -> None:
        shell, hub = placed(vm, tmp_path)  # type: ignore[arg-type]
        monkeypatch.setattr(sealfile, "open_write", slowed)
        argv = argv_of("browser.call")
        header = {"call": "6" * 32, "kind": "browser.call", "argv": argv, "timeout": 5.0, "limit": 64, "input": True}
        async with hub.opener() as link:
            await link.send(remote.sealed(hub.server.seal, "source", 0, remote.OPEN, header))
            await until(begun.is_set)
        await asyncio.sleep(0.1)
        assert any(scratch.rglob("in")), "nothing is removed while the open still runs"
        go.set()
        await until(lambda: not any(scratch.iterdir()))
        await shell.close()

    asyncio.run(scene())
    assert vm.calls == []
    assert [file.closed for file in files] == [True]


def test_a_call_that_times_out_while_its_output_is_written_answers_what_it_wrote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real shell of a VM ends at its time-out while a write of its output runs in a pool thread: the target closes
    the file only after that write, so the source gets the time-out's exit and the output written so far. Before, both
    threads sealed the segment 0 and the kept answer did not open."""
    limactl = tmp_path / "limactl"
    limactl.write_text("#!/bin/sh\nhead -c 4000000 /dev/zero\nexec sleep 30\n", encoding="utf-8")
    limactl.chmod(0o700)
    real = VmShell(SlotCommand((), limactl=str(limactl)), 0, "wvm-0a1b2c3d")
    begun, go = threading.Event(), threading.Event()

    class Slowed:
        """The cipher of the scratch files; the first segment of an output takes until after the time-out."""

        def __init__(self, key: bytes) -> None:
            self.aead = AESGCM(key)

        def encrypt(self, nonce: bytes, data: bytes, aad: bytes) -> bytes:
            if not begun.is_set():
                begun.set()
                go.wait(10.0)
            return self.aead.encrypt(nonce, data, aad)

        def decrypt(self, nonce: bytes, data: bytes, aad: bytes) -> bytes:
            return self.aead.decrypt(nonce, data, aad)

    async def vm(argv: Any, **options: Any) -> ShellResult:
        result = await real(argv, **options)
        assert begun.is_set()
        assert not go.is_set()
        asyncio.get_running_loop().call_later(0.2, go.set)  # after the target began to close the file
        return result

    async def scene() -> ShellResult:
        shell, _hub = placed(vm, tmp_path)  # type: ignore[arg-type]
        try:
            call = shell(argv_of("packfile"), stdin=None, timeout=2.0, limit=1 << 23)
            return await asyncio.wait_for(call, 15.0)
        finally:
            await shell.close()

    monkeypatch.setattr(sealfile, "AESGCM", Slowed)
    result = asyncio.run(scene())
    assert (result.returncode, result.truncated) == (EXIT_TIMEOUT, False)
    assert len(result.stdout) > sealfile.SEGMENT
    assert result.stdout == bytes(len(result.stdout))


def test_a_kept_answer_is_closed_off_the_event_loop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every file step of an answer runs in the pool, its close as well."""
    closed: list[threading.Thread] = []
    close = sealfile._Reader.close

    def noted(self: sealfile._Reader) -> None:
        closed.append(threading.current_thread())
        close(self)

    async def scene() -> None:
        shell, _hub = placed(Recorder(), tmp_path)  # type: ignore[arg-type]
        monkeypatch.setattr(sealfile._Reader, "close", noted)
        assert (await shell(argv_of("crypt"), stdin=None, timeout=5.0, limit=64)).returncode == 0
        await shell.close()

    asyncio.run(scene())
    assert closed
    assert threading.current_thread() not in closed


def test_the_target_checks_every_call_before_the_vm(tmp_path: Path) -> None:
    """`RemoteServer._checked`: an argv that is no list of texts, a kind that is not the argv's, a time-out of zero,
    above `TIMEOUT_MAX` or a boolean, a limit below zero, above `LIMIT_MAX` or no whole number, and an input flag that
    is no boolean are each refused `call_refused`; the VM sees none of them."""
    vm = Recorder()
    good = {"kind": "version", "argv": jobs.version_argv(), "timeout": 5.0, "limit": 64, "input": False}
    bad: list[dict[str, Any]] = [
        {**good, "argv": "sudo -n helper version"},
        {**good, "argv": [*jobs.version_argv()[:3], 7]},
        {**good, "kind": "list"},
        {**good, "timeout": 0},
        {**good, "timeout": remote.TIMEOUT_MAX + 1},
        {**good, "timeout": True},
        {**good, "limit": -1},
        {**good, "limit": remote.LIMIT_MAX + 1},
        {**good, "limit": 64.0},
        {**good, "input": "no"},
    ]

    async def scene() -> list[str]:
        shell, hub = placed(vm, tmp_path)  # type: ignore[arg-type]
        keys = hub.server.seal
        errors: list[str] = []
        for index, header in enumerate(bad):
            call = f"{index + 1:032x}"
            async with hub.opener() as link:
                await link.send(remote.sealed(keys, "source", 0, remote.OPEN, {**header, "call": call}))
                message = await link.recv()
                assert isinstance(message, bytes)
                kind, answer, _body, number = remote.opened(keys, "target", message)
                assert (kind, number) == (remote.REFUSED, 0)
                errors.append(str(answer["error"]))
        await shell.close()
        return errors

    assert asyncio.run(scene()) == ["call_refused"] * len(bad)
    assert vm.calls == []


def test_the_target_ends_a_stream_on_a_message_that_is_no_record(tmp_path: Path) -> None:
    """A text message instead of a record ends the target's stream at once (`RemoteServer.serve`), and nothing runs."""
    vm = Recorder()
    server = remote.RemoteServer(vm, seal(), scratch=tmp_path)
    inbox: asyncio.Queue[bytes | str | None] = asyncio.Queue()
    outbox: asyncio.Queue[bytes | str | None] = asyncio.Queue()

    async def scene() -> None:
        await inbox.put("not a record")
        await asyncio.wait_for(server.serve(Pipe(inbox, outbox)), 5.0)

    asyncio.run(scene())
    assert vm.calls == []
    assert outbox.empty()


def test_forget_removes_every_kept_answer(tmp_path: Path) -> None:
    """The placement ended (`RemoteServer.forget`): every kept output file and its scratch directory go, and no answer
    is kept any more."""
    vm = Recorder()

    async def scene() -> remote.RemoteServer:
        shell, hub = placed(vm, tmp_path)  # type: ignore[arg-type]
        for kind in ("memory", "crypt", "browser.selftest"):
            await shell(argv_of(kind), stdin=None, timeout=5.0, limit=64)
        await shell.close()
        return hub.server

    server = asyncio.run(scene())
    assert len(server.kept) == 3
    assert len(list((tmp_path / "kept").rglob("out"))) == 3
    asyncio.run(server.forget())
    assert server.kept == {}
    assert list((tmp_path / "kept").rglob("*")) == []
