"""What becomes of a call of a placed work VM when the runner of its device restarts, or the device gives no answer
(ML-18, docs/platform/spec/13-work-vm.md section 8): the call runs at most once, ends as soon as the hub says that the
placement ended, and the session hears once whether its command ran, did not run or may have run.

The calls go through the hub's own stream (`test_remote_calls_stream.Hub`) or a stream that breaks at a chosen record
(`Cut`); the tool answers come from the manager with the kit's fake guest and `HubSide` of `test_placed_source.py`.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any, cast

import pytest

from agent_runner.github import snapshot
from agent_runner.store.migrate import migrate
from agent_runner.sync.http import HubRefusal
from agent_runner.vm.lima import EXIT_TIMEOUT
from agent_runner.workvm import calls, jobs, placed_source, records, remote
from agent_runner.workvm import manager as manager_module
from agent_runner.workvm.jobs import Lost, ShellResult
from agent_runner.workvm.manager import CallFailed, WorkVms
from agent_runner.workvm.placed_source import PlacedShell, PlacedSource

from .kit import World, session
from .test_placed_source import ID, OTHER, HubSide, answer, recorded, rows, wire
from .test_remote_calls_stream import PLACEMENT
from .test_remote_calls_stream import Hub as Sockets
from .test_remote_shell import JOBS, SimVm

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


def over(*words: bool) -> Callable[[], Awaitable[bool]]:
    """The hub's word whether the placement ended: `words` in turn, the last one again."""
    left = list(words)

    async def ended() -> bool:
        return left.pop(0) if len(left) > 1 else left[0]

    return ended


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
        hub, vm, reached = Sockets(), SimVm(tmp_path / "vm"), asyncio.Event()

        async def held(argv: Any, **options: Any) -> Any:
            if ran:
                await vm(argv, **options)
            reached.set()
            await asyncio.Event().wait()

        shell = placed_shell(hub.placed(cast(SimVm, held), tmp_path), [], over(False, False, True))
        began = time.monotonic()
        call = asyncio.ensure_future(start(shell))
        await asyncio.wait_for(reached.wait(), 10.0)
        before = hub.target.calls
        assert before is not None
        hub.target.calls = calls.Calls(hub.target.channel, kem=hub.target.kem, peer_keys=lambda _device, _org: None)
        await hub.target.socket_ended()
        found = await call
        await before.remove(PLACEMENT)
        await shell.close()
        return found, vm, time.monotonic() - began

    found, vm, seconds = asyncio.run(scene())
    assert found == ShellResult(EXIT_TIMEOUT, b"", False, Lost(None, True))
    assert vm.started.get(JOBS[0], 0) == int(ran)
    assert seconds < 9.0


class Cut:
    """A stream that takes `takes` records of the call, answers one record of output if `heard`, then breaks; every
    later stream does not open."""

    def __init__(self, takes: int, *, heard: bool = False) -> None:
        self.seal = remote.RecordSeal(remote.new_key(), PLACEMENT)
        self.takes, self.heard, self.streams = takes, heard, 0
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
        if self.takes == 0 and self.heard:
            assert isinstance(message, bytes)
            _kind, header, _body, _number = remote.opened(self.seal, "source", message)
            call = str(header["call"])
            output = remote.record(remote.OUT, {"call": call, "more": True}, b"x")
            self.answers.put_nowait(self.seal.seal("target", call, 0, output))

    async def recv(self) -> bytes | str:
        first = await self.answers.get()
        self.answers.put_nowait(b"broken")
        return first


@pytest.mark.parametrize(
    ("takes", "heard", "ran"),
    [(0, False, False), (1, False, None), (2, True, True)],
    ids=["nothing-sent", "all-sent", "output-came"],
)
def test_the_source_says_what_it_knows_of_a_call_without_an_answer(takes: int, heard: bool, ran: bool | None) -> None:
    """The command's input is its last record: before it was begun the target cannot have run the call."""
    logs: list[str] = []

    async def scene() -> ShellResult:
        cut = Cut(takes, heard=heard)
        return await start(placed_shell(remote.RemoteShell(cut.opened, cut.seal), logs))

    found = asyncio.run(scene())
    assert found == ShellResult(EXIT_TIMEOUT, b"", False, Lost(ran, False))
    assert logs == ["error=LinkBroken"]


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


# -- the tools ---------------------------------------------------------------------------------------------------------


async def failed(vms: WorkVms, tool: str, arguments: Mapping[str, Any]) -> tuple[str, str]:
    with pytest.raises(CallFailed) as caught:
        await vms.call(None, session(), tool, arguments)
    return caught.value.error, caught.value.message


async def running(world: World, vms: WorkVms) -> tuple[PlacedSource, HubSide]:
    hub = HubSide()
    placed = wire(world, vms, hub)
    await recorded(vms)
    return placed, hub


def silent(world: World, command: str, ran: bool | None, *, ended: bool) -> None:
    """The device answers no call of `command` any more."""
    world.helper_fail[command] = ShellResult(EXIT_TIMEOUT, b"", False, Lost(ran, ended))


ENDED = {
    True: "The command ran, but its result is lost: the work VM ended on its device with everything in it. Check what"
    " it did outside the work VM before you run it again. The next workvm_exec starts a new work VM.",
    False: "The command did not run: the work VM ended on its device with everything in it. The next workvm_exec"
    " starts a new work VM.",
    None: "It is not known whether the command ran: the work VM ended on its device with everything in it. Check what"
    " it did outside the work VM before you run it again. The next workvm_exec starts a new work VM.",
}
NO_ANSWER = {
    True: "The command ran, but its result is lost: the device of its work VM did not answer. Look for its job with"
    " workvm_status before you run it again.",
    False: "The command did not run: the device of its work VM did not answer. Run it again.",
    None: "It is not known whether the command ran: the device of its work VM did not answer. Look for its job with"
    " workvm_status before you run it again.",
}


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


@pytest.mark.parametrize("ended", [True, False], ids=["vm-ended", "no-answer"])
@pytest.mark.parametrize("ran", [True, False, None], ids=["ran", "not-run", "unknown"])
@pytest.mark.parametrize("tool", ["workvm_exec", "workvm_browse"])
def test_a_command_whose_start_got_no_answer_says_once_what_became_of_it(
    world: World, tool: str, ran: bool | None, ended: bool
) -> None:
    """Only a command that did not run may be run again without a look; a VM that may still run stays."""
    silent(world, "start", ran, ended=ended)
    arguments = EXEC if tool == "workvm_exec" else {"cpus": 4, "url": "https://example.test/"}

    async def body(vms: WorkVms) -> None:
        placed, hub = await running(world, vms)
        if ended:
            placed.over[PLACEMENT] = "state=ended reason=restart"
        assert await failed(vms, tool, arguments) == ("unavailable", (ENDED if ended else NO_ANSWER)[ran])
        assert hub.cancelled == ([(PLACEMENT, "stopped")] if ended else [])
        assert vms.runs == {}

    world.run(body)
    assert [state for state, *_ in rows(world)] == ["deleted" if ended else "running"]


@pytest.mark.parametrize("ended", [True, False], ids=["vm-ended", "no-answer"])
def test_a_command_that_started_is_never_called_not_run(world: World, ended: bool) -> None:
    """The start answered, the wait for its output did not."""
    silent(world, "wait", None, ended=ended)

    async def body(vms: WorkVms) -> None:
        placed, _hub = await running(world, vms)
        if ended:
            placed.over[PLACEMENT] = "state=lost reason=lease"
        expected = (ENDED if ended else NO_ANSWER)[True]
        assert await failed(vms, "workvm_exec", EXEC) == ("unavailable", expected)
        assert len(vms.runs) == (0 if ended else 1)

    world.run(body)
    assert len(world.started) == 1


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


def test_a_sync_of_a_vm_that_ended_on_its_device_says_so_also_while_the_hub_takes_no_end(world: World) -> None:
    silent(world, "crypt", None, ended=True)

    async def body(vms: WorkVms) -> None:
        placed, hub = await running(world, vms)
        placed.over[PLACEMENT] = "state=ended reason=restart"
        hub.refusal = HubRefusal(503, "internal", retry_after=None)
        error, message = await failed(vms, "workvm_sync", {"direction": "to_vm"})
        assert (error, message) == (
            "unavailable",
            "The call has no result: the work VM ended on its device with everything in it. The next workvm_exec"
            " starts a new work VM.",
        )
        assert rows(world) == [("deleting", "failed", PLACEMENT, True)]
        [vm] = await records.placed(vms.deps.db)
        assert await placed.lost(vms, vm)  # a call beside it hears the same, and nothing is deleted twice
        hub.refusal = None
        assert await placed.settle(vms) == [ID]  # the pass tells the hub again
        assert await placed.settle(vms) == []
        assert placed.over == {}

    world.run(body)


def test_a_vm_of_this_device_answers_as_before(world: World) -> None:
    """Its shell names nothing as lost: the tool error of a start or a wait without an answer stays the one it was."""

    async def body(vms: WorkVms) -> None:
        await vms.request(session(), {"cpus": 4})
        for command in ("wait", "start"):
            world.helper_fail = {command: ShellResult(EXIT_TIMEOUT, b"", False)}
            expected = ("unavailable", "The work VM did not answer as expected. Try again.")
            assert await failed(vms, "workvm_exec", EXEC) == expected

    world.run(body)
