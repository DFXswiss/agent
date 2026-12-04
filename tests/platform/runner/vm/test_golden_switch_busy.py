"""U-RUN-vm golden switch (`vm.golden_switch`, ADR-093 section 1 step 3, addendum of 2026-12-04): a VM that is retired
for a newer golden is never stopped under a running agent of a live session. Right before `limactl stop`, after the
final checkpoints, the switch reads the agent units of the VM (`GoldenSwitch._still_free`): a unit of a session on the
VM that has not ended - also one the store shows paused - or a VM that cannot be asked leaves the VM running, and the
switch moves it in a later pass; a unit left over from an ended session holds nothing. Lima is the fake of
`guests.py`, the store a real PostgreSQL database."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from agent_runner.vm import golden_switch, records
from agent_runner.vm.lifecycle import VmManager

from .guests import GOLDEN, WG_A, Harness
from .test_golden_switch import Checkpoints, outdated_running, run_pass, upgrades

SINCE = "2026-11-21T12:00:00.000Z"
STRAY = "0193002d-0000-7000-8000-0000000000ff"
"""A session the store does not know (its row is gone)."""


def units(*session_ids: str) -> tuple[int, str, str]:
    """The answer of `systemctl list-units agent-session-*` with these sessions' agent units active."""
    line = "agent-session-{}.service loaded active running /usr/bin/agent-launch\n"
    return 0, "".join(line.format(sid) for sid in session_ids), ""


def stops(harness: Harness) -> list[str]:
    return [argv[-1] for argv, _timeout in harness.fake.calls if argv[0] == "stop"]


def logged(harness: Harness, event: str) -> list[dict[str, Any]]:
    return [fields for name, fields in harness.logs if name == event]


def test_an_agent_that_still_runs_keeps_the_vm_running_although_the_store_shows_it_paused(harness: Harness) -> None:
    """The store shows every session paused, but the VM still runs the agent unit of one of them: the VM is not
    stopped, the switch waits with the hold, and nothing is ended. Once no agent runs there any more, it moves."""
    row = outdated_running(harness)
    paused = harness.session(row.id, WG_A, "suspended")
    other = harness.session(row.id, WG_A, "suspended")
    hook = Checkpoints(harness)
    harness.fake.shell_answers["other"] = units(paused)

    assert run_pass(harness, hook) == []
    assert hook.flushed == [(row.id, "running")]  # the final checkpoints were taken, the stop was not
    assert stops(harness) == []
    assert [(item["id"], item["state"], item["golden_version"]) for item in harness.live()] == [
        (row.id, "running", GOLDEN)
    ]
    assert logged(harness, "vm.golden_stop_held") == [{"vm_id": row.id, "reason": "agent_running", "holds": 1}]
    status = upgrades(harness, row.id)[-1]
    assert status["state"] == "waiting"
    assert status["holds"] == [{"reason": "session_active", "session_id": paused, "since": SINCE}]
    assert status["sessions"] == sorted([paused, other])
    states = {item["state"] for item in harness.sql("SELECT state FROM runner.session")}
    assert states == {"suspended"}  # nothing ended
    probes = [argv for argv, _timeout in harness.fake.calls if argv[0] == "shell" and "list-units" in argv]
    assert len(probes) == 1

    harness.fake.shell_answers["other"] = units()
    assert run_pass(harness, hook) == [row.id]
    assert [item["golden_version"] for item in harness.live()] == ["g2"]


Passes = tuple[list[list[str]], bool]


def passes(harness: Harness, hook: Checkpoints, count: int, *, recovered: bool = False) -> Passes:
    """`count` passes of one switch (one daemon), what each replaced, and whether the VM still carried the mark of an
    unhealthy restart afterwards (`recovered`: set before the first pass)."""

    async def body(manager: VmManager) -> Passes:
        manager.retire = hook.retire()
        manager.golden_switch.hub_reads_status = True
        [row] = await records.live(manager.env.db, "running")
        if recovered:
            manager._recovered.add(row.id)
        found = [await manager.golden_switch.run_pass() for _ in range(count)]
        return found, row.id in manager._recovered

    result: Passes = harness.run(body)
    return result


def test_a_vm_held_at_the_last_check_keeps_one_status_and_its_since(harness: Harness) -> None:
    """Pass after pass the VM stays held by the same running agent: the hub gets its `waiting` status once (never a
    `switching` in between), and the hold keeps the time it was first seen."""
    row = outdated_running(harness)
    paused = harness.session(row.id, WG_A, "suspended")
    hook = Checkpoints(harness)
    harness.fake.shell_answers["other"] = units(paused)

    async def body(manager: VmManager) -> None:
        manager.retire = hook.retire()
        manager.golden_switch.hub_reads_status = True
        await manager.golden_switch.run_pass()
        harness.now += timedelta(minutes=5)
        await manager.golden_switch.run_pass()

    harness.run(body)
    statuses = upgrades(harness, row.id)
    assert [status["state"] for status in statuses] == ["waiting"]
    assert statuses[0]["holds"] == [{"reason": "session_active", "session_id": paused, "since": SINCE}]
    assert logged(harness, "vm.golden_stop_held") == [{"vm_id": row.id, "reason": "agent_running", "holds": 1}] * 2


def test_a_vm_that_cannot_be_asked_for_its_agents_is_not_stopped_until_the_bound(harness: Harness) -> None:
    """`limactl shell` does not answer: nothing is concluded, so nothing is stopped - the hold names no session, and
    the VM keeps its mark of an unhealthy restart. After `MAX_UNREAD` such passes the next one stops the VM on the
    store's judgement (its sessions are paused): a read that keeps failing never pins the VM for ever."""
    row = outdated_running(harness)
    harness.session(row.id, WG_A, "suspended")
    hook = Checkpoints(harness)
    harness.fake.shell_answers["other"] = (1, "", "Failed to connect to bus\n")

    found, recovered = passes(harness, hook, golden_switch.MAX_UNREAD, recovered=True)
    assert found == [[]] * golden_switch.MAX_UNREAD
    assert recovered  # left running: the health pass still stops it for good the next time
    assert stops(harness) == []
    assert [item["state"] for item in harness.live()] == ["running"]
    held = {"vm_id": row.id, "reason": "agent_unknown", "holds": 1}
    assert logged(harness, "vm.golden_stop_held") == [held] * golden_switch.MAX_UNREAD
    assert upgrades(harness, row.id)[-1]["holds"] == [{"reason": "session_active", "since": SINCE}]

    found, _recovered = passes(harness, hook, golden_switch.MAX_UNREAD + 1)
    assert found[-1] == [row.id]
    assert logged(harness, "vm.golden_stop_unread") == [{"vm_id": row.id, "passes": golden_switch.MAX_UNREAD + 1}]
    assert [item["golden_version"] for item in harness.live()] == ["g2"]


def test_a_read_that_answers_again_starts_the_count_anew(harness: Harness) -> None:
    """A failed read, then one that finds the agent still running, then failed reads again: the bound counts only
    failed reads in a row, so the VM stays running."""
    row = outdated_running(harness)
    paused = harness.session(row.id, WG_A, "suspended")
    hook = Checkpoints(harness)
    answers = [(1, "", "boom\n"), units(paused)] + [(1, "", "boom\n")] * golden_switch.MAX_UNREAD

    def answer(argv: list[str]) -> None:
        if argv[0] == "shell" and "list-units" in argv:
            harness.fake.shell_answers["other"] = answers.pop(0)

    harness.fake.hook = answer
    found, _recovered = passes(harness, hook, golden_switch.MAX_UNREAD + 2)
    assert found == [[]] * (golden_switch.MAX_UNREAD + 2)
    assert logged(harness, "vm.golden_stop_unread") == []
    assert [item["state"] for item in harness.live()] == ["running"]


def test_a_vm_without_live_sessions_is_not_asked(harness: Harness) -> None:
    """No session on the VM could hold it, so its units are not read - a failing read cannot keep it either."""
    row = outdated_running(harness)
    harness.session(row.id, WG_A, "stopped")
    hook = Checkpoints(harness)
    harness.fake.shell_answers["other"] = (1, "", "Failed to connect to bus\n")

    assert run_pass(harness, hook) == [row.id]
    probes = [argv for argv, _timeout in harness.fake.calls if argv[0] == "shell" and "list-units" in argv]
    assert probes == []
    assert logged(harness, "vm.golden_stop_held") == []


def test_units_of_ended_sessions_hold_nothing_and_end_with_the_stop(harness: Harness) -> None:
    """A unit that outlived its session - failed (`guest_unreachable`, whose guest stop nobody waited for) or unknown
    to the store - would otherwise keep the VM for ever: it holds nothing, is logged and ends with the stop."""
    row = outdated_running(harness)
    paused = harness.session(row.id, WG_A, "suspended")
    failed = harness.session(row.id, WG_A, "failed")
    hook = Checkpoints(harness)
    harness.fake.shell_answers["other"] = units(failed, STRAY)

    assert run_pass(harness, hook) == [row.id]
    assert logged(harness, "vm.golden_stop_held") == []
    assert logged(harness, "vm.golden_stop_strays") == [{"vm_id": row.id, "units": 2}]
    assert stops(harness)  # the old VM was stopped before it was replaced
    assert [item["golden_version"] for item in harness.live()] == ["g2"]
    assert upgrades(harness, row.id)[-1]["sessions"] == [paused]


def test_a_resting_child_and_an_agentless_vm_do_not_hold_the_last_check(harness: Harness) -> None:
    """The last check counts only running agents: a child that rests with its suspended parent is ended after the stop
    as before (addendum PR-540), and a VM without agent units is stopped."""
    row = outdated_running(harness)
    parent = harness.session(row.id, WG_A, "suspended")
    child = harness.session(row.id, WG_A, "suspended")
    harness.sql("UPDATE runner.session SET depth = 1, parent_id = %s WHERE id = %s", (parent, child))
    hook = Checkpoints(harness)

    assert run_pass(harness, hook) == [row.id]
    assert logged(harness, "vm.golden_stop_held") == []
    assert logged(harness, "vm.golden_stop_strays") == []
    assert hook.released == [[child]]
    assert stops(harness)
