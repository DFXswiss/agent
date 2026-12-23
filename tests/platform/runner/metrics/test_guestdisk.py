"""U-RUN-metrics (DISK-SERIES, #1865): the disk of every VM beside its CPU and RAM - the guest's file systems read in
the call the CPU read makes over its control channel (no further process on the host, E-96), the host's figure of a
work VM's disk file an explicit gap where the runner may not look (a slot home, 0700: 2026-12-19, 0 host disk readings
in 29,832 running and 15,136 stopped work VM samples), and the status of each read, never a silent null."""

from __future__ import annotations

import asyncio
import shlex
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.metrics import guestdisk, workvm
from agent_runner.metrics.vm import HostVm
from agent_runner.vm.lima import EXIT_TIMEOUT
from agent_runner.workvm.jobs import Shell, ShellResult
from agent_runner.workvm.manager import LOGIN_SCOPE
from agent_runner.workvm.shell import EXIT_REFUSED

ROOT_AND_TASK = (
    "a1 4096 2621440 1310720 1048576 655360 600000 /\n0f 4096 9175040 8912896 8388608 2293760 2293000 /workspace\n"
)


def test_the_root_and_a_task_volume_of_its_own_are_two_file_systems() -> None:
    found = guestdisk.parse(ROOT_AND_TASK)
    assert found is not None
    assert found.root == guestdisk.FileSystem("a1", 10 * 2**30, 5 * 2**30, 4 * 2**30, 655360, 600000)
    assert found.task == guestdisk.FileSystem("0f", 35 * 2**30, 1 * 2**30, 32 * 2**30, 2293760, 2293000)


def test_a_task_directory_on_the_root_file_system_is_never_counted_twice() -> None:
    """A task directory on the root file system, or a bind mount of it, has the root's file system ID: one figure."""
    same = "a1 4096 100 50 40 10 5 /\na1 4096 100 50 40 10 5 /workspace\n"
    found = guestdisk.parse(same)
    assert found is not None
    assert found.task is None
    absent = guestdisk.parse("a1 4096 100 50 40 10 5 /\n")  # `stat` exits 1 for a missing /workspace
    assert absent is not None
    assert absent.task is None


@pytest.mark.parametrize(
    "text",
    [
        "",
        "a1 4096 100 50 40 10 5 /workspace\n",  # no root
        "a1 4096 100 150 40 10 5 /\n",  # more free than total
        "a1 4096 100 50 60 10 5 /\n",  # more available than free
        "a1 4096 100 50 40 10 15 /\n",  # more free inodes than inodes
        "a1 0 100 50 40 10 5 /\n",  # no block size
        "a1 4096 x 50 40 10 5 /\n",
        "a1 4096 100 50 40 10 /\n",
    ],
)
def test_an_answer_outside_the_form_is_no_figure(text: str) -> None:
    assert guestdisk.parse(text) is None


def run(answer: Any, text: str = ROOT_AND_TASK) -> guestdisk.Reading:
    return guestdisk.answer(answer, text, task_expected=False)


def test_every_read_ends_in_a_status() -> None:
    ok = run(ShellResult(0, b"", False))
    assert (ok.status, ok.disk) == (guestdisk.OK, guestdisk.parse(ROOT_AND_TASK))
    assert run(ShellResult(1, b"", False), "a1 4096 100 50 40 10 5 /\n").status == guestdisk.OK  # no task volume
    assert run(ShellResult(EXIT_TIMEOUT, b"", False), "").status == guestdisk.TIMEOUT
    assert run(TimeoutError(), "").status == guestdisk.TIMEOUT
    assert run(ShellResult(EXIT_REFUSED, b"", False), "").status == guestdisk.NO_CHANNEL  # no call started
    assert run(OSError("gone"), "").status == guestdisk.FAILED
    assert run(ShellResult(2, b"", False)).status == guestdisk.FAILED
    assert run(ShellResult(0, b"", True)).status == guestdisk.FAILED  # cut
    assert run(ShellResult(0, b"", False), "garbage\n").status == guestdisk.FAILED


def test_the_disk_rides_on_the_call_it_precedes() -> None:
    """E-96: the counters are printed in the guest by the call the CPU read makes anyway - one `sh -c` that runs the
    fixed `stat -f` of two paths (no content, no scan; its own errors dropped) and then the other read in its place."""
    argv = guestdisk.probe_argv(("tail", "-n", "+1", "/proc/stat"))
    assert argv == ("sh", "-c", f"{shlex.join(guestdisk.ARGV)} 2>/dev/null; exec tail -n +1 /proc/stat")
    disk, rest = guestdisk.split(ROOT_AND_TASK + "==> /proc/stat <==\ncpu 1\n", "==> ")
    assert (disk, rest) == (ROOT_AND_TASK, "==> /proc/stat <==\ncpu 1\n")
    assert guestdisk.split("==> /proc/stat <==\n", "==> ") == ("", "==> /proc/stat <==\n")  # no counters printed
    assert guestdisk.split(ROOT_AND_TASK, "==> ") == (ROOT_AND_TASK, "")


def test_the_call_runs_in_a_real_shell() -> None:
    """The argv runs as written in a POSIX shell with GNU `stat`: the root's counters come first, a missing task volume
    is no error of the call, and the call answers with the exit status of the read it carries."""
    argv = guestdisk.probe_argv(("sh", "-c", "echo '==> done <=='; exit 1"))
    done = subprocess.run(list(argv), capture_output=True, text=True, check=False, timeout=10)
    disk, rest = guestdisk.split(done.stdout, "==> ")
    assert (done.returncode, rest, done.stderr) == (1, "==> done <==\n", "")
    found = guestdisk.parse(disk)
    assert found is not None
    assert found.root.total_bytes > 0


def test_the_fields_of_a_read_and_of_an_entity_without_a_guest() -> None:
    fields = guestdisk.Reading(guestdisk.OK, guestdisk.parse(ROOT_AND_TASK)).fields()
    assert fields["disk_guest_probe"] == "ok"
    assert (fields["guest_root_avail_bytes"], fields["guest_task_avail_bytes"]) == (4 * 2**30, 32 * 2**30)
    gap = guestdisk.Reading(guestdisk.TIMEOUT).fields()
    assert gap["disk_guest_probe"] == "timeout"
    assert all(value is None for name, value in gap.items() if name != "disk_guest_probe")  # a gap, never zero
    assert set(guestdisk.NONE_FIELDS) == set(gap)
    assert all(value is None for value in guestdisk.NONE_FIELDS.values())


# -- the host's figure of a work VM's disk -----------------------------------------------------------------------------


def test_only_a_work_vm_with_a_task_volume_expects_one() -> None:
    """A login VM (no task) and a VM whose helper has no `crypt` (`TaskVolumes.plain`) run on their root alone by
    design (`WorkVms.open_volume`): their root read is complete; every other work VM expects its task volume."""
    workvms = SimpleNamespace(volumes=SimpleNamespace(plain={"wvm-00000002"}))
    task = SimpleNamespace(scope="task", id="wvm-00000001")
    login = SimpleNamespace(scope=LOGIN_SCOPE, id="wvm-00000003")
    plain = SimpleNamespace(scope="session", id="wvm-00000002")
    assert [workvm.has_task_volume(workvms, row) for row in (task, login, plain)] == [True, False, False]

    async def root_only(_argv: Any, **_kwargs: Any) -> ShellResult:
        return ShellResult(0, b"a1 4096 100 50 40 10 5 /\n", False)

    shell = cast(Shell, root_only)
    _cpu, expected = asyncio.run(workvm.guest_probe(shell))
    _cpu, alone = asyncio.run(workvm.guest_probe(shell, task_expected=False))
    assert (expected.status, alone.status) == (guestdisk.TASK_UNREADABLE, guestdisk.OK)


def test_the_host_figure_of_a_work_vm_and_its_status() -> None:
    """The host's figure is the runner's own read (a slot VM's is the gap `no_permission`: the runner never reads into
    a slot home, E-96 allows no read as the slot account); the guest's figures are read apart and kept. Without host
    values a VM that runs names the failed read, one that does not run `not_running` (contracts/outbox/objects.json)."""
    host = HostVm(1, 2, 0.5, 1, 1, 7 * 2**30, 0, 0)
    assert workvm.host_disk_status(host, True) == "ok"
    refused = HostVm(1, 2, 0.5, 1, 1, None, 0, 0, disk_host_probe=guestdisk.HOST_NO_PERMISSION)
    assert workvm.host_disk_status(refused, True) == "no_permission"
    assert workvm.host_disk_status(None, True) == "failed"
    assert workvm.host_disk_status(None, False) == "not_running"


def test_a_device_without_a_lima_home_reads_the_volume_it_would_lie_on(tmp_path: Path) -> None:
    """#1865: a device without VMs (no `~/.lima` yet, no `$LIMA_HOME`) reads its disk at the nearest existing parent,
    never nothing: an org laptop of 2026-12-19 had no disk in any of its 1,439 samples."""
    from agent_runner.metrics.device import lima_home, volume_path  # noqa: PLC0415

    home = tmp_path / "runner-home"
    home.mkdir()
    assert volume_path(lima_home({"HOME": str(home)})) == str(home)  # ~/.lima missing: its parent
    (home / ".lima").mkdir()
    assert volume_path(lima_home({"HOME": str(home)})) == str(home / ".lima")
    assert volume_path("/no/such/path/at/all") == "/"
    assert volume_path(lima_home({"LIMA_HOME": str(tmp_path / "x" / "y"), "HOME": str(home)})) == str(tmp_path)


def test_the_root_alone_is_no_complete_read_where_a_task_volume_is_expected() -> None:
    """A work VM has a task volume of its own: a read of its root alone (`/workspace` absent, unreadable or on the root)
    is `task_unreadable` with the root's figures kept - never `ok`; a session VM has no task volume to expect."""

    result, root = ShellResult(1, b"", False), "a1 4096 100 50 40 10 5 /\n"
    work = guestdisk.answer(result, root, task_expected=True)
    assert work.status == guestdisk.TASK_UNREADABLE
    assert work.disk is not None
    assert (work.disk.root.used_bytes, work.disk.task) == (50 * 4096, None)
    assert guestdisk.answer(result, root, task_expected=False).status == guestdisk.OK
