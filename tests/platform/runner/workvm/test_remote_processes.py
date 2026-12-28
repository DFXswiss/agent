"""The long-lived processes of a placed work VM (ML-18, `agent_runner.workvm.remote`, "Long-lived processes"): the
browser's screencast, the relay of a job's SSH agent and the connection to the browser's screen run through
`RemoteShell.spawn` as through the VM's own shell.

The VM's processes are real ones (`agent_runner.spawner`, a small Python program each) behind the stream stand-in of
`test_remote_shell.py`; a scripted end sends what a real one never does. Held here: both ways at once with a half close
and the exit code, the bounds of a slow reader at either end while other calls go on, a broken stream (nothing repeated,
the relay's keys dropped), the target's refusals, and every record out of its number, form or window.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import struct
import sys
import time
import weakref
from collections.abc import AsyncIterator, Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from agent_runner import spawner
from agent_runner.vaultuse import ssh
from agent_runner.vnc import screen
from agent_runner.workvm import browser_helper, jobs, remote, sshagent
from agent_runner.workvm.browser_live import spawn_process
from tests.platform.runner.workvm.test_remote_shell import JOBS, Hub, SimVm, placed, seal, sealed_scratch
from tests.platform.runner.workvm.test_remote_shell_edges import Pipe, scripted
from tests.platform.runner.workvm.test_ssh_jobs import make_key
from tests.platform.runner.workvm.test_sshagent import IDENTITIES, SESSION, VM, Recorder

STREAM = browser_helper.stream_argv()
AGENT = jobs.agent_argv(JOBS[0])
SCREEN = screen.argv("connect")
ECHO = """
import sys
total = 0
while piece := sys.stdin.buffer.read1(65536):
    total += len(piece)
    sys.stdout.buffer.write(piece)
    sys.stdout.buffer.flush()
sys.stdout.buffer.write(b"total %d" % total)
sys.stdout.buffer.flush()
sys.exit(3)
"""
"""Gives back what it reads as it comes, and at the end of its input the count and exit code 3."""
FLOOD = "import sys\nwhile True: sys.stdout.buffer.write(bytes(65536))"
DEAF = "import time\ntime.sleep(60)"
CLOSED = "import os, time\nos.close(0)\ntime.sleep(1)"


async def until(check: Callable[[], bool], limit: float = 10.0) -> None:
    deadline = time.monotonic() + limit
    while not check():
        assert time.monotonic() < deadline, "condition not reached"
        await asyncio.sleep(0.01)


class Program:
    """The target's `spawn`: every process of the VM is the Python program `source`; `argvs` counts the starts."""

    def __init__(self, source: str, *arguments: str) -> None:
        self.command = [sys.executable, "-c", source, *arguments]
        self.argvs: list[tuple[str, ...]] = []
        self.processes: list[asyncio.subprocess.Process] = []

    async def __call__(self, argv: Sequence[str]) -> Any:
        self.argvs.append(tuple(argv))
        process = await spawner.start(
            self.command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=browser_helper.HEADER_LIMIT + 2,
        )
        self.processes.append(process)
        return process


def scene(tmp_path: Path, program: remote.Spawn) -> tuple[remote.RemoteShell, Hub]:
    shell, hub = placed(SimVm(tmp_path / "vm"), tmp_path)
    hub.server.spawn = program
    return shell, hub


async def drive(process: Any, data: bytes) -> tuple[bytes, int]:
    """Write `data` in pieces and close the input while the output is read; the whole output and the exit code."""

    async def feed() -> None:
        for start in range(0, len(data), 50_000):
            process.stdin.write(data[start : start + 50_000])
            await process.stdin.drain()
        process.stdin.close()

    feeding = asyncio.ensure_future(feed())
    output = await process.stdout.read()
    await feeding
    return output, await process.wait()


@pytest.mark.parametrize("argv", [STREAM, AGENT, SCREEN], ids=["screencast", "agent", "screen"])
def test_a_process_talks_both_ways_like_a_local_one(tmp_path: Path, argv: list[str]) -> None:
    """One MiB each way, several windows long: the same bytes in the same order, the half close and the exit code as
    from a local process; one start with the argv given, records of one fragment each, nothing in the clear."""
    data = b"in the clear" + bytes(range(256)) * 4096

    async def body() -> None:
        expected = await drive(await Program(ECHO)(argv), data)
        program = Program(ECHO)
        shell, hub = scene(tmp_path, program)
        process = await spawn_process(shell, argv)
        assert isinstance(process, remote.RemoteProcess)
        assert await drive(process, data) == expected
        assert expected == (data + b"total %d" % len(data), 3)
        assert process.returncode == 3
        process.kill()  # ended already: nothing happens
        process.stdin.write(b"late")
        assert program.argvs == [tuple(argv)]
        assert max(len(blob) for blob in hub.seen) <= 40 * 1024
        assert b"in the clear" not in b"".join(hub.seen)
        assert jobs.HELPER.encode() not in b"".join(hub.seen)
        await until(lambda: hub.server.processes == 0)
        assert hub.streams == 1
        await shell.close()

    asyncio.run(body())


def test_input_reaches_a_running_process_and_keeps_the_stream_open(tmp_path: Path) -> None:
    """Each answer comes before the next input is written; the stream stays open far beyond its idle time while the
    process runs, and closes after it ended."""

    async def body() -> None:
        shell, hub = scene(tmp_path, Program(ECHO))
        shell.idle = 0.05
        process = await shell.spawn(AGENT)
        for line in (b"one\n", b"two\n"):
            process.stdin.write(line)
            assert await asyncio.wait_for(process.stdout.readuntil(b"\n"), 10.0) == line
            await shell(jobs.version_argv(), stdin=None, timeout=10.0, limit=64)
            await asyncio.sleep(0.2)
        assert hub.streams == 1
        process.kill()
        process.kill()  # once
        assert await asyncio.wait_for(process.wait(), 10.0) < 0
        await until(lambda: shell._link is None)

    asyncio.run(body())


def test_a_reader_that_takes_nothing_stops_only_its_own_process(tmp_path: Path) -> None:
    """A screencast nobody reads: at most one window of it travels and waits at the source, a call of the same VM is
    answered meanwhile, and reading goes on where it stopped, also for a frame larger than the window."""

    async def body() -> None:
        shell, hub = scene(tmp_path, Program(FLOOD))
        process = await shell.spawn(STREAM)
        await until(lambda: process._room == 0)
        await asyncio.sleep(0.2)
        assert sum(len(blob) for blob in hub.seen) <= remote.WINDOW_BYTES + 16 * 1024  # the seals and headers
        assert process._taken == remote.WINDOW_BYTES
        answer = await asyncio.wait_for(shell(jobs.version_argv(), stdin=None, timeout=10.0, limit=64), 5.0)
        assert jobs.helper_version(answer) == jobs.HELPER_VERSION
        frame = await asyncio.wait_for(process.stdout.readexactly(4 * remote.WINDOW_BYTES), 10.0)
        assert frame == bytes(4 * remote.WINDOW_BYTES)
        process.kill()
        assert await asyncio.wait_for(process.wait(), 10.0) < 0
        await until(lambda: hub.server.processes == 0)
        await shell.close()

    asyncio.run(body())


def test_a_process_that_reads_nothing_holds_its_writer(tmp_path: Path) -> None:
    """Input nobody reads: beyond the window and what the local pipe holds, the rest waits at its writer; the end of the
    process wakes the writer with the error of a closed pipe."""

    async def body() -> None:
        shell, hub = scene(tmp_path, Program(DEAF))
        process = await shell.spawn(AGENT)
        process.stdin.write(bytes(8 * remote.WINDOW_BYTES))
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(process.stdin.drain(), 0.5)
        # the window, the pipe (64 KiB) and asyncio's buffer of it (64 KiB and the piece that passed it)
        assert sum(len(blob) for blob in hub.seen) <= 2 * remote.WINDOW_BYTES + 2 * remote.PIECE_BYTES
        waiting = asyncio.ensure_future(process.stdin.drain())
        await asyncio.sleep(0)
        process.kill()
        with pytest.raises(ConnectionResetError):
            await asyncio.wait_for(waiting, 10.0)
        await shell.close()

    asyncio.run(body())


def test_a_process_that_closed_its_input_takes_the_rest_unread(tmp_path: Path) -> None:
    """The process closed its stdin and runs on: what is written is dropped as by a closed pipe, the writer never hangs,
    and the process ends with its own exit code."""

    async def body() -> None:
        shell, _hub = scene(tmp_path, Program(CLOSED))
        process = await shell.spawn(AGENT)
        process.stdin.write(bytes(4 * remote.WINDOW_BYTES))
        with contextlib.suppress(ConnectionResetError):
            await asyncio.wait_for(process.stdin.drain(), 10.0)
        assert await asyncio.wait_for(process.wait(), 10.0) == 0
        await shell.close()

    asyncio.run(body())


def test_a_broken_stream_ends_its_processes_and_repeats_none(tmp_path: Path) -> None:
    """The stream breaks: the source's reader and writer get `ConnectionResetError` and the code `LOST`, the target
    ends the process, nothing is started again; the next `spawn` runs on a new stream. The first stream's record handed
    on once more starts nothing (`call_expired`)."""

    async def body() -> None:
        program = Program(ECHO)
        shell, hub = scene(tmp_path, program)
        process = await shell.spawn(AGENT)
        process.stdin.write(b"one\n")
        assert await asyncio.wait_for(process.stdout.readuntil(b"\n"), 10.0) == b"one\n"
        reading = asyncio.ensure_future(process.stdout.readexactly(8))
        await asyncio.sleep(0)
        link: Any = process.link
        hub.break_stream(link.ends)
        with pytest.raises(ConnectionResetError):
            await asyncio.wait_for(reading, 10.0)
        with pytest.raises(ConnectionResetError):
            await process.stdin.drain()
        assert await process.wait() == remote.LOST
        await until(lambda: hub.server.processes == 0)
        assert program.processes[0].returncode is not None
        assert len(program.argvs) == 1
        again = await shell.spawn(AGENT)
        assert await drive(again, b"two") == (b"twototal 3", 3)
        assert (hub.streams, len(program.argvs)) == (2, 2)
        await shell.close()
        replies = await served(hub.server, [hub.seen[0]])
        assert replies == [(remote.REFUSED, {"call": process.call, "error": "call_expired"})]
        assert len(program.argvs) == 2

    asyncio.run(body())


def test_a_send_that_fails_loses_the_process(tmp_path: Path) -> None:
    """The source's own record is the one that breaks the stream (its second one, after the opening)."""

    async def body() -> None:
        shell, hub = placed(SimVm(tmp_path / "vm"), tmp_path, source_break_at=2)
        hub.server.spawn = Program(ECHO)
        process = await shell.spawn(AGENT)
        process.stdin.write(b"one\n")
        assert await asyncio.wait_for(process.wait(), 10.0) == remote.LOST
        await until(lambda: hub.server.processes == 0)
        await shell.close()

    asyncio.run(body())


def test_the_processes_of_a_placement_share_one_stream_and_end_with_it(tmp_path: Path) -> None:
    """A second relay starts beside the first on the same stream, and both end when it breaks."""

    async def body() -> None:
        shell, hub = scene(tmp_path, Program(ECHO))
        first = await shell.spawn(AGENT)
        second = await shell.spawn(AGENT)
        assert (hub.streams, first.returncode) == (1, None)
        link: Any = first.link
        hub.break_stream(link.ends)
        ended = await asyncio.wait_for(asyncio.gather(first.wait(), second.wait()), 10.0)
        assert list(ended) == [remote.LOST] * 2
        await shell.close()
        await until(lambda: hub.server.processes == 0)

    asyncio.run(body())


class Stuck:
    """The stdin of a process that takes nothing: `drain` never returns."""

    def write(self, _data: bytes) -> None:
        """Takes the piece from its caller and drops it."""

    async def drain(self) -> None:
        await asyncio.Event().wait()

    def close(self) -> None:
        """Closed with its process (`spawner.end`)."""


@pytest.mark.parametrize("case", ["ended", "refused", "not-started"])
def test_the_target_keeps_no_input_of_a_process_that_ended(tmp_path: Path, case: str) -> None:
    """Input the process did not read goes when it ends, not when its stream does, and what still comes after the end is
    counted but not kept; the same for a process that was refused or did not start."""

    async def body() -> None:
        program = Program(DEAF)

        async def spawn(argv: Sequence[str]) -> Any:
            if case == "not-started":
                raise FileNotFoundError("limactl")
            process = await program(argv)
            process.stdin = Stuck()
            return process

        server = remote.RemoteServer(SimVm(tmp_path / "vm"), seal(), scratch=tmp_path / "kept", spawn=spawn)
        sent: list[int] = []

        async def put(_call: str, number: int, _plain: bytes) -> None:
            sent.append(number)

        argv = ["bash"] if case == "refused" else AGENT
        served = server._opened({"call": CALL, "kind": "agent", "argv": argv}, put, lambda _done: None)
        for number in range(1, 4):
            assert served.take(remote.DATA, {"more": True}, bytes(remote.PIECE_BYTES), number)
        assert served._input.qsize() == 3
        if case == "ended":
            await until(lambda: served._input.qsize() == 2)
            program.processes[0].kill()
        await until(lambda: served._over)
        assert served._input.empty()
        assert served.take(remote.DATA, {"more": True}, bytes(remote.PIECE_BYTES), 4)
        assert served._input.empty()
        assert not served.take(remote.DATA, {"more": True}, b"x", 5)  # the window counts on
        await until(lambda: not server._served_tasks)
        assert sent == ([0, 1, 2] if case == "ended" else [0])  # started, the end of its output, closed; or refused

    asyncio.run(body())


@pytest.mark.parametrize("case", ["ended", "refused"])
def test_a_hundred_processes_one_after_the_other_leave_nothing_but_their_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """One stream lasts as long as its placement: a process that ended or was refused goes at both ends at once, not
    with the stream. What stays refuses the first one's opening when it is handed on once more."""
    alive: weakref.WeakSet[Any] = weakref.WeakSet()
    opened = remote.RemoteServer._opened

    def counted(self: remote.RemoteServer, *arguments: Any) -> Any:
        found = opened(self, *arguments)
        alive.add(found)
        return found

    monkeypatch.setattr(remote.RemoteServer, "_opened", counted)

    async def body() -> None:
        program = Program("")
        program.command = ["true"]
        shell, hub = scene(tmp_path, program)
        if case == "refused":
            hub.server.spawn = None
        for _ in range(100):
            if case == "refused":
                with pytest.raises(remote.SpawnFailed, match="call_refused"):
                    await shell.spawn(AGENT)
            else:
                process = await shell.spawn(AGENT)
                assert await asyncio.wait_for(process.wait(), 10.0) == 0
        await until(lambda: not hub.server._served_tasks)
        gc.collect()
        assert (len(alive), len(shell._processes), hub.streams) == (0, 0, 1)
        answer = await shell(jobs.version_argv(), stdin=None, timeout=10.0, limit=64)
        assert jobs.helper_version(answer) == jobs.HELPER_VERSION
        await shell.close()
        if case == "ended":
            assert len(program.argvs) == 100
            [(kind, header)] = await served(hub.server, [hub.seen[0]])
            assert (kind, header["error"]) == (remote.REFUSED, "call_expired")
            assert len(program.argvs) == 100

    asyncio.run(body())


@pytest.mark.parametrize(
    ("records", "goes_on"),
    [
        (
            [
                (remote.DATA, {"more": True}, b"x", 1),
                (remote.DATA, {"more": False}, b"", 2),
                (remote.GRANT, {"n": 1}, b"", 3),
                (remote.END, {}, b"", 4),
            ],
            True,
        ),
        ([(remote.DATA, {"more": True}, b"x", 2)], False),
        ([(remote.OPEN, {"kind": "agent", "argv": AGENT}, b"", 0)], False),
        ([(remote.OPEN, {"kind": "agent", "argv": AGENT}, b"", 1)], False),
        ([(remote.END, {}, b"", 1), (remote.DATA, {"more": False}, b"", 2)], False),
    ],
    ids=["in-order", "gap", "opened-again", "opened-at-the-next-number", "after-the-end"],
)
def test_late_records_of_a_process_that_ended_are_counted(
    tmp_path: Path, records: list[tuple[bytes, dict[str, Any], bytes, int]], goes_on: bool
) -> None:
    """What the source sent before it heard that its process ended is dropped in its order; a record out of it ends the
    stream, and nothing starts the call again."""

    async def body() -> None:
        program = Program("")
        program.command = ["true"]
        server = remote.RemoteServer(SimVm(tmp_path / "vm"), seal(), scratch=tmp_path / "kept", spawn=program)
        to_target: asyncio.Queue[bytes | str | None] = asyncio.Queue()
        serving = asyncio.ensure_future(server.serve(Pipe(to_target, asyncio.Queue())))
        opening = {"call": CALL, "kind": "agent", "argv": AGENT}
        to_target.put_nowait(remote.sealed(server.seal, "source", 0, remote.OPEN, opening))
        await until(lambda: bool(program.processes) and not server._served_tasks)
        for kind, header, content, number in records:
            named = {"call": CALL, **header}
            to_target.put_nowait(remote.sealed(server.seal, "source", number, kind, named, body=content))
        if goes_on:
            await until(to_target.empty)
            await asyncio.sleep(0.05)
            assert not serving.done()
            to_target.put_nowait(None)
            with contextlib.suppress(ConnectionError):
                await asyncio.wait_for(serving, 10.0)
        else:
            await asyncio.wait_for(serving, 10.0)  # the target left the stream by itself
        assert len(program.argvs) == 1

    asyncio.run(body())


# -- what does not start -----------------------------------------------------------------------------------------------


def test_the_source_starts_only_the_listed_shapes(tmp_path: Path) -> None:
    async def body() -> None:
        shell, hub = scene(tmp_path, Program(ECHO))
        for argv in (
            jobs.version_argv(),
            ["bash"],
            [*AGENT, "more"],
            ["sudo", "-n", jobs.HELPER, "agent", "not-a-job"],
            [*STREAM[:-1], "99999"],
            screen.argv("start"),
            [*SCREEN, "more"],
        ):
            with pytest.raises(remote.SpawnFailed, match="call_refused"):
                await shell.spawn(argv)
        assert hub.streams == 0

    asyncio.run(body())
    assert tuple(remote.classify_process(argv) for argv in (AGENT, STREAM, SCREEN)) == remote.PROCESSES


async def served(server: remote.RemoteServer, blobs: Sequence[bytes]) -> list[tuple[bytes, dict[str, Any]]]:
    """Hand `blobs` to the target as one stream that then ends; the records it answered."""
    to_target: asyncio.Queue[bytes | str | None] = asyncio.Queue()
    to_source: asyncio.Queue[bytes | str | None] = asyncio.Queue()
    serving = asyncio.ensure_future(server.serve(Pipe(to_target, to_source)))
    for blob in blobs:
        to_target.put_nowait(blob)
    await asyncio.sleep(0.05)
    to_target.put_nowait(None)
    with contextlib.suppress(ConnectionError):
        await serving
    await until(lambda: server.processes == 0)
    found = []
    while not to_source.empty():
        message = to_source.get_nowait()
        assert isinstance(message, bytes)
        kind, header, _body, _number = remote.opened(server.seal, "target", message)
        found.append((kind, header))
    return found


CALL = "ab" * 16


def test_the_target_starts_only_the_listed_shapes(tmp_path: Path) -> None:
    """The zero trust of the target: an argv that is not the one of the kind it names, or no list of texts, or a target
    without `spawn` is refused before anything starts."""

    async def body() -> None:
        program = Program(ECHO)
        server = remote.RemoteServer(SimVm(tmp_path / "vm"), seal(), scratch=tmp_path / "kept", spawn=program)
        refused = [(remote.REFUSED, {"call": CALL, "error": "call_refused"})]

        async def answer(kind: str, argv: object) -> list[tuple[bytes, dict[str, Any]]]:
            header = {"call": CALL, "kind": kind, "argv": argv}
            return await served(server, [remote.sealed(server.seal, "source", 0, remote.OPEN, header)])

        for kind, argv in (("agent", STREAM), ("agent", ["bash", "-c", "id"]), ("agent", "bash"), ("agent", [1])):
            assert await answer(kind, argv) == refused
        server.spawn = None
        assert await answer("agent", AGENT) == refused
        assert (program.argvs, server.ran) == ([], set())

    asyncio.run(body())


def test_a_process_that_cannot_start_and_one_beyond_the_bound_fail_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(remote, "OPEN_PROCESSES", 1)

    async def absent(_argv: Sequence[str]) -> Any:
        raise FileNotFoundError("limactl")

    async def body() -> None:
        shell, hub = scene(tmp_path, absent)
        with pytest.raises(remote.SpawnFailed, match="FileNotFoundError"):
            await shell.spawn(AGENT)
        hub.server.spawn = Program(ECHO)
        first = await shell.spawn(AGENT)
        with pytest.raises(remote.SpawnFailed, match="process_limit"):
            await shell.spawn(STREAM)
        first.kill()
        await first.wait()
        await until(lambda: hub.server.processes == 0)
        assert await drive(await shell.spawn(STREAM), b"") == (b"total 0", 3)
        await shell.close()

    asyncio.run(body())


def test_a_start_that_takes_too_long_is_given_up_and_ended(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The source gives up after `START_SECONDS`; the `call.end` it sends cancels the start on the target, and the
    stream stays good for the next one."""
    monkeypatch.setattr(remote, "START_SECONDS", 0.1)
    program = Program(ECHO)

    async def body() -> None:
        cancelled: list[bool] = []

        async def late(_argv: Sequence[str]) -> Any:
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.append(True)

        shell, hub = scene(tmp_path, late)
        with pytest.raises(remote.SpawnFailed, match="timeout"):
            await shell.spawn(AGENT)
        await until(lambda: hub.server.processes == 0)
        assert cancelled == [True]
        monkeypatch.setattr(remote, "START_SECONDS", 10.0)
        hub.server.spawn = program
        assert await drive(await shell.spawn(AGENT), b"x") == (b"xtotal 1", 3)
        assert hub.streams == 1
        await shell.close()

    asyncio.run(body())


def test_a_process_whose_stream_has_ended_is_not_started(tmp_path: Path) -> None:
    """The stream ended between the `call.open` and the start: nothing starts in the VM."""

    async def body() -> None:
        program = Program(DEAF)
        server = remote.RemoteServer(SimVm(tmp_path / "vm"), seal(), scratch=tmp_path / "kept", spawn=program)
        sent: list[int] = []

        async def put(_call: str, number: int, _plain: bytes) -> None:
            sent.append(number)

        served = server._opened({"call": CALL, "kind": "agent", "argv": AGENT}, put, lambda _done: None)
        served.stop()
        await until(lambda: not server._served_tasks)
        assert (program.argvs, server.processes, sent) == ([], 0, [0])

    asyncio.run(body())


@pytest.mark.parametrize("told", [True, False], ids=["told-to-stop", "only-cancelled"])
def test_a_process_that_starts_after_its_placement_ended_is_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, told: bool
) -> None:
    """A start that goes on although it was cancelled holds the end of the placement no longer than `END_SECONDS`, and
    the process it brings ends, also when the end of its stream never told it to stop."""
    monkeypatch.setattr(remote, "END_SECONDS", 0.1)

    async def body() -> None:
        program, going, begun = Program(DEAF), asyncio.Event(), asyncio.Event()

        async def stubborn(argv: Sequence[str]) -> Any:
            begun.set()
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.Event().wait()
            await going.wait()
            return await program(argv)

        async def put(_call: str, _number: int, _plain: bytes) -> None:
            """The stream has gone."""

        server = remote.RemoteServer(SimVm(tmp_path / "vm"), seal(), scratch=tmp_path / "kept", spawn=stubborn)
        served = server._opened({"call": CALL, "kind": "agent", "argv": AGENT}, put, lambda _done: None)
        await asyncio.wait_for(begun.wait(), 10.0)
        if told:
            served.stop()
        await asyncio.wait_for(server.close(), 10.0)
        assert (program.processes, server.processes) == ([], 0)
        going.set()
        await until(lambda: bool(program.processes) and program.processes[0].returncode is not None)

    asyncio.run(body())


def test_a_stream_that_cannot_be_opened_fails_the_start_after_its_attempts() -> None:
    opens = [0]

    @contextlib.asynccontextmanager
    async def down() -> AsyncIterator[remote.Link]:
        opens[0] += 1
        if opens[0]:
            raise ConnectionError("device socket down")
        yield Pipe(asyncio.Queue(), asyncio.Queue())

    async def body() -> None:
        with pytest.raises(remote.SpawnFailed, match="stream"):
            await remote.RemoteShell(down, seal()).spawn(AGENT)

    asyncio.run(body())
    assert opens[0] == remote.ATTEMPTS


# -- records out of their number, form or window -----------------------------------------------------------------------

Record = tuple[bytes, dict[str, Any], bytes, int]
"""`(kind, header without the call, body, number)`."""
STARTED: Record = (remote.STARTED, {}, b"", 0)
COLLECT: dict[str, Any] = {
    "kind": "collect",
    "argv": ["sudo", "-n", jobs.HELPER, "collect", "20", "1024"],
    "timeout": 5.0,
    "limit": 64,
    "input": True,
}
"""The opening of a call with an input, without its ID."""


@pytest.mark.parametrize(
    "records",
    [
        [(remote.DATA, {"more": True}, b"x", 2)],
        [(remote.OPEN, {"kind": "agent", "argv": AGENT}, b"", 0)],
        [(remote.OPEN, {"kind": "agent", "argv": AGENT}, b"", 1)],
        [(remote.DATA, {"more": True}, b"", 1)],
        [(remote.DATA, {"more": True}, bytes(remote.WINDOW_BYTES + 1), 1)],
        [(remote.DATA, {"more": False}, b"", 1), (remote.DATA, {"more": True}, b"x", 2)],
        [(remote.GRANT, {"n": 1}, b"", 1)],
        [(remote.GRANT, {"n": "1"}, b"", 1)],
        [(remote.END, {}, b"", 1), (remote.DATA, {"more": False}, b"", 2)],
    ],
    ids=[
        "gap",
        "opened-twice",
        "opened-again",
        "empty-input",
        "beyond-the-window",
        "after-the-half-close",
        "grant-beyond-the-window",
        "grant-no-number",
        "after-the-end",
    ],
)
def test_the_target_ends_a_stream_that_breaks_the_rules(tmp_path: Path, records: list[Record]) -> None:
    async def body() -> None:
        program = Program(DEAF)
        server = remote.RemoteServer(SimVm(tmp_path / "vm"), seal(), scratch=tmp_path / "kept", spawn=program)
        to_target: asyncio.Queue[bytes | str | None] = asyncio.Queue()
        serving = asyncio.ensure_future(server.serve(Pipe(to_target, asyncio.Queue())))
        opening: Record = (remote.OPEN, {"kind": "agent", "argv": AGENT}, b"", 0)
        for kind, header, content, number in [opening, *records]:
            named = {"call": CALL, **header}
            to_target.put_nowait(remote.sealed(server.seal, "source", number, kind, named, body=content))
            await until(lambda: bool(program.processes))  # a stream that ended before would start none
        await asyncio.wait_for(serving, 10.0)  # the target left the stream by itself
        await until(lambda: server.processes == 0)
        assert program.processes[0].returncode is not None

    asyncio.run(body())


@pytest.mark.parametrize(
    "records",
    [
        [(remote.END, {}, b"", 2)],
        [(remote.END, {}, b"", 1), (remote.END, {}, b"", 2)],
        [(remote.DATA, {"more": False, "count": 1}, b"", 1), (remote.END, {}, b"", 2)],
        [(remote.DATA, {"more": False, "count": 2}, b"", 1)],
    ],
    ids=["gap", "given-up-twice", "after-the-input", "another-count"],
)
def test_the_target_ends_a_stream_whose_input_is_out_of_place(tmp_path: Path, records: list[Record]) -> None:
    async def body() -> None:
        server = remote.RemoteServer(SimVm(tmp_path / "vm"), seal(), scratch=sealed_scratch(tmp_path / "kept"))
        to_target: asyncio.Queue[bytes | str | None] = asyncio.Queue()
        opening: Record = (remote.OPEN, COLLECT, b"", 0)
        for kind, header, content, number in [opening, *records]:
            named = {"call": CALL, **header}
            to_target.put_nowait(remote.sealed(server.seal, "source", number, kind, named, body=content))
        await asyncio.wait_for(server.serve(Pipe(to_target, asyncio.Queue())), 10.0)  # it left the stream by itself

    asyncio.run(body())


def test_the_rest_of_the_input_of_a_refused_call_is_dropped(tmp_path: Path) -> None:
    """The source sends on until it hears the refusal: the target counts these records, keeps none and serves on."""

    async def body() -> None:
        server = remote.RemoteServer(SimVm(tmp_path / "vm"), seal(), scratch=sealed_scratch(tmp_path / "kept"))
        to_target: asyncio.Queue[bytes | str | None] = asyncio.Queue()
        to_source: asyncio.Queue[bytes | str | None] = asyncio.Queue()
        serving = asyncio.ensure_future(server.serve(Pipe(to_target, to_source)))

        def send(number: int, kind: bytes, header: dict[str, Any], content: bytes = b"") -> None:
            named = {"call": CALL, **header}
            to_target.put_nowait(remote.sealed(server.seal, "source", number, kind, named, body=content))

        send(0, remote.OPEN, {**COLLECT, "argv": ["bash"]})
        answer = await asyncio.wait_for(to_source.get(), 10.0)
        assert isinstance(answer, bytes)
        kind, header, _body, _number = remote.opened(server.seal, "target", answer)
        assert (kind, header) == (remote.REFUSED, {"call": CALL, "error": "call_refused"})
        await asyncio.sleep(0.05)  # the call's task has ended
        send(1, remote.DATA, {"more": True}, b"x")
        send(2, remote.DATA, {"more": False, "count": 2})
        await until(to_target.empty)
        await asyncio.sleep(0.05)
        assert not serving.done()
        assert (server.executions, to_source.empty()) == (0, True)
        to_target.put_nowait(None)
        with pytest.raises(ConnectionError):
            await asyncio.wait_for(serving, 10.0)

    asyncio.run(body())


def test_the_end_of_an_older_stream_leaves_the_current_one_alone(tmp_path: Path) -> None:
    """A failure or an idle close that belongs to a stream before this one ends no process and closes nothing."""

    async def body() -> None:
        shell, hub = scene(tmp_path, Program(ECHO))
        process = await shell.spawn(AGENT)
        older = Pipe(asyncio.Queue(), asyncio.Queue())
        shell._fail(older)
        assert await drive(process, b"one") == (b"onetotal 3", 3)
        await until(lambda: not shell._processes)
        current = shell._link
        shell._idle_close(older)
        await asyncio.sleep(0.05)
        assert current is not None
        assert shell._link is current
        assert hub.streams == 1
        await shell.close()

    asyncio.run(body())


def test_a_record_whose_sending_is_cancelled_frees_the_stream_for_the_next() -> None:
    """The end of the event loop cancels the sending itself: its turn is given back all the same."""

    async def body() -> None:
        shell = remote.RemoteShell(scripted(lambda _call: [])[0], seal())
        link = Pipe(asyncio.Queue(), asyncio.Queue(maxsize=1))
        link.outbox.put_nowait(b"full")  # the next send waits
        putting = asyncio.ensure_future(shell._put(link, CALL, 0, remote.record(remote.END, {"call": CALL})))
        await until(lambda: shell._sending is not None)
        assert shell._sending is not None
        shell._sending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await putting
        await asyncio.wait_for(shell._send.acquire(), 10.0)

    asyncio.run(body())


@pytest.mark.parametrize(
    "records",
    [
        [(remote.STARTED, {}, b"", 1)],
        [(remote.OUT, {"more": True}, b"x", 0)],
        [STARTED, (remote.STARTED, {}, b"", 1)],
        [STARTED, (remote.OUT, {"more": True}, b"", 1)],
        [STARTED, (remote.OUT, {"more": True}, bytes(remote.WINDOW_BYTES + 1), 1)],
        [STARTED, (remote.OUT, {"more": False}, b"", 1), (remote.OUT, {"more": True}, b"x", 2)],
        [STARTED, (remote.GRANT, {"n": 1}, b"", 1)],
        [STARTED, (remote.CLOSE, {"returncode": "0"}, b"", 1)],
        [STARTED, (remote.CLOSE, {"returncode": 0}, b"", 1), (remote.OUT, {"more": True}, b"x", 2)],
    ],
    ids=[
        "gap",
        "output-before-the-start",
        "started-twice",
        "empty-output",
        "beyond-the-window",
        "after-the-half-close",
        "grant-beyond-the-window",
        "close-no-number",
        "after-the-close",
    ],
)
def test_the_source_ends_a_stream_that_breaks_the_rules(records: list[Record]) -> None:
    keys = seal()

    def answer(call: str) -> list[bytes | str]:
        return [
            remote.sealed(keys, "target", number, kind, {"call": call, **header}, body=content)
            for kind, header, content, number in records
        ]

    async def body() -> None:
        opener, opened = scripted(answer)
        shell = remote.RemoteShell(opener, keys)
        if records[0] != STARTED:
            with pytest.raises(remote.SpawnFailed) as failed:
                await shell.spawn(AGENT)
            assert str(failed.value) == "stream"
        else:
            process = await shell.spawn(AGENT)
            closed = (remote.CLOSE, {"returncode": 0}, b"", 1) in records
            assert await asyncio.wait_for(process.wait(), 10.0) == (0 if closed else remote.LOST)
        await until(lambda: shell._link is None)
        assert opened[0] == 1

    asyncio.run(body())


@pytest.mark.parametrize(
    ("header", "text"),
    [
        ({"error": "call_failed", "detail": "FileNotFoundError"}, "FileNotFoundError"),
        ({"error": "call_expired"}, "call_expired"),
        ({"error": "call_failed", "detail": "a line\nof the other device"}, "call_failed"),
        ({"error": "call_failed", "detail": 7}, "call_failed"),
        ({}, "call_failed"),
    ],
    ids=["type", "code", "text", "number", "nothing"],
)
def test_a_refusal_names_one_word_only(header: dict[str, Any], text: str) -> None:
    """The callers log why a process did not start: what another device wrote there passes only as one word."""
    keys = seal()

    def refused(call: str) -> list[bytes | str]:
        return [remote.sealed(keys, "target", 0, remote.REFUSED, {"call": call, **header})]

    async def body() -> None:
        shell = remote.RemoteShell(scripted(refused)[0], keys)
        with pytest.raises(remote.SpawnFailed) as failed:
            await shell.spawn(AGENT)
        assert str(failed.value) == text
        await shell.close()

    asyncio.run(body())


def test_a_killed_process_the_target_never_closes_ends_after_its_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(remote, "END_SECONDS", 0.05)
    keys = seal()

    def started(call: str) -> list[bytes | str]:
        return [remote.sealed(keys, "target", 0, remote.STARTED, {"call": call})]

    async def body() -> None:
        shell = remote.RemoteShell(scripted(started)[0], keys)
        process = await shell.spawn(STREAM)
        process.kill()
        assert await asyncio.wait_for(process.wait(), 10.0) == remote.KILLED
        assert await process.stdout.read() == b""
        await shell.close()

    asyncio.run(body())


# -- the relay of a job's SSH agent ------------------------------------------------------------------------------------

RELAY = """
import struct, sys
def frame(channel, payload):
    sys.stdout.buffer.write(struct.pack(">II", channel, len(payload)) + payload)
    sys.stdout.buffer.flush()
frame(0, b"ready")
frame(1, b"\\x0b")
head = sys.stdin.buffer.read(8)
answer = sys.stdin.buffer.read(struct.unpack(">II", head)[1])
open(sys.argv[1], "ab").write(answer)
sys.stdin.buffer.read()
"""
"""`workvm-job agent` with one client that asks for the identities once, then waits for the end of its input."""


@pytest.mark.parametrize("broken", [False, True], ids=["stopped", "stream-broken"])
def test_the_relay_of_a_job_answers_over_the_stream_and_ends_like_a_local_one(tmp_path: Path, broken: bool) -> None:
    """`SshAgents` unchanged over a placed VM: the client in the VM gets the answer of the agent on the session's
    device. When the stream breaks while the job runs, the forwarding ends as when the relay's channel breaks on one
    device (`stopped`), its key is dropped, the request is not answered again and no relay starts again."""
    answered = tmp_path / "answered"
    program = Program(RELAY, str(answered))
    recorder = Recorder()
    key = make_key("0193000c-0000-7000-8000-0000000000a1")
    assert key.private is not None
    secret = key.private.private_bytes_raw()

    async def running(_vm: Any, _job: str) -> bool:
        return False

    async def body() -> list[bytes]:
        shell, hub = scene(tmp_path, program)

        async def spawn(_vm: Any, argv: Sequence[str]) -> Any:
            return await spawn_process(shell, argv)

        link = sshagent.Link(
            spawn=spawn, allowed=recorder.allowed, audit=recorder.audit, log=recorder.logs.append, job_over=running
        )
        agents = sshagent.SshAgents(link)
        forwarding = await agents.open(context="ctx", vm=VM, session=SESSION, job_id=JOBS[0], keys=[key])
        await until(lambda: answered.exists() and answered.stat().st_size > 0)
        if broken:
            hub.break_stream(forwarding.process.link.ends)
            assert forwarding.task is not None
            await asyncio.wait_for(forwarding.task, 10.0)
        else:
            await agents.stop_all()
        assert agents.running == {}
        await until(lambda: hub.server.processes == 0)
        await shell.close()
        return hub.seen

    seen = asyncio.run(body())
    assert key.private is None
    assert program.argvs == [tuple(AGENT)]
    assert [row["detail"]["result"] for row in recorder.rows] == ["stopped"]
    content = answered.read_bytes()
    assert content[0] == ssh.IDENTITIES_ANSWER
    assert ssh.Reader(content[1:]).uint32() == 1  # one answer, one key listed
    passed = b"".join(seen)
    assert struct.pack(">II", 1, len(IDENTITIES)) + IDENTITIES not in passed
    assert secret not in passed
