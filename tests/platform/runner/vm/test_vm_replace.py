"""U-RUN-vm HOT-38: a workgroup VM whose instance is missing is deleted and, when a session of it waits, rebuilt from
the newest golden instead of being probed, flushed and "stopped" in a loop (`VmManager._lost`, `rebuild_pass`), and an
operator replaces a VM on purpose (`agent-runner vm replace`, `replace_pass`): checkpoints, stop, a stopped fresh VM
only for paused sessions (ADR-093 addendum of 2026-12-22) - never while a session works.

Lima is the fake of `guests.py` with real guest control processes, the store a real PostgreSQL database; the command
runs end to end through `run_cli` like `test_pool_cli.py`."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from agent_runner.cli import run_cli
from agent_runner.store.cluster import ClusterTools
from agent_runner.vm.lifecycle import UNHEALTHY_LIMIT, VmManager
from agent_runner.vm.lima import Lima, LimaNotFound
from agent_runner.vm.records import VmRow

from .conftest import STATE_ENV, FakeLimactl, install_binary
from .guests import ORG, WG_A, WG_B, Harness
from .test_golden_switch import Checkpoints, child_of, upgrades
from .test_lifecycle import settings, stop_vm_of


def running_vm(harness: Harness, wg: str = WG_A) -> VmRow:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    row: VmRow = harness.run(lambda manager: manager.ensure_vm(ORG, wg))
    return row


def lose(harness: Harness, row: VmRow) -> None:
    """The instance goes away outside the runner (moved aside by hand): its guest stops answering, Lima knows it no
    more."""
    assert harness.fake.farm is not None
    harness.fake.farm.halt(row.lima_name)
    harness.fake.instances.pop(row.lima_name)


# -- a missing instance -------------------------------------------------------------------------------------------


def test_a_missing_instance_is_deleted_once_and_rebuilt_from_the_newest_golden(harness: Harness) -> None:
    old = running_vm(harness)
    paused = harness.session(old.id, WG_A, "suspended")
    lose(harness, old)

    async def body(manager: VmManager) -> tuple[list[str], VmRow]:
        manager._reconciled.set()  # a daemon that runs: the startup reconciliation was before the instance went
        for _ in range(UNHEALTHY_LIMIT * 4):  # long after the first round of failed probes
            await manager.health_pass()
        made = await manager.rebuild_pass()
        # the session continues on the workgroup's new VM from its checkpoint at its next prompt (`prompts.resume`)
        chosen = await manager.ensure_vm(ORG, WG_A, prefer=[old.id])
        return made, chosen

    made, chosen = harness.run(body, reconcile=False)
    assert [line[0] for line in harness.logs].count("vm.instance_missing") == 1  # no loop
    assert "vm.unhealthy_restart" not in [line[0] for line in harness.logs]  # gone: rebuilt, never restarted
    assert harness.unreachable == []  # its sessions are not failed `guest_unreachable` (`on_lost` instead)
    [new] = made
    assert chosen.id == new
    assert chosen.golden_version == "g1"
    assert harness.sql("SELECT old_vm_id, new_vm_id FROM runner.golden_switch") == [
        {"old_vm_id": old.id, "new_vm_id": new}
    ]
    assert {(row["id"], row["state"]) for row in harness.vms()} == {(old.id, "deleted"), (new, "running")}
    assert harness.sql("SELECT vm_id FROM runner.session WHERE id = %s", (paused,)) == [{"vm_id": old.id}]
    assert ("vm.rebuilt", {"vm_id": old.id, "new_vm_id": new, "golden_version": "g1"}) in harness.logs


def test_a_rebuild_waits_for_a_golden_and_a_free_slot(harness: Harness) -> None:
    old = running_vm(harness)
    harness.session(old.id, WG_A, "suspended")  # it waits to continue
    harness.physical_mib = 32768 + 2 * 8400  # two slots (each VM with its host share)
    harness.run(lambda manager: manager.ensure_vm(ORG, WG_B))  # takes the other one
    lose(harness, old)

    async def body(manager: VmManager) -> tuple[list[str], list[str], list[str]]:
        manager._reconciled.set()  # a daemon that runs (see above)
        for _ in range(UNHEALTHY_LIMIT):
            await manager.health_pass()
        harness.sql("UPDATE runner.golden SET state = 'retired'")
        no_golden = await manager.rebuild_pass()
        harness.sql("UPDATE runner.golden SET state = 'ready'")
        # one slot is free again (the lost VM's), but another workgroup took it meanwhile
        await manager.ensure_vm(ORG, "01930002-0000-7000-8000-00000000000c")
        no_slot = await manager.rebuild_pass()
        harness.sql("UPDATE runner.vm SET state = 'deleted' WHERE wg_id = '01930002-0000-7000-8000-00000000000c'")
        return no_golden, no_slot, await manager.rebuild_pass()

    no_golden, no_slot, made = harness.run(body, reconcile=False)
    assert (no_golden, no_slot) == ([], [])
    assert ("vm.rebuild_waiting", {"vm_id": old.id, "code": "capacity_exhausted"}) in harness.logs
    assert len(made) == 1


def test_a_lost_vm_without_a_session_that_waits_is_not_rebuilt(harness: Harness) -> None:
    """ADR-093 addendum of 2026-12-22: no running VM for nobody - the workgroup's next session start makes its VM."""
    old = running_vm(harness)
    harness.session(old.id, WG_A, "stopped")  # ended: it waits for nothing
    lose(harness, old)

    async def body(manager: VmManager) -> tuple[list[str], VmRow]:
        manager._reconciled.set()  # a daemon that runs (see above)
        for _ in range(UNHEALTHY_LIMIT):
            await manager.health_pass()
        made = await manager.rebuild_pass()
        again = await manager.rebuild_pass()  # forgotten: nothing is made later either
        assert again == []
        return made, await manager.ensure_vm(ORG, WG_A)

    made, fresh = harness.run(body, reconcile=False)
    assert made == []
    assert ("vm.rebuild_unneeded", {"vm_id": old.id}) in harness.logs
    assert harness.sql("SELECT * FROM runner.golden_switch") == []
    assert [(row["id"], row["state"]) for row in harness.live()] == [(fresh.id, "running")]


def test_a_vm_of_a_test_task_is_not_rebuilt_and_a_stop_without_instance_never_loops(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    task = "01930003-0000-7000-8000-000000000001"
    own: VmRow = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, dedicated=task))
    lose(harness, own)

    async def body(manager: VmManager) -> tuple[str, VmRow | None, list[str]]:
        code = ""
        try:
            await manager.stop_vm(own.id)  # e.g. the idle stop
        except LimaNotFound as missing:
            code = missing.code
        again = await manager.stop_vm(own.id)  # deleted: nothing to stop, no second round
        return code, again, await manager.rebuild_pass()

    code, again, made = harness.run(body, reconcile=False)
    assert (code, again, made) == ("lima_instance_missing", None, [])  # its task gets a fresh VM of its own anyway
    assert [row["state"] for row in harness.vms() if row["id"] == own.id] == ["deleted"]


def test_a_failing_limactl_is_no_missing_instance_and_a_vm_deleted_meanwhile_is_left(harness: Harness) -> None:
    old = running_vm(harness)

    async def body(manager: VmManager) -> None:
        manager._reconciled.set()
        # `limactl list` fails: nothing says the instance is gone - the probe's restart path as before
        harness.fake.fail["list"] = (1, "", "boom\n")
        assert await manager._gone(old) is False
        # the instance is gone, but the VM was deleted by another task meanwhile: nothing more to do
        lose(harness, old)
        harness.sql("UPDATE runner.vm SET state = 'deleted' WHERE id = %s", (old.id,))
        await manager._unhealthy(old)

    harness.run(body, reconcile=False)
    assert "vm.instance_missing" not in [line[0] for line in harness.logs]
    assert harness.unreachable == []


# -- the periodic search among the stopped VMs (ADR-093 addendum PR-4761) ---------------------------------------------


def missing(harness: Harness, *steps: Callable[[VmManager], Any]) -> list[list[str]]:
    """One `missing_pass` of a daemon that runs, and one more after each of `steps`; what each pass found."""

    async def body(manager: VmManager) -> list[list[str]]:
        manager._reconciled.set()
        found = [await manager.missing_pass()]
        for step in steps:
            step(manager)
            found.append(await manager.missing_pass())
        return found

    made: list[list[str]] = harness.run(body, reconcile=False)
    return made


def names(harness: Harness) -> list[str]:
    return [line[0] for line in harness.logs]


def listings(harness: Harness) -> int:
    """The listings of all instances so far; a look at one instance names it."""
    return [argv for argv, _timeout in harness.fake.calls].count(["list", "--json"])


def test_a_stopped_vm_whose_instance_is_gone_is_marked_deleted_without_a_restart(harness: Harness) -> None:
    old = stop_vm_of(harness_with_golden(harness))
    kept = stop_vm_of(harness, WG_B)
    harness.fake.instances.pop(old.lima_name)
    before = listings(harness)

    assert missing(harness) == [[old.id]]
    assert listings(harness) == before + 1  # one listing of all instances per pass, however many VMs are stopped
    assert {row["id"]: row["state"] for row in harness.vms()} == {old.id: "deleted", kept.id: "stopped"}
    assert names(harness).count("vm.instance_missing") == 1
    assert harness.unreachable == []
    assert missing(harness) == [[]]  # found once


@pytest.mark.parametrize("waits", [True, False])
def test_a_stopped_vm_found_missing_is_rebuilt_only_for_a_session_that_waits(harness: Harness, waits: bool) -> None:
    old = stop_vm_of(harness_with_golden(harness))
    harness.session(old.id, WG_A, "suspended" if waits else "stopped")
    harness.fake.instances.pop(old.lima_name)

    async def body(manager: VmManager) -> tuple[list[str], list[str]]:
        manager._reconciled.set()
        return await manager.missing_pass(), await manager.rebuild_pass()

    found, made = harness.run(body, reconcile=False)
    assert found == [old.id]
    assert len(made) == int(waits)
    assert ("vm.rebuild_unneeded" in names(harness)) is not waits


def test_a_failed_or_implausible_listing_deletes_nothing(harness: Harness) -> None:
    old = stop_vm_of(harness_with_golden(harness))
    kept = dict(harness.fake.instances)

    def fails(_manager: VmManager) -> None:
        harness.fake.fail["list"] = (1, "", "boom\n")

    def empty(_manager: VmManager) -> None:
        harness.fake.fail.pop("list", None)
        harness.fake.instances.clear()

    def foreign(_manager: VmManager) -> None:
        harness.fake.add("somebody-elses")  # another Lima home: none of the runner's own names

    def back(_manager: VmManager) -> None:
        harness.fake.instances.update(kept)

    assert missing(harness, fails, empty, foreign, back) == [[], [], [], [], []]
    assert [(row["id"], row["state"]) for row in harness.live()] == [(old.id, "stopped")]
    assert "vm.instance_missing" not in names(harness)
    assert names(harness).count("vm.listing_failed") == 1
    assert names(harness).count("vm.listing_implausible") == 1  # said once, not every minute


def test_a_vm_somebody_works_on_waits_for_the_next_pass(harness: Harness) -> None:
    old = stop_vm_of(harness_with_golden(harness))
    harness.fake.instances.pop(old.lima_name)

    async def body(manager: VmManager) -> tuple[list[str], list[str]]:
        manager._reconciled.set()
        async with manager.claims.alone(WG_A, old.id, "stop", shared=False, wait=False) as mine:
            assert mine
            busy = await manager.missing_pass()
        return busy, await manager.missing_pass()

    assert harness.run(body, reconcile=False) == ([], [old.id])


def after_the_listing(monkeypatch: pytest.MonkeyPatch, step: Callable[[], None]) -> list[int]:
    """Run `step` once, directly after the pass listed all instances and before it judges a VM; the listings so far."""
    real = Lima.list
    seen: list[int] = []

    def listed(self: Lima) -> Any:
        found = real(self)
        seen.append(1)
        if len(seen) == 1:
            step()
        return found

    monkeypatch.setattr(Lima, "list", listed)
    return seen


@pytest.mark.parametrize("case", ["shutdown", "running", "deleted", "row_gone", "reappeared", "lookup_failed"])
def test_what_changes_after_the_listing_of_a_pass_deletes_nothing(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """Review 2 of #4761: the listing names the instance of a stopped VM no more, and before the VM counts as gone the
    daemon shuts down, somebody started or deleted the VM, the instance is back, or the second look at it fails. The
    pass deletes no row, reports nothing missing and loses no instance; once nothing is in its way, a later pass still
    finds a VM whose instance really is gone."""
    old = stop_vm_of(harness_with_golden(harness))
    kept = harness.fake.instances.pop(old.lima_name)
    state: dict[str, Any] = {}

    def step() -> None:
        if case == "shutdown":
            state["manager"].env.stopping = lambda: True
        elif case in ("running", "deleted"):
            harness.sql("UPDATE runner.vm SET state = %s WHERE id = %s", (case, old.id))
        elif case == "row_gone":
            harness.sql("DELETE FROM runner.vm WHERE id = %s", (old.id,))
        elif case == "reappeared":
            harness.fake.instances[old.lima_name] = kept
        elif case == "lookup_failed":
            harness.fake.fail["list"] = (1, "", "boom\n")  # the look at the one instance, which follows the listing

    async def body(manager: VmManager) -> tuple[list[str], list[str]]:
        manager._reconciled.set()
        state["manager"] = manager
        seen = after_the_listing(monkeypatch, step)
        first = await manager.missing_pass()
        assert seen == [1]
        rows = {row["id"]: row["state"] for row in harness.vms()}
        assert rows == {
            "running": {old.id: "running"},
            "deleted": {old.id: "deleted"},
            "row_gone": {},
        }.get(case, {old.id: "stopped"})
        assert "vm.instance_missing" not in names(harness)
        assert harness.unreachable == []
        assert manager._rebuild == {}
        assert "delete" not in harness.fake.ops()
        assert ("list" in harness.fake.fail) is False  # the failing look was the pass's own second one
        manager.env.stopping = lambda: False
        return first, await manager.missing_pass()

    first, later = harness.run(body, reconcile=False)
    assert first == []
    # a pass without anything in its way: only the VM that is still stopped without an instance is found
    assert later == ([old.id] if case in ("shutdown", "lookup_failed") else [])
    if case == "reappeared":
        assert old.lima_name in harness.fake.instances
        assert [(row["id"], row["state"]) for row in harness.live()] == [(old.id, "stopped")]


def test_without_a_stopped_workgroup_vm_nothing_is_listed(harness: Harness) -> None:
    running_vm(harness)
    calls = harness.fake.ops().count("list")
    assert missing(harness) == [[]]
    assert harness.fake.ops().count("list") == calls


# -- `agent-runner vm replace` --------------------------------------------------------------------------------------


def request(harness: Harness, vm_id: str) -> None:
    harness.sql(
        "INSERT INTO runner.vm_replace_request (vm_id, requested_at) VALUES (%s, %s)",
        (vm_id, datetime(2026, 11, 30, 15, 20, tzinfo=UTC)),
    )


def replace(harness: Harness, hook: Checkpoints) -> list[str]:
    async def body(manager: VmManager) -> list[str]:
        manager.retire = hook.retire()
        manager.golden_switch.hub_reads_status = True
        return await manager.replace_pass()

    return harness.run(body)


def test_an_operator_replaces_a_vm_with_checkpoints_never_while_a_session_works(harness: Harness) -> None:
    old = running_vm(harness)
    working = harness.session(old.id, WG_A, "working")
    idle = harness.session(old.id, WG_A, "idle")
    hook = Checkpoints(harness)
    hook.pausable.add(idle)
    request(harness, old.id)

    assert replace(harness, hook) == []  # a session works: nothing happens
    assert (hook.paused, hook.flushed) == ([], [])
    assert [(row["id"], row["state"]) for row in harness.live()] == [(old.id, "running")]
    assert harness.sql("SELECT vm_id FROM runner.vm_replace_request") == [{"vm_id": old.id}]

    harness.sql("UPDATE runner.session SET state = 'suspended' WHERE id = %s", (working,))
    assert replace(harness, hook) == [old.id]
    assert hook.paused == [[idle]]
    [new] = harness.live()
    # the final checkpoints, then the stop; the new VM is left stopped until a paused session resumes there
    assert hook.flushed == [(old.id, "running"), (new["id"], "running")]
    assert (new["golden_version"], new["state"]) == ("g1", "stopped")
    assert harness.sql("SELECT * FROM runner.vm_replace_request") == []
    assert upgrades(harness, old.id) == []  # no "new version waits" for a VM on the newest golden
    assert ("vm.replaced", {"vm_id": old.id}) in harness.logs


def test_an_operator_replace_of_a_vm_without_sessions_deletes_it_without_a_new_vm(harness: Harness) -> None:
    old = running_vm(harness)
    hook = Checkpoints(harness)
    request(harness, old.id)

    assert replace(harness, hook) == [old.id]
    assert hook.flushed == [(old.id, "running")]  # stopped with its final checkpoints first, as before
    assert harness.live() == []  # no VM made for nobody
    assert harness.sql("SELECT * FROM runner.golden_switch") == []
    assert harness.sql("SELECT * FROM runner.vm_replace_request") == []
    assert ("vm.golden_retired", {"vm_id": old.id, "golden_version": "g1"}) in harness.logs
    assert ("vm.replaced", {"vm_id": old.id}) in harness.logs


def test_a_request_for_a_vm_that_is_gone_ends_and_one_without_golden_waits(harness: Harness) -> None:
    stopped = stop_vm_of(harness_with_golden(harness))
    request(harness, "vm-0000dead")
    request(harness, stopped.id)
    harness.sql("UPDATE runner.golden SET state = 'retired'")
    assert replace(harness, Checkpoints(harness)) == []
    assert ("vm.replace_ended", {"vm_id": "vm-0000dead"}) in harness.logs
    assert harness.sql("SELECT vm_id FROM runner.vm_replace_request") == [{"vm_id": stopped.id}]

    async def stopping(manager: VmManager) -> list[str]:
        manager.env.stopping = lambda: True
        return await manager.replace_pass()

    assert harness.run(stopping) == []


def test_a_requested_replacement_of_a_stopped_vm_ends_resting_children_and_waits_for_a_working_one(
    harness: Harness,
) -> None:
    stopped = stop_vm_of(harness_with_golden(harness))
    parent = harness.session(stopped.id, WG_A, "suspended")
    resting = child_of(harness, stopped.id, parent)
    working = child_of(harness, stopped.id, parent, "working")
    hook = Checkpoints(harness)
    request(harness, stopped.id)

    assert replace(harness, hook) == []  # a child works: the request waits, nothing is ended for nothing
    assert hook.released == []
    assert harness.sql("SELECT vm_id FROM runner.vm_replace_request") == [{"vm_id": stopped.id}]

    harness.sql("UPDATE runner.session SET state = 'suspended' WHERE id = %s", (working,))
    calls = len(harness.fake.ops())
    assert replace(harness, hook) == [stopped.id]
    assert hook.released == [sorted([resting, working])]
    ops = harness.fake.ops()[calls:]
    assert ops.count("start") == 1  # only the new VM starts
    assert ops.index("start") > ops.index("clone")
    [new] = harness.live()
    assert hook.flushed == [(new["id"], "running")]  # the stopped VM never ran again for it; the new one stopped
    assert (new["golden_version"], new["state"]) == ("g1", "stopped")
    assert harness.sql("SELECT * FROM runner.vm_replace_request") == []
    assert ("vm.replaced", {"vm_id": stopped.id}) in harness.logs


def harness_with_golden(harness: Harness) -> Harness:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    return harness


# -- the command ----------------------------------------------------------------------------------------------------


@pytest.fixture
def command(
    make_host: Callable[..., Any], store_dsn: str, runner_home: Path, tmp_path: Path
) -> Callable[..., tuple[int, str, str]]:
    fake = FakeLimactl(lima_dir=tmp_path / "lima")
    state = tmp_path / "limactl.json"
    install_binary(tmp_path / "bin")

    def call(*argv: str, exists: bool = True) -> tuple[int, str, str]:
        fake.save(state)
        tools = ClusterTools(
            ensure=lambda path: "postgresql://unused",
            stop=lambda path: None,
            create_database=lambda admin, name: store_dsn,
            exists=lambda path: exists,
        )
        values = {
            "AGENT_RUNNER_HOME": str(runner_home),
            "AGENT_RUNNER_VM_PREFIX": "wp-cli-",
            "PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin",
            STATE_ENV: str(state),
        }
        captured = make_host(values, cluster=tools)
        code = run_cli(["vm", "replace", *argv], captured.host)
        return code, captured.stdout.getvalue(), captured.stderr.getvalue()

    return call


def test_the_command_stores_the_request_and_says_what_waits(command: Any, store_dsn: str) -> None:
    import psycopg  # noqa: PLC0415

    def sql(query: str, *params: object) -> list[tuple[Any, ...]]:
        with psycopg.connect(store_dsn, autocommit=True) as conn:
            cursor = conn.execute(query, params or None)
            return list(cursor.fetchall()) if cursor.description else []

    sql(
        "INSERT INTO runner.vm (id, lima_name, golden_version, wg_id, org_id, state, control_token_hash, cpus,"
        " memory_mib, created_at, dedicated_task_id) VALUES"
        " ('vm-0000000a', 'wp-cli-arp-0000000a', 'g1', %s, %s, 'running', 'x', 4, 8192, now(), NULL),"
        " ('vm-0000000b', 'wp-cli-arp-0000000b', 'g1', NULL, NULL, 'pool', 'x', 4, 8192, now(), NULL),"
        " ('vm-0000000c', 'wp-cli-arp-0000000c', 'g1', %s, %s, 'running', 'x', 4, 8192, now(), %s)",
        WG_A, ORG, WG_A, ORG, "01930003-0000-7000-8000-000000000001",
    )  # fmt: skip
    for state in ("working", "idle", "suspended", "stopped"):
        sql(
            "INSERT INTO runner.session (id, task_id, org_id, wg_id, vm_id, state, created_at)"
            " VALUES (gen_random_uuid(), gen_random_uuid(), %s, %s, 'vm-0000000a', %s, now())",
            ORG, WG_A, state,
        )  # fmt: skip
    code, out, err = command("vm-0000000a")
    assert (code, err) == (0, "")
    assert out == "runner.vm.replace vm_id=vm-0000000a state=requested working=1 paused=2\n"
    assert command("vm-0000000a")[0] == 0  # asked again: one request, the newer time
    assert sql("SELECT vm_id FROM runner.vm_replace_request") == [("vm-0000000a",)]
    for vm_id in ("vm-0000000b", "vm-0000000c", "vm-0000ffff"):
        code, _, err = command(vm_id)
        assert (code, err) == (1, f"runner.error code=vm_not_replaceable name={vm_id}\n")
    assert command("nope")[2] == "runner.error code=vm_id_invalid\n"
    assert command("vm-0000000a", exists=False)[2] == "runner.error code=store_unavailable\n"
