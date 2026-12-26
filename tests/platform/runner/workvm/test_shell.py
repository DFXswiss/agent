"""U-RUN-workvm shell: how the runner reaches `limactl` of a slot (13-work-vm.md section 6.1).

`limactl` is a small real executable in `tmp_path` (a shell script) so `VmShell` and `SlotCommand.sync_runner` run
real subprocesses: stdin from bytes and files, bounded output, output into a file, timeouts, missing binaries and
non-zero exits. The account mode (`sudo -n -u ...`) is only checked as argv; sudo is never run.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import stat
import subprocess
from pathlib import Path
from typing import Any, BinaryIO

import pytest

from agent_runner import bulkio, spawner
from agent_runner.vm.lima import EXIT_NOT_FOUND, EXIT_TIMEOUT, Lima, LimaError
from agent_runner.workvm import shell
from agent_runner.workvm.jobs import ShellResult
from agent_runner.workvm.shell import SlotCommand, VmShell

SCRIPT = """#!/bin/sh
if [ "$1" = shell ]; then
    printf '%s\\n' "$*" > "{log}"
    shift 4
fi
mode=$1
shift
case "$mode" in
    cat) exec cat ;;
    args) printf '%s\\n' "$@" ;;
    big) exec head -c "$1" /dev/zero ;;
    sleep) exec sleep 30 ;;
    quit) exit "$1" ;;
    fail) echo "boom" >&2; exit 3 ;;
    orphan) sleep 30 & printf '%s %s\\n' "$$" "$!" >> "{pids}"; exec sleep 30 ;;
    stubborn) trap '' TERM; printf '%s\\n' "$$" >> "{pids}"; while :; do sleep 0.1; done ;;
    polite) trap 'echo term >> "$1"; exit 0' TERM; printf '%s\\n' "$$" >> "{pids}"; while :; do sleep 0.1; done ;;
    hoard) exec 3<&0; (sleep 0.5; wc -c <&3 > "$1") & printf '%s %s\\n' "$$" "$!" >> "{pids}"; exec sleep 30 ;;
    leaves) sh -c 'sleep 0.6; echo late; exec sleep 30' & printf '%s %s\\n' "$$" "$!" >> "{pids}"; exit 0 ;;
esac
"""
"""`orphan` is the command of an unresponsive guest: a descendant (the `ssh` of `limactl shell`) inherits stdout and
outlives the command; `leaves` exits at once and leaves such a descendant; `stubborn` ignores SIGTERM. They note
their PIDs in `pids.log`."""


@pytest.fixture
def limactl(tmp_path: Path) -> Path:
    path = tmp_path / "bin" / "limactl"
    path.parent.mkdir()
    path.write_text(SCRIPT.format(log=tmp_path / "argv.log", pids=tmp_path / "pids.log"), encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def vm(limactl: Path) -> VmShell:
    return VmShell(SlotCommand((), limactl=str(limactl)), 0, "wvm-0a1b2c3d")


def call(
    target: VmShell,
    argv: list[str],
    *,
    stdin: bytes | Path | None = None,
    timeout: float = 20.0,
    limit: int = 1 << 20,
    out: Path | BinaryIO | None = None,
) -> ShellResult:
    return asyncio.run(target(argv, stdin=stdin, timeout=timeout, limit=limit, out=out))


def test_prefix_self_mode_and_account_mode(limactl: Path) -> None:
    assert SlotCommand((), limactl=str(limactl)).prefix(0) == [str(limactl)]
    assert SlotCommand((), limactl="no-such-limactl-kor29").prefix(3) == ["no-such-limactl-kor29"]
    command = SlotCommand(("agentwvm00", "agentwvm01"))
    assert command.prefix(1) == ["sudo", "-n", "-u", "agentwvm01", shell.WRAPPER]
    assert SlotCommand(("a",), wrapper="/w").prefix(0) == ["sudo", "-n", "-u", "a", "/w"]


def test_sync_runner_runs_limactl(limactl: Path) -> None:
    run = SlotCommand((), limactl=str(limactl)).sync_runner(0)
    done = run(["args", "list", "--json"], 20.0)
    assert (done.returncode, done.stdout, done.stderr) == (0, "list\n--json\n", "")
    assert done.args == [str(limactl), "args", "list", "--json"]
    failed = run(["fail"], 20.0)
    assert (failed.returncode, failed.stderr) == (3, "boom\n")


def test_sync_runner_reports_a_missing_limactl(tmp_path: Path) -> None:
    missing = str(tmp_path / "nowhere" / "limactl")
    done = SlotCommand((), limactl=missing).sync_runner(0)(["list"], 5.0)
    assert (done.returncode, done.stdout, done.stderr) == (EXIT_NOT_FOUND, "", "limactl: not found")
    assert done.args == [missing, "list"]


def test_sync_runner_reports_a_timeout(limactl: Path) -> None:
    done = SlotCommand((), limactl=str(limactl)).sync_runner(0)(["sleep"], 0.3)
    assert (done.returncode, done.stdout, done.stderr) == (EXIT_TIMEOUT, "", "limactl: timed out")


def test_a_start_the_process_bound_refuses_is_a_refused_call(
    limactl: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The device-wide process bound of the spawner (VM-58) refuses a start: nothing ran, and every way of the slot's
    `limactl` answers as it answers a call that started nothing - never an exception into a sampler or a pass."""
    lines: list[str] = []
    monkeypatch.setattr(spawner, "RUNNING", spawner.Running(1))
    monkeypatch.setattr(spawner, "RUNNING_WAIT_S", 0.05)
    monkeypatch.setattr(spawner, "log", lines.append)
    assert spawner.RUNNING.hold(0)
    assert call(vm(limactl), ["args", "x"]) == ShellResult(shell.EXIT_REFUSED, b"", False)
    done = SlotCommand((), limactl=str(limactl)).sync_runner(0)(["list"], 5.0)
    assert (done.returncode, done.stdout, done.stderr) == (
        shell.EXIT_REFUSED,
        "",
        "limactl: spawn_refused process_limit",
    )
    (tmp_path / "acct").mkdir()
    assert SlotCommand(("acct",), home_root=str(tmp_path)).allocated(0, ["vm-a"]) == {"vm-a": None}
    assert len(lines) == 3
    assert not (tmp_path / "argv.log").exists()
    spawner.RUNNING.unhold()


def test_vm_shell_runs_in_the_instance_without_stdin(limactl: Path, tmp_path: Path) -> None:
    result = call(vm(limactl), ["args", "sudo", "-n", "x"])
    assert result == ShellResult(0, b"sudo\n-n\nx\n", False)
    logged = (tmp_path / "argv.log").read_text(encoding="utf-8")
    assert logged == "shell --workdir / wvm-0a1b2c3d args sudo -n x\n"
    # without stdin the command reads /dev/null
    assert call(vm(limactl), ["cat"]) == ShellResult(0, b"", False)


def test_vm_shell_feeds_bytes_and_files(limactl: Path, tmp_path: Path) -> None:
    data = os.urandom(200_000)
    assert call(vm(limactl), ["cat"], stdin=data) == ShellResult(0, data, False)
    assert call(vm(limactl), ["cat"], stdin=b"") == ShellResult(0, b"", False)
    source = tmp_path / "input.bin"
    source.write_bytes(data)
    assert call(vm(limactl), ["cat"], stdin=source) == ShellResult(0, data, False)
    empty = tmp_path / "empty.bin"
    empty.write_bytes(b"")
    assert call(vm(limactl), ["cat"], stdin=empty) == ShellResult(0, b"", False)


def test_a_file_goes_into_a_work_vm_piece_by_piece_in_turn(
    limactl: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 2026-12-26: a push into a work VM shares what a pass of the loop takes with every other transfer (`bulkio.turn`)
    turns: list[int] = []

    async def turn(size: int) -> None:
        turns.append(size)

    monkeypatch.setattr(bulkio, "turn", turn)
    source = tmp_path / "input.bin"
    source.write_bytes(bytes(2 * bulkio.TURN_BYTES + 1))
    assert call(vm(limactl), ["quit", "0"], stdin=b"x") == ShellResult(0, b"", False)
    assert turns == []
    result = call(vm(limactl), ["cat"], stdin=source)
    assert len(result.stdout) == 2 * bulkio.TURN_BYTES + 1
    assert turns == [bulkio.TURN_BYTES, bulkio.TURN_BYTES, 1]


def test_vm_shell_survives_a_command_that_ignores_stdin(limactl: Path, tmp_path: Path) -> None:
    data = b"x" * (4 << 20)
    assert call(vm(limactl), ["quit", "0"], stdin=data) == ShellResult(0, b"", False)
    source = tmp_path / "input.bin"
    source.write_bytes(data)
    assert call(vm(limactl), ["quit", "4"], stdin=source) == ShellResult(4, b"", False)


def test_vm_shell_passes_the_exit_code(limactl: Path) -> None:
    assert call(vm(limactl), ["quit", "7"]) == ShellResult(7, b"", False)


def test_vm_shell_bounds_the_output(limactl: Path) -> None:
    exact = call(vm(limactl), ["big", "5000"], limit=5000)
    assert exact == ShellResult(0, b"\x00" * 5000, False)
    over = call(vm(limactl), ["big", "5000000"], limit=100_000)
    assert over.truncated
    assert over.returncode != 0
    assert len(over.stdout) <= 100_000
    assert set(over.stdout) <= {0}


def test_vm_shell_writes_output_into_a_file(limactl: Path, tmp_path: Path) -> None:
    target = tmp_path / "out.bin"
    assert call(vm(limactl), ["big", "300000"], out=target) == ShellResult(0, b"", False)
    assert target.read_bytes() == b"\x00" * 300_000
    small = call(vm(limactl), ["big", "300000"], out=target, limit=1000)
    assert (small.stdout, small.truncated) == (b"", True)
    assert len(target.read_bytes()) <= 1000


def test_vm_shell_ends_with_the_kill_when_the_output_was_buffered_beyond_the_stream_limit(
    limactl: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A busy loop lets the pipe transport buffer more than the stream's limit before the bound is checked: it stops
    reading (paused) and resumes only when the buffer is read. A call that stopped reading at the bound never saw the
    end of the output, and `wait` waited for it up to the time limit (seen on loaded CI runners as `(124, b"", False)`,
    2026-12-08). Here the output file opens only once the transport has paused, so the first chunk read is over the
    bound with more than the limit still buffered."""
    started: list[asyncio.subprocess.Process] = []
    start = spawner.start

    async def recorded(*args: Any, **options: Any) -> asyncio.subprocess.Process:
        started.append(await start(*args, **options))
        return started[-1]

    enter = bulkio.FileSink.__aenter__

    async def after_the_pause(self: bulkio.FileSink) -> bulkio.FileSink:
        reader = started[0].stdout
        assert reader is not None
        while not reader._paused:  # type: ignore[attr-defined]  # the stream's own flag: it stopped reading
            await asyncio.sleep(0.01)
        return await enter(self)

    monkeypatch.setattr(spawner, "start", recorded)
    monkeypatch.setattr(bulkio.FileSink, "__aenter__", after_the_pause)
    result = call(vm(limactl), ["big", "300000"], out=tmp_path / "out.bin", limit=1000)
    assert (result.stdout, result.truncated) == (b"", True)
    assert result.returncode not in (0, EXIT_TIMEOUT)


def test_vm_shell_times_out(limactl: Path) -> None:
    assert call(vm(limactl), ["sleep"], timeout=0.3) == ShellResult(EXIT_TIMEOUT, b"", False)
    assert call(vm(limactl), ["sleep"], stdin=b"in", timeout=0.3) == ShellResult(EXIT_TIMEOUT, b"", False)


def pids(tmp_path: Path) -> list[list[int]]:
    path = tmp_path / "pids.log"
    if not path.exists():
        return []
    return [[int(word) for word in line.split()] for line in path.read_text(encoding="utf-8").splitlines()]


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def until(condition: Any, within: float = 5.0) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + within
    while not condition():
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(0.02)
    return True


def counting_starts(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    started: list[list[str]] = []
    start = spawner.start

    async def recorded(argv: Any, **options: Any) -> asyncio.subprocess.Process:
        started.append(list(argv))
        return await start(argv, **options)

    monkeypatch.setattr(spawner, "start", recorded)
    return started


def test_a_descendant_holding_stdout_does_not_hold_the_call(limactl: Path, tmp_path: Path) -> None:
    """Seen 2026-12-17: the `ssh` of `limactl shell` waited for the banner of a guest that did not answer and kept
    stdout open after the command was killed; `await process.wait()` waited for it, and with it the metrics round and
    the test runs' reconciliation. The call ends at its time limit, the command is ended and reaped, the descendant
    is not signalled (it is not the runner's: a slot account's, or the shared multiplexer), other questions and other
    VMs are answered while it lingers, and the linger ends with the descendant."""
    blocked = vm(limactl)
    healthy = VmShell(SlotCommand((), limactl=str(limactl)), 1, "wvm-1a1b2c3d")
    key = (blocked.slot, blocked.lima_name)

    async def body() -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        began = loop.time()
        first = await blocked(["orphan"], stdin=b"in", timeout=0.3, limit=1000)
        took = loop.time() - began
        [[command, descendant]] = pids(tmp_path)
        lingered = shell.lingering(*key)
        other = await blocked(["args", "x"], stdin=None, timeout=5.0, limit=1000)
        elsewhere = await healthy(["args", "y"], stdin=None, timeout=5.0, limit=1000)
        reaped = await until(lambda: not alive(command))
        descendant_alive = alive(descendant)
        os.kill(descendant, 9)  # the guest goes: the descendant ends, and with it the linger
        cleared = await until(lambda: not shell.lingering(*key))
        return {
            "first": first,
            "took": took,
            "lingered": lingered,
            "other": other,
            "elsewhere": elsewhere,
            "reaped": reaped,
            "descendant_alive": descendant_alive,
            "cleared": cleared,
        }

    seen = asyncio.run(body())
    assert seen["first"] == ShellResult(EXIT_TIMEOUT, b"", False)
    assert seen["took"] < 2.0  # the time limit, not the descendant's 30 s
    assert seen["lingered"] == (("orphan",),)
    assert seen["other"] == ShellResult(0, b"x\n", False)
    assert seen["elsewhere"] == ShellResult(0, b"y\n", False)
    assert seen["reaped"]  # the command itself ended (SIGTERM) and was reaped
    assert seen["descendant_alive"]  # never signalled by the runner
    assert seen["cleared"]
    assert not spawner._ends


def test_the_lingering_calls_of_a_vm_are_bounded(
    limactl: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """However often a sampler asks an unresponsive guest, at most `LINGER_LIMIT` processes of it linger: beyond, every
    call to that VM answers `EXIT_REFUSED` at once without starting one (never a time-out: WV-48); another VM is not
    affected."""
    monkeypatch.setattr(shell, "LINGER_LIMIT", 2)
    started = counting_starts(monkeypatch)
    logged: list[str] = []
    blocked = VmShell(SlotCommand((), limactl=str(limactl)), 0, "wvm-0a1b2c3d", log=logged.append)

    async def body() -> tuple[list[ShellResult], int, ShellResult, bool]:
        results = [await blocked(["orphan", str(n)], stdin=None, timeout=0.2, limit=100) for n in range(4)]
        starts = len(started)
        elsewhere = await VmShell(SlotCommand((), limactl=str(limactl)), 1, "wvm-1a1b2c3d")(
            ["quit", "0"], stdin=None, timeout=5.0, limit=100
        )
        for _command, descendant in pids(tmp_path):
            os.kill(descendant, 9)
        cleared = await until(lambda: not shell.lingering(blocked.slot, blocked.lima_name))
        return results, starts, elsewhere, cleared

    results, starts, elsewhere, cleared = asyncio.run(body())
    assert results == [ShellResult(EXIT_TIMEOUT, b"", False)] * 2 + [ShellResult(shell.EXIT_REFUSED, b"", False)] * 2
    assert starts == 2
    assert logged == ["runner.workvm shell_refused slot=0 vm=wvm-0a1b2c3d lingering=2"] * 2
    assert elsewhere == ShellResult(0, b"", False)
    assert cleared


def test_a_command_that_ignores_sigterm_is_killed(
    limactl: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(spawner, "END_GRACE_S", 0.2)

    async def body() -> tuple[ShellResult, bool, bool]:
        result = await vm(limactl)(["stubborn"], stdin=None, timeout=0.3, limit=100)
        [[command]] = pids(tmp_path)
        killed = await until(lambda: not alive(command))
        cleared = await until(lambda: not shell.lingering(0, "wvm-0a1b2c3d"))
        return result, killed, cleared

    assert asyncio.run(body()) == (ShellResult(EXIT_TIMEOUT, b"", False), True, True)


def test_a_command_that_exited_while_its_descendant_holds_stdout(limactl: Path, tmp_path: Path) -> None:
    """`limactl` itself may exit while its `ssh` keeps stdout: the call ends at its time limit all the same, nothing is
    signalled, what the descendant writes later is read and dropped, and the linger ends with the descendant."""

    async def body() -> tuple[ShellResult, bool, bool]:
        result = await vm(limactl)(["leaves"], stdin=None, timeout=0.3, limit=100)
        [[_command, descendant]] = pids(tmp_path)
        lingered = shell.lingering(0, "wvm-0a1b2c3d") == (("leaves",),)
        await asyncio.sleep(0.6)  # its late line (after 0.6 s) goes to the end of the call, not to the call
        os.kill(descendant, 9)
        return result, lingered, await until(lambda: not shell.lingering(0, "wvm-0a1b2c3d"))

    assert asyncio.run(body()) == (ShellResult(EXIT_TIMEOUT, b"", False), True, True)


@pytest.mark.parametrize("mode", ["stubborn", "orphan"])
def test_a_cancelled_end_kills_the_command_and_closes_its_pipes(
    limactl: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """The end of a call is cancelled with the event loop (a stopping daemon): it kills the command if it still runs
    (`stubborn`, within its grace) or only closes the pipes the descendant holds (`orphan`), and the call lingers no
    more."""
    monkeypatch.setattr(spawner, "END_GRACE_S", 30.0)

    async def body() -> tuple[bool, bool, bool]:
        await vm(limactl)([mode], stdin=None, timeout=0.3, limit=100)
        command = pids(tmp_path)[0][0]
        if mode == "orphan":
            assert await until(lambda: not alive(command))  # SIGTERM ended it; its descendant holds stdout
        [end] = spawner._ends
        end.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await end
        killed = await until(lambda: not alive(command))
        for line in pids(tmp_path):
            for pid in line[1:]:
                os.kill(pid, 9)
        return killed, not shell.lingering(0, "wvm-0a1b2c3d"), not spawner._ends

    assert asyncio.run(body()) == (True, True, True)


def test_a_cancelled_call_ends_its_command(limactl: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A caller cancelled from outside (a watchdog, a session interrupt, a stopping daemon) gets its cancellation at
    once, and the command does not stay behind. The call does not linger: its retry starts a process again (a guest
    that answers is never refused because a caller was cancelled)."""
    monkeypatch.setattr(spawner, "END_GRACE_S", 0.2)
    started = counting_starts(monkeypatch)

    async def body() -> tuple[bool, float, bool, tuple[tuple[str, ...], ...], ShellResult, int]:
        loop = asyncio.get_running_loop()
        task = asyncio.ensure_future(vm(limactl)(["orphan"], stdin=b"in", timeout=30.0, limit=100))
        assert await until(lambda: len(pids(tmp_path)) == 1)
        began = loop.time()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            cancelled = True
        else:
            cancelled = False
        took = loop.time() - began
        [[command, _descendant]] = pids(tmp_path)
        reaped = await until(lambda: not alive(command))
        held = shell.lingering(0, "wvm-0a1b2c3d")
        retry = await vm(limactl)(["orphan"], stdin=None, timeout=0.3, limit=100)
        starts = len(started)
        for line in pids(tmp_path):
            os.kill(line[1], 9)
        assert await until(lambda: not shell.lingering(0, "wvm-0a1b2c3d"))
        await asyncio.sleep(0.3)  # the timer of the cancelled call's end (its grace) runs: SIGKILL is due no more
        return cancelled, took, reaped, held, retry, starts

    cancelled, took, reaped, held, retry, starts = asyncio.run(body())
    assert cancelled
    assert took < 1.0
    assert reaped
    assert held == ()
    assert retry == ShellResult(EXIT_TIMEOUT, b"", False)
    assert starts == 2  # the retry ran


def test_a_cancelled_call_gives_its_command_sigterm_first(
    limactl: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancelled call sends SIGTERM before SIGKILL: with slot accounts `sudo` relays only a signal it can catch, so
    the slot's `limactl` ends with the call instead of staying behind."""
    monkeypatch.setattr(spawner, "END_GRACE_S", 0.2)
    marker = tmp_path / "term.log"

    async def body() -> str:
        task = asyncio.ensure_future(vm(limactl)(["polite", str(marker)], stdin=None, timeout=30.0, limit=100))
        assert await until(lambda: len(pids(tmp_path)) == 1)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        [[command]] = pids(tmp_path)
        assert await until(lambda: not alive(command))
        await asyncio.sleep(0.3)  # the timer after the grace finds it ended
        return marker.read_text(encoding="utf-8")

    assert asyncio.run(body()) == "term\n"


def test_a_cancelled_call_drops_its_buffered_stdin(
    limactl: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A descendant holds stdin and reads nothing yet (an `ssh` before the banner): the cancelled call closes the
    runner's end of stdin at once and drops what is still buffered, so the descendant later reads only what was in the
    pipe and then its end - the runner keeps no open stdin for it."""
    monkeypatch.setattr(spawner, "END_GRACE_S", 0.2)
    count = tmp_path / "count"
    data = b"x" * (4 << 20)

    async def body() -> int:
        task = asyncio.ensure_future(vm(limactl)(["hoard", str(count)], stdin=data, timeout=30.0, limit=100))
        assert await until(lambda: len(pids(tmp_path)) == 1)
        await asyncio.sleep(0.1)  # the pipe is full, the rest waits in the runner's buffer
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        [[_command, reader]] = pids(tmp_path)
        assert await until(lambda: not alive(reader))  # it read to the end of stdin
        await asyncio.sleep(0.3)  # the timer after the grace
        return int(count.read_text(encoding="utf-8"))

    read = asyncio.run(body())
    assert 0 < read < len(data)  # only what the pipe held; the buffer was dropped


def test_a_cancelled_call_whose_command_already_exited(
    limactl: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`limactl` exited, its descendant still writes into stdout: the cancelled call signals nothing and closes the
    runner's end of the pipe at once, so the descendant's next write fails and it ends (EPIPE)."""
    monkeypatch.setattr(spawner, "END_GRACE_S", 0.2)

    async def body() -> bool:
        task = asyncio.ensure_future(vm(limactl)(["leaves"], stdin=None, timeout=30.0, limit=100))
        assert await until(lambda: len(pids(tmp_path)) == 1)
        [[command, descendant]] = pids(tmp_path)
        assert await until(lambda: not alive(command))
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        ended = await until(lambda: not alive(descendant))  # its late line meets a closed pipe
        with contextlib.suppress(ProcessLookupError):
            os.kill(descendant, 9)
        return ended and not shell.lingering(0, "wvm-0a1b2c3d")

    assert asyncio.run(body())


def test_a_linger_left_by_an_event_loop_refuses_nothing_in_another(
    limactl: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A loop may stop while a call of it lingers (its descendant still holds stdout, its end not cancelled): another
    loop's calls to the same VM are not refused by it, while the first loop still holds its own linger."""
    monkeypatch.setattr(shell, "LINGER_LIMIT", 1)

    async def first() -> tuple[tuple[str, ...], ...]:
        await vm(limactl)(["orphan"], stdin=None, timeout=0.3, limit=100)
        return shell.lingering(0, "wvm-0a1b2c3d")

    async def second() -> tuple[tuple[tuple[str, ...], ...], ShellResult]:
        lingered = shell.lingering(0, "wvm-0a1b2c3d")
        return lingered, await vm(limactl)(["args", "z"], stdin=None, timeout=5.0, limit=100)

    async def drained() -> tuple[tuple[str, ...], ...]:
        for line in pids(tmp_path):
            with contextlib.suppress(ProcessLookupError):
                os.kill(line[1], 9)  # the guest goes: every descendant ends
        assert await until(lambda: not spawner._ends)
        return shell.lingering(0, "wvm-0a1b2c3d")

    old = asyncio.new_event_loop()
    try:
        assert old.run_until_complete(first()) == (("orphan",),)  # stopped, its end still pending
        assert asyncio.run(second()) == ((), ShellResult(0, b"z\n", False))  # not refused by the other loop's linger
        assert old.run_until_complete(drained()) == ()
    finally:
        old.close()


@pytest.mark.parametrize(
    ("files", "found"),
    [(("disk",), "disk"), (("basedisk", "diffdisk"), "diffdisk"), (("disk", "diffdisk"), "disk")],
)
def test_disk_path(tmp_path: Path, files: tuple[str, ...], found: str) -> None:
    """Lima 2.x keeps one `disk`; older instances a `diffdisk` (beside `basedisk`): the one present wins."""
    for name in files:
        (tmp_path / name).write_bytes(b"x")
    assert shell.disk_path(str(tmp_path)) == str(tmp_path / found)


def test_disk_path_of_an_instance_without_disk(tmp_path: Path) -> None:
    (tmp_path / "basedisk").write_bytes(b"x")
    (tmp_path / "diffdisk").mkdir()
    with pytest.raises(FileNotFoundError) as caught:
        shell.disk_path(str(tmp_path))
    assert caught.value.filename == str(tmp_path / "disk")


def test_a_slot_without_its_home_has_no_instances(tmp_path: Path) -> None:
    """HOT-25: after a restart the volume of the slot homes may hang elsewhere. No Lima home, no instance: listing
    finds none, a deletion counts as done (the work VM task never fails on it again), anything else fails."""
    lima = Lima(SlotCommand(("agentwvm00",), home_root=str(tmp_path)).sync_runner(0), prefix="agent")
    assert lima.list() == []
    assert lima.delete("agentwvm-0a1b2c3d") is False
    with pytest.raises(LimaError) as caught:
        lima.rename("agentwvm-0a1b2c3d", "agentwvm-1a1b2c3d")
    assert shell.NO_HOME in caught.value.detail
    seen: list[str] = []

    def absent(path: str) -> bool:
        seen.append(path)
        return False

    command = SlotCommand(("a", "b"), home_root="/r", has_home=absent)
    answer = command.sync_runner(1)(["list", "--json"], 1.0)
    assert answer.args == ["sudo", "-n", "-u", "b", shell.WRAPPER, "list", "--json"]  # nothing ran
    assert seen == ["/r/b"]


def test_the_allocated_bytes_come_from_the_slot_wrapper_and_unknown_stays_unknown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """#1855: the runner learns what a slot's instance directories hold through the wrapper's read-only verb as the
    slot account; a name it does not report, an older wrapper (`limactl` refuses the word), a timeout, self mode and a
    slot without its home all stay unknown - never 0."""
    from agent_runner.workvm.accounts import ALLOCATED_VERB  # noqa: PLC0415 - only this test
    from agent_runner.workvm.shell import WRAPPER, SlotCommand  # noqa: PLC0415 - only this test

    (tmp_path / "acct").mkdir()
    command = SlotCommand(("acct",), home_root=str(tmp_path))
    seen: list[list[str]] = []

    def answered(argv: list[str], **_options: Any) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, "vm-a 4\nvm-b x\nother 9\n", "")

    monkeypatch.setattr(spawner, "run", answered)
    assert command.allocated(0, ["vm-a", "vm-b"]) == {"vm-a": 4096, "vm-b": None}
    assert seen == [["sudo", "-n", "-u", "acct", WRAPPER, ALLOCATED_VERB, "vm-a", "vm-b"]]
    monkeypatch.setattr(spawner, "run", lambda argv, **_o: subprocess.CompletedProcess(argv, 1, "", "unknown flag"))
    assert command.allocated(0, ["vm-a"]) == {"vm-a": None}

    def slow(argv: list[str], **_options: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(argv, 1.0)

    monkeypatch.setattr(spawner, "run", slow)
    assert command.allocated(0, ["vm-a"]) == {"vm-a": None}
    assert SlotCommand(()).allocated(0, ["vm-a"]) == {"vm-a": None}
    assert SlotCommand(("gone",), home_root=str(tmp_path)).allocated(0, ["vm-a"]) == {"vm-a": None}
    assert command.allocated(0, []) == {}
