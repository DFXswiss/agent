"""The platform's MDM interface for dedicated Macs (ADR-325 sections 6 and 6a; 17-dedicated-mac.md section 6).

The runner never depends on one MDM product. `Mdm` is the interface of what the platform needs from any MDM:

| Method | MDM side |
|---|---|
| `devices()` | the MDM's device list: serial, enrolled, last check-in, ADE assignment |
| `device(serial)` | one device's status (None: unknown to the MDM) |
| `clear_activation_lock(serial)` | clear Activation Lock with the MDM's bypass code, so the erased box reactivates |
| `erase(serial)` | `EraseDevice` - on Apple silicon Erase All Content and Settings (needs the bootstrap token) |
| `command(serial, command_id)` | the state of a command: `queued`, `acknowledged`, `error`, `not_now` |
| `install_package(serial, package)` | install the agent package (`InstallEnterpriseApplication`, signed `.pkg`) |

What makes the set-up after an erase need no click is configuration at the MDM and in Apple Business Manager, not a
command: the Automated Device Enrollment profile of the stock (`EnrollmentSettings`: `await_device_configuration`,
the skipped Setup Assistant panes, the administrator account the MDM creates with `AccountConfiguration`, then
`DeviceConfigured`). `device()` reports how far the box got (`setup_pane`: the pane it waits on when a click is
needed). Whether macOS runs through without any click is measured in the live test of the first box.

`CommandMdm` is the adapter that ships: it calls the operator's MDM connector (`MAC_MDM_COMMAND`, a small program per
product - Jamf, Mosyle, Kandji, NanoMDM - that talks to that MDM's API) with `<verb> [args]` and reads one JSON line.
Every answer is untrusted and checked against a closed shape (`MdmError` otherwise). Product adapters in Python may
replace it later without touching `MdmEraser`.

`MdmEraser` is the erase of a box over any `Mdm` (the `erase.Eraser` of method `mdm`): `start` clears Activation Lock
and sends `EraseDevice`; `status` follows the command (`acknowledged`), waits until the box enrolled again after the
erase, has the agent package installed and checked in - `done` - or reports `setup` with the pane that needs a person
(the platform then offers the owner the box's screen) and `failed` with the reason (an error of the command, a box the
MDM does not know, no enrollment within `ENROLL_TIMEOUT`). The state of a running erase is kept in the runner store
(`runner.mac_erase.mdm_command`, `mdm_sent_at`), so a restart of the runner continues it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from agent_runner.errors import RunnerError
from agent_runner.mac import records
from agent_runner.mac.box import Run, run_command
from agent_runner.mac.erase import DETAIL_LIMIT, Status
from agent_runner.mac.records import Box

COMMAND_STATES = frozenset({"queued", "acknowledged", "error", "not_now"})
SERIAL_RE = re.compile(r"^[A-Z0-9]{8,14}$")
COMMAND_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
PANE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,63}$")
ANSWER_TIMEOUT = 120.0
ENROLL_TIMEOUT = timedelta(hours=2)
MAX_DEVICES = 10_000
AGENT_PACKAGE = "agent-mac-bootstrap"


class MdmError(RunnerError):
    """An MDM that did not answer as expected (`mdm_*`)."""


@dataclass(frozen=True)
class EnrollmentSettings:
    """What the ADE profile of the stock must say so a box sets itself up after an erase (ADR-325 section 6a)."""

    await_device_configuration: bool = True
    skip_panes: tuple[str, ...] = (
        "Accessibility",
        "Appearance",
        "AppleID",
        "Biometric",
        "Diagnostics",
        "FileVault",
        "iCloudDiagnostics",
        "iCloudStorage",
        "Location",
        "Privacy",
        "Restore",
        "ScreenTime",
        "Siri",
        "TermsOfAddress",
        "TOS",
        "UnlockWithWatch",
        "Wallpaper",
    )
    admin_account: str = "agentctl"
    admin_hidden: bool = True
    package: str = AGENT_PACKAGE

    def profile(self) -> dict[str, Any]:
        """The ADE profile fields (Apple's `skip_setup_items`, `await_device_configuration`, account settings)."""
        return {
            "await_device_configuration": self.await_device_configuration,
            "skip_setup_items": list(self.skip_panes),
            "is_mdm_removable": False,
            "is_supervised": True,
            "account": {"short_name": self.admin_account, "hidden": self.admin_hidden, "admin": True},
            "package": self.package,
        }


@dataclass(frozen=True)
class Device:
    """One device as the MDM reports it."""

    serial: str
    enrolled: bool
    enrolled_at: datetime | None
    last_seen: datetime | None
    ade_assigned: bool
    setup_pane: str | None = None
    """The Setup Assistant pane the device waits on (a click is needed), else None."""
    packages: tuple[str, ...] = field(default_factory=tuple)
    """Installed packages the MDM knows of (the agent package among them once installed)."""


class Mdm(Protocol):
    async def devices(self) -> list[Device]: ...

    async def device(self, serial: str) -> Device | None: ...

    async def clear_activation_lock(self, serial: str) -> None: ...

    async def erase(self, serial: str) -> str: ...

    async def command(self, serial: str, command_id: str) -> str: ...

    async def install_package(self, serial: str, package: str) -> str: ...


def _time(value: object) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise MdmError("mdm_answer_invalid")
    try:
        found = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise MdmError("mdm_answer_invalid") from None
    if found.tzinfo is None:
        raise MdmError("mdm_answer_invalid")
    return found


def parse_device(value: object) -> Device:
    """A device of the connector's answer, checked against its closed shape."""
    fields = {"serial", "enrolled", "enrolled_at", "last_seen", "ade_assigned", "setup_pane", "packages"}
    if not isinstance(value, Mapping) or set(value) != fields:
        raise MdmError("mdm_answer_invalid")
    serial, pane, packages = value["serial"], value["setup_pane"], value["packages"]
    if not isinstance(serial, str) or SERIAL_RE.fullmatch(serial) is None:
        raise MdmError("mdm_answer_invalid")
    if not isinstance(value["enrolled"], bool) or not isinstance(value["ade_assigned"], bool):
        raise MdmError("mdm_answer_invalid")
    if pane is not None and (not isinstance(pane, str) or PANE_RE.fullmatch(pane) is None):
        raise MdmError("mdm_answer_invalid")
    if not isinstance(packages, list) or len(packages) > 256:
        raise MdmError("mdm_answer_invalid")
    if not all(isinstance(name, str) and 0 < len(name) <= 128 for name in packages):
        raise MdmError("mdm_answer_invalid")
    return Device(
        serial=serial,
        enrolled=value["enrolled"],
        enrolled_at=_time(value["enrolled_at"]),
        last_seen=_time(value["last_seen"]),
        ade_assigned=value["ade_assigned"],
        setup_pane=pane,
        packages=tuple(packages),
    )


def _command_id(value: object) -> str:
    if not isinstance(value, str) or COMMAND_ID_RE.fullmatch(value) is None:
        raise MdmError("mdm_answer_invalid")
    return value


class CommandMdm:
    """`Mdm` over the operator's connector program (module docstring): `<command> <verb> [serial] [arg]` prints one
    JSON object; a non-zero exit is `mdm_failed`. Verbs and answers:

    - `devices` -> `{"devices": [device, ...]}`; `device SERIAL` -> `{"device": device | null}`;
    - `clear-activation-lock SERIAL` -> `{"ok": true}`;
    - `erase SERIAL` -> `{"command_id": ID}`; `install SERIAL PACKAGE` -> `{"command_id": ID}`;
    - `command SERIAL ID` -> `{"state": "queued"|"acknowledged"|"error"|"not_now"}`.
    """

    def __init__(self, connector: Path | None, run: Run = run_command) -> None:
        self.connector = connector
        self.run = run

    async def _call(self, *args: str) -> dict[str, Any]:
        if self.connector is None:
            raise MdmError("mdm_not_configured")
        code, out = await self.run([str(self.connector), *args], ANSWER_TIMEOUT)
        if code != 0:
            raise MdmError("mdm_failed", f"{args[0]}:exit_{code}")
        lines = [line for line in out.splitlines() if line.strip()]
        try:
            found = json.loads(lines[-1]) if lines else None
        except ValueError:
            found = None
        if not isinstance(found, dict):
            raise MdmError("mdm_answer_invalid")
        return found

    @staticmethod
    def _serial(serial: str) -> str:
        if SERIAL_RE.fullmatch(serial) is None:
            raise ValueError("serial")
        return serial

    async def devices(self) -> list[Device]:
        found = await self._call("devices")
        listed = found.get("devices")
        if set(found) != {"devices"} or not isinstance(listed, list) or len(listed) > MAX_DEVICES:
            raise MdmError("mdm_answer_invalid")
        return [parse_device(item) for item in listed]

    async def device(self, serial: str) -> Device | None:
        found = await self._call("device", self._serial(serial))
        if set(found) != {"device"}:
            raise MdmError("mdm_answer_invalid")
        return None if found["device"] is None else parse_device(found["device"])

    async def clear_activation_lock(self, serial: str) -> None:
        if await self._call("clear-activation-lock", self._serial(serial)) != {"ok": True}:
            raise MdmError("mdm_answer_invalid")

    async def erase(self, serial: str) -> str:
        found = await self._call("erase", self._serial(serial))
        if set(found) != {"command_id"}:
            raise MdmError("mdm_answer_invalid")
        return _command_id(found["command_id"])

    async def command(self, serial: str, command_id: str) -> str:
        found = await self._call("command", self._serial(serial), _command_id(command_id))
        if set(found) != {"state"} or found["state"] not in COMMAND_STATES:
            raise MdmError("mdm_answer_invalid")
        return str(found["state"])

    async def install_package(self, serial: str, package: str) -> str:
        found = await self._call("install", self._serial(serial), package)
        if set(found) != {"command_id"}:
            raise MdmError("mdm_answer_invalid")
        return _command_id(found["command_id"])


@dataclass
class Erasing:
    """A running MDM erase of one box (kept in the runner store, `records.erase_state`)."""

    command_id: str
    sent_at: datetime
    package_command: str | None = None


class EraseState(Protocol):
    async def load(self, box: Box) -> Erasing | None: ...

    async def save(self, box: Box, erasing: Erasing) -> None: ...


class StoreState:
    """`EraseState` in the runner store: the columns of the box's open `runner.mac_erase` row."""

    def __init__(self, db: Any) -> None:
        self.db = db

    async def load(self, box: Box) -> Erasing | None:
        row = await records.open_erase(self.db, box.id)
        if row is None or row["mdm_command"] is None:
            return None
        return Erasing(str(row["mdm_command"]), row["mdm_sent_at"], row["package_command"])

    async def save(self, box: Box, erasing: Erasing) -> None:
        await records.set_erase_mdm(
            self.db,
            box.id,
            command=erasing.command_id,
            sent_at=erasing.sent_at,
            package_command=erasing.package_command,
        )


def _short(text: str) -> str:
    return text[:DETAIL_LIMIT]


class MdmEraser:
    """The erase of method `mdm` over any `Mdm` (module docstring)."""

    def __init__(
        self,
        mdm: Mdm,
        state: EraseState,
        now: Any,
        settings: EnrollmentSettings | None = None,
    ) -> None:
        self.mdm = mdm
        self.state = state
        self.now = now
        self.settings = settings or EnrollmentSettings()

    async def start(self, box: Box) -> Status:
        try:
            device = await self.mdm.device(box.serial)
            if device is None:
                return Status("failed", "the MDM does not know the box")
            if not device.ade_assigned:
                return Status("failed", "the box is not assigned to the MDM in Apple Business Manager")
            await self.mdm.clear_activation_lock(box.serial)
            command_id = await self.mdm.erase(box.serial)
        except MdmError as error:
            return Status("failed", _short(f"MDM: {error}"))
        await self.state.save(box, Erasing(command_id, self.now()))
        return Status("running", "EraseDevice sent")

    async def status(self, box: Box) -> Status:
        erasing = await self.state.load(box)
        if erasing is None:
            return Status("failed", "no MDM erase is known for the box")
        try:
            return await self._follow(box, erasing)
        except MdmError as error:
            return Status("failed", _short(f"MDM: {error}"))

    async def _follow(self, box: Box, erasing: Erasing) -> Status:
        state = await self.mdm.command(box.serial, erasing.command_id)
        if state == "error":
            return Status("failed", "EraseDevice failed at the MDM")
        if state != "acknowledged":
            return Status("running", f"EraseDevice {state}")
        return await self.after_erase(box, erasing)

    async def after_erase(self, box: Box, erasing: Erasing, *, keep: bool = True) -> Status:
        """How far the erased box is: enrolled again after `erasing.sent_at`, the agent package installed (also the
        follow-up of a DFU restore, `restore.DfuRestore`, which keeps its state itself: `keep` False). From the new
        enrollment on, the erase is confirmed by the MDM (`Status.confirmed`), also while the package is pending or
        when it fails."""
        device = await self.mdm.device(box.serial)
        if device is None:
            return Status("failed", "the box left the MDM")
        if not (device.enrolled and device.enrolled_at is not None and device.enrolled_at > erasing.sent_at):
            return self._enrolling(device, erasing)
        if self.settings.package in device.packages:
            return Status("done", "", confirmed=True)
        found = await self._package(box, erasing, keep=keep)
        return Status(found.state, found.detail, confirmed=True)

    def _enrolling(self, device: Device, erasing: Erasing) -> Status:
        """The box has not enrolled again since the erase: waiting, a click needed, or too long."""
        if device.setup_pane is not None:
            return Status("setup", _short(f"Setup Assistant waits on {device.setup_pane}"))
        if self.now() - erasing.sent_at > ENROLL_TIMEOUT:
            return Status("failed", "the box did not enroll again after the erase")
        return Status("running", "erasing and enrolling")

    async def _package(self, box: Box, erasing: Erasing, *, keep: bool) -> Status:
        """Install the agent package once and follow its command."""
        if erasing.package_command is None:
            erasing.package_command = await self.mdm.install_package(box.serial, self.settings.package)
            if keep:
                await self.state.save(box, erasing)
            return Status("running", "installing the agent package")
        if await self.mdm.command(box.serial, erasing.package_command) == "error":
            return Status("failed", "the agent package did not install")
        return Status("running", "installing the agent package")


def device_facts(devices: Sequence[Device], stock: Mapping[str, str]) -> list[dict[str, object]]:
    """The MDM's devices for `agent-runner mac devices`: each with the box of the stock that has its serial."""
    return [
        {
            "serial": device.serial,
            "box": stock.get(device.serial, "-"),
            "enrolled": device.enrolled,
            "ade": device.ade_assigned,
            "last_seen": "-" if device.last_seen is None else device.last_seen.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "setup_pane": device.setup_pane or "-",
        }
        for device in devices
    ]
