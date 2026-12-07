"""The emergency path (ADR-325 section 6b; 17-dedicated-mac.md section 6): DFU restore of a box from its controller
with `macvdmtool` and `cfgutil`, against fake commands - the box is restarted into DFU, found by its ECID, restored in
the background, followed by the MDM after the restore or handed to the operator."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from agent_runner.mac import restore as restore_module
from agent_runner.mac.erase import Status
from agent_runner.mac.mdm import Device, MdmEraser
from agent_runner.mac.records import Box
from agent_runner.mac.restore import CFGUTIL, SETUP, VDMTOOL, DfuRestore, Handover, dfu_ecids, spawn_quiet

from .mdm_double import FakeMdm

NOW = datetime(2026, 11, 26, 18, 0, tzinfo=UTC)
ECID = "0x1A2B3C4D5E6F"


def a_box(ecid: str | None = ECID) -> Box:
    return Box(
        id="mb-0000000a",
        name="mini-01",
        host="192.0.2.2",
        ssh_port=22,
        serial="C02ABCDEF01",
        model="Mac mini (M6)",
        chip="Apple M6",
        cpus=10,
        memory_gib=32,
        disk_gib=1024,
        erase_method="restore",
        state="erasing",
        state_since=NOW,
        host_key=None,
        generation=None,
        problem=None,
        added_at=NOW,
        ecid=ecid,
    )


def listing(*ecids: str) -> str:
    return json.dumps({"Command": "list", "Output": {ecid.lower(): {"deviceType": "Mac14,3"} for ecid in ecids}})


def test_dfu_ecids_reads_the_cfgutil_list() -> None:
    assert dfu_ecids(listing(ECID)) == {ECID}
    for text in ("not json", "[]", '{"Output": []}', "{}"):
        assert dfu_ecids(text) == set()


class Process:
    def __init__(self) -> None:
        self.returncode: int | None = None
        self.killed = False

    def kill(self) -> None:
        self.killed = True
        raise ProcessLookupError

    async def wait(self) -> int:
        return -9


class Host:
    """The controller's commands: `dfu` exit, the `cfgutil list` answers in order, the spawned restores."""

    def __init__(self, *, dfu: int = 0, lists: Sequence[str] = ()) -> None:
        self.dfu = dfu
        self.lists = list(lists) or [listing(ECID)]
        self.runs: list[Sequence[str]] = []
        self.spawned: list[Sequence[str]] = []
        self.processes: list[Process] = []
        self.sleeps: list[float] = []
        self.at = NOW

    async def run(self, argv: Sequence[str], timeout: float) -> tuple[int, str]:
        self.runs.append(argv)
        if argv[-1] == "dfu":
            return self.dfu, ""
        return 0, self.lists.pop(0) if len(self.lists) > 1 else self.lists[0]

    async def spawn(self, argv: Sequence[str]) -> Any:
        self.spawned.append(argv)
        process = Process()
        self.processes.append(process)
        return process

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)

    def now(self) -> datetime:
        return self.at

    def restorer(self, follow: MdmEraser | None = None) -> DfuRestore:
        return DfuRestore(self.run, self.spawn, self.now, self.sleep, follow=follow)


def test_the_restore_starts_in_dfu_and_follows_cfgutil() -> None:
    host = Host(lists=[listing(), listing(ECID)])
    restorer = host.restorer()
    box = a_box()

    async def body() -> list[Status]:
        seen = [await restorer.start(box), await restorer.status(box)]
        host.processes[0].returncode = 0
        seen.append(await restorer.status(box))
        assert restorer.running == {}  # the box left `erasing`: nothing of this restore is kept
        seen.append(await restorer.status(box))  # a later `mac restore` of the box: a new DFU, not the old answer
        return seen

    assert asyncio.run(body()) == [
        Status("running", "DFU restore started"),
        Status("running", "restoring macOS"),
        Status("setup", SETUP, confirmed=True),  # cfgutil restore exit 0
        Status("running", "DFU restore started"),
    ]
    assert host.runs[0] == ["sudo", "-n", VDMTOOL, "dfu"]
    assert host.runs[1] == [CFGUTIL, "--format", "JSON", "list"]
    assert host.runs.count(["sudo", "-n", VDMTOOL, "dfu"]) == 2
    assert host.sleeps == [restore_module.DFU_POLL]
    assert host.spawned == [[CFGUTIL, "--ecid", ECID, "restore"]] * 2


def test_the_restore_fails_clearly() -> None:
    assert asyncio.run(Host().restorer().start(a_box(None))) == Status(
        "failed", "the box is not cabled for a DFU restore (no ECID)"
    )
    assert asyncio.run(Host(dfu=1).restorer().start(a_box())) == Status("failed", "macvdmtool dfu exit 1")
    host = Host(lists=[listing()])
    assert asyncio.run(host.restorer().start(a_box())) == Status("failed", "the box did not show up in DFU mode")
    assert len(host.sleeps) == int(restore_module.DFU_WAIT / restore_module.DFU_POLL)

    host = Host()
    restorer = host.restorer()
    box = a_box()

    async def failed() -> Status:
        await restorer.start(box)
        host.processes[0].returncode = 2
        return await restorer.status(box)

    assert asyncio.run(failed()) == Status("failed", "cfgutil restore exit 2")
    assert restorer.running == {}

    async def too_long() -> Status:
        await restorer.start(box)
        host.at += restore_module.RESTORE_TIMEOUT + timedelta(seconds=1)
        return await restorer.status(box)

    assert asyncio.run(too_long()) == Status("failed", "the DFU restore took too long")
    assert host.processes[-1].killed
    assert restorer.running == {}


def test_a_restore_handed_over_or_lost_in_a_restart_is_started_by_the_status() -> None:
    host = Host()
    assert asyncio.run(host.restorer().status(a_box())) == Status("running", "DFU restore started")
    handover = Handover()
    assert asyncio.run(handover.start(a_box())).state == "running"
    assert asyncio.run(handover.status(a_box())).state == "running"


def test_after_the_restore_the_mdm_takes_over() -> None:
    host = Host()
    mdm = FakeMdm(host.now)
    mdm.add("C02ABCDEF01")
    follow = MdmEraser(mdm, state=None, now=host.now)  # type: ignore[arg-type]  # the restore keeps its own state
    restorer = host.restorer(follow)
    box = a_box()

    async def body() -> list[Status]:
        await restorer.start(box)
        host.processes[0].returncode = 0
        seen = [await restorer.status(box)]  # not enrolled again yet
        host.at += timedelta(minutes=30)
        device = mdm.devices_by_serial["C02ABCDEF01"]
        mdm.devices_by_serial["C02ABCDEF01"] = replace(device, enrolled_at=host.at)
        seen.append(await restorer.status(box))  # enrolled: the package is sent
        mdm.step()
        seen.append(await restorer.status(box))
        return seen

    seen = asyncio.run(body())
    assert [status.state for status in seen] == ["running", "running", "done"]
    assert all(status.confirmed for status in seen)  # the restore ended with exit 0, before the box enrolled again
    assert restorer.running == {}


def test_an_mdm_failure_after_the_restore_hands_the_box_to_the_operator() -> None:
    host = Host()
    mdm = FakeMdm(host.now)
    mdm.devices_by_serial["C02ABCDEF01"] = Device("C02ABCDEF01", False, None, None, True, "Welcome")
    restorer = host.restorer(MdmEraser(mdm, state=None, now=host.now))  # type: ignore[arg-type]
    box = a_box()

    async def body() -> list[Status]:
        await restorer.start(box)
        host.processes[0].returncode = 0
        seen = [await restorer.status(box)]
        assert restorer.running == {}
        await restorer.start(box)  # the operator restores the box again
        host.processes[1].returncode = 0
        mdm.fail.add("device")
        seen.append(await restorer.status(box))
        assert restorer.running == {}
        return seen

    assert asyncio.run(body()) == [
        Status("setup", "Setup Assistant waits on Welcome", confirmed=True),
        Status("setup", SETUP, confirmed=True),
    ]


def test_spawn_quiet_starts_a_real_process() -> None:
    async def body() -> int:
        process = await spawn_quiet(["true"])
        return int(await process.wait())

    assert asyncio.run(body()) == 0
