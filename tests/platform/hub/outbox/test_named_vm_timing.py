"""U-HUB-outbox-timing (rule E-87, ADR-1191) for ADR-5880: the pushes of `POST /v1/device/outbox` that touch the VM the
hub named for a session.

- a `vm_state` of a deleted VM, and one of a replaced VM, each of a VM nobody is named for and of one `SESSIONS` open
  sessions are named for. The push only asks whether there is such a session; their next VM is named on the scheduler's
  thread, which runs between two pushes here and counts in no figure;
- a `session_transition` with another VM than the ordered one, which writes the audit row `session.vm_not_ordered`, and
  the same report again, which finds that row.

The audit chain is seeded with `AUDIT_ROWS` rows (`test_session_wait_timing.seeded`), `hub.session`, `hub.vm` and
`hub.session_transition` with those of `test_ahead_timing.history`. Each form runs `CALLS` pushes, measured at the hub
from the request handed to the application to its last byte, and every one is held to the maximum of the endpoint; the
suite's guard judges the statements. The figures, with the slowest statement of each form, are printed (`pytest -s`)."""

from __future__ import annotations

import gc
from collections.abc import Callable

import pytest

from agent_hub.http import timing
from agent_hub.outbox.handlers_session import NOT_ORDERED, SHOWN_SQL
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.vmswitch.outbox import NAMED_SQL
from tests.platform.hub.autofix.test_autofix_timing import Timer
from tests.platform.hub.events.support import Json
from tests.platform.hub.outbox.support import Outbox, new_vm
from tests.platform.hub.outbox.test_ahead_timing import history
from tests.platform.hub.outbox.test_session_wait_timing import BOUND_SECONDS, _figures, seeded

__all__ = ["history", "seeded"]

CALLS = 50
SESSIONS = 20


def judge(name: str, seen: list[float], figures: timing.Timings, needed: str) -> None:
    """Print the figures of a form with its slowest statement; the form ran the statement `needed`."""
    print(_figures(f"POST /v1/device/outbox {name}", seen))
    ran = [one for one in figures.snapshot().statements if one.owner.endswith("/v1/device/outbox")]
    slowest = max(ran, key=lambda one: one.largest)
    print(f"  slowest statement {slowest.largest * 1000:.1f} ms: {slowest.shape.text[:100]!r}")
    assert timing.shape_of(needed).digest in {one.shape.digest for one in ran}


@pytest.mark.timing
def test_the_reports_about_a_named_vm_hold_the_bound(history: Outbox, monkeypatch: pytest.MonkeyPatch) -> None:
    outbox = history
    outbox.desk.execute("UPDATE hub.device SET features = '{vm.choice,vm.named}' WHERE id = %s", outbox.device.id)
    sessions = [outbox.session()[1] for _ in range(SESSIONS)]
    reporting = outbox.session()[1]
    scheduler_signals.bind(outbox.hub.app.state.hub)
    timer = Timer(outbox.hub.app.middleware_stack)
    monkeypatch.setattr(outbox.hub.app, "middleware_stack", timer)
    figures = timing.Timings()
    position = 0

    def push(build: Callable[[int], Json]) -> float:
        nonlocal position
        position += 1
        assert outbox.statuses(build(position)) == [(position, "ok", None)]
        seconds = timer.seen[-1]
        scheduler_signals.wait()
        return seconds

    def gone(named: bool, replaced: bool) -> float:
        vm, successor = new_vm(), new_vm()
        monkeypatch.setattr(timing, "TIMINGS", timing.Timings())  # what only prepares the report
        push(lambda seq: outbox.vm(seq, vm, "running"))
        push(lambda seq: outbox.vm(seq, successor, "running"))
        if named:
            outbox.desk.execute("UPDATE hub.session SET named_vm_id = %s WHERE id = ANY(%s::uuid[])", vm, sessions)
        monkeypatch.setattr(timing, "TIMINGS", figures)
        more = {"replaced_by": successor} if replaced else {}
        seconds = push(lambda seq: outbox.vm(seq, vm, "deleted", **more))
        left = outbox.desk.rows("SELECT count(*) FROM hub.session WHERE named_vm_id = %s AND ended_at IS NULL", vm)
        assert left == [(0,)]
        return seconds

    states = ["idle", "working"]

    def report(vm: str) -> float:
        states.reverse()
        return push(lambda seq: outbox.transition(seq, reporting, states[1], vm_id=vm))

    def not_ordered() -> float:
        return report(new_vm())

    known = [new_vm(), new_vm()]

    def again() -> float:
        known.reverse()
        return report(known[0])

    outbox.desk.execute("UPDATE hub.session SET named_vm_id = %s WHERE id = %s", new_vm(), reporting)
    forms: dict[str, tuple[Callable[[], float], str]] = {
        "vm_state deleted, not named": (lambda: gone(False, False), NAMED_SQL),
        "vm_state deleted, named": (lambda: gone(True, False), NAMED_SQL),
        "vm_state replaced, not named": (lambda: gone(False, True), NAMED_SQL),
        "vm_state replaced, named": (lambda: gone(True, True), NAMED_SQL),
        "session_transition, another VM": (not_ordered, SHOWN_SQL),
        "session_transition, another VM again": (again, SHOWN_SQL),
    }
    slowest = {}
    for name, (form, needed) in forms.items():
        form()  # warm
        form()
        gc.collect()
        figures = timing.Timings()
        monkeypatch.setattr(timing, "TIMINGS", figures)
        seen = [form() for _call in range(CALLS)]
        judge(name, seen, figures, needed)
        slowest[name] = max(seen)
    assert {name: seconds for name, seconds in slowest.items() if seconds > BOUND_SECONDS} == {}
    # one row for each new VM and for each of the two known ones, however often they were reported
    shown = outbox.desk.rows("SELECT count(*) FROM hub.audit WHERE action = %s", NOT_ORDERED)
    assert shown == [(CALLS + 2 + len(known),)]
