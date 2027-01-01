"""The VM of a measuring run in the CI area (`Area.measure`, ADR-2852): what goes into it, what comes out of it, and
that it goes on every path. Real PostgreSQL, fake Lima and job helper (`tests/platform/runner/workvm/kit.py`)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from agent_runner.ci import area as ci_area
from agent_runner.ci.area import (
    BASE_DIR,
    BESIDE_SCRIPT,
    FETCH_SCRIPT,
    MEASURING_COMMAND,
    MEASURING_DIR,
    MEASURING_PROGRAM,
    SECONDS_ENV,
    Area,
    Base,
    Check,
    Source,
    Spec,
    owner_of,
)
from agent_runner.store.migrate import migrate
from agent_runner.workvm.jobs import ShellResult, WorkVmError
from agent_runner.workvm.manager import WORKSPACE, WorkVms

from ..workvm.kit import FakeBrowser, FakeHelper, World
from .kit import ORG, PR_SESSION, PR_TASK, WG
from .test_placed_area import FILES, URL, head_archive

ORDER = b'{"kind": "test"}'
BESIDE = "https://codeload.github.com/invented-org/api/legacy.tar.gz/abc?token=t"
REPORT = json.dumps({"outcome": "done", "reason": None, "rows": []}).encode()


class Vm(FakeHelper):
    """A VM that also takes the files of a measuring run and gives back the report its program left."""

    def __init__(self, world: World, report: ShellResult) -> None:
        super().__init__(world)
        self.report = report
        self.put: dict[str, bytes] = {}
        self.refuses: str | None = None
        self.made: list[str] = []
        """The directories of the repositories beside the measured one."""

    async def __call__(self, vm: Any, argv: Sequence[str], **kwargs: Any) -> ShellResult:
        if BESIDE_SCRIPT in argv:
            self.made.append(argv[-1])
            return ShellResult(int(argv[-1] == self.refuses), b"", False)
        name = argv[-1].removeprefix(MEASURING_DIR + "/")
        if argv[2] != "/bin/sh" or name == argv[-1]:
            return await super().__call__(vm, argv, **kwargs)
        if name == "report.json":
            assert kwargs["limit"] == ci_area.REPORT_MAX
            return self.report
        self.put[name] = kwargs["stdin"]
        return ShellResult(int(name == self.refuses), b"", False)


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path) -> World:
    assert migrate(runner_dsn).status == "applied"
    found = World(dsn=runner_dsn, tmp=tmp_path)
    found.scripts[MEASURING_COMMAND] = (b"", "exited", 0)
    found.browser.codeload[URL] = found.browser.codeload[BESIDE] = head_archive()
    return found


async def _no_audit(item: Mapping[str, Any]) -> None:
    del item


def _measure(
    world: World,
    vm: Vm,
    links: Sequence[Source] | None = ((None, URL),),
    *,
    cancelled: bool = False,
) -> Check | None:
    world.helper = vm

    async def sources() -> list[Source] | None:
        assert world.instances  # asked once the VM is there, so the links are fresh
        return None if links is None else list(links)

    async def main(workvms: WorkVms) -> Check | None:
        area = Area(workvms, _no_audit, world.logs.append, poll_s=0.0)
        owner = owner_of({"org_id": ORG, "wg_id": WG, "task_id": PR_TASK, "session_id": PR_SESSION})
        task = asyncio.ensure_future(area.measure(owner, sources, cpus=4, timeout_seconds=600, order=ORDER))
        if cancelled:
            while not world.started:
                await asyncio.sleep(0)
            task.cancel()
            assert isinstance((await asyncio.gather(task, return_exceptions=True))[0], asyncio.CancelledError)
            return None
        return await task

    found = world.run(main)
    assert world.instances == {}  # the VM went
    return found


def test_the_program_and_its_order_go_in_and_the_report_comes_out(world: World) -> None:
    vm = Vm(world, ShellResult(0, REPORT, False))
    found = _measure(world, vm)
    assert found is not None
    assert (found.state, found.report) == ("passed", REPORT)
    assert vm.put == {"program.py": MEASURING_PROGRAM.read_bytes(), "order.json": ORDER}
    assert world.browser.uploads == [(WORKSPACE, FILES)]  # the VM downloaded the commit itself
    [started] = world.started
    assert (started["command"], started["cwd"]) == (MEASURING_COMMAND, WORKSPACE)
    assert started["env"] == {SECONDS_ENV: "600"}  # nothing else: no credential
    assert not any(URL in line for line in world.logs)


@pytest.mark.parametrize("answer", [ShellResult(1, b"", False), ShellResult(0, REPORT, True)])
def test_a_report_that_is_missing_or_too_large_is_none(world: World, answer: ShellResult) -> None:
    found = _measure(world, Vm(world, answer))
    assert found is not None
    assert (found.state, found.report) == ("passed", None)


def test_a_vm_that_does_not_give_its_report_has_none(world: World) -> None:
    class Silent(Vm):
        async def __call__(self, vm: Any, argv: Sequence[str], **kwargs: Any) -> ShellResult:
            if argv[-1].endswith("/report.json"):
                raise WorkVmError("workvm_unresponsive")
            return await super().__call__(vm, argv, **kwargs)

    found = _measure(world, Silent(world, ShellResult(0, REPORT, False)))
    assert found is not None
    assert (found.state, found.report) == ("passed", None)


def test_a_program_that_failed_leaves_no_report(world: World) -> None:
    world.scripts[MEASURING_COMMAND] = (b"", "exited", 1)
    found = _measure(world, Vm(world, ShellResult(0, REPORT, False)))
    assert found is not None
    assert (found.state, found.report) == ("failed", None)


def test_a_vm_that_takes_no_order_starts_nothing(world: World) -> None:
    vm = Vm(world, ShellResult(0, REPORT, False))
    vm.refuses = "order.json"
    found = _measure(world, vm)
    assert found is not None
    assert (found.state, found.reason, found.report) == ("error", "transfer_failed", None)
    assert world.started == []


def test_the_repositories_beside_the_measured_one_get_directories_of_their_own(world: World) -> None:
    vm = Vm(world, ShellResult(0, REPORT, False))
    found = _measure(world, vm, [(None, URL), ("api", BESIDE)])
    assert found is not None
    assert (found.state, vm.made) == ("passed", ["/api"])
    assert world.browser.uploads == [(WORKSPACE, FILES), ("/api", FILES)]
    assert not any("token=t" in line for line in world.logs)


def test_a_directory_the_vm_has_already_takes_no_repository(world: World) -> None:
    vm = Vm(world, ShellResult(0, REPORT, False))
    vm.refuses = "/usr"
    found = _measure(world, vm, [(None, URL), ("usr", BESIDE)])
    assert found is not None
    assert (found.state, found.reason) == ("error", "transfer_failed")
    assert world.browser.uploads == [(WORKSPACE, FILES)]
    assert world.started == []


def _placed(world: World) -> tuple[Check, Vm]:
    """A check of the hub's own queue with the merge base of its head (`Area.placed_check` with `base`), to its end."""
    vm = Vm(world, ShellResult(0, b"", False))
    world.helper = vm
    world.scripts["make checks"] = (b"", "exited", 0)
    head = {"repo": "invented-org/core", "number": 7, "sha": "a" * 40, "base_ref": "develop"}

    async def main(workvms: WorkVms) -> Check:
        area = Area(workvms, _no_audit, world.logs.append, poll_s=0.0)
        owner = owner_of({"org_id": ORG, "wg_id": WG, "task_id": PR_TASK, "session_id": PR_SESSION})
        spec = Spec("checks", "make checks", ".", 1, 600)
        found = area.placed_check(owner, "k", spec, URL, head, base=Base("d" * 40, BESIDE))
        assert found.task is not None
        await found.task
        return found

    return world.run(main), vm


def test_the_two_downloads_of_a_check_begin_together(world: World) -> None:
    """GitHub ends a link after five minutes, so none waits until the other archive is unpacked. Red before: the base
    was asked for only after the head."""

    class Together(FakeBrowser):
        begun = 0

        async def __call__(self, vm: Any, argv: Sequence[str], **kwargs: Any) -> ShellResult:
            if FETCH_SCRIPT in argv:
                self.begun += 1
                async with asyncio.timeout(20):
                    while self.begun < 2:
                        await asyncio.sleep(0.01)
            return await super().__call__(vm, argv, **kwargs)

    codeload, world.browser = world.browser.codeload, Together(world)
    world.browser.codeload = codeload
    found, _vm = _placed(world)
    assert found.state == "passed"
    assert sorted(world.browser.uploads) == sorted([(WORKSPACE, FILES), (BASE_DIR, FILES)])


@pytest.mark.parametrize("there", [True, False])
def test_a_check_finds_the_merge_base_of_its_head_beside_it(world: World, there: bool) -> None:
    """It gets a directory beside the head as a measuring run does; without it nothing of the command runs."""
    if not there:
        del world.browser.codeload[BESIDE]
    found, vm = _placed(world)
    assert vm.made == [BASE_DIR]
    assert not any("token=" in line for line in world.logs)
    if not there:
        assert (found.state, found.reason, world.started) == ("error", "transfer_failed", [])
        return
    assert found.state == "passed"
    assert world.browser.uploads == [(WORKSPACE, FILES), (BASE_DIR, FILES)]
    [started] = world.started
    assert started["env"] == {
        "AGENT_CI_REPOSITORY": "invented-org/core",
        "AGENT_CI_PULL_REQUEST": "7",
        "AGENT_CI_HEAD_SHA": "a" * 40,
        "AGENT_CI_BASE_REF": "develop",
        "AGENT_CI_BASE_DIR": "/base",
        "AGENT_CI_BASE_SHA": "d" * 40,
    }


def test_a_vm_without_a_source_starts_nothing(world: World) -> None:
    found = _measure(world, Vm(world, ShellResult(0, REPORT, False)), None)
    assert found is not None
    assert (found.state, found.reason, found.report) == ("error", "no_source", None)
    assert world.started == []


def test_a_job_the_hub_took_back_loses_its_vm(world: World) -> None:
    del world.scripts[MEASURING_COMMAND]  # it runs until it is killed
    _measure(world, Vm(world, ShellResult(0, REPORT, False)), cancelled=True)
