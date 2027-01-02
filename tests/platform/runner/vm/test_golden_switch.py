"""U-RUN-vm golden switch (`vm.golden_switch`, ADR-093, KOR-70): an outdated workgroup VM moves to the newest golden
once every session on it is a paused main session with a complete checkpoint; anything else holds it, visibly, and
nothing is deleted before the new VM exists (it is left stopped, and a VM without paused sessions gets none: ADR-093
addendum of 2026-12-22) - unless only the disk is short (`test_outdated.py`, PR-5895)."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.errors import RunnerError
from agent_runner.reconcile.engine import Run
from agent_runner.vm import reconcile as vm_reconcile
from agent_runner.vm import records, tasks
from agent_runner.vm.extensions import Retire, RetireHook, retire_hooks
from agent_runner.vm.golden_switch import judge, request_times, retry_delay, vm_ids
from agent_runner.vm.lifecycle import VmManager
from agent_runner.vm.records import VmRow

from .guests import GOLDEN, NOW, ORG, WG_A, WG_B, Harness
from .test_lifecycle import settings, stop_vm_of


class Checkpoints:
    """A retire hook whose `checkpoints` answers `reasons` (session -> reason, missing: vouched) and whose `flush`
    applies `after_flush` (the final checkpoints of a stop)."""

    def __init__(self, harness: Harness) -> None:
        self.harness = harness
        self.reasons: dict[str, str | None] = {}
        self.after_flush: dict[str, str | None] = {}
        self.flushed: list[tuple[str, str]] = []
        self.asked: list[list[str]] = []
        self.times: dict[str, datetime | None] = {}
        self.pausable: set[str] = set()
        self.paused: list[list[str]] = []
        self.kept: set[str] = set()
        self.released: list[list[str]] = []
        self.busy: set[str] = set()
        self.asked_rests: list[list[str]] = []

    async def rests(self, _context: Any, _row: VmRow, session_ids: list[str]) -> Mapping[str, bool]:
        """Every child rests but those in `busy` (the subagents area keeps them: a waiting prompt, an instruction)."""
        self.asked_rests.append(list(session_ids))
        return {sid: sid not in self.busy for sid in session_ids}

    async def release(self, _context: Any, _row: VmRow, session_ids: list[str]) -> Mapping[str, bool]:
        """The resting children not in `kept` become stopped (the end of the subagents area)."""
        self.released.append(list(session_ids))
        for sid in session_ids:
            if sid not in self.kept:
                self.harness.sql("UPDATE runner.session SET state = 'stopped' WHERE id = %s", (sid,))
        return {sid: sid not in self.kept for sid in session_ids}

    async def pause(self, _context: Any, _row: VmRow, session_ids: list[str]) -> Mapping[str, bool]:
        """The idle sessions of `pausable` become suspended (the guest's suspend of the prompts area)."""
        self.paused.append(list(session_ids))
        for sid in session_ids:
            if sid in self.pausable:
                self.harness.sql("UPDATE runner.session SET state = 'suspended' WHERE id = %s", (sid,))
        return {sid: sid in self.pausable for sid in session_ids}

    async def flush(self, _context: Any, row: VmRow) -> None:
        state = self.harness.sql("SELECT state FROM runner.vm WHERE id = %s", (row.id,))[0]["state"]
        self.flushed.append((row.id, state))
        self.reasons.update(self.after_flush)

    async def pending(self, _context: Any, _row: VmRow) -> bool:
        return False

    async def checkpoints(self, _context: Any, _row: VmRow, session_ids: list[str]) -> Mapping[str, str | None]:
        self.asked.append(list(session_ids))
        return {sid: self.reasons.get(sid) for sid in session_ids}

    async def fallbacks(self, _context: Any, _row: VmRow, session_ids: list[str]) -> Mapping[str, datetime | None]:
        return {sid: self.times[sid] for sid in session_ids if sid in self.times}

    def retire(self) -> Retire:
        hook = RetireHook(
            "test.ckpt",
            self.flush,
            self.pending,
            self.checkpoints,
            self.fallbacks,
            self.pause,
            self.release,
            self.rests,
        )
        return Retire("ctx", [hook])


def outdated_stopped(harness: Harness, wg: str = WG_A) -> VmRow:
    """A stopped VM of the workgroup on golden `g1` while `g2` is the newest ready golden."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    stopped: VmRow = stop_vm_of(harness, wg)
    harness.add_golden("g2", minute=5)
    return stopped


def run_pass(harness: Harness, hook: Checkpoints, *, hub: bool = True, before: Any = None) -> Any:
    async def body(manager: VmManager) -> Any:
        manager.retire = hook.retire()
        manager.golden_switch.hub_reads_status = hub
        if before is not None:
            await before(manager)
        return await manager.golden_switch.run_pass()

    return harness.run(body)


def failing_starts(harness: Harness) -> list[bool]:
    """Every `limactl start` fails while the returned flag is set (a new VM never becomes ready)."""
    failing = [True]

    def broken(argv: list[str]) -> None:
        if argv[0] == "start" and failing[0]:
            harness.fake.fail["start"] = (1, "", "boom\n")

    harness.fake.hook = broken
    return failing


def upgrades(harness: Harness, vm_id: str) -> list[Any]:
    return [event["upgrade"] for event in harness.events if event["vm_id"] == vm_id and "upgrade" in event]


def successor_stopped(harness: Harness, old_id: str) -> tuple[str, str]:
    """The flush of the stop of the successor of `old_id`: the switch leaves it stopped (ADR-093 addendum of
    2026-12-22), with the retire hooks run like at every stop."""
    [row] = harness.sql("SELECT new_vm_id FROM runner.golden_switch WHERE old_vm_id = %s", (old_id,))
    return (row["new_vm_id"], "running")


# -- the switch ---------------------------------------------------------------------------------------------------


def test_a_stopped_vm_with_paused_checkpointed_sessions_moves_and_the_new_vm_exists_before_the_old_goes(
    harness: Harness,
) -> None:
    old = outdated_stopped(harness)
    first = harness.session(old.id, WG_A, "suspended")
    second = harness.session(old.id, WG_A, "suspended")
    harness.session(old.id, WG_A, "stopped")  # ended sessions never hold
    hook = Checkpoints(harness)
    order: list[str] = []
    harness.fake.hook = lambda argv: order.append(argv[0]) if argv[0] in ("clone", "delete") else None

    assert run_pass(harness, hook) == [old.id]

    live = harness.live()
    # left stopped: no session runs before its next prompt, whose resume restarts it (addendum of 2026-12-22)
    assert [(row["golden_version"], row["state"]) for row in live] == [("g2", "stopped")]
    new_id = live[0]["id"]
    assert order.index("clone") < order.index("delete")  # nothing deleted before the new VM exists
    assert harness.sql("SELECT old_vm_id, new_vm_id, golden_version FROM runner.golden_switch") == [
        {"old_vm_id": old.id, "new_vm_id": new_id, "golden_version": "g2"}
    ]
    deleted = [event for event in harness.events if event["vm_id"] == old.id and event["state"] == "deleted"]
    assert deleted[-1]["replaced_by"] == new_id
    switching = upgrades(harness, old.id)[-1]
    assert switching["state"] == "switching"
    assert switching["golden_version"] == "g2"
    assert switching["golden_built_at"] == "2026-11-21T12:05:00.000Z"
    assert switching["holds"] == []
    assert switching["sessions"] == sorted([first, second])
    assert ("vm.golden_switched", {"vm_id": old.id, "new_vm_id": new_id, "golden_version": "g2", "sessions": 2}) in (
        harness.logs
    )
    # the sessions keep their VM: their next prompt restores them elsewhere
    assert {row["vm_id"] for row in harness.sql("SELECT vm_id FROM runner.session")} == {old.id}
    assert harness.sql("SELECT * FROM runner.golden_switch_hold") == []


def test_a_running_vm_is_stopped_with_its_final_checkpoints_first(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    row: VmRow = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A))
    harness.add_golden("g2", minute=5)
    paused = harness.session(row.id, WG_A, "suspended")
    hook = Checkpoints(harness)
    hook.reasons[paused] = "checkpoint_due"  # the stop takes it
    hook.after_flush[paused] = None

    assert run_pass(harness, hook) == [row.id]
    assert hook.flushed == [(row.id, "running"), successor_stopped(harness, row.id)]
    assert [item["golden_version"] for item in harness.live()] == ["g2"]


def test_a_hold_found_after_the_final_checkpoints_leaves_the_vm_stopped_as_it_is(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    row: VmRow = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A))
    harness.add_golden("g2", minute=5)
    paused = harness.session(row.id, WG_A, "suspended")
    hook = Checkpoints(harness)
    hook.after_flush[paused] = "workspace_incomplete"

    assert run_pass(harness, hook) == []
    assert [(item["id"], item["state"], item["golden_version"]) for item in harness.live()] == [
        (row.id, "stopped", GOLDEN)
    ]
    status = upgrades(harness, row.id)[-1]
    assert status["state"] == "waiting"
    assert status["holds"] == [
        {"reason": "workspace_incomplete", "session_id": paused, "since": "2026-11-21T12:00:00.000Z"}
    ]


@pytest.mark.parametrize(
    ("state", "depth", "reason"),
    [("working", 0, "session_active"), ("idle", 0, "session_active"), ("suspended", 1, "subagent")],
)
def test_sessions_that_are_not_paused_main_sessions_hold_the_vm(
    harness: Harness, state: str, depth: int, reason: str
) -> None:
    old = outdated_stopped(harness)
    holder = harness.session(old.id, WG_A, state)
    harness.sql("UPDATE runner.session SET depth = %s WHERE id = %s", (depth, holder))
    paused = harness.session(old.id, WG_A, "suspended")
    hook = Checkpoints(harness)
    hook.busy.add(holder)  # a child of no known parent, and no word of the hub that the parent rests
    calls = len(harness.fake.ops())

    assert run_pass(harness, hook) == []
    assert [item["id"] for item in harness.live()] == [old.id]
    status = upgrades(harness, old.id)[-1]
    assert status["holds"] == [{"reason": reason, "session_id": holder, "since": "2026-11-21T12:00:00.000Z"}]
    assert status["sessions"] == [paused]
    assert "start" not in harness.fake.ops()[calls:]  # a held VM is never started for a refresh


def test_the_status_is_sent_once_per_change_and_since_survives_a_restart(harness: Harness) -> None:
    old = outdated_stopped(harness)
    holder = harness.session(old.id, WG_A, "working")
    hook = Checkpoints(harness)
    run_pass(harness, hook)
    harness.now += timedelta(minutes=7)
    run_pass(harness, hook)  # a new daemon: it sends the status again, with the time first seen
    statuses = upgrades(harness, old.id)
    assert len(statuses) == 2
    assert statuses[0] == statuses[1]
    assert statuses[1]["holds"][0]["since"] == "2026-11-21T12:00:00.000Z"

    async def twice(manager: VmManager) -> None:
        manager.retire = hook.retire()
        manager.golden_switch.hub_reads_status = True
        await manager.golden_switch.run_pass()
        await manager.golden_switch.run_pass()

    harness.run(twice)
    assert len(upgrades(harness, old.id)) == 3  # one per daemon, nothing new within one
    harness.sql("UPDATE runner.session SET state = 'stopped' WHERE id = %s", (holder,))
    run_pass(harness, hook)
    assert harness.sql("SELECT * FROM runner.golden_switch_hold") == []


def test_an_older_hub_gets_neither_status_nor_successor(harness: Harness) -> None:
    old = outdated_stopped(harness)
    harness.session(old.id, WG_A, "suspended")
    assert run_pass(harness, Checkpoints(harness), hub=False) == [old.id]
    assert upgrades(harness, old.id) == []
    assert all("replaced_by" not in event for event in harness.events)


def test_a_vm_that_is_current_again_reports_null(harness: Harness) -> None:
    old = outdated_stopped(harness)
    harness.session(old.id, WG_A, "working")
    hook = Checkpoints(harness)

    async def body(manager: VmManager) -> None:
        manager.retire = hook.retire()
        manager.golden_switch.hub_reads_status = True
        await manager.golden_switch.run_pass()
        harness.sql("UPDATE runner.golden SET state = 'retired' WHERE version = 'g2'")
        await manager.golden_switch.run_pass()
        await manager.golden_switch.run_pass()

    harness.run(body)
    assert [None if status is None else status["state"] for status in upgrades(harness, old.id)] == ["waiting", None]


def test_without_a_ready_golden_nothing_moves(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    stopped = stop_vm_of(harness)
    harness.sql("UPDATE runner.golden SET state = 'retired'")
    assert run_pass(harness, Checkpoints(harness)) == []
    assert [item["id"] for item in harness.live()] == [stopped.id]
    assert upgrades(harness, stopped.id) == []


# -- refresh, capacity, failures and requests ---------------------------------------------------------------------


def test_a_stopped_vm_with_an_unknown_checkpoint_is_started_to_take_a_fresh_one(harness: Harness) -> None:
    old = outdated_stopped(harness)
    paused = harness.session(old.id, WG_A, "suspended")
    hook = Checkpoints(harness)
    hook.reasons[paused] = "checkpoint_missing"
    hook.after_flush[paused] = None

    assert run_pass(harness, hook) == [old.id]
    assert ("vm.golden_refresh", {"vm_id": old.id, "attempt": 1}) in harness.logs
    assert hook.flushed == [(old.id, "running"), successor_stopped(harness, old.id)]


def test_a_refresh_that_does_not_help_waits_for_its_backoff(harness: Harness) -> None:
    old = outdated_stopped(harness)
    paused = harness.session(old.id, WG_A, "suspended")
    hook = Checkpoints(harness)
    hook.reasons[paused] = "checkpoint_missing"

    async def body(manager: VmManager) -> list[str]:
        manager.retire = hook.retire()
        manager.golden_switch.hub_reads_status = True
        await manager.golden_switch.run_pass()  # started, flushed, still missing: stopped again
        await manager.golden_switch.run_pass()  # within the backoff: nothing
        harness.now += timedelta(seconds=retry_delay(1) + 1)
        return await manager.golden_switch.run_pass()  # the second attempt

    assert harness.run(body) == []
    assert [line for line in harness.logs if line[0] == "vm.golden_refresh"] == [
        ("vm.golden_refresh", {"vm_id": old.id, "attempt": 1}),
        ("vm.golden_refresh", {"vm_id": old.id, "attempt": 2}),
    ]
    assert [item["state"] for item in harness.live()] == ["stopped"]


def test_no_other_workgroups_vm_is_stopped_for_a_refresh(harness: Harness) -> None:
    old = outdated_stopped(harness)
    paused = harness.session(old.id, WG_A, "suspended")
    harness.physical_mib = 32768 + 8400  # one slot

    async def other(manager: VmManager) -> None:
        await manager.ensure_vm(ORG, WG_B)  # takes the only slot, idle at once
        harness.now += timedelta(hours=2)

    hook = Checkpoints(harness)
    hook.reasons[paused] = "checkpoint_due"
    assert run_pass(harness, hook, before=other) == []
    status = upgrades(harness, old.id)[-1]
    assert [hold["reason"] for hold in status["holds"]] == ["checkpoint_due", "capacity"]
    assert sorted(item["state"] for item in harness.live()) == ["running", "stopped"]


def test_no_free_slot_for_the_new_vm_is_capacity_and_deletes_nothing(harness: Harness) -> None:
    old = outdated_stopped(harness)
    harness.session(old.id, WG_A, "suspended")
    harness.physical_mib = 32768 + 8400

    async def other(manager: VmManager) -> None:
        await manager.ensure_vm(ORG, WG_B)
        harness.now += timedelta(hours=2)

    assert run_pass(harness, Checkpoints(harness), before=other) == []
    assert old.id in [item["id"] for item in harness.live()]
    assert [hold["reason"] for hold in upgrades(harness, old.id)[-1]["holds"]] == ["capacity"]
    assert ("vm.golden_switch_failed", {"vm_id": old.id, "reason": "capacity", "code": "capacity_exhausted",
                                        "attempt": 1}) in harness.logs  # fmt: skip


def test_a_failed_clone_keeps_the_old_vm_and_a_request_tries_again_at_once(harness: Harness) -> None:
    old = outdated_stopped(harness)
    harness.session(old.id, WG_A, "suspended")
    hook = Checkpoints(harness)
    failing = failing_starts(harness)

    async def body(manager: VmManager) -> tuple[list[str], list[str], list[str]]:
        manager.retire = hook.retire()
        switch = manager.golden_switch
        switch.hub_reads_status = True
        failed = await switch.run_pass()
        waiting = await switch.run_pass()  # within the backoff
        failing[0] = False
        await switch.request([old.id, old.id])
        return failed, waiting, await switch.run_pass()

    failed, waiting, again = harness.run(body)
    assert (failed, waiting, again) == ([], [], [old.id])
    statuses = upgrades(harness, old.id)
    assert {"reason": "switch_failed", "since": "2026-11-21T12:00:00.000Z"} in statuses[-2]["holds"]
    assert [line[1]["reason"] for line in harness.logs if line[0] == "vm.golden_switch_failed"] == ["switch_failed"]


def test_requested_vms_go_first_and_a_request_no_longer_listed_ends(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    first: VmRow = stop_vm_of(harness, WG_A)
    second: VmRow = stop_vm_of(harness, WG_B)
    harness.add_golden("g2", minute=5)
    order: list[str] = []

    async def body(manager: VmManager) -> list[str]:
        manager.retire = Checkpoints(harness).retire()
        switch = manager.golden_switch
        await switch.request([max(first.id, second.id)])
        assert switch.requested == [max(first.id, second.id)]
        await switch.request([])
        assert switch.requested == []
        await switch.request([max(first.id, second.id)])
        found = await switch.run_pass()
        order.extend(found)
        return found

    assert sorted(harness.run(body)) == sorted([first.id, second.id])
    assert order[0] == max(first.id, second.id)


def test_a_vm_that_changed_meanwhile_and_a_stopping_daemon_are_left_alone(harness: Harness) -> None:
    old = outdated_stopped(harness)

    async def changed(manager: VmManager) -> bool:
        manager.retire = Checkpoints(harness).retire()
        golden = await records.ready_golden(manager.env.db)
        assert golden is not None
        harness.sql("UPDATE runner.vm SET state = 'stopping' WHERE id = %s", (old.id,))
        return await manager.golden_switch._visit(old, golden)

    assert harness.run(changed) is False

    async def stopping(manager: VmManager) -> list[str]:
        harness.sql("UPDATE runner.vm SET state = 'stopped' WHERE id = %s", (old.id,))
        manager.env.stopping = lambda: True
        return await manager.golden_switch.run_pass()

    assert harness.run(stopping) == []
    assert [item["id"] for item in harness.live()] == [old.id]


def test_a_lima_failure_while_stopping_is_a_failed_switch(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    row: VmRow = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A))
    harness.add_golden("g2", minute=5)
    harness.session(row.id, WG_A, "suspended")
    harness.fake.fail["stop"] = (1, "", "stop failed\n")
    assert run_pass(harness, Checkpoints(harness)) == []
    assert [item["state"] for item in harness.live()] == ["running"]
    assert [line[1]["reason"] for line in harness.logs if line[0] == "vm.golden_switch_failed"] == ["switch_failed"]


def test_an_unexpected_refusal_of_a_refresh_or_a_clone_is_a_failed_switch(harness: Harness) -> None:
    old = outdated_stopped(harness)
    paused = harness.session(old.id, WG_A, "suspended")
    hook = Checkpoints(harness)

    async def refused(*_args: Any, **_kwargs: Any) -> VmRow:
        raise RunnerError("vm_start_failed")

    async def body(manager: VmManager) -> list[str]:
        manager.retire = hook.retire()
        manager.golden_switch.hub_reads_status = True
        manager.replacement = refused  # type: ignore[method-assign]
        manager.restart_for_switch = refused  # type: ignore[method-assign]
        found = await manager.golden_switch.run_pass()  # the clone is refused
        hook.reasons[paused] = "checkpoint_due"
        await manager.golden_switch.request([old.id])
        return found + await manager.golden_switch.run_pass()  # the refresh is refused

    assert harness.run(body) == []
    assert [line[1]["code"] for line in harness.logs if line[0] == "vm.golden_switch_failed"] == [
        "vm_start_failed",
        "vm_start_failed",
    ]


# -- the start path (05-runner.md section 3.3 level 3) ------------------------------------------------------------


def test_a_start_replaces_a_stopped_vm_whose_paused_sessions_are_checkpointed(harness: Harness) -> None:
    old = outdated_stopped(harness)
    harness.session(old.id, WG_A, "suspended")
    hook = Checkpoints(harness)

    async def body(manager: VmManager) -> VmRow:
        manager.retire = hook.retire()
        return await manager.ensure_vm(ORG, WG_A)

    row = harness.run(body)
    assert row.golden_version == "g2"
    assert harness.sql("SELECT old_vm_id FROM runner.golden_switch") == [{"old_vm_id": old.id}]


def test_a_start_restarts_a_stopped_vm_whose_checkpoint_is_incomplete(harness: Harness) -> None:
    old = outdated_stopped(harness)
    paused = harness.session(old.id, WG_A, "suspended")
    hook = Checkpoints(harness)
    hook.reasons[paused] = "workspace_incomplete"

    async def body(manager: VmManager) -> VmRow:
        manager.retire = hook.retire()
        return await manager.ensure_vm(ORG, WG_A, prefer=[old.id])  # the start of its own session

    assert harness.run(body).id == old.id


def test_a_failed_clone_at_a_start_keeps_the_old_vm(harness: Harness) -> None:
    old = outdated_stopped(harness)
    failing_starts(harness)

    async def body(manager: VmManager) -> None:
        manager.retire = Checkpoints(harness).retire()
        await manager.ensure_vm(ORG, WG_A)

    with pytest.raises(RunnerError):
        harness.run(body)  # the new VM does not start, then the old one (restarted instead) does not either
    assert [item["id"] for item in harness.live()] == [old.id]
    assert ("vm.golden_replace_failed", {"vm_id": old.id, "code": "vm_start_failed", "reason": "none"}) in harness.logs


def test_a_failed_delete_reuses_the_recorded_successor(harness: Harness) -> None:
    old = outdated_stopped(harness)
    harness.session(old.id, WG_A, "suspended")
    hook = Checkpoints(harness)
    harness.fake.fail["delete"] = (1, "", "delete failed\n")

    async def body(manager: VmManager) -> tuple[list[str], list[str]]:
        manager.retire = hook.retire()
        switch = manager.golden_switch
        first = await switch.run_pass()
        [successor] = harness.sql("SELECT new_vm_id FROM runner.golden_switch")
        # left stopped by the switch (nothing to stop here): reused as it is, neither cloned again nor started
        assert await manager.stop_vm(successor["new_vm_id"]) is None
        await switch.request([old.id])
        return first, await switch.run_pass()

    first, second = harness.run(body)
    assert (first, second) == ([], [old.id])
    assert harness.fake.ops().count("clone") == 2  # the first VM of the workgroup and one successor, not two
    [switch_row] = harness.sql("SELECT new_vm_id FROM runner.golden_switch")
    assert [item["id"] for item in harness.live()] == [switch_row["new_vm_id"]]


def test_refreshes_end_after_a_few_attempts_until_a_request(harness: Harness) -> None:
    old = outdated_stopped(harness)
    paused = harness.session(old.id, WG_A, "suspended")
    hook = Checkpoints(harness)
    hook.reasons[paused] = "checkpoint_missing"  # e.g. dropped again and again

    async def body(manager: VmManager) -> None:
        manager.retire = hook.retire()
        for _ in range(6):
            await manager.golden_switch.run_pass()
            harness.now += timedelta(hours=2)
        await manager.golden_switch.request([old.id])
        await manager.golden_switch.run_pass()

    harness.run(body)
    attempts = [line[1]["attempt"] for line in harness.logs if line[0] == "vm.golden_refresh"]
    assert attempts == [1, 2, 3, 1]


# -- judge, the retire extension and helpers ----------------------------------------------------------------------


def test_judge_lists_holds_in_session_order(harness: Harness) -> None:
    old = outdated_stopped(harness)
    sessions = sorted(harness.session(old.id, WG_A, "suspended") for _ in range(3))
    hook = Checkpoints(harness)
    hook.reasons.update({sessions[0]: "checkpoint_due", sessions[2]: "checkpoint_missing"})

    async def body(manager: VmManager) -> Any:
        return await judge(manager.env, hook.retire(), old)

    verdict = harness.run(body)
    assert [(hold.reason, hold.session_id) for hold in verdict.holds] == [
        ("checkpoint_due", sessions[0]),
        ("checkpoint_missing", sessions[2]),
    ]
    assert verdict.sessions == tuple(sessions)


def test_retire_checkpoints_combines_hooks() -> None:
    logs: list[tuple[str, dict[str, Any]]] = []

    def hook(name: str, answer: Any) -> RetireHook:
        async def checkpoints(_context: Any, _row: Any, _ids: list[str]) -> Mapping[str, str | None]:
            if isinstance(answer, Exception):
                raise answer
            return dict(answer)

        async def flush(_context: Any, _row: Any) -> None:
            return None

        async def pending(_context: Any, _row: Any) -> bool:
            return False

        return RetireHook(name, flush, pending, checkpoints)

    row = VmRow(**{**_row_fields(), "id": "vm-0000000a"})
    hooks = [
        RetireHook("a.none", hook("x", {}).flush, hook("x", {}).pending),
        hook("b.boom", RuntimeError("boom")),
        hook("c.first", {"s1": "checkpoint_due", "s2": "checkpoint_due"}),
        hook("d.second", {"s1": None, "s2": "workspace_incomplete"}),
    ]
    retire = Retire("ctx", hooks, lambda name, fields: logs.append((name, fields)))
    found = asyncio.run(retire.checkpoints(row, ["s1", "s2", "s3"]))
    assert found == {"s1": None, "s2": "checkpoint_due", "s3": "checkpoint_missing"}
    assert logs == [("vm.retire_failed", {"vm_id": "vm-0000000a", "hook": "b.boom", "error": "RuntimeError"})]
    assert asyncio.run(Retire().checkpoints(row, ["s1"])) == {"s1": "checkpoint_missing"}


def _row_fields() -> dict[str, Any]:
    return {
        "id": "vm-00000001",
        "lima_name": "x",
        "golden_version": "g1",
        "wg_id": WG_A,
        "org_id": ORG,
        "state": "stopped",
        "control_token_hash": "0" * 64,
        "cpus": 4,
        "memory_mib": 8192,
        "created_at": datetime(2026, 11, 21, tzinfo=UTC),
        "assigned_at": None,
        "last_session_at": None,
    }


def test_a_non_callable_checkpoints_hook_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    async def flush(_context: Any, _row: Any) -> None:
        return None

    async def pending(_context: Any, _row: Any) -> bool:
        return False

    bad = RetireHook("x.bad", flush, pending, "nope")  # type: ignore[arg-type]
    monkeypatch.setattr("agent_runner.vm.extensions.registry.discover", lambda *_args: [("x", [bad])])
    with pytest.raises(RunnerError, match="registry_invalid"):
        retire_hooks()


def test_the_contexts_area_registers_its_checkpoint_judgement() -> None:
    (hook,) = [item for item in retire_hooks() if item.name == "contexts.checkpoint"]
    assert hook.checkpoints is not None
    assert hook.fallbacks is not None


def test_helpers() -> None:
    assert vm_ids(["vm-0000000a", "vm-x", 3, "vm-0000000b"]) == ["vm-0000000a", "vm-0000000b"]
    assert vm_ids({"vm-0000000a": 1}) == []
    assert request_times({"vm-0000000a": "2026-11-21T12:00:00.000Z", "vm-0000000b": 3}) == {
        "vm-0000000a": datetime(2026, 11, 21, 12, tzinfo=UTC)
    }
    assert request_times(["vm-0000000a"]) == {}
    assert [retry_delay(count) for count in (1, 2, 3, 5, 20)] == [300.0, 600.0, 1200.0, 3600.0, 3600.0]


# -- the reconcile step `vm_switch` -------------------------------------------------------------------------------


def test_the_reconcile_step_hands_requests_to_the_switch(harness: Harness) -> None:
    harness.add_golden()

    async def body(manager: VmManager) -> None:
        woken: list[int] = []
        manager.wake_refill = lambda: woken.append(1)  # type: ignore[method-assign]
        context = SimpleNamespace(**{tasks.MANAGER_KEY: manager})
        switch = manager.golden_switch

        async def run(desired: dict[str, Any] | None) -> None:
            await vm_reconcile.step(Run(context=context, sync=None, book=None, desired=desired))  # type: ignore[arg-type]

        await run(None)  # no desired state (a device pending certification): nothing changes
        assert (switch.hub_reads_status, switch.hub_reads_impossible, switch.requested) == (False, False, [])
        await run({"sessions": []})  # an older hub
        assert (switch.hub_reads_status, len(woken)) == (False, 0)
        await run({"vm_switch": ["vm-0000000a", "bad"]})  # a hub of KOR-70: the runner's time of the request
        assert (switch.hub_reads_status, switch.hub_reads_impossible) == (True, False)
        assert switch.requested == ["vm-0000000a"]
        assert len(woken) == 1
        later = {"vm-0000000a": "2026-11-21T12:30:00.000Z", "vm-0000000b": "no time", "bad": "2026-11-21T12:30:00.000Z"}
        hot24 = {"vm_switch": ["vm-0000000a"], "vm_switch_at": later, "vm_upgrade_version": 2}
        await run(hot24)  # HOT-24: a newer time is a new request (a member confirmed again)
        assert (switch.hub_reads_impossible, switch.hub_reads_aside) == (True, False)
        assert len(woken) == 2
        await run({**hot24, "vm_upgrade_version": 3})  # PR-5895: this hub knows `set_aside` too
        assert (switch.hub_reads_impossible, switch.hub_reads_aside) == (True, True)
        await run(hot24)  # the same request again: nothing new
        await run({**hot24, "vm_switch_at": {"vm-0000000a": "2026-11-21T12:10:00.000Z"}})  # an older time: neither
        harness.now += timedelta(hours=1)
        await run({"vm_switch": ["vm-0000000a"]})  # no time (an older hub): never new again while listed
        assert len(woken) == 2
        assert harness.sql("SELECT vm_id, requested_at FROM runner.golden_switch_request") == [
            {"vm_id": "vm-0000000a", "requested_at": datetime(2026, 11, 21, 12, 30, tzinfo=UTC)}
        ]
        await run({"vm_switch": [], "vm_switch_at": [], "vm_upgrade_version": True})
        assert (switch.requested, switch.hub_reads_impossible) == ([], False)
        assert harness.sql("SELECT * FROM runner.golden_switch_request") == []

    harness.run(body)
    assert [(step.order, step.name) for step in vm_reconcile.STEPS] == [(85, "vm_switch")]


def test_a_failed_delete_reuses_a_running_successor_and_leaves_it_running_for_its_session(harness: Harness) -> None:
    old = outdated_stopped(harness)
    harness.session(old.id, WG_A, "suspended")
    harness.fake.fail["delete"] = (1, "", "delete failed\n")

    async def body(manager: VmManager) -> tuple[list[str], str]:
        manager.retire = Checkpoints(harness).retire()
        await manager.golden_switch.run_pass()
        [successor] = harness.sql("SELECT new_vm_id FROM runner.golden_switch")
        row = await records.get(manager.env.db, successor["new_vm_id"])
        assert row is not None
        # a session start took the stopped successor meanwhile: a session lives on it now
        await manager._restart(row)
        harness.session(row.id, WG_A, "working")
        await manager.golden_switch.request([old.id])
        return await manager.golden_switch.run_pass(), row.id

    moved, successor = harness.run(body)
    assert moved == [old.id]
    assert harness.fake.ops().count("clone") == 2
    assert [(item["id"], item["state"]) for item in harness.live()] == [(successor, "running")]  # never stopped


def test_a_vm_gone_meanwhile_is_forgotten_and_a_failure_on_a_deleted_vm_is_not_reported(harness: Harness) -> None:
    old = outdated_stopped(harness)
    harness.session(old.id, WG_A, "working")
    hook = Checkpoints(harness)

    async def body(manager: VmManager) -> None:
        manager.retire = hook.retire()
        switch = manager.golden_switch
        switch.hub_reads_status = True
        await switch.run_pass()  # reported: held
        harness.sql("UPDATE runner.vm SET state = 'deleted' WHERE id = %s", (old.id,))
        await switch.run_pass()  # no longer live: forgotten
        assert old.id not in switch._reported
        harness.sql("UPDATE runner.vm SET state = 'stopped' WHERE id = %s", (old.id,))
        harness.sql("UPDATE runner.session SET state = 'suspended'")

        async def gone(*_args: Any, **_kwargs: Any) -> VmRow:
            harness.sql("UPDATE runner.vm SET state = 'deleted' WHERE id = %s", (old.id,))
            raise RunnerError("vm_start_failed")

        manager.replacement = gone  # type: ignore[method-assign]
        sent = len(upgrades(harness, old.id))
        await switch.run_pass()
        # the failure is logged, but nothing is reported for a VM that is gone
        assert [s["state"] for s in upgrades(harness, old.id)[sent:]] == ["switching"]

    harness.run(body)
    assert harness.sql("SELECT * FROM runner.golden_switch_hold WHERE vm_id = %s", (old.id,)) == []
    assert [line[1]["code"] for line in harness.logs if line[0] == "vm.golden_switch_failed"] == ["vm_start_failed"]


# -- HOT-24: never savable sessions, no loop across restarts ------------------------------------------------------


def hot24_pass(harness: Harness, hook: Checkpoints, *, requested: dict[str, datetime] | None = None) -> list[str]:
    """One pass of a new daemon (a runner restart) talking to a hub of HOT-24."""

    async def body(manager: VmManager) -> list[str]:
        manager.retire = hook.retire()
        switch = manager.golden_switch
        switch.hub_reads_status = switch.hub_reads_impossible = True
        if requested is not None:
            await switch.request(list(requested), requested)
        return await switch.run_pass()

    return harness.run(body)


def test_a_vm_held_by_a_never_savable_session_stays_and_is_never_started_or_stopped(harness: Harness) -> None:
    old = outdated_stopped(harness)
    paused = harness.session(old.id, WG_A, "suspended")
    hook = Checkpoints(harness)
    hook.reasons[paused] = "checkpoint_impossible"
    hook.times[paused] = datetime(2026, 11, 20, 9, 30, tzinfo=UTC)
    calls = len(harness.fake.ops())
    for _ in range(3):  # three restarts, hours apart
        assert hot24_pass(harness, hook) == []
        harness.now += timedelta(hours=2)
    assert "start" not in harness.fake.ops()[calls:]
    assert hook.flushed == []
    assert [item["id"] for item in harness.live()] == [old.id]
    assert upgrades(harness, old.id)[-1]["holds"] == [
        {
            "reason": "checkpoint_impossible",
            "session_id": paused,
            "since": "2026-11-21T12:00:00.000Z",
            "checkpoint_at": "2026-11-20T09:30:00.000Z",
        }
    ]
    # without a checkpoint to continue from: no `checkpoint_at` (it would start fresh)
    hook.times[paused] = None
    hot24_pass(harness, hook)
    assert "checkpoint_at" not in upgrades(harness, old.id)[-1]["holds"][0]
    # a running VM with such a session (a start of that session restarted it) is not stopped for the switch either
    assert harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, prefer=[old.id])).id == old.id
    assert hot24_pass(harness, hook) == []
    assert hook.flushed == []
    assert [item["state"] for item in harness.live()] == ["running"]


def test_an_older_hub_hears_checkpoint_missing_and_a_request_moves_nothing(harness: Harness) -> None:
    old = outdated_stopped(harness)
    paused = harness.session(old.id, WG_A, "suspended")
    hook = Checkpoints(harness)
    hook.reasons[paused] = "checkpoint_impossible"
    hook.times[paused] = datetime(2026, 11, 20, 9, 30, tzinfo=UTC)

    async def body(manager: VmManager) -> list[str]:
        manager.retire = hook.retire()
        manager.golden_switch.hub_reads_status = True  # a hub of KOR-70: no `vm_upgrade_version`
        await manager.golden_switch.run_pass()
        harness.now += timedelta(minutes=5)
        await manager.golden_switch.request([old.id])
        return await manager.golden_switch.run_pass()

    assert harness.run(body) == []
    assert upgrades(harness, old.id)[-1]["holds"] == [
        {"reason": "checkpoint_missing", "session_id": paused, "since": "2026-11-21T12:00:00.000Z"}
    ]


def test_a_request_by_hand_moves_the_sessions_whose_hold_the_member_saw(harness: Harness) -> None:
    old = outdated_stopped(harness)
    seen = harness.session(old.id, WG_A, "suspended")
    hook = Checkpoints(harness)
    hook.reasons[seen] = "checkpoint_impossible"
    assert hot24_pass(harness, hook) == []  # reported at 12:00
    # a later session that can never be saved either, first seen after the request: it holds the VM
    harness.now += timedelta(minutes=10)
    later = harness.session(old.id, WG_A, "suspended")
    hook.reasons[later] = "checkpoint_impossible"
    request = {old.id: NOW + timedelta(minutes=5)}
    assert hot24_pass(harness, hook, requested=request) == []
    holds = upgrades(harness, old.id)[-1]["holds"]  # what the request does not cover yet comes first
    assert [(hold["session_id"], hold["since"]) for hold in holds] == [
        (later, "2026-11-21T12:10:00.000Z"),
        (seen, "2026-11-21T12:00:00.000Z"),
    ]
    # the same request after a restart is no new one: still held
    assert hot24_pass(harness, hook, requested=request) == []
    # the member asks again (a newer time): now both move, with the other holds still applying
    harness.now += timedelta(minutes=10)
    assert hot24_pass(harness, hook, requested={old.id: harness.now}) == [old.id]
    [new] = harness.live()
    assert new["golden_version"] == "g2"
    assert hook.flushed == [successor_stopped(harness, old.id)]  # the old VM was never started for a refresh


def test_a_request_never_moves_a_working_session_and_refreshes_first(harness: Harness) -> None:
    old = outdated_stopped(harness)
    impossible = harness.session(old.id, WG_A, "suspended")
    missing = harness.session(old.id, WG_A, "suspended")
    hook = Checkpoints(harness)
    hook.reasons[impossible] = "checkpoint_impossible"
    hook.reasons[missing] = "checkpoint_missing"
    hook.after_flush[missing] = None
    assert hot24_pass(harness, hook) == []  # the impossible hold: neither started nor switched
    assert hook.flushed == []
    working = harness.session(old.id, WG_A, "working")
    harness.now += timedelta(minutes=1)
    assert hot24_pass(harness, hook, requested={old.id: harness.now}) == []
    assert hook.flushed == []  # a working session holds: no refresh either
    harness.sql("UPDATE runner.session SET state = 'stopped' WHERE id = %s", (working,))
    assert hot24_pass(harness, hook) == [old.id]  # started for the missing checkpoint, then switched
    assert hook.flushed == [(old.id, "running"), successor_stopped(harness, old.id)]


def test_refresh_attempts_survive_restarts_and_a_vm_that_ran_gets_fresh_ones(harness: Harness) -> None:
    old = outdated_stopped(harness)
    paused = harness.session(old.id, WG_A, "suspended")
    hook = Checkpoints(harness)
    hook.reasons[paused] = "checkpoint_missing"  # dropped again and again
    for _ in range(6):  # six restarts, each after the backoff
        hot24_pass(harness, hook)
        harness.now += timedelta(hours=2)
    attempts = [line[1]["attempt"] for line in harness.logs if line[0] == "vm.golden_refresh"]
    assert attempts == [1, 2, 3]
    assert harness.sql("SELECT kind, count FROM runner.golden_switch_attempt") == [{"kind": "refresh", "count": 3}]
    # the VM ran for its sessions (a start of its session restarted it): fresh chances
    assert harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, prefer=[old.id])).id == old.id
    hot24_pass(harness, hook)  # stopped with its final checkpoints, still missing
    harness.now += timedelta(hours=2)
    hot24_pass(harness, hook)
    attempts = [line[1]["attempt"] for line in harness.logs if line[0] == "vm.golden_refresh"]
    assert attempts == [1, 2, 3, 1]


def test_a_refresh_without_a_free_slot_counts_no_attempt(harness: Harness) -> None:
    old = outdated_stopped(harness)
    paused = harness.session(old.id, WG_A, "suspended")
    harness.physical_mib = 32768 + 8400  # one slot

    async def other(manager: VmManager) -> None:
        await manager.ensure_vm(ORG, WG_B)  # takes the only slot

    harness.run(other)
    hook = Checkpoints(harness)
    hook.reasons[paused] = "checkpoint_due"
    hot24_pass(harness, hook)
    assert harness.sql("SELECT * FROM runner.golden_switch_attempt") == []


def test_attempts_of_vms_that_are_gone_are_pruned(harness: Harness) -> None:
    old = outdated_stopped(harness)
    harness.sql(
        "INSERT INTO runner.golden_switch_attempt (vm_id, kind, count, reason, next_at) VALUES"
        " ('vm-0000ffff', 'failure', 1, 'capacity', %s), (%s, 'refresh', 1, 'refresh', %s)",
        (NOW, old.id, NOW),
    )
    harness.session(old.id, WG_A, "working")
    hot24_pass(harness, Checkpoints(harness))
    assert harness.sql("SELECT vm_id FROM runner.golden_switch_attempt") == [{"vm_id": old.id}]


def test_a_start_replaces_a_requested_vm_whose_only_holds_the_request_covers(harness: Harness) -> None:
    old = outdated_stopped(harness)
    paused = harness.session(old.id, WG_A, "suspended")
    hook = Checkpoints(harness)
    hook.reasons[paused] = "checkpoint_impossible"
    hot24_pass(harness, hook)  # reported

    async def start(manager: VmManager) -> VmRow:
        manager.retire = hook.retire()
        switch = manager.golden_switch
        switch.hub_reads_status = switch.hub_reads_impossible = True
        held = await manager.ensure_vm(ORG, WG_A, prefer=[old.id])  # not requested: its session restarts the old VM
        assert held.id == old.id
        await manager._stop(held)
        await switch.request([old.id], {old.id: NOW + timedelta(minutes=1)})
        return await manager.ensure_vm(ORG, WG_A)

    new = harness.run(start)
    assert new.golden_version == "g2"
    assert [item["id"] for item in harness.live()] == [new.id]


def test_retire_fallbacks_take_the_first_answer() -> None:
    logs: list[tuple[str, dict[str, Any]]] = []
    at = datetime(2026, 11, 20, tzinfo=UTC)

    async def flush(_context: Any, _row: Any) -> None:
        return None

    async def pending(_context: Any, _row: Any) -> bool:
        return False

    def hook(name: str, answer: Any) -> RetireHook:
        async def fallbacks(_context: Any, _row: Any, _ids: list[str]) -> Mapping[str, datetime | None]:
            if isinstance(answer, Exception):
                raise answer
            return dict(answer)

        return RetireHook(name, flush, pending, None, fallbacks)

    row = VmRow(**{**_row_fields(), "id": "vm-0000000a"})
    hooks = [
        RetireHook("a.none", flush, pending),
        hook("b.boom", RuntimeError("boom")),
        hook("c.first", {"s1": None}),
        hook("d.second", {"s1": at, "s2": at}),
    ]
    retire = Retire("ctx", hooks, lambda name, fields: logs.append((name, fields)))
    assert asyncio.run(retire.fallbacks(row, ["s1", "s2", "s3"])) == {"s1": None, "s2": at, "s3": None}
    assert logs == [("vm.retire_failed", {"vm_id": "vm-0000000a", "hook": "b.boom", "error": "RuntimeError"})]


def test_a_non_callable_fallbacks_hook_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    async def flush(_context: Any, _row: Any) -> None:
        return None

    async def pending(_context: Any, _row: Any) -> bool:
        return False

    bad = RetireHook("x.bad", flush, pending, None, "nope")  # type: ignore[arg-type]
    monkeypatch.setattr("agent_runner.vm.extensions.registry.discover", lambda *_args: [("x", [bad])])
    with pytest.raises(RunnerError, match="registry_invalid"):
        retire_hooks()


def test_a_hub_of_hot24_hears_up_to_64_holds_uncovered_first_and_requests_converge(harness: Harness) -> None:
    old = outdated_stopped(harness)
    hook = Checkpoints(harness)
    sessions = sorted(harness.session(old.id, WG_A, "suspended") for _ in range(66))
    for sid in sessions:
        hook.reasons[sid] = "checkpoint_impossible"
    assert hot24_pass(harness, hook) == []
    shown = upgrades(harness, old.id)[-1]["holds"]
    assert [hold["session_id"] for hold in shown] == sessions[:64]
    # the request covers the 64 the member saw; the two others still hold and are now listed first
    harness.now += timedelta(minutes=10)
    assert hot24_pass(harness, hook, requested={old.id: NOW + timedelta(minutes=5)}) == []
    shown = upgrades(harness, old.id)[-1]["holds"]
    assert [hold["session_id"] for hold in shown[:2]] == sessions[64:]
    assert len(shown) == 64
    # asked again after seeing them: all move
    harness.now += timedelta(minutes=10)
    assert hot24_pass(harness, hook, requested={old.id: harness.now}) == [old.id]


def test_holds_never_reported_are_not_covered_by_a_request(harness: Harness) -> None:
    old = outdated_stopped(harness)
    paused = harness.session(old.id, WG_A, "suspended")
    hook = Checkpoints(harness)
    hook.reasons[paused] = "checkpoint_impossible"

    async def body(manager: VmManager) -> list[str]:
        manager.retire = hook.retire()
        switch = manager.golden_switch
        switch.hub_reads_impossible = True  # but no status reaches the hub: the member saw nothing
        await switch.run_pass()
        harness.now += timedelta(minutes=5)
        await switch.request([old.id], {old.id: harness.now})
        return await switch.run_pass()

    assert harness.run(body) == []
    assert harness.sql("SELECT reported_at FROM runner.golden_switch_hold") == [{"reported_at": None}]


# -- HOT-38: idle sessions do not hold, outgrown guests move without a request -----------------------------------------


def outdated_running(harness: Harness) -> VmRow:
    """A running VM of WG_A on golden `g1` while `g2` is the newest ready golden."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    row: VmRow = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A))
    harness.add_golden("g2", minute=5)
    return row


def test_idle_sessions_are_paused_checkpointed_and_continue_on_the_new_vm(harness: Harness) -> None:
    row = outdated_running(harness)
    idle = harness.session(row.id, WG_A, "idle")
    paused = harness.session(row.id, WG_A, "suspended")
    hook = Checkpoints(harness)
    hook.pausable.add(idle)
    hook.reasons[idle] = "checkpoint_due"  # paused just now: the stop takes its checkpoint
    hook.after_flush[idle] = None

    assert run_pass(harness, hook) == [row.id]
    assert hook.paused == [[idle]]
    assert hook.flushed == [(row.id, "running"), successor_stopped(harness, row.id)]  # the final checkpoints first
    assert ("vm.golden_paused", {"vm_id": row.id, "sessions": 1, "idle": 1}) in harness.logs
    assert [item["golden_version"] for item in harness.live()] == ["g2"]
    assert upgrades(harness, row.id)[-1]["sessions"] == sorted([idle, paused])
    states = harness.sql("SELECT state FROM runner.session ORDER BY id")
    assert {item["state"] for item in states} == {"suspended"}  # never ended: their next prompt resumes them


def test_an_idle_session_that_cannot_be_paused_holds_the_vm_running(harness: Harness) -> None:
    row = outdated_running(harness)
    idle = harness.session(row.id, WG_A, "idle")  # e.g. a prompt arrived meanwhile
    hook = Checkpoints(harness)

    assert run_pass(harness, hook) == []
    assert hook.paused == [[idle]]
    assert hook.flushed == []  # never stopped
    assert [item["state"] for item in harness.live()] == ["running"]
    assert upgrades(harness, row.id)[-1]["holds"] == [
        {"reason": "session_active", "session_id": idle, "since": "2026-11-21T12:00:00.000Z"}
    ]
    assert ("vm.golden_paused", {"vm_id": row.id, "sessions": 0, "idle": 1}) in harness.logs


def test_nothing_is_paused_while_another_session_works_or_a_child_lives(harness: Harness) -> None:
    row = outdated_running(harness)
    idle = harness.session(row.id, WG_A, "idle")
    working = harness.session(row.id, WG_A, "working")
    hook = Checkpoints(harness)
    hook.pausable.add(idle)

    assert run_pass(harness, hook) == []
    assert hook.paused == []
    harness.sql("UPDATE runner.session SET state = 'suspended', depth = 1 WHERE id = %s", (working,))
    hook.busy.add(working)  # no word of the hub that its parent, unknown here, rests
    assert run_pass(harness, hook) == []
    assert hook.paused == []  # a paused child holds its VM (it never moves)
    assert (harness.sql("SELECT state FROM runner.session WHERE id = %s", (idle,))[0]["state"]) == "idle"


RELAY = ("ADR-538-P3-relay",)
"""The guest change the minimum stand requires since ADR-538 step P3 (`vm.guest_stand.MIN_CHANGES`)."""


def outdated_old_guest(harness: Harness, guest: str = "0.2.0", changes: tuple[str, ...] = ()) -> VmRow:
    """A stopped VM of WG_A on golden `g1` with guest `guest` and `changes`; `g2` (guest 0.12.0 with the relay change)
    is the newest ready golden."""
    harness.add_golden(guest=guest, changes=changes)
    harness.settings = settings(pool_size=0)
    stopped: VmRow = stop_vm_of(harness, WG_A)
    harness.add_golden("g2", minute=5, guest="0.12.0", changes=RELAY)
    return stopped


def test_a_vm_below_the_minimum_moves_when_its_sessions_rest_and_their_context_is_there(harness: Harness) -> None:
    old = outdated_old_guest(harness)
    impossible = harness.session(old.id, WG_A, "suspended")
    hook = Checkpoints(harness)
    hook.reasons[impossible] = "checkpoint_impossible"  # its guest has no export route
    hook.times[impossible] = datetime(2026, 11, 20, 9, 30, tzinfo=UTC)

    assert hot24_pass(harness, hook) == [old.id]  # no request by hand
    assert hook.flushed == [successor_stopped(harness, old.id)]  # the old VM never started: nothing to export there
    assert [item["golden_version"] for item in harness.live()] == ["g2"]
    assert ("vm.guest_outgrown", {"vm_id": old.id, "golden_version": "g1", "sessions": 1}) in harness.logs


def test_a_vm_below_the_minimum_pauses_its_idle_sessions_first(harness: Harness) -> None:
    harness.add_golden(guest="0.2.0")
    harness.settings = settings(pool_size=0)
    row: VmRow = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A))
    harness.add_golden("g2", minute=5, guest="0.12.0", changes=RELAY)
    impossible = harness.session(row.id, WG_A, "suspended")
    idle = harness.session(row.id, WG_A, "idle")
    hook = Checkpoints(harness)
    hook.reasons[impossible] = "checkpoint_impossible"
    hook.times[impossible] = datetime(2026, 11, 20, 9, 30, tzinfo=UTC)
    hook.pausable.add(idle)
    hook.reasons[idle] = "checkpoint_impossible"  # its export is refused at the stop as well
    hook.times[idle] = datetime(2026, 11, 21, 11, 0, tzinfo=UTC)

    assert hot24_pass(harness, hook) == [row.id]
    assert hook.paused == [[idle]]
    assert hook.flushed == [(row.id, "running"), successor_stopped(harness, row.id)]
    assert ("vm.guest_outgrown", {"vm_id": row.id, "golden_version": "g1", "sessions": 2}) in harness.logs


@pytest.mark.parametrize("case", ["no_context", "working", "supported_guest"])
def test_an_outgrown_vm_still_waits_without_context_with_work_or_on_a_supported_guest(
    harness: Harness, case: str
) -> None:
    supported = case == "supported_guest"
    old = outdated_old_guest(harness, "0.7.0" if supported else "0.2.0", RELAY if supported else ())
    impossible = harness.session(old.id, WG_A, "suspended")
    hook = Checkpoints(harness)
    hook.reasons[impossible] = "checkpoint_impossible"
    hook.times[impossible] = None if case == "no_context" else datetime(2026, 11, 20, 9, 30, tzinfo=UTC)
    if case == "working":
        harness.session(old.id, WG_A, "working")

    assert hot24_pass(harness, hook) == []
    assert [item["id"] for item in harness.live()] == [old.id]
    reasons = [hold["reason"] for hold in upgrades(harness, old.id)[-1]["holds"]]
    assert "checkpoint_impossible" in reasons
    assert not [line for line in harness.logs if line[0] == "vm.guest_outgrown"]


def test_a_refresh_that_finds_the_export_refused_moves_an_outgrown_vm_in_the_same_pass(harness: Harness) -> None:
    old = outdated_old_guest(harness)
    paused = harness.session(old.id, WG_A, "suspended")
    hook = Checkpoints(harness)
    hook.reasons[paused] = "checkpoint_missing"  # dropped before HOT-24: started once to try again
    hook.after_flush[paused] = "checkpoint_impossible"  # the old guest refuses the export
    hook.times[paused] = datetime(2026, 11, 20, 9, 30, tzinfo=UTC)

    assert hot24_pass(harness, hook) == [old.id]
    assert hook.flushed == [(old.id, "running"), successor_stopped(harness, old.id)]


def test_retire_pause_asks_the_hooks_in_turn() -> None:
    logs: list[tuple[str, dict[str, Any]]] = []
    asked: list[list[str]] = []

    async def flush(_context: Any, _row: Any) -> None:
        return None

    async def pending(_context: Any, _row: Any) -> bool:
        return False

    def hook(name: str, answer: Any) -> RetireHook:
        async def pause(_context: Any, _row: Any, ids: list[str]) -> Mapping[str, bool]:
            asked.append(list(ids))
            if isinstance(answer, Exception):
                raise answer
            return dict(answer)

        return RetireHook(name, flush, pending, pause=pause)

    row = VmRow(**{**_row_fields(), "id": "vm-0000000a"})
    hooks = [
        RetireHook("a.none", flush, pending),
        hook("b.boom", RuntimeError("boom")),
        hook("c.first", {"s1": True, "s2": "yes"}),
        hook("d.second", {"s2": True}),
    ]
    retire = Retire("ctx", hooks, lambda name, fields: logs.append((name, fields)))
    assert asyncio.run(retire.pause(row, ["s1", "s2", "s3"])) == {"s1": True, "s2": True, "s3": False}
    assert asked == [["s1", "s2", "s3"], ["s1", "s2", "s3"], ["s2", "s3"]]
    assert logs == [("vm.retire_failed", {"vm_id": "vm-0000000a", "hook": "b.boom", "error": "RuntimeError"})]
    assert asyncio.run(Retire().pause(row, ["s1"])) == {"s1": False}


def test_a_non_callable_pause_hook_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    async def flush(_context: Any, _row: Any) -> None:
        return None

    async def pending(_context: Any, _row: Any) -> bool:
        return False

    bad = RetireHook("x.bad", flush, pending, pause="nope")  # type: ignore[arg-type]
    monkeypatch.setattr("agent_runner.vm.extensions.registry.discover", lambda *_args: [("x", [bad])])
    with pytest.raises(RunnerError, match="registry_invalid"):
        retire_hooks()


# -- addendum PR-540: a resting child of a resting parent never pins its VM -------------------------------------------


def child_of(harness: Harness, vm_id: str, parent: str, state: str = "suspended") -> str:
    """A child session of `parent` on the VM `vm_id`."""
    child = harness.session(vm_id, WG_A, state)
    harness.sql("UPDATE runner.session SET depth = 1, parent_id = %s WHERE id = %s", (parent, child))
    return child


def state_of(harness: Harness, session: str) -> str:
    return str(harness.sql("SELECT state FROM runner.session WHERE id = %s", (session,))[0]["state"])


def test_a_stopped_vm_held_by_resting_children_of_a_resting_parent_moves_and_the_parent_resumes_there(
    harness: Harness,
) -> None:
    old = outdated_stopped(harness)
    parent = harness.session(old.id, WG_A, "suspended")
    first = child_of(harness, old.id, parent)
    second = child_of(harness, old.id, parent)
    hook = Checkpoints(harness)
    calls = len(harness.fake.ops())

    assert run_pass(harness, hook) == [old.id]

    assert hook.released == [sorted([first, second])]
    ops = harness.fake.ops()[calls:]
    assert ops.count("start") == 1  # only the new VM starts
    assert ops.index("start") > ops.index("clone")
    # the stopped VM never ran again to end its children; only the new VM's stop runs the hooks
    assert hook.flushed == [successor_stopped(harness, old.id)]
    assert ("vm.golden_released", {"vm_id": old.id, "children": 2, "resting": 2}) in harness.logs
    [new] = harness.live()
    assert (new["golden_version"], new["state"]) == ("g2", "stopped")
    assert upgrades(harness, old.id)[-1] == {
        "golden_version": "g2",
        "golden_built_at": "2026-11-21T12:05:00.000Z",
        "state": "switching",
        "holds": [],
        "sessions": [parent],
    }
    assert (state_of(harness, first), state_of(harness, second), state_of(harness, parent)) == (
        "stopped",
        "stopped",
        "suspended",  # never ended: its next prompt resumes it
    )
    # the parent's next prompt chooses the new VM (`prompts.resume` names its old VM first)
    chosen: VmRow = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, prefer=[old.id]))
    assert chosen.id == new["id"]


def test_an_idle_parent_is_paused_first_then_its_resting_children_end(harness: Harness) -> None:
    row = outdated_running(harness)
    parent = harness.session(row.id, WG_A, "idle")
    child = child_of(harness, row.id, parent)
    hook = Checkpoints(harness)
    hook.pausable.add(parent)
    hook.reasons[parent] = "checkpoint_due"  # paused just now: the stop takes its checkpoint
    hook.after_flush[parent] = None

    assert run_pass(harness, hook) == [row.id]
    assert (hook.paused, hook.released) == ([[parent]], [[child]])
    # the final checkpoints at the stop, after the pause, before the end
    assert hook.flushed == [(row.id, "running"), successor_stopped(harness, row.id)]
    assert [item["golden_version"] for item in harness.live()] == ["g2"]
    assert (state_of(harness, parent), state_of(harness, child)) == ("suspended", "stopped")


@pytest.mark.parametrize(
    "case", ["child_working", "child_idle", "parent_working", "parent_idle_elsewhere", "parent_unknown", "other_hold"]
)
def test_a_child_that_works_or_whose_parent_works_still_holds_and_nothing_is_ended_for_nothing(
    harness: Harness, case: str
) -> None:
    old = outdated_stopped(harness)
    parent = harness.session("vm-0000beef" if case.startswith("parent") else old.id, WG_A, "suspended")
    if case == "parent_working":
        harness.sql("UPDATE runner.session SET state = 'working' WHERE id = %s", (parent,))
    if case == "parent_idle_elsewhere":
        harness.sql("UPDATE runner.session SET state = 'idle' WHERE id = %s", (parent,))
    child = child_of(harness, old.id, parent, {"child_working": "working", "child_idle": "idle"}.get(case, "suspended"))
    if case == "parent_unknown":
        harness.sql("DELETE FROM runner.session WHERE id = %s", (parent,))
    holds = [{"reason": "subagent", "session_id": child, "since": "2026-11-21T12:00:00.000Z"}]
    if case == "other_hold":
        working = harness.session(old.id, WG_A, "working")
        holds.append({"reason": "session_active", "session_id": working, "since": "2026-11-21T12:00:00.000Z"})
    hook = Checkpoints(harness)
    if case == "parent_unknown":
        hook.busy.add(child)  # the subagents area has no word of the hub that the parent rests
    calls = len(harness.fake.ops())

    assert run_pass(harness, hook) == []
    assert hook.released == []
    assert state_of(harness, child) != "stopped"
    assert [item["id"] for item in harness.live()] == [old.id]
    assert sorted(upgrades(harness, old.id)[-1]["holds"], key=lambda hold: hold["session_id"]) == sorted(
        holds, key=lambda hold: hold["session_id"]
    )
    assert "start" not in harness.fake.ops()[calls:]


def test_a_child_of_a_parent_without_a_row_here_ends_in_one_pass_and_frees_the_old_golden(harness: Harness) -> None:
    """Addendum PR-4761: the parent runs on another device, or its row is gone. Once the subagents area says that it
    rests (by the hub's word), one pass retires the VM, and the old golden is held by nothing any more."""
    old = outdated_stopped(harness)
    child = child_of(harness, old.id, "01930003-0000-7000-8000-0000000000aa")
    hook = Checkpoints(harness)
    hook.busy.add(child)
    assert run_pass(harness, hook) == []  # no word of the hub: held, as before
    assert [item["id"] for item in harness.live()] == [old.id]

    hook.busy.clear()
    assert run_pass(harness, hook) == [old.id]
    assert hook.released == [[child]]
    assert state_of(harness, child) == "stopped"
    assert [item for item in harness.live() if item["golden_version"] == "g1"] == []
    assert old.lima_name not in harness.fake.instances  # its disk is free


def test_resting_children_are_not_ended_while_a_later_step_keeps_the_vm(harness: Harness) -> None:
    # a running VM whose final checkpoints leave a hold: stopped as it is, its children untouched
    row = outdated_running(harness)
    parent = harness.session(row.id, WG_A, "suspended")
    child = child_of(harness, row.id, parent)
    hook = Checkpoints(harness)
    hook.reasons[parent] = "checkpoint_due"
    hook.after_flush[parent] = "workspace_incomplete"

    assert run_pass(harness, hook) == []
    assert hook.flushed == [(row.id, "running")]
    assert hook.released == []
    assert state_of(harness, child) == "suspended"
    assert [(item["id"], item["state"]) for item in harness.live()] == [(row.id, "stopped")]


def test_resting_children_are_not_ended_while_a_refresh_finds_no_slot(harness: Harness) -> None:
    old = outdated_stopped(harness)
    parent = harness.session(old.id, WG_A, "suspended")
    child = child_of(harness, old.id, parent)
    harness.physical_mib = 32768 + 8400  # one slot

    async def other(manager: VmManager) -> None:
        await manager.ensure_vm(ORG, WG_B)  # takes the only slot

    harness.run(other)
    hook = Checkpoints(harness)
    hook.reasons[parent] = "checkpoint_due"  # the stopped VM must run to take it

    assert hot24_pass(harness, hook) == []
    assert hook.released == []
    assert state_of(harness, child) == "suspended"
    assert {hold["reason"] for hold in upgrades(harness, old.id)[-1]["holds"]} == {
        "capacity",
        "checkpoint_due",
        "subagent",
    }


def test_a_child_the_subagents_area_keeps_holds_and_nothing_is_paused_or_stopped_for_it(harness: Harness) -> None:
    row = outdated_running(harness)
    parent = harness.session(row.id, WG_A, "suspended")
    child = child_of(harness, row.id, parent)
    idle = harness.session(row.id, WG_A, "idle")  # another task's session: never paused for a child that stays
    hook = Checkpoints(harness)
    hook.pausable.add(idle)
    hook.busy.add(child)  # e.g. its parent waits for a prompt or for the continuation after a credit pause

    assert run_pass(harness, hook) == []
    assert hook.asked_rests == [[child]]
    assert (hook.paused, hook.flushed, hook.released) == ([], [], [])
    assert [(item["id"], item["state"]) for item in harness.live()] == [(row.id, "running")]
    holds = upgrades(harness, row.id)[-1]["holds"]
    assert {"reason": "subagent", "session_id": child, "since": "2026-11-21T12:00:00.000Z"} in holds
    # without the subagents area's answer nothing rests (`Retire()` asks no hook)
    assert asyncio.run(Retire().rests(row, [child])) == {child: False}


@pytest.mark.parametrize("parent_state", ["stopping", "stopped", "failed"])
def test_a_child_whose_parent_ended_rests_and_ends_with_the_switch(harness: Harness, parent_state: str) -> None:
    old = outdated_stopped(harness)
    parent = harness.session("vm-0000beef", WG_A, parent_state)
    child = child_of(harness, old.id, parent)
    hook = Checkpoints(harness)

    assert run_pass(harness, hook) == [old.id]
    assert hook.released == [[child]]


def test_a_child_whose_end_fails_keeps_holding_the_vm(harness: Harness) -> None:
    old = outdated_stopped(harness)
    parent = harness.session(old.id, WG_A, "suspended")
    child = child_of(harness, old.id, parent)
    hook = Checkpoints(harness)
    hook.kept.add(child)  # e.g. its parent resumed and instructed it meanwhile
    calls = len(harness.fake.ops())

    assert run_pass(harness, hook) == []
    assert hook.released == [[child]]
    assert "start" not in harness.fake.ops()[calls:]  # a child that still lives: never started for a refresh
    assert hook.flushed == []
    assert ("vm.golden_released", {"vm_id": old.id, "children": 0, "resting": 1}) in harness.logs
    assert upgrades(harness, old.id)[-1]["holds"] == [
        {"reason": "subagent", "session_id": child, "since": "2026-11-21T12:00:00.000Z"}
    ]
    assert [item["id"] for item in harness.live()] == [old.id]


def test_a_vm_below_the_minimum_ends_resting_children_and_moves(harness: Harness) -> None:
    old = outdated_old_guest(harness)
    parent = harness.session(old.id, WG_A, "suspended")
    child = child_of(harness, old.id, parent)
    hook = Checkpoints(harness)
    hook.reasons[parent] = "checkpoint_impossible"  # its guest has no export route
    hook.times[parent] = datetime(2026, 11, 20, 9, 30, tzinfo=UTC)

    assert hot24_pass(harness, hook) == [old.id]  # no request by hand
    assert hook.released == [[child]]
    assert ("vm.guest_outgrown", {"vm_id": old.id, "golden_version": "g1", "sessions": 1}) in harness.logs


def test_retire_release_asks_the_hooks_in_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    logs: list[tuple[str, dict[str, Any]]] = []

    async def flush(_context: Any, _row: Any) -> None:
        return None

    async def pending(_context: Any, _row: Any) -> bool:
        return False

    async def boom(_context: Any, _row: Any, _ids: list[str]) -> Mapping[str, bool]:
        raise RuntimeError("boom")

    async def ends(_context: Any, _row: Any, ids: list[str]) -> Mapping[str, bool]:
        return {sid: sid == "c1" for sid in ids}

    async def pauses(_context: Any, _row: Any, ids: list[str]) -> Mapping[str, bool]:
        return dict.fromkeys(ids, True)

    row = VmRow(**{**_row_fields(), "id": "vm-0000000a"})
    hooks = [
        RetireHook("a.pause", flush, pending, pause=pauses),  # a pause is no end
        RetireHook("b.boom", flush, pending, release=boom),
        RetireHook("c.ends", flush, pending, release=ends),
    ]
    retire = Retire("ctx", hooks, lambda name, fields: logs.append((name, fields)))
    assert asyncio.run(retire.release(row, ["c1", "c2"])) == {"c1": True, "c2": False}
    assert logs == [("vm.retire_failed", {"vm_id": "vm-0000000a", "hook": "b.boom", "error": "RuntimeError"})]
    assert asyncio.run(Retire().release(row, ["c1"])) == {"c1": False}
    assert asyncio.run(Retire("ctx", [RetireHook("d.rests", flush, pending, rests=ends)]).rests(row, ["c1", "c2"])) == {
        "c1": True,
        "c2": False,
    }
    for bad in (
        RetireHook("x.bad", flush, pending, release="nope"),  # type: ignore[arg-type]
        RetireHook("x.bad", flush, pending, rests="nope"),  # type: ignore[arg-type]
    ):
        monkeypatch.setattr("agent_runner.vm.extensions.registry.discover", lambda *_args, hook=bad: [("x", [hook])])
        with pytest.raises(RunnerError, match="registry_invalid"):
            retire_hooks()
