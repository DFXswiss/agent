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


def test_every_vm_has_the_ram_and_disk_of_the_device_class(monkeypatch: pytest.MonkeyPatch) -> None:
    """A workgroup VM and a pool VM (`VmSettings`), and a work, test, browser, login or CI VM and a pool entry
    (`Settings.sizes`) get their cores with the RAM and disk per core of the device's class - here a class with a ratio
    of its own (the 6 GiB and 24 GiB verified for the operator's M5 devices; the catalogue gives M5 the ratio of M6 for
    the time being)."""
    monkeypatch.setattr(vm_size, "CLASSES", {**vm_size.CLASSES, "M5": vm_size.VmClass("M5", 6144, 24, sold=False)})
    m5 = VmSettings(
        cpus=4, memory_mib=24576, disk_gib=96, memory_reserve_mib=None, vm_idle_seconds=600, vm_class=vm_size.M5
    )
    assert (m5.memory_of(2), m5.disk_of(2)) == (12288, 48)
    assert m5.current_size(row(4, 24576))
    assert not m5.current_size(row(4, 8192))  # a VM of the other class is replaced in the pool
    assert has_size(row(4, 8192), 4)  # without a class: M6
    work = Settings(
        slots=1, max_cpus=8, idle_seconds=600, queue_seconds=60, ssh_port_base=1, test_mode=True, vm_class="M5"
    )
    assert work.sizes[4] == (4, 24576, 96)
    choice = resources.choose(None, 2, max_cpus=8, vm_class=vm_size.M5)
    assert choice is not None
    assert (choice.cpus, choice.memory_mib) == (2, 12288)
