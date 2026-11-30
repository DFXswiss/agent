"""An MDM double for the dedicated Macs (ADR-112 section 6a): the platform's `Mdm` interface in memory, with the
behaviour of an MDM with Automated Device Enrollment - `EraseDevice` is queued, acknowledged on the next check-in,
the box enrolls again after the erase (optionally waiting on a Setup Assistant pane), the agent package installs.

`step()` is one check-in of every box: queued commands are acknowledged, an acknowledged erase re-enrolls the box
(`enroll_after_erase`), an acknowledged package install adds the package. Failures are set per verb in `fail`
(raises `MdmError`) or per command in `refuse` (state `error`)."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from agent_runner.mac.mdm import Device, MdmError


@dataclass
class Command:
    serial: str
    kind: str
    state: str = "queued"
    argument: str = ""


@dataclass
class FakeMdm:
    now: Any
    devices_by_serial: dict[str, Device] = field(default_factory=dict)
    commands: dict[str, Command] = field(default_factory=dict)
    cleared: list[str] = field(default_factory=list)
    fail: set[str] = field(default_factory=set)
    refuse: set[str] = field(default_factory=set)
    """Command kinds the device answers with `error`."""
    setup_pane: str | None = None
    """The pane a box waits on after the erase (a click needed) instead of enrolling."""
    enroll_after_erase: bool = True

    def add(self, serial: str, *, ade: bool = True, packages: tuple[str, ...] = ()) -> None:
        self.devices_by_serial[serial] = Device(serial, True, self.now(), self.now(), ade, None, packages)

    def _check(self, verb: str) -> None:
        if verb in self.fail:
            raise MdmError("mdm_failed", verb)

    async def devices(self) -> list[Device]:
        self._check("devices")
        return list(self.devices_by_serial.values())

    async def device(self, serial: str) -> Device | None:
        self._check("device")
        return self.devices_by_serial.get(serial)

    async def clear_activation_lock(self, serial: str) -> None:
        self._check("clear")
        self.cleared.append(serial)

    def _queue(self, serial: str, kind: str, argument: str = "") -> str:
        command_id = f"cmd-{len(self.commands) + 1}"
        self.commands[command_id] = Command(serial, kind, argument=argument)
        return command_id

    async def erase(self, serial: str) -> str:
        self._check("erase")
        return self._queue(serial, "erase")

    async def command(self, serial: str, command_id: str) -> str:
        self._check("command")
        found = self.commands[command_id]
        assert found.serial == serial
        return found.state

    async def install_package(self, serial: str, package: str) -> str:
        self._check("install")
        return self._queue(serial, "install", package)

    def step(self) -> None:
        """One check-in of every box (module docstring)."""
        for command in self.commands.values():
            if command.state != "queued":
                continue
            command.state = "error" if command.kind in self.refuse else "acknowledged"
            if command.state == "error":
                continue
            device = self.devices_by_serial[command.serial]
            if command.kind == "erase":
                if self.setup_pane is not None:
                    device = replace(device, enrolled=False, setup_pane=self.setup_pane, packages=())
                elif self.enroll_after_erase:
                    device = replace(device, enrolled=True, enrolled_at=self.now(), packages=())
                else:
                    device = replace(device, enrolled=False, packages=())
            else:
                device = replace(device, packages=(*device.packages, command.argument))
            self.devices_by_serial[command.serial] = device

    def enrolled_at(self, serial: str) -> datetime | None:
        return self.devices_by_serial[serial].enrolled_at
