"""What becomes of a call of a placed work VM when the runner of its device restarts, or the device gives no answer
(ML-18, docs/platform/spec/13-work-vm.md section 8): the call runs at most once, ends as soon as the hub says that the
placement ended, and the session hears once whether its command ran, did not run or may have run.

The calls go through the hub's own stream (`test_remote_calls_stream.Hub`) or a stream that breaks at a chosen record
(`Cut`); the tool answers come from the manager with the kit's fake guest and `HubSide` of `test_placed_source.py`.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any, cast

import pytest

from agent_runner import sealfile
from agent_runner.github import snapshot
from agent_runner.guestlink.errors import GuestRefused
from agent_runner.store.migrate import migrate
from agent_runner.sync.http import HubRefusal
from agent_runner.vaultuse import ssh
from agent_runner.vm.lima import EXIT_TIMEOUT
from agent_runner.workvm import calls, jobs, placed_source, records, remote
from agent_runner.workvm import manager as manager_module
from agent_runner.workvm.jobs import Lost, ShellResult
from agent_runner.workvm.manager import CallFailed, WorkVms
from agent_runner.workvm.placed_source import PlacedShell, PlacedSource
from agent_runner.workvm.shell import EXIT_REFUSED

from .kit import FakeGuest, Job, World, pack_tar, session
from .test_placed_source import ID, OTHER, HubSide, answer, live_session, party_knowing, recorded, rows, wire
from .test_remote_calls_stream import PLACEMENT
from .test_remote_calls_stream import Hub as Sockets
from .test_remote_shell import JOBS, SimVm
from .test_remote_shell import placed as in_memory
from .test_ssh_jobs import ENV, ITEM, Relays, make_key

EXEC: dict[str, Any] = {"cpus": 4, "command": "make", "sync": "none", "wait_seconds": 0}
START = jobs.start_argv(JOBS[0], "/workspace", None)
RESTARTED = answer("ended", reason="restart")
"""The hub's word on the placement once the target's runner restarted (`placed_target`)."""


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    assert migrate(runner_dsn).status == "applied"
    created = World(dsn=runner_dsn, tmp=tmp_path)

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


@pytest.fixture(autouse=True)
def _quick(monkeypatch: pytest.MonkeyPatch) -> None:
    """The hub is asked every 50 ms instead of every 2 s."""
    monkeypatch.setattr(placed_source, "QUEUE_POLL", 0.05)


def placed_shell(
    shell: remote.RemoteShell, logs: list[str], ended: Callable[[], Awaitable[bool]] | None = None
) -> PlacedShell:
    async def connect() -> remote.RemoteShell:
        return shell

    return PlacedShell(connect, logs.append, ended)


async def start(shell: PlacedShell, timeout: float = 30.0) -> ShellResult:
    spec = jobs.start_input("true", [], None)
    return await asyncio.wait_for(shell(START, stdin=spec, timeout=timeout, limit=4096), 10.0)


# -- the call ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("ran", [True, False], ids=["answer-lost", "still-running"])
def test_a_command_in_flight_when_the_targets_runner_restarts_runs_once_and_is_not_known(
    tmp_path: Path, ran: bool
) -> None:
    """The target ran the start, or runs it, when its runner stops: the next runner serves the placement no more. The
    source's repetition runs nothing and ends with the hub's word, long before the 60 s of the call."""

    async def scene() -> tuple[ShellResult, SimVm, float]:
        hub, vm = Sockets(), SimVm(tmp_path / "vm")
        reached, restarted = asyncio.Event(), asyncio.Event()

        async def held(argv: Any, **options: Any) -> Any:
            if ran:
                await vm(argv, **options)
            reached.set()
            await asyncio.Event().wait()

        async def ended() -> bool:
            return restarted.is_set()

        shell = placed_shell(hub.placed(cast(SimVm, held), tmp_path), [], ended)
        began = time.monotonic()
        call = asyncio.ensure_future(start(shell))
        await asyncio.wait_for(reached.wait(), 10.0)
        before = hub.target.calls
        assert before is not None
        hub.target.calls = calls.Calls(hub.target.channel, kem=hub.target.kem, peer_keys=lambda _device, _org: None)
        await hub.target.socket_ended()
        restarted.set()
        found = await call
        await before.remove(PLACEMENT)
        await shell.close()
        return found, vm, time.monotonic() - began

    found, vm, seconds = asyncio.run(scene())
    assert found == ShellResult(EXIT_TIMEOUT, b"", False, Lost(None, True))
    assert vm.started.get(JOBS[0], 0) == int(ran)
    assert seconds < 9.0


class Cut:
    """A stream that takes `takes` records of the call, answers one record if there is a `reply` - `output`, or the word
    of a refusal -, then breaks; every later stream does not open."""

    def __init__(self, takes: int, reply: str | None = None) -> None:
        self.seal = remote.RecordSeal(remote.new_key(), PLACEMENT)
        self.takes, self.reply, self.streams = takes, reply, 0
        self.answers: asyncio.Queue[bytes] = asyncio.Queue()

    @contextlib.asynccontextmanager
    async def opened(self) -> AsyncIterator[Any]:
        self.streams += 1
        if self.streams > 1:
            raise ConnectionError("no peer")
        yield self

    async def send(self, message: bytes | str) -> None:
        if self.takes == 0:
            raise ConnectionError("cut")
        self.takes -= 1
        if self.takes == 0 and self.reply is not None:
            assert isinstance(message, bytes)
            _kind, header, _body, _number = remote.opened(self.seal, "source", message)
            call = str(header["call"])
            if self.reply == "output":
                said = remote.record(remote.OUT, {"call": call, "more": True}, b"x")
            else:
                said = remote.record(remote.REFUSED, {"call": call, "error": self.reply})
            self.answers.put_nowait(self.seal.seal("target", call, 0, said))

    async def recv(self) -> bytes | str:
        first = await self.answers.get()
        self.answers.put_nowait(b"broken")
        return first


@pytest.mark.parametrize(
    ("takes", "reply", "ran"),
    [(0, None, False), (1, None, None), (2, "output", True)],
    ids=["nothing-sent", "all-sent", "output-came"],
)
def test_the_source_says_what_it_knows_of_a_call_without_an_answer(
    takes: int, reply: str | None, ran: bool | None
) -> None:
    """The command's input is its last record: before it was begun the target cannot have run the call."""
    logs: list[str] = []

    async def scene() -> ShellResult:
        cut = Cut(takes, reply)
        return await start(placed_shell(remote.RemoteShell(cut.opened, cut.seal), logs))

    found = asyncio.run(scene())
    assert found == ShellResult(EXIT_TIMEOUT, b"", False, Lost(ran, False))
    assert logs == ["error=LinkBroken"]


@pytest.mark.parametrize("word", ["call_expired", "call_refused"])
def test_a_refusal_of_the_whole_call_never_says_whether_it_ran(word: str) -> None:
    """The target gave the call's answer up, or may not read it any more: it ran, or its input could not be stored."""

    async def scene() -> ShellResult:
        cut = Cut(2, word)
        return await start(placed_shell(remote.RemoteShell(cut.opened, cut.seal), []))

    assert asyncio.run(scene()) == ShellResult(EXIT_REFUSED, b"", False, Lost(None, False))


def test_a_call_whose_input_was_never_stored_is_not_said_to_have_run_once_its_answer_was_given_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The target's disk is full for the input of the start, its answer is lost with the stream, and the answer of a
    later call takes its place (`KEPT_CALLS`): the repetition hears `call_expired`, though nothing ever ran."""
    monkeypatch.setattr(remote, "KEPT_CALLS", 1)
    open_write, failures = sealfile.open_write, [OSError(errno.ENOSPC, "full")]
    words: list[str | None] = []

    def full_once(path: Path, *seal: Any) -> Any:
        if failures:
            raise failures.pop()
        return open_write(path, *seal)

    async def scene() -> tuple[ShellResult, SimVm]:
        vm = SimVm(tmp_path / "vm")
        _shell, hub = in_memory(vm, tmp_path)
        keys = hub.server.seal
        streams: list[Any] = []
        other = remote.RemoteShell(hub.opener, keys)

        class Heard:
            def __init__(self, link: Any) -> None:
                self.send = link.send
                self.link = link

            async def recv(self) -> bytes | str:
                if len(streams) == 1:  # the answer is there and never arrives
                    while not hub.server.kept or hub.sent["source"] < 2:
                        await asyncio.sleep(0.01)
                    assert (await other(jobs.version_argv(), stdin=None, timeout=5.0, limit=64)).returncode == 0
                    raise ConnectionError("cut")
                message = await self.link.recv()
                words.append(remote.opened(keys, "target", message)[1].get("error"))
                return cast(bytes, message)

        @contextlib.asynccontextmanager
        async def opened() -> AsyncIterator[Any]:
            async with hub.opener() as link:
                streams.append(link)
                yield Heard(link)

        monkeypatch.setattr(sealfile, "open_write", full_once)
        shell = placed_shell(remote.RemoteShell(opened, keys), [])
        found = await start(shell)
        await shell.close()
        await other.close()
        return found, vm

    found, vm = asyncio.run(scene())
    assert (failures, words) == ([], ["call_expired"])
    assert [call[3] for call in vm.calls] == ["version"]
    assert found == ShellResult(EXIT_REFUSED, b"", False, Lost(None, False))


def test_a_call_with_a_stream_is_left_to_its_time(tmp_path: Path) -> None:
    """The hub is not asked while the stream holds, whatever it would say and however long the call takes."""

    async def scene() -> ShellResult:
        hub, vm, word = Sockets(), SimVm(tmp_path / "vm"), [False]

        async def slow(argv: Any, **options: Any) -> Any:
            await asyncio.sleep(0.4)
            return await vm(argv, **options)

        async def ended() -> bool:
            return word[0]

        shell = placed_shell(hub.placed(cast(SimVm, slow), tmp_path), [], ended)
        await shell(jobs.version_argv(), stdin=None, timeout=10.0, limit=64)  # it opens the stream
        word[0] = True
        jobs.ANSWER_BY.set(time.monotonic())
        found = await start(shell)
        await shell.close()
        return found

    assert asyncio.run(scene()) == ShellResult(0, b"", False)


APPLY = ["sudo", "-n", jobs.HELPER, "apply", "."]
PACK = ["sudo", "-n", jobs.HELPER, "pack", "."]


@pytest.mark.parametrize("way", ["to_vm", "from_vm"])
def test_a_workspace_that_travels_longer_than_the_call_may_take_arrives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    """The mirrors of 2026-12-30 that never arrived: 8 MiB over a line with 0.1 s to each window take well over the
    call's one second, and the call runs once, because they move on all the time."""
    monkeypatch.setattr(remote, "MARGIN", 0.9)
    data = bytes(range(256)) * (32 << 10)
    ran: list[int] = []

    async def vm(argv: Any, *, stdin: Any, out: Any = None, **_options: Any) -> ShellResult:
        ran.append(0 if stdin is None else len(sealfile.read_bytes(stdin)))
        if argv[3] == "pack":
            out.write(data)
        return ShellResult(0, b"", False)

    async def scene() -> tuple[ShellResult, float]:
        hub = Sockets()
        hub.source.delay = hub.target.delay = 0.1
        shell = placed_shell(hub.placed(cast(SimVm, vm), tmp_path), [])
        began = time.monotonic()
        if way == "to_vm":
            found = await shell(APPLY, stdin=data, timeout=0.1, limit=64)
        else:
            found = await shell(PACK, stdin=None, timeout=0.1, limit=len(data))
        await shell.close()
        return found, time.monotonic() - began

    found, seconds = asyncio.run(scene())
    assert found == ShellResult(0, b"" if way == "to_vm" else data, False)
    assert ran == [len(data) if way == "to_vm" else 0]
    assert seconds > 1.0


@pytest.mark.parametrize("bound", ["stands-still", "whole-time"])
def test_a_transfer_that_stands_still_or_never_ends_ends_its_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bound: str
) -> None:
    """The target takes no more of the input after the first records, or takes it for ever but slowly: the call ends
    after its own time from the last record, or after `TRAVEL_SECONDS` in all, and its command never ran."""
    monkeypatch.setattr(remote, "MARGIN", 0.9)
    monkeypatch.setattr(placed_source, "TRAVEL_SECONDS", 2.0)
    logs: list[str] = []

    async def scene() -> tuple[ShellResult, SimVm, float]:
        hub, vm = Sockets(), SimVm(tmp_path / "vm")
        shell = placed_shell(hub.placed(vm, tmp_path), logs)
        await shell(jobs.version_argv(), stdin=None, timeout=10.0, limit=64)  # it opens the stream
        hub.target.delay = 60.0 if bound == "stands-still" else 0.2
        began = time.monotonic()
        found = await asyncio.wait_for(shell(APPLY, stdin=bytes(64 << 20), timeout=0.1, limit=64), 10.0)
        seconds = time.monotonic() - began
        await shell.close()
        return found, vm, seconds

    found, vm, seconds = asyncio.run(scene())
    assert found == ShellResult(EXIT_TIMEOUT, b"", False, Lost(False, False))
    assert [call[3] for call in vm.calls] == ["version"]
    assert logs == ["error=TimeoutError"]
    assert seconds >= (1.0 if bound == "stands-still" else 2.0)


def test_only_what_no_attempt_reached_before_counts_as_progress() -> None:
    """A stream that breaks again and again repeats the same records: the call's time does not start anew."""

    async def scene() -> list[bool]:
        sent, steps = remote.Sent(), []
        for step in ({"carried": 1}, {"carried": 2}, {"carried": 1}, {"carried": 2}, {"told": 1}, {"carried": 3}):
            sent.moved = None
            sent.travelled(**step)
            steps.append(sent.moved is not None)
        return steps

    assert asyncio.run(scene()) == [True, True, False, False, True, True]


@pytest.mark.parametrize("word", ["running", "error"])
def test_a_call_without_a_stream_ends_when_the_answer_of_its_tool_is_due(word: str) -> None:
    """The hub still says that the placement runs, or says nothing: the call ends in time for the guest all the same,
    also when its first cancellation is swallowed as `RemoteShell` may do while it drops a stream."""
    logs: list[str] = []
    swallowed: list[bool] = []

    async def connect() -> remote.RemoteShell:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            swallowed.append(True)
        await asyncio.Event().wait()
        raise AssertionError

    async def ended() -> bool:
        if word == "error":
            raise RuntimeError("hub")
        return False

    async def scene() -> ShellResult:
        jobs.ANSWER_BY.set(time.monotonic() + 0.2)
        return await start(PlacedShell(connect, logs.append, ended))

    assert asyncio.run(scene()) == ShellResult(EXIT_TIMEOUT, b"", False, Lost(False, False))
    assert swallowed == [True]
    assert ("asked_error=RuntimeError" in logs) == (word == "error")
    assert logs[-1] == "error=WorkVmError"


@pytest.mark.parametrize("held_by", ["pause", "hub"])
def test_neither_a_pause_nor_a_silent_hub_holds_a_call_beyond_the_due_answer(
    monkeypatch: pytest.MonkeyPatch, held_by: str
) -> None:
    """The call waits for its stream, or it failed at once and asks the hub a last time."""
    monkeypatch.setattr(placed_source, "QUEUE_POLL", 5.0)

    async def connect() -> remote.RemoteShell:
        if held_by == "pause":
            await asyncio.Event().wait()
        raise jobs.WorkVmError("workvm_unavailable")

    async def ended() -> bool:
        await asyncio.Event().wait()
        raise AssertionError

    async def scene() -> float:
        began = time.monotonic()
        jobs.ANSWER_BY.set(began + 0.2)
        assert (await start(PlacedShell(connect, lambda _line: None, ended))).lost == Lost(False, False)
        return time.monotonic() - began

    assert asyncio.run(scene()) < 4.0


def test_a_call_that_gets_its_stream_while_the_hub_is_asked_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub's answer takes until the answer of the tool is due; the stream came meanwhile."""
    monkeypatch.setattr(placed_source, "QUEUE_POLL", 0.3)

    async def scene() -> ShellResult:
        hub, vm, asked = Sockets(), SimVm(tmp_path / "vm"), asyncio.Event()

        async def slow(argv: Any, **options: Any) -> Any:
            await asyncio.sleep(0.8)
            return await vm(argv, **options)

        async def connect() -> remote.RemoteShell:
            await asked.wait()
            return hub.placed(cast(SimVm, slow), tmp_path)

        async def ended() -> bool:
            asked.set()
            await asyncio.Event().wait()
            raise AssertionError

        shell = PlacedShell(connect, lambda _line: None, ended)
        jobs.ANSWER_BY.set(time.monotonic() + 0.6)
        found = await start(shell)
        await shell.close()
        return found

    assert asyncio.run(scene()) == ShellResult(0, b"", False)


def test_work_that_outlives_its_tool_call_waits_for_a_stream_beyond_the_calls_answer(tmp_path: Path) -> None:
    """The mirror a call left behind: the stream comes back several looks after the answer of the call was due."""

    async def scene() -> tuple[ShellResult, ShellResult]:
        hub, vm = Sockets(), SimVm(tmp_path / "vm")
        shell = hub.placed(vm, tmp_path)

        async def connect() -> remote.RemoteShell:
            await asyncio.sleep(0.4)
            return shell

        jobs.ANSWER_BY.set(time.monotonic())
        cut = await start(PlacedShell(connect, lambda _line: None))
        found = await jobs.outliving(start(PlacedShell(connect, lambda _line: None)))
        await shell.close()
        return cut, found

    cut, found = asyncio.run(scene())
    assert cut.lost == Lost(False, False)
    assert found == ShellResult(0, b"", False)


@pytest.mark.parametrize("again", [1, 3])
def test_a_caller_cancelled_again_leaves_no_task_and_no_open_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, again: int
) -> None:
    """The further cancellations come while the first is still ending the call (`RemoteShell` may swallow one): the
    caller ends only once the call, the look at the hub and the output did."""
    closed: list[Path] = []

    class Output:
        def __init__(self, path: Path) -> None:
            self.path = path

        def close(self) -> None:
            closed.append(self.path)

    monkeypatch.setattr(placed_source, "_Output", Output)
    monkeypatch.setattr(placed_source, "QUEUE_POLL", 0.5)

    async def scene() -> None:
        begun, ending = asyncio.Event(), asyncio.Event()

        async def connect() -> remote.RemoteShell:
            begun.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                ending.set()
            await asyncio.Event().wait()
            raise AssertionError

        shell = PlacedShell(connect, lambda _line: None)
        before = asyncio.all_tasks()
        call = asyncio.ensure_future(
            shell(jobs.version_argv(), stdin=None, timeout=30.0, limit=64, out=tmp_path / "out")
        )
        await begun.wait()
        call.cancel()
        await ending.wait()
        for _ in range(again):
            call.cancel()
            await asyncio.sleep(0.01)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(asyncio.shield(call), 10.0)
        assert asyncio.all_tasks() - before == set()

    asyncio.run(scene())
    assert closed == [tmp_path / "out"]


# -- the tools ---------------------------------------------------------------------------------------------------------


async def failed(vms: WorkVms, tool: str, arguments: Mapping[str, Any]) -> tuple[str, str]:
    with pytest.raises(CallFailed) as caught:
        await vms.call(None, session(), tool, arguments)
    return caught.value.error, caught.value.message


async def running(world: World, vms: WorkVms) -> tuple[PlacedSource, HubSide]:
    """The session's VM runs on another own device of its organization, which may use its SSH keys."""
    hub = HubSide()
    placed = wire(world, vms, hub, party_knowing(own=True))
    await recorded(vms)
    return placed, hub


def silent(world: World, command: str, ran: bool | None, *, ended: bool) -> None:
    """The device answers no call of `command` any more."""
    world.helper_fail[command] = ShellResult(EXIT_TIMEOUT, b"", False, Lost(ran, ended))


ENDED = {
    True: "The command ran, but its result is lost: the work VM ended on its device with everything in it. Check what"
    " it did outside the work VM before you run it again. workvm_exec starts a new work VM once the platform has closed"
    " this one.",
    False: "The command did not run: the work VM ended on its device with everything in it. workvm_exec starts a new"
    " work VM once the platform has closed this one.",
    None: "It is not known whether the command ran: the work VM ended on its device with everything in it. Check what"
    " it did outside the work VM before you run it again. workvm_exec starts a new work VM once the platform has closed"
    " this one.",
}
NO_ANSWER = {
    True: f"The command started as job {JOBS[0]}, but the device of its work VM did not answer. workvm_output with this"
    " job_id gives its result.",
    False: "The command did not run: the device of its work VM did not take it. Run it again.",
    None: "It is not known whether the command ran: the device of its work VM gave no word on its start. Ask"
    f" workvm_output for the job {JOBS[0]} before you run it again: if the command ran, that gives its result.",
}


JOB_GONE = manager_module.JOB_LOST.format(job_id=JOBS[0], workvm_id=ID)


@pytest.fixture
def _one_job(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(jobs, "new_job_id", lambda: JOBS[0])


def test_the_next_command_after_a_restart_of_the_target_ends_the_vm_and_did_not_run(world: World) -> None:
    """Through the real shell of a placed VM: its first call finds no stream and hears the hub's word. The VM ends at
    once, not at the pass of the next minute, and the command after it gets a new one."""

    async def body(vms: WorkVms) -> HubSide:
        placed, hub = await running(world, vms)
        placed.ask, hub.standing = hub.start, RESTARTED
        kit, vms.deps.shell_for = vms.deps.shell_for, cast(Any, placed.shell)
        assert await failed(vms, "workvm_exec", EXEC) == ("unavailable", ENDED[False])
        assert rows(world) == [("deleted", "failed", PLACEMENT, False)]
        vms.deps.shell_for, hub.standing = kit, answer("running", OTHER)
        assert (await vms.request(session(), {"cpus": 4}))["workvm_id"] != ID
        return hub

    assert world.run(body).cancelled == [(PLACEMENT, "stopped")]
    assert world.started == []
    assert f"runner.workvm placed_lost workvm_id={ID} placement={PLACEMENT} state=ended reason=restart" in world.logs


@pytest.mark.usefixtures("_one_job")
@pytest.mark.parametrize("ended", [True, False], ids=["vm-ended", "no-answer"])
@pytest.mark.parametrize("ran", [True, False, None], ids=["ran", "not-run", "unknown"])
@pytest.mark.parametrize("tool", ["workvm_exec", "workvm_browse"])
def test_a_command_whose_start_got_no_answer_says_once_what_became_of_it(
    world: World, tool: str, ran: bool | None, ended: bool
) -> None:
    """Only a command that did not run may be run again without a look; a VM that may still run stays. A job that may
    have started is followed, and once its VM ended, a later call of it names that end."""
    silent(world, "start", ran, ended=ended)
    arguments = EXEC if tool == "workvm_exec" else {"cpus": 4, "url": "https://example.test/"}

    async def body(vms: WorkVms) -> None:
        placed, hub = await running(world, vms)
        if ended:
            placed.over[PLACEMENT] = "state=ended reason=restart"
        assert await failed(vms, tool, arguments) == ("unavailable", (ENDED if ended else NO_ANSWER)[ran])
        assert hub.cancelled == ([(PLACEMENT, "stopped")] if ended else [])
        assert set(vms.runs) == (set() if ended or ran is False else {JOBS[0]})
        if ended:
            gone = manager_module.NO_VM if ran is False else JOB_GONE
            for later in ("workvm_output", "workvm_kill"):
                assert await failed(vms, later, {"job_id": JOBS[0], "wait_seconds": 0}) == ("not_found", gone)

    world.run(body)
    assert [state for state, *_ in rows(world)] == ["deleted" if ended else "running"]


@pytest.mark.usefixtures("_one_job")
@pytest.mark.parametrize("ran", [True, None], ids=["ran", "unknown"])
@pytest.mark.parametrize("by", ["pass", "release"])
def test_a_job_whose_start_got_no_answer_names_the_later_end_of_its_vm(world: World, by: str, ran: bool | None) -> None:
    """The VM ends only after the tool error of the start, on its device or by a release that finds no such job yet:
    neither tool says that the session has no work VM, or that the job was still running."""
    live_session(world)
    silent(world, "start", ran, ended=False)

    async def body(vms: WorkVms) -> None:
        placed, hub = await running(world, vms)
        assert await failed(vms, "workvm_exec", EXEC) == ("unavailable", NO_ANSWER[ran])
        if by == "pass":
            hub.standing = RESTARTED
            assert await placed.settle(vms) == [ID]
        else:
            await vms.release(session(), {})
        for tool in ("workvm_output", "workvm_kill", "workvm_output"):
            assert await failed(vms, tool, {"job_id": JOBS[0], "wait_seconds": 0}) == ("not_found", JOB_GONE)
        assert vms.runs == {}

    world.run(body)


@pytest.mark.usefixtures("_one_job")
@pytest.mark.parametrize("first", ["cancelled", "vm-ended"])
def test_a_start_given_up_on_its_way_names_the_end_of_its_vm(world: World, first: str) -> None:
    """The call is cancelled before its answer, or a call beside it hears first that the VM ended."""

    async def body(vms: WorkVms) -> None:
        placed, _hub = await running(world, vms)
        kit, sent = vms.deps.shell_for, asyncio.Event()

        def shell_for(vm: Any) -> Any:
            shell = kit(vm)

            async def call(argv: Any, **options: Any) -> ShellResult:
                if argv[3] == "start":
                    sent.set()
                    await asyncio.Event().wait()
                return await shell(argv, **options)

            return call

        vms.deps.shell_for = shell_for
        command = asyncio.ensure_future(vms.call(None, session(), "workvm_exec", EXEC))
        await asyncio.wait_for(sent.wait(), 10.0)
        [vm] = await records.placed(vms.deps.db)
        if first == "vm-ended":
            placed.over[PLACEMENT] = "state=ended reason=restart"
            assert await placed.lost(vms, vm)
        command.cancel()
        with pytest.raises(asyncio.CancelledError):
            await command
        if first == "cancelled":
            assert list(vms.runs) == [JOBS[0]]
            placed.over[PLACEMENT] = "state=ended reason=restart"
            assert await placed.lost(vms, vm)
        assert vms.runs == {}
        assert await failed(vms, "workvm_output", {"job_id": JOBS[0], "wait_seconds": 0}) == ("not_found", JOB_GONE)

    world.run(body)


@pytest.mark.usefixtures("_one_job")
@pytest.mark.parametrize("arrived", [True, False], ids=["started", "never-started"])
def test_an_uncertain_start_is_followed_until_its_vm_settles_it(world: World, arrived: bool) -> None:
    """A VM that does not name the job proves nothing while the start may still take effect there. After that the job is
    forgotten and holds nothing; one the VM names is a job like any other."""
    live_session(world)
    silent(world, "start", None, ended=False)

    async def body(vms: WorkVms) -> None:
        placed, _hub = await running(world, vms)
        assert await failed(vms, "workvm_exec", EXEC) == ("unavailable", NO_ANSWER[None])
        assert await placed.settle(vms) == []
        assert vms.runs[JOBS[0]].unsure_until == world.now + manager_module.START_SETTLED
        if arrived:
            job = world.helper.jobs[JOBS[0]] = Job(command="make")
            assert await placed.settle(vms) == []
            assert vms.runs[JOBS[0]].unsure_until is None
            job.state, job.exit_code = "exited", 0
        world.now += manager_module.START_SETTLED
        assert vms.executing(ID)
        assert await placed.settle(vms) == []
        assert not vms.executing(ID)
        assert vms.lost_jobs == {}

    world.run(body)
    assert [state for state, *_ in rows(world)] == ["running"]


@pytest.mark.usefixtures("_one_job")
def test_an_answer_to_a_question_from_before_the_deadline_does_not_forget_the_job(world: World) -> None:
    """The VM is asked while the start may still take effect and answers only after that: the start may lie between."""
    silent(world, "start", None, ended=False)

    def late(seen: World) -> None:
        if seen.shell_calls[-1][1] == "wait":
            seen.now += manager_module.START_SETTLED

    async def body(vms: WorkVms) -> None:
        await running(world, vms)
        assert await failed(vms, "workvm_exec", EXEC) == ("unavailable", NO_ANSWER[None])
        world.on_shell = late
        await failed(vms, "workvm_output", {"job_id": JOBS[0], "wait_seconds": 0})
        assert set(vms.runs) == {JOBS[0]}
        world.on_shell = None
        await failed(vms, "workvm_output", {"job_id": JOBS[0], "wait_seconds": 0})
        assert vms.runs == {}

    world.run(body)


@pytest.mark.usefixtures("_one_job")
@pytest.mark.parametrize("ended", [True, False], ids=["vm-ended", "vm-runs"])
@pytest.mark.parametrize(("code", "ran"), [(EXIT_TIMEOUT, None), (EXIT_REFUSED, False), (255, None)])
@pytest.mark.parametrize("tool", ["workvm_exec", "workvm_browse"])
def test_a_start_that_failed_on_its_device_is_only_called_not_run_when_nothing_was_started(
    world: World, tool: str, code: int, ran: bool | None, ended: bool
) -> None:
    """The device answered: its own shell timed out, started no process, or lost its channel to the VM. A call beside
    this one may have heard already that the VM ended."""
    world.helper_fail["start"] = ShellResult(code, b"", False)
    arguments = EXEC if tool == "workvm_exec" else {"cpus": 4, "url": "https://example.test/"}

    async def body(vms: WorkVms) -> None:
        placed, _hub = await running(world, vms)
        if ended:
            placed.over[PLACEMENT] = "state=ended reason=restart"
        assert await failed(vms, tool, arguments) == ("unavailable", (ENDED if ended else NO_ANSWER)[ran])

    world.run(body)


@pytest.mark.parametrize("ended", [True, False], ids=["vm-ended", "vm-runs"])
def test_a_page_that_was_read_is_never_called_not_run_when_its_screenshot_finds_no_place(
    world: World, ended: bool
) -> None:
    """The workspace refuses the path after the page ran: that sentence stays, unless the VM ended meanwhile."""
    world.scripts[manager_module.BROWSE_COMMAND] = (json.dumps({"screenshot": "/x.png"}).encode() + b"\n", "exited", 0)
    world.export_error = GuestRefused("files", 400, "path_invalid")
    arguments = {"cpus": 4, "url": "https://example.test/", "action": "screenshot", "path": "a/b.png"}

    async def body(vms: WorkVms) -> None:
        placed, _hub = await running(world, vms)
        if ended:
            placed.over[PLACEMENT] = "state=ended reason=restart"
        expected = ("params_invalid", "The path is not a valid directory of the workspace.")
        assert await failed(vms, "workvm_browse", arguments) == (("unavailable", ENDED[True]) if ended else expected)

    world.run(body)


@pytest.mark.parametrize(("ran", "kept"), [(None, True), (True, True), (False, False)])
def test_a_command_that_may_run_keeps_its_ssh_keys(
    world: World, monkeypatch: pytest.MonkeyPatch, ran: bool | None, kept: bool
) -> None:
    """Its agent connection ends with its relay in the VM; whether the job is over is then asked without the due answer
    of the call that began it."""

    async def open_keys(_context: Any, _session_id: str, item_ids: list[str]) -> list[ssh.Key]:
        return [make_key(item_id) for item_id in item_ids]

    monkeypatch.setattr(ssh, "open_keys", open_keys)
    silent(world, "start", ran, ended=False)
    relays, due = Relays(), dues(world)

    async def body(vms: WorkVms) -> None:
        await running(world, vms)
        relays.wire(vms)
        with pytest.raises(CallFailed):
            await vms.call(ENV, session(), "workvm_exec", EXEC | {"ssh_keys": [ITEM]})
        [(_vm, _argv, relay)] = relays.started
        assert relay.killed is not kept
        assert len(vms.ssh_agents.running) == int(kept)
        for forwarding in list(vms.ssh_agents.running.values()):
            relay.end()
            assert forwarding.task is not None
            await forwarding.task

    world.run(body)
    assert [row["detail"]["result"] for row in relays.rows] == ["stopped" if kept else "not_started"]
    assert due["start"] is not None
    assert due.get("wait") is None


def test_a_command_cancelled_after_its_start_was_sent_keeps_its_ssh_keys(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job may run on the other device, so its agent connection is not ended as one of a job that never started."""

    async def open_keys(_context: Any, _session_id: str, item_ids: list[str]) -> list[ssh.Key]:
        return [make_key(item_id) for item_id in item_ids]

    monkeypatch.setattr(ssh, "open_keys", open_keys)
    relays = Relays()

    async def body(vms: WorkVms) -> None:
        await running(world, vms)
        relays.wire(vms)
        kit, sent = vms.deps.shell_for, asyncio.Event()

        def shell_for(vm: Any) -> Any:
            shell = kit(vm)

            async def call(argv: Any, **options: Any) -> ShellResult:
                if argv[3] == "start":
                    sent.set()
                    await asyncio.Event().wait()
                return await shell(argv, **options)

            return call

        vms.deps.shell_for = shell_for
        command = asyncio.ensure_future(vms.call(ENV, session(), "workvm_exec", EXEC | {"ssh_keys": [ITEM]}))
        await asyncio.wait_for(sent.wait(), 10.0)
        command.cancel()
        with pytest.raises(asyncio.CancelledError):
            await command
        [(_vm, _argv, relay)] = relays.started
        assert relay.killed is False
        [forwarding] = vms.ssh_agents.running.values()
        relay.end()
        assert forwarding.task is not None
        await forwarding.task

    world.run(body)
    assert [row["detail"]["result"] for row in relays.rows] == ["stopped"]


def dues(world: World) -> dict[str, float | None]:
    """When the answer of its tool call was due for each command the VM got, as the call saw it."""
    found: dict[str, float | None] = {}

    def look(seen: World) -> None:
        found[seen.shell_calls[-1][1]] = jobs.ANSWER_BY.get()

    world.on_shell = look
    return found


def test_the_mirror_and_the_timeline_of_a_job_are_not_bound_to_the_answer_of_the_call(world: World) -> None:
    world.workspace, world.reported = {"a.txt": b"x"}, []
    world.scripts["make"] = (b"done", "exited", 0)
    due = dues(world)

    async def body(vms: WorkVms) -> None:
        await running(world, vms)
        await vms.call(None, session(), "workvm_exec", EXEC | {"sync": "to_vm", "wait_seconds": 30})
        await vms.wait_captures(ID)

    world.run(body)
    assert due["start"] is not None
    assert due["wait"] is not None
    assert (due["apply"], due["memory"]) == (None, None)


@pytest.mark.usefixtures("_one_job")
@pytest.mark.parametrize("ended", [True, False], ids=["vm-ended", "no-answer"])
def test_a_command_that_started_is_never_called_not_run(world: World, ended: bool) -> None:
    """The start answered, the wait for its output did not. The sentence names the way to the result."""
    silent(world, "wait", None, ended=ended)

    async def body(vms: WorkVms) -> None:
        placed, _hub = await running(world, vms)
        if ended:
            placed.over[PLACEMENT] = "state=lost reason=lease"
        expected = (ENDED if ended else NO_ANSWER)[True]
        assert await failed(vms, "workvm_exec", EXEC) == ("unavailable", expected)
        assert len(vms.runs) == (0 if ended else 1)
        if not ended:
            world.helper_fail.clear()
            found = await vms.call(None, session(), "workvm_output", {"job_id": JOBS[0], "wait_seconds": 0})
            assert found["command"] == "make"

    world.run(body)
    assert len(world.started) == 1


@pytest.mark.parametrize("ended", [True, False], ids=["vm-ended", "no-answer"])
def test_a_status_without_the_job_list_does_not_say_that_no_job_runs(world: World, ended: bool) -> None:
    silent(world, "list", None, ended=ended)
    due = dues(world)

    async def body(vms: WorkVms) -> None:
        placed, _hub = await running(world, vms)
        if ended:
            placed.over[PLACEMENT] = "state=ended reason=restart"
        lost = (
            "The call has no result: the work VM ended on its device with everything in it. workvm_exec starts a new"
            " work VM once the platform has closed this one."
        )
        unread = "The jobs of the work VM could not be read from its device. Call workvm_status again."
        assert await failed(vms, "workvm_status", {}) == ("unavailable", lost if ended else unread)
        if ended:
            assert await vms.call(None, session(), "workvm_status", {}) == {"workvm": None, "jobs": []}

    world.run(body)
    assert due["list"] is not None
    assert [state for state, *_ in rows(world)] == ["deleted" if ended else "running"]


@pytest.mark.parametrize("tool", ["workvm_output", "workvm_kill"])
def test_a_job_whose_vm_ended_on_its_device_is_named_the_same_way_every_time(world: World, tool: str) -> None:
    async def body(vms: WorkVms) -> None:
        placed, _hub = await running(world, vms)
        job_id = (await vms.call(None, session(), "workvm_exec", EXEC))["job_id"]
        silent(world, "wait", None, ended=True)
        silent(world, "kill", None, ended=True)
        placed.over[PLACEMENT] = "state=ended reason=restart"
        expected = ("not_found", manager_module.JOB_LOST.format(job_id=job_id, workvm_id=ID))
        assert await failed(vms, tool, {"job_id": job_id, "wait_seconds": 0}) == expected
        assert await failed(vms, tool, {"job_id": job_id, "wait_seconds": 0}) == expected

    world.run(body)
    assert rows(world) == [("deleted", "failed", PLACEMENT, False)]


@pytest.mark.parametrize("by", ["call", "pass"])
def test_a_health_pass_does_not_make_the_end_of_a_placement_forgotten(
    world: World, monkeypatch: pytest.MonkeyPatch, by: str
) -> None:
    """The health pass knows this device's own VMs only and drops every other alarm, also just before the deletion."""
    live_session(world)

    async def body(vms: WorkVms) -> None:
        placed, hub = await running(world, vms)
        job_id = (await vms.call(None, session(), "workvm_exec", EXEC))["job_id"]
        delete = vms.delete

        async def later(vm: Any, **options: Any) -> bool:
            await vms.health_pass()
            return await delete(vm, **options)

        monkeypatch.setattr(vms, "delete", later)
        if by == "call":
            silent(world, "wait", None, ended=True)
            placed.over[PLACEMENT] = "state=ended reason=restart"
        else:
            hub.standing = RESTARTED
            assert await placed.settle(vms) == [ID]
        expected = ("not_found", manager_module.JOB_LOST.format(job_id=job_id, workvm_id=ID))
        assert await failed(vms, "workvm_output", {"job_id": job_id, "wait_seconds": 0}) == expected

    world.run(body)


def test_the_end_of_a_placement_spares_a_vm_that_was_placed_again_meanwhile(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Looked at again under the VM's lock, not only before it."""
    silent(world, "start", None, ended=True)

    async def body(vms: WorkVms) -> None:
        placed, hub = await running(world, vms)
        placed.over[PLACEMENT] = "state=ended reason=restart"
        delete = vms.delete

        async def later(vm: Any, **options: Any) -> bool:
            await records.update(vms.deps.db, vm.id, remote_placement=OTHER)
            return await delete(vm, **options)

        monkeypatch.setattr(vms, "delete", later)
        assert await failed(vms, "workvm_exec", EXEC) == ("unavailable", ENDED[None])
        assert hub.cancelled == []

    world.run(body)
    assert rows(world) == [("running", None, OTHER, True)]


def test_a_sync_of_a_vm_that_ended_on_its_device_says_so_also_while_the_hub_takes_no_end(world: World) -> None:
    silent(world, "crypt", None, ended=True)

    async def body(vms: WorkVms) -> None:
        placed, hub = await running(world, vms)
        placed.over[PLACEMENT] = "state=ended reason=restart"
        hub.refusal = HubRefusal(503, "internal", retry_after=None)
        error, message = await failed(vms, "workvm_sync", {"direction": "to_vm"})
        assert (error, message) == (
            "unavailable",
            "The call has no result: the work VM ended on its device with everything in it. workvm_exec starts a new"
            " work VM once the platform has closed this one.",
        )
        assert rows(world) == [("deleting", "failed", PLACEMENT, True)]
        assert await failed(vms, "workvm_exec", EXEC) == ("unavailable", manager_module.NOT_RUNNING)  # not closed yet
        [vm] = await records.placed(vms.deps.db)
        assert await placed.lost(vms, vm)  # a call beside it hears the same, and nothing is deleted twice
        hub.refusal = None
        assert await placed.settle(vms) == [ID]  # the pass tells the hub again
        assert await placed.settle(vms) == []
        assert placed.over == {}

    world.run(body)


def test_a_sync_is_not_tied_to_the_answer_of_its_tool_call(world: World) -> None:
    """Both directions reach the VM without a due answer; a command keeps its own."""
    due: dict[str, float | None] = {}

    def look(found: World) -> None:
        due[found.shell_calls[-1][1]] = jobs.ANSWER_BY.get()

    async def body(vms: WorkVms) -> None:
        await running(world, vms)
        world.workspace, world.helper.pack = {"a.txt": b"A"}, pack_tar({"b.txt": b"B"})
        world.on_shell = look
        await vms.call(None, session(), "workvm_sync", {"direction": "to_vm"})
        await vms.call(None, session(), "workvm_sync", {"direction": "from_vm", "path": "out"})
        await vms.call(None, session(), "workvm_exec", EXEC)

    world.run(body)
    assert (due["apply"], due["pack"]) == (None, None)
    assert due["start"] is not None


@pytest.mark.parametrize("ended", [False, True], ids=["vm-runs", "vm-ended"])
def test_a_mirror_whose_export_outlasts_the_answer_and_the_stream_goes_on_until_the_vm_ends(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ended: bool
) -> None:
    """The export takes 0.6 s: the answer of the tool is due after 0.2 s, and the stream closes after 0.1 s without a
    call. The files arrive over a new stream; once the hub says that the placement ended, the call ends at once."""
    monkeypatch.setattr(manager_module, "_budget", lambda *_: 0.2)
    sockets, vm = Sockets(), SimVm(tmp_path / "vm")
    world.workspace = {"a.txt": b"A"}
    streams: list[int] = []

    class Slow(FakeGuest):
        async def export_files(self, *arguments: Any, **options: Any) -> str:
            await asyncio.sleep(0.6)
            streams.append(sockets.hints)
            sockets.running = not ended
            return await super().export_files(*arguments, **options)

    async def guest_for(env: Any, local: Any) -> Any:
        return Slow(world)

    async def served(argv: Any, **options: Any) -> ShellResult:
        if argv[3] == "crypt":
            return ShellResult(0, b'{"state": "open"}\n', False)
        return await vm(argv, **options)

    monkeypatch.setattr(snapshot, "guest_for", guest_for)

    async def body(vms: WorkVms) -> float:
        placed, _hub = await running(world, vms)

        async def over() -> bool:
            if not sockets.running:
                placed.over[PLACEMENT] = "state=lost reason=device_lost"
            return not sockets.running

        remote_shell = sockets.placed(cast(SimVm, served), tmp_path, idle=0.1)
        shell = placed_shell(remote_shell, world.logs, over)
        monkeypatch.setattr(vms.deps, "shell_for", lambda _vm: shell)
        await shell(jobs.version_argv(), stdin=None, timeout=10.0, limit=64)  # the stream the export outlasts
        began = time.monotonic()
        if ended:
            error, message = await failed(vms, "workvm_sync", {"direction": "to_vm"})
            assert (error, message.split(":")[0]) == ("unavailable", "The call has no result")
        else:
            assert (await vms.call(None, session(), "workvm_sync", {"direction": "to_vm"}))["files"] == 1
            assert sockets.hints > streams[0]
        seconds = time.monotonic() - began
        await shell.close()
        return seconds

    assert world.run(body) < 10.0
    assert (tmp_path / "vm" / "a.txt").exists() is not ended
    assert [state for state, *_ in rows(world)] == ["deleted" if ended else "running"]


def test_a_volume_that_never_answers_over_a_stream_that_holds_is_named_in_time(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The device took the call and its VM gives no answer. The stream waits `remote.MARGIN` longer than the call's own
    time, so the tool call gives up before it, while the guest waits: it names the VM and its device."""
    monkeypatch.setattr(manager_module, "VOLUME_LEAST", 0.2)
    monkeypatch.setattr(manager_module, "VOLUME_GRACE", 0.1)
    monkeypatch.setattr(manager_module, "GUEST_MAX", manager_module.ANSWER_RESERVE + manager_module.LIST_SECONDS + 0.2)
    sockets, vm, asked = Sockets(), SimVm(tmp_path / "vm"), list[str]()

    async def hangs(argv: Any, **options: Any) -> ShellResult:
        asked.append(argv[3])
        if argv[3] == "crypt":
            await asyncio.Event().wait()
        return await vm(argv, **options)

    async def body(vms: WorkVms) -> float:
        await running(world, vms)
        shell = placed_shell(sockets.placed(cast(SimVm, hangs), tmp_path), world.logs)
        monkeypatch.setattr(vms.deps, "shell_for", lambda _vm: shell)
        await shell(jobs.version_argv(), stdin=None, timeout=10.0, limit=64)  # it opens the stream
        found = await records.get(vms.deps.db, ID)
        assert found is not None
        where = f"the work VM {ID} on the device {found.remote_target}"
        began = time.monotonic()
        said = await failed(vms, "workvm_status", {})
        seconds = time.monotonic() - began
        assert said == ("unavailable", manager_module.VOLUME_UNANSWERED.format(where=where))
        await shell.close()
        return seconds

    assert world.run(body) < manager_module.ANSWER_RESERVE < remote.MARGIN
    assert asked == ["version", "crypt"]
    assert rows(world)[0][0] == "running"


def test_a_vm_of_this_device_answers_as_before(world: World) -> None:
    """Its shell names nothing as lost: the tool error of a start or a wait without an answer stays the one it was."""

    async def body(vms: WorkVms) -> None:
        await vms.request(session(), {"cpus": 4})
        for command in ("wait", "start"):
            world.helper_fail = {command: ShellResult(EXIT_TIMEOUT, b"", False)}
            expected = ("unavailable", "The work VM did not answer as expected. Try again.")
            assert await failed(vms, "workvm_exec", EXEC) == expected
        world.helper_fail = {"list": ShellResult(EXIT_TIMEOUT, b"", False)}
        found = await vms.call(None, session(), "workvm_status", {})
        assert (found["workvm"]["state"], found["jobs"]) == ("running", [])

    world.run(body)
