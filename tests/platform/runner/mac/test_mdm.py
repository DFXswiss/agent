"""The platform's MDM interface (ADR-325 section 6a; 17-dedicated-mac.md section 6): the connector adapter with its
closed answers, the erase over any MDM (Activation Lock cleared, `EraseDevice`, re-enrollment by Automated Device
Enrollment, the agent package, a pane that needs a click), the state kept in the store, and the full cycle - erase and
verification before a box is handed out again - over the MDM double."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Coroutine, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from agent_runner.github import snapshot
from agent_runner.mac import records
from agent_runner.mac.box import fingerprint
from agent_runner.mac.erase import Status
from agent_runner.mac.manager import Macs
from agent_runner.mac.mdm import (
    AGENT_PACKAGE,
    ENROLL_TIMEOUT,
    CommandMdm,
    Device,
    EnrollmentSettings,
    Erasing,
    MdmEraser,
    MdmError,
    StoreState,
    device_facts,
    parse_device,
)
from agent_runner.mac.records import Box
from agent_runner.store.migrate import migrate

from ..workvm.kit import session
from .kit import MacWorld
from .mdm_double import FakeMdm

NOW = datetime(2026, 11, 26, 18, 0, tzinfo=UTC)
SERIAL = "C02ABCDEF01"
DEVICE = {
    "serial": SERIAL,
    "enrolled": True,
    "enrolled_at": "2026-11-20T10:00:00Z",
    "last_seen": "2026-11-26T17:59:00+00:00",
    "ade_assigned": True,
    "setup_pane": None,
    "packages": [AGENT_PACKAGE],
}


def a_box(serial: str = SERIAL) -> Box:
    return Box(
        id="mb-0000000a",
        name="mini-01",
        host="192.0.2.2",
        ssh_port=22,
        serial=serial,
        model="Mac mini (M6)",
        chip="Apple M6",
        cpus=10,
        memory_gib=32,
        disk_gib=1024,
        erase_method="mdm",
        state="erasing",
        state_since=NOW,
        host_key=None,
        generation=None,
        problem=None,
        added_at=NOW,
    )


# -- the connector adapter ---------------------------------------------------------------------------------------


def test_parse_device_accepts_only_the_closed_shape() -> None:
    found = parse_device(DEVICE)
    assert found == Device(
        SERIAL,
        True,
        datetime(2026, 11, 20, 10, tzinfo=UTC),
        datetime(2026, 11, 26, 17, 59, tzinfo=UTC),
        True,
        None,
        (AGENT_PACKAGE,),
    )
    assert parse_device({**DEVICE, "enrolled_at": None, "setup_pane": "Welcome"}).setup_pane == "Welcome"
    bad: list[object] = [
        [],
        {**DEVICE, "extra": 1},
        {**DEVICE, "serial": "c02abcdef01"},
        {**DEVICE, "serial": 5},
        {**DEVICE, "enrolled": "yes"},
        {**DEVICE, "ade_assigned": 1},
        {**DEVICE, "setup_pane": "Bad Pane"},
        {**DEVICE, "setup_pane": 3},
        {**DEVICE, "packages": "x"},
        {**DEVICE, "packages": ["x"] * 257},
        {**DEVICE, "packages": [""]},
        {**DEVICE, "packages": [7]},
        {**DEVICE, "enrolled_at": 5},
        {**DEVICE, "enrolled_at": "yesterday"},
        {**DEVICE, "enrolled_at": "2026-11-20T10:00:00"},
    ]
    for value in bad:
        with pytest.raises(MdmError) as caught:
            parse_device(value)
        assert caught.value.code == "mdm_answer_invalid"


def connector(answers: list[tuple[int, str]], seen: list[Sequence[str]]) -> CommandMdm:
    async def run(argv: Sequence[str], timeout: float) -> tuple[int, str]:
        seen.append(argv)
        return answers.pop(0)

    return CommandMdm(Path("/opt/mdm/connector"), run)


def line(value: object) -> tuple[int, str]:
    return 0, "connector log line\n" + json.dumps(value) + "\n\n"


def test_command_mdm_calls_the_connector_and_checks_every_answer() -> None:
    seen: list[Sequence[str]] = []
    mdm = connector(
        [
            line({"devices": [DEVICE]}),
            line({"device": DEVICE}),
            line({"device": None}),
            line({"ok": True}),
            line({"command_id": "cmd-1"}),
            line({"state": "acknowledged"}),
            line({"command_id": "cmd:2"}),
        ],
        seen,
    )

    async def body() -> None:
        assert [device.serial for device in await mdm.devices()] == [SERIAL]
        assert (await mdm.device(SERIAL)) == parse_device(DEVICE)
        assert await mdm.device(SERIAL) is None
        await mdm.clear_activation_lock(SERIAL)
        assert await mdm.erase(SERIAL) == "cmd-1"
        assert await mdm.command(SERIAL, "cmd-1") == "acknowledged"
        assert await mdm.install_package(SERIAL, AGENT_PACKAGE) == "cmd:2"

    asyncio.run(body())
    assert [list(argv[1:]) for argv in seen] == [
        ["devices"],
        ["device", SERIAL],
        ["device", SERIAL],
        ["clear-activation-lock", SERIAL],
        ["erase", SERIAL],
        ["command", SERIAL, "cmd-1"],
        ["install", SERIAL, AGENT_PACKAGE],
    ]
    assert seen[0][0] == "/opt/mdm/connector"


@pytest.mark.parametrize(
    ("verb", "answer"),
    [
        ("devices", line({"devices": "x"})),
        ("devices", line({"devices": [], "more": 1})),
        ("devices", line({"devices": [DEVICE] * 10_001})),
        ("device", line({"device": DEVICE, "x": 1})),
        ("clear", line({"ok": False})),
        ("erase", line({"command_id": "bad id"})),
        ("erase", line({"command_id": 5})),
        ("erase", line({"id": "x"})),
        ("command", line({"state": "done"})),
        ("command", line({"state": "queued", "x": 1})),
        ("install", line({"id": "x"})),
        ("devices", (0, "")),
        ("devices", (0, "not json")),
        ("devices", (0, "[1]")),
    ],
)
def test_command_mdm_refuses_answers_outside_the_shape(verb: str, answer: tuple[int, str]) -> None:
    mdm = connector([answer], [])
    calls: dict[str, Callable[[], Coroutine[Any, Any, object]]] = {
        "devices": mdm.devices,
        "device": lambda: mdm.device(SERIAL),
        "clear": lambda: mdm.clear_activation_lock(SERIAL),
        "erase": lambda: mdm.erase(SERIAL),
        "command": lambda: mdm.command(SERIAL, "cmd-1"),
        "install": lambda: mdm.install_package(SERIAL, AGENT_PACKAGE),
    }
    with pytest.raises(MdmError) as caught:
        asyncio.run(calls[verb]())
    assert caught.value.code == "mdm_answer_invalid"


def test_command_mdm_failures_and_bad_arguments() -> None:
    mdm = connector([(3, "boom")], [])
    with pytest.raises(MdmError) as caught:
        asyncio.run(mdm.erase(SERIAL))
    assert (caught.value.code, caught.value.name) == ("mdm_failed", "erase:exit_3")
    with pytest.raises(MdmError) as caught:
        asyncio.run(CommandMdm(None).devices())
    assert caught.value.code == "mdm_not_configured"
    with pytest.raises(ValueError, match="serial"):
        asyncio.run(mdm.erase("../x"))
    with pytest.raises(MdmError):
        asyncio.run(mdm.command(SERIAL, "bad id"))


def test_the_enrollment_profile_and_the_device_list() -> None:
    profile = EnrollmentSettings().profile()
    assert profile["await_device_configuration"] is True
    assert {"AppleID", "Privacy", "TOS", "FileVault"} <= set(profile["skip_setup_items"])
    assert profile["account"] == {"short_name": "agentctl", "hidden": True, "admin": True}
    assert (profile["is_supervised"], profile["is_mdm_removable"], profile["package"]) == (True, False, AGENT_PACKAGE)
    devices = [parse_device(DEVICE), Device("C02ZZZZZZ99", False, None, None, False, "Welcome")]
    assert device_facts(devices, {SERIAL: "mini-01"}) == [
        {
            "serial": SERIAL,
            "box": "mini-01",
            "enrolled": True,
            "ade": True,
            "last_seen": "2026-11-26T17:59:00Z",
            "setup_pane": "-",
        },
        {
            "serial": "C02ZZZZZZ99",
            "box": "-",
            "enrolled": False,
            "ade": False,
            "last_seen": "-",
            "setup_pane": "Welcome",
        },
    ]


# -- the erase over the double -----------------------------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.at = NOW

    def __call__(self) -> datetime:
        return self.at


class MemoryState:
    def __init__(self) -> None:
        self.kept: dict[str, Erasing] = {}
        self.saves = 0

    async def load(self, box: Box) -> Erasing | None:
        return self.kept.get(box.id)

    async def save(self, box: Box, erasing: Erasing) -> None:
        self.saves += 1
        self.kept[box.id] = Erasing(erasing.command_id, erasing.sent_at, erasing.package_command)


def eraser() -> tuple[MdmEraser, FakeMdm, MemoryState, Clock]:
    clock = Clock()
    mdm = FakeMdm(clock)
    mdm.add(SERIAL)
    state = MemoryState()
    return MdmEraser(mdm, state, clock), mdm, state, clock


def advance(clock: Clock, mdm: FakeMdm) -> None:
    clock.at += timedelta(minutes=1)
    mdm.step()


def test_the_mdm_erase_runs_through_without_a_click() -> None:
    erase, mdm, state, clock = eraser()
    box = a_box()

    async def body() -> list[Status]:
        seen = [await erase.start(box), await erase.status(box)]
        advance(clock, mdm)  # EraseDevice acknowledged, the box enrolled again by ADE
        seen.append(await erase.status(box))  # sends the package
        seen.append(await erase.status(box))  # its command is queued
        advance(clock, mdm)
        seen.append(await erase.status(box))
        return seen

    seen = asyncio.run(body())
    assert [status.state for status in seen] == ["running", "running", "running", "running", "done"]
    # confirmed by the MDM from the new enrollment after the acknowledged erase on, the package still pending
    assert [status.confirmed for status in seen] == [False, False, True, True, True]
    assert [status.detail for status in seen[:3]] == [
        "EraseDevice sent",
        "EraseDevice queued",
        "installing the agent package",
    ]
    assert mdm.cleared == [SERIAL]  # Activation Lock cleared before the erase
    assert [command.kind for command in mdm.commands.values()] == ["erase", "install"]
    assert state.saves == 2
    assert state.kept[box.id].package_command == "cmd-2"


def test_the_mdm_erase_reports_a_pane_that_needs_a_click() -> None:
    erase, mdm, _state, clock = eraser()
    mdm.setup_pane = "Welcome"
    box = a_box()

    async def body() -> Status:
        await erase.start(box)
        advance(clock, mdm)
        return await erase.status(box)

    assert asyncio.run(body()) == Status("setup", "Setup Assistant waits on Welcome")


def test_the_mdm_erase_fails_clearly() -> None:
    box = a_box()

    async def start_with(change: dict[str, Any]) -> Status:
        erase, mdm, _state, _clock = eraser()
        if change.get("unknown"):
            mdm.devices_by_serial.clear()
        if change.get("no_ade"):
            mdm.add(SERIAL, ade=False)
        mdm.fail.update(change.get("fail", set()))
        return await erase.start(box)

    assert asyncio.run(start_with({"unknown": True})) == Status("failed", "the MDM does not know the box")
    assert asyncio.run(start_with({"no_ade": True})).detail.startswith("the box is not assigned to the MDM")
    assert asyncio.run(start_with({"fail": {"clear"}})) == Status("failed", "MDM: mdm_failed clear")
    assert asyncio.run(start_with({"fail": {"erase"}})).state == "failed"

    async def follow(setup: Any) -> Status:
        erase, mdm, state, clock = eraser()
        await erase.start(box)
        setup(erase, mdm, state, clock)
        return await erase.status(box)

    def refused(_e: Any, mdm: FakeMdm, _s: Any, clock: Clock) -> None:
        mdm.refuse.add("erase")
        advance(clock, mdm)

    def left(_e: Any, mdm: FakeMdm, _s: Any, clock: Clock) -> None:
        advance(clock, mdm)
        mdm.devices_by_serial.clear()

    def never_enrolled(_e: Any, mdm: FakeMdm, _s: Any, clock: Clock) -> None:
        mdm.enroll_after_erase = False
        advance(clock, mdm)
        clock.at += ENROLL_TIMEOUT

    def still_enrolling(_e: Any, mdm: FakeMdm, _s: Any, clock: Clock) -> None:
        mdm.enroll_after_erase = False
        advance(clock, mdm)

    def unreachable(_e: Any, mdm: FakeMdm, _s: Any, _clock: Clock) -> None:
        mdm.fail.add("command")

    def forgotten(_e: Any, _mdm: FakeMdm, state: MemoryState, _clock: Clock) -> None:
        state.kept.clear()

    assert asyncio.run(follow(refused)) == Status("failed", "EraseDevice failed at the MDM")
    assert asyncio.run(follow(left)) == Status("failed", "the box left the MDM")
    assert asyncio.run(follow(never_enrolled)) == Status("failed", "the box did not enroll again after the erase")
    assert asyncio.run(follow(still_enrolling)) == Status("running", "erasing and enrolling")
    assert asyncio.run(follow(unreachable)) == Status("failed", "MDM: mdm_failed command")
    assert asyncio.run(follow(forgotten)) == Status("failed", "no MDM erase is known for the box")


def test_a_package_that_does_not_install_fails_the_erase() -> None:
    erase, mdm, _state, clock = eraser()
    mdm.refuse.add("install")
    box = a_box()

    async def body() -> Status:
        await erase.start(box)
        advance(clock, mdm)
        await erase.status(box)  # sends the package
        advance(clock, mdm)
        return await erase.status(box)

    assert asyncio.run(body()) == Status("failed", "the agent package did not install", confirmed=True)


def test_after_erase_without_keeping_the_state() -> None:
    erase, mdm, state, clock = eraser()
    box = a_box()
    erasing = Erasing("dfu", clock.at)
    clock.at += timedelta(minutes=30)
    mdm.devices_by_serial[SERIAL] = Device(SERIAL, True, clock.at, clock.at, True)
    assert asyncio.run(erase.after_erase(box, erasing, keep=False)) == Status(
        "running", "installing the agent package", confirmed=True
    )
    assert erasing.package_command == "cmd-1"
    assert state.saves == 0


# -- the state in the store and the full cycle -------------------------------------------------------------------


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MacWorld:
    assert migrate(runner_dsn).status == "applied"
    created = MacWorld(dsn=runner_dsn, tmp=tmp_path)

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


def test_the_erase_state_survives_in_the_store(world: MacWorld) -> None:
    box = world.add("mini-01")

    async def body(macs: Macs) -> None:
        state = StoreState(macs.deps.db)
        assert await state.load(box) is None
        await records.erase_started(macs.deps.db, box.id, None, "mdm", world.now)
        assert await state.load(box) is None  # an erase without a command sent yet
        await state.save(box, Erasing("cmd-1", world.now))
        assert await state.load(box) == Erasing("cmd-1", world.now)
        await state.save(box, Erasing("cmd-1", world.now, "cmd-2"))
        assert await state.load(box) == Erasing("cmd-1", world.now, "cmd-2")
        await records.set_erase_method(macs.deps.db, box.id, "restore")
        found = await records.open_erase(macs.deps.db, box.id)
        assert found is not None
        assert (found["method"], found["mdm_command"]) == ("restore", None)

    world.run(body)


def test_the_full_cycle_over_the_mdm_double(world: MacWorld) -> None:
    """Release, `EraseDevice` over the MDM, re-enrollment, the agent package, the operator's confirmation of the new
    host key, verification - and only then the next task gets the box (ADR-325 sections 6 and 7)."""
    box = world.add("mini-01")
    other = "0193000a-0000-7000-8000-0000000000d1"
    mdm = FakeMdm(lambda: world.now)
    mdm.add(box.serial)

    def check_in() -> None:
        world.now += timedelta(minutes=1)
        before = {command_id: command.state for command_id, command in mdm.commands.items()}
        mdm.step()
        for command_id, command in mdm.commands.items():
            if command.kind == "erase" and before[command_id] == "queued" and command.state == "acknowledged":
                world.boxes["mini-01"].erased()

    async def body(macs: Macs) -> None:
        eraser = MdmEraser(mdm, StoreState(macs.deps.db), lambda: world.now)
        macs.deps.erasers = {"mdm": eraser}
        first = await macs.request(session(), {"purpose": "Xcode build"})
        await macs.release(session(), {})
        assert world.box_rows()["mini-01"]["state"] == "erasing"
        for _ in range(4):
            await macs.erase_pass()
            check_in()
        assert world.box_rows()["mini-01"]["state"] == "setup"  # the new host key waits for the operator
        assert (await macs.ready("mini-01", fingerprint(world.boxes["mini-01"].host_key))).state == "free"
        second = await macs.request(session(other, task_id=other), {"purpose": "next"})
        assert second["box"] == first["box"]

    world.run(body)
    assert [command.kind for command in mdm.commands.values()] == ["erase", "install"]
    assert mdm.cleared == [box.serial]
    rows = world.box_rows()["mini-01"]
    assert (rows["state"], rows["host_key"] != box.host_key) == ("assigned", True)
