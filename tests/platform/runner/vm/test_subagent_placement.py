"""U-RUN-vm ADR-075 addendum 9: a child runs in the VM the hub names for it, its parent's or another one (`child_vm`,
rule E-110). A VM of an older golden drains while no new child is named there, and the switch to the newest golden and
`agent-runner vm replace` then move it; a child on the VM itself holds it until it ended.

Lima is the fake of `guests.py` with real guest control processes, the store a real PostgreSQL database.
"""

from __future__ import annotations

from .guests import WG_A, Harness, hub_start
from .test_golden_switch import Checkpoints, run_pass
from .test_placement import new_session, sessions, set_state, settings
from .test_vm_replace import replace, request


def family(harness: Harness) -> tuple[str, str, str]:
    """A parent session and its child being started (`depth` 1, the parent's task), both without a VM yet:
    `(parent, child, task)`."""
    parent, child = new_session(harness), new_session(harness)
    task = str(harness.sql("SELECT task_id::text AS t FROM runner.session WHERE id = %s", (parent,))[0]["t"])
    child_of(harness, child, parent, task)
    return parent, child, task


def child_of(harness: Harness, session: str, parent: str, task: str) -> None:
    """Make `session` a child (`depth` 1) of `parent` in `task`."""
    harness.sql(
        "UPDATE runner.session SET task_id = %s, depth = 1, parent_id = %s WHERE id = %s", (task, parent, session)
    )


def test_an_outdated_vm_with_a_working_parent_drains_and_moves_once_its_sessions_are_paused(harness: Harness) -> None:
    """The finding of 2026-12-02: long tasks kept starting subagents on VMs of an older golden, every child held the VM
    (`subagent`), and the switch never ran. Here the hub names the child a new VM; once the parent is paused with its
    checkpoint, the switch moves the old VM while the child still works elsewhere."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    parent, child, task = family(harness)
    old = harness.run(lambda manager: hub_start(manager, WG_A, session_id=parent))
    set_state(harness, parent, "working")
    harness.add_golden("g2", minute=5)

    placed = harness.run(lambda manager: hub_start(manager, WG_A, session_id=child, task_id=task, new=True))
    set_state(harness, child, "working")
    hook = Checkpoints(harness)
    assert run_pass(harness, hook) == []  # the parent works: the VM waits
    set_state(harness, parent, "suspended")  # paused with a complete checkpoint (the hook vouches)

    assert run_pass(harness, hook) == [old.id]
    live = {row["id"]: row["golden_version"] for row in harness.live()}
    assert old.id not in live
    assert live[placed.id] == "g2"
    assert set(live.values()) == {"g2"}
    assert sessions(harness)[child] == (placed.id, "working")


def test_vm_replace_waits_for_a_child_on_the_vm_and_runs_once_it_ended(harness: Harness) -> None:
    """`agent-runner vm replace`: a child that runs on the VM holds it (`subagent`: no checkpoint) until it ended; then,
    with the parent paused, the VM is replaced. A child the hub named another VM does not hold it."""
    harness.add_golden()
    harness.settings = settings(pool_size=0)
    parent, child, task = family(harness)
    vm = harness.run(lambda manager: hub_start(manager, WG_A, session_id=parent))
    set_state(harness, parent, "working")
    placed = harness.run(lambda manager: hub_start(manager, WG_A, session_id=child, task_id=task, new=True))
    earlier = harness.session(vm.id, WG_A, "idle")  # a child placed there before
    child_of(harness, earlier, parent, task)
    set_state(harness, parent, "suspended")
    hook = Checkpoints(harness)
    request(harness, vm.id)

    assert replace(harness, hook) == []
    assert hook.paused == []  # a child is never paused or moved by the switch
    assert {row["id"] for row in harness.live()} == {vm.id, placed.id}
    set_state(harness, earlier, "stopped")
    assert replace(harness, hook) == [vm.id]
    assert vm.id not in {row["id"] for row in harness.live()}
    assert sessions(harness)[child] == (placed.id, "vm_assigning")
