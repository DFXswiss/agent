"""U-HUB-failover (HOT-51 point 2, ADR-371): every transitional session state has a maximum duration. A session that
stays longer - on 2026-12-01 a task sat 7.5 hours `starting` with its session `resuming` and two prompts unanswered -
is ended by the hub's watchdog (`failed`/`stalled`, its device told to reconcile) and started again by the platform
with its unanswered instructions; a stop that never ends is ended `stopped`. A session whose device is away is the
device failure's, a local session is never watched."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.billing import credit
from agent_hub.crypto.encoding import format_time
from agent_hub.failover import jobs as failover_jobs
from agent_hub.failover import watchdog
from agent_hub.models import moves
from agent_hub.scheduler import health
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.scheduler.reschedule import reschedule
from agent_hub.sessions import job_end, prompts, recovery, rows
from agent_hub.sessions.effects import Effects
from agent_hub.stream import presence
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk, audit_rows, hints

START_CHAIN = ("vm_assigning", "vm_ready", "sandbox_ready", "agent_starting", "prompt_delivering")


def context(desk: Desk) -> Any:
    return desk.hub.app.state.hub


def run(desk: Desk) -> int:
    """One pass of the watchdog; the placement it left for the scheduler's worker ran as well (#4724). On the test's
    clock, which stands still, an attempt's time comes only when the clock moves on."""
    ended = watchdog.run(context(desk))
    scheduler_signals.wait()
    return ended


def mains(desk: Desk, task: str) -> list[tuple[str, str, str | None, str | None]]:
    """`(session, state, state_reason, recovery_cause)` of the task's main sessions, oldest first."""
    return [
        (str(row[0]), row[1], row[2], row[3])
        for row in desk.rows(
            "SELECT id, state, state_reason, recovery_cause FROM hub.session WHERE task_id = %s AND depth = 0"
            " ORDER BY created_at, id",
            task,
        )
    ]


def reconciled(published: MemoryPublisher) -> list[str]:
    """The devices that got the hint `reconcile`."""
    return [
        str(item.audience.id)
        for item in published.items()
        if item.audience.kind == "device" and item.frame == watchdog.RECONCILE_HINT
    ]


def keep_online(desk: Desk) -> None:
    desk.online(desk.scene.device)
    desk.online(desk.scene.other_device)


def placed_on(desk: Desk, session: str) -> Any:
    """The scene's device the session was placed on (ADR-1452: the scheduler spreads the sessions of a scene over its
    devices, so each reports from its own)."""
    placed = desk.session(session)["device_id"]
    return desk.scene.device if placed == desk.scene.device.id else desk.scene.other_device


def waiting_with_a_prompt(desk: Desk, state: str, *, waited: float = 1) -> tuple[str, str, str]:
    """A task whose main session waits (`idle`, or `suspended` by the idle timer) and holds a follow-up prompt the
    device never delivered, which came after `waited` seconds; `(task, session, prompt)`."""
    task, first = desk.started()
    device = placed_on(desk, first)
    desk.walk(first, "vm_assigning", "prompt_delivering", "working", "idle", device=device)
    if state == "suspended":
        desk.transition(first, "suspended", device=device)
    desk.hub.clock.advance(waited)
    keep_online(desk)
    follow = desk.prompt_event(desk.scene.writer, task)
    assert desk.prompt(desk.scene.writer, task, follow).json()["session_id"] == first
    return task, first, str(follow["header"]["id"])


@pytest.mark.parametrize("state", ["idle", "suspended"])
def test_a_prompt_that_is_never_delivered_is_delivered_by_a_new_attempt(
    desk: Desk, published: MemoryPublisher, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    """The owner's addendum of 2026-12-01 ("PRD-Betrieb der Passkey-Wallet" 34 minutes, "Sync-Dienst Schritte 1+2"
    30 minutes, "Architekturregel wallet-api" hours): after `PROMPT_SECONDS` the session is ended `stalled` and the
    automatic next attempt takes the prompt at once - nobody stops the session and writes the prompt again. Its
    placement is left to the scheduler's worker with the commit, not to the job's next run (#4724)."""
    task, first, follow = waiting_with_a_prompt(desk, state)
    signalled: list[UUID] = []
    monkeypatch.setattr(scheduler_signals, "on_workgroup", signalled.append)
    desk.hub.clock.advance(watchdog.PROMPT_SECONDS - 1)
    keep_online(desk)
    assert run(desk) == 0
    desk.hub.clock.advance(1)
    keep_online(desk)
    published.clear()
    assert signalled == []
    assert run(desk) == 1
    assert signalled == [UUID(desk.wg)]
    found = mains(desk, task)
    assert found[0][1:3] == ("failed", "stalled")
    assert found[1][1:] == ("requested", None, "stalled")
    assert reconciled(published) == [desk.session(first)["device_id"]]
    attempt = found[1][0]
    assert desk.rows("SELECT not_before = created_at FROM hub.session WHERE id = %s", attempt) == [(True,)]
    with desk.hub.pool.connection() as connection:
        assert [p.event_id for p in prompts.routing(connection, [task])[attempt].pending] == [follow]
    desk.hub.clock.advance(1)  # the pass the signal asks for, not one 30 s later
    keep_online(desk)
    assert reschedule(context(desk), [UUID(desk.wg)]) == 1
    assert desk.task(task)["state"] == "starting"


def test_a_prompt_counts_as_lost_only_as_far_as_the_reports_of_the_device_reach(desk: Desk) -> None:
    """2026-12-30: the reports of the devices ran minutes behind. The `working` that shows a delivery is such a
    report, so a prompt an idle session took at once still looked undelivered after `PROMPT_SECONDS`, and the hub
    ended the working session. A device whose newest report came 200 s late is judged 200 s later."""
    task, first = desk.started()
    device = placed_on(desk, first)
    desk.walk(first, "vm_assigning", "prompt_delivering", "working", device=device)
    desk.hub.clock.advance(400)  # its turn
    late = timedelta(seconds=200)
    desk.transition(first, "idle", device=device, at=context(desk).clock() - late)
    desk.hub.clock.advance(1)
    assert desk.prompt(desk.scene.writer, task).json()["session_id"] == first
    desk.hub.clock.advance(watchdog.PROMPT_SECONDS + 199)
    keep_online(desk)
    assert run(desk) == 0  # the hub holds the device's reports only up to 200 s ago
    assert desk.session(first)["state"] == "idle"
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert not watchdog.handle(connection, UUID(task), UUID(first), desk.hub.clock(), Effects())
    desk.hub.clock.advance(1)
    keep_online(desk)
    assert run(desk) == 1  # a prompt that is really lost is still taken by the next attempt
    assert [row[1:] for row in mains(desk, task)] == [("failed", "stalled", None), ("requested", None, "stalled")]


def test_a_session_that_moved_on_since_the_evidence_was_read_is_left_to_the_next_pass(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`handle` reads its evidence before the locks: when the locked row shows another state by then, it ends
    nothing; an unknown session has no evidence at all."""
    started, first = desk.started()
    device = placed_on(desk, first)
    task = UUID(started)
    desk.hub.clock.advance(watchdog.MAX_SECONDS["requested"])
    keep_online(desk)
    read = watchdog._evidence

    def moved(connection: Any, session_id: UUID, now: Any) -> Any:
        found = read(connection, session_id, now)
        desk.transition(first, "vm_assigning", device=device)
        return found

    monkeypatch.setattr(watchdog, "_evidence", moved)
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert not watchdog.handle(connection, task, UUID(first), desk.hub.clock(), Effects())
    assert desk.session(first)["state"] == "vm_assigning"
    with desk.hub.pool.connection() as connection:
        assert read(connection, UUID(str(new_id())), desk.hub.clock()) is None


def test_a_waiting_session_without_a_lost_prompt_or_holding_its_prompts_is_left(desk: Desk) -> None:
    """An idle session with nothing to deliver, a young prompt, and a session that holds its prompts on purpose (a
    model-quota wait; a credit stop) are left alone; so is one whose pause began after the candidates were read."""
    _idle_task, idle = desk.started()
    desk.walk(idle, "vm_assigning", "prompt_delivering", "working", "idle", device=placed_on(desk, idle))
    quota_task, quota, _prompt = waiting_with_a_prompt(desk, "idle")
    until = desk.hub.clock() + timedelta(hours=1)
    desk.transition(quota, "suspended", "model_quota_exhausted", device=placed_on(desk, quota), wait=(until, False))
    _credit_task, credit, _other = waiting_with_a_prompt(desk, "idle")
    desk.execute("UPDATE hub.session SET state_reason = 'budget_exceeded' WHERE id = %s", credit)
    desk.hub.clock.advance(watchdog.PROMPT_SECONDS + 1)
    keep_online(desk)
    _young_task, young, _young_prompt = waiting_with_a_prompt(desk, "idle")
    keep_online(desk)
    assert run(desk) == 0
    assert {desk.session(item)["state"] for item in (idle, quota, credit, young)} == {"idle", "suspended"}
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert not watchdog.handle(connection, UUID(quota_task), UUID(quota), desk.hub.clock(), Effects())


def test_a_prompt_to_a_session_whose_quota_wait_was_lifted_is_delivered_by_a_new_attempt(
    desk: Desk, published: MemoryPublisher
) -> None:
    """2026-12-19 (tasks #1718 and #2216): a session suspended for a model-quota wait or an urgency hold keeps its
    reason `model_quota_exhausted` after the hub lifted the wait (`moves.wait` clears `wait_until`). Read as a hold, the
    stale reason kept its prompt `waiting` for good; now the prompt is lost like any other after `PROMPT_SECONDS`, and
    the automatic next attempt takes it at once. While the wait holds, nothing is ended."""
    task, quota, follow = waiting_with_a_prompt(desk, "idle")
    until = desk.hub.clock() + timedelta(hours=1)
    desk.transition(quota, "suspended", "model_quota_exhausted", device=placed_on(desk, quota), wait=(until, False))
    desk.hub.clock.advance(watchdog.PROMPT_SECONDS + 1)
    keep_online(desk)
    assert run(desk) == 0  # the wait holds: the prompt waits on purpose
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert moves.wait(connection, UUID(quota), None, False, desk.hub.clock())  # the hold is released
    assert mains(desk, task)[0][1:3] == ("suspended", "model_quota_exhausted")  # the reason outlives the wait
    keep_online(desk)
    published.clear()
    assert run(desk) == 1
    found = mains(desk, task)
    assert found[0][1:3] == ("failed", "stalled")
    assert found[1][1:] == ("requested", None, "stalled")
    assert reconciled(published) == [desk.session(quota)["device_id"]]
    with desk.hub.pool.connection() as connection:
        assert [p.event_id for p in prompts.routing(connection, [task])[found[1][0]].pending] == [follow]


def order_waits(desk: Desk, session: str) -> None:
    """The session's current access order is one without an access that still waits (`hub.session_access.wait`):
    the hub keeps its wait in no `wait_until` (`agent_hub.models.access._written`)."""
    until = format_time(desk.hub.clock() + timedelta(hours=1))
    desk.execute(
        "INSERT INTO hub.session_access (session_id, seq, kind, source, key, wait, cause, applied, decided_at)"
        " VALUES (%s, 1, NULL, NULL, NULL, jsonb_build_object('until', %s::text, 'dfx_choice', false), '{}', true, %s)"
        " ON CONFLICT (session_id) DO UPDATE SET seq = hub.session_access.seq + 1, kind = NULL, source = NULL,"
        " key = NULL, wait = EXCLUDED.wait",
        session,
        until,
        desk.hub.clock(),
    )


def test_a_quota_paused_session_held_by_its_order_or_by_credit_is_left(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #1859: a session suspended for model quota whose `wait_until` is clear still holds its prompts on
    purpose while its current order without an access waits (the hub keeps that wait in no `wait_until`) and - credit
    first - while its organization's credit is used up; the watchdog leaves both. Once neither holds, it is lost."""
    exhausted = {"value": True}
    monkeypatch.setattr(credit, "exhausted", lambda _connection, _org, _now: exhausted["value"])
    lifted = []
    for _ in range(2):
        task, session, _follow = waiting_with_a_prompt(desk, "idle")
        until = desk.hub.clock() + timedelta(hours=1)
        desk.transition(
            session, "suspended", "model_quota_exhausted", device=placed_on(desk, session), wait=(until, False)
        )
        with desk.hub.pool.connection() as connection, connection.transaction():
            assert moves.wait(connection, UUID(session), None, False, desk.hub.clock())
        lifted.append((task, session))
    (_order_task, by_order), (credit_task, by_credit) = lifted
    order_waits(desk, by_order)
    desk.hub.clock.advance(watchdog.PROMPT_SECONDS + 1)
    keep_online(desk)
    assert run(desk) == 0
    assert {desk.session(item)["state"] for item in (by_order, by_credit)} == {"suspended"}
    exhausted["value"] = False  # credit is back: the device resumes it with its prompt, else the next attempt takes it
    keep_online(desk)
    assert run(desk) == 1
    assert mains(desk, credit_task)[0][1:3] == ("failed", "stalled")
    assert desk.session(by_order)["state"] == "suspended"


def at_its_terminal(desk: Desk) -> tuple[str, str]:
    """A task whose main session started without a first prompt and waits at its terminal; `(task, session)`."""
    writer = desk.scene.writer
    task = new_id()
    meta = desk.scene.wg_event(writer, "task.meta", task=task, scope_id=desk.wg, wg=desk.wg)
    body = {"task_id": task, "wg_id": desk.wg, "events": [meta], "start": True}
    response = writer.browser.post("/v1/tasks", json=body)
    assert response.status_code == 200, response.text
    session = response.json()["session"]["session_id"]
    device = placed_on(desk, session)
    desk.walk(
        session, "vm_assigning", "vm_ready", "sandbox_ready", "agent_starting", "prompt_delivering", device=device
    )
    return str(task), str(session)


def test_a_session_that_started_without_a_prompt_waits_at_its_terminal(desk: Desk) -> None:
    """KONZEPT E-56: a main session started without a first prompt (`start`, the window) waits in `prompt_delivering`
    for the person as long as it takes; once a prompt of the queue is routed to it and is not delivered in time, it is
    a stalled delivery like any other."""
    writer = desk.scene.writer
    task, session = at_its_terminal(desk)
    desk.hub.clock.advance(watchdog.MAX_SECONDS["prompt_delivering"] + 1)
    keep_online(desk)
    assert run(desk) == 0
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert not watchdog.handle(connection, UUID(task), UUID(session), desk.hub.clock(), Effects())
    assert desk.session(session)["state"] == "prompt_delivering"
    assert desk.prompt(writer, task).json()["session_id"] == session  # now something waits to be delivered
    keep_online(desk)
    assert run(desk) == 0  # the delivery counts from the prompt's arrival, not from the long wait at the terminal
    desk.hub.clock.advance(watchdog.MAX_SECONDS["prompt_delivering"] + 1)
    keep_online(desk)
    assert run(desk) == 1
    assert mains(desk, task)[0][1:3] == ("failed", "stalled")
    assert watchdog.at_terminal("prompt_delivering", 0, None)
    assert not watchdog.at_terminal("prompt_delivering", 1, None)
    assert not watchdog.at_terminal("agent_starting", 0, None)


def child_of(desk: Desk, main: str) -> str:
    """A suspended subagent of the main session, on its device."""
    child = new_id()
    desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, parent_session_id, state,"
        " created_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, 1, id, 'suspended', created_at"
        " FROM hub.session WHERE id = %s",
        child,
        main,
    )
    return child


def test_a_subagent_woken_for_a_terminal_waits_idle(desk: Desk) -> None:
    """KONZEPT E-56, change of 2026-12-04: the device reports a subagent it woke for a person's terminal as
    `resuming` (reason `terminal_wake`) and, once its agent is ready, `idle` - a resumed agent without a prompt; the hub
    takes both and its watchdog leaves the waiting subagent alone however long the person takes. One that stays
    `resuming` is a stalled resume as before."""
    _task, main = desk.started()
    placed = desk.session(main)["device_id"]
    device = desk.scene.device if placed == desk.scene.device.id else desk.scene.other_device
    desk.walk(main, "vm_assigning", "prompt_delivering", "working", device=device)
    woken, stuck = child_of(desk, main), child_of(desk, main)
    for child in (woken, stuck):
        desk.transition(child, "resuming", "terminal_wake", device=device)
    desk.transition(woken, "idle", device=device)
    desk.hub.clock.advance(watchdog.MAX_SECONDS["resuming"] + 1)
    keep_online(desk)
    assert run(desk) == 1
    assert desk.session(woken)["state"] == "idle"
    assert (desk.session(stuck)["state"], desk.session(stuck)["state_reason"]) == ("failed", "stalled")


def test_delivering_since() -> None:
    since = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
    later = since + timedelta(hours=3)
    assert watchdog.delivering_since(since, None) == since
    assert watchdog.delivering_since(since, later) == later
    assert watchdog.delivering_since(later, since) == later  # a prompt older than the state: the state counts


def test_lost_prompt() -> None:
    now = datetime(2026, 12, 1, 19, 0, tzinfo=UTC)
    limit = timedelta(seconds=watchdog.PROMPT_SECONDS)
    assert watchdog.lost_prompt(now - limit, now - limit, now)
    assert not watchdog.lost_prompt(None, now - limit, now)
    assert not watchdog.lost_prompt(now - limit, now - limit + timedelta(seconds=1), now)  # the session waits shorter


def test_the_job_is_registered() -> None:
    assert [job.name for job in failover_jobs.JOBS] == ["failover.sweep", "failover.watchdog", "sessions.overflow"]
    assert failover_jobs.JOBS[1].interval_seconds == failover_jobs.WATCHDOG_SECONDS
    assert set(watchdog.MAX_SECONDS) == {"requested", *START_CHAIN, "resuming", "stopping"}


@pytest.mark.parametrize("state", ["requested", *START_CHAIN, "resuming"])
def test_a_state_that_does_not_end_is_ended_and_started_again(
    desk: Desk, published: MemoryPublisher, state: str
) -> None:
    task, first = desk.started()
    if state == "resuming":
        desk.walk(first, "vm_assigning", "prompt_delivering", "working", "idle", "suspended")
        desk.hub.clock.advance(1)
        desk.prompt(desk.scene.writer, task)
        desk.prompt(desk.scene.writer, task)
    if state != "requested":
        desk.transition(first, state)
    desk.hub.clock.advance(watchdog.MAX_SECONDS[state] - 1)
    keep_online(desk)
    assert run(desk) == 0
    assert desk.session(first)["state"] == state
    desk.hub.clock.advance(1)
    keep_online(desk)
    published.clear()
    assert run(desk) == 1
    found = mains(desk, task)
    assert found[0][1:3] == ("failed", "stalled")
    assert found[1][1:] == ("requested", None, "stalled")
    # a start that got no VM is placed again at once, every other failure after its wait (ADR-2928)
    waited = desk.rows("SELECT not_before > created_at FROM hub.session WHERE id = %s", found[1][0])
    assert waited == [(state not in watchdog.PLACE_SECONDS,)]
    assert (desk.task(task)["state"], desk.task(task)["state_reason"]) == ("scheduling", "recovering")
    assert reconciled(published) == [desk.session(first)["device_id"]]
    assert hints(published, kind="session.start") == []  # the attempt waits for the scheduler
    [failed] = audit_rows(desk, "session.failed")
    assert (failed[0], failed[2], failed[3]["reason"]) == ("hub", first, "stalled")
    assert [row[3]["cause"] for row in audit_rows(desk, "session.recovered")] == ["stalled"]
    with desk.hub.pool.connection() as connection:
        routed = prompts.routing(connection, [task])
    ids = [
        str(row[0])
        for row in desk.rows("SELECT id FROM hub.event WHERE task_id = %s AND kind = 'prompt' ORDER BY scope_seq", task)
    ]
    # the two unanswered prompts of the resumed session; a start takes its first prompt that never arrived
    assert [p.event_id for p in routed[found[1][0]].pending] == (ids[1:] if state == "resuming" else ids)
    # the device's late report of the ended session is refused, nothing changes
    assert run(desk) == 0


def requests_an_operation(desk: Desk, session: str) -> None:
    """An operation the session requests now: it reaches the hub directly, not through the device's outbox."""
    desk.execute(
        "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
        " created_at) SELECT %s, org_id, wg_id, task_id, id, device_id, owner_id, 'github.checkout', 'succeeded', %s"
        " FROM hub.session WHERE id = %s",
        new_id(),
        context(desk).clock(),
        session,
    )


@pytest.mark.parametrize("state", ["requested", "vm_ready", "agent_starting", "resuming"])
def test_a_session_that_requested_an_operation_since_is_not_stalled(desk: Desk, state: str) -> None:
    """2026-12-30: the outbox of a device ran minutes behind, so the hub still read `vm_ready` for a session that had
    started and worked, and ended it `stalled` after it had carried out its operations. An operation of the session
    proves that its start or resume has ended; the age of the state counts from the newest one."""
    task, first = desk.started()
    if state == "resuming":
        desk.walk(first, "vm_assigning", "prompt_delivering", "working", "idle", "suspended")
        desk.hub.clock.advance(1)
        desk.prompt(desk.scene.writer, task)
    if state != "requested":
        desk.transition(first, state)
    limit = watchdog.MAX_SECONDS[state]
    desk.hub.clock.advance(limit - 60)
    requests_an_operation(desk, first)
    desk.hub.clock.advance(60)
    keep_online(desk)
    assert run(desk) == 0  # its transitions are late, but it works
    assert desk.session(first)["state"] == state
    assert audit_rows(desk, "session.failed") == []
    assert [row[0] for row in mains(desk, task)] == [first]  # no further session was started
    # a session that requests nothing any more and whose transitions never arrive is still ended
    desk.hub.clock.advance(limit - 61)
    keep_online(desk)
    assert run(desk) == 0
    desk.hub.clock.advance(1)
    keep_online(desk)
    assert run(desk) == 1
    assert mains(desk, task)[0][1:3] == ("failed", "stalled")


def test_a_state_is_judged_only_as_far_as_the_reports_of_its_device_reach(desk: Desk) -> None:
    """2026-12-30: the reports of every device ran minutes behind, and the hub ended starts whose next transition was
    still on its way. A device whose newest report reached the hub 300 s late is judged 300 s later."""
    task, first = desk.started()
    device = placed_on(desk, first)
    late = timedelta(seconds=300)
    desk.transition(first, "vm_ready", device=device, at=context(desk).clock() - late)
    with desk.hub.pool.connection() as connection:
        assert watchdog.report_lag(connection, UUID(str(device.id)), context(desk).clock()) == late
    desk.hub.clock.advance(watchdog.MAX_SECONDS["vm_ready"] + 299)
    keep_online(desk)
    assert run(desk) == 0  # the hub holds the device's reports only up to 300 s ago
    assert desk.session(first)["state"] == "vm_ready"
    assert audit_rows(desk, "session.failed") == []
    desk.hub.clock.advance(1)
    keep_online(desk)
    assert run(desk) == 1
    assert mains(desk, task)[0][1:3] == ("failed", "stalled")


def test_an_old_report_holds_no_start_back_beyond_its_bounds(desk: Desk) -> None:
    """The device's time of a report is the device's own word: a report that names a time hours ago (a device that was
    cut off, a clock that runs behind) moves a limit by `LAG_CAP_SECONDS` at most, and only while the hub received it
    within `LAG_FRESH_SECONDS`. After that the start that hangs is ended by the hub's clock alone."""
    task, first = desk.started()
    device = placed_on(desk, first)
    desk.transition(first, "vm_ready", device=device, at=context(desk).clock() - timedelta(hours=5))
    fresh = watchdog.LAG_FRESH_SECONDS
    assert watchdog.MAX_SECONDS["vm_ready"] < fresh < watchdog.MAX_SECONDS["vm_ready"] + watchdog.LAG_CAP_SECONDS
    with desk.hub.pool.connection() as connection:
        now, reporter = context(desk).clock(), UUID(str(device.id))
        assert watchdog.report_lag(connection, reporter, now) == timedelta(seconds=watchdog.LAG_CAP_SECONDS)
        assert watchdog.report_lag(connection, reporter, now + timedelta(seconds=fresh - 1)) > timedelta(0)
        assert watchdog.report_lag(connection, reporter, now + timedelta(seconds=fresh)) == timedelta(0)
    desk.hub.clock.advance(fresh - 1)
    keep_online(desk)
    assert run(desk) == 0  # still held by the delay of a report the hub received lately
    desk.hub.clock.advance(1)
    keep_online(desk)
    assert run(desk) == 1  # the report tells nothing of the device's delay any more
    assert mains(desk, task)[0][1:3] == ("failed", "stalled")


def test_a_report_on_time_and_a_device_without_a_report_have_no_lag(desk: Desk) -> None:
    _task, first = desk.started()
    device = placed_on(desk, first)
    with desk.hub.pool.connection() as connection:
        now = context(desk).clock()
        assert watchdog.report_lag(connection, UUID(str(device.id)), now) == timedelta(0)  # nothing reported yet
    on_time = timedelta(seconds=watchdog.ON_TIME_SECONDS)
    desk.transition(first, "vm_assigning", device=device, at=context(desk).clock() - on_time)
    with desk.hub.pool.connection() as connection:
        assert watchdog.report_lag(connection, UUID(str(device.id)), context(desk).clock()) == timedelta(0)


def test_the_delays_of_all_connected_devices_are_read_at_once_as_for_each(desk: Desk) -> None:
    """`report_lags` names every connected device with what `report_lag` says of it, and no other device: one that is
    late, one beyond the cap, one on time and, once the report is no longer fresh, none. A device whose connection has
    ended is left out, also while its last heartbeat is recent."""
    _task, first = desk.started()
    device = placed_on(desk, first)
    both = {str(desk.scene.device.id), str(desk.scene.other_device.id)}
    keep_online(desk)
    steps = (("vm_assigning", 300, 300), ("vm_ready", 18_000, watchdog.LAG_CAP_SECONDS), ("sandbox_ready", 10, 0))
    for state, late, expected in steps:
        now = context(desk).clock()
        desk.transition(first, state, device=device, at=now - timedelta(seconds=late))
        with desk.hub.pool.connection() as connection:
            found = watchdog.report_lags(connection, now, now - timedelta(seconds=30))
            assert found == {item: watchdog.report_lag(connection, UUID(item), now) for item in both}
        assert found == {**dict.fromkeys(both, timedelta(0)), str(device.id): timedelta(seconds=expected)}
    desk.transition(first, "agent_starting", device=device, at=now - timedelta(seconds=300))
    with desk.hub.pool.connection() as connection:
        fresh = timedelta(seconds=watchdog.LAG_FRESH_SECONDS)
        assert watchdog.report_lags(connection, now, now - timedelta(seconds=30))[str(device.id)] > timedelta(0)
        old = watchdog.report_lags(connection, now + fresh, now - timedelta(seconds=30))
        assert old == dict.fromkeys(both, timedelta(0))
        assert watchdog.report_lags(connection, now, now) == {}  # no heartbeat after the moment: not connected
    # its connection ended, its last heartbeat still is after the moment
    desk.execute("UPDATE hub.device_presence SET disconnected_at = %s WHERE device_id = %s", now, device.id)
    with desk.hub.pool.connection() as connection:
        left = watchdog.report_lags(connection, now, now - timedelta(seconds=30))
        assert left == dict.fromkeys(both - {str(device.id)}, timedelta(0))


def test_which_state_is_judged_later_by_the_delay_of_the_reports(desk: Desk) -> None:
    """The delay moves the age of the states the hub counts from a moment the device acts on at once (`LAGGING`) and
    of a state an operation moved; a state between two reports of the device is late at both ends alike."""
    since = context(desk).clock()
    lag, worked = timedelta(seconds=300), since + timedelta(seconds=40)
    assert watchdog.judged_since("requested", since, since, lag) == since + lag
    assert watchdog.judged_since("vm_ready", since, since, lag) == since + lag
    for state in ("vm_assigning", "sandbox_ready", "agent_starting", "prompt_delivering", "resuming", "stopping"):
        assert watchdog.judged_since(state, since, since, lag) == since
    assert watchdog.judged_since("agent_starting", since, worked, lag) == worked + lag
    assert watchdog.judged_since("idle", since, worked, lag) == since  # no transitional state


def heartbeat_names(desk: Desk, session: str, state: str) -> None:
    """The newest heartbeat of the session's device names it in `state`; it does not pass the device's outbox."""
    desk.execute(
        "UPDATE hub.device_presence SET reported_states ="
        " jsonb_build_object(%s::text, jsonb_build_array(%s::text, %s::float8))"
        " WHERE device_id = (SELECT s.device_id FROM hub.session s WHERE s.id = %s)",
        session,
        state,
        desk.hub.clock().timestamp(),
        session,
    )


@pytest.mark.parametrize("state", ["requested", *START_CHAIN, "resuming"])
def test_a_session_its_device_names_at_work_is_not_ended_for_late_reports(desk: Desk, state: str) -> None:
    """2026-12-30: the reports of a device ran further and further behind, so no delay of a report that arrived showed
    how late the next one was. The session worked all the time and requested no operation; the hub still read a state
    of its start and ended it `stalled`. The heartbeat names it `working`: it is not ended, however late the report."""
    task, first = desk.started()
    if state == "resuming":
        desk.walk(first, "vm_assigning", "prompt_delivering", "working", "idle", "suspended")
        desk.hub.clock.advance(1)
        desk.prompt(desk.scene.writer, task)
    if state != "requested":
        desk.transition(first, state)
    desk.hub.clock.advance(watchdog.MAX_SECONDS[state] + 2 * watchdog.LAG_CAP_SECONDS)
    keep_online(desk)
    heartbeat_names(desk, first, "working")
    assert run(desk) == 0
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert not watchdog.handle(connection, UUID(task), UUID(first), desk.hub.clock(), Effects())
    assert desk.session(first)["state"] == state
    assert audit_rows(desk, "session.failed") == []
    assert [row[0] for row in mains(desk, task)] == [first]  # no further session was started
    # a device that names the session in the very state the hub reads: it really hangs there
    heartbeat_names(desk, first, state)
    assert run(desk) == 1
    assert mains(desk, task)[0][1:3] == ("failed", "stalled")


def test_a_start_that_moved_on_is_held_back_up_to_the_bound(desk: Desk) -> None:
    """The heartbeat names a later state of the start than the hub reads: the reports are late, and the hub waits for
    them, but not without a limit - an outbox that never empties again keeps no start that does not work."""
    task, first = desk.started()
    desk.transition(first, "vm_assigning")
    desk.hub.clock.advance(watchdog.MAX_SECONDS["vm_assigning"] + watchdog.HELD_SECONDS - 1)
    keep_online(desk)
    heartbeat_names(desk, first, "agent_starting")
    assert run(desk) == 0
    assert desk.session(first)["state"] == "vm_assigning"
    desk.hub.clock.advance(1)
    keep_online(desk)
    assert run(desk) == 1
    assert mains(desk, task)[0][1:3] == ("failed", "stalled")


@pytest.mark.parametrize("named", ["idle", "suspended"])
@pytest.mark.parametrize("state", ["requested", *START_CHAIN])
def test_a_subagent_that_rests_after_its_first_turn_is_no_stalled_start(desk: Desk, state: str, named: str) -> None:
    """The steps of a start pass the device's outbox, its first turn and the end of it do not (ADR-048): a subagent with
    a short first turn is read in its start until the outbox catches up, which took two and a half hours on 2027-01-01.
    Its device names it at rest: it is neither ended nor started again. One its device names in the very state the hub
    reads hangs there, and its limit ends it."""
    task, main = desk.started()
    desk.walk(main, "vm_assigning", "prompt_delivering", "working")
    child = new_id()
    desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, parent_session_id, state,"
        " agent_kind, created_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, 1, id, 'requested',"
        " agent_kind, created_at FROM hub.session WHERE id = %s",
        child,
        main,
    )
    if state != "requested":
        desk.transition(child, state)
    desk.hub.clock.advance(watchdog.MAX_SECONDS[state] + 2 * watchdog.HELD_SECONDS)
    keep_online(desk)
    heartbeat_names(desk, child, named)
    assert run(desk) == 0
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert not watchdog.handle(connection, UUID(task), UUID(child), desk.hub.clock(), Effects())
    assert desk.session(child)["state"] == state
    heartbeat_names(desk, child, state)
    assert run(desk) == 1
    assert (desk.session(child)["state"], desk.session(child)["state_reason"]) == ("failed", "stalled")


def test_rests() -> None:
    """Only a subagent in its start chain: a main session may hold a prompt nobody delivered, and a resume keeps its
    limit."""
    assert watchdog.rests("prompt_delivering", 1, "idle")
    assert not watchdog.rests("prompt_delivering", 0, "idle")
    assert not watchdog.rests("resuming", 1, "idle")
    assert not watchdog.rests("prompt_delivering", 1, "agent_starting")
    assert not watchdog.rests("prompt_delivering", 1, None)


@pytest.mark.parametrize("state", ["idle", "suspended"])
def test_a_follow_up_prompt_reported_late_does_not_end_the_session_that_works_on_it(desk: Desk, state: str) -> None:
    """The hub learns the delivery of a follow-up prompt only from the transition `working`, which was more than
    `PROMPT_SECONDS` late: it ended the session that worked on the prompt and gave the prompt to a new one."""
    task, first, _follow = waiting_with_a_prompt(desk, state)
    desk.hub.clock.advance(watchdog.PROMPT_SECONDS + 1)
    keep_online(desk)
    heartbeat_names(desk, first, "working")
    assert run(desk) == 0
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert not watchdog.handle(connection, UUID(task), UUID(first), desk.hub.clock(), Effects())
    heartbeat_names(desk, first, "prompt_delivering")  # on its way, held back up to the bound
    assert run(desk) == 0
    assert [row[0] for row in mains(desk, task)] == [first]
    heartbeat_names(desk, first, state)  # it waits, and its prompt was lost
    assert run(desk) == 1
    assert mains(desk, task)[0][1:3] == ("failed", "stalled")


def test_an_undelivered_prompt_is_judged_only_as_far_as_the_reports_reach(desk: Desk) -> None:
    """A short turn may have begun and ended while its reports were on their way: the device names the session waiting
    again, and the hub knows of the turn only once it holds the reports."""
    task, first, _follow = waiting_with_a_prompt(desk, "idle")
    desk.hub.clock.advance(400)
    late = context(desk).clock() - timedelta(seconds=400)
    desk.transition(first, "suspended", device=placed_on(desk, first), at=late)
    heartbeat_names(desk, first, "suspended")
    desk.hub.clock.advance(watchdog.PROMPT_SECONDS + 399)
    keep_online(desk)
    assert run(desk) == 0
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert not watchdog.handle(connection, UUID(task), UUID(first), desk.hub.clock(), Effects())
    desk.hub.clock.advance(1)
    keep_online(desk)
    assert run(desk) == 1
    assert mains(desk, task)[0][1:3] == ("failed", "stalled")


def named_at_work(desk: Desk, session: str, seconds_ago: float) -> None:
    """A heartbeat named the session `working` so long ago, by the hub's clock."""
    desk.execute(
        "UPDATE hub.device_presence SET worked_at = jsonb_build_object(%s::text, %s::float8) WHERE device_id = %s",
        session,
        desk.hub.clock().timestamp() - seconds_ago,
        desk.session(session)["device_id"],
    )


@pytest.mark.parametrize("state", ["idle", "suspended"])
def test_a_short_turn_behind_late_reports_does_not_end_the_session(desk: Desk, state: str) -> None:
    """The session took the prompt, worked and waits again, and no report of it arrived; the last one the hub holds was
    on time, so no delay is measured. A heartbeat named it `working` meanwhile: its prompt is not carried out twice."""
    task, first, _follow = waiting_with_a_prompt(desk, state)
    desk.hub.clock.advance(watchdog.PROMPT_SECONDS)
    keep_online(desk)
    heartbeat_names(desk, first, state)
    named_at_work(desk, first, 100)
    assert run(desk) == 0
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert not watchdog.handle(connection, UUID(task), UUID(first), desk.hub.clock(), Effects())
    assert [row[0] for row in mains(desk, task)] == [first]
    desk.hub.clock.advance(watchdog.HELD_SECONDS)  # the reports never came: not without a limit
    keep_online(desk)
    assert run(desk) == 1
    assert mains(desk, task)[0][1:3] == ("failed", "stalled")


def test_the_heartbeat_of_an_earlier_turn_does_not_hold_a_lost_prompt_back(desk: Desk) -> None:
    """The session worked before the prompt came; the prompt was lost and goes to a new session at the limit."""
    task, first, _follow = waiting_with_a_prompt(desk, "idle")
    desk.hub.clock.advance(watchdog.PROMPT_SECONDS)
    keep_online(desk)
    heartbeat_names(desk, first, "idle")
    named_at_work(desk, first, watchdog.PROMPT_SECONDS + 60)
    assert run(desk) == 1
    assert mains(desk, task)[0][1:3] == ("failed", "stalled")


def test_prompt_behind() -> None:
    since = datetime(2026, 12, 31, tzinfo=UTC)
    margin, second = timedelta(seconds=watchdog.ON_TIME_SECONDS), timedelta(seconds=1)
    lag, held = timedelta(seconds=200), timedelta(seconds=watchdog.HELD_SECONDS)
    waited = since + timedelta(seconds=30)

    def behind(worked: datetime | None, prompt: datetime | None) -> timedelta:
        return watchdog.Judged(since, behind=lag, worked=worked).prompt_behind(prompt)

    assert behind(None, waited) == lag  # no heartbeat named it at work
    assert behind(waited + second, None) == lag  # it holds no prompt
    assert behind(waited, waited) == lag
    assert behind(waited + second, waited) == held  # long after the last turn: no margin (Review 2 of #4613)
    # the prompt came right after the last turn ended: a heartbeat may still cross the report of that end
    assert behind(since + margin, since + second) == lag
    assert behind(since + margin + second, since + second) == held
    # the prompt came during the last turn the hub knows, and a heartbeat crossed the report of its end
    assert behind(since + margin, since - margin) == lag
    assert behind(since + margin + second, since - margin) == held
    # the report of that end was late itself: its device's time counts, at the hub's time at the latest
    prompt, worked = since - timedelta(minutes=13), since - timedelta(minutes=11)
    late = watchdog.Judged(since, behind=lag, worked=worked, ended=since - timedelta(minutes=38))
    assert late.prompt_behind(prompt) == held
    assert replace(late, ended=worked).prompt_behind(prompt) == lag
    assert replace(late, ended=since + held, worked=since + margin + second).prompt_behind(prompt) == held


def test_a_turn_before_the_late_report_of_the_last_one_does_not_end_the_session(desk: Desk) -> None:
    """Review 1 of #4613: the last turn ended, the next one took the prompt and ended too, and only then the report of
    the first end arrived. By the hub's time of that report the second turn lay before the wait, and its prompt was
    carried out twice."""
    task, first, _follow = waiting_with_a_prompt(desk, "idle")
    ended = desk.hub.clock() - timedelta(minutes=25)
    desk.hub.clock.advance(780)
    desk.transition(first, "suspended", device=placed_on(desk, first), at=ended)
    heartbeat_names(desk, first, "suspended")
    named_at_work(desk, first, 660)  # two minutes after the prompt came
    # past the limit and the measured delay of its report (`LAG_CAP_SECONDS` at most)
    desk.hub.clock.advance(watchdog.PROMPT_SECONDS + watchdog.LAG_CAP_SECONDS + 1)
    keep_online(desk)
    assert run(desk) == 0
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert not watchdog.handle(connection, UUID(task), UUID(first), desk.hub.clock(), Effects())
    assert [row[0] for row in mains(desk, task)] == [first]
    desk.hub.clock.advance(watchdog.HELD_SECONDS)  # not without a limit
    keep_online(desk)
    assert run(desk) == 1
    assert mains(desk, task)[0][1:3] == ("failed", "stalled")


def test_a_start_its_device_names_further_on_is_not_placed_again_for_reports_38_minutes_late(desk: Desk) -> None:
    """The delay measured on 2026-12-30: the hub still reads `requested`, the device names the session past its first
    turn. Not even the short limit of a start without a VM ends it while the reports may still come."""
    task, first = desk.started()
    desk.hub.clock.advance(2280)
    keep_online(desk)
    heartbeat_names(desk, first, "idle")
    with desk.hub.pool.connection() as connection:
        now, device = desk.hub.clock(), UUID(str(desk.session(first)["device_id"]))
        judgment = watchdog.judged(connection, UUID(first), device, "requested", now - timedelta(seconds=2280), now=now)
    assert not watchdog.unplaced("requested", judgment.since, now)
    assert run(desk) == 0
    assert [row[0] for row in mains(desk, task)] == [first]


def beats(desk: Desk, session: str, states: dict[str, str], *, first: bool = True) -> None:
    """One frame of a heartbeat of the session's device, as its live channel stores it: the first one of a regular
    heartbeat, which alone carries the load measurement, or a later one."""
    device = UUID(str(desk.session(session)["device_id"]))
    # a heartbeat counts only for a device bound to its organization, as an enrollment stores it
    desk.execute("UPDATE hub.device SET owner_org = %s WHERE id = %s", desk.org, device)
    [(instance, connected_at, capacity)] = desk.rows(
        "SELECT p.hub_instance, p.connected_at, d.capacity FROM hub.device_presence p"
        " JOIN hub.device d ON d.id = p.device_id WHERE p.device_id = %s",
        device,
    )
    with desk.hub.pool.connection() as connection, connection.transaction():
        beat = presence.heartbeat(
            connection,
            device,
            instance=instance,
            connected_at=connected_at,
            now=desk.hub.clock(),
            capacity={**capacity, "cpu_use_pct": 20, "memory_use_pct": 30} if first else capacity,
            states=states,
        )
    assert beat.current


def comes_back(desk: Desk, session: str) -> None:
    """The session's device connects, as `presence.connect` writes it: the heartbeat time moves, and no frame came."""
    now, back = desk.hub.clock(), "UPDATE hub.device_presence SET connected_at = %s, last_heartbeat_at = %s"
    desk.execute(f"{back} WHERE device_id = %s", now, now, desk.session(session)["device_id"])


def reconnects(desk: Desk, session: str) -> None:
    """The session's device connects through this hub process."""
    device = UUID(str(desk.session(session)["device_id"]))
    now, window = desk.hub.clock(), desk.hub.config.device_online_seconds
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert presence.connect(connection, device, "hub-two", now, window) is not None


def test_connections_that_end_before_a_heartbeat_do_not_end_a_session_at_work(desk: Desk) -> None:
    """Review 1 of #4663: a frame named the start `working`, then connections of 13 to 20 s ended before their first
    heartbeat. Each connect counted as contact, so 45 s after the frame the start was ended and its prompt ran again."""
    task, first = desk.started()
    desk.hub.clock.advance(watchdog.MAX_SECONDS["requested"])
    keep_online(desk)
    beats(desk, first, {first: "working"})
    for seconds in (20, 13, 14):
        desk.hub.clock.advance(seconds)
        comes_back(desk, first)
        assert run(desk) == 0
        with desk.hub.pool.connection() as connection, connection.transaction():
            assert not watchdog.handle(connection, UUID(task), UUID(first), desk.hub.clock(), Effects())
    beats(desk, first, {})  # the first frame after the silence names a part of the sessions only
    assert run(desk) == 0
    assert [row[0] for row in mains(desk, task)] == [first]


def test_a_split_heartbeat_does_not_hide_that_a_start_moved_on(desk: Desk) -> None:
    """Review 2 of #4613: the frame with the sessions names a start past its first turn, the last frame names VMs only,
    and the reports are 38 minutes late. The start is not placed again, and its prompt is not carried out twice."""
    task, first = desk.started()
    desk.hub.clock.advance(2280)
    keep_online(desk)
    beats(desk, first, {first: "idle"})
    beats(desk, first, {}, first=False)
    assert run(desk) == 0
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert not watchdog.handle(connection, UUID(task), UUID(first), desk.hub.clock(), Effects())
    assert [row[0] for row in mains(desk, task)] == [first]
    # two complete heartbeats leave it out: judged by the other rules again, and the read with the locked row says so
    for said in ("idle", "idle", None):
        desk.hub.clock.advance(15)
        keep_online(desk)
        beats(desk, first, {})
        with desk.hub.pool.connection() as connection, connection.transaction():
            locked = watchdog._locked(connection, UUID(task), UUID(first), desk.hub.clock())
        assert locked is not None
        assert locked[1].heard is not None
        assert locked[1].heard.named == said
    assert run(desk) == 1
    assert mains(desk, task)[0][1:3] == ("failed", "stalled")


def test_a_session_no_frame_names_is_judged_as_of_the_newest_complete_heartbeat(desk: Desk) -> None:
    """Review 2 of #4663: what the device said last is as old as its newest complete heartbeat. The limit of a start it
    does not name stands still until the next one, also over a reconnect, so a frame that was cut off ends nothing."""
    task, first = desk.started()
    desk.transition(first, "agent_starting")
    limit = watchdog.MAX_SECONDS["agent_starting"]
    desk.hub.clock.advance(limit - 15)
    # the newest complete heartbeat is 15 s before the limit, also over the reconnect, and 15 s past it at the end
    for seconds, connects, ended in ((0, False, 0), (10, False, 0), (15, True, 0), (5, False, 0), (15, False, 1)):
        desk.hub.clock.advance(seconds)
        keep_online(desk)
        if connects:
            reconnects(desk, first)
        else:
            beats(desk, first, {})
        assert run(desk) == ended
    assert mains(desk, task)[0][1:3] == ("failed", "stalled")


def test_the_limit_from_an_operation_stands_still_without_a_complete_heartbeat(desk: Desk) -> None:
    """Review 1 of #4764: the age of the newest complete heartbeat moved the limit of a state's start alone. A session
    that requested an operation after that heartbeat was ended while its device connected without one."""
    task, first = desk.started()
    desk.transition(first, "agent_starting")
    # past its limit before the first heartbeat, so only the operation holds the start back
    desk.hub.clock.advance(watchdog.MAX_SECONDS["agent_starting"] + 15)
    keep_online(desk)
    beats(desk, first, {})
    desk.hub.clock.advance(15)
    beats(desk, first, {})  # the heartbeat before it was complete, and it did not name the start yet
    requests_an_operation(desk, first)
    desk.hub.clock.advance(watchdog.MAX_SECONDS["agent_starting"] + 10)
    reconnects(desk, first)
    assert run(desk) == 0
    for ended in (0, 1):  # the second heartbeat proves the first one complete: the session is not on the device
        beats(desk, first, {})
        assert run(desk) == ended
        desk.hub.clock.advance(15)
    assert mains(desk, task)[0][1:3] == ("failed", "stalled")


def test_a_pass_between_the_first_frames_of_a_connection_ends_no_session(desk: Desk) -> None:
    """Review 2 of #4613: a device came back after a gap, and its first frame named only a part of its sessions. A pass
    before the next frame ended a session at work that this one would have named."""
    task, first, _follow = waiting_with_a_prompt(desk, "idle")
    desk.hub.clock.advance(watchdog.PROMPT_SECONDS)
    keep_online(desk)
    comes_back(desk, first)
    beats(desk, first, {new_id(): "working"})
    assert run(desk) == 0
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert not watchdog.handle(connection, UUID(task), UUID(first), desk.hub.clock(), Effects())
    beats(desk, first, {first: "working"}, first=False)
    assert run(desk) == 0
    assert [row[0] for row in mains(desk, task)] == [first]
    # no frame ever names it: it is held back until a second heartbeat proves the first one complete
    desk.execute("UPDATE hub.device_presence SET reported_states = NULL, worked_at = NULL")
    for ended in (0, 1):
        desk.hub.clock.advance(15)
        keep_online(desk)
        beats(desk, first, {})
        assert run(desk) == ended
    assert mains(desk, task)[0][1:3] == ("failed", "stalled")


def test_a_turn_right_after_its_prompt_is_seen(desk: Desk) -> None:
    """Review 2 of #4613: a session idle for long took a prompt, a heartbeat named it at work 5 s later, and the turn
    ended before the next heartbeat. The margin for the end of the last turn hid it, and the prompt ran again."""
    task, first, _follow = waiting_with_a_prompt(desk, "idle", waited=3600)
    desk.hub.clock.advance(watchdog.PROMPT_SECONDS)
    keep_online(desk)
    heartbeat_names(desk, first, "idle")
    named_at_work(desk, first, watchdog.PROMPT_SECONDS - 5)
    assert run(desk) == 0
    assert [row[0] for row in mains(desk, task)] == [first]


def test_a_device_that_reconnected_is_not_judged_before_its_first_heartbeat(desk: Desk) -> None:
    """Review 2 of #4603: a connect clears what the last heartbeat named, so a session that worked on its prompt looked
    idle until the first heartbeat of the new connection."""
    task, first, _follow = waiting_with_a_prompt(desk, "idle")
    desk.hub.clock.advance(watchdog.PROMPT_SECONDS)
    keep_online(desk)
    comes_back(desk, first)
    assert run(desk) == 0
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert not watchdog.handle(connection, UUID(task), UUID(first), desk.hub.clock(), Effects())
    beats(desk, first, {first: "idle"})  # it waits, and its prompt was lost
    assert run(desk) == 1
    assert mains(desk, task)[0][1:3] == ("failed", "stalled")


@pytest.mark.parametrize("named", ["working", "prompt_delivering"])
def test_a_heartbeat_that_comes_while_the_end_is_prepared_still_counts(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, named: str
) -> None:
    """Review 2 of #4603: `handle` reads its evidence before the locks, and a heartbeat changes neither the session's
    row nor its transitions. What it names is read again with the locked row: the session is left to the next pass."""
    task, first, _follow = waiting_with_a_prompt(desk, "idle")
    desk.hub.clock.advance(watchdog.PROMPT_SECONDS)
    keep_online(desk)
    heartbeat_names(desk, first, "idle")
    read = watchdog._evidence

    def beats(connection: Any, session_id: UUID, now: Any) -> Any:
        found = read(connection, session_id, now)
        heartbeat_names(desk, first, named)
        return found

    monkeypatch.setattr(watchdog, "_evidence", beats)
    assert run(desk) == 0
    assert mains(desk, task) == [(first, "idle", None, None)]
    monkeypatch.setattr(watchdog, "_evidence", read)
    heartbeat_names(desk, first, "idle")
    assert run(desk) == 1


def test_a_prompt_at_a_terminal_gets_the_whole_later_limit_from_its_arrival(desk: Desk) -> None:
    """Review 2 of #4603: a session waited 40 min at its terminal, then a prompt came and the runner finished it behind
    late reports. The later limit counted from the start of the wait and was over before the delivery began."""
    since = datetime(2026, 12, 31, tzinfo=UTC)
    held, waited = timedelta(seconds=watchdog.HELD_SECONDS), since + timedelta(minutes=70)
    late = watchdog.Judged(since + held, held=held)
    assert late.delivering(late.since, waited) == waited + held
    assert late.delivering(late.since, None) == since + held
    assert late.delivering(late.since, since - timedelta(minutes=1)) == since + held  # its own first prompt
    assert watchdog.Judged(since).delivering(since, waited) == waited

    task, first = at_its_terminal(desk)
    desk.hub.clock.advance(2400)
    assert desk.prompt(desk.scene.writer, task).json()["session_id"] == first
    desk.hub.clock.advance(watchdog.MAX_SECONDS["prompt_delivering"] + watchdog.HELD_SECONDS - 1)
    keep_online(desk)
    heartbeat_names(desk, first, "idle")
    assert run(desk) == 0
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert not watchdog.handle(connection, UUID(task), UUID(first), desk.hub.clock(), Effects())
    desk.hub.clock.advance(1)
    keep_online(desk)
    assert run(desk) == 1
    assert mains(desk, task)[0][1:3] == ("failed", "stalled")


def test_what_the_heartbeat_names_does_not_hold_a_stop_back(desk: Desk) -> None:
    task, first = desk.started()
    desk.walk(first, "vm_assigning", "prompt_delivering", "working", "stopping")
    desk.hub.clock.advance(watchdog.MAX_SECONDS["stopping"])
    keep_online(desk)
    heartbeat_names(desk, first, "working")
    assert run(desk) == 1
    assert mains(desk, task) == [(first, "stopped", "stalled", None)]


def ending_child(desk: Desk) -> tuple[str, str, str]:
    """`(task, main, child)`: a subagent the hub ended because its job is done, longer ago than a stop may take."""
    task, main = desk.started()
    desk.walk(main, "vm_assigning", "prompt_delivering", "working")
    child = child_of(desk, main)
    desk.transition(child, "stopping", device=placed_on(desk, child))
    desk.execute("UPDATE hub.session SET state_reason = %s WHERE id = %s", job_end.REASON, child)
    desk.hub.clock.advance(watchdog.MAX_SECONDS["stopping"])
    keep_online(desk)
    return task, main, child


def ends(desk: Desk, task: str, session: str) -> bool:
    """Whether `watchdog.handle` ends the session; what it does is rolled back."""
    with desk.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        return watchdog.handle(connection, UUID(task), UUID(session), desk.hub.clock(), Effects())


@pytest.mark.parametrize("named", ["idle", "suspended", "working"])
def test_an_end_its_device_keeps_for_a_running_job_is_not_stalled(desk: Desk, named: str) -> None:
    """ADR-088 amendment PR-5819: the device keeps the end of a subagent whose job is done while a job runs, and names
    the subagent in the state it rests in. However long that takes the hub does not end it, which would end the job;
    once the device names it `stopping`, the stop is judged as any other."""
    task, _main, child = ending_child(desk)
    for _hour in range(3):
        heartbeat_names(desk, child, named)
        assert run(desk) == 0
        assert not ends(desk, task, child)
        desk.hub.clock.advance(3600)
        keep_online(desk)
    assert desk.rows("SELECT state FROM hub.session WHERE id = %s", child) == [("stopping",)]
    heartbeat_names(desk, child, "stopping")
    assert ends(desk, task, child)
    assert run(desk) == 1
    assert (desk.session(child)["state"], desk.session(child)["state_reason"]) == ("stopped", "stalled")


def test_a_kept_end_is_judged_once_a_complete_heartbeat_leaves_the_subagent_out(desk: Desk) -> None:
    """A device that connected again and sent no complete heartbeat yet did not say that it has the subagent no more."""
    task, main, child = ending_child(desk)
    desk.execute("UPDATE hub.device_presence SET reported_states = NULL, worked_at = NULL")
    reconnects(desk, main)  # the device of both
    assert run(desk) == 0
    assert not ends(desk, task, child)
    for ended in (0, 1):  # the second heartbeat proves the first one complete
        desk.hub.clock.advance(15)
        keep_online(desk)
        beats(desk, main, {})
        assert run(desk) == ended
    assert (desk.session(child)["state"], desk.session(child)["state_reason"]) == ("stopped", "stalled")


@pytest.mark.parametrize(
    ("change", "of"),
    [
        ("UPDATE hub.session SET state_reason = NULL WHERE id = %s", "child"),
        ("UPDATE hub.session SET state_reason = 'device_short' WHERE id = %s", "child"),
        ("UPDATE hub.session SET depth = 0, parent_session_id = NULL WHERE id = %s", "child"),
        ("UPDATE hub.task SET state = 'closed', closed_at = now(), status = 'completed' WHERE id = %s", "task"),
        ("UPDATE hub.session SET state = 'stopping' WHERE id = %s", "main"),
        ("UPDATE hub.session SET state = 'stopped' WHERE id = %s", "main"),
        ("UPDATE hub.session SET state = 'failed' WHERE id = %s", "main"),
    ],
    ids=["a_stop", "a_move", "a_main_session", "task_closed", "parent_stopping", "parent_stopped", "parent_failed"],
)
def test_every_other_stop_keeps_its_limit_whatever_the_heartbeat_names(desk: Desk, change: str, of: str) -> None:
    """Only the end the device state lists with `end_keeps_jobs` waits for a job. A person's or the parent's stop (which
    takes the reason away), a move, a main session, and the end of a closed task or of an ending parent do not."""
    task, main, child = ending_child(desk)
    heartbeat_names(desk, child, "idle")
    assert not ends(desk, task, child)
    desk.execute(change, {"task": task, "main": main, "child": child}[of])
    assert ends(desk, task, child)
    run(desk)
    assert (desk.session(child)["state"], desk.session(child)["state_reason"]) == ("stopped", "stalled")


def test_moved_on() -> None:
    assert watchdog.moved_on("requested", "vm_assigning")
    assert watchdog.moved_on("resuming", "idle")
    assert watchdog.moved_on("idle", "resuming")
    assert not watchdog.moved_on("vm_ready", None)  # the heartbeat names nothing: the other rules judge
    assert not watchdog.moved_on("vm_ready", "vm_ready")
    assert not watchdog.moved_on("idle", "suspended")  # the idle timer delivers no prompt
    assert not watchdog.moved_on("suspended", "stopping")
    assert not watchdog.moved_on("stopping", "working")


def test_the_watchdog_does_not_wait_for_a_held_audit_lock(desk: Desk) -> None:
    """The end of a session writes audit rows and needs the global lock. While another transaction holds it, the pass
    ends after a short wait without a change, and the next one ends the session."""
    task, first = desk.started()
    desk.transition(first, "agent_starting")
    desk.hub.clock.advance(watchdog.MAX_SECONDS["agent_starting"])
    keep_online(desk)
    with desk.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        assert run(desk) == 0
    assert mains(desk, task) == [(first, "agent_starting", None, None)]
    assert run(desk) == 1
    assert mains(desk, task)[0][1:3] == ("failed", "stalled")


BUSY_LOCK = 4_613_000_001
"""A lock no code of the hub takes: another transaction of the test holds it."""


def test_a_session_whose_lock_is_held_does_not_hold_the_others_up(
    desk: Desk, published: MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A later lock of the transaction is bounded as well (`brief_audit_lock`). The end of the first session is written
    already when the lock it needs next is really held by another transaction: the wait ends by itself, everything
    written is rolled back, no hint goes out for it, and the pass goes on with the next session. Once the lock is free
    the next pass ends the first one too."""
    started = [desk.started() for _ in range(2)]
    for _task, session in started:
        desk.transition(session, "agent_starting", device=placed_on(desk, session))
    desk.hub.clock.advance(watchdog.MAX_SECONDS["agent_starting"])
    keep_online(desk)
    published.clear()
    (held_task, held), (other_task, other) = started
    start = recovery.start
    written: list[Any] = []

    def busy(connection: Any, task: Any, session_id: UUID, *args: Any, **options: Any) -> Any:
        found = start(connection, task, session_id, *args, **options)
        if str(session_id) == held:
            written.append(connection.execute("SELECT state FROM hub.session WHERE id = %s", (session_id,)).fetchone())
            connection.execute("SELECT pg_advisory_xact_lock(%s)", (BUSY_LOCK,))
        return found

    monkeypatch.setattr(recovery, "start", busy)
    with desk.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (BUSY_LOCK,))
        assert run(desk) == 1
    assert written == [("failed",)]  # the wait began after the write
    assert mains(desk, held_task) == [(held, "agent_starting", None, None)]
    assert len(audit_rows(desk, "session.failed")) == 1  # the other session's alone
    assert mains(desk, other_task)[0][1:3] == ("failed", "stalled")
    assert reconciled(published) == [desk.session(other)["device_id"]]
    keep_online(desk)
    assert run(desk) == 1
    assert mains(desk, held_task)[0][1:3] == ("failed", "stalled")


def test_an_operation_before_the_state_began_or_of_a_stopping_session_proves_nothing(desk: Desk) -> None:
    task, first = desk.started()
    requests_an_operation(desk, first)  # at the moment it was placed: not after it
    desk.hub.clock.advance(watchdog.MAX_SECONDS["requested"])
    keep_online(desk)
    assert run(desk) == 1
    assert mains(desk, task)[0][1:3] == ("failed", "stalled")
    with desk.hub.pool.connection() as connection:
        now = context(desk).clock()
        since = now - timedelta(seconds=30)
        assert watchdog.worked_since(connection, UUID(first), "stopping", since, now) == since
        assert watchdog.worked_since(connection, UUID(first), "idle", since, now) == since
    requests_an_operation(desk, first)  # a recent one: it would move a state of the start chain or a resume
    with desk.hub.pool.connection() as connection:
        assert watchdog.worked_since(connection, UUID(first), "resuming", since, now) == now
        assert watchdog.worked_since(connection, UUID(first), "stopping", since, now) == since
        assert watchdog.worked_since(connection, UUID(first), "idle", since, now) == since
    assert watchdog.proved_at("resuming", since, now, now) == now
    assert watchdog.proved_at("stopping", since, now, now) == watchdog.proved_at("idle", since, now, now) == since
    assert watchdog.proved_at("resuming", since, None, now) == since
    assert watchdog.proved_at("resuming", since, since, now) == since


def test_an_operation_registered_while_the_end_is_prepared_still_counts(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`handle` reads its evidence before the locks. An operation the session registers after that and before the
    locks is seen with the locked row: the session works and is not ended."""
    started, first = desk.started()
    desk.hub.clock.advance(watchdog.MAX_SECONDS["requested"])
    keep_online(desk)
    read = watchdog._evidence

    def works(connection: Any, session_id: UUID, now: Any) -> Any:
        found = read(connection, session_id, now)
        requests_an_operation(desk, first)
        return found

    monkeypatch.setattr(watchdog, "_evidence", works)
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert not watchdog.handle(connection, UUID(started), UUID(first), desk.hub.clock(), Effects())
    assert desk.session(first)["state"] == "requested"
    monkeypatch.setattr(watchdog, "_evidence", read)
    desk.hub.clock.advance(watchdog.MAX_SECONDS["requested"])
    keep_online(desk)
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert watchdog.handle(connection, UUID(started), UUID(first), desk.hub.clock(), Effects())


def test_an_operation_of_a_clock_ahead_counts_at_the_hubs_time_at_the_latest(desk: Desk) -> None:
    """The moment of an operation is the requesting side's clock, which may run ahead of the hub's."""
    _task, first = desk.started()
    since = context(desk).clock()
    desk.hub.clock.advance(90)
    requests_an_operation(desk, first)
    with desk.hub.pool.connection() as connection:
        now = context(desk).clock()
        assert watchdog.worked_since(connection, UUID(first), "requested", since, now) == now
        earlier = now - timedelta(seconds=30)
        assert watchdog.worked_since(connection, UUID(first), "requested", since, earlier) == earlier


def resumed_again_while_working(desk: Desk) -> tuple[str, str, str]:
    """The task of 2026-12-11 (01a260ae, session 01a26459): the session waits `suspended`, a person's prompt resumes it
    and its turn runs (`working`); its device resumes it again while the turn runs (`working` -> `resuming`, no
    `idle` between) and that resume never ends. `(task, session, prompt)`."""
    task, first = desk.started()
    desk.walk(first, "vm_assigning", "prompt_delivering", "working", "idle", "suspended")
    desk.hub.clock.advance(1)
    follow = desk.prompt_event(desk.scene.writer, task)
    assert desk.prompt(desk.scene.writer, task, follow).json()["session_id"] == first
    desk.walk(first, "resuming", "working", "resuming")
    return task, first, str(follow["header"]["id"])


def test_a_turn_its_device_resumed_again_continues_by_itself(desk: Desk, published: MemoryPublisher) -> None:
    """2026-12-11: the watchdog ended the session `stalled` 20 minutes after the second `resuming`, and nothing
    started again - the prompt had been delivered (no prompt pending) and the session had not failed `working`, so
    the automatic attempt found nothing to take and the task stayed `failed` ("Retry") until a person wrote. The
    interrupted instruction is unanswered: the attempt takes it again and continues by itself."""
    task, first, follow = resumed_again_while_working(desk)
    desk.hub.clock.advance(watchdog.MAX_SECONDS["resuming"])
    keep_online(desk)
    assert run(desk) == 1
    found = mains(desk, task)
    assert found[0][1:3] == ("failed", "stalled")
    assert found[1][1:] == ("requested", None, "stalled")
    assert (desk.task(task)["state"], desk.task(task)["state_reason"]) == ("scheduling", "recovering")
    attempt = found[1][0]
    with desk.hub.pool.connection() as connection:
        assert [p.event_id for p in prompts.routing(connection, [task])[attempt].pending] == [follow]
    assert desk.rows("SELECT redeliver_event_id::text FROM hub.session WHERE id = %s", first) == [(follow,)]
    assert desk.rows("SELECT failover_of::text, recovery_attempt FROM hub.session WHERE id = %s", attempt) == [
        (first, 1)
    ]
    with desk.hub.pool.connection() as connection:
        # its turn did not end before the resume: no resting resume, the attempt continues the turn
        assert recovery.turn_ended(connection, UUID(first)) is None
        assert not recovery.resume_stalled(connection, UUID(first))
    # the visible note: when the attempt continues by itself, while it waits for that time unplaced
    with desk.hub.pool.connection() as connection:
        row = rows.session_frame(connection, attempt)["session"]
    [(not_before,)] = desk.rows("SELECT not_before FROM hub.session WHERE id = %s", attempt)
    assert row["recovery_not_before"] == format_time(not_before)
    desk.hub.clock.advance(max(recovery.BACKOFF_SECONDS) + 1)
    keep_online(desk)
    assert reschedule(context(desk), [UUID(desk.wg)]) == 1
    with desk.hub.pool.connection() as connection:
        assert rows.session_frame(connection, attempt)["session"]["recovery_not_before"] is None


def test_only_a_waiting_attempt_names_when_it_continues(desk: Desk) -> None:
    """`recovery_not_before` is the attempt's: a session that waits for a time of another reason (a capacity attempt,
    a person's session) names none."""
    _task, first = desk.started()
    desk.execute("UPDATE hub.session SET device_id = NULL, not_before = created_at WHERE id = %s", first)
    with desk.hub.pool.connection() as connection:
        assert rows.session_frame(connection, first)["session"]["recovery_not_before"] is None


def test_a_stalled_resume_after_a_finished_turn_leaves_the_task_resting(desk: Desk) -> None:
    """A resume without a prompt (a wake, a notice of the runner) that stalls after the session's turn had ended:
    nothing is unanswered, so no attempt - and the task is not `failed` for it (task 01a29cae, 2026-12-22): it rests
    like an idle task, and the next prompt starts a session from the newest checkpoint."""
    task, first = desk.started()
    desk.walk(first, "vm_assigning", "prompt_delivering", "working", "idle", "suspended", "resuming")
    with desk.hub.pool.connection() as connection:
        assert recovery.cut_by_platform(connection, UUID(first)) is None
    desk.hub.clock.advance(watchdog.MAX_SECONDS["resuming"])
    keep_online(desk)
    assert run(desk) == 1
    assert [row[1:3] for row in mains(desk, task)] == [("failed", "stalled")]
    assert (desk.task(task)["state"], desk.task(task)["state_reason"]) == ("idle", None)
    with desk.hub.pool.connection() as connection:
        assert recovery.resume_stalled(connection, UUID(first))
        assert recovery.rests(connection, UUID(task), UUID(first))
    assert audit_rows(desk, "session.recovered") == []
    desk.hub.clock.advance(1)
    started = desk.prompt(desk.scene.writer, task).json()["session_id"]
    assert started != first
    assert [row[0] for row in mains(desk, task)] == [first, started]


@pytest.mark.parametrize("below", [False, True])
@pytest.mark.parametrize("pause", ["credit_exhausted", "model_quota_exhausted"])
def test_a_stalled_resume_after_a_pause_with_a_reason_keeps_the_task_failed(
    desk: Desk, pause: str, below: bool
) -> None:
    """Review 1 at 73f72148: a credit or model-quota pause interrupts the turn (`idle`, no cut) and its device resumes
    the session to hand over a continuation it keeps on the device only (`agent_runner.billing.pause`,
    `agent_runner.model.fallback`). The hub cannot see that continuation, so a resume of it that stalls does not rest:
    the task stays `failed` as before, and nothing is taken (ADR-076, the rest rule of 2026-12-14) - also when a
    subagent was at work below it (`below`, Review 2 at 9dddb853: no attempt repeats the instruction then either)."""
    task, first = desk.started()
    desk.walk(first, "vm_assigning", "prompt_delivering", "working")
    child = working_child(desk, first) if below else None
    desk.hub.clock.advance(1)
    desk.transition(first, "idle")
    if child is not None:
        desk.hub.clock.advance(1)
        desk.transition(child, "idle")
    device = placed_on(desk, first)
    if pause == "model_quota_exhausted":
        desk.transition(first, "suspended", pause, device=device, wait=(desk.hub.clock() + timedelta(hours=1), False))
    else:
        desk.transition(first, "suspended", pause, device=device)
    desk.transition(first, "resuming", device=device)
    desk.hub.clock.advance(watchdog.MAX_SECONDS["resuming"])
    keep_online(desk)
    assert run(desk) == 1
    assert [row[1:3] for row in mains(desk, task)] == [("failed", "stalled")]
    assert desk.task(task)["state"] == "failed"
    assert audit_rows(desk, "session.recovered") == []
    with desk.hub.pool.connection() as connection:
        assert recovery.turn_ended(connection, UUID(first)) is not None
        assert recovery.open_below(connection, UUID(first)) is below
        assert not recovery.resume_stalled(connection, UUID(first))
        assert not recovery.rests(connection, UUID(task), UUID(first))


def working_child(desk: Desk, main: str) -> str:
    """A subagent of the main session on its device whose turn runs."""
    child = new_id()
    desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, parent_session_id, state,"
        " agent_kind, created_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, 1, id, 'vm_assigning',"
        " agent_kind, created_at FROM hub.session WHERE id = %s",
        child,
        main,
    )
    desk.walk(child, "prompt_delivering", "working")
    return child


def resumed_while_its_subagent_worked(desk: Desk) -> tuple[str, str, str]:
    """Task 01a29cae on 2026-12-22 (session 01a29cae-045d): the main session ended its turn (`idle`) to wait for its
    subagent, was suspended, its device resumed it, and the subagent's turn ended while that resume hung - its end woke
    nobody. `(task, session, first prompt)`."""
    task, first = desk.started()
    desk.walk(first, "vm_assigning", "prompt_delivering", "working")
    child = working_child(desk, first)
    desk.hub.clock.advance(1)
    desk.walk(first, "idle", "suspended", "resuming")
    desk.hub.clock.advance(1)
    desk.transition(child, "idle")
    [(prompt,)] = desk.rows("SELECT id::text FROM hub.event WHERE task_id = %s AND kind = 'prompt'", task)
    return task, first, prompt


def test_a_stalled_resume_of_a_session_waiting_for_its_subagent_continues_elsewhere(desk: Desk) -> None:
    """The case: the watchdog ended the resume `stalled` and the task stood `failed` - no prompt was pending and the
    turn had ended, so the attempt found nothing to take. The instruction whose work was open below the session is
    unanswered: the attempt takes it again, the task waits `recovering`, never `failed`, and the attempt avoids the
    device whose resume did not come back."""
    task, first, prompt = resumed_while_its_subagent_worked(desk)
    desk.hub.clock.advance(watchdog.MAX_SECONDS["resuming"])
    keep_online(desk)
    assert run(desk) == 1
    found = mains(desk, task)
    assert found[0][1:3] == ("failed", "stalled")
    assert found[1][1:] == ("requested", None, "stalled")
    assert (desk.task(task)["state"], desk.task(task)["state_reason"]) == ("scheduling", "recovering")
    attempt = found[1][0]
    assert desk.rows("SELECT redeliver_event_id::text FROM hub.session WHERE id = %s", first) == [(prompt,)]
    with desk.hub.pool.connection() as connection:
        assert [p.event_id for p in prompts.routing(connection, [task])[attempt].pending] == [prompt]
        assert health.avoided(connection, attempt) == str(desk.session(first)["device_id"])
        assert not recovery.rests(connection, UUID(task), UUID(first))  # the subagent's work was open


def test_a_prompt_after_the_rest_replaces_the_open_instruction(desk: Desk) -> None:
    """A person wrote after the session's turn ended: a resume that had come back would have handed over only that
    prompt, so the attempt takes it alone (as after a cut, `recovery._repeats_cut`)."""
    task, first, _prompt = resumed_while_its_subagent_worked(desk)
    follow = desk.prompt_event(desk.scene.writer, task)
    assert desk.prompt(desk.scene.writer, task, follow).json()["session_id"] == first
    desk.hub.clock.advance(watchdog.MAX_SECONDS["resuming"])
    keep_online(desk)
    assert run(desk) == 1
    attempt = mains(desk, task)[1][0]
    assert desk.rows("SELECT redeliver_event_id FROM hub.session WHERE id = %s", first) == [(None,)]
    with desk.hub.pool.connection() as connection:
        assert [p.event_id for p in prompts.routing(connection, [task])[attempt].pending] == [
            str(follow["header"]["id"])
        ]


def _run_ok(desk: Desk, task: str, session: str, at: datetime) -> None:
    """A monitor run on the session reported `ok` at `at` (what the device's report writes)."""
    device = desk.session(session)["device_id"]  # through the API: a `resuming` with a wake reason fits the contract
    desk.execute(
        "INSERT INTO hub.monitor_run (id, task_id, session_id, device_id, check_version, state, timeout_s, ordered_at,"
        " reported_at) VALUES (%s, %s, %s, %s, 1, 'ok', 60, %s, %s)",
        new_id(),
        task,
        session,
        device,
        at,
        at,
    )


def test_a_resuming_monitor_session_whose_runs_report_ok_is_not_stalled(desk: Desk) -> None:
    """ADR-1495 section 7 (monitor task #1635, 2026-12-17): a runner before the fix resumed a monitor's main session for
    a run without a wake reason and left it `resuming` while its runs kept reporting `ok`; the watchdog failed it
    `stalled` after 20 minutes. A run of the active monitor on that very session reported `ok` after the resume began
    and within the last `MAX_SECONDS['resuming']` shows that its VM runs: it is not ended. A real stall stays judged: a
    run from before the resume, no run in that window, or the monitor's mode off."""
    task, first = desk.started()
    device = placed_on(desk, first)
    desk.walk(first, "vm_assigning", "prompt_delivering", "working", "idle", "suspended", "resuming", device=device)
    assert desk.scene.writer.browser.put(f"/v1/tasks/{task}/modes/monitor", json={}).status_code == 200
    [(since,)] = desk.rows("SELECT max(received_at) FROM hub.session_transition WHERE session_id = %s", first)
    _run_ok(desk, task, first, since - timedelta(seconds=1))  # before the resume: proves nothing
    desk.hub.clock.advance(watchdog.MAX_SECONDS["resuming"] - 60)
    _run_ok(desk, task, first, desk.hub.clock())  # on the resuming session: its VM runs
    desk.hub.clock.advance(60)
    keep_online(desk)
    assert run(desk) == 0
    assert mains(desk, task)[0][1] == "resuming"
    with desk.hub.pool.connection() as connection:
        assert watchdog.monitor_runs(connection, UUID(task), UUID(first), since, desk.hub.clock())
    # its runs stop reporting `ok` for `MAX_SECONDS['resuming']`: judged as before, the real stall is ended
    desk.hub.clock.advance(watchdog.MAX_SECONDS["resuming"])
    keep_online(desk)
    assert run(desk) == 1
    assert mains(desk, task)[0][1:3] == ("failed", "stalled")


def _resuming_monitor(desk: Desk, reason: str | None) -> tuple[str, str, datetime]:
    """A monitor task whose main session was resumed with `reason`; `(task, session, since)`."""
    task, first = desk.started()
    device = placed_on(desk, first)
    desk.walk(first, "vm_assigning", "prompt_delivering", "working", "idle", "suspended", device=device)
    desk.transition(first, "resuming", reason, device=device)
    assert desk.scene.writer.browser.put(f"/v1/tasks/{task}/modes/monitor", json={}).status_code == 200
    [(since,)] = desk.rows("SELECT max(received_at) FROM hub.session_transition WHERE session_id = %s", first)
    return task, first, since


def _runs_until(desk: Desk, task: str, session: str, seconds: int) -> None:
    """Advance the hub's clock by `seconds`, a monitor run on the session reported `ok` every 5 minutes on the way."""
    for _ in range(seconds // 300):
        desk.hub.clock.advance(300)
        _run_ok(desk, task, session, desk.hub.clock())


def test_a_resume_of_a_fixed_runner_with_ok_runs_is_a_real_stall(desk: Desk) -> None:
    """Review 1 at 2025b4a: a run needs only the VM, not the agent. A fixed runner names its resume (`platform_wake`)
    and makes the session `idle` once its agent is ready, so a `resuming` that does not end is a real stall: it is
    ended after `MAX_SECONDS['resuming']` although its monitor's runs report `ok`, and the next attempt heals it."""
    task, first, _since = _resuming_monitor(desk, "platform_wake")
    _runs_until(desk, task, first, watchdog.MAX_SECONDS["resuming"])
    keep_online(desk)
    assert run(desk) == 1
    assert mains(desk, task)[0][1:3] == ("failed", "stalled")


def test_the_guard_of_an_older_runner_ends_after_3600_s(desk: Desk) -> None:
    """A resume without a reason (a runner before the fix) whose runs report `ok` survives `MAX_SECONDS['resuming']`,
    but the guard is bounded: `GUARD_FACTOR` x `MAX_SECONDS['resuming']` (3600 s) after the resume began the session
    is ended `stalled` although its runs still report `ok` - an agent that hangs is never kept alive without limit."""
    limit = watchdog.MAX_SECONDS["resuming"]
    task, first, since = _resuming_monitor(desk, None)
    _runs_until(desk, task, first, limit)
    keep_online(desk)
    assert run(desk) == 0
    _runs_until(desk, task, first, (watchdog.GUARD_FACTOR - 1) * limit - 300)
    keep_online(desk)
    assert run(desk) == 0
    assert mains(desk, task)[0][1] == "resuming"
    _runs_until(desk, task, first, 300)  # 3600 s after the resume began, the runs still `ok`
    assert desk.hub.clock() >= since + timedelta(seconds=watchdog.GUARD_FACTOR * limit)
    keep_online(desk)
    assert run(desk) == 1
    assert mains(desk, task)[0][1:3] == ("failed", "stalled")


def test_an_operation_moves_the_limit_of_a_resume_but_never_the_bound_of_the_guard(desk: Desk) -> None:
    """Review 2 of #4583: an operation of the session moved the moment its resume is judged from, and the guard of an
    older runner counted its 3600 s from that moment too, so every operation renewed it. The guard counts from the
    real beginning of the resume: once the limit after the last operation is over, the session is ended although its
    runs still report `ok`."""
    limit = watchdog.MAX_SECONDS["resuming"]
    task, first, since = _resuming_monitor(desk, None)
    _runs_until(desk, task, first, watchdog.GUARD_FACTOR * limit - 300)
    requests_an_operation(desk, first)  # 3300 s after the resume began
    _runs_until(desk, task, first, limit - 300)
    keep_online(desk)
    assert run(desk) == 0  # the guard is over, but the session worked 900 s ago
    assert mains(desk, task)[0][1] == "resuming"
    _runs_until(desk, task, first, 300)  # the limit after its last operation, the runs still `ok`
    assert desk.hub.clock() < since + timedelta(seconds=2 * watchdog.GUARD_FACTOR * limit - 300)
    keep_online(desk)
    assert run(desk) == 1
    assert mains(desk, task)[0][1:3] == ("failed", "stalled")


def test_a_resume_for_a_queued_prompt_with_ok_runs_is_a_real_stall(desk: Desk) -> None:
    """Review 2: a fixed runner resumes a suspended session without a reason for a prompt of the queue (a person's
    prompt), and that resume waits for the prompt's delivery. A session that holds an undelivered prompt is not guarded:
    resumed without a reason, its monitor's runs reporting `ok` every 5 minutes, it is ended `stalled` after
    `MAX_SECONDS['resuming']`, not only after 3600 s."""
    task, first, _follow = waiting_with_a_prompt(desk, "suspended")
    assert desk.scene.writer.browser.put(f"/v1/tasks/{task}/modes/monitor", json={}).status_code == 200
    desk.transition(first, "resuming", None, device=placed_on(desk, first))
    with desk.hub.pool.connection() as connection:
        assert watchdog.undelivered_since(connection, UUID(task), UUID(first)) is not None
    _runs_until(desk, task, first, watchdog.MAX_SECONDS["resuming"])
    keep_online(desk)
    assert run(desk) == 1
    assert mains(desk, task)[0][1:3] == ("failed", "stalled")


def test_a_resuming_session_with_runs_but_the_monitor_off_is_stalled(desk: Desk) -> None:
    """Without an active monitor a run proves nothing the watchdog may rely on: the session is ended as before."""
    task, first = desk.started()
    device = placed_on(desk, first)
    desk.walk(first, "vm_assigning", "prompt_delivering", "working", "idle", "suspended", "resuming", device=device)
    desk.hub.clock.advance(watchdog.MAX_SECONDS["resuming"] - 60)
    _run_ok(desk, task, first, desk.hub.clock())
    desk.hub.clock.advance(60)
    keep_online(desk)
    assert run(desk) == 1
    assert mains(desk, task)[0][1:3] == ("failed", "stalled")


def test_a_prompt_during_the_hanging_resume_replaces_the_broken_off_instruction(desk: Desk) -> None:
    """Review 1 pass 2: the person writes Y 60 s into the resume that hangs ("forget that, do Y"). The broken-off
    turn's instruction is replaced, as after the platform's cut (addendum of 2026-12-04): the attempt takes only Y."""
    task, first, _broken = resumed_again_while_working(desk)
    desk.hub.clock.advance(60)
    later = desk.prompt_event(desk.scene.writer, task)
    assert desk.prompt(desk.scene.writer, task, later).json()["session_id"] == first
    desk.hub.clock.advance(watchdog.MAX_SECONDS["resuming"])
    keep_online(desk)
    assert run(desk) == 1
    attempt = mains(desk, task)[1][0]
    with desk.hub.pool.connection() as connection:
        assert [p.event_id for p in prompts.routing(connection, [task])[attempt].pending] == [
            str(later["header"]["id"])
        ]
    assert desk.rows("SELECT redeliver_event_id FROM hub.session WHERE id = %s", first) == [(None,)]


def test_a_turn_left_without_idle_is_broken_off(desk: Desk) -> None:
    """`cut_by_platform`: the transition right after the newest `working` is `resuming` or `suspended`, or `idle` with
    a cut reason; a turn that runs, or that ended (`idle` without a cut reason), is not broken off."""
    _task, first = desk.started()
    with desk.hub.pool.connection() as connection:
        assert recovery.cut_by_platform(connection, UUID(first)) is None  # never worked
    desk.walk(first, "vm_assigning", "prompt_delivering", "working")
    with desk.hub.pool.connection() as connection:
        assert recovery.cut_by_platform(connection, UUID(first)) is None  # it runs
    for left in ("resuming", "suspended"):
        desk.transition(first, left)
        with desk.hub.pool.connection() as connection:
            assert recovery.cut_by_platform(connection, UUID(first)) is not None
        desk.walk(first, "working")
    desk.transition(first, "idle", "device_restart")
    with desk.hub.pool.connection() as connection:
        assert recovery.cut_by_platform(connection, UUID(first)) is not None
    desk.walk(first, "working", "idle", "suspended", "resuming")
    with desk.hub.pool.connection() as connection:
        assert recovery.cut_by_platform(connection, UUID(first)) is None


def test_a_stop_that_does_not_end_is_ended(desk: Desk, published: MemoryPublisher) -> None:
    task, first = desk.started()
    desk.walk(first, "vm_assigning", "prompt_delivering", "working", "stopping")
    desk.hub.clock.advance(watchdog.MAX_SECONDS["stopping"])
    keep_online(desk)
    published.clear()
    assert run(desk) == 1
    assert mains(desk, task) == [(first, "stopped", "stalled", None)]
    assert desk.task(task)["state"] == "idle"
    assert reconciled(published) == [desk.session(first)["device_id"]]


def test_what_is_not_watched(desk: Desk) -> None:
    """A working session, a session waiting for a device (not placed), an interrupted session and a session whose
    device is offline: the watchdog leaves them alone."""
    working_task, working = desk.started()
    desk.walk(working, "vm_assigning", "prompt_delivering", "working")
    _interrupted_task, interrupted = desk.started()
    desk.execute("UPDATE hub.session SET interrupted_at = created_at WHERE id = %s", interrupted)
    _waiting_task, waiting = desk.started()
    desk.execute("UPDATE hub.session SET device_id = NULL WHERE id = %s", waiting)
    desk.hub.clock.advance(max(watchdog.MAX_SECONDS.values()) + 1)
    keep_online(desk)
    assert run(desk) == 0
    desk.offline(desk.scene.device)
    desk.offline(desk.scene.other_device)
    _gone_task, gone = desk.started()
    desk.hub.clock.advance(max(watchdog.MAX_SECONDS.values()) + 1)
    assert run(desk) == 0
    assert desk.task(working_task)["state"] == "working"
    assert all(desk.session(item)["state"] != "failed" for item in (interrupted, waiting, gone))


def test_a_session_another_writer_holds_or_that_moved_on_is_left(desk: Desk) -> None:
    task, first = desk.started()
    ids = (UUID(task), UUID(first))
    desk.transition(first, "vm_assigning")
    desk.hub.clock.advance(watchdog.MAX_SECONDS["vm_assigning"])
    keep_online(desk)
    effects = Effects()
    with desk.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.session WHERE id = %s FOR UPDATE", (first,))
        with desk.hub.pool.connection() as connection, connection.transaction():
            assert not watchdog.handle(connection, *ids, desk.hub.clock(), effects)
    with desk.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.task WHERE id = %s FOR UPDATE", (task,))
        with desk.hub.pool.connection() as connection, connection.transaction():
            assert not watchdog.handle(connection, *ids, desk.hub.clock(), effects)
    desk.transition(first, "prompt_delivering")  # it moved on: the age is new
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert not watchdog.handle(connection, *ids, desk.hub.clock(), effects)
    assert desk.session(first)["state"] == "prompt_delivering"


def test_a_stalled_child_of_an_older_runner_is_ended_without_an_attempt(desk: Desk) -> None:
    """The parent's runner has not announced `subagent.retry`, so it follows no attempt: the child ends for good, after
    600 s and no longer after 1200 s. With the feature it gets one (`test_replaced_start.py`)."""
    task, first = desk.started()
    desk.walk(first, "vm_assigning", "prompt_delivering", "working")
    child = "01900000-0000-7000-8000-00000000c41e"
    desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " agent_kind, created_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, id, 1, 'requested',"
        " agent_kind, created_at FROM hub.session WHERE id = %s",
        child,
        first,
    )
    assert watchdog.MAX_SECONDS["requested"] == 600
    desk.hub.clock.advance(watchdog.MAX_SECONDS["requested"])
    keep_online(desk)
    assert run(desk) == 1
    assert desk.rows("SELECT state, state_reason FROM hub.session WHERE id = %s", child) == [("failed", "stalled")]
    assert len(mains(desk, task)) == 1
    assert desk.task(task)["state"] == "working"


def test_overdue() -> None:
    now = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)
    limit = timedelta(seconds=watchdog.MAX_SECONDS["prompt_delivering"])
    assert watchdog.overdue("prompt_delivering", now - limit, now)
    assert not watchdog.overdue("prompt_delivering", now - limit + timedelta(seconds=1), now)
    assert not watchdog.overdue("working", now - timedelta(days=1), now)  # no transitional state
