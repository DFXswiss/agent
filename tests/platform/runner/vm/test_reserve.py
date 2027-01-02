"""U-RUN-vm on demand only: no device holds a VM ready for a later session. Every session VM is cloned when a session
needs it, and the reserve VMs a runner of an earlier version left are deleted at the start (`VmManager.reserve_pass`),
with no device state and no setting; goldens and every VM of a workgroup stay.

Lima is the fake of `guests.py` with real guest control processes, the store a real PostgreSQL database; every
`harness.run` builds a new `VmManager` over the same instances and store, as the daemon does after a restart.
"""

from __future__ import annotations

import asyncio
import io
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.vm import records, tasks
from agent_runner.vm.lifecycle import VmManager

from .guests import GOLDEN, ORG, PREFIX, WG_A, WG_B, Harness

FIRST, SECOND = "vm-0000aaaa", "vm-0000bbbb"
GOLDEN_NAME = f"{PREFIX}golden-{GOLDEN}"


def states(harness: Harness) -> dict[str, str]:
    return {row["id"]: row["state"] for row in harness.vms()}


def clones(harness: Harness) -> int:
    return harness.fake.ops().count("clone")


def upkeep(rounds: int) -> Any:
    """The daemon's task `vm-upkeep` from its start, for `rounds` rounds."""

    async def body(manager: VmManager) -> str:
        log = io.StringIO()
        context = SimpleNamespace(stopping=asyncio.Event(), log=log, **{tasks.MANAGER_KEY: manager})
        waits: list[float] = []

        async def wait(timeout: float) -> None:
            waits.append(timeout)
            if len(waits) >= rounds:
                context.stopping.set()

        manager.wait_upkeep = wait  # type: ignore[method-assign]
        await tasks.run_upkeep(context)
        return log.getvalue()

    return body


def test_the_start_deletes_every_reserve_vm_and_keeps_goldens_and_assigned_vms(harness: Harness) -> None:
    """A device updated from a version that kept reserve VMs: the first round of the new daemon deletes them, running or
    stopped, with their instances, token files and rows. The golden and the workgroups' VMs stay, running and stopped,
    and nothing is cloned in their place."""
    harness.add_golden()

    async def assigned(manager: VmManager) -> tuple[Any, Any]:
        stopped = await manager.ensure_vm(ORG, WG_B)
        await manager.stop_vm(stopped.id)
        return await manager.ensure_vm(ORG, WG_A), stopped

    running, stopped = harness.run(assigned)
    session = harness.session(running.id, WG_A, "working")
    reserve = [harness.reserve(FIRST), harness.reserve(SECOND, status="Stopped")]
    made = clones(harness)
    harness.events.clear()

    text = harness.run(upkeep(1), reconcile=False)
    assert "pass=reserve_pass" not in text  # the pass did not fail
    assert states(harness) == {running.id: "running", stopped.id: "stopped", FIRST: "deleted", SECOND: "deleted"}
    assert sorted(harness.fake.instances) == sorted([GOLDEN_NAME, running.lima_name, stopped.lima_name])
    assert harness.fake.instances[running.lima_name]["status"] == "Running"
    assert harness.sql("SELECT version, state FROM runner.golden") == [{"version": GOLDEN, "state": "ready"}]
    assert harness.sql("SELECT vm_id, state FROM runner.session WHERE id = %s", (session,)) == [
        {"vm_id": running.id, "state": "working"}
    ]
    assert {path.stem for path in harness.tokens_dir.glob("*.token")} == {running.id, stopped.id}
    assert clones(harness) == made
    deleted = [fields for name, fields in harness.logs if name == "vm.reserve_deleted"]
    assert sorted(str(fields["lima_name"]) for fields in deleted) == sorted(reserve)
    assert sorted((event["vm_id"], event["state"]) for event in harness.events) == [
        (FIRST, "deleted"),
        (SECOND, "deleted"),
    ]  # the hub learns it


def test_an_idle_device_holds_no_vm(harness: Harness) -> None:
    """Zero VMs at rest: round after round nothing is cloned or started, and the golden stays for the demand."""
    harness.add_golden()
    harness.run(upkeep(3), reconcile=False)
    assert harness.vms() == []
    assert not {"clone", "start"} & set(harness.fake.ops())
    assert sorted(harness.fake.instances) == [GOLDEN_NAME]


def test_a_reserve_vm_lima_cannot_delete_is_tried_again(harness: Harness) -> None:
    harness.add_golden()
    name = harness.reserve(FIRST)

    async def body(manager: VmManager) -> tuple[list[str], list[str], list[str]]:
        harness.fake.fail["delete"] = (1, "", "delete failed\n")  # the next deletion only
        return await manager.reserve_pass(), await manager.reserve_pass(), await manager.reserve_pass()

    assert harness.run(body) == ([], [FIRST], [])
    assert ("vm.reserve_delete_failed", {"vm_id": FIRST, "lima_name": name, "code": "lima_failed"}) in harness.logs
    assert name not in harness.fake.instances


def test_a_deletion_interrupted_by_a_restart_is_finished_by_the_reconciliation(harness: Harness) -> None:
    """The row is claimed first: a daemon that ended before Lima deleted the instance leaves one without a live row."""
    harness.add_golden()
    name = harness.reserve(FIRST)

    async def failing(manager: VmManager) -> list[str]:
        harness.fake.fail["delete"] = (1, "", "delete failed\n")
        return await manager.reserve_pass()

    assert harness.run(failing) == []
    assert name in harness.fake.instances

    async def restart(manager: VmManager) -> dict[str, int]:
        return await manager.reconcile()

    assert harness.run(restart, reconcile=False)["unknown"] == 1
    assert name not in harness.fake.instances


@pytest.mark.parametrize("instance", ["there", "gone"])
def test_a_daemon_that_ends_between_the_claim_and_the_report_reports_at_the_next_start(
    harness: Harness, instance: str
) -> None:
    """The claim and its report are one transaction: a daemon that ends after the claim and before the report leaves the
    row in `pool`, and the next start reports `deleted` and deletes the instance, also when that is gone already.
    Without that the hub would list the VM as running for good."""
    harness.add_golden()
    name = harness.reserve(FIRST)
    if instance == "gone":
        harness.fake.instances.pop(name)
    claimed: list[str] = []

    async def ending(manager: VmManager) -> None:
        async def ends(body: dict[str, Any], conn: Any) -> None:
            cursor = await conn.execute("SELECT state FROM runner.vm WHERE id = %s", (body["vm_id"],))
            claimed.extend(row[0] for row in await cursor.fetchall())
            raise SystemExit("the daemon ends here")

        manager.env.sink = ends
        with pytest.raises(SystemExit):
            await manager.reserve_pass()

    harness.run(ending)
    assert claimed == ["deleted"]  # it ended after the claim
    assert (harness.events, states(harness)) == ([], {FIRST: "pool"})
    assert (name in harness.fake.instances) == (instance == "there")

    text = harness.run(upkeep(1), reconcile=False)
    assert "pass=reserve_pass" not in text
    assert [(event["vm_id"], event["state"], event["wg_id"]) for event in harness.events] == [(FIRST, "deleted", None)]
    assert states(harness) == {FIRST: "deleted"}
    assert name not in harness.fake.instances


def test_a_vm_a_workgroup_was_given_meanwhile_is_left_to_it(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each row is claimed from the state `pool` alone: one that left it between the listing and the claim stays."""
    harness.add_golden()
    name = harness.reserve(FIRST)
    listed = records.live

    async def taken_after_listing(db: Any, *wanted: str) -> Any:
        found = await listed(db, *wanted)
        harness.sql("UPDATE runner.vm SET state = 'assigning', wg_id = %s, org_id = %s WHERE id = %s",
                    (WG_A, ORG, FIRST))  # fmt: skip
        return found

    async def body(manager: VmManager) -> list[str]:
        monkeypatch.setattr(records, "live", taken_after_listing)
        return await manager.reserve_pass()

    assert harness.run(body) == []
    assert states(harness) == {FIRST: "assigning"}
    assert harness.events == []  # nor is it reported
    assert name in harness.fake.instances


def test_the_first_session_clones_its_vm_and_never_gets_a_leftover(harness: Harness) -> None:
    """The first session of a workgroup gets a VM cloned for it, also while a reserve VM still waits for its deletion;
    a later session of the workgroup uses the running VM."""
    harness.add_golden()
    harness.reserve(FIRST)

    async def body(manager: VmManager) -> tuple[Any, Any]:
        return await manager.ensure_vm(ORG, WG_A), await manager.ensure_vm(ORG, WG_A)

    first, again = harness.run(body)
    assert first.id != FIRST
    assert (first.state, first.wg_id) == ("running", WG_A)
    assert again.id == first.id
    assert clones(harness) == 1
    assert states(harness) == {FIRST: "pool", first.id: "running"}


def test_concurrent_cold_demands_each_get_their_vm(harness: Harness) -> None:
    """Two workgroups that ask at once each get a running VM of their own, and no third one is made."""
    harness.add_golden()

    async def body(manager: VmManager) -> list[Any]:
        return list(await asyncio.gather(manager.ensure_vm(ORG, WG_A), manager.ensure_vm(ORG, WG_B)))

    first, second = harness.run(body)
    assert {first.wg_id, second.wg_id} == {WG_A, WG_B}
    assert first.id != second.id
    assert states(harness) == {first.id: "running", second.id: "running"}
    assert clones(harness) == 2
