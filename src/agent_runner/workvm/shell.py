"""How the runner reaches `limactl` for a work VM slot (docs/platform/spec/13-work-vm.md section 6.1).

A slot is a macOS account that owns one Lima home. In production the runner runs `limactl` for a slot only through
`sudo -n -u <account> <wrapper>`, where the root-owned wrapper (`accounts.wrapper_script`) sets the slot's `HOME`,
`LIMA_HOME` and `PATH` itself and executes `limactl` with the given arguments; the runner's own environment never
reaches the slot account. In `TEST_MODE` with `WORKVM_SLOTS_SELF` every slot is the runner's own account and its
`limactl` (no host filter: refused by the configuration outside `TEST_MODE`).

`SlotCommand.prefix(slot)` is the argv before `limactl`'s own arguments; `sync_runner(slot)` is the `LimactlRun` of
`agent_runner.vm.lima.Lima` for that slot, `partial_remover(slot)` its remover of interrupted clones (through the
same wrapper, HOT-59) and `lima(slot, prefix)` the `Lima` with both. A slot whose home is missing (its volume hangs
elsewhere after a restart, HOT-25) has no Lima home, so no instance can exist there: `sync_runner` answers without
running anything - `list` with no instance, `delete` like `limactl` for a missing instance (so a deletion counts as
done and the work VM task never fails on it again and again), everything else as a failure (`slot home missing`).
Every `limactl` and `sudo` here starts through `agent_runner.spawner` (`posix_spawn`, never a `fork` of the runner).
`VmShell` runs a command inside a work VM (`limactl shell`) with bounded output, optional stdin (bytes or a file) and
optional output into a file; the file is read and written in the threads of `bulkio` (HOT-49), never in the event
loop's thread. Output beyond the bound kills the command, and what it wrote before it died is read and dropped up to
the end of its output, so the call ends with the kill and not with its time limit.

A call ends at its time limit, also when the guest does not answer. asyncio's `Process.wait` returns only once every
pipe of the child is closed, and a descendant of the command - the `ssh` that `limactl shell` starts, waiting for the
banner of a guest that does not answer - keeps the write end of stdout open after the command itself was killed: an
`await process.wait()` after the kill then waits as long as that descendant lives (seen 2026-12-17: every metrics
round stalled in it, and the test runs' reconciliation hung before `wait_clear` for hours). So a call that ends at its
time limit, or is cancelled, never waits for its process: it answers (`EXIT_TIMEOUT`) or re-raises at once and hands
the process to `_end`, a task of its own, which sends the command SIGTERM (with slot accounts `sudo` relays it to the
slot's `limactl`), SIGKILL after `END_GRACE_S`, then reads and drops stdout up to its end and reaps the process. Only
the started process itself is signalled, through its `Popen` (never a process group, never a PID found otherwise): a
descendant of a slot account is not the runner's to signal, and the shared SSH multiplexer of an instance (`ssh
-o ControlMaster`, a daemon of its own session) is never touched.

While `_end` waits for the end of a call's stdout, the call lingers (`lingering`). A new call with the same argv to
the same VM, or any call to a VM with `LINGER_LIMIT` lingering calls, answers `EXIT_TIMEOUT` at once without starting
a process: the guest has not answered the same question yet, and another `limactl shell` would hang the same way. The
lingering calls of one VM are therefore bounded however often a sampler or a reconciliation asks - the probes of the
monitoring every round, `workvm-job list` of the test runs' reconciliation - instead of a new orphan per round. A
lingering call ends with its descendant: when the guest answers or goes (its instance stopped or deleted, the
forwarded SSH port closed), and at the latest with the event loop (a cancelled `_end` kills and closes what it holds).
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import functools
import os
import re
import shutil
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from agent_runner import bulkio, spawner
from agent_runner.vm.lima import (
    EXIT_NOT_FOUND,
    EXIT_TIMEOUT,
    Instance,
    Lima,
    LimactlRun,
    LimaError,
    LimaTimeout,
    PartialRemover,
)
from agent_runner.workvm.accounts import HOME_ROOT, PARTIAL_ABSENT, PARTIAL_REMOVED, PARTIAL_VERB
from agent_runner.workvm.jobs import ShellResult

WRAPPER = "/usr/local/libexec/agent-runner-workvm-limactl"
_REFUSED = re.compile(r"partial clone NOT removed: ([a-z_]+)")
"""The closed reason of a refusal of the wrapper's removal (`accounts.wrapper_script`)."""
CHUNK = 65536
END_GRACE_S = 1.0
"""How long `_end` waits for the command after SIGTERM before SIGKILL, and after SIGKILL for its exit (module
docstring); the call itself never waits for it."""
LINGER_LIMIT = 4
"""Lingering calls of one VM beyond which every new call to it answers `EXIT_TIMEOUT` at once (module docstring): the
two probes of the monitoring and a `workvm-job list` fit, a guest that answers none of them gets no more."""
_EXIT_POLL_S = 0.01
_lingering: dict[tuple[int, str], list[tuple[str, ...]]] = {}
"""The argv of the lingering calls per (slot, Lima name), one entry per call (module docstring)."""
_ends: set[asyncio.Task[None]] = set()
"""The running `_end` tasks (asyncio keeps only weak references to tasks)."""


def lingering(slot: int, lima_name: str) -> tuple[tuple[str, ...], ...]:
    """The argv of the calls to the VM that still wait for the end of their output (module docstring)."""
    return tuple(_lingering.get((slot, lima_name), ()))


@dataclass(frozen=True)
class SlotCommand:
    """The `limactl` argv prefix per slot: `accounts[slot]` through sudo and the wrapper, or `limactl` itself when
    `accounts` is empty (self mode)."""

    accounts: tuple[str, ...]
    limactl: str = "limactl"
    wrapper: str = WRAPPER
    home_root: str = HOME_ROOT
    has_home: Callable[[str], bool] = os.path.isdir

    def prefix(self, slot: int) -> list[str]:
        if not self.accounts:
            return [shutil.which(self.limactl) or self.limactl]
        return ["sudo", "-n", "-u", self.accounts[slot], self.wrapper]

    def sync_runner(self, slot: int) -> LimactlRun:
        prefix = self.prefix(slot)

        def run(argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
            command = [*prefix, *argv]
            if self.accounts and not self.has_home(f"{self.home_root}/{self.accounts[slot]}"):
                return _without_home(command, argv)
            try:
                return spawner.run(command, capture_output=True, text=True, timeout=timeout, check=False)
            except FileNotFoundError:
                return subprocess.CompletedProcess(command, EXIT_NOT_FOUND, "", "limactl: not found")
            except subprocess.TimeoutExpired:
                return subprocess.CompletedProcess(command, EXIT_TIMEOUT, "", "limactl: timed out")

        return run

    def partial_remover(self, slot: int) -> PartialRemover | None:
        """How `Lima.delete` removes the leftover of an interrupted clone in the slot's Lima home (HOT-59): with slot
        accounts through the same `sudo -n -u <account> <wrapper>` as `limactl` (`accounts.PARTIAL_VERB`; the runner
        account may not read a slot home, 0700), never by touching the directory itself; None in self mode (the runner
        owns the directory, `lima.remove_own_partial`). A slot without its home has no leftover (False)."""
        if not self.accounts:
            return None
        prefix = self.prefix(slot)
        home = f"{self.home_root}/{self.accounts[slot]}"

        def remove(instance: Instance, timeout: float) -> bool:
            if not self.has_home(home):
                return False
            command = [*prefix, PARTIAL_VERB, instance.name]
            try:
                done: subprocess.CompletedProcess[str] = spawner.run(
                    command, capture_output=True, text=True, timeout=timeout, check=False
                )
            except subprocess.TimeoutExpired:
                raise LimaTimeout("delete", detail="partial clone: timed out") from None
            answer = done.stdout.strip()
            if done.returncode == 0 and answer in (PARTIAL_REMOVED, PARTIAL_ABSENT):
                return answer == PARTIAL_REMOVED
            # a closed detail only: the wrapper's stderr may name the slot home (`rm: cannot remove '<path>'`)
            refused = _REFUSED.search(done.stderr or "")
            detail = (
                f"partial clone NOT removed: {refused.group(1)}" if refused else f"partial clone: rc={done.returncode}"
            )
            raise LimaError("lima_failed", "delete", returncode=done.returncode, detail=detail)

        return remove

    def lima(self, slot: int, prefix: str) -> Lima:
        """The `Lima` of one slot: its `limactl` and its remover of interrupted clones go the same way."""
        return Lima(self.sync_runner(slot), prefix=prefix, remove_partial=self.partial_remover(slot))


NO_HOME = "slot home missing"
IGNORED_MISSING = "Ignoring non-existent instance"
"""What `limactl delete -f` prints for a missing instance (`Lima.delete` then reports it as not there)."""


def _without_home(command: list[str], argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    """The answer for a slot without a home (module docstring)."""
    if argv[:1] == ["list"]:
        return subprocess.CompletedProcess(command, 0, "", "")
    if argv[:1] == ["delete"]:
        return subprocess.CompletedProcess(command, 0, "", f"{IGNORED_MISSING} {argv[-1]}: {NO_HOME}")
    return subprocess.CompletedProcess(command, 1, "", f"limactl: {NO_HOME}")


@dataclass(frozen=True)
class VmShell:
    """`limactl shell --workdir / <name> ARGV` of one work VM (the `jobs.Shell` protocol)."""

    command: SlotCommand
    slot: int
    lima_name: str

    def argv(self, argv: Sequence[str]) -> list[str]:
        """The full host argv that runs `argv` in the VM (also the long-lived screencast of the platform browser)."""
        return [*self.command.prefix(self.slot), "shell", "--workdir", "/", self.lima_name, *argv]

    async def __call__(
        self,
        argv: Sequence[str],
        *,
        stdin: bytes | Path | None,
        timeout: float,
        limit: int,
        out: Path | BinaryIO | None = None,
    ) -> ShellResult:
        key, asked = (self.slot, self.lima_name), tuple(argv)
        held = _lingering.get(key, [])
        if asked in held or len(held) >= LINGER_LIMIT:  # the guest has not answered yet (module docstring)
            return ShellResult(EXIT_TIMEOUT, b"", False)
        process = await spawner.start(
            self.argv(argv),
            stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        feeder = asyncio.ensure_future(_feed(process, stdin))
        try:
            return await asyncio.wait_for(self._talk(process, feeder, limit, out), timeout)
        except TimeoutError:
            _hand_over(key, asked, process, feeder)
            return ShellResult(EXIT_TIMEOUT, b"", False)
        except BaseException:  # cancelled, or a failure while reading: the process must not stay behind
            _hand_over(key, asked, process, feeder)
            raise

    async def _talk(
        self, process: asyncio.subprocess.Process, feeder: asyncio.Future[None], limit: int, out: Path | BinaryIO | None
    ) -> ShellResult:
        assert process.stdout is not None
        kept = bytearray()
        size, truncated = 0, False
        async with contextlib.AsyncExitStack() as stack:
            sink = None if out is None else await stack.enter_async_context(bulkio.FileSink(out))
            while chunk := await process.stdout.read(CHUNK):
                size += len(chunk)
                if size > limit:
                    truncated = True
                    with contextlib.suppress(ProcessLookupError):
                        process.kill()
                    break
                if sink is not None:
                    await sink.write(chunk)
                else:
                    kept += chunk
        if truncated:
            # the rest is read and dropped up to the end of the output: a transport that buffered more than the
            # stream's limit before the limit was found (a busy loop) has paused reading and would never see the end,
            # and `wait` waits for it (asyncio ends a process only once its pipes are closed)
            while await process.stdout.read(CHUNK):
                pass
        returncode = await process.wait()
        await feeder
        return ShellResult(returncode, bytes(kept), truncated)


async def _feed(process: asyncio.subprocess.Process, stdin: bytes | Path | None) -> None:
    if stdin is None or process.stdin is None:  # no stdin: the process got DEVNULL and has no pipe
        return
    try:
        if isinstance(stdin, Path):
            async with contextlib.aclosing(bulkio.read_chunks(stdin, CHUNK)) as chunks:
                async for chunk in chunks:
                    process.stdin.write(chunk)
                    await process.stdin.drain()
        else:
            process.stdin.write(stdin)
            await process.stdin.drain()
        process.stdin.close()
    except (BrokenPipeError, ConnectionResetError):
        return


def _hand_over(
    key: tuple[int, str], argv: tuple[str, ...], process: asyncio.subprocess.Process, feeder: asyncio.Future[None]
) -> None:
    """End a call without waiting for its process (module docstring): its stdin is closed and the command gets SIGTERM
    now, the rest is `_end`'s, and the call lingers until then."""
    feeder.cancel()
    if process.stdin is not None:
        process.stdin.close()
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            process.terminate()
    _lingering.setdefault(key, []).append(argv)
    task = asyncio.get_running_loop().create_task(_end(process))
    _ends.add(task)
    task.add_done_callback(functools.partial(_ended, key, argv, process))


def _ended(
    key: tuple[int, str], argv: tuple[str, ...], process: asyncio.subprocess.Process, task: asyncio.Task[None]
) -> None:
    """After `_end`, also one cancelled before it ran (the event loop ends): one that did not finish kills the command
    if it still runs and closes the runner's ends of its pipes. Either way the call lingers no more."""
    _ends.discard(task)
    if task.cancelled() or task.exception() is not None:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
        process._transport.close()  # type: ignore[attr-defined]  # asyncio's own: the runner's ends of the pipes
    held = _lingering[key]  # `_hand_over` put the call there before the task was made
    held.remove(argv)
    if not held:
        del _lingering[key]


async def _end(process: asyncio.subprocess.Process) -> None:
    """SIGKILL when SIGTERM did not end the command within `END_GRACE_S`, then stdout up to its end (a descendant may
    hold it as long as it lives) and the exit status (module docstring)."""
    if not await _exited(process, END_GRACE_S):
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        await _exited(process, END_GRACE_S)
    assert process.stdout is not None
    while await process.stdout.read(CHUNK):
        pass
    await process.wait()


async def _exited(process: asyncio.subprocess.Process, within: float) -> bool:
    """Whether the process itself exited within `within` seconds: its exit status, not the end of its pipes, which
    `Process.wait` waits for as well (module docstring)."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + within
    while process.returncode is None:
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(_EXIT_POLL_S)
    return True


DISK_NAMES = ("disk", "diffdisk")
"""The writable disk of an instance directory, first match wins: Lima 2.x keeps one `disk` (raw for `vz`, checked
with Lima 2.3.0), older Lima a `diffdisk` beside the `basedisk` of the image."""


def disk_path(lima_dir: str) -> str:
    """The writable disk of an instance directory (`DISK_NAMES`); `FileNotFoundError` naming `disk` without one."""
    for name in DISK_NAMES:
        path = os.path.join(lima_dir, name)
        if os.path.isfile(path):
            return path
    raise FileNotFoundError(errno.ENOENT, "no disk in the Lima instance directory", os.path.join(lima_dir, "disk"))
