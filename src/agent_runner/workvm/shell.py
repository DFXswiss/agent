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
round stalled in it, and the test runs' reconciliation hung before `wait_clear` for hours). So a call never waits for
its process after its end: at its time limit it answers `EXIT_TIMEOUT` at once and hands the process to `spawner.end`
(SIGTERM, which `sudo` relays to the slot's `limactl`; SIGKILL after a grace; drain and reap in a task of its own); a
call that is cancelled or fails while reading re-raises at once after `spawner.abandon` (SIGTERM and its pipes closed
now, SIGKILL after the grace by a timer, no task: the event loop may be ending). Only the started process itself is
signalled: a descendant of a slot account is not the runner's to signal, and the shared SSH multiplexer of an
instance (`ssh -o ControlMaster`, a daemon of its own session) is never touched.

While `spawner.end` waits for the end of the stdout of a call that timed out, the call lingers (`lingering`): the
descendant that holds it is a process of the device, and the runner holds a pipe and a task for it. `LINGER_LIMIT`
bounds them per VM (inventory item WV-48, a bound of the device's own processes and descriptors like `MAX_PER_VM` of
WV-47, ADR-820 section 3): a call to a VM with that many lingering calls starts no process, answers `EXIT_REFUSED`
(never a time-out) and is logged (`runner.workvm shell_refused slot=<n> vm=<name> lingering=<n>`). Every caller reads
the code as no answer from the VM, as it reads a time-out: the job helper's answers as `workvm_answer_invalid`, the
health pass as a silent VM (its alarm), the browser as `timeout` without a probe (or as a lost VM once that alarm is
raised); a refusal code of its own at the hub is not there yet (WV-48). So a guest that
answers nothing costs the device at most `LINGER_LIMIT` processes however often a sampler or a reconciliation asks -
the probes of the monitoring every round, `workvm-job list` of the test runs' reconciliation - instead of a new
orphan per round. A cancelled call never lingers. A lingering call ends with its descendant: when the guest answers or
goes (its instance stopped or deleted, the forwarded SSH port closed), and at the latest with its event loop: the
registry is kept per loop, so what a loop left behind never refuses a call of another one.

A start the device-wide process bound of `agent_runner.spawner` refuses (`SpawnRefused`, logged there) starts nothing
either: `VmShell` answers it `EXIT_REFUSED` like the linger bound, a `limactl` call of `sync_runner` a failed call with
`EXIT_REFUSED`, and `allocated` an unknown answer.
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
import weakref
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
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
from agent_runner.workvm.accounts import (
    ALLOCATED_VERB,
    DISK_ABSENT,
    DISK_VERB,
    HOME_ROOT,
    PARTIAL_ABSENT,
    PARTIAL_REMOVED,
    PARTIAL_VERB,
)
from agent_runner.workvm.jobs import ShellResult

ALLOCATED_TIMEOUT = 10.0
"""The longest `SlotCommand.allocated` waits for the wrapper (a few `du` of instance directories)."""
WRAPPER = "/usr/local/libexec/agent-runner-workvm-limactl"
_REFUSED = re.compile(r"partial clone NOT removed: ([a-z_]+)")
"""The closed reason of a refusal of the wrapper's removal (`accounts.wrapper_script`)."""
CHUNK = 65536
LINGER_LIMIT = 4
"""Lingering calls of one VM from which on every new call to it answers `EXIT_REFUSED` without starting a process
(module docstring, WV-48): the bound of the device's own processes and pipes that a guest answering nothing costs."""
EXIT_REFUSED = 125
"""The exit status of a call the linger bound or the device's process bound (`spawner.RUNNING`, VM-58) refused: no
process was started (module docstring)."""
Held = dict[tuple[int, str], list[tuple[str, ...]]]
_lingering: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Held] = weakref.WeakKeyDictionary()
"""Per event loop, the argv of the lingering calls per (slot, Lima name), one entry per call (module docstring)."""


def _held() -> Held:
    return _lingering.setdefault(asyncio.get_running_loop(), {})


def lingering(slot: int, lima_name: str) -> tuple[tuple[str, ...], ...]:
    """The argv of the calls to the VM that still wait for the end of their output, in the running event loop (module
    docstring)."""
    return tuple(_held().get((slot, lima_name), ()))


DISK_OK, DISK_ABSENT_STATUS, DISK_NO_HOME, DISK_FAILED = "ok", "absent", "no_home", "failed"
BLOCK = 512


@dataclass(frozen=True)
class DiskBlocks:
    """One read of a work VM's disk file through the slot's wrapper (`SlotCommand.disk_blocks`)."""

    allocated_bytes: int | None
    size_bytes: int | None
    status: str


def parse_disk_blocks(returncode: int, stdout: str) -> DiskBlocks:
    """The wrapper's answer to `DISK_VERB`: `<blocks> <bytes>` (allocated 512-byte blocks and size) or `absent`."""
    text = stdout.strip()
    if returncode == 0 and text == DISK_ABSENT:
        return DiskBlocks(None, None, DISK_ABSENT_STATUS)
    parts = text.split(" ")
    if returncode != 0 or len(parts) != 2 or not all(part.isdigit() for part in parts):
        return DiskBlocks(None, None, DISK_FAILED)
    return DiskBlocks(int(parts[0]) * BLOCK, int(parts[1]), DISK_OK)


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
            except spawner.SpawnRefused as refused:  # nothing started (the device's process bound): a failed call
                return subprocess.CompletedProcess(command, EXIT_REFUSED, "", f"limactl: {refused}")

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

    def allocated(self, slot: int, names: Sequence[str], timeout: float = ALLOCATED_TIMEOUT) -> dict[str, int | None]:
        """The allocated bytes of the instance directories `names` in the slot's Lima home, by name (#1855), through
        the wrapper's read-only verb as the slot account (`accounts.ALLOCATED_VERB`; the runner account may not read
        the 0700 home). None for a name it does not report, and for every name in self mode (the runner measures its
        own home itself), for a slot without its home, an older wrapper, a failure or a timeout: unknown, never 0."""
        found: dict[str, int | None] = dict.fromkeys(names)
        if not self.accounts or not names or not self.has_home(f"{self.home_root}/{self.accounts[slot]}"):
            return found
        command = [*self.prefix(slot), ALLOCATED_VERB, *names]
        try:
            done: subprocess.CompletedProcess[str] = spawner.run(
                command, capture_output=True, text=True, timeout=timeout, check=False
            )
        except (FileNotFoundError, subprocess.TimeoutExpired, spawner.SpawnRefused):
            return found
        if done.returncode != 0:
            return found
        for line in done.stdout.splitlines():
            words = line.split()
            if len(words) == 2 and words[0] in found and words[1].isdigit():
                found[words[0]] = int(words[1]) * 1024
        return found

    def disk_blocks(self, slot: int, name: str, timeout: float) -> DiskBlocks:
        """The allocated bytes and the size of the work VM `name`'s disk file in the slot's Lima home, read as the slot
        account through the wrapper (`accounts.DISK_VERB`, #1865): the runner never reads into a slot home itself.
        `ok` with both figures, `absent` when the instance or its disk is not there, `no_home` without the slot's
        home, `failed` for a refusal, a timeout or an answer outside the form (an older wrapper, a symbolic link).
        `ValueError` in self mode, which has no slot accounts: the runner's own stat reads it there
        (`metrics.vm.host_values`), and `metrics.workvm.slot_disk` never calls this."""
        if not self.accounts:
            raise ValueError("self mode reads the disk itself")
        if not self.has_home(f"{self.home_root}/{self.accounts[slot]}"):
            return DiskBlocks(None, None, DISK_NO_HOME)
        command = [*self.prefix(slot), DISK_VERB, name]
        try:
            done: subprocess.CompletedProcess[str] = spawner.run(
                command, capture_output=True, text=True, timeout=timeout, check=False
            )
        except (subprocess.TimeoutExpired, OSError):
            return DiskBlocks(None, None, DISK_FAILED)
        return parse_disk_blocks(done.returncode, done.stdout)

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
    log: Callable[[str], None] | None = field(default=None, compare=False)
    """The runner's log, for the line of a call the linger bound refuses (module docstring); not part of what the
    shell is."""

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
        if (count := len(_held().get(key, []))) >= LINGER_LIMIT:  # the device's own processes (module docstring)
            if self.log is not None:
                self.log(f"runner.workvm shell_refused slot={self.slot} vm={self.lima_name} lingering={count}")
            return ShellResult(EXIT_REFUSED, b"", False)
        try:
            process = await spawner.start(
                self.argv(argv),
                stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except spawner.SpawnRefused:  # nothing started (the device's process bound, logged by the spawner)
            return ShellResult(EXIT_REFUSED, b"", False)
        feeder = asyncio.ensure_future(_feed(process, stdin))
        try:
            return await asyncio.wait_for(self._talk(process, feeder, limit, out), timeout)
        except TimeoutError:
            _hand_over(key, asked, process, feeder)
            return ShellResult(EXIT_TIMEOUT, b"", False)
        except BaseException:  # cancelled, or a failure while reading: the process must not stay behind
            feeder.cancel()
            spawner.abandon(process)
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
    """End a call that timed out without waiting for its process (module docstring): `spawner.end` ends it, and the
    call lingers until then."""
    feeder.cancel()
    held = _held()
    held.setdefault(key, []).append(argv)
    spawner.end(process, functools.partial(_unlinger, held, key, argv))


def _unlinger(held: Held, key: tuple[int, str], argv: tuple[str, ...]) -> None:
    calls = held[key]  # `_hand_over` put the call there before its end began
    calls.remove(argv)
    if not calls:
        del held[key]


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
