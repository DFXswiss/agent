"""The purpose of a work VM in its samples (ADR-1836 section 4): `work`, `test_run` or `ci` by the VM's scope, named
only while the hub takes it (`report_vm_purpose`), and one sample of state `deleted` for every work VM whose deletion
the runner confirmed, a login VM excepted (task 01a297b9) - a test run shorter than the sampling interval is known as
well, and an ordinary work VM leaves the overviews at once."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_guest.schema import SchemaSet
from agent_runner.metrics import outbox
from agent_runner.metrics import vm as metrics_vm
from agent_runner.metrics.workvm import ENDED, ENDED_FIRST, GIB, WorkvmEntry, entries
from agent_runner.store.migrate import migrate
from agent_runner.workvm import records
from agent_runner.workvm.manager import CI_SCOPE, LOGIN_SCOPE, RUN_SCOPE, WorkVms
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


def test_every_work_vm_that_ended_between_two_rounds_gets_one_sample(world: World) -> None:
    """Task 01a297b9: an ordinary work VM whose deletion the runner confirmed gets the one `deleted` sample as well
    (purpose `work`, so the hub records no test VM), so the platform overview drops it at once."""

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

    short, work, first, again = world.run(body)
    assert by_id(first) == {short: (ENDED, "test_run", 8), work: (ENDED, "work", 1)}
    assert again == ()  # once, not at every round


def test_only_a_confirmed_deletion_gets_the_ended_sample(world: World) -> None:
    """A VM whose deletion failed (`deleting`, the sweep tries again), a stopped and a running VM are sampled with
    their state and never reported `deleted`; the failed one gets its `deleted` sample once the sweep deleted it."""

    async def body(vms: WorkVms) -> tuple[dict[str, Any], ...]:
        context = SimpleNamespace()
        install(context, vms)
        vms.deps.reports_purpose = lambda: True
        await entries(context, None, START, print)  # type: ignore[arg-type]
        world.now = START + timedelta(seconds=5)
        failing = await vms.obtain(session(), scope="task", cpus=1)
        running = await vms.obtain(session(), scope="session", cpus=1)
        world.fail.add("delete")
        assert not await vms.delete(failing, reason="released")
        world.fail.discard("delete")
        held = await entries(context, None, START + timedelta(seconds=30), print)  # type: ignore[arg-type]
        world.now = START + timedelta(seconds=40)
        assert await vms.sweep() == 1
        swept = await entries(context, None, START + timedelta(seconds=60), print)  # type: ignore[arg-type]
        return by_id(held), by_id(swept), {"failing": failing.id, "running": running.id}

    held, swept, ids = world.run(body)
    assert held[ids["failing"]][0] == "deleting"
    assert held[ids["running"]][0] == "running"
    assert ENDED not in {state for state, _, _ in held.values()}
    assert swept[ids["failing"]] == (ENDED, "work", 1)
    assert swept[ids["running"]][0] == "running"


def test_a_restarted_sampler_reports_again_within_the_hub_grace_only(world: World) -> None:
    """A new process (no `ended_through`) looks back `ENDED_FIRST`, the hub's 15-minute grace: a VM deleted 14
    minutes before is reported again (the hub keeps the newest sample, so a repetition changes nothing there), one
    deleted 16 minutes before - already out of the hub's window - is not."""

    async def body(vms: WorkVms) -> tuple[str, str, tuple[WorkvmEntry, ...]]:
        old = await vms.obtain(session(), scope="task", cpus=1)
        await vms.delete(old, reason="released")
        world.now = START + timedelta(minutes=2)
        recent = await vms.obtain(session(), scope="task", cpus=1)
        await vms.delete(recent, reason="released")
        context = SimpleNamespace()
        install(context, vms)
        vms.deps.reports_purpose = lambda: True
        first = await entries(context, None, START + timedelta(minutes=16), print)  # type: ignore[arg-type]
        return old.id, recent.id, first

    _old, recent, first = world.run(body)
    assert timedelta(minutes=15) == ENDED_FIRST
    assert by_id(first) == {recent: (ENDED, "work", 1)}


def test_an_older_hub_gets_no_ended_sample(world: World) -> None:
    """While the hub does not take the purpose (`report_vm_purpose`), no `deleted` sample is sent: a VM drops out
    after the hub's grace as before."""

    async def body(vms: WorkVms) -> tuple[WorkvmEntry, ...]:
        context = SimpleNamespace()
        install(context, vms)
        vm = await vms.obtain(session(), scope="task", cpus=1)
        await vms.delete(vm, reason="released")
        return await entries(context, None, START + timedelta(seconds=30), print)  # type: ignore[arg-type]

    assert world.run(body) == ()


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
    async def body(vms: WorkVms) -> tuple[set[str], set[str], set[str]]:
        vm = await vms.obtain(session(), scope=RUN_SCOPE, cpus=2)
        await vms.delete(vm, reason="run_ended")
        work = await vms.obtain(session(), scope="task", cpus=1)
        await vms.delete(work, reason="released")
        every, cut = await records.ended_since(vms.deps.db, START - timedelta(seconds=1))
        assert cut is None
        later = await records.ended_since(vms.deps.db, world.now + timedelta(seconds=1))
        assert later == ([], None)
        without, _ = await records.ended_since(vms.deps.db, START - timedelta(seconds=1), ["task"])
        return {row.id for row in every}, {row.id for row in without}, {vm.id, work.id}

    every, without, made = world.run(body)
    assert every == made  # every scope
    assert len(without) == 1  # the excluded scope left out
    assert without < made


def test_a_cut_round_goes_on_from_the_last_vm_it_reported(world: World) -> None:
    """Review 1 of #1836: more ended test VMs than one round reports are reported over the next rounds, none lost."""

    async def body(vms: WorkVms) -> tuple[list[str], list[str], list[str]]:
        made = []
        for second in range(3):
            world.now = START + timedelta(seconds=second + 1)
            vm = await vms.obtain(session(), scope=RUN_SCOPE, cpus=1)
            await vms.delete(vm, reason="run_ended")
            made.append(vm.id)
        first, cut = await records.ended_since(vms.deps.db, START, limit=2)
        assert cut is not None
        rest, again = await records.ended_since(vms.deps.db, cut, limit=2)
        assert again is None
        return made, [row.id for row in first], [row.id for row in rest]

    made, first, rest = world.run(body)
    assert first + rest == made


def test_a_sampling_round_that_is_cut_goes_on_at_the_next_round(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #1887: `_ended` itself keeps the cut time (`ended_through`) when a round reports only the oldest
    ended VMs, and the next round reports the rest - none lost, none twice."""
    original = records.ended_since

    async def small(db: Any, since: Any, excluded: Any = (), limit: int = 2) -> Any:
        return await original(db, since, excluded, limit=2)

    monkeypatch.setattr(records, "ended_since", small)

    async def body(vms: WorkVms) -> tuple[list[str], list[str], list[str], Any, list[Any]]:
        context = SimpleNamespace()
        install(context, vms)
        vms.deps.reports_purpose = lambda: True
        made = []
        for second in range(3):
            world.now = START + timedelta(seconds=second + 1)
            vm = await vms.obtain(session(), scope="task", cpus=1)
            await vms.delete(vm, reason="released")
            made.append(vm.id)
        first = await entries(context, None, START + timedelta(seconds=30), print)  # type: ignore[arg-type]
        through = vms.ended_through
        second_round = await entries(context, None, START + timedelta(seconds=60), print)  # type: ignore[arg-type]
        return made, [e.workvm_id for e in first], [e.workvm_id for e in second_round], through, [vms.ended_through]

    made, first, rest, through, after = world.run(body)
    assert first == made[:2]
    assert through == START + timedelta(seconds=2)  # the deletion time of the last one reported
    assert rest == made[2:]
    assert after == [START + timedelta(seconds=60)]


def test_an_ended_login_vm_gets_no_sample(world: World) -> None:
    """Review 1 of #1887: a login VM runs under a login request, no hub session; its `deleted` sample would make the
    hub refuse the whole metrics item, so its end is never sampled."""

    async def body(vms: WorkVms) -> tuple[WorkvmEntry, ...]:
        context = SimpleNamespace()
        install(context, vms)
        vms.deps.reports_purpose = lambda: True
        vm = await vms.obtain(session(), scope="task", cpus=1)
        await vms.delete(vm, reason="released")
        async with vms.deps.db.connection() as conn:
            # a login VM's row (migration 0039_login_vms): its own `session_id`, the login request
            await conn.execute(
                "UPDATE runner.workvm SET scope = %s, session_id = requested_by, delete_reason = 'login_ended'"
                " WHERE id = %s",
                (LOGIN_SCOPE, vm.id),
            )
        return await entries(context, None, START + timedelta(seconds=30), print)  # type: ignore[arg-type]

    assert world.run(body) == ()
