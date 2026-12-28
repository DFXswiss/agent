"""The assignment of a work VM in its samples (contracts/changes/FLEET-ASSIGNMENT.md): its role (the scope the runner's
own code set), its work image, whether a job runs in it now and the CI check of a CI VM - named only while the hub takes
it (`report_vm_assignment`), so an older hub never gets the field; the check leaves with the check or the VM."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_guest.schema import SchemaSet
from agent_runner import sealfile
from agent_runner.ci.area import Check, Owner, Spec, assignment_of
from agent_runner.metrics import outbox
from agent_runner.metrics import vm as metrics_vm
from agent_runner.metrics import workvm as metrics_workvm
from agent_runner.metrics.workvm import GIB, WorkvmEntry, entries
from agent_runner.store.migrate import migrate
from agent_runner.workvm import jobs, work_cap
from agent_runner.workvm.manager import CI_SCOPE, RUN_SCOPE, WorkVms
from agent_runner.workvm.records import WorkVm
from agent_runner.workvm.service import install

from ..workvm.kit import SESSION, START, Job, World, session
from ..workvm.test_placed_vm import Reports, carrier, over, source_shell, started, version
from ..workvm.test_remote_calls_stream import Hub
from .test_sinks import DEVICE_ID, snapshot

REPO = Path(__file__).parents[4]
SHA = "e" * 40


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    assert migrate(runner_dsn).status == "applied"

    async def host_values(_tools: Any, _instances: Any) -> dict[str, Any]:
        return {}

    monkeypatch.setattr(metrics_vm, "host_values", host_values)
    return World(dsn=runner_dsn, tmp=tmp_path)


def test_each_work_vm_names_its_assignment_while_the_hub_takes_it(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[Any, ...]:
        context = SimpleNamespace()
        install(context, vms)
        work = (await vms.request(session(), {"cpus": 1}))["workvm_id"]
        test = (await vms.obtain(session(), scope=RUN_SCOPE, cpus=2)).id
        check = (await vms.obtain(session(), scope=CI_SCOPE, cpus=2)).id
        quiet = await entries(context, None, START, print)  # type: ignore[arg-type]
        vms.deps.reports_assignment = lambda: True
        vms.ci_checks[check] = {"check_id": "ck-0123456789ab", "check": "light", "sha": SHA}
        named = await entries(context, None, START + timedelta(minutes=1), print)  # type: ignore[arg-type]
        vms.ci_checks.pop(check)
        ended = await entries(context, None, START + timedelta(minutes=2), print)  # type: ignore[arg-type]
        return work, test, check, quiet, named, ended

    work, test, check, quiet, named, ended = world.run(body)
    assert {entry.assignment for entry in quiet} == {None}  # an older hub never gets the field
    found = {entry.workvm_id: entry.assignment for entry in named}
    assert {vm: (given or {}).get("role") for vm, given in found.items()} == {work: "task", test: "run", check: "ci"}
    assert found[check] is not None
    assert (found[check]["executing"], found[check]["ci"]) == (
        True,
        {"check_id": "ck-0123456789ab", "check": "light", "sha": SHA},
    )
    assert found[work] is not None
    assert "ci" not in found[work]
    assert found[work]["executing"] is False
    after = {entry.workvm_id: entry.assignment for entry in ended}
    assert after[check] is not None
    assert "ci" not in after[check]
    assert after[check]["executing"] is False


def holding(plain: Any, asked: asyncio.Event, release: asyncio.Event) -> Any:
    """The kit's shells `plain`, in which a `version` call sets `asked` and runs until `release`."""

    def shell_for(found: WorkVm) -> Any:
        async def call(argv: Sequence[str], **kwargs: Any) -> jobs.ShellResult:
            if "version" in argv:
                asked.set()
                await release.wait()
            if "start" in argv:  # the calls' server hands the input over as a sealed file, the kit's helper reads bytes
                kwargs["stdin"] = sealfile.read_bytes(kwargs["stdin"])
            answer: jobs.ShellResult = await plain(found)(argv, **kwargs)
            return answer

        return call

    return shell_for


async def placed_executing(context: Any, vm: WorkVm) -> bool:
    """`executing` of the one sampled VM, a placed one."""
    (entry,) = await entries(context, None, START, print)  # type: ignore[arg-type]
    found = dict(entry.assignment or {})
    now = found.pop("executing")
    assert found == {"role": "session", "image": vm.image}
    return bool(now)


def test_a_placed_work_vm_is_its_sessions_own_and_executes_with_its_calls_and_jobs(world: World) -> None:
    """A work VM the hub placed here (ML-18, scope `placed`) carries the role `session`, one the hub knows. It executes
    while a call of its session's device runs in it, and while a job does: from the call that started the job until a
    health pass finds it ended, without a guest call of the sampler; a VM that does not run executes nothing."""

    async def body(vms: WorkVms) -> None:
        context = SimpleNamespace()
        install(context, vms)
        vms.deps.reports_assignment = lambda: True
        link, reports = Hub(), Reports()
        target = carrier(vms, reports, link)
        vm = await started(target, reports)
        asked, release = asyncio.Event(), asyncio.Event()
        vms.deps.shell_for = holding(vms.deps.shell_for, asked, release)

        async def executing() -> bool:
            return await placed_executing(context, vm)

        shell = source_shell(link)
        assert await executing() is False
        waiting = asyncio.ensure_future(version(shell))
        await asked.wait()
        assert await executing() is True
        release.set()
        assert await waiting == jobs.HELPER_VERSION
        assert await executing() is False

        job = "j-0123456789ab"
        spec = jobs.start_input("sleep 60", [], None)
        begun = await shell(jobs.start_argv(job, "/workspace", None), stdin=spec, timeout=10.0, limit=4096)
        assert begun.returncode == 0
        assert await executing() is True
        await vms.health_pass()
        assert await executing() is True
        world.helper.jobs[job].state = "exited"
        await vms.health_pass()
        assert await executing() is False
        world.helper.jobs[job].state = "running"
        await vms.health_pass()
        assert await executing() is True
        world.helper_fail["list"] = jobs.ShellResult(0, b"no list", False)
        await vms.health_pass()
        assert await executing() is True  # an answer that cannot be read changes nothing
        assert await vms.stop(vm, reason="session_paused")
        assert await executing() is False
        await vms.health_pass()
        assert vms.placed_jobs == set()
        target.follow([])
        await over(target)
        await shell.close()

    world.run(body)


def test_a_job_of_an_own_work_vm_is_no_placed_one(world: World) -> None:
    """The health pass reads the job list of every VM; only one the hub placed here enters `placed_jobs`, as the jobs of
    an own VM have their records on this device."""

    async def body(vms: WorkVms) -> None:
        await vms.request(session(), {"cpus": 1})
        world.helper.jobs["j-0123456789ab"] = Job(command="sleep")
        await vms.health_pass()
        assert "list" in [command for _vm, command in world.shell_calls]
        assert vms.placed_jobs == set()

    world.run(body)


def test_a_role_outside_the_contract_names_no_assignment() -> None:
    row = SimpleNamespace(id="wvm-0a1b2c3d", scope="other", image="work-1")
    vms = SimpleNamespace(executing=lambda _vm: True, ci_checks={})
    assert metrics_workvm.assignment_of(vms, row) is None  # type: ignore[arg-type]
    bad_image = SimpleNamespace(id="wvm-0a1b2c3d", scope="task", image="-bad image")
    assert metrics_workvm.assignment_of(vms, bad_image) == {"role": "task", "executing": True}  # type: ignore[arg-type]


def test_a_check_names_its_id_name_and_head_only() -> None:
    """No repository, number, command or output leaves the device with the assignment."""
    owner = Owner(*(["01a297b9-6b0c-7b36-b403-a67728f1f0e7"] * 4))
    spec = Spec("light", "make secret-command", ".", 2, 600)
    head = (
        ("AGENT_CI_REPOSITORY", "DFXswiss/agent"),
        ("AGENT_CI_PULL_REQUEST", "1888"),
        ("AGENT_CI_HEAD_SHA", SHA),
        ("AGENT_CI_BASE_REF", "develop"),
    )
    found = Check("ck-0123456789ab", "key", owner, spec, Path("/nowhere"), head)
    assert assignment_of(found) == {"check_id": "ck-0123456789ab", "check": "light", "sha": SHA}
    older = Check("ck-0123456789ac", "key", owner, spec, Path("/nowhere"))
    assert assignment_of(older) == {"check_id": "ck-0123456789ac", "check": "light"}


def test_the_hub_names_the_assignment_in_its_device_state() -> None:
    assert work_cap.reports_assignment({"report_vm_assignment": True})
    assert not work_cap.reports_assignment({"report_vm_assignment": "true"})
    assert not work_cap.reports_assignment({})
    assert not work_cap.reports_assignment(None)


def test_the_assignment_matches_the_outbox_contract() -> None:
    def entry(vm: str, given: dict[str, Any] | None) -> WorkvmEntry:
        return WorkvmEntry(
            vm, SESSION, "running", None, None, 2 * GIB, None, 15 * GIB, 60, None, None, assignment=given
        )

    ci = {
        "role": "ci",
        "executing": True,
        "image": "work-2026.12.20",
        "ci": {"check_id": "ck-0123456789ab", "check": "light", "sha": SHA},
    }
    task = {"role": "task", "executing": False}
    samples = outbox.samples_of(
        snapshot(workvms=(entry("wvm-0a1b2c3d", ci), entry("wvm-0a1b2c3e", task), entry("wvm-0a1b2c3f", None))),
        DEVICE_ID,
        [],
    )
    assert SchemaSet(str(REPO / "contracts")).errors("outbox/metrics.json", {"samples": samples}) == []
    assert [sample.get("assignment") for sample in samples[-3:]] == [ci, task, None]
