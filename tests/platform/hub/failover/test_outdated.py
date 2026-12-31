"""U-HUB-failover (KONZEPT E-89, ADR-1299 section 3): a new prompt to a device whose runner is below the minimum runner
version is not delivered there - the device counts as offline for it - and the failover sweep continues the resting
session as a successor on a device that meets the minimum, from the newest checkpoint; without such a device the
successor waits `device_outdated` until the rescheduling places it. A running turn is never ended."""

from __future__ import annotations

from datetime import timedelta
from typing import cast
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.device import runner_version
from agent_hub.events import store as events
from agent_hub.failover import outdated
from agent_hub.failover import sweep as failed
from agent_hub.monitor import jobs as monitor_jobs
from agent_hub.scheduler import load, reschedule
from agent_hub.scheduler.core import DEVICE_OUTDATED, NoPlacement
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import TaskRow, lock_task
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.failover.test_sweep import (
    context,
    context_object,
    mains,
    operation,
    routed,
    state,
    sweep,
    two,
    working,
)
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import Desk, hints

__all__ = ["two"]


def _old(desk: Desk, device: Actor, version: int | None = None, *, aged: bool = True) -> None:
    """The device's runner reports `version`, stored as the live channel stores it (`runner_version.record`);
    `aged`: it has been below the minimum for `outdated.GRACE` already, so the sweep moves its resting sessions
    (without it the device is in the grace of a release and they stay)."""
    with desk.hub.pool.connection() as connection, connection.transaction():
        runner_version.record(connection, device.id, runner_version.Reported(version), desk.hub.clock())
    if aged and runner_version.below(version):
        _aged(desk, device)


def _aged(desk: Desk, device: Actor) -> None:
    """The device has been below the minimum since `outdated.GRACE` ago."""
    desk.execute(
        "UPDATE hub.device SET runner_below_since = %s WHERE id = %s", desk.hub.clock() - outdated.GRACE, device.id
    )


def _rest(desk: Desk, task: str, session: str) -> str:
    """The session ends its turn (`idle`) and its device uploads the checkpoint of that turn; its object ID."""
    desk.transition(session, "idle")
    return context_object(desk, task, session)


def _first_reason(desk: Desk, session: str) -> str | None:
    """The reason of the session's first transition (`requested`)."""
    rows = desk.rows("SELECT reason FROM hub.session_transition WHERE session_id = %s AND seq = 1", session)
    return None if not rows else rows[0][0]


def _notices(fleet: Fleet, device: Actor) -> list[str]:
    """The stored notices the device's `GET /v1/device/notices` hands (the `covers` of each listed notice)."""
    answer = fleet.client(device).get("/v1/device/notices")
    assert answer.status_code == 200, answer.text
    return [covered for item in answer.json()["notices"] for covered in item["covers"]]


def _prompted(desk: Desk, task: str) -> str:
    """A follow-up prompt of the writer; its event ID."""
    desk.hub.clock.advance(1)
    response = desk.prompt(desk.scene.writer, task)
    assert response.status_code == 200, response.text
    newest = desk.rows(
        "SELECT id FROM hub.event WHERE task_id = %s AND kind = 'prompt' ORDER BY scope_seq DESC LIMIT 1", task
    )
    return str(newest[0][0])


def test_a_prompt_to_a_resting_session_on_an_old_device_continues_on_a_compliant_one(
    two: Desk, fleet: Fleet, published: MemoryPublisher
) -> None:
    device, other = two.scene.device, two.scene.other_device
    task, lost = working(two)
    _rest(two, task, lost)
    _old(two, device)
    published.clear()
    event = _prompted(two, task)
    # not delivered there: no hint, and the device state withholds it
    assert hints(published, device, kind="prompt") == []
    assert state(fleet, device)["pending_prompts"] == []
    assert sweep(two) == 1
    found = mains(two, task)
    successor = found[1][0]
    # the device did not fail: the ended session and the successor's first transition name `runner_not_updated`
    assert found == [
        (lost, "stopped", "runner_not_updated", device.id, None),
        (successor, "requested", None, other.id, lost),
    ]
    assert _first_reason(two, successor) == "runner_not_updated"
    assert [prompt.event_id for prompt in routed(two, task)[successor].pending] == [event]
    assert [entry["event_id"] for entry in state(fleet, other)["pending_prompts"]] == [event]
    # the successor's row says so, and the device state lists no failover for it (nothing to hand over)
    shown = two.session(successor)
    assert (shown["failover_of"], shown["runner_not_updated"], shown["model_outdated"]) == (lost, True, False)
    assert state(fleet, other)["failovers"] == []
    # nothing more to do
    assert sweep(two) == 0


def test_during_a_release_a_resting_session_is_resumed_in_place(
    two: Desk, fleet: Fleet, published: MemoryPublisher
) -> None:
    """The incident of 2026-12-21: the hub expects a newer runner than the devices run for a while after a release. A
    resting session whose device is below the minimum on a connection younger than `outdated.GRACE` is neither
    stopped nor replaced: its prompt waits, withheld, and the same session takes it once the runner reports the
    minimum."""
    device = two.scene.device
    task, lost = working(two)
    two.transition(lost, "suspended", "model_quota_exhausted")
    # the hub's release: the device connects again and its runner is judged below the minimum
    _old(two, device, aged=False)
    published.clear()
    event = _prompted(two, task)
    assert state(fleet, device)["pending_prompts"] == []
    # well inside the grace, and just before its end: nothing moves
    assert sweep(two) == 0
    two.hub.clock.advance(int(outdated.GRACE.total_seconds()) - 60)
    two.online(device)
    two.online(two.scene.other_device)
    assert sweep(two) == 0
    assert mains(two, task) == [(lost, "suspended", "model_quota_exhausted", device.id, None)]
    # the runner of the release connects: the same session gets the prompt on its device
    _old(two, device, runner_version.MINIMUM, aged=False)
    assert [entry["event_id"] for entry in state(fleet, device)["pending_prompts"]] == [event]
    assert [prompt.event_id for prompt in routed(two, task)[lost].pending] == [event]
    assert sweep(two) == 0
    assert [row[0] for row in mains(two, task)] == [lost]


def test_the_grace_counts_from_the_first_connection_judged_below_and_survives_reconnects(two: Desk) -> None:
    """Review 1 at 294d659, point 5: `device.runner_below_since` is the first connection judged below; a reconnect with
    the same old runner (a hub restart, a dropped network) keeps it, so a device that is never updated is moved after
    `GRACE` however often it reconnects. A runner that meets the minimum clears it."""
    device = two.scene.device
    task, lost = working(two)
    _rest(two, task, lost)
    _old(two, device, aged=False)
    since = two.hub.clock()
    _prompted(two, task)
    window = context(two).config.device_online_seconds

    def moving() -> set[str]:
        with two.hub.pool.connection() as connection:
            return set(outdated.devices(connection, two.hub.clock(), window, moving=True))

    def below_since() -> object:
        return two.rows("SELECT runner_below_since FROM hub.device WHERE id = %s", device.id)[0][0]

    with two.hub.pool.connection() as connection:
        assert set(outdated.devices(connection, two.hub.clock(), window)) == {device.id}
    assert moving() == set()
    # reconnects with the same old runner every hour: the time stays the first one
    for _hour in range(2):
        two.hub.clock.advance(3600)
        two.online(device)
        two.online(two.scene.other_device)
        _old(two, device, aged=False)
        assert below_since() == since
    assert moving() == {device.id}
    assert sweep(two) == 1
    assert mains(two, task)[0][1:3] == ("stopped", "runner_not_updated")
    # the runner of the release clears it
    _old(two, device, runner_version.MINIMUM)
    assert below_since() is None


def test_without_a_compliant_device_the_successor_waits_device_outdated(two: Desk) -> None:
    device, other = two.scene.device, two.scene.other_device
    task, lost = working(two)
    _rest(two, task, lost)
    _old(two, device)
    _old(two, other)
    _prompted(two, task)
    assert sweep(two) == 1
    found = mains(two, task)
    successor = found[1][0]
    assert found[1] == (successor, "requested", None, None, lost)
    assert (two.task(task)["state"], two.task(task)["state_reason"]) == ("scheduling", "device_outdated")
    # a device that meets the minimum again: the rescheduling places it there
    _old(two, other, runner_version.MINIMUM)
    assert reschedule.reschedule(context(two), [UUID(two.wg)]) == 1
    assert mains(two, task)[1][3] == other.id


def test_a_running_turn_on_an_old_device_is_never_ended(two: Desk, fleet: Fleet) -> None:
    """The prompt waits (withheld) while the turn runs; once the session rests, the sweep continues it elsewhere."""
    device, other = two.scene.device, two.scene.other_device
    task, lost = working(two)
    _old(two, device)
    _prompted(two, task)
    assert state(fleet, device)["pending_prompts"] == []
    assert sweep(two) == 0
    assert mains(two, task)[0][1] == "working"
    _rest(two, task, lost)
    assert sweep(two) == 1
    assert mains(two, task)[1][3] == other.id


def test_two_prompts_before_one_turn_leave_the_second_pending_and_it_moves(two: Desk) -> None:
    """Review 1 at 74fee18: each delivery step takes one older prompt (`prompts.delivered_count`), so two prompts sent
    before one turn leave the second pending although no prompt came after that turn; the sweep finds it."""
    device, other = two.scene.device, two.scene.other_device
    task, lost = working(two)
    _rest(two, task, lost)
    _prompted(two, task)
    second = _prompted(two, task)
    two.hub.clock.advance(1)
    two.transition(lost, "working")  # one turn: it delivers the first of the two
    _rest(two, task, lost)
    assert [prompt.event_id for prompt in routed(two, task)[lost].pending] == [second]
    _old(two, device)
    with two.hub.pool.connection() as connection:
        assert outdated.due(connection, {device.id}, two.hub.clock()) == [UUID(task)]
    assert sweep(two) == 1
    found = mains(two, task)
    assert found[1][3:] == (other.id, lost)
    assert [prompt.event_id for prompt in routed(two, task)[found[1][0]].pending] == [second]


def test_prompts_carried_into_a_resting_session_move_with_it(two: Desk) -> None:
    """A prompt the previous main session did not deliver is carried into the next one (`prompts.carry_over`): the
    next one rests on the old device without having delivered it, and the sweep finds it."""
    device, other = two.scene.device, two.scene.other_device
    task, lost = working(two)
    carried = _prompted(two, task)
    # the device ends the session after its turn with the prompt still pending: the next main session takes it
    two.offline(other)
    two.hub.clock.advance(1)
    two.transition(lost, "stopped")
    nxt = mains(two, task)[1]
    assert nxt[3] == device.id
    two.online(other)
    two.walk(nxt[0], "vm_assigning", "prompt_delivering", "idle")
    context_object(two, task, nxt[0])  # the checkpoint of its turn
    assert [prompt.event_id for prompt in routed(two, task)[nxt[0]].pending] == [carried]
    _old(two, device)
    with two.hub.pool.connection() as connection:
        assert outdated.due(connection, {device.id}, two.hub.clock()) == [UUID(task)]
    assert sweep(two) == 1
    successor = mains(two, task)[2]
    assert successor[3:] == (other.id, nxt[0])
    assert [prompt.event_id for prompt in routed(two, task)[successor[0]].pending] == [carried]


def test_the_successor_without_any_candidate_waits_device_outdated_or_for_its_program(
    two: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`decision` without any candidate besides the old device: `device_outdated`, or the program's reason for a task
    pinned to a program no other device runs (`load.no_runtime`)."""
    task, _lost = working(two)
    device = two.scene.device
    source = failed.Failed(device.id, "org", None, two.hub.clock())
    with two.hub.pool.connection() as connection:
        row = cast(TaskRow, lock_task(connection, UUID(task)))
        monkeypatch.setattr(load, "elsewhere", lambda *_args, **_options: load.Inputs([], None, None))
        assert outdated.decision(connection, row, source, two.hub.clock(), 30) == NoPlacement(DEVICE_OUTDATED)
        runtime = "agent.codex-app-server"
        monkeypatch.setattr(load, "elsewhere", lambda *_args, **_options: load.Inputs([], None, runtime))
        assert outdated.decision(connection, row, source, two.hub.clock(), 30) == load.no_runtime(runtime)
        connection.rollback()


def test_the_check_under_the_lock_decides_again(two: Desk) -> None:
    """`handle` reads everything again under the audit lock: a task that no longer exists, a session there that works
    again and a resting one without anything pending are left alone."""
    device = two.scene.device
    window = context(two).config.device_online_seconds
    with two.hub.pool.connection() as connection, connection.transaction():
        assert not outdated.handle(connection, UUID(new_id()), two.hub.clock(), window, Effects())  # no such task
    task, lost = working(two)
    _rest(two, task, lost)
    _old(two, device)

    def handled() -> bool:
        with two.hub.pool.connection() as connection, connection.transaction():
            return outdated.handle(connection, UUID(task), two.hub.clock(), window, Effects())

    assert not handled()  # it rests with nothing pending
    _prompted(two, task)
    two.transition(lost, "working")  # it works again (the turn of a prompt the runner had taken before)
    assert not handled()  # running work is never ended
    assert mains(two, task) == [(lost, "working", None, device.id, None)]
    _rest(two, task, lost)
    assert not handled()  # that turn took the prompt: nothing pending
    assert mains(two, task)[0][:2] == (lost, "idle")


def _monitor_on(desk: Desk, task: str, check_version: int | None = None) -> None:
    """The monitor mode on and a running monitor row; `check_version`: a published check (its first run is due)."""
    now = desk.hub.clock()
    desk.execute(
        "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at, changed_by)"
        " VALUES (%s, 'monitor', 1, 'on', %s, 'web', %s, %s)",
        task,
        desk.scene.writer.id,
        now,
        desk.scene.writer.id,
    )
    desk.execute(
        "INSERT INTO hub.monitor (task_id, org_id, wg_id, state, interval_s, wakes_per_hour, daily_cost_cap_micro_usd,"
        " check_version, state_at, created_at, updated_at)"
        " SELECT id, org_id, wg_id, 'running', 180, 6, 10000000, %s, %s, %s, %s FROM hub.task WHERE id = %s",
        check_version,
        now,
        now,
        now,
        task,
    )


def _runs(desk: Desk, task: str) -> list[tuple[str, str]]:
    """`(device, state)` of the task's monitor runs, oldest first."""
    return [
        (str(row[0]), row[1])
        for row in desk.rows(
            "SELECT device_id, state FROM hub.monitor_run WHERE task_id = %s ORDER BY ordered_at, id", task
        )
    ]


def _monitor_sweep(desk: Desk) -> None:
    """One pass of the monitors' sweep job (`agent_hub.monitor.jobs.sweep`), which orders the due runs."""
    monitor_jobs.sweep(context(desk))


def test_a_resting_monitor_session_with_an_undelivered_wake_continues_elsewhere(two: Desk, fleet: Fleet) -> None:
    """A wake is work as well: an old device gets no wake or notice (`monitor` of its device state), and the
    resting monitor session with an undelivered wake continues on a compliant device, where the wake is listed."""
    device, other = two.scene.device, two.scene.other_device
    task, lost = working(two)
    _rest(two, task, lost)
    now = two.hub.clock()
    _monitor_on(two, task)
    two.execute(
        "INSERT INTO hub.monitor_wake (id, task_id, kind, new_hits, changed_hits, cleared_hits, ordered_at)"
        " VALUES (%s, %s, 'hits', 1, 0, 0, %s)",
        new_id(),
        task,
        now,
    )
    assert state(fleet, device)["monitor"]["wakes"] != []
    _old(two, device)
    assert state(fleet, device)["monitor"]["wakes"] == []
    with two.hub.pool.connection() as connection:
        assert outdated.due(connection, {device.id}, two.hub.clock()) == [UUID(task)]
    assert sweep(two) == 1
    successor = mains(two, task)[1]
    assert successor[3:] == (other.id, lost)


@pytest.mark.parametrize("back", [False, True])
def test_a_successor_that_repeats_the_instruction_of_open_work_is_listed_as_a_failover(
    two: Desk, fleet: Fleet, back: bool
) -> None:
    """ADR-4685: the moved session rested for a step that still ran, so its successor takes its last instruction again.
    A runner hands an instruction it holds as accepted only to a session the device state lists in `failovers`: `back`
    places the successor on the same device, whose runner was updated meanwhile."""
    device, other = two.scene.device, two.scene.other_device
    task, lost = working(two)
    first = str(two.rows("SELECT id FROM hub.event WHERE task_id = %s AND kind = 'prompt'", task)[0][0])
    operation(two, task, lost, "test.run", "executing")
    _rest(two, task, lost)
    two.hub.clock.advance(1)  # the move ends the run after the rest began
    _monitor_on(two, task)
    two.execute(
        "INSERT INTO hub.monitor_wake (id, task_id, kind, new_hits, changed_hits, cleared_hits, ordered_at)"
        " VALUES (%s, %s, 'hits', 1, 0, 0, %s)",
        new_id(),
        task,
        two.hub.clock(),
    )
    _old(two, device)
    if back:
        _old(two, other)
    assert sweep(two) == 1
    if back:
        _old(two, device, runner_version.MINIMUM)
        assert reschedule.reschedule(context(two), [UUID(two.wg)]) == 1
    successor = mains(two, task)[1]
    chosen = device if back else other
    assert successor[3:] == (chosen.id, lost)
    assert two.session(successor[0])["runner_not_updated"] is True
    found = state(fleet, chosen)
    assert found["failovers"] == [{"session_id": successor[0], "from_session": lost, "cancelled_runs": 1}]
    assert [entry["event_id"] for entry in found["pending_prompts"]] == [first]


def test_a_due_run_of_a_published_check_continues_the_resting_session_and_is_ordered_there(
    two: Desk, fleet: Fleet
) -> None:
    """Review 2 at b70062c, point 3: a published check whose run is due on an old device - the monitors' sweep orders no
    run there (`monitor.store._order_due`), the due run counts as monitor work (`outdated.monitor_work`), the resting
    session continues on a compliant device, and once it is live there the run is ordered for that device."""
    device, other = two.scene.device, two.scene.other_device
    task, lost = working(two)
    _rest(two, task, lost)
    _monitor_on(two, task, check_version=1)
    _old(two, device)
    _monitor_sweep(two)
    assert _runs(two, task) == []  # no run for the old device
    assert state(fleet, device)["monitor"]["runs"] == []
    with two.hub.pool.connection() as connection:
        assert outdated.monitor_work(connection, [UUID(task)], two.hub.clock()) == {UUID(task)}
        assert outdated.due(connection, {device.id}, two.hub.clock()) == [UUID(task)]
    assert sweep(two) == 1
    successor = mains(two, task)[1]
    assert successor[1:] == ("requested", None, other.id, lost)
    two.walk(successor[0], "vm_assigning", "prompt_delivering", "idle", device=other)
    _monitor_sweep(two)
    assert _runs(two, task) == [(other.id, "ordered")]
    assert [run["session_id"] for run in state(fleet, other)["monitor"]["runs"]] == [successor[0]]
    assert sweep(two) == 0


def test_a_run_ordered_before_the_device_fell_below_stays_listed(two: Desk, fleet: Fleet) -> None:
    """Review 2 at b70062c, point 2: a run ordered for a device before its runner fell below the minimum was handed;
    its device state keeps listing it (only no new run is ordered there), and the ordered run is no new work that
    moves the resting session."""
    device = two.scene.device
    task, lost = working(two)
    _rest(two, task, lost)
    _monitor_on(two, task, check_version=1)
    _monitor_sweep(two)
    assert _runs(two, task) == [(device.id, "ordered")]
    listed = state(fleet, device)["monitor"]["runs"]
    assert len(listed) == 1
    _old(two, device)
    assert state(fleet, device)["monitor"]["runs"] == listed
    with two.hub.pool.connection() as connection:
        assert outdated.monitor_work(connection, [UUID(task)], two.hub.clock()) == set()
    assert sweep(two) == 0
    assert mains(two, task) == [(lost, "idle", None, device.id, None)]


def test_a_resting_hosted_orchestrator_with_an_undelivered_notice_continues_elsewhere(two: Desk, fleet: Fleet) -> None:
    """Review 2 at b70062c, point 2: a notice to the owner's hosted orchestrator is work like a wake - an old device
    lists none (`GET /v1/device/notices`, ADR-1316 P4), the notice counts as monitor work, and the resting
    orchestrator session continues on a compliant device, which lists the notice once the session is live there."""
    device, other = two.scene.device, two.scene.other_device
    task, lost = working(two)
    _rest(two, task, lost)
    now = two.hub.clock()
    owner = two.scene.writer.id
    two.execute(
        "INSERT INTO hub.hosted_orchestrator_task (task_id, user_id, created_at, number) VALUES (%s, %s, %s, 1)",
        task,
        owner,
        now,
    )
    notice = new_id()
    two.execute(
        "INSERT INTO hub.monitor_notice (id, task_id, owner_id, event, ordered_at) VALUES (%s, %s, %s, 'stale', %s)",
        notice,
        task,
        owner,
        now,
    )
    assert _notices(fleet, device) == [notice]
    _old(two, device)
    assert _notices(fleet, device) == []
    with two.hub.pool.connection() as connection:
        assert outdated.monitor_work(connection, [UUID(task)], two.hub.clock()) == {UUID(task)}
        assert outdated.due(connection, {device.id}, two.hub.clock()) == [UUID(task)]
    assert sweep(two) == 1
    successor = mains(two, task)[1]
    assert successor[3:] == (other.id, lost)
    two.walk(successor[0], "vm_assigning", "prompt_delivering", "idle", device=other)
    assert _notices(fleet, other) == [notice]
    # delivered: nothing more to do
    two.execute(
        "UPDATE hub.monitor_notice SET delivered_at = %s, delivered_by = %s WHERE id = %s", now, other.id, notice
    )
    with two.hub.pool.connection() as connection:
        assert outdated.monitor_work(connection, [UUID(task)], two.hub.clock()) == set()


def test_a_resting_hosted_orchestrator_with_an_open_message_continues_elsewhere(two: Desk, fleet: Fleet) -> None:
    """ADR-1495 section 2: an open orchestrator message of the owner (`hub.monitor_message`, channel `orchestrator`) is
    work for the hosted orchestrator like an undelivered notice - an old device lists none, and the resting session
    continues on a compliant device, which lists the message once the session is live there. A restart prompt of the
    channel `session` and a delivered message are no such work."""
    device, other = two.scene.device, two.scene.other_device
    task, lost = working(two)
    _rest(two, task, lost)
    now = two.hub.clock()
    owner = two.scene.writer.id
    two.execute(
        "INSERT INTO hub.hosted_orchestrator_task (task_id, user_id, created_at, number) VALUES (%s, %s, %s, 1)",
        task,
        owner,
        now,
    )
    insert = (
        "INSERT INTO hub.monitor_message (id, task_id, owner_id, channel, event, text, session_id, ordered_at,"
        " outcome, outcome_at, outcome_by) VALUES (%s, %s, %s, %s, %s, 'Testnachricht', %s, %s, %s, %s, %s)"
    )
    # delivered, and a restart prompt of another (ended) session: no work for the orchestrator
    two.execute(insert, new_id(), None, owner, "orchestrator", "test", None, now, "delivered", now, other.id)
    two.execute(insert, new_id(), task, owner, "session", "restart", new_id(), now, None, None, None)
    with two.hub.pool.connection() as connection:
        assert outdated.monitor_work(connection, [UUID(task)], now) == set()
    message = new_id()
    two.execute(insert, message, None, owner, "orchestrator", "test", None, now, None, None, None)
    assert _notices(fleet, device) == [message]
    _old(two, device)
    assert _notices(fleet, device) == []
    with two.hub.pool.connection() as connection:
        assert outdated.monitor_work(connection, [UUID(task)], two.hub.clock()) == {UUID(task)}
        assert outdated.due(connection, {device.id}, two.hub.clock()) == [UUID(task)]
    assert sweep(two) == 1
    successor = mains(two, task)[1]
    assert successor[3:] == (other.id, lost)
    two.walk(successor[0], "vm_assigning", "prompt_delivering", "idle", device=other)
    assert _notices(fleet, other) == [message]
    two.execute(
        "UPDATE hub.monitor_message SET outcome = 'delivered', outcome_at = %s, outcome_by = %s WHERE id = %s",
        now,
        other.id,
        message,
    )
    with two.hub.pool.connection() as connection:
        assert outdated.monitor_work(connection, [UUID(task)], two.hub.clock()) == set()


def test_a_presence_from_before_the_migration_ends_nothing(two: Desk) -> None:
    """A connection made before the migration (`runner_reported` false) names a version nobody reported yet: the sweep
    ends no session of that device for it; once the runner connects to this hub and is judged, it does."""
    device, other = two.scene.device, two.scene.other_device
    task, lost = working(two)
    _rest(two, task, lost)
    _old(two, device)
    _prompted(two, task)
    two.execute("UPDATE hub.device_presence SET runner_reported = false WHERE device_id = %s", device.id)
    assert sweep(two) == 0
    assert mains(two, task)[0][:2] == (lost, "idle")
    two.online(device)  # a connection judged by this hub's live channel
    assert sweep(two) == 1
    assert mains(two, task)[1][3] == other.id


def test_a_resting_session_without_a_new_prompt_stays(two: Desk) -> None:
    task, lost = working(two)
    _rest(two, task, lost)
    _old(two, two.scene.device)
    with two.hub.pool.connection() as connection:
        assert outdated.devices(connection, two.hub.clock(), context(two).config.device_online_seconds)
    assert sweep(two) == 0
    assert mains(two, task) == [(lost, "idle", None, two.scene.device.id, None)]


def test_the_move_waits_for_the_checkpoint_of_the_last_turn(two: Desk, fleet: Fleet) -> None:
    """Review 2 at c8baaac, point 1: the successor pins the task's newest checkpoint, so a move after the grace waits
    until the checkpoint of the session's last turn is complete (`outdated.checkpointed`) and the successor restores
    that one; a session that rests for `outdated.CHECKPOINT_WAIT` without one moves with the newest there is."""
    device, other = two.scene.device, two.scene.other_device
    task, lost = working(two)
    earlier = context_object(two, task, lost)  # a checkpoint of an earlier turn
    two.hub.clock.advance(1)
    two.transition(lost, "idle")
    _old(two, device)
    _prompted(two, task)
    assert sweep(two) == 0  # the checkpoint of its last turn is not there yet
    assert mains(two, task)[0][:2] == (lost, "idle")
    last = context_object(two, task, lost)
    assert sweep(two) == 1
    successor = mains(two, task)[1][0]
    assert two.rows("SELECT restore_object::text FROM hub.session WHERE id = %s", successor) == [(last,)]
    assert last != earlier
    listed = {entry["session_id"]: entry for entry in state(fleet, other)["sessions"]}
    assert listed[successor]["context"]["object_id"] == last


def test_without_a_checkpoint_of_the_last_turn_the_move_waits_at_most_the_bound(two: Desk) -> None:
    device, other = two.scene.device, two.scene.other_device
    task, lost = working(two)
    two.transition(lost, "idle")
    _old(two, device)
    _prompted(two, task)
    assert sweep(two) == 0
    two.hub.clock.advance(int(outdated.CHECKPOINT_WAIT.total_seconds()))
    two.online(device)
    two.online(other)
    assert sweep(two) == 1
    assert mains(two, task)[1][3:] == (other.id, lost)


def test_monitor_work_moves_at_once_also_within_the_grace(two: Desk, fleet: Fleet) -> None:
    """Review 2 at 31769a0, point 1: the grace is for instructions of a person; a monitor's wake (and a due run or a
    notice of the hosted orchestrator, `monitor_work`) never waits for the update - the device gets none of them, and
    the monitor's dead-man alert would fire. The resting session with monitor work moves at once, `runner_not_updated`,
    while a resting session with only a prompt on the same kind of device stays."""
    device, other = two.scene.device, two.scene.other_device
    task, lost = working(two)
    _rest(two, task, lost)
    now = two.hub.clock()
    _monitor_on(two, task)
    two.execute(
        "INSERT INTO hub.monitor_wake (id, task_id, kind, new_hits, changed_hits, cleared_hits, ordered_at)"
        " VALUES (%s, %s, 'hits', 1, 0, 0, %s)",
        new_id(),
        task,
        now,
    )
    _old(two, device, aged=False)  # within the grace of a release
    with two.hub.pool.connection() as connection:
        assert outdated.due(connection, {device.id}, two.hub.clock(), monitors=True) == [UUID(task)]
    assert sweep(two) == 1
    found = mains(two, task)
    assert found[0][1:3] == ("stopped", "runner_not_updated")
    assert found[1][3:] == (other.id, lost)


def test_events_of_a_session_moved_runner_not_updated_are_cut_off(two: Desk) -> None:
    """Review 2 at 31769a0, point 3: an event the old device stamps after the move of a session ended
    `runner_not_updated` never reaches the task, one stamped before it and the end of a test run (`LATE_KINDS`) do."""
    device = two.scene.device
    task, lost = working(two)
    _rest(two, task, lost)
    _old(two, device)
    _prompted(two, task)
    assert sweep(two) == 1
    ended = two.rows("SELECT ended_at FROM hub.session WHERE id = %s", lost)[0][0]
    header = {"session": lost, "task": task, "scope_id": two.wg, "kind": "session.status"}
    with two.hub.pool.connection() as connection:
        before = events.session_device(connection, {**header, "ts": format_time(ended - timedelta(seconds=1))})
        after = events.session_device(connection, {**header, "ts": format_time(ended + timedelta(seconds=1))})
        late = events.session_device(
            connection, {**header, "kind": "test.run", "ts": format_time(ended + timedelta(seconds=1))}
        )
        unknown = events.session_device(connection, {**header, "session": uuid7(), "ts": format_time(ended)})
    assert (before, after, late, unknown) == (device.id, None, device.id, None)


def test_a_start_moved_runner_not_updated_before_it_worked_is_no_predecessor(two: Desk, fleet: Fleet) -> None:
    """Review 2 at 31769a0, point 4: a main session that rested without ever working (`prompt_delivering` -> `idle`)
    and was moved `runner_not_updated` ran no agent (`derive.NO_AGENT_REASONS`): its successor resumes nothing for a
    new task, while one that worked is resumed from."""
    device, other = two.scene.device, two.scene.other_device
    two.offline(other)
    task, lost = two.started()
    two.walk(lost, "vm_assigning", "prompt_delivering", "idle", device=device)
    two.online(other)
    _old(two, device)
    two.hub.clock.advance(int(outdated.CHECKPOINT_WAIT.total_seconds()))
    two.online(device)
    two.online(other)
    _prompted(two, task)
    assert sweep(two) == 1
    found = mains(two, task)
    assert found[0][1:3] == ("stopped", "runner_not_updated")
    successor = found[1][0]
    entry = next(item for item in state(fleet, other)["sessions"] if item["session_id"] == successor)
    assert "resume_from" not in entry


def test_the_check_under_the_lock_keeps_a_task_within_the_grace(two: Desk) -> None:
    """Review 2 at 721d0c7: `handle` decides again under the lock - a task with only a pending prompt on a device still
    in the grace stays (`due` can have read it for monitor work that is gone, or for another device past the grace),
    and the same call moves it once the device is past the grace."""
    device = two.scene.device
    window = context(two).config.device_online_seconds
    task, lost = working(two)
    _rest(two, task, lost)
    _old(two, device, aged=False)
    _prompted(two, task)

    def handled() -> bool:
        with two.hub.pool.connection() as connection, connection.transaction():
            return outdated.handle(connection, UUID(task), two.hub.clock(), window, Effects())

    assert not handled()
    assert mains(two, task) == [(lost, "idle", None, device.id, None)]
    _aged(two, device)
    assert handled()
    assert mains(two, task)[0][1:3] == ("stopped", "runner_not_updated")
