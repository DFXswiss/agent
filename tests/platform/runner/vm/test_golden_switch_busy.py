"""U-RUN-vm golden switch (`vm.golden_switch`, ADR-093 section 1 step 3; incident of 2026-12-04): a VM that is retired
for a newer golden never ends a working session. Right before `limactl stop`, after the final checkpoints, the switch
checks once more (`GoldenSwitch._still_free`): a session that became active meanwhile, or an agent unit that still runs
in the VM although the store shows its session paused, leaves the VM running; the switch waits and moves it in a later
pass, once everything rests. Lima is the fake of `guests.py`, the store a real PostgreSQL database."""

from __future__ import annotations

from typing import Any

from agent_runner.vm.records import VmRow

from .guests import GOLDEN, WG_A, Harness
from .test_golden_switch import Checkpoints, outdated_running, run_pass, upgrades

SINCE = "2026-11-21T12:00:00.000Z"


class Waking(Checkpoints):
    """The final checkpoints take a while; meanwhile the sessions of `wakes` work again (a prompt resumed them)."""

    def __init__(self, harness: Harness) -> None:
        super().__init__(harness)
        self.wakes: set[str] = set()

    async def flush(self, _context: Any, row: VmRow) -> None:
        await super().flush(_context, row)
        for sid in self.wakes:
            self.harness.sql("UPDATE runner.session SET state = 'working' WHERE id = %s", (sid,))
        self.wakes = set()


def units(*session_ids: str) -> tuple[int, str, str]:
    """The answer of `systemctl list-units agent-session-*` with these sessions' agent units active."""
    line = "agent-session-{}.service loaded active running /usr/bin/agent-launch\n"
    return 0, "".join(line.format(sid) for sid in session_ids), ""


def stops(harness: Harness) -> list[str]:
    return [argv[-1] for argv, _timeout in harness.fake.calls if argv[0] == "stop"]


def held_logs(harness: Harness) -> list[dict[str, Any]]:
    return [fields for name, fields in harness.logs if name == "vm.golden_stop_held"]


def test_a_session_that_works_again_during_the_final_checkpoints_keeps_the_vm_running(harness: Harness) -> None:
    """The judgement before the stop found only paused sessions; while the final checkpoints were taken one of them
    worked again. The VM is not stopped: it keeps running with its session, the switch reports the hold and waits."""
    row = outdated_running(harness)
    paused = harness.session(row.id, WG_A, "suspended")
    other = harness.session(row.id, WG_A, "suspended")
    hook = Waking(harness)
    hook.wakes.add(paused)

    assert run_pass(harness, hook) == []
    assert hook.flushed == [(row.id, "running")]  # the final checkpoints were taken, the stop was not
    assert stops(harness) == []
    assert [(item["id"], item["state"], item["golden_version"]) for item in harness.live()] == [
        (row.id, "running", GOLDEN)
    ]
    assert held_logs(harness) == [{"vm_id": row.id, "reason": "session_active", "holds": 1}]
    status = upgrades(harness, row.id)[-1]
    assert status["state"] == "waiting"
    assert status["holds"] == [{"reason": "session_active", "session_id": paused, "since": SINCE}]
    assert status["sessions"] == [other]
    states = {item["id"]: item["state"] for item in harness.sql("SELECT id::text, state FROM runner.session")}
    assert states == {paused: "working", other: "suspended"}  # nothing ended

    # its turn ended and it was paused again: the next pass moves the VM
    harness.sql("UPDATE runner.session SET state = 'suspended' WHERE id = %s", (paused,))
    assert run_pass(harness, hook) == [row.id]
    assert [item["golden_version"] for item in harness.live()] == ["g2"]


def test_an_agent_that_still_runs_keeps_the_vm_running_although_the_store_shows_it_paused(harness: Harness) -> None:
    """The store shows every session paused, but the VM still runs the agent unit of one of them (a turn the store
    does not show yet): the VM is not stopped. Once no agent runs there any more, it moves."""
    row = outdated_running(harness)
    paused = harness.session(row.id, WG_A, "suspended")
    hook = Checkpoints(harness)
    harness.fake.shell_answers["other"] = units(paused)

    assert run_pass(harness, hook) == []
    assert stops(harness) == []
    assert [item["state"] for item in harness.live()] == ["running"]
    assert held_logs(harness) == [{"vm_id": row.id, "reason": "agent_running", "holds": 1}]
    assert upgrades(harness, row.id)[-1]["holds"] == [
        {"reason": "session_active", "session_id": paused, "since": SINCE}
    ]
    probes = [argv for argv, _timeout in harness.fake.calls if argv[0] == "shell" and "list-units" in argv]
    assert len(probes) == 1

    harness.fake.shell_answers["other"] = units()
    assert run_pass(harness, hook) == [row.id]
    assert [item["golden_version"] for item in harness.live()] == ["g2"]


def test_a_vm_that_cannot_be_asked_for_its_agents_is_not_stopped(harness: Harness) -> None:
    """`limactl shell` does not answer: nothing is concluded, so nothing is stopped - the hold names no session."""
    row = outdated_running(harness)
    harness.session(row.id, WG_A, "suspended")
    hook = Checkpoints(harness)
    harness.fake.shell_answers["other"] = (1, "", "Failed to connect to bus\n")

    assert run_pass(harness, hook) == []
    assert stops(harness) == []
    assert [item["state"] for item in harness.live()] == ["running"]
    assert held_logs(harness) == [{"vm_id": row.id, "reason": "agent_unknown", "holds": 1}]
    assert upgrades(harness, row.id)[-1]["holds"] == [{"reason": "session_active", "since": SINCE}]


def test_a_resting_child_and_an_agentless_vm_do_not_hold_the_last_check(harness: Harness) -> None:
    """The last check counts only what works: a child that rests with its suspended parent is ended after the stop as
    before (addendum PR-540), and a VM without agent units is stopped."""
    row = outdated_running(harness)
    parent = harness.session(row.id, WG_A, "suspended")
    child = harness.session(row.id, WG_A, "suspended")
    harness.sql("UPDATE runner.session SET depth = 1, parent_id = %s WHERE id = %s", (parent, child))
    hook = Checkpoints(harness)

    assert run_pass(harness, hook) == [row.id]
    assert held_logs(harness) == []
    assert hook.released == [[child]]
    assert stops(harness)  # the old VM was stopped before it was replaced
