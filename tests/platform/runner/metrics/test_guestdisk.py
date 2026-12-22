"""U-RUN-metrics (DISK-SERIES, #1865): the disk of every VM beside its CPU and RAM - the guest's file systems read over
its control channel, the host's figure of a work VM's disk file read as its slot account (the runner may not traverse a
slot home, 0700, on any device: 2026-12-19, 0 host disk readings in 29,832 running and 15,136 stopped work VM samples),
and the status of each read, never a silent null."""

from __future__ import annotations

import asyncio
import os
import pwd
import subprocess
from pathlib import Path
from typing import Any

import pytest

from agent_runner.metrics import guestdisk, workvm
from agent_runner.metrics.vm import HostVm
from agent_runner.vm.lima import EXIT_TIMEOUT
from agent_runner.workvm import accounts
from agent_runner.workvm.jobs import ShellResult
from agent_runner.workvm.shell import DiskBlocks, SlotCommand, parse_disk_blocks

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


def run(answer: Any) -> guestdisk.Reading:
    async def shell(argv: Any, **kwargs: Any) -> ShellResult:
        assert tuple(argv) == guestdisk.ARGV  # a fixed read of two paths: no content, no scan
        assert kwargs["limit"] == guestdisk.LIMIT
        if isinstance(answer, BaseException):
            raise answer
        return answer  # type: ignore[no-any-return]

    return asyncio.run(guestdisk.read(shell, running=True, timeout=2.0))


def test_every_read_ends_in_a_status() -> None:
    ok = run(ShellResult(0, ROOT_AND_TASK.encode(), False))
    assert (ok.status, ok.disk) == (guestdisk.OK, guestdisk.parse(ROOT_AND_TASK))
    assert run(ShellResult(1, b"a1 4096 100 50 40 10 5 /\n", False)).status == guestdisk.OK  # no task volume
    assert run(ShellResult(EXIT_TIMEOUT, b"", False)).status == guestdisk.TIMEOUT
    assert run(TimeoutError()).status == guestdisk.TIMEOUT
    assert run(OSError("gone")).status == guestdisk.FAILED
    assert run(ShellResult(2, b"", False)).status == guestdisk.FAILED
    assert run(ShellResult(0, ROOT_AND_TASK.encode(), True)).status == guestdisk.FAILED  # cut
    assert run(ShellResult(0, b"garbage\n", False)).status == guestdisk.FAILED
    assert asyncio.run(guestdisk.read(None, running=False, timeout=2.0)).status == guestdisk.NOT_RUNNING
    assert asyncio.run(guestdisk.read(None, running=True, timeout=2.0)).status == guestdisk.NO_CHANNEL


def test_the_fields_of_a_read_and_of_an_entity_without_a_guest() -> None:
    fields = guestdisk.Reading(guestdisk.OK, guestdisk.parse(ROOT_AND_TASK)).fields()
    assert fields["disk_guest_probe"] == "ok"
    assert (fields["guest_root_avail_bytes"], fields["guest_task_avail_bytes"]) == (4 * 2**30, 32 * 2**30)
    gap = guestdisk.Reading(guestdisk.TIMEOUT).fields()
    assert gap["disk_guest_probe"] == "timeout"
    assert all(value is None for name, value in gap.items() if name != "disk_guest_probe")  # a gap, never zero
    assert set(guestdisk.NONE_FIELDS) == set(gap)
    assert all(value is None for value in guestdisk.NONE_FIELDS.values())


# -- the host's figure of a work VM's disk, read as its slot account --------------------------------------------------


def test_the_wrappers_answer_is_read_strictly() -> None:
    assert parse_disk_blocks(0, "2048 16106127360\n") == DiskBlocks(2048 * 512, 16106127360, "ok")
    assert parse_disk_blocks(0, "absent\n") == DiskBlocks(None, None, "absent")
    for returncode, stdout in ((1, ""), (0, "garbage"), (0, "1 2 3"), (0, "-1 2"), (126, "2048 1")):
        assert parse_disk_blocks(returncode, stdout) == DiskBlocks(None, None, "failed")


STAT_STUB = '#!/bin/sh\n[ "$1" = -f ] && [ "$2" = "%b %z" ] && [ "$3" = -- ] || exit 9\necho "2048 16106127360"\n'


@pytest.fixture
def wrapper(tmp_path: Path) -> Any:
    """The generated wrapper, run for real by `sh` as the current account (a slot account of its list), with the home
    root in `tmp_path` and `/usr/bin/stat` replaced by a stub that checks its exact arguments (macOS `stat -f` is a
    format option; on Linux it reads file system status)."""
    account = pwd.getpwuid(os.geteuid()).pw_name  # the slot account the wrapper finds by `id -u`
    stub = tmp_path / "stat"
    stub.write_text(STAT_STUB, encoding="utf-8")
    stub.chmod(0o755)
    script = accounts.wrapper_script({account: os.geteuid()}, home_root=str(tmp_path / "homes"))
    script = script.replace("/usr/bin/stat", str(stub))
    path = tmp_path / "wrapper"
    path.write_text(script, encoding="utf-8")
    home = tmp_path / "homes" / account / "lima"
    home.mkdir(parents=True)

    def call(*argv: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["sh", str(path), *argv], capture_output=True, text=True, check=False, timeout=10)

    return call, home


def test_the_wrapper_reads_the_blocks_of_one_disk_file_and_nothing_else(wrapper: Any) -> None:
    call, home = wrapper
    (home / "wp-t-wvm-1").mkdir()
    (home / "wp-t-wvm-1" / "disk").write_bytes(b"\0")
    done = call(accounts.DISK_VERB, "wp-t-wvm-1")
    assert (done.returncode, done.stdout.strip()) == (0, "2048 16106127360")
    assert call(accounts.DISK_VERB, "wp-t-wvm-absent").stdout.strip() == accounts.DISK_ABSENT
    (home / "wp-t-wvm-2").mkdir()
    assert call(accounts.DISK_VERB, "wp-t-wvm-2").stdout.strip() == accounts.DISK_ABSENT  # no disk file yet


@pytest.mark.parametrize("name", ["../x", "a/b", "-x", "x.", "a..b", "A", ""])
def test_the_wrapper_refuses_a_name_outside_limas_rule(wrapper: Any, name: str) -> None:
    call, _home = wrapper
    done = call(accounts.DISK_VERB, name)
    assert done.returncode == 1
    assert "disk NOT read" in done.stderr


def test_the_wrapper_refuses_links_and_other_files(wrapper: Any, tmp_path: Path) -> None:
    call, home = wrapper
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / "disk").write_bytes(b"\0")
    (home / "wp-t-link").symlink_to(tmp_path / "elsewhere")
    (home / "wp-t-wvm-3").mkdir()
    (home / "wp-t-wvm-3" / "disk").symlink_to(tmp_path / "elsewhere" / "disk")
    (home / "wp-t-wvm-4").mkdir()
    (home / "wp-t-wvm-4" / "disk").mkdir()
    for name, reason in (("wp-t-link", "not_a_directory"), ("wp-t-wvm-3", "not_a_file"), ("wp-t-wvm-4", "not_a_file")):
        done = call(accounts.DISK_VERB, name)
        assert (done.returncode, done.stdout) == (1, "")
        assert reason in done.stderr
    assert call(accounts.DISK_VERB).returncode == 1  # usage
    assert call(accounts.DISK_VERB, "a", "b").returncode == 1


def test_the_slot_command_asks_the_wrapper_as_the_slot_account(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def run(command: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, "8 4096\n", "")

    from agent_runner import spawner  # noqa: PLC0415 - the module the slot command starts through

    monkeypatch.setattr(spawner, "run", run)
    command = SlotCommand(("wp-wvm00", "wp-wvm01"), has_home=lambda path: path.endswith("wp-wvm01"))
    assert command.disk_blocks(1, "wp-t-wvm-1", 5.0) == DiskBlocks(4096, 4096, "ok")
    assert calls == [["sudo", "-n", "-u", "wp-wvm01", command.wrapper, accounts.DISK_VERB, "wp-t-wvm-1"]]
    assert command.disk_blocks(0, "wp-t-wvm-0", 5.0) == DiskBlocks(None, None, "no_home")  # no home: no call
    assert len(calls) == 1

    def timing_out(command: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(command, 5.0)

    monkeypatch.setattr(spawner, "run", timing_out)
    assert command.disk_blocks(1, "wp-t-wvm-1", 5.0).status == "failed"
    with pytest.raises(ValueError, match="self mode"):
        SlotCommand(()).disk_blocks(0, "x", 1.0)


def test_the_host_figure_of_a_running_or_stopped_work_vm_and_its_status() -> None:
    """The slot's read gives the host figure of every work VM, a stopped one too; without it (self mode) the runner's
    own read of a running VM; the guest's figures are read apart and kept when the host read fails."""
    host = HostVm(1, 2, 0.5, 1, 1, 7 * 2**30, 0, 0)
    read = DiskBlocks(3 * 2**30, 15 * 2**30, "ok")
    assert (workvm.host_disk(read, None), workvm.host_disk_status(read, None)) == (3 * 2**30, "ok")
    failed = DiskBlocks(None, None, "failed")
    assert (workvm.host_disk(failed, host), workvm.host_disk_status(failed, host)) == (None, "failed")
    assert workvm.host_disk_status(DiskBlocks(None, None, "absent"), None) == "failed"
    assert (workvm.host_disk(None, host), workvm.host_disk_status(None, host)) == (7 * 2**30, "ok")
    assert (workvm.host_disk(None, None), workvm.host_disk_status(None, None)) == (None, "not_running")


def test_the_disk_of_every_work_vm_goes_through_its_shells_slot_command(monkeypatch: pytest.MonkeyPatch) -> None:
    """The host read takes the VM's own shell's slot command, so it goes exactly where the shell goes - running or
    stopped VM alike; in self mode, or for a shell of another kind, the runner's own host values decide (None)."""
    from agent_runner import spawner  # noqa: PLC0415 - the module the slot command starts through
    from agent_runner.workvm.shell import VmShell  # noqa: PLC0415

    seen: list[list[str]] = []

    def run(command: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.append(command)
        return subprocess.CompletedProcess(command, 0, "16 1024\n", "")

    monkeypatch.setattr(spawner, "run", run)
    slots = SlotCommand(("wp-wvm00", "wp-wvm01"), has_home=lambda _path: True)
    found = asyncio.run(workvm.slot_disk(VmShell(slots, 1, "wp-t-wvm-9")))
    assert found == DiskBlocks(16 * 512, 1024, "ok")
    assert seen[-1][-2:] == [accounts.DISK_VERB, "wp-t-wvm-9"]
    assert asyncio.run(workvm.slot_disk(VmShell(SlotCommand(()), 0, "x"))) is None
    assert asyncio.run(workvm.slot_disk(object())) is None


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

    async def shell(_argv: Any, **_kwargs: Any) -> ShellResult:
        return ShellResult(1, b"a1 4096 100 50 40 10 5 /\n", False)

    work = asyncio.run(guestdisk.read(shell, running=True, timeout=2.0, task_expected=True))
    assert work.status == guestdisk.TASK_UNREADABLE
    assert work.disk is not None
    assert (work.disk.root.used_bytes, work.disk.task) == (50 * 4096, None)
    assert asyncio.run(guestdisk.read(shell, running=True, timeout=2.0)).status == guestdisk.OK
