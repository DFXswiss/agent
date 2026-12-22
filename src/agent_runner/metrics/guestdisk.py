"""The disk inside a VM's guest, read beside its CPU and RAM (owner order of 2026-12-19, #1865; 08-monitoring.md
section 1; contracts/changes/DISK-SERIES.md).

2026-12-19: no work VM sample since 2 December carried a disk figure. The runner read a work VM's disk only from the
host (`metrics.vm._allocated`, the allocated blocks of its disk file), and a work VM's instance lies in its slot
account's home of mode 0700, so the read always failed and the sample said nothing, not even why. The isolation stays:
the runner never reads into a slot's home, and the host's figure of such a VM stays the explicit gap `no_permission`
(`metrics.vm._allocated`) until the launcher of ADR-2020 reads it with `fstatat`. The guest is asked instead, in the
call the CPU read already makes over the VM's control channel (`metrics.workvm.guest_probe`, `probe_argv`): one
`stat -f` of the root file system and of the task volume (`TASK_PATH`) before that read, bounded by the guest probe's
limit - it reads the file systems' own counters, never a file's content and never a directory tree, and the runner
starts no further process on macOS for it (E-96).

The two file systems are one figure each: the task volume only when it is a file system of its own (its file system ID
differs from the root's); a task directory on the root file system, or a bind mount of it, is never counted a second
time. On the host `/var/lib/workvm-task` preallocates the task volume (13-work-vm.md): that file is the guest's task
volume seen from outside, so the host's figures and the guest's are reported apart and never added.

Each read ends in a status (`OK`, `TASK_UNREADABLE`, `NOT_RUNNING`, `TIMEOUT`, `FAILED`, `NO_CHANNEL`): a sample whose
guest gave no figure, or not every figure, says why; it is never a silent null and never a zero.
"""

from __future__ import annotations

import shlex
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from agent_runner.vm.lima import EXIT_TIMEOUT
from agent_runner.workvm.shell import EXIT_REFUSED

ROOT_PATH = "/"
TASK_PATH = "/workspace"
"""The task volume inside a work VM (13-work-vm.md: the session's working directory)."""
FORMAT = "%i %S %b %f %a %c %d %n"
"""`stat -f` (GNU coreutils): file system ID, fundamental block size, total, free and available blocks, total and free
inodes, then the path (last: it may hold spaces)."""
ARGV = ("stat", "-f", "-c", FORMAT, ROOT_PATH, TASK_PATH)
LIMIT = 4096
"""Bytes of output the counters add to the call that carries them (two short lines)."""
OK, NOT_RUNNING, TIMEOUT, FAILED, NO_CHANNEL = "ok", "not_running", "timeout", "failed", "no_channel"
TASK_UNREADABLE = "task_unreadable"
"""The root was read, the task volume a work VM must have was not (absent, unreadable, or no file system of its own):
the root's figures are kept, the task volume's are a gap with this reason - never a complete read."""
STATUSES = (OK, TASK_UNREADABLE, NOT_RUNNING, TIMEOUT, FAILED, NO_CHANNEL)
"""The statuses of a guest read (`hub.metric_sample.disk_guest_probe`)."""
HOST_OK, HOST_NO_PERMISSION, HOST_NOT_RUNNING, HOST_FAILED = "ok", "no_permission", "not_running", "failed"
"""The statuses of the host's read of a VM's backing disk (`hub.metric_sample.disk_host_probe`)."""


@dataclass(frozen=True)
class FileSystem:
    """One file system inside the guest, in bytes."""

    fs_id: str
    total_bytes: int
    used_bytes: int
    """Total less free blocks: what is written, the root's reserved blocks included."""
    avail_bytes: int | None
    """What a process without root's reserve can still write (`f_bavail`): what the workload really has; None where
    the source does not report it (a workgroup VM's guest before its own report carries it)."""
    inodes_total: int | None
    inodes_free: int | None


@dataclass(frozen=True)
class GuestDisk:
    """The guest's root file system and its task volume (None: no own file system, or it is absent)."""

    root: FileSystem
    task: FileSystem | None


@dataclass(frozen=True)
class Reading:
    """A guest read: its status and, with `OK`, the figures."""

    status: str
    disk: GuestDisk | None = None

    def fields(self) -> dict[str, Any]:
        """The sample fields of the read (contracts/outbox/objects.json `metric_sample`)."""
        disk = self.disk
        root = None if disk is None else disk.root
        task = None if disk is None else disk.task
        return {
            "disk_guest_probe": self.status,
            "guest_root_total_bytes": None if root is None else root.total_bytes,
            "guest_root_used_bytes": None if root is None else root.used_bytes,
            "guest_root_avail_bytes": None if root is None else root.avail_bytes,
            "guest_root_inodes_free": None if root is None else root.inodes_free,
            "guest_task_total_bytes": None if task is None else task.total_bytes,
            "guest_task_used_bytes": None if task is None else task.used_bytes,
            "guest_task_avail_bytes": None if task is None else task.avail_bytes,
            "guest_task_inodes_free": None if task is None else task.inodes_free,
        }


NOT_RUNNING_READING = Reading(NOT_RUNNING)
"""The read of a VM that does not run (a frozen value, shared as a default)."""
NONE_FIELDS = Reading(NOT_RUNNING).fields()
"""The guest fields of a sample of an entity that has no guest to ask (a device, a session): every one null and no
status (`disk_guest_probe` null as well)."""
NONE_FIELDS["disk_guest_probe"] = None


def _line(text: str) -> tuple[str, FileSystem] | None:
    parts = text.split(" ", 7)
    if len(parts) != 8 or not all(part.isdigit() for part in parts[1:7]):
        return None
    fs_id, size, total, free, avail, inodes, inodes_free = parts[0], *(int(part) for part in parts[1:7])
    if size <= 0 or free > total or avail > free or inodes_free > inodes:
        return None
    return parts[7], FileSystem(fs_id, total * size, (total - free) * size, avail * size, inodes, inodes_free)


def parse(stdout: str) -> GuestDisk | None:
    """The output of `ARGV` (module docstring): None without a readable root line. The task volume only when its line
    is there and its file system is not the root's."""
    found = dict(item for item in (_line(line) for line in stdout.splitlines()) if item is not None)
    root = found.get(ROOT_PATH)
    if root is None:
        return None
    task = found.get(TASK_PATH)
    return GuestDisk(root, None if task is None or task.fs_id == root.fs_id else task)


def probe_argv(then: Sequence[str]) -> tuple[str, ...]:
    """The argv of one guest call that prints the file systems' counters (`ARGV`, its own errors dropped: a missing task
    volume is told by its absent line) and then runs `then` in the shell's place (`exec`, so the call answers with
    `then`'s exit status): the disk rides on a read the runner makes anyway, and no further process is started on the
    host (E-96, ADR-2020)."""
    return ("sh", "-c", f"{shlex.join(ARGV)} 2>/dev/null; exec {shlex.join(then)}")


def split(stdout: str, marker: str) -> tuple[str, str]:
    """The output of `probe_argv`: the counters' lines (before the first line that starts with `marker`, the first
    output of `then`) and the rest."""
    lines = stdout.splitlines(keepends=True)
    first = next((index for index, line in enumerate(lines) if line.startswith(marker)), len(lines))
    return "".join(lines[:first]), "".join(lines[first:])


def answer(result: Any, text: str, *, task_expected: bool) -> Reading:
    """The read of the guest's disk from the answer of the call that carried it (`probe_argv`): `TIMEOUT` when the guest
    did not answer in time (a `TimeoutError` as `result`, or the shell's own timeout status), `NO_CHANNEL` when the
    shell started no call (`EXIT_REFUSED`: too many calls of the VM still linger), `FAILED` for any other failure or
    an answer outside the form, else the figures of `text` (`split`). Where the task volume is expected
    (`task_expected`, a work VM: 13-work-vm.md) the root alone is `TASK_UNREADABLE`, never `OK`."""
    if isinstance(result, TimeoutError) or getattr(result, "returncode", None) == EXIT_TIMEOUT:
        return Reading(TIMEOUT)
    if getattr(result, "returncode", None) == EXIT_REFUSED:  # the shell started no call: no channel to the guest
        return Reading(NO_CHANNEL)
    if isinstance(result, BaseException) or result.returncode not in (0, 1) or result.truncated:
        return Reading(FAILED)
    disk = parse(text)
    if disk is None:
        return Reading(FAILED)
    return Reading(TASK_UNREADABLE if task_expected and disk.task is None else OK, disk)
