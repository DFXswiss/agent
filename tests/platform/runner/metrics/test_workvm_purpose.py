"""The purpose of a work VM in its samples (ADR-1836 section 4): `work`, `test_run` or `ci` by the VM's scope, named
only while the hub takes it (`report_vm_purpose`), and one sample of state `deleted` for a test or CI VM that ended
between two rounds - a run shorter than the sampling interval is known as well."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_guest.schema import SchemaSet
from agent_runner.metrics import outbox
from agent_runner.metrics import vm as metrics_vm
from agent_runner.metrics.workvm import ENDED, GIB, WorkvmEntry, entries
from agent_runner.store.migrate import migrate
from agent_runner.workvm import records
from agent_runner.workvm.manager import CI_SCOPE, RUN_SCOPE, WorkVms
from agent_runner.workvm.service import install

from ..workvm.kit import SESSION, START, World, session
from .test_sinks import DEVICE_ID, snapshot

REPO = Path(__file__).parents[4]


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    assert migrate(runner_dsn).status == "applied"

    async def host_values(_tools: Any, _instances: Any) -> dict[str, Any]:
        return {}

    monkeypatch.setattr(metrics_vm, "host_values", host_values)
    return World(dsn=runner_dsn, tmp=tmp_path)


def by_id(found: tuple[WorkvmEntry, ...]) -> dict[str, tuple[str, str | None, int | None]]:
    return {entry.workvm_id: (entry.state, entry.purpose, entry.cpus) for entry in found}


def test_each_work_vm_names_its_purpose_while_the_hub_takes_it(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[Any, ...]:
        context = SimpleNamespace()
        install(context, vms)
        work = (await vms.request(session(), {"cpus": 1}))["workvm_id"]
        test = (await vms.obtain(session(), scope=RUN_SCOPE, cpus=4)).id
        check = (await vms.obtain(session(), scope=CI_SCOPE, cpus=2)).id
        quiet = await entries(context, None, START, print)  # type: ignore[arg-type]
        vms.deps.reports_purpose = lambda: True
        named = await entries(context, None, START + timedelta(minutes=1), print)  # type: ignore[arg-type]
        return work, test, check, quiet, named

    work, test, check, quiet, named = world.run(body)
    assert {entry.purpose for entry in quiet} == {None}  # an older hub never gets the field
    # the purpose holds whatever the state (the kit's two slots park the idle task VM for the third VM)
    assert {vm_id: found[1:] for vm_id, found in by_id(named).items()} == {
        work: ("work", 1),
        test: ("test_run", 4),
        check: ("ci", 2),
    }


def test_a_test_vm_that_ended_between_two_rounds_gets_one_sample(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[str, str, tuple[WorkvmEntry, ...], tuple[WorkvmEntry, ...]]:
        context = SimpleNamespace()
        install(context, vms)
        vms.deps.reports_purpose = lambda: True
        await entries(context, None, START, print)  # type: ignore[arg-type]
        world.now = START + timedelta(seconds=5)
        short = await vms.obtain(session(), scope=RUN_SCOPE, cpus=8)
        work = await vms.obtain(session(), scope="task", cpus=1)
        await vms.delete(short, reason="run_ended")
        await vms.delete(work, reason="released")
        first = await entries(context, None, START + timedelta(seconds=30), print)  # type: ignore[arg-type]
        again = await entries(context, None, START + timedelta(seconds=60), print)  # type: ignore[arg-type]
        return short.id, work.id, first, again

    short, _work, first, again = world.run(body)
    assert by_id(first) == {short: (ENDED, "test_run", 8)}  # an ordinary VM that ended is no test VM
    assert again == ()  # once, not at every round


def test_the_purpose_and_the_ended_sample_match_the_outbox_contract() -> None:
    running = WorkvmEntry(
        "wvm-0a1b2c3d",
        SESSION,
        "running",
        None,
        None,
        8 * GIB,
        None,
        60 * GIB,
        60,
        None,
        None,
        cpus=4,
        purpose="test_run",
    )
    ended = WorkvmEntry(
        "wvm-0a1b2c3e", SESSION, ENDED, None, None, 4 * GIB, None, 30 * GIB, None, None, None, cpus=2, purpose="ci"
    )
    plain = WorkvmEntry("wvm-0a1b2c3f", SESSION, "running", None, None, 2 * GIB, None, 15 * GIB, 60, None, None)
    samples = outbox.samples_of(snapshot(workvms=(running, ended, plain)), DEVICE_ID, [])
    assert SchemaSet(str(REPO / "contracts")).errors("outbox/metrics.json", {"samples": samples}) == []
    assert [sample.get("purpose") for sample in samples[-3:]] == ["test_run", "ci", None]
    assert samples[-2]["state"] == ENDED


def test_ended_rows_are_read_by_scope_and_time(world: World) -> None:
    async def body(vms: WorkVms) -> list[str]:
        vm = await vms.obtain(session(), scope=RUN_SCOPE, cpus=2)
        await vms.delete(vm, reason="run_ended")
        found, cut = await records.ended_since(vms.deps.db, START - timedelta(seconds=1), ["run", "ci"])
        assert cut is None
        later = await records.ended_since(vms.deps.db, world.now + timedelta(seconds=1), ["run", "ci"])
        assert later == ([], None)
        return [row.id for row in found]

    assert len(world.run(body)) == 1


def test_a_cut_round_goes_on_from_the_last_vm_it_reported(world: World) -> None:
    """Review 1 of #1836: more ended test VMs than one round reports are reported over the next rounds, none lost."""

    async def body(vms: WorkVms) -> tuple[list[str], list[str], list[str]]:
        made = []
        for second in range(3):
            world.now = START + timedelta(seconds=second + 1)
            vm = await vms.obtain(session(), scope=RUN_SCOPE, cpus=1)
            await vms.delete(vm, reason="run_ended")
            made.append(vm.id)
        first, cut = await records.ended_since(vms.deps.db, START, ["run"], limit=2)
        assert cut is not None
        rest, again = await records.ended_since(vms.deps.db, cut, ["run"], limit=2)
        assert again is None
        return made, [row.id for row in first], [row.id for row in rest]

    made, first, rest = world.run(body)
    assert first + rest == made
