"""U-RUN-vm HOT-38: the minimum guest stand of the runner (`vm.guest_stand`: no session starts or resumes on a VM
below it once a supported golden is ready) and the clean-up of goldens no VM uses (`vm.golden_cleanup`).

Lima is the fake of `guests.py` with real guest control processes, the store a real PostgreSQL database."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_runner.errors import RunnerError
from agent_runner.vm import guest_stand
from agent_runner.vm.capacity import allocated_bytes
from agent_runner.vm.golden import BUILD_LOCK
from agent_runner.vm.golden_cleanup import INTERVAL_S, GoldenCleanup
from agent_runner.vm.guest_stand import Stand, below, previous_of
from agent_runner.vm.lifecycle import VmManager
from agent_runner.vm.records import VmRow

from .guests import NOW, ORG, PREFIX, WG_A, Harness
from .test_lifecycle import settings, stop_vm_of

RELAY = ("ADR-538-P3-relay",)
"""The guest change the minimum stand requires since ADR-538 step P3 (`guest_stand.MIN_CHANGES`)."""


def old_and_new(harness: Harness, *, old: str = "0.2.0", new: str = "0.12.0") -> None:
    """`g1` (guest `old`) was ready when the first VM was made; `g2` (guest `new`) is the newest ready golden."""
    harness.add_golden(guest=old)
    harness.settings = settings(pool_size=0)


def test_a_running_vm_below_the_minimum_is_passed_over_for_a_current_one(harness: Harness) -> None:
    old_and_new(harness)
    first: VmRow = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A))
    harness.add_golden("g2", minute=5, guest="0.12.0", changes=RELAY)

    async def body(manager: VmManager) -> VmRow:
        return await manager.ensure_vm(ORG, WG_A, prefer=[first.id])

    chosen = harness.run(body)
    assert chosen.id != first.id
    assert chosen.golden_version == "g2"
    assert ("vm.guest_unsupported", {"vm_id": first.id, "guest_version": "0.2.0", "min_guest": "0.3.0"}) in (
        harness.logs
    )
    assert ("vm.preference_skipped", {"vm_id": first.id, "wg_id": WG_A}) in harness.logs
    # the old VM is not touched: its sessions keep it until the switch replaces it
    assert {(item["id"], item["state"]) for item in harness.live()} == {(first.id, "running"), (chosen.id, "running")}


def test_a_stopped_vm_below_the_minimum_is_not_restarted_for_a_session(harness: Harness) -> None:
    old_and_new(harness)
    stopped: VmRow = stop_vm_of(harness, WG_A)
    harness.session(stopped.id, WG_A, "suspended")
    harness.add_golden("g2", minute=5, guest="0.12.0", changes=RELAY)
    chosen = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A))
    assert chosen.golden_version == "g2"
    assert {(item["id"], item["state"]) for item in harness.live()} == {
        (stopped.id, "stopped"),
        (chosen.id, "running"),
    }


def test_without_room_for_a_new_vm_a_session_waits_instead_of_hanging_on_an_old_guest(harness: Harness) -> None:
    old_and_new(harness)
    harness.run(lambda manager: manager.ensure_vm(ORG, WG_A))
    harness.add_golden("g2", minute=5, guest="0.12.0", changes=RELAY)

    async def body(manager: VmManager) -> VmRow:
        manager.env.disk_free_mib = lambda: 1024  # the device's admission refuses a new VM
        return await manager.ensure_vm(ORG, WG_A)

    with pytest.raises(RunnerError) as raised:
        harness.run(body)
    assert raised.value.code == "capacity_exhausted"


def test_while_no_supported_golden_is_ready_nothing_changes(harness: Harness) -> None:
    old_and_new(harness)
    first: VmRow = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A))
    harness.add_golden("g2", minute=5, guest="0.2.1")  # rebuilt, but still below the minimum
    # the VM below the minimum is not left out: a session that prefers it (a resume) still goes there
    assert harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, prefer=[first.id])).id == first.id
    assert not [line for line in harness.logs if line[0] == "vm.guest_unsupported"]


def test_the_stand_rules() -> None:
    assert guest_stand.MIN_GUEST_TEXT == "0.3.0"
    assert [below(value) for value in (None, "x", "0.2.0", "0.3.0", "0.12.0")] == [True, True, True, False, False]
    assert Stand({}, None).enforced is False
    stand = Stand({"a": "0.2.0", "b": "0.12.0"}, "b", {"b": frozenset(RELAY)})
    assert (stand.enforced, stand.unsupported("a"), stand.unsupported("b"), stand.unsupported("gone")) == (
        True,
        True,
        False,
        True,
    )
    # ADR-538 section 4, step P3: a guest of the version without the relay change is below the minimum as well
    raised = Stand({"a": "0.12.0", "b": "0.12.0"}, "b", {"b": frozenset(RELAY)})
    assert (raised.unsupported("a"), raised.unsupported("b")) == (True, False)
    # a device whose newest golden lacks it is unchanged
    assert Stand({"a": "0.12.0", "b": "0.12.0"}, "b").enforced is False


def test_a_vm_without_the_relay_change_is_passed_over_once_a_golden_has_it(harness: Harness) -> None:
    old_and_new(harness, old="0.12.0")
    first: VmRow = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A))
    harness.add_golden("g2", minute=5, guest="0.12.0", changes=RELAY)
    chosen = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, prefer=[first.id]))
    assert chosen.id != first.id
    assert chosen.golden_version == "g2"
    rows: list[dict[str, Any]] = [
        {"version": "x", "state": "ready", "built_at": datetime(2026, 11, 30, tzinfo=UTC)},
        {"version": "y", "state": "building", "built_at": datetime(2026, 11, 30, 1, tzinfo=UTC)},
        {"version": "z", "state": "retired", "built_at": None},
        {"version": "w", "state": "retired", "built_at": datetime(2026, 11, 29, tzinfo=UTC)},
    ]
    assert previous_of(rows, "x") == "w"
    assert previous_of(rows[:3], "x") == "z"  # a row without time counts as oldest, but it is the only other one
    assert previous_of(rows[:2], "x") is None


def test_allocated_bytes(tmp_path: Path) -> None:
    assert allocated_bytes(tmp_path / "missing") is None
    (tmp_path / "file").write_bytes(b"x")
    assert allocated_bytes(tmp_path / "file") is None
    target = tmp_path / "instance"
    (target / "sub").mkdir(parents=True)
    (target / "sub" / "disk").write_bytes(b"z" * 65536)
    (target / "link").symlink_to("/")  # not followed
    assert (allocated_bytes(target) or 0) >= 65536
    (tmp_path / "linked").symlink_to(target)
    assert allocated_bytes(tmp_path / "linked") is None
    if os.geteuid() != 0:  # root reads everything
        (target / "sub").chmod(0)
        try:
            assert allocated_bytes(target) is None
        finally:
            (target / "sub").chmod(0o755)


# -- the clean-up -------------------------------------------------------------------------------------------------


def goldens(harness: Harness) -> None:
    """g1-g4 retired (g3 used by a VM, g4 the previous one), g5 ready, and a retired shared cache."""
    for index in range(1, 5):
        harness.add_golden(f"g{index}", state="retired", minute=index)
    harness.add_golden("g5", minute=5, guest="0.12.0")
    harness.sql(
        "INSERT INTO runner.golden (version, lima_name, claude_version, guest_version, image_digest, built_at, state)"
        " VALUES ('cachetag', 'cache-golden-cachetag', '2.1.330', '0.1.0', 'sha256:x', %s, 'retired')",
        (NOW,),
    )
    harness.sql(
        "INSERT INTO runner.vm (id, lima_name, golden_version, wg_id, org_id, state, control_token_hash, cpus,"
        " memory_mib, created_at) VALUES ('vm-0000000a', 'x-arp', 'g3', %s, %s, 'stopped', 'x', 4, 8192, %s),"
        " ('vm-0000000b', 'y-arp', 'g2', %s, %s, 'deleted', 'x', 4, 8192, %s)",
        (WG_A, ORG, NOW, WG_A, ORG, NOW),
    )


def versions(harness: Harness) -> list[str]:
    return [row["version"] for row in harness.sql("SELECT version FROM runner.golden ORDER BY version")]


def test_unused_goldens_go_and_the_current_the_previous_and_used_ones_stay(harness: Harness, tmp_path: Path) -> None:
    goldens(harness)
    records = tmp_path / "golden"
    records.mkdir()
    for name in ("g1", "g5"):
        (records / f"{name}.json").write_text("{}")

    async def body(manager: VmManager) -> tuple[list[str], list[str], list[str]]:
        cleanup = GoldenCleanup(manager.env, records)
        first = await cleanup.run_pass()
        again = await cleanup.run_pass()  # within the interval: nothing
        harness.clock.now += INTERVAL_S
        return first, again, await cleanup.run_pass()

    first, again, later = harness.run(body, reconcile=False)
    assert first == ["g2", "g1", "cachetag"]
    assert (again, later) == ([], [])
    assert versions(harness) == ["g3", "g4", "g5"]
    deleted = [argv[-1] for argv, _timeout in harness.fake.calls if argv[0] == "delete"]
    assert deleted == [f"{PREFIX}golden-g2", f"{PREFIX}golden-g1"]  # a shared cache is never deleted here
    assert sorted(path.name for path in records.iterdir()) == ["g5.json"]
    assert ("vm.golden_removed", {"version": "g2", "lima_name": f"{PREFIX}golden-g2"}) in harness.logs


def test_nothing_is_removed_while_a_release_runs(harness: Harness, store_dsn: str) -> None:
    goldens(harness)
    with psycopg.connect(store_dsn, autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (BUILD_LOCK,))  # an image build holds the store's build lock
        assert harness.run(lambda manager: manager.golden_cleanup.run_pass(), reconcile=False) == []
        conn.execute("SELECT pg_advisory_unlock(%s)", (BUILD_LOCK,))
    harness.add_golden("g6", state="building", minute=6)
    assert harness.run(lambda manager: manager.golden_cleanup.run_pass(), reconcile=False) == []
    assert versions(harness) == ["cachetag", "g1", "g2", "g3", "g4", "g5", "g6"]
    assert [line for line in harness.logs if line[0] == "vm.golden_cleanup_skipped"] == [
        ("vm.golden_cleanup_skipped", {"reason": "release"}),
        ("vm.golden_cleanup_skipped", {"reason": "release"}),
    ]


def test_a_failed_delete_keeps_the_row_and_a_stopping_daemon_removes_nothing(harness: Harness) -> None:
    goldens(harness)
    harness.fake.fail["delete"] = (1, "", "delete failed\n")  # the next `limactl delete` fails
    assert harness.run(lambda manager: manager.golden_cleanup.run_pass(), reconcile=False) == ["g1", "cachetag"]
    assert "g2" in versions(harness)  # kept for the next pass, so its instance never stays without a row
    assert [line[1] for line in harness.logs if line[0] == "vm.golden_remove_failed"] == [
        {"version": "g2", "code": "lima_failed"}
    ]

    async def stopping(manager: VmManager) -> list[str]:
        manager.env.stopping = lambda: True
        return await manager.golden_cleanup.run_pass(now=True)

    assert harness.run(stopping, reconcile=False) == []
    assert "g2" in versions(harness)


def test_without_any_golden_nothing_happens(harness: Harness) -> None:
    async def body(manager: VmManager) -> Any:
        return await manager.golden_cleanup.unused()

    assert harness.run(body, reconcile=False) == []
