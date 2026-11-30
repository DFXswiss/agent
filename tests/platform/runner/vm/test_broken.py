"""U-RUN-vm HOT-34: a stopped workgroup VM whose restart fails is set aside and replaced (05-runner.md section 3.3).

The incident: the only VM of a workgroup was stopped, `limactl start` ended `lima_timeout` twice at every restart, and
every new session of the workgroup tried that same VM again and failed `vm_start_failed`. Now the first failed restart
sets the VM aside (`runner.vm_broken`): the session that hit it gets a new VM (pool, else clone), the VM keeps its
instance and disk for the analysis but is never chosen again, the switch to a newer golden leaves it alone, and the
runner raises the alert (`runner.alert vm_broken`, metric `agent_runner_device_vms_broken`).

Lima is the fake of `guests.py` with real guest control processes, the store a real PostgreSQL database.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.errors import RunnerError
from agent_runner.vm import records
from agent_runner.vm.lifecycle import VmManager
from agent_runner.vm.pool import VmSettings

from .guests import GOLDEN, ORG, SETTINGS, WG_A, WG_B, Harness

TIMED_OUT = (124, "", "limactl: timed out\n")


def settings(**changes: Any) -> VmSettings:
    return VmSettings(**{**SETTINGS.__dict__, **changes})


def stopped_vm(harness: Harness, wg: str = WG_A) -> Any:
    async def body(manager: VmManager) -> Any:
        row = await manager.ensure_vm(ORG, wg)
        return await manager.stop_vm(row.id)

    return harness.run(body)


def time_out_starts_of(harness: Harness, lima_name: str) -> None:
    """Every `limactl start` of this instance ends `lima_timeout` (both attempts of every restart)."""

    def hook(argv: list[str]) -> None:
        if argv[0] == "start" and argv[-1] == lima_name:
            harness.fake.fail["start"] = TIMED_OUT

    harness.fake.hook = hook


def starts_of(harness: Harness, lima_name: str) -> int:
    return sum(1 for argv, _ in harness.fake.calls if argv[0] == "start" and argv[-1] == lima_name)


def test_two_timed_out_starts_move_the_session_to_a_new_vm(harness: Harness) -> None:
    """The session that hits the failed restart starts on a new VM instead of failing `vm_start_failed`."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    old = stopped_vm(harness)
    paused = harness.session(old.id, WG_A, "suspended")
    time_out_starts_of(harness, old.lima_name)

    async def body(manager: VmManager) -> Any:
        # the resume of the paused session prefers its own VM; the hub allows no further VM of the workgroup
        row = await manager.ensure_vm(ORG, WG_A, prefer=[old.id], new_allowed=False)
        return row, await manager.broken()

    row, aside = harness.run(body)
    assert row.id != old.id
    assert (row.state, row.wg_id, row.golden_version) == ("running", WG_A, GOLDEN)
    # both attempts of the restart timed out, then the VM was set aside: stopped, its instance and disk kept
    assert ("vm.start_failed", {"vm_id": old.id, "lima_name": old.lima_name, "attempt": 2, "code": "lima_timeout"}) in (
        harness.logs
    )
    assert [(item.vm_id, item.wg_id, item.code) for item in aside] == [(old.id, WG_A, "lima_timeout")]
    assert {r["id"]: r["state"] for r in harness.vms()} == {old.id: "stopped", row.id: "running"}
    assert old.lima_name in harness.fake.instances
    # the paused session still names the old VM: its next prompt moves it and restores it from its checkpoint
    assert harness.sql("SELECT vm_id FROM runner.session WHERE id = %s", (paused,)) == [{"vm_id": old.id}]
    assert ("vm.broken_replaced", {"wg_id": WG_A, "new_vm_id": row.id}) in harness.logs


def test_the_vm_set_aside_gets_no_session_any_more(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    old = stopped_vm(harness)
    booted = starts_of(harness, old.lima_name)  # its first boot as a clone
    time_out_starts_of(harness, old.lima_name)
    first = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A))
    tried = starts_of(harness, old.lima_name)
    assert tried == booted + 2  # both attempts of the one restart

    async def later(manager: VmManager) -> Any:
        # every later start of the workgroup, also one that prefers the old VM, goes to the replacement
        return [
            await manager.ensure_vm(ORG, WG_A, prefer=[old.id]),
            await manager.ensure_vm(ORG, WG_A),
            await manager.ensure_vm(ORG, WG_A, prefer=[old.id, old.id], new_allowed=False),
        ]

    rows = harness.run(later)
    assert {row.id for row in rows} == {first.id}
    assert starts_of(harness, old.lima_name) == tried  # never started again
    assert ("vm.preference_skipped", {"vm_id": old.id, "wg_id": WG_A, "reason": "broken"}) in harness.logs

    # once the replacement is stopped too, a start restarts the replacement, never the VM set aside
    async def stop_and_start(manager: VmManager) -> Any:
        await manager.stop_vm(first.id)
        return await manager.ensure_vm(ORG, WG_A, prefer=[old.id])

    assert harness.run(stop_and_start).id == first.id
    assert starts_of(harness, old.lima_name) == tried
    assert {r["id"]: r["state"] for r in harness.live()} == {old.id: "stopped", first.id: "running"}


def test_the_alert_is_raised_once(harness: Harness) -> None:
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    old = stopped_vm(harness)
    paused = harness.session(old.id, WG_A, "suspended")
    assert paused
    time_out_starts_of(harness, old.lima_name)

    async def body(manager: VmManager) -> Any:
        await manager.ensure_vm(ORG, WG_A)
        # a second failure of the same VM (e.g. a health restart) is no new alert
        await manager._set_aside(old, "lima_failed")
        return await manager.broken()

    aside = harness.run(body)
    alerts = [fields for name, fields in harness.logs if name == "alert vm_broken"]
    assert alerts == [
        {"vm_id": old.id, "lima_name": old.lima_name, "wg_id": WG_A, "code": "lima_timeout", "sessions": 1}
    ]
    assert [item.code for item in aside] == ["lima_timeout"]


def test_no_replacement_is_vm_broken_not_vm_start_failed(harness: Harness) -> None:
    """When the replacement fails as well, the session ends with the reason that says what happened."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    old = stopped_vm(harness)

    def hook(argv: list[str]) -> None:
        if argv[0] == "start":  # the old VM and every clone
            harness.fake.fail["start"] = TIMED_OUT

    harness.fake.hook = hook

    async def body(manager: VmManager) -> Any:
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A)
        return caught.value.code, caught.value.name, manager.reserved

    assert harness.run(body) == ("vm_set_aside", "replace", 0)
    assert [(r["id"], r["state"]) for r in harness.live()] == [(old.id, "stopped")]
    assert ("vm.broken_replace_failed", {"wg_id": WG_A}) in harness.logs


def test_without_slot_or_golden_the_replacement_waits(harness: Harness) -> None:
    """No slot or no ready golden is `capacity_exhausted` as before: the hub places the next attempt."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    old = stopped_vm(harness)
    time_out_starts_of(harness, old.lima_name)
    harness.sql("UPDATE runner.golden SET state = 'retired'")

    async def body(manager: VmManager) -> Any:
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A, new_allowed=False)
        return caught.value.code, caught.value.name

    assert harness.run(body) == ("capacity_exhausted", "golden")
    assert [item["vm_id"] for item in harness.sql("SELECT vm_id FROM runner.vm_broken")] == [old.id]


def test_the_hub_limit_holds_once_the_vm_set_aside_is_replaced(harness: Harness) -> None:
    """The replacement may exceed the hub's workgroup limit once; a further VM still needs the hub's consent."""
    harness.add_golden()
    harness.settings = settings(pool_size=0, sessions_per_vm=1)
    old = stopped_vm(harness)
    time_out_starts_of(harness, old.lima_name)

    async def body(manager: VmManager) -> Any:
        first = await manager.ensure_vm(ORG, WG_A, session_id=harness.session(old.id, WG_A, "requested"))
        with pytest.raises(RunnerError) as caught:
            await manager.ensure_vm(ORG, WG_A, session_id=harness.session(old.id, WG_A, "requested"), new_allowed=False)
        return first, caught.value.code, caught.value.name

    first, code, name = harness.run(body)
    assert first.id != old.id
    assert (code, name) == ("capacity_exhausted", "vm_new_allowed")


def test_a_failed_health_restart_sets_the_vm_aside(harness: Harness) -> None:
    """The same class of failure from the health check: the VM is not restarted for every later session."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    row = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A))
    harness.fake.dead.add(row.lima_name)

    async def body(manager: VmManager) -> Any:
        # its guest vanished: three failed probes, a stop and a restart whose guest never comes up
        harness.fake.farm.halt(row.lima_name)  # type: ignore[union-attr]
        for _ in range(3):
            await manager.health_pass()
        return await manager.broken(), await manager.ensure_vm(ORG, WG_A)

    aside, again = harness.run(body)
    assert [item.vm_id for item in aside] == [row.id]
    assert again.id != row.id


def test_the_golden_switch_leaves_a_vm_set_aside_alone(harness: Harness) -> None:
    """A newer golden would replace and delete an outdated stopped VM; one set aside keeps its disk."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    old = stopped_vm(harness, WG_B)
    other = stopped_vm(harness)
    time_out_starts_of(harness, old.lima_name)

    async def set_aside(manager: VmManager) -> Any:
        with pytest.raises(RunnerError):
            await manager._restart(old)

    harness.run(set_aside)
    harness.sql("UPDATE runner.golden SET state = 'retired'")
    harness.add_golden("g2", minute=5)

    switched = harness.run(lambda manager: manager.golden_switch.run_pass())
    assert switched == [other.id]
    states = {r["id"]: r["state"] for r in harness.vms()}
    assert states[old.id] == "stopped"
    assert states[other.id] == "deleted"


def test_a_vm_whose_instance_the_operator_deleted_no_longer_counts(harness: Harness) -> None:
    """After the analysis the operator deletes the instance; the reconciliation marks the row deleted."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    old = stopped_vm(harness)
    time_out_starts_of(harness, old.lima_name)
    harness.run(lambda manager: manager.ensure_vm(ORG, WG_A))
    del harness.fake.instances[old.lima_name]

    assert harness.run(lambda manager: manager.broken()) == []
    assert {r["id"]: r["state"] for r in harness.vms()}[old.id] == "deleted"


def test_the_set_aside_row_is_kept_once(harness: Harness) -> None:
    async def body(manager: VmManager) -> Any:
        db = manager.env.db
        first = await records.mark_broken(db, "vm-0000abcd", "lima_timeout", manager.env.now())
        again = await records.mark_broken(db, "vm-0000abcd", "lima_failed", manager.env.now())
        return first, again, await records.broken(db)

    first, again, aside = harness.run(body)
    # a VM without a row (none in this store) is not listed
    assert (first, again, aside) == (True, False, [])
    assert harness.sql("SELECT code FROM runner.vm_broken") == [{"code": "lima_timeout"}]
