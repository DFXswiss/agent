"""The class of the device (`agent_runner.vm.device_class`, owner decision of 2026-12-14): kept from the hub's device
state, read at the start, and every VM sized with it."""

from __future__ import annotations

import asyncio
import io
import threading
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner import vm_size
from agent_runner.selfcheck import check
from agent_runner.vm import device_class
from agent_runner.vm.pool import VmSettings, has_size
from agent_runner.vm.records import VmRow
from agent_runner.workvm import resources
from agent_runner.workvm.manager import Settings


def row(cpus: int, memory_mib: int) -> VmRow:
    at = datetime(2026, 12, 14, tzinfo=UTC)
    return VmRow("vm-0000000a", "arp-0000000a", "g1", None, None, "running", "h", cpus, memory_mib, at, None, None)


def test_the_class_is_kept_in_the_home_and_read_at_the_start(tmp_path: Path) -> None:
    assert device_class.read(tmp_path) == vm_size.M6  # nothing kept yet: the packages as sold before the classes
    device_class.write(tmp_path, vm_size.M5)
    assert device_class.read(tmp_path) == vm_size.M5
    assert (tmp_path / device_class.FILE).stat().st_mode & 0o777 == 0o600
    assert [path.name for path in tmp_path.iterdir()] == [device_class.FILE]  # no temporary file left
    (tmp_path / device_class.FILE).write_text("M4\n", encoding="ascii")
    assert device_class.read(tmp_path) == vm_size.M6  # a damaged file never stops the start
    with pytest.raises(ValueError, match="vm_class"):
        device_class.write(tmp_path, "M4")


def test_the_class_a_device_state_names() -> None:
    assert device_class.named(None) is None  # no device state yet
    assert device_class.named({}) == vm_size.M6  # an older hub names none
    assert device_class.named({"vm_class": "M5"}) == vm_size.M5
    assert device_class.named({"vm_class": "XL"}) is None  # malformed: changes nothing
    # a chip no class names: the hub places no new VM there; the runner keeps its class (never a fallback)
    assert device_class.named({"vm_class": None}) is None


def test_a_new_class_is_kept_and_the_daemon_restarts_with_it(tmp_path: Path) -> None:
    """The hub names another class than the daemon runs with: it is written to the home and the daemon asks for its
    bounded self-restart (reason `vm_class`); while the bound holds it back, the task asks again."""
    asked: list[str] = []
    answers = iter([False, True])
    slept: list[float] = []
    log = io.StringIO()
    context = SimpleNamespace(
        config=SimpleNamespace(vm_class=vm_size.M6, home=tmp_path),
        stopping=threading.Event(),
        log=log,
        host=SimpleNamespace(sleep=None),
    )

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    async def ask(_context: Any, reason: str, _failed: float) -> bool:
        asked.append(reason)
        return next(answers)

    context.host.sleep = sleep
    service = SimpleNamespace(env=SimpleNamespace(desired={"vm_class": "M5"}))
    asyncio.run(device_class.run(context, service_of=lambda _context: service, ask=ask))
    assert device_class.read(tmp_path) == vm_size.M5
    assert asked == [device_class.REASON, device_class.REASON]
    assert slept == [device_class.INTERVAL_S]
    assert log.getvalue().count("runner.vm_class changed from=M6 to=M5") == 1  # written once
    assert device_class.REASON in check.ASKED_REASONS


def test_the_same_class_changes_nothing(tmp_path: Path) -> None:
    rounds: list[float] = []
    context = SimpleNamespace(
        config=SimpleNamespace(vm_class=vm_size.M5, home=tmp_path),
        stopping=threading.Event(),
        log=io.StringIO(),
        host=SimpleNamespace(sleep=None),
    )

    async def sleep(seconds: float) -> None:
        rounds.append(seconds)
        if len(rounds) == 2:
            context.stopping.set()

    async def ask(*_args: Any) -> bool:
        raise AssertionError("no restart for the same class")

    context.host.sleep = sleep
    service = SimpleNamespace(env=SimpleNamespace(desired={"vm_class": "M5"}))
    asyncio.run(device_class.run(context, service_of=lambda _context: service, ask=ask))
    assert not (tmp_path / device_class.FILE).exists()


def test_every_vm_has_the_ram_and_disk_of_the_device_class() -> None:
    """A workgroup VM and a pool VM (`VmSettings`), and a work, test, browser, login or CI VM and a pool entry
    (`Settings.sizes`) get their cores with the RAM and disk of that size in the table of the device's class (ADR-1085
    D15): class M5 has 15 GiB of disk per core as M6 (owner decision of 2026-12-19, #1858: 15, 30, 60, 120, 240 GiB)
    and 16 cores with 48 GiB."""
    m5 = VmSettings(
        cpus=4,
        memory_mib=8192,
        disk_gib=60,
        memory_reserve_mib=None,
        vm_idle_seconds=600,
        pool_size=1,
        vm_class=vm_size.M5,
    )
    assert (m5.memory_of(2), m5.disk_of(2)) == (4096, 30)
    assert (m5.memory_of(16), m5.disk_of(16)) == (49152, 240)
    assert m5.current_size(row(4, 8192))
    assert has_size(row(4, 8192), 4)  # without a class: M6
    assert not has_size(row(16, 32768), 16, vm_size.M5)  # a former 16-core VM of 32 GiB is no M5 size
    work = Settings(
        slots=1, max_cpus=16, idle_seconds=600, queue_seconds=60, ssh_port_base=1, test_mode=True, vm_class="M5"
    )
    assert (work.sizes[4], work.sizes[16]) == ((4, 8192, 60), (16, 49152, 240))
    assert 12 not in work.sizes  # 12 cores only on M6
    choice = resources.choose(None, 16, max_cpus=16, vm_class=vm_size.M5)
    assert choice is not None
    assert (choice.cpus, choice.memory_mib) == (16, 49152)
    with pytest.raises(vm_size.VmSizeInvalid, match=r"cores not offered on class M5: 12 \(offered: 1, 2, 4, 8, 16\)"):
        resources.choose(None, 12, max_cpus=16, vm_class=vm_size.M5)
    with pytest.raises(vm_size.VmSizeInvalid, match=r"cores not offered on class M6: 16 \(offered: 1, 2, 4, 8, 12\)"):
        resources.choose(None, 16, max_cpus=16, vm_class=vm_size.M6)
    # a declaration names the disk of its size, 15 GiB per core on every class (#1858)
    need = resources.parse("cpus=4 disk=60GiB", "ci.sh", 2)
    for vm_class in (vm_size.M5, vm_size.M6):
        assert resources.choose(need, None, max_cpus=8, vm_class=vm_class) is not None
    with pytest.raises(resources.DeclarationError, match="disk 50GiB does not follow from the cores"):
        resources.parse("cpus=4 disk=50GiB", "ci.sh", 2)  # the former M5 disk of 4 cores
