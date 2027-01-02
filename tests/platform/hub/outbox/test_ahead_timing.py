"""U-HUB-outbox-timing (rule E-87, ADR-4525) for ADR-048, a start passes the backlog: `POST /v1/device/outbox` with
`ahead`, all steps of a start before its first turn, and the same steps with the queue beside it.

The audit chain is seeded with `AUDIT_ROWS` rows, `hub.session` and `hub.vm` with `SESSIONS` and `VMS` rows, and
`hub.session_transition` with `PER_SESSION` rows of each seeded session, all quieted. Each form runs `CALLS` pushes of
these steps, each of a session set back to `requested`, measured at the hub from the request handed to the application
to its last byte; every step from `vm_ready` on names its VM, as the runner does. The first report comes to a session
with that VM, without one and with another one: in the last two it writes the VM and reads the session for a frame more
(`handlers_session.CORRECT_VM`). The second copies are those of steps that came ahead: each is looked up among the
transitions (`transitions.TAKEN`). Once the session works, they give it the VM it has not (`handlers_session.FILL_VM`);
while it is still in the last of the steps, that one corrects its VM (`handlers_session.CORRECT_VM`). The pushes that
only prepare a second copy count in no figure. Every push is held to the maximum of the endpoint; the suite's guard
judges the statements. The figures, with the slowest statement of each form, are printed (`pytest -s`)."""

from __future__ import annotations

import gc
from collections.abc import Callable

import pytest

from agent_hub.http import timing
from agent_hub.outbox.ahead import STATES as KNOWN
from agent_hub.outbox.handlers_session import CORRECT_VM, FILL_VM
from agent_hub.sessions.transitions import TAKEN
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.autofix.test_autofix_timing import Timer
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.events.support import Json
from tests.platform.hub.outbox.support import Outbox
from tests.platform.hub.outbox.test_ahead import Start
from tests.platform.hub.outbox.test_session_wait_timing import BOUND_SECONDS, _figures, seeded
from tests.platform.hub.quiet import quiet
from tests.platform.hub.tasks.support import frames

__all__ = ["seeded"]

CALLS = 50
STATES = KNOWN[:-1]
"""Without the failure, which ends the session."""
SESSIONS = 20_000
VMS = 20_000
PER_SESSION = 10
"""Transitions of one seeded session: a start and some turns."""
VM, FORMER = "vm-00000001", "vm-00000002"
"""The VM of the measured session and another one of its device and workgroup."""
SEED = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
    " SELECT md5('seeded-task-' || n)::uuid, t.org_id, t.wg_id, t.owner_id, 'working', now(), now(), now()"
    " FROM hub.task t, generate_series(1, %(sessions)s) n WHERE t.id = %(task)s",
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, vm_id, depth, state, created_at,"
    " ended_at) SELECT md5('seeded-session-' || n)::uuid, md5('seeded-task-' || n)::uuid, s.org_id, s.wg_id,"
    " s.owner_id, s.device_id, 'vm-' || lpad(to_hex(n), 8, '0'), 0, 'stopped', now(), now()"
    " FROM hub.session s, generate_series(1, %(sessions)s) n WHERE s.id = %(session)s",
    "INSERT INTO hub.vm (id, device_id, wg_id, state, golden_version, cpus, memory_mib, disk_gib, created_at, state_at)"
    " SELECT 'vm-' || lpad(to_hex(n), 8, '0'), s.device_id, s.wg_id, CASE WHEN n <= 20 THEN 'running' ELSE 'deleted'"
    " END, 'timing', 2, 4096, 30, now(), now() FROM hub.session s, generate_series(1, %(vms)s) n"
    " WHERE s.id = %(session)s",
    "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)"
    " SELECT md5('seeded-session-' || s)::uuid, n, CASE WHEN n <= 5 THEN"
    " (ARRAY['requested', 'vm_assigning', 'vm_ready', 'sandbox_ready', 'agent_starting'])[n]"
    " WHEN n %% 2 = 0 THEN 'working' ELSE 'idle' END, now(), now()"
    " FROM generate_series(1, %(sessions)s) s, generate_series(1, %(each)s) n",
)


@pytest.fixture
def history(seeded: Outbox, migrated_db: HubDatabase) -> Outbox:
    """Sessions of their own with their tasks, VMs and transitions, written as the server's superuser."""
    task, session = seeded.session()
    values = {"task": task, "session": session, "sessions": SESSIONS, "vms": VMS, "each": PER_SESSION}
    with migrated_db.admin() as connection, connection.transaction():
        connection.execute("SELECT set_config('agent_hub.restoring', 'on', true)")  # no trigger reads their sessions
        for statement in SEED:
            connection.execute(statement, values)
    quiet(migrated_db, "hub.task", "hub.session", "hub.vm", "hub.session_transition")
    return seeded


@pytest.mark.timing
def test_the_steps_of_a_start_hold_the_bound_ahead_with_the_queue_and_again(
    history: Outbox, published: MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    outbox = history
    start = Start(outbox)
    outbox.desk.execute("UPDATE hub.vm SET device_id = %s WHERE id = ANY(%s)", start.device.id, [VM, FORMER])
    # as every current runner: the hub gives a session without a VM none by itself
    outbox.desk.execute("UPDATE hub.device SET features = '{vm.choice}' WHERE id = %s", start.device.id)
    timer = Timer(outbox.hub.app.middleware_stack)
    monkeypatch.setattr(outbox.hub.app, "middleware_stack", timer)
    position = 0
    figures = timing.Timings()

    def push(steps: list[Json], ahead: bool, expected: str, last: str | None = None) -> float:
        nonlocal position
        response = outbox.push(*steps, device=start.device, ahead=ahead)
        answers = [*[expected] * (len(STATES) - 1), last or expected]
        assert [result["status"] for result in response.json()["results"]] == answers
        position += 0 if ahead else len(STATES)
        return timer.seen[-1]

    def steps(vm: str | None = VM) -> list[Json]:
        outbox.hub.clock.advance(0.01)  # a start of its own each time: a step is known again by its device time
        outbox.desk.execute("UPDATE hub.session SET state = 'requested', vm_id = %s WHERE id = %s", vm, start.session)
        return [
            outbox.transition(
                position + place, start.session, state, **({} if state == "vm_assigning" else {"vm_id": VM})
            )
            for place, state in enumerate(STATES, start=1)
        ]

    def first(ahead: bool, vm: str | None) -> float:
        """The first report of the steps of a session with the VM `vm` before them."""
        given = steps(vm)
        published.clear()
        seconds = push(given, ahead, "ok")
        corrected = [frame["session"]["vm_id"] for frame in frames(published, "session") if "vm_corrected" in frame]
        assert corrected == ([] if vm == VM else [VM])
        return seconds

    def again(state: str, vm: str | None, last: str) -> float:
        copies = steps()
        monkeypatch.setattr(timing, "TIMINGS", timing.Timings())  # what only prepares the second copy
        push(copies, True, "ok")
        # as after steps that came before the VM's own item (None), or with the VM of the start before (`FORMER`)
        outbox.desk.execute("UPDATE hub.session SET state = %s, vm_id = %s WHERE id = %s", state, vm, start.session)
        monkeypatch.setattr(timing, "TIMINGS", figures)
        seconds = push(copies, False, "replayed", last)
        assert outbox.desk.session(start.session)["vm_id"] == VM
        return seconds

    forms: dict[str, tuple[Callable[[], float], tuple[str, ...]]] = {
        "ahead": (lambda: first(True, VM), (CORRECT_VM,)),
        "ahead, no VM before": (lambda: first(True, None), (CORRECT_VM,)),
        "ahead, another VM before": (lambda: first(True, FORMER), (CORRECT_VM,)),
        "with the queue": (lambda: first(False, VM), (CORRECT_VM,)),
        "with the queue, no VM before": (lambda: first(False, None), (CORRECT_VM,)),
        "with the queue, another VM before": (lambda: first(False, FORMER), (CORRECT_VM,)),
        "again, VM missing": (lambda: again("working", None, "replayed"), (TAKEN, FILL_VM)),
        "again, VM corrected": (lambda: again(STATES[-1], FORMER, "ok"), (TAKEN, FILL_VM, CORRECT_VM)),
    }
    over = {}
    for name, (form, needed) in forms.items():
        form()  # warm
        gc.collect()
        figures = timing.Timings()
        monkeypatch.setattr(timing, "TIMINGS", figures)
        seen = [form() for _call in range(CALLS)]
        print(_figures(f"POST /v1/device/outbox start {name}", seen))
        ran = [one for one in figures.snapshot().statements if one.owner.endswith("/v1/device/outbox")]
        slowest = max(ran, key=lambda one: one.largest)
        print(f"  slowest statement {slowest.largest * 1000:.1f} ms: {slowest.shape.text[:100]!r}")
        assert {timing.shape_of(text).digest for text in needed} <= {one.shape.digest for one in ran}
        if max(seen) > BOUND_SECONDS:
            over[name] = f"{max(seen) * 1000:.1f} ms"
    assert not over, over
