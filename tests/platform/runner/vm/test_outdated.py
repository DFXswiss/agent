"""U-RUN-vm outdated VMs and goldens keep no disk in silence (`vm.outdated`, ADR-093 addendum PR-5895): a switch that
only the disk refuses completes, every hold of a stopped outdated VM ends or is reported after the hub's bound, a
refusal at a session start is logged once per change, and a retired golden older than the bound is reported. Lima is
the fake of `guests.py`, the store a real PostgreSQL database."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from agent_runner.errors import RunnerError
from agent_runner.vm import outdated, records
from agent_runner.vm.lifecycle import VmManager
from agent_runner.vm.records import VmRow
from tests.platform.runner import decided

from .guests import NOW, ORG, PREFIX, WG_A, WG_B, Harness
from .test_golden_switch import Checkpoints, outdated_stopped, upgrades

DAY = timedelta(days=1)


def named(harness: Harness, name: str) -> list[dict[str, Any]]:
    return [fields for line, fields in harness.logs if line == name]


def full_while_it_exists(harness: Harness, manager: VmManager, row: VmRow) -> None:
    """The device's disk holds no second VM: a new one fits only once the instance of `row` is gone."""
    manager.env.disk_free_mib = lambda: 0 if row.lima_name in harness.fake.instances else None


def wire(manager: VmManager, hook: Checkpoints) -> None:
    manager.retire = hook.retire()
    manager.golden_switch.hub_reads_status = True


# -- the disk ---------------------------------------------------------------------------------------------------------


def test_a_switch_only_the_disk_refuses_completes_and_its_golden_goes(harness: Harness) -> None:
    old = outdated_stopped(harness)
    harness.sql("UPDATE runner.golden SET state = 'retired' WHERE version = 'g1'")
    sessions = [harness.session(old.id, WG_A, "suspended") for _ in range(2)]

    async def body(manager: VmManager) -> tuple[list[str], list[str], VmRow]:
        wire(manager, Checkpoints(harness))
        full_while_it_exists(harness, manager, old)
        moved = await manager.golden_switch.run_pass()
        assert await records.live(manager.env.db) == []
        await manager.golden_cleanup.run_pass(now=True)
        removed = await manager.golden_cleanup.run_pass(now=True)
        # the sessions' next prompt names the VM they left (`prompts.resume`) and gets another one, where they are
        # restored from their checkpoints (`contexts.restore`, test_golden_switch_checkpoints.py)
        return moved, removed, await manager.ensure_vm(ORG, WG_A, prefer=[old.id])

    moved, removed, resumed = harness.run(body)
    assert (moved, removed) == ([old.id], ["g1"])
    assert {old.lima_name, f"{PREFIX}golden-g1"}.isdisjoint(harness.fake.instances)
    assert named(harness, "vm.golden_retired") == [
        {"vm_id": old.id, "golden_version": "g1", "reason": "disk", "sessions": 2}
    ]
    assert named(harness, "vm.golden_switch_failed") == []
    assert (resumed.golden_version, resumed.state) == ("g2", "running")
    rows = harness.sql("SELECT id::text AS id, vm_id, state FROM runner.session")
    assert {row["id"]: (row["vm_id"], row["state"]) for row in rows} == dict.fromkeys(sessions, (old.id, "suspended"))
    assert harness.sql("SELECT * FROM runner.golden_switch_hold") == []


def test_a_start_only_the_disk_refuses_makes_its_vm_in_the_room_of_the_old_one(harness: Harness) -> None:
    old = outdated_stopped(harness)
    harness.session(old.id, WG_A, "suspended")
    order: list[str] = []
    harness.fake.hook = lambda argv: order.append(argv[0]) if argv[0] in ("clone", "delete") else None

    async def body(manager: VmManager) -> VmRow:
        wire(manager, Checkpoints(harness))
        full_while_it_exists(harness, manager, old)
        return await manager.ensure_vm(ORG, WG_A, prefer=[])

    new = harness.run(body)
    assert (new.golden_version, new.state, order) == ("g2", "running", ["delete", "clone"])
    assert [row["id"] for row in harness.live()] == [new.id]
    # recorded and reported like every switch: the restore says so, and a choice that named the old VM moves along
    assert harness.sql("SELECT old_vm_id, new_vm_id FROM runner.golden_switch") == [
        {"old_vm_id": old.id, "new_vm_id": new.id}
    ]
    gone = [event for event in harness.events if event["vm_id"] == old.id and event["state"] == "deleted"]
    assert [event.get("replaced_by") for event in gone] == [None, new.id]
    assert named(harness, "vm.golden_deleted_first") == [{"vm_id": old.id, "golden_version": "g1", "reason": "disk"}]
    assert named(harness, "vm.golden_replaced") == [{"vm_id": old.id, "golden_version": "g2"}]
    assert named(harness, "vm.golden_replace_failed") == []


def test_a_start_that_fails_in_the_freed_room_never_restarts_the_deleted_vm(harness: Harness) -> None:
    old = outdated_stopped(harness)
    harness.session(old.id, WG_A, "suspended")
    started: list[str] = []
    failing = [True]

    def broken(argv: list[str]) -> None:
        if argv[0] == "start":
            started.append(argv[-1])
            if failing[0]:
                harness.fake.fail["start"] = (1, "", "boom\n")

    harness.fake.hook = broken

    async def body(manager: VmManager) -> VmRow:
        wire(manager, Checkpoints(harness))
        full_while_it_exists(harness, manager, old)
        with pytest.raises(RunnerError) as failed:
            await manager.ensure_vm(ORG, WG_A, prefer=[])
        assert failed.value.code == "vm_start_failed"
        failing[0] = False
        return await manager.ensure_vm(ORG, WG_A, prefer=[])  # the next attempt needs no replacement any more

    new = harness.run(body)
    assert old.lima_name not in started
    assert (new.golden_version, new.state) == ("g2", "running")
    assert [row["id"] for row in harness.live()] == [new.id]


def test_a_refused_slot_is_recorded_as_a_refusal(harness: Harness) -> None:
    old = outdated_stopped(harness)
    harness.session(old.id, WG_A, "suspended")
    harness.physical_mib = 32768 + 8400  # one slot, taken by a working session of the other workgroup

    async def body(manager: VmManager) -> str | None:
        wire(manager, Checkpoints(harness))
        other = await manager.ensure_vm(ORG, WG_B)
        harness.session(other.id, WG_B, "working")
        golden = await records.ready_golden(manager.env.db)
        with pytest.raises(RunnerError) as refused:
            await manager._from_stopped(old, golden, cpus=4)
        assert refused.value.code == "capacity_exhausted"
        return refused.value.name

    reason = harness.run(body)
    assert [fields["reason"] for fields in named(harness, "vm.golden_replace_failed")] == [reason]
    assert named(harness, "vm.golden_replaced") == []
    assert old.id in [row["id"] for row in harness.live()]


def test_a_held_vm_is_not_deleted_for_the_disk(harness: Harness) -> None:
    old = outdated_stopped(harness)
    hook = Checkpoints(harness)
    hook.reasons[harness.session(old.id, WG_A, "suspended")] = "workspace_incomplete"

    async def body(manager: VmManager) -> list[str]:
        wire(manager, hook)
        full_while_it_exists(harness, manager, old)
        moved = await manager.golden_switch.run_pass()
        with pytest.raises(RunnerError):
            await manager.ensure_vm(ORG, WG_A)  # passed over as `golden`, and no room for another one
        return moved

    assert harness.run(body) == []
    assert [row["id"] for row in harness.live()] == [old.id]


@pytest.mark.parametrize("disk", [False, True])
def test_a_vm_handled_as_unhealthy_is_not_deleted_before_its_sessions_are_reported(
    harness: Harness, disk: bool
) -> None:
    """The handling reports the sessions that ran in the VM before and after it (`handles_unhealthy`); it may begin
    while the switch holds the VM. Every deletion of the switch waits for its end, with and without room on the disk."""
    old = outdated_stopped(harness)
    harness.session(old.id, WG_A, "suspended")

    async def body(manager: VmManager) -> tuple[list[str], list[str], list[str]]:
        wire(manager, Checkpoints(harness))
        if disk:
            full_while_it_exists(harness, manager, old)
        manager._in_handling.add(old.id)
        before = await manager.golden_switch.run_pass()
        manager._in_handling.clear()
        make = manager._successor

        async def meanwhile(*args: Any, **kwargs: Any) -> VmRow:
            manager._in_handling.add(old.id)  # the VM was found unhealthy while its successor is made
            return await make(*args, **kwargs)

        manager._successor = meanwhile  # type: ignore[method-assign]
        during = await manager.golden_switch.run_pass()
        assert old.id in [row.id for row in await records.live(manager.env.db)]
        manager._successor = make  # type: ignore[method-assign]
        manager._in_handling.clear()
        harness.now += timedelta(minutes=5)
        return before, during, await manager.golden_switch.run_pass()

    assert harness.run(body) == ([], [], [old.id])
    assert [fields["reason"] for fields in named(harness, "vm.golden_switch_failed")] == ["switch_failed"]
    assert [row["golden_version"] for row in harness.live()] == ([] if disk else ["g2"])  # no second successor


def test_a_start_deletes_no_vm_handled_as_unhealthy_for_its_room(harness: Harness) -> None:
    old = outdated_stopped(harness)
    harness.session(old.id, WG_A, "suspended")

    async def body(manager: VmManager) -> str:
        wire(manager, Checkpoints(harness))
        full_while_it_exists(harness, manager, old)
        golden = await records.ready_golden(manager.env.db)
        assert golden is not None
        manager._in_handling.add(old.id)
        with pytest.raises(RunnerError) as refused:
            await manager.replacement(golden, old, replaced_by=True)
        return refused.value.code

    assert harness.run(body) == "vm_start_failed"
    assert [(row["id"], row["state"]) for row in harness.live()] == [(old.id, "stopped")]


# -- the log of a refused replacement ------------------------------------------------------------------------------


def test_a_repeated_refusal_is_logged_once_per_change_and_never_as_replaced(harness: Harness) -> None:
    old = outdated_stopped(harness)
    causes = ["turn", "turn", "memory", "memory", "turn"]

    async def body(manager: VmManager) -> None:
        golden = await records.ready_golden(manager.env.db)
        left = iter(causes)

        async def refused(*_args: Any, **_kwargs: Any) -> VmRow:
            raise RunnerError("capacity_exhausted", next(left))

        manager.replacement = refused  # type: ignore[method-assign]
        for _ in causes:
            with pytest.raises(RunnerError):
                await manager._from_stopped(old, golden, cpus=4)

    harness.run(body)
    assert [fields["reason"] for fields in named(harness, "vm.golden_replace_failed")] == ["turn", "memory", "turn"]
    assert named(harness, "vm.golden_replaced") == []


# -- the bound -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "reason",
    [
        "workspace_incomplete",
        "checkpoint_due",
        "checkpoint_missing",
        "checkpoint_impossible",
        "session_active",
        "subagent",
    ],
)
def test_what_still_holds_a_vm_after_the_bound_is_reported_once_and_kept(harness: Harness, reason: str) -> None:
    old = outdated_stopped(harness)
    hook = Checkpoints(harness)
    session = harness.session(old.id, WG_A, "working" if reason in {"session_active", "subagent"} else "suspended")
    if reason == "subagent":
        harness.sql("UPDATE runner.session SET depth = 1 WHERE id = %s", (session,))
    elif reason != "session_active":
        hook.reasons[session] = reason

    async def body(manager: VmManager) -> tuple[int, dict[str, int], dict[str, int]]:
        wire(manager, hook)
        await manager.golden_switch.run_pass()
        harness.now = NOW + DAY - timedelta(minutes=1)
        await manager.golden_switch.run_pass()
        early = len(named(harness, "alert vm_outdated_held"))
        before = await outdated.counts(manager.env.db, harness.now)
        for hours in (24, 25, 50):
            harness.now = NOW + timedelta(hours=hours)
            await manager.golden_switch.run_pass()
        return early, before, await outdated.counts(manager.env.db, harness.now)

    early, before, after = harness.run(body)
    assert (early, before, after) == (0, {"vm": 0, "golden": 0}, {"vm": 1, "golden": 0})
    assert named(harness, "alert vm_outdated_held") == [
        {
            "vm_id": old.id,
            "wg_id": WG_A,
            "golden_version": "g1",
            "holds": reason,
            "sessions": 1,
            "since": "2026-11-21T12:00:00.000Z",
        }
    ]
    assert [(row["id"], row["state"]) for row in harness.live()] == [(old.id, "stopped")]


def test_a_vm_that_waits_for_memory_is_reported_at_the_bound_and_kept(harness: Harness) -> None:
    old = outdated_stopped(harness)
    harness.session(old.id, WG_A, "suspended")
    harness.physical_mib = 32768 + 8400  # one slot

    async def body(manager: VmManager) -> tuple[list[str], list[str]]:
        wire(manager, Checkpoints(harness))
        await manager.ensure_vm(ORG, WG_B)  # takes it; no other workgroup's VM is stopped for a switch
        first = await manager.golden_switch.run_pass()
        harness.now += DAY
        return first, await manager.golden_switch.run_pass()

    assert harness.run(body) == ([], [])
    assert [fields["reason"] for fields in named(harness, "vm.golden_switch_failed")] == ["capacity", "capacity"]
    assert named(harness, "vm.golden_retired") == []
    assert [fields["holds"] for fields in named(harness, "alert vm_outdated_held")] == ["capacity"]
    assert sorted(row["wg_id"] for row in harness.live()) == sorted([WG_A, WG_B])


@pytest.mark.parametrize(
    ("code", "name", "reason"),
    [("capacity_exhausted", "memory", "capacity"), ("vm_start_failed", None, "switch_failed")],
)
def test_the_age_of_a_hold_survives_its_retries(harness: Harness, code: str, name: str | None, reason: str) -> None:
    """Each retry first reports `switching`, which names no hold: its time must not start again with that, or no such
    hold would ever get as old as the bound of `agent-runner doctor` and the hub's storage notice."""
    old = outdated_stopped(harness)
    harness.session(old.id, WG_A, "suspended")
    attempts = 0

    async def body(manager: VmManager) -> None:
        wire(manager, Checkpoints(harness))

        async def refused(*_args: Any, **_kwargs: Any) -> VmRow:
            nonlocal attempts
            attempts += 1
            raise RunnerError(code, name)

        manager.replacement = refused  # type: ignore[method-assign]
        for hour in range(26):
            harness.now = NOW + timedelta(hours=hour)
            await manager.golden_switch.run_pass()

    harness.run(body)
    assert attempts > 20
    reported = [status for status in upgrades(harness, old.id) if status["state"] == "waiting"]
    first = "2026-11-21T12:00:00.000Z"
    assert len(reported) > 20
    assert all(status["holds"] == [{"reason": reason, "since": first}] for status in reported)
    assert harness.sql("SELECT reason, since FROM runner.golden_switch_hold") == [{"reason": reason, "since": NOW}]
    [alert] = named(harness, "alert vm_outdated_held")
    assert (alert["holds"], alert["since"]) == (reason, first)


@pytest.mark.parametrize("known", [True, False])
def test_an_outdated_vm_set_aside_is_reported_at_the_bound_and_never_touched(harness: Harness, known: bool) -> None:
    """HOT-34 keeps its disk for the analysis, and with it its golden: both are reported. Its status goes only to a hub
    that knows the hold `set_aside`, since an older one refuses the whole report."""
    old = outdated_stopped(harness)
    harness.session(old.id, WG_A, "suspended")
    harness.sql("UPDATE runner.golden SET state = 'retired' WHERE version = 'g1'")
    touched: list[str] = []
    harness.fake.hook = lambda argv: touched.append(argv[0]) if argv[0] in ("start", "delete") else None

    async def body(manager: VmManager) -> dict[str, int]:
        wire(manager, Checkpoints(harness))
        manager.golden_switch.hub_reads_aside = known
        await records.mark_broken(manager.env.db, old.id, "lima_timeout", manager.env.now())
        for hours in (0, 23, 24, 48):
            harness.now = NOW + timedelta(hours=hours)
            await manager.golden_switch.run_pass()
            await manager.golden_cleanup.run_pass(now=True)
        return await outdated.counts(manager.env.db, harness.now)

    assert harness.run(body) == {"vm": 1, "golden": 1}
    assert touched == []
    assert [(row["id"], row["state"]) for row in harness.live()] == [(old.id, "stopped")]
    [alert] = named(harness, "alert vm_outdated_held")
    first = "2026-11-21T12:00:00.000Z"
    assert (alert["vm_id"], alert["holds"], alert["since"]) == (old.id, "set_aside", first)
    assert [fields["version"] for fields in named(harness, "alert golden_retired_held")] == ["g1"]
    assert [status["holds"] for status in upgrades(harness, old.id)] == (
        [[{"reason": "set_aside", "since": first}]] if known else []
    )


def test_the_time_survives_a_restart_and_starts_again_once_the_vm_ran_for_its_sessions(harness: Harness) -> None:
    old = outdated_stopped(harness)
    session = harness.session(old.id, WG_A, "working")

    def one_pass() -> list[dict[str, Any]]:
        async def body(manager: VmManager) -> None:
            wire(manager, Checkpoints(harness))
            await manager.golden_switch.run_pass()

        harness.run(body, reconcile=False)
        return harness.sql("SELECT kind, name, since FROM runner.outdated_since")

    assert one_pass() == [{"kind": "vm", "name": old.id, "since": NOW}]
    harness.now += timedelta(hours=3)
    assert one_pass() == [{"kind": "vm", "name": old.id, "since": NOW}]
    harness.sql("UPDATE runner.vm SET state = 'running' WHERE id = %s", (old.id,))
    assert one_pass() == []
    harness.sql("UPDATE runner.vm SET state = 'stopped' WHERE id = %s", (old.id,))
    assert one_pass() == [{"kind": "vm", "name": old.id, "since": harness.now}]
    harness.sql("UPDATE runner.session SET state = 'stopped' WHERE id = %s", (session,))
    one_pass()  # retired: nothing holds it
    assert one_pass() == []


def test_without_the_hubs_bound_nothing_is_overdue(harness: Harness) -> None:
    decided.install(None, base={key: value for key, value in decided.PLATFORM.items() if key != outdated.BOUND_FIELD})
    old = outdated_stopped(harness)
    harness.session(old.id, WG_A, "working")

    async def body(manager: VmManager) -> dict[str, int]:
        wire(manager, Checkpoints(harness))
        await manager.golden_switch.run_pass()
        harness.now += 30 * DAY
        await manager.golden_switch.run_pass()
        return await outdated.counts(manager.env.db, harness.now)

    assert harness.run(body) == {"vm": 0, "golden": 0}
    assert named(harness, "alert vm_outdated_held") == []


def test_a_retired_golden_kept_longer_than_the_bound_is_reported_with_the_vms_that_keep_it(harness: Harness) -> None:
    old = outdated_stopped(harness)
    harness.sql("UPDATE runner.golden SET state = 'retired' WHERE version = 'g1'")

    async def body(manager: VmManager) -> tuple[dict[str, int], dict[str, int]]:
        db = manager.env.db
        await manager.golden_cleanup.run_pass(now=True)
        harness.now += DAY
        await manager.golden_cleanup.run_pass(now=True)
        await manager.golden_cleanup.run_pass(now=True)
        held = await outdated.counts(db, harness.now)
        row = await records.get(db, old.id)
        assert row is not None
        await manager.env.delete(row)
        await manager.golden_cleanup.run_pass(now=True)
        await manager.golden_cleanup.run_pass(now=True)
        return held, await outdated.counts(db, harness.now)

    assert harness.run(body) == ({"vm": 0, "golden": 1}, {"vm": 0, "golden": 0})
    assert named(harness, "alert golden_retired_held") == [
        {"version": "g1", "vms": old.id, "since": "2026-11-21T12:00:00.000Z"}
    ]
    assert harness.sql("SELECT * FROM runner.outdated_since") == []
