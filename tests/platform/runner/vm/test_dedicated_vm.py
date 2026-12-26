"""U-RUN-vm ADR-112 (HOT-38): a task of a test workgroup runs in a fresh VM of its own on the current golden, which no
other session shares and which is deleted once the task is over (`VmManager.ensure_vm(dedicated=...)`,
`dedicated_pass`).

Lima is the fake of `guests.py` with real guest control processes, the store a real PostgreSQL database."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest

from agent_runner.errors import RunnerError
from agent_runner.vm.extensions import Retire, RetireHook
from agent_runner.vm.lifecycle import DEDICATED_GRACE_S, VmManager
from agent_runner.vm.records import VmRow

from .guests import NOW, ORG, WG_A, Harness
from .test_broken import time_out_starts_of
from .test_lifecycle import settings

LATER = timedelta(seconds=DEDICATED_GRACE_S + 1)


def start(harness: Harness, task: str, *, prefer: tuple[str, ...] = (), dedicated: bool = True) -> tuple[VmRow, str]:
    """A new session of `task` placed like the session start does; returns its VM and the session."""
    session = str(uuid.uuid4())
    harness.sql(
        "INSERT INTO runner.session (id, task_id, org_id, wg_id, state, created_at)"
        " VALUES (%s, %s, %s, %s, 'vm_assigning', %s)",
        (session, task, ORG, WG_A, NOW),
    )

    async def body(manager: VmManager) -> VmRow:
        chosen = task if dedicated else None
        return await manager.ensure_vm(ORG, WG_A, session_id=session, prefer=list(prefer), dedicated=chosen)

    return harness.run(body), session


def end(harness: Harness, *sessions: str) -> None:
    for session in sessions:
        harness.sql("UPDATE runner.session SET state = 'stopped' WHERE id = %s", (session,))


def sweep(harness: Harness, retire: Retire | None = None) -> list[str]:
    async def body(manager: VmManager) -> list[str]:
        if retire is not None:
            manager.retire = retire
        return await manager.dedicated_pass()

    return harness.run(body)


@pytest.fixture
def shared(harness: Harness) -> VmRow:
    """The workgroup's long-lived VM (the one the operational test ran on before)."""
    harness.add_golden(guest="0.12.0")
    harness.settings = settings(pool_size=0)
    row: VmRow = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A))
    return row


def test_two_test_tasks_in_a_row_run_in_two_fresh_vms_and_none_is_left(harness: Harness, shared: VmRow) -> None:
    first, first_session = start(harness, str(uuid.uuid4()), prefer=(shared.id,))  # a member's choice is ignored
    assert first.id != shared.id
    assert first.golden_version == "g1"
    end(harness, first_session)  # the task is closed: the hub stops its session
    harness.now += LATER
    assert sweep(harness) == [first.id]

    second, second_session = start(harness, str(uuid.uuid4()), prefer=(shared.id, first.id))
    assert second.id not in {shared.id, first.id}
    end(harness, second_session)
    harness.now += LATER
    assert sweep(harness) == [second.id]

    assert [row["id"] for row in harness.live()] == [shared.id]  # no VM of a test task is left
    deleted = {row["id"] for row in harness.vms() if row["state"] == "deleted"}
    assert deleted == {first.id, second.id}
    first_task = harness.sql("SELECT task_id::text AS t FROM runner.session WHERE id = %s", (first_session,))[0]["t"]
    assert ("vm.dedicated_deleted", {"vm_id": first.id, "task_id": first_task}) in harness.logs


def test_no_other_session_shares_a_vm_of_a_test_task(harness: Harness, shared: VmRow) -> None:
    task = str(uuid.uuid4())
    own, _session = start(harness, task)
    other, _ = start(harness, str(uuid.uuid4()), prefer=(own.id,))  # another test task: its own VM again
    plain, _ = start(harness, str(uuid.uuid4()), prefer=(own.id,), dedicated=False)  # an ordinary session
    assert len({own.id, other.id, shared.id}) == 3
    assert plain.id == shared.id  # never a VM made for a task
    child, _ = start(harness, task, prefer=(own.id,))  # a subagent of the task: the task's own VM (ADR-112)
    assert child.id == own.id
    assert harness.sql("SELECT dedicated_task_id::text AS t FROM runner.vm WHERE id = %s", (own.id,)) == [{"t": task}]


def test_a_resume_takes_the_tasks_own_stopped_vm_and_a_vm_in_use_stays(harness: Harness, shared: VmRow) -> None:
    task = str(uuid.uuid4())
    own, session = start(harness, task)
    harness.sql("UPDATE runner.session SET state = 'suspended' WHERE id = %s", (session,))
    harness.run(lambda manager: manager.stop_vm(own.id))
    harness.now += LATER
    assert sweep(harness) == []  # a paused session of the open task keeps it

    async def resume(manager: VmManager) -> VmRow:
        return await manager.ensure_vm(ORG, WG_A, prefer=[own.id], dedicated=task)

    again: VmRow = harness.run(resume)
    assert (again.id, again.state) == (own.id, "running")
    end(harness, session)
    assert sweep(harness) == []  # just used: kept for the grace time
    harness.now += LATER
    flushed: list[str] = []

    async def flush(_context: Any, row: VmRow) -> None:
        flushed.append(row.id)

    async def pending(_context: Any, _row: VmRow) -> bool:
        return False

    assert sweep(harness, Retire("ctx", [RetireHook("test.flush", flush, pending)])) == [own.id]
    assert flushed == [own.id]  # the final checkpoints of a running VM are taken first


def _resume(harness: Harness, task: str, own: VmRow, *, reconcile: bool = True) -> VmRow:
    async def body(manager: VmManager) -> VmRow:
        manager._reconciled.set()  # without `reconcile`: the start's reconciliation ran before the instance went
        return await manager.ensure_vm(ORG, WG_A, prefer=[own.id], dedicated=task)

    row: VmRow = harness.run(body, reconcile=reconcile)
    return row


def test_the_tasks_own_vm_that_does_not_start_again_is_set_aside_for_a_fresh_one(
    harness: Harness, shared: VmRow
) -> None:
    """HOT-34 for a test task: both attempts of the restart of its own stopped VM fail; the VM is set aside and the
    resume gets a fresh VM made for the task."""
    task = str(uuid.uuid4())
    own, session = start(harness, task)
    harness.sql("UPDATE runner.session SET state = 'suspended' WHERE id = %s", (session,))
    harness.run(lambda manager: manager.stop_vm(own.id))
    time_out_starts_of(harness, own.lima_name)
    fresh = _resume(harness, task, own)
    assert fresh.id not in {own.id, shared.id}
    assert harness.sql("SELECT dedicated_task_id::text AS t FROM runner.vm WHERE id = %s", (fresh.id,)) == [{"t": task}]
    aside = harness.run(lambda manager: manager.broken())
    assert [(item.vm_id, item.code) for item in aside] == [(own.id, "lima_timeout")]
    # the task is over: its fresh VM goes, the one set aside keeps its disk for the analysis
    end(harness, session)
    harness.now += LATER
    assert sweep(harness) == [fresh.id]
    assert [row["state"] for row in harness.vms() if row["id"] == own.id] == ["stopped"]


def test_the_tasks_own_vm_whose_instance_is_gone_gives_way_to_a_fresh_one(harness: Harness, shared: VmRow) -> None:
    """HOT-38 for a test task: the instance of its own stopped VM is gone; the row goes and the resume gets a fresh VM
    made for the task."""
    task = str(uuid.uuid4())
    own, session = start(harness, task)
    harness.sql("UPDATE runner.session SET state = 'suspended' WHERE id = %s", (session,))
    harness.run(lambda manager: manager.stop_vm(own.id))
    harness.fake.instances.pop(own.lima_name)  # moved aside by hand, after the start's reconciliation
    fresh = _resume(harness, task, own, reconcile=False)
    assert fresh.id not in {own.id, shared.id}
    assert [row["state"] for row in harness.vms() if row["id"] == own.id] == ["deleted"]
    assert ("vm.restart_failed", {"vm_id": own.id, "code": "lima_instance_missing"}) in harness.logs


def test_a_failed_delete_is_tried_again_and_a_vm_used_again_meanwhile_stays(harness: Harness, shared: VmRow) -> None:
    own, session = start(harness, str(uuid.uuid4()))
    end(harness, session)
    harness.now += LATER
    harness.fake.fail["delete"] = (1, "", "delete failed\n")
    assert sweep(harness) == []
    assert ("vm.dedicated_delete_failed", {"vm_id": own.id, "code": "lima_failed"}) in harness.logs
    harness.sql("UPDATE runner.session SET state = 'suspended' WHERE id = %s", (session,))
    assert sweep(harness) == []
    end(harness, session)
    assert sweep(harness) == [own.id]


def test_a_stopped_vm_of_a_finished_task_goes_without_a_flush(harness: Harness, shared: VmRow) -> None:
    own, session = start(harness, str(uuid.uuid4()))
    harness.run(lambda manager: manager.stop_vm(own.id))  # the VM idle rule stopped it
    end(harness, session)
    harness.now += LATER
    flushed: list[str] = []

    async def flush(_context: Any, row: VmRow) -> None:
        flushed.append(row.id)

    async def pending(_context: Any, _row: VmRow) -> bool:
        return False

    assert sweep(harness, Retire("ctx", [RetireHook("test.flush", flush, pending)])) == [own.id]
    assert flushed == []  # its checkpoints were taken when it stopped
    assert own.id not in [row["id"] for row in harness.live()]


def test_a_vm_whose_session_returns_during_the_sweep_stays(harness: Harness, shared: VmRow) -> None:
    own, session = start(harness, str(uuid.uuid4()))
    end(harness, session)
    harness.now += LATER

    async def body(manager: VmManager) -> list[str]:
        original = manager.claims.lock

        def lock(wg_id: str) -> Any:
            harness.sql("UPDATE runner.session SET state = 'suspended' WHERE id = %s", (session,))
            return original(wg_id)

        manager.claims.lock = lock  # type: ignore[method-assign]
        return await manager.dedicated_pass()

    assert harness.run(body) == []
    assert own.id in [row["id"] for row in harness.live()]


def test_without_a_ready_golden_a_test_task_waits(harness: Harness) -> None:
    harness.settings = settings(pool_size=0)
    with pytest.raises(RunnerError) as raised:
        start(harness, str(uuid.uuid4()))
    assert (raised.value.code, raised.value.name) == ("capacity_exhausted", "golden")


def test_the_golden_switch_and_the_minimum_leave_vms_of_test_tasks_to_their_task(
    harness: Harness, shared: VmRow
) -> None:
    task = str(uuid.uuid4())
    own, session = start(harness, task)
    harness.sql("UPDATE runner.session SET state = 'suspended' WHERE id = %s", (session,))
    harness.sql("UPDATE runner.golden SET guest_version = '0.2.0'")
    harness.add_golden("g2", minute=5, guest="0.12.0", changes=("ADR-538-P3-relay",))  # the minimum of step P3
    switched = harness.run(lambda manager: manager.golden_switch.run_pass())
    assert own.id not in switched  # never switched: it goes with its task
    assert own.id in [row["id"] for row in harness.live()]
    # its guest is below the minimum now: the task's next session gets a current VM of its own instead
    fresh, _ = start(harness, task, prefer=(own.id,))
    assert fresh.id != own.id
    assert fresh.golden_version == "g2"
