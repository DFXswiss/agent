"""U-HUB-outbox-ahead (ADR-048, a start passes the backlog): the steps `vm_assigning` and `vm_ready` of a start come
before the older items of their device (`agent_hub.outbox.ahead`). The stream position, the receipts and the gap rule
stay as they are, the copies in the queue change nothing, and a session the hub ended is never confirmed."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.failover import watchdog
from agent_hub.outbox import ahead
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.events.support import Json
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.outbox.support import Outbox, item, sample
from tests.platform.hub.tasks.support import frames

BEHIND = 40
"""The older items of the device the hub has not seen when the steps come."""


class Start:
    """A session placed on one of the scene's devices, and the two steps of its start as the runner writes them."""

    def __init__(self, outbox: Outbox) -> None:
        self.outbox = outbox
        self.session = outbox.desk.started()[1]
        scene = outbox.scene
        placed = outbox.desk.session(self.session)["device_id"]
        self.device: Actor = scene.device if placed == scene.device.id else scene.other_device
        first = outbox.transition(0, self.session, "vm_assigning")
        outbox.hub.clock.advance(1)
        self.steps = [first["body"], outbox.transition(0, self.session, "vm_ready", vm_id="vm-0000e001")["body"]]

    def items(self, first: int = BEHIND + 1) -> list[Json]:
        return [item(first + place, "session_transition", body) for place, body in enumerate(self.steps)]

    def ahead(self, *items: Json) -> Json:
        response = self.outbox.push(*(items or self.items()), device=self.device, ahead=True)
        assert response.status_code == 200, response.text
        return dict(response.json())

    def queue(self, *items: Json) -> list[tuple[int, str, str | None]]:
        return self.outbox.statuses(*items, device=self.device)

    def metrics(self, seq: int) -> Json:
        return item(seq, "metrics", {"samples": [sample("session", self.session, self.outbox.now(seq / 1000))]})

    @property
    def state(self) -> str:
        return str(self.outbox.desk.session(self.session)["state"])

    def stored(self) -> list[tuple[Any, ...]]:
        return self.outbox.desk.rows(
            "SELECT state, ahead FROM hub.session_transition WHERE session_id = %s ORDER BY seq", self.session
        )


@pytest.fixture
def start(outbox: Outbox) -> Start:
    return Start(outbox)


def both(status: str) -> list[Json]:
    return [{"origin_seq": BEHIND + place, "status": status} for place in (1, 2)]


def test_a_start_passes_the_items_before_it_and_they_follow_in_their_order(outbox: Outbox, start: Start) -> None:
    """The hub takes the start while `BEHIND` older items are missing; it still asks for the first of them, stores each
    once, and the copies of the steps in the queue change nothing."""
    assert start.ahead() == {"acked_through": 0, "results": both("ok")}
    assert start.state == "vm_ready"
    assert (outbox.position(start.device), outbox.receipts(start.device)) == (0, [])
    # the gap rule as before: an item behind the missing ones is refused and names the one the hub expects
    early = outbox.push(start.metrics(BEHIND + 3), device=start.device)
    assert (early.status_code, early.json()["error"]) == (409, "origin_seq_gap")
    assert early.json()["detail"] == {"expected": 1}
    older = [start.metrics(seq) for seq in range(1, BEHIND + 1)]
    answered = start.queue(*older, *start.items(), start.metrics(BEHIND + 3))
    assert answered == [
        *((seq, "ok", None) for seq in range(1, BEHIND + 1)),
        (BEHIND + 1, "replayed", None),  # the session has gone on since this step
        (BEHIND + 2, "ok", None),  # the state it is in
        (BEHIND + 3, "ok", None),
    ]
    assert outbox.position(start.device) == BEHIND + 3
    assert [(seq, status) for seq, _kind, status, _error in outbox.receipts(start.device)] == [
        (seq, "ok") for seq in range(1, BEHIND + 4)
    ]
    assert outbox.rejected_audit() == []
    assert start.stored() == [("requested", False), ("vm_assigning", True), ("vm_ready", True)]
    audited = outbox.desk.rows(
        "SELECT action FROM hub.audit WHERE session_id = %s AND action IN ('session.vm_assigning', 'session.vm_ready')"
        " ORDER BY seq",
        start.session,
    )
    assert audited == [("session.vm_assigning",), ("session.vm_ready",)]


def test_a_position_that_exists_is_named_and_only_the_missing_step_may_come(outbox: Outbox, start: Start) -> None:
    """The queue had brought `vm_assigning`; the push names the stream position as it stands."""
    first, second = start.items(first=2)
    assert start.queue(start.metrics(1), first) == [(1, "ok", None), (2, "ok", None)]
    assert start.ahead(second) == {"acked_through": 2, "results": [{"origin_seq": 3, "status": "ok"}]}
    assert start.queue(second) == [(3, "ok", None)]
    assert start.stored() == [("requested", False), ("vm_assigning", False), ("vm_ready", True)]


def test_the_second_copy_of_a_step_brings_no_former_vm_back(outbox: Outbox, start: Start) -> None:
    """Review 2 of #5026: the copy in the queue wrote the VM of the step again while the session was still at it. A new
    report of the same state still counts."""

    def vm() -> str:
        return str(outbox.desk.session(start.session)["vm_id"])

    start.ahead()
    assert vm() == "vm-0000e001"
    outbox.desk.execute("UPDATE hub.session SET vm_id = 'vm-0000e002' WHERE id = %s", start.session)
    assert start.ahead()["results"][1]["status"] == "ok"
    assert start.queue(*start.items(first=1)) == [(1, "replayed", None), (2, "ok", None)]
    assert vm() == "vm-0000e002"
    outbox.hub.clock.advance(1)
    again = outbox.transition(3, start.session, "vm_ready", vm_id="vm-0000e003")
    assert start.queue(again) == [(3, "ok", None)]
    assert vm() == "vm-0000e003"
    assert [state for state, _ahead in start.stored()] == ["requested", "vm_assigning", "vm_ready"]


@pytest.mark.parametrize(
    ("state", "answer"), [("vm_ready", "ok"), ("sandbox_ready", "replayed"), ("failed", "replayed")]
)
def test_the_second_copy_names_the_pool_vm_the_first_could_not(
    outbox: Outbox, start: Start, published: MemoryPublisher, state: str, answer: str
) -> None:
    """Review 1 of #5128: a VM from the pool belongs to no workgroup at the hub until its own item of the queue comes,
    so the step ahead of that item names no VM. Its copy behind the item does, also once the session has gone on, and
    the page hears of it; an ended session stays as it is."""
    outbox.desk.execute("UPDATE hub.device SET features = '{vm.choice}' WHERE id = %s", start.device.id)
    pool, taken = outbox.vm(1, "vm-0000e001", wg=None), outbox.vm(2, "vm-0000e001")
    assert start.queue(pool) == [(1, "ok", None)]
    start.ahead()
    if state != "vm_ready":
        outbox.desk.transition(start.session, state, "stalled" if state == "failed" else None, device=start.device)
    assert (start.state, outbox.desk.session(start.session)["vm_id"]) == (state, None)
    published.clear()
    assert start.queue(taken, *start.items(first=3)) == [(2, "ok", None), (3, "replayed", None), (4, answer, None)]
    named = [] if state == "failed" else ["vm-0000e001"]
    assert [frame["session"]["vm_id"] for frame in frames(published, "session")] == named
    assert outbox.desk.session(start.session)["vm_id"] == (named[0] if named else None)
    assert start.state == state


OLD, NEW = "vm-0000e001", "vm-0000e002"


@pytest.mark.parametrize("stands", ["sandbox_ready", "prompt_delivering"])
def test_a_later_copy_corrects_the_vm_of_a_start_that_was_set_up_again(
    outbox: Outbox, start: Start, published: MemoryPublisher, stands: str
) -> None:
    """Review 1 of #5730: the start went on on another VM of the pool. Every step came ahead of the items of both VMs,
    so none could name its own; the copy of `vm_ready` names the old one, and that of the step the session is still in
    the new one, which the page hears of. The same copies again bring the old one not back."""
    outbox.desk.execute("UPDATE hub.device SET features = '{vm.choice}' WHERE id = %s", start.device.id)
    pool = [outbox.vm(seq, name, wg=None) for seq, name in enumerate((OLD, NEW), start=1)]
    assert start.queue(*pool) == [(1, "ok", None), (2, "ok", None)]
    taken = [outbox.vm(seq, name) for seq, name in enumerate((OLD, NEW), start=3)]
    later = ["sandbox_ready", "agent_starting", "prompt_delivering"]
    for state in later[: later.index(stands) + 1]:
        outbox.hub.clock.advance(1)
        start.steps.append(outbox.transition(0, start.session, state, vm_id=NEW)["body"])
    start.ahead()
    assert (start.state, outbox.desk.session(start.session)["vm_id"]) == (stands, None)
    published.clear()
    copies = start.items(first=5)
    answers = [(seq, "replayed", None) for seq in range(5, 4 + len(copies))]
    assert start.queue(*taken, *copies) == [(3, "ok", None), (4, "ok", None), *answers, (4 + len(copies), "ok", None)]
    told = frames(published, "session")
    assert [(frame["session"]["vm_id"], frame.get("vm_corrected")) for frame in told] == [(OLD, None), (NEW, True)]
    assert {frame["transition"]["state"] for frame in told} == {stands}  # the mark alone tells which one is newer
    assert outbox.desk.session(start.session)["vm_id"] == NEW
    assert [result["status"] for result in start.ahead()["results"]] == ["replayed"] * (len(copies) - 1) + ["ok"]
    assert outbox.desk.session(start.session)["vm_id"] == NEW


def test_a_repeat_ahead_corrects_no_vm(outbox: Outbox, start: Start) -> None:
    """A repeat after a lost answer may be older than what the queue brought since, so it names a missing VM alone."""
    outbox.hub.clock.advance(1)
    start.steps.append(outbox.transition(0, start.session, "sandbox_ready", vm_id=OLD)["body"])
    start.ahead()
    outbox.desk.execute("UPDATE hub.session SET vm_id = %s WHERE id = %s", NEW, start.session)
    assert start.ahead()["results"][-1]["status"] == "ok"
    assert outbox.desk.session(start.session)["vm_id"] == NEW


def test_a_marked_frame_names_the_vm_a_step_brings(outbox: Outbox, start: Start, published: MemoryPublisher) -> None:
    """Review 2 of #5765: the frame of the step is read before its VM is stored, so the page showed the former one until
    the next event. A frame of its own follows, also for a report of the same state; one without news has none."""
    start.ahead()
    outbox.hub.clock.advance(1)
    assert start.queue(*start.items(first=1)) == [(1, "replayed", None), (2, "ok", None)]
    published.clear()
    moved = outbox.transition(3, start.session, "sandbox_ready", vm_id=NEW)
    assert start.queue(moved) == [(3, "ok", None)]
    outbox.hub.clock.advance(1)
    again = outbox.transition(4, start.session, "sandbox_ready", vm_id=OLD)
    assert start.queue(again) == [(4, "ok", None)]
    outbox.hub.clock.advance(1)
    same = outbox.transition(5, start.session, "agent_starting", vm_id=OLD)
    assert start.queue(same) == [(5, "ok", None)]
    sent = frames(published, "session")
    told = [(frame["session"]["vm_id"], frame.get("vm_corrected")) for frame in sent]
    assert told == [(OLD, None), (NEW, True), (OLD, True), (OLD, None)]
    # both corrections name the same transition: only their number says which one is newer
    first, second = (frame["vm_correction"] for frame in sent if "vm_corrected" in frame)
    assert 0 < first < second
    assert ["vm_correction" in frame for frame in sent] == [False, True, True, False]


@pytest.mark.parametrize("whose", ["device", "workgroup"])
def test_a_second_copy_names_no_vm_of_another_device_or_workgroup(outbox: Outbox, start: Start, whose: str) -> None:
    """Review 1 of #5730: the copy is bound to the same VMs as the step itself."""
    outbox.desk.execute("UPDATE hub.device SET features = '{vm.choice}' WHERE id = %s", start.device.id)
    scene = outbox.scene
    other = scene.other_device if start.device is scene.device else scene.device
    if whose == "device":
        assert outbox.statuses(outbox.vm(1, OLD), device=other) == [(1, "ok", None)]
    else:
        assert start.queue(outbox.vm(1, OLD, wg=None)) == [(1, "ok", None)]
    start.ahead()
    first = 1 if whose == "device" else 2
    assert start.queue(*start.items(first=first)) == [(first, "replayed", None), (first + 1, "ok", None)]
    assert outbox.desk.session(start.session)["vm_id"] is None


def test_the_victim_of_a_deadlock_runs_once_more_and_stores_each_step_once(
    outbox: Outbox, start: Start, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs: list[int] = []
    process = ahead.process

    def victim(*args: Any, **options: Any) -> Any:
        found = process(*args, **options)
        runs.append(len(found.results))
        if len(runs) == 1:
            raise psycopg.errors.DeadlockDetected  # after its writes, which are rolled back
        return found

    monkeypatch.setattr(ahead, "process", victim)
    assert start.ahead()["results"] == both("ok")
    assert runs == [2, 2]
    assert start.stored() == [("requested", False), ("vm_assigning", True), ("vm_ready", True)]


def test_a_repeat_after_a_lost_answer_changes_nothing(outbox: Outbox, start: Start) -> None:
    start.ahead()
    again = start.ahead()
    assert [result["status"] for result in again["results"]] == ["replayed", "ok"]
    outbox.desk.transition(start.session, "sandbox_ready", device=start.device)
    assert start.ahead()["results"] == both("replayed")
    assert start.state == "sandbox_ready"
    assert [state for state, _ahead in start.stored()] == ["requested", "vm_assigning", "vm_ready", "sandbox_ready"]


def test_a_repeat_never_confirms_a_session_the_hub_ended_meanwhile(outbox: Outbox, start: Start) -> None:
    """The hub took the steps, its answer was lost and it ended the session: `replayed`, never `ok`, ahead and with the
    queue, so the runner reads the session's state."""
    start.ahead()
    outbox.desk.transition(start.session, "failed", "stalled", device=start.device)
    assert start.ahead()["results"] == both("replayed")
    assert start.queue(*start.items(first=1)) == [(1, "replayed", None), (2, "replayed", None)]
    assert start.state == "failed"
    assert outbox.rejected_audit() == []


def test_a_session_the_hub_withdrew_before_is_refused(outbox: Outbox, start: Start) -> None:
    """The state machine decides as for the queue. The refusal stores and audits nothing ahead; the item of the queue
    is refused and audited as before."""
    outbox.desk.transition(start.session, "failed", "stalled", device=start.device)
    refused = {"status": "rejected", "error": "request_invalid", "state": "failed"}
    assert start.ahead()["results"] == [{"origin_seq": BEHIND + place, **refused} for place in (1, 2)]
    assert (outbox.receipts(start.device), outbox.rejected_audit()) == ([], [])
    assert start.queue(*start.items(first=1)) == [(seq, "rejected", "request_invalid") for seq in (1, 2)]
    assert len(outbox.rejected_audit()) == 2


def test_a_session_of_another_device_is_refused(outbox: Outbox, start: Start) -> None:
    scene = outbox.scene
    other = scene.other_device if start.device is scene.device else scene.device
    response = outbox.push(*start.items(), device=other, ahead=True)
    assert response.status_code == 200, response.text
    assert [(r["status"], r["error"]) for r in response.json()["results"]] == [("rejected", "forbidden")] * 2
    assert start.state == "requested"


@pytest.mark.parametrize("case", ["kind", "sessions", "order", "twice", "state", "resync", "numbers"])
def test_only_the_steps_of_one_start_may_come_ahead(outbox: Outbox, start: Start, case: str) -> None:
    first, second = start.items()
    items = {
        "kind": [first, start.metrics(BEHIND + 2)],
        "sessions": [first, {**second, "body": {**second["body"], "session_id": outbox.session()[1]}}],
        "order": [{**second, "origin_seq": BEHIND + 1}, {**first, "origin_seq": BEHIND + 2}],
        "twice": [first, {**first, "origin_seq": BEHIND + 2}],
        "state": [outbox.transition(BEHIND + 1, start.session, "idle")],
        "resync": [outbox.transition(BEHIND + 1, start.session, "vm_ready", resync=True)],
        "numbers": [{**first, "origin_seq": BEHIND + 2}, {**second, "origin_seq": BEHIND + 1}],
    }[case]
    response = outbox.push(*items, device=start.device, ahead=True)
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
    assert start.state == "requested"


def test_a_step_on_time_does_not_hide_how_far_the_reports_run_behind(outbox: Outbox, start: Start) -> None:
    """The delay of a device is read from its newest transition (`watchdog.LAG_SQL`), which the placement and the
    limits of its sessions go by: a step that passed the backlog says nothing of it."""
    desk, device = outbox.desk, UUID(str(start.device.id))
    late = timedelta(seconds=300)
    desk.transition(start.session, "vm_assigning", device=start.device, at=outbox.hub.clock() - late)
    ready = outbox.transition(BEHIND, start.session, "vm_ready")
    assert start.ahead(ready)["results"] == [{"origin_seq": BEHIND, "status": "ok"}]
    assert start.state == "vm_ready"
    with outbox.hub.pool.connection() as connection:
        assert watchdog.report_lag(connection, device, outbox.hub.clock()) == late


def test_a_push_of_the_queue_that_runs_holds_no_start_back(outbox: Outbox, start: Start) -> None:
    """The row of the device's stream is locked for as long as a push of the queue runs; the steps do not need it."""
    assert start.queue(start.metrics(1)) == [(1, "ok", None)]
    with outbox.hub.pool.connection() as running, running.transaction():
        running.execute("SELECT 1 FROM hub.device_stream WHERE device_id = %s FOR UPDATE", (start.device.id,))
        assert start.ahead()["results"] == both("ok")
