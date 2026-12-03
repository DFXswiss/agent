"""U-RUN-vm workspaces (ADR-541, 05-runner.md section 6.3): the runner removes the sandboxes of ended and moved sessions.

The finding of 2026-12-03: on two VMs of the DFX workgroup about 280 directories filled `/srv/sessions`; 193 of them
belonged to sessions that had ended more than 2 hours before (166 subagents, 27 main sessions with a complete
checkpoint), others to sessions that had moved to another VM. The guest keeps an ended sandbox 7 days and a suspended
one for good. `vm.workspaces` asks the guest to remove exactly those the runner no longer needs - never one of a
session that lives on the VM, never one of a main session without a complete checkpoint.

The store is a real PostgreSQL database; the guest is a fake that answers `GET /v1/metrics` and records the control
actions it is asked for (the guest's own `remove` is tested in `tests/platform/guest/sessions/test_remove.py`).
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestError, GuestRefused
from agent_runner.vm import records, workspaces
from agent_runner.vm.lifecycle import VmManager

from .guests import NOW, WG_A, Harness
from .test_choice import add_row, rows_only
from .test_golden_switch_store import StoreHook, accept, context_row
from .test_preferred_room import complete

VM = "vm-293647c4"
OTHER = "vm-38d1ae87"
GIB = 1024**3


class Guest:
    """The guest of one VM: the sessions `GET /v1/metrics` lists and the answers to `remove`."""

    def __init__(self, listed: dict[str, str] | None = None) -> None:
        self.listed = dict(listed or {})
        self.removed: list[str] = []
        self.refuse: dict[str, BaseException] = {}
        self.closed = 0
        self.unmeasured = False

    async def __aenter__(self) -> Guest:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        self.closed += 1

    async def metrics(self) -> dict[str, Any]:
        if self.unmeasured:
            raise GuestError("guest_unreachable", "metrics")
        vm = dict.fromkeys(("cpu_usage_usec", "uptime_seconds", "net_rx_bytes", "net_tx_bytes"), 1)
        vm |= {"mem_used_bytes": 2 * GIB, "mem_total_bytes": 8 * GIB, "load1": 0.1}
        vm |= {"disk_used_bytes": 19 * GIB, "disk_total_bytes": 19 * GIB}
        counts = dict.fromkeys(
            ("cpu_usage_usec", "mem_current_bytes", "tasks_current", "io_read_bytes", "io_write_bytes"), 1
        )
        sessions = [
            {"session_id": sid, "state": state, "workspace_bytes": 500_000_000, **counts}
            for sid, state in self.listed.items()
        ]
        return {"vm": vm, "sessions": sessions}

    async def control(self, session_id: str, action: str) -> None:
        assert action == "remove"
        failure = self.refuse.get(session_id)
        if failure is not None:
            raise failure
        self.removed.append(session_id)
        self.listed.pop(session_id, None)


def install(manager: VmManager, guests: dict[str, Guest], *, missing: frozenset[str] = frozenset()) -> None:
    """The guests of the VMs (a VM of `missing` has no token file: no client)."""

    async def client(row: Any) -> Guest:
        if row.id in missing:
            raise RunnerError("vm_token_missing", row.id)
        return guests[row.id]

    manager.env.client = client  # type: ignore[method-assign]
    StoreHook().install(manager)


def knows_remove(harness: Harness, *, changes: tuple[str, ...] = ("ADR-541",)) -> None:
    harness.add_golden()
    harness.sql("UPDATE runner.golden SET guest_changes = %s", (list(changes),))


def ended(harness: Harness, vm_id: str, *, ago: timedelta, depth: int = 0, state: str = "stopped") -> str:
    session_id = harness.session(vm_id, WG_A, state)
    harness.sql(
        "UPDATE runner.session SET depth = %s, ended_at = %s WHERE id = %s", (depth, NOW - ago, session_id)
    )
    return session_id


def lines(harness: Harness) -> list[dict[str, str | int]]:
    return [fields for name, fields in harness.logs if name == "vm.workspaces"]


HOUR = timedelta(hours=1)


def test_the_sandboxes_of_ended_subagents_and_checkpointed_main_sessions_go_the_others_stay(harness: Harness) -> None:
    """Ended between one hour and seven days ago: a subagent goes (no checkpoint, read by nobody again), a main
    session with a complete checkpoint goes, one whose checkpoint was dropped stays (its workspace may be the only
    copy); one that ended just now and one older than the guest's own retention are not asked for."""
    knows_remove(harness)
    child = ended(harness, VM, ago=2 * HOUR, depth=1, state="failed")
    main = ended(harness, VM, ago=3 * HOUR)
    complete(harness, main)
    dropped = ended(harness, VM, ago=3 * HOUR)
    accept(harness, dropped)
    context_row(harness, dropped, checkpoint_state="dropped", archive_sha256="0" * 64)
    ended(harness, VM, ago=timedelta(minutes=30), depth=1)  # within the grace
    ended(harness, VM, ago=timedelta(days=8), depth=1)  # the guest removed it itself
    guest = Guest()

    async def body(manager: VmManager) -> int:
        await add_row(manager, VM)
        install(manager, {VM: guest})
        return await manager.workspaces.run_pass()

    assert harness.run(rows_only(body)) == 2
    assert sorted(guest.removed) == sorted([child, main])
    assert lines(harness) == [{"vm_id": VM, "removed": 2, "failed": 0, "kept": 1, "held": "checkpoint_missing:1"}]


def test_the_sandboxes_of_sessions_that_moved_away_go_and_those_living_here_stay(harness: Harness) -> None:
    """The guest lists them `suspended`: one whose row names another VM moved (with a complete checkpoint: goes; without
    one: stays), one that ended elsewhere goes, one that rests here stays, one this runner does not know stays."""
    knows_remove(harness)
    moved = harness.session(OTHER, WG_A, "working")
    complete(harness, moved)
    moved_bare = harness.session(OTHER, WG_A, "working")
    accept(harness, moved_bare)  # it worked, its newest checkpoint is missing
    gone = harness.session(OTHER, WG_A, "stopped")
    resting = harness.session(VM, WG_A, "suspended")
    stranger = str(uuid.uuid4())
    listed = {sid: "suspended" for sid in (moved, moved_bare, gone, resting, stranger)}
    guest = Guest(listed | {harness.session(VM, WG_A, "working"): "working"})

    async def body(manager: VmManager) -> list[str]:
        await add_row(manager, VM)
        await add_row(manager, OTHER)
        install(manager, {VM: guest, OTHER: Guest()})
        await manager.workspaces.run_pass()
        first = list(guest.removed)
        await manager.workspaces.run_pass()  # nothing is asked for twice
        return first

    first = harness.run(rows_only(body))
    assert sorted(first) == sorted([moved, gone]) == sorted(guest.removed)
    held = {"vm_id": VM, "failed": 0, "kept": 1, "held": "checkpoint_missing:1"}
    assert lines(harness) == [{**held, "removed": 2}, {**held, "removed": 0}]  # the held one is looked at again


def test_vms_whose_guest_does_not_know_remove_or_that_do_not_run_are_left_alone(harness: Harness) -> None:
    knows_remove(harness, changes=("FIX-03",))
    ended(harness, VM, ago=2 * HOUR, depth=1)
    guest = Guest()

    async def body(manager: VmManager) -> int:
        await add_row(manager, VM)
        await add_row(manager, OTHER, state="stopped")
        await add_row(manager, "vm-00000003", wg=None)  # type: ignore[arg-type]
        install(manager, {VM: guest})
        return await manager.workspaces.run_pass()

    assert harness.run(rows_only(body)) == 0
    assert guest.removed == []
    assert lines(harness) == []


def test_a_refusal_or_an_unreachable_guest_ends_the_vms_turn_and_the_next_pass_tries_again(harness: Harness) -> None:
    knows_remove(harness)
    first = ended(harness, VM, ago=5 * HOUR, depth=1)
    second = ended(harness, VM, ago=4 * HOUR, depth=1)
    third = ended(harness, VM, ago=3 * HOUR, depth=1)
    guest = Guest()

    async def body(manager: VmManager) -> list[int]:
        await add_row(manager, VM)
        install(manager, {VM: guest})
        guest.refuse = {
            first: GuestRefused("control", 404, "not_found"),
            second: GuestRefused("control", 409, "state_conflict"),
        }
        found = [await manager.workspaces.run_pass()]  # gone already: counts as done; refused: the turn ends
        guest.refuse = {second: GuestError("guest_unreachable", "control")}
        found.append(await manager.workspaces.run_pass())
        guest.refuse = {}
        found.append(await manager.workspaces.run_pass())
        return found

    assert harness.run(rows_only(body)) == [0, 0, 2]
    assert guest.removed == [second, third]
    assert [(line["removed"], line["failed"]) for line in lines(harness)] == [(0, 1), (0, 1), (2, 0)]
    assert guest.closed == 6  # every client is closed: three measurements and three removal turns


def test_without_a_client_or_a_measurement(harness: Harness) -> None:
    """A VM whose token file is missing cannot be asked (counted as failed); a guest that does not answer its metrics
    lists no moved session, its ended ones still go."""
    knows_remove(harness)
    child = ended(harness, VM, ago=2 * HOUR, depth=1)
    guest = Guest({str(uuid.uuid4()): "suspended"})
    guest.unmeasured = True

    async def body(manager: VmManager) -> list[int]:
        await add_row(manager, VM)
        install(manager, {VM: guest}, missing=frozenset({VM}))
        without = await manager.workspaces.run_pass()
        install(manager, {VM: guest})
        return [without, await manager.workspaces.run_pass()]

    assert harness.run(rows_only(body)) == [0, 1]
    assert guest.removed == [child]
    assert [(line["removed"], line["failed"]) for line in lines(harness)] == [(0, 1), (1, 0)]


def test_at_most_a_batch_per_vm_and_pass(harness: Harness, monkeypatch: Any) -> None:
    monkeypatch.setattr(workspaces, "BATCH", 2)
    knows_remove(harness)
    children = [ended(harness, VM, ago=(5 - index) * HOUR, depth=1) for index in range(3)]
    guest = Guest()

    async def body(manager: VmManager) -> list[int]:
        await add_row(manager, VM)
        install(manager, {VM: guest})
        return [await manager.workspaces.run_pass(), await manager.workspaces.run_pass()]

    assert harness.run(rows_only(body)) == [2, 1]
    assert guest.removed == children  # oldest end first
    assert lines(harness)[0] == {"vm_id": VM, "removed": 2, "failed": 0, "kept": 0, "more": 1}


def test_a_vm_without_candidates_logs_nothing_and_its_memory_goes_with_it(harness: Harness) -> None:
    knows_remove(harness)

    async def body(manager: VmManager) -> dict[str, set[str]]:
        await add_row(manager, VM)
        install(manager, {VM: Guest()})
        manager.workspaces.done = {"vm-0000dead": {"x"}}
        assert await manager.workspaces.run_pass() == 0
        return manager.workspaces.done

    assert harness.run(rows_only(body)) == {VM: set()}
    assert lines(harness) == []


def test_the_store_reads_of_the_pass(harness: Harness) -> None:
    async def body(manager: VmManager) -> Any:
        await add_row(manager, VM)
        old = ended(harness, VM, ago=3 * HOUR, depth=1)
        new = ended(harness, VM, ago=HOUR)
        harness.session(VM, WG_A, "working")
        window = await records.ended_on(manager.env.db, VM, after=NOW - 4 * HOUR, before=NOW)
        known = await records.sessions_at(manager.env.db, [old, str(uuid.uuid4())])
        return window, known, await records.sessions_at(manager.env.db, []), old, new

    window, known, empty, old, new = harness.run(rows_only(body))
    assert [(item.id, item.depth, item.state, item.vm_id) for item in window] == [
        (old, 1, "stopped", VM), (new, 0, "stopped", VM),
    ]  # fmt: skip
    assert list(known) == [old]
    assert empty == {}
