"""The emergency path: DFU restore of a box from its controller (ADR-325 section 6b; 17-dedicated-mac.md section 6).

For a box that no longer starts, or whose MDM erase failed, the controller - an Apple-silicon Mac with a USB-C cable to
the box's DFU port - restores macOS completely:

1. `sudo -n /usr/local/sbin/macvdmtool dfu` restarts the box behind the cable into DFU mode (open source, no Apple
   service; the sudoers rule of the installation allows exactly this command);
2. `cfgutil --format JSON list` (Apple Configurator's command line tool) is asked until the box's ECID shows up
   (`DFU_WAIT`), so the restore never hits another device;
3. `cfgutil --ecid <ECID> restore` restores the newest macOS (20-40 minutes); it runs in the background and the erase
   pass follows it.

After the restore the box stands in Setup Assistant. With an MDM (`mdm.MdmEraser`) the box enrolls again by Automated
Device Enrollment and sets itself up like after an MDM erase; without one the operator finishes the set-up and runs
`agent-runner mac ready --host-key` with the fingerprint read on the box (`setup`). The restore belongs to the daemon:
`agent-runner mac restore` only marks the box (`Handover`), and the daemon's erase pass starts it - as it starts again
a restore it lost in a restart.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from agent_runner import spawner
from agent_runner.mac.box import Run
from agent_runner.mac.erase import Status
from agent_runner.mac.mdm import Erasing, MdmEraser, MdmError
from agent_runner.mac.records import Box

VDMTOOL = "/usr/local/sbin/macvdmtool"
CFGUTIL = "/usr/local/bin/cfgutil"
DFU_WAIT = 90.0
DFU_POLL = 3.0
LIST_TIMEOUT = 30.0
RESTORE_TIMEOUT = timedelta(hours=2)
SETUP = "restored: finish Setup Assistant, then run agent-runner mac ready with the host key's fingerprint (--host-key)"

Spawn = Callable[[Sequence[str]], Awaitable[Any]]


async def spawn_quiet(argv: Sequence[str]) -> Any:
    """`argv` without input or output through `agent_runner.spawner` (`posix_spawn`)."""
    return await spawner.start(
        argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL
    )


def dfu_ecids(text: str) -> set[str]:
    """The ECIDs of the devices `cfgutil --format JSON list` names (`{"Output": {ecid: {...}}}`)."""
    try:
        found = json.loads(text)
    except ValueError:
        return set()
    output = found.get("Output") if isinstance(found, dict) else None
    return {str(key).upper().replace("0X", "0x") for key in output} if isinstance(output, dict) else set()


class Handover:
    """The restore eraser of the operator's command line: the restore is left to the daemon (module docstring)."""

    async def start(self, box: Box) -> Status:
        return Status("running", "DFU restore handed to the daemon")

    async def status(self, box: Box) -> Status:
        return Status("running", "DFU restore handed to the daemon")


@dataclass
class Restoring:
    process: Any
    started_at: datetime
    erasing: Erasing


class DfuRestore:
    """The `erase.Eraser` of method `restore` (module docstring); `follow` is the MDM follow-up after the restore."""

    def __init__(
        self,
        run: Run,
        spawn: Spawn,
        now: Callable[[], datetime],
        sleep: Callable[[float], Awaitable[None]],
        follow: MdmEraser | None = None,
    ) -> None:
        self.run = run
        self.spawn = spawn
        self.now = now
        self.sleep = sleep
        self.follow = follow
        self.running: dict[str, Restoring] = {}

    async def start(self, box: Box) -> Status:
        if box.ecid is None:
            return Status("failed", "the box is not cabled for a DFU restore (no ECID)")
        code, _out = await self.run(["sudo", "-n", VDMTOOL, "dfu"], 60.0)
        if code != 0:
            return Status("failed", f"macvdmtool dfu exit {code}")
        waited = 0.0
        while box.ecid not in dfu_ecids((await self.run([CFGUTIL, "--format", "JSON", "list"], LIST_TIMEOUT))[1]):
            if waited >= DFU_WAIT:
                return Status("failed", "the box did not show up in DFU mode")
            await self.sleep(DFU_POLL)
            waited += DFU_POLL
        process = await self.spawn([CFGUTIL, "--ecid", box.ecid, "restore"])
        started = self.now()
        self.running[box.id] = Restoring(process, started, Erasing("dfu", started))
        return Status("running", "DFU restore started")

    async def status(self, box: Box) -> Status:
        restoring = self.running.get(box.id)
        if restoring is None:
            # handed over by `agent-runner mac restore` (`Handover`) or lost in a restart of the runner: start it here
            return await self.start(box)
        returncode = restoring.process.returncode
        if returncode is None:
            return await self._restoring(box, restoring)
        if returncode != 0:
            del self.running[box.id]
            return Status("failed", f"cfgutil restore exit {returncode}")
        return await self._restored(box, restoring)

    async def _restoring(self, box: Box, restoring: Restoring) -> Status:
        """cfgutil still runs: wait, or end it after `RESTORE_TIMEOUT`."""
        if self.now() - restoring.started_at <= RESTORE_TIMEOUT:
            return Status("running", "restoring macOS")
        with contextlib.suppress(ProcessLookupError):
            restoring.process.kill()
        await restoring.process.wait()
        del self.running[box.id]
        return Status("failed", "the DFU restore took too long")

    async def _restored(self, box: Box, restoring: Restoring) -> Status:
        """macOS is restored: the MDM takes over by Automated Device Enrollment, else the operator sets it up. Only
        while the MDM follow-up is `running` is the restore kept: with any other answer the box leaves `erasing`, so
        the next restore of it (the operator's `mac restore`) must start a new DFU, never answer from this one. The
        restore's exit status 0 confirms the erase (`Status.confirmed`), whatever the follow-up answers."""
        found = Status("setup", SETUP)
        if self.follow is not None:
            with contextlib.suppress(MdmError):
                found = await self.follow.after_erase(box, restoring.erasing, keep=False)
        if found.state != "running":
            del self.running[box.id]
        return Status(found.state, found.detail, confirmed=True)
