"""U-HUB-sessions (HOT-51 point 1, ADR-371): a main session that fails for a reason the platform is responsible for is
started again by the hub - with the instruction it had not finished, after a wait that grows, with a visible note -
and only after `recovery.MAX_ATTEMPTS` attempts in a row does the task count as stuck.

The cases of 2026-12-01: six tasks failed `agent_start_failed` while the runner was disturbed (the instruction never
reached the agent), one `model_access_unavailable` with a model sign-in the platform could not use, and sessions that
failed `guest_unreachable` while they worked. Each was restarted by a person; now the hub does it."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.scheduler import jobs
from agent_hub.scheduler.reschedule import reschedule
from agent_hub.sessions import first_start, prompts, recovery, rows, start_figures
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.failover.test_sweep import context_object
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.scheduler.access_cases import (
    FIRST,
    PROGRAMS,
    RELEASES,
    SECOND,
    WALKS,
    Case,
    further,
    lacking,
    started,
    stored,
    walked,
)
from tests.platform.hub.tasks.support import Desk, audit_rows, frames, hints

FIELDS = "id, state, state_reason, device_id, recovery_of, recovery_cause, recovery_attempt, failover_of, not_before"


def mains(desk: Desk, task: str) -> list[dict[str, Any]]:
    """The task's main sessions, oldest first, with the first transition's reason."""
    names = [name.strip() for name in FIELDS.split(",")] + ["first_reason"]
    rows = desk.rows(
        f"SELECT {FIELDS}, (SELECT t.reason FROM hub.session_transition t WHERE t.session_id = s.id AND t.seq = 1)"
        " FROM hub.session s WHERE s.task_id = %s AND s.depth = 0 ORDER BY s.created_at, s.id",
        task,
    )
    ids = {"id", "device_id", "recovery_of", "failover_of"}
    return [
        {
            name: str(value) if value is not None and name in ids else value
            for name, value in zip(names, row, strict=True)
        }
        for row in rows
    ]


def pending(desk: Desk, task: str, session: str) -> list[str]:
    with desk.hub.pool.connection() as connection:
        return [prompt.event_id for prompt in prompts.routing(connection, [task])[session].pending]


def prompt_ids(desk: Desk, task: str) -> list[str]:
    return [
        str(row[0])
        for row in desk.rows("SELECT id FROM hub.event WHERE task_id = %s AND kind = 'prompt' ORDER BY scope_seq", task)
    ]


def place(desk: Desk) -> int:
    """One run of the scheduler's job over the workgroup."""
    return reschedule(desk.hub.app.state.hub, [UUID(desk.wg)])


def task_state(desk: Desk, task: str) -> tuple[str, str | None]:
    found = desk.task(task)
    return found["state"], found["state_reason"]


def test_a_new_main_session_drops_the_former_context_share_at_once(world: World, published: MemoryPublisher) -> None:
    """The frame that creates the next main session carries the task's `task_usage` (the hub's `usage_totals`): the
    context share is the newest main session's, unknown until its first usage item, so the chat's usage strip does
    not keep the former main session's share. The counters stay; a later placement frame carries no totals."""
    desk = Desk(org_device_scene(world))
    device = desk.scene.device
    desk.online(device)
    task, first = desk.started()
    counted = desk.hub.clock()
    desk.execute(
        "INSERT INTO hub.usage_counter (session_id, requests, input_tokens, output_tokens, cache_read_tokens,"
        " cache_write_tokens, thinking_tokens, cost_micro_usd, cost_basis, context_used_tokens,"
        " context_window_tokens, last_provider, updated_at) VALUES (%s, 1, 100, 20, 3, 2, 0, 500, 'provider', 4000,"
        " 16000, NULL, %s)",
        first,
        counted,
    )
    assert desk.scene.reader.browser.get(f"/v1/tasks/{task}").json()["usage"]["context_share"] == 0.25
    desk.walk(first, "vm_assigning", "vm_ready", "sandbox_ready", "agent_starting")
    published.clear()
    desk.transition(first, "failed", "agent_start_failed")
    _lost, attempt = mains(desk, task)
    # the first frame of the new session is the one that creates it
    created = next(item for item in frames(published, "session") if item["session"]["session_id"] == attempt["id"])
    assert created["task_usage"] == {
        "input_tokens": 100,
        "output_tokens": 20,
        "cache_tokens": 5,
        "value_micro_usd": 500,
        "value_bases": ["provider"],
        "context_share": None,
        "updated_at": format_time(counted),
    }
    assert created["task_usage"] == desk.scene.reader.browser.get(f"/v1/tasks/{task}").json()["usage"]
    # the placement of the waiting session later is a state change: no totals
    published.clear()
    desk.hub.clock.advance(recovery.BACKOFF_SECONDS[0] + 1)
    desk.online(device)
    assert place(desk) == 1
    placed = [item for item in frames(published, "session") if item["session"]["session_id"] == attempt["id"]]
    assert placed
    assert all("task_usage" not in item for item in placed)


def test_a_start_the_runner_could_not_make_is_made_again(
    world: World, fleet: Fleet, published: MemoryPublisher
) -> None:
    """`agent_start_failed` during the runner's outage: the instruction never reached the agent. The hub creates the
    next attempt at once, with the instruction, and holds it back `BACKOFF_SECONDS[0]`; then the scheduler places it
    and the device gets it with the prompt pending. The task never shows `failed` meanwhile."""
    desk = Desk(org_device_scene(world))
    device = desk.scene.device
    desk.online(device)
    task, first = desk.started()
    desk.walk(first, "vm_assigning", "vm_ready", "sandbox_ready", "agent_starting")
    published.clear()
    desk.transition(first, "failed", "agent_start_failed")
    lost, attempt = mains(desk, task)
    assert (lost["state"], lost["state_reason"]) == ("failed", "agent_start_failed")
    assert attempt["state"] == "requested"
    assert attempt["device_id"] is None
    assert attempt["first_reason"] == "platform_recovery"
    assert (attempt["recovery_of"], attempt["recovery_cause"], attempt["recovery_attempt"]) == (
        first,
        "agent_start_failed",
        1,
    )
    assert attempt["failover_of"] is None  # nothing was delivered: nothing to deliver again
    assert attempt["not_before"] - desk.hub.clock() == timedelta(seconds=recovery.BACKOFF_SECONDS[0], microseconds=1)
    assert task_state(desk, task) == ("scheduling", "recovering")
    assert desk.rows("SELECT category, reason FROM hub.task_attention WHERE task_id = %s", task) == [
        ("pending", "starting")
    ]
    assert desk.rows("SELECT state FROM hub.task_transition WHERE task_id = %s ORDER BY seq", task)[-1] == (
        "scheduling",
    )
    assert pending(desk, task, attempt["id"]) == prompt_ids(desk, task)
    assert hints(published, kind="session.start") == []
    # the visible note: the session row names it, the audit says why and which attempt
    row = desk.session(attempt["id"])
    assert (row["recovery_of"], row["recovery_cause"], row["recovery_attempt"]) == (first, "agent_start_failed", 1)
    shown = [item for item in frames(published, "session") if item["session"]["session_id"] == attempt["id"]]
    assert shown[-1]["session"]["recovery_attempt"] == 1
    [audit] = audit_rows(desk, "session.recovered")
    assert (audit[0], audit[2]) == ("hub", attempt["id"])
    assert audit[3] == {
        "from_session": first,
        "cause": "agent_start_failed",
        "attempt": 1,
        "attempts": recovery.MAX_ATTEMPTS,
        "not_before": format_time(attempt["not_before"]),
    }
    # before its time the scheduler leaves it waiting, then places it
    assert place(desk) == 0
    desk.hub.clock.advance(recovery.BACKOFF_SECONDS[0] + 1)
    desk.online(device)
    assert place(desk) == 1
    assert desk.session(attempt["id"])["device_id"] == device.id
    assert task_state(desk, task) == ("starting", None)
    listed = fleet.client(device).get("/v1/device/state").json()
    assert [item["session_id"] for item in listed["sessions"]] == [attempt["id"]]
    assert [item["event_id"] for item in listed["pending_prompts"]] == prompt_ids(desk, task)


def _attempt(world: World, monkeypatch: pytest.MonkeyPatch) -> tuple[Desk, str, list[tuple[str, float]]]:
    """A desk whose main session failed just now, its next attempt, which waits for its time, and the passes the sweep
    asks for from now on."""
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device)
    task, first = desk.started()
    desk.walk(first, "vm_assigning", "vm_ready", "sandbox_ready", "agent_starting")
    desk.transition(first, "failed", "agent_start_failed")
    asked: list[tuple[str, float]] = []
    monkeypatch.setattr(jobs, "next_pass", lambda name, seconds: asked.append((name, seconds)))
    monkeypatch.setattr(start_figures, "STATE", start_figures.State())
    return desk, mains(desk, task)[-1]["id"], asked


def test_the_sweep_places_an_attempt_when_its_time_comes(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """#5159: a sweep asks for its next pass at the time of the attempt, so the attempt does not wait for the end of the
    job's interval after it, and it never counts as a start that waits for a decision."""
    desk, attempt, asked = _attempt(world, monkeypatch)
    hub, clock = desk.hub.app.state.hub, desk.hub.clock
    assert jobs.sweep(hub) == 0
    wait = recovery.BACKOFF_SECONDS[0] + 1e-6
    [(name, seconds)] = asked
    assert name == jobs.SWEEP_JOB
    assert seconds == pytest.approx(wait)
    [job] = [found for found in jobs.JOBS if found.name == jobs.SWEEP_JOB]
    assert (job.wakeable, job.spacing_seconds) == (True, jobs.SWEEP_SPACING_SECONDS)
    first_start.run(hub)
    clock.advance(wait)
    desk.online(desk.scene.device)
    assert jobs.sweep(hub) == 1
    assert desk.session(attempt)["device_id"] == desk.scene.device.id
    first_start.run(hub)
    assert start_figures.STATE.worst(clock()) == {start_figures.ORDER: 0.0, start_figures.PLACEMENT: 0.0}
    assert len(asked) == 1  # nothing waits for a time any more


@pytest.mark.parametrize("measured", [True, False], ids=["a hub that ran", "a hub that started late"])
def test_an_attempt_nobody_places_counts_from_its_time_on(
    world: World, monkeypatch: pytest.MonkeyPatch, measured: bool
) -> None:
    """#5159: the scheduler stands still, so the attempt whose time came is a start without a decision: from that time
    on, but never from before this process measured for the first time, so a deployment raises no alarm. Who decides it
    at last names the whole wait."""
    desk, attempt, _asked = _attempt(world, monkeypatch)
    hub, clock = desk.hub.app.state.hub, desk.hub.clock
    placement = start_figures.PLACEMENT

    def waited() -> float:
        first_start.run(hub)
        return start_figures.STATE.worst(clock())[placement]

    if measured:
        assert waited() == 0.0
    clock.advance(recovery.BACKOFF_SECONDS[0] + 20)
    assert waited() == pytest.approx(20.0 if measured else 0.0, abs=0.001)
    clock.advance(7)
    assert waited() == pytest.approx(27.0 if measured else 7.0, abs=0.001)
    clock.advance(4)
    desk.online(desk.scene.device)
    assert jobs.sweep(hub) == 1
    assert desk.session(attempt)["device_id"] == desk.scene.device.id
    assert waited() == pytest.approx(31.0 if measured else 11.0, abs=0.001)


def test_a_working_session_whose_vm_went_away_repeats_its_instruction(desk: Desk) -> None:
    """`guest_unreachable` while the turn runs: the interrupted instruction goes to the attempt again, first (stored as
    `redeliver_event_id` of the failed session, the attempt continues it as `failover_of` so the runner hands the
    accepted prompt over once more)."""
    task, first = desk.started()
    desk.walk(first, "vm_assigning", "prompt_delivering", "working")
    desk.hub.clock.advance(1)
    follow = desk.prompt_event(desk.scene.writer, task)
    desk.prompt(desk.scene.writer, task, follow)
    checkpoint = context_object(desk, task, first)
    desk.transition(first, "failed", "guest_unreachable")
    _lost, attempt = mains(desk, task)
    ids = prompt_ids(desk, task)
    assert pending(desk, task, attempt["id"]) == ids
    assert attempt["failover_of"] == first
    assert desk.rows("SELECT redeliver_event_id::text FROM hub.session WHERE id = %s", first) == [(ids[0],)]
    # the newest checkpoint is pinned: a late upload of the failed session never changes what the attempt restores
    assert desk.rows("SELECT restore_object::text FROM hub.session WHERE id = %s", attempt["id"]) == [(checkpoint,)]
    assert desk.session(attempt["id"])["triggered_by"] == desk.scene.writer.id


@pytest.mark.parametrize(
    ("cut", "then", "cause"),
    [
        ("device_restart", ("resuming",), "sandbox_failed"),  # 2026-12-04: the resume on the stopped VM failed
        ("device_restart", (), "agent_exited"),  # the guest reported the agent the stop ended
        ("vm_lost", ("resuming",), "guest_unreachable"),
    ],
)
def test_a_turn_the_platform_cut_off_is_repeated_when_the_session_fails_later(
    desk: Desk, cut: str, then: tuple[str, ...], cause: str
) -> None:
    """The runner found the VM of a working session stopped (or gone) and paused the session (`working` -> `idle` ->
    `suspended` with the reason `cut`); it failed only afterwards, not `working` any more. Its instruction was never
    answered: the attempt delivers it again, as for a session that failed while it worked."""
    task, first = desk.started()
    desk.walk(first, "vm_assigning", "prompt_delivering", "working")
    desk.transition(first, "idle", cut)
    desk.transition(first, "suspended", cut)
    desk.walk(first, *then)
    with desk.hub.pool.connection() as connection:
        assert recovery.cut_by_platform(connection, UUID(first)) is not None
    desk.transition(first, "failed", cause)
    _lost, attempt = mains(desk, task)
    assert (attempt["recovery_of"], attempt["recovery_cause"], attempt["failover_of"]) == (first, cause, first)
    ids = prompt_ids(desk, task)
    assert pending(desk, task, attempt["id"]) == ids
    assert desk.rows("SELECT redeliver_event_id::text FROM hub.session WHERE id = %s", first) == [(ids[0],)]


def test_a_turn_that_runs_again_after_the_cut_is_not_cut(desk: Desk) -> None:
    """After a cut the session was resumed and works on a newer turn: the newest `working` has no transition after it
    yet, so the turn that runs is not the cut one."""
    _task, first = desk.started()
    desk.walk(first, "vm_assigning", "prompt_delivering", "working")
    desk.transition(first, "idle", "device_restart")
    desk.transition(first, "suspended", "device_restart")
    with desk.hub.pool.connection() as connection:
        assert recovery.cut_by_platform(connection, UUID(first)) is not None
    desk.walk(first, "resuming", "working")
    with desk.hub.pool.connection() as connection:
        assert recovery.cut_by_platform(connection, UUID(first)) is None


def test_a_prompt_after_the_cut_replaces_the_cut_instruction(desk: Desk) -> None:
    """The person wrote again after the platform cut the turn off; the resume for that prompt failed. A successful
    resume would have handed over only the new prompt, so the attempt takes only that one - the cut instruction is not
    repeated (it may have been replaced, "forget that, do Y")."""
    task, first = desk.started()
    desk.walk(first, "vm_assigning", "prompt_delivering", "working")
    desk.transition(first, "idle", "device_restart")
    desk.transition(first, "suspended", "device_restart")
    desk.hub.clock.advance(1)
    follow = desk.prompt_event(desk.scene.writer, task)
    assert desk.prompt(desk.scene.writer, task, follow).json()["session_id"] == first
    desk.transition(first, "resuming")
    desk.transition(first, "failed", "sandbox_failed")
    _lost, attempt = mains(desk, task)
    assert (attempt["recovery_of"], attempt["failover_of"]) == (first, None)
    assert pending(desk, task, attempt["id"]) == prompt_ids(desk, task)[1:]
    assert desk.rows("SELECT redeliver_event_id FROM hub.session WHERE id = %s", first) == [(None,)]


@pytest.mark.parametrize("case", ["ended", "resumed", "interrupted"])
def test_a_turn_that_ended_is_not_repeated_after_a_pause_of_the_platform(desk: Desk, case: str) -> None:
    """Not repeated: the turn had ended before the pause (`idle` without a reason), the session worked again after its
    resume and that turn ended, or a user interrupted the cut turn (only the platform's cut counts, the user's
    interrupt wins). Nothing waits: no attempt."""
    task, first = desk.started()
    desk.walk(first, "vm_assigning", "prompt_delivering", "working")
    if case == "ended":
        desk.transition(first, "idle")
        desk.transition(first, "suspended", "device_restart")
    elif case == "resumed":
        desk.transition(first, "idle", "device_restart")
        desk.walk(first, "suspended", "resuming", "working", "idle", "suspended")
    else:
        desk.hub.clock.advance(1)
        response = desk.scene.writer.browser.post(f"/v1/sessions/{first}/control", json={"action": "interrupt"})
        assert response.status_code == 200, response.text
        desk.transition(first, "idle", "device_restart")
        desk.transition(first, "suspended", "device_restart")
    with desk.hub.pool.connection() as connection:
        assert (recovery.cut_by_platform(connection, UUID(first)) is not None) is (case == "interrupted")
    before = len(mains(desk, task))
    desk.transition(first, "failed", "agent_exited")
    assert len(mains(desk, task)) == before
    assert audit_rows(desk, "session.recovered") == []


def online(desk: Desk) -> None:
    """Both devices report again (their heartbeats after a jump of the clock)."""
    desk.online(desk.scene.device)
    desk.online(desk.scene.other_device)


def placed(desk: Desk, session: str) -> Actor:
    """The device the scheduler placed the session on."""
    device = desk.session(session)["device_id"]
    return desk.scene.device if device == desk.scene.device.id else desk.scene.other_device


def fail_again(desk: Desk, session: str, reason: str = "agent_start_failed") -> None:
    """The attempt is placed after its wait and fails again the same way."""
    desk.hub.clock.advance(max(recovery.BACKOFF_SECONDS) + 1)
    online(desk)
    assert place(desk) == 1
    device = placed(desk, session)
    desk.walk(session, "vm_assigning", device=device)
    desk.transition(session, "failed", reason, device=device)


def test_after_the_limit_the_task_is_stuck(desk: Desk) -> None:
    """Attempts 1 to `MAX_ATTEMPTS` with growing waits; when the last one fails too, the hub gives up: audit
    `session.recovery_exhausted`, the task `failed` with the reason (attention `blocked`) - now a person must act."""
    task, first = desk.started()
    desk.transition(first, "failed", "vm_start_failed")
    for number in range(1, recovery.MAX_ATTEMPTS + 1):
        attempt = mains(desk, task)[-1]
        assert attempt["recovery_attempt"] == number
        assert attempt["not_before"] - attempt_created(desk, attempt["id"]) == timedelta(
            seconds=recovery.BACKOFF_SECONDS[number - 1]
        )
        fail_again(desk, attempt["id"])
    found = mains(desk, task)
    assert len(found) == recovery.MAX_ATTEMPTS + 1
    assert task_state(desk, task) == ("failed", "agent_start_failed")
    assert desk.rows("SELECT category FROM hub.task_attention WHERE task_id = %s", task) == [("blocked",)]
    [given_up] = audit_rows(desk, "session.recovery_exhausted")
    assert (given_up[0], given_up[2]) == ("hub", found[-1]["id"])
    assert given_up[3] == {"cause": "agent_start_failed", "attempts": recovery.MAX_ATTEMPTS}
    # a person writes: a new main session, and the row of automatic attempts starts again
    desk.hub.clock.advance(1)
    desk.online(desk.scene.device)
    desk.online(desk.scene.other_device)
    session = desk.prompt(desk.scene.writer, task).json()["session_id"]
    desk.transition(session, "failed", "agent_start_failed", device=placed(desk, session))
    assert mains(desk, task)[-1]["recovery_attempt"] == 1


def test_a_finished_turn_renews_the_attempts(desk: Desk) -> None:
    """An attempt that got on with the work - it finished a turn - ends the row: when it fails later, the next attempt
    is number 1 again, so a long task that meets a fault now and then never needs a person. A platform's cut is no
    finished turn; one that fails again before finishing a turn keeps counting."""
    task, first = desk.started()
    desk.transition(first, "failed", "vm_start_failed")
    attempt = mains(desk, task)[-1]
    assert attempt["recovery_attempt"] == 1
    # attempt 1 works, the platform cuts its turn off, the turn runs again after the resume and the session fails: a
    # cut is no finished turn, the row goes on
    desk.hub.clock.advance(recovery.BACKOFF_SECONDS[0] + 1)
    online(desk)
    assert place(desk) == 1
    device = placed(desk, attempt["id"])
    desk.walk(attempt["id"], "vm_assigning", "prompt_delivering", "working", device=device)
    desk.transition(attempt["id"], "idle", "device_restart", device=device)
    desk.transition(attempt["id"], "suspended", "device_restart", device=device)
    desk.walk(attempt["id"], "resuming", "working", device=device)
    desk.transition(attempt["id"], "failed", "guest_unreachable", device=device)
    second = mains(desk, task)[-1]
    assert (second["recovery_of"], second["recovery_attempt"]) == (attempt["id"], 2)
    # attempt 2 finishes its turn and fails in the next one: the row starts again
    desk.hub.clock.advance(max(recovery.BACKOFF_SECONDS) + 1)
    online(desk)
    assert place(desk) == 1
    device = placed(desk, second["id"])
    desk.walk(second["id"], "vm_assigning", "prompt_delivering", "working", "idle", device=device)
    desk.hub.clock.advance(1)
    desk.prompt(desk.scene.writer, task)
    desk.walk(second["id"], "working", device=device)
    with desk.hub.pool.connection() as connection:
        assert recovery.attempt_number(connection, UUID(task)) == 1
    desk.transition(second["id"], "failed", "guest_unreachable", device=device)
    again = mains(desk, task)[-1]
    assert (again["recovery_of"], again["recovery_attempt"]) == (second["id"], 1)
    fail_again(desk, again["id"])  # no turn finished: the row goes on
    assert mains(desk, task)[-1]["recovery_attempt"] == 2


def test_a_turn_that_ended_only_to_fail_renews_nothing(desk: Desk) -> None:
    """A turn that ended and was followed by no next turn is no progress (the failed turn of a conversation that no
    longer fits ends `idle` too): the row goes on, so a fault that comes back at once still makes the task stuck."""
    task, first = desk.started()
    desk.transition(first, "failed", "vm_start_failed")
    attempt = mains(desk, task)[-1]
    desk.hub.clock.advance(recovery.BACKOFF_SECONDS[0] + 1)
    online(desk)
    assert place(desk) == 1
    device = placed(desk, attempt["id"])
    desk.walk(attempt["id"], "vm_assigning", "prompt_delivering", "working", "idle", device=device)
    desk.hub.clock.advance(1)
    desk.prompt(desk.scene.writer, task)  # waits for the session, never delivered
    desk.transition(attempt["id"], "failed", "agent_exited", device=device)
    assert mains(desk, task)[-1]["recovery_attempt"] == 2


def attempt_created(desk: Desk, session: str) -> Any:
    return desk.rows("SELECT created_at FROM hub.session WHERE id = %s", session)[0][0]


def test_the_hubs_other_attempts_neither_count_nor_break_the_row(desk: Desk) -> None:
    """An attempt the device refused for lack of capacity gets the capacity attempt (KOR-14); when that one fails for
    a reason of the platform, the row goes on with the next number."""
    task, first = desk.started()
    desk.transition(first, "failed", "agent_start_failed")
    attempt = mains(desk, task)[-1]
    desk.hub.clock.advance(recovery.BACKOFF_SECONDS[0] + 1)
    online(desk)
    assert place(desk) == 1
    device = placed(desk, attempt["id"])
    desk.walk(attempt["id"], "vm_assigning", device=device)
    desk.transition(attempt["id"], "failed", "capacity_exhausted", device=device)
    capacity = mains(desk, task)[-1]
    assert capacity["first_reason"] == "capacity_exhausted"
    assert pending(desk, task, capacity["id"]) == prompt_ids(desk, task)
    desk.hub.clock.advance(1)
    desk.online(desk.scene.device)
    desk.online(desk.scene.other_device)
    place(desk)
    device = placed(desk, capacity["id"])
    desk.walk(capacity["id"], "vm_assigning", device=device)
    desk.transition(capacity["id"], "failed", "sandbox_failed", device=device)
    assert mains(desk, task)[-1]["recovery_attempt"] == 2
    with desk.hub.pool.connection() as connection:
        assert recovery.attempt_number(connection, UUID(new_id())) == 1  # a task without sessions


def test_the_conflict_watchs_start_takes_over_and_neither_counts_nor_breaks_the_row(desk: Desk) -> None:
    """ADR-608 (review 1 round 10): the session the conflict watch starts (`platform_branch`) takes over the prompts
    its predecessor did not deliver, like HOT-51's attempt, and HOT-51's count of attempts goes on across it - the
    watch and HOT-51 never restart a task in turn without end."""
    from agent_hub.contexts import watch  # noqa: PLC0415
    from agent_hub.sessions.effects import Effects  # noqa: PLC0415
    from agent_hub.sessions.taskstate import lock_task  # noqa: PLC0415

    task, first = desk.started()
    desk.transition(first, "failed", "agent_start_failed")
    assert mains(desk, task)[-1]["recovery_attempt"] == 1
    with desk.hub.pool.connection() as connection, connection.transaction():
        row = lock_task(connection, UUID(task))
        assert row is not None
        assert watch._start(connection, row, now=desk.hub.clock(), online_seconds=60, effects=Effects()) == "started"
    started = mains(desk, task)[-1]
    assert started["first_reason"] == "platform_branch"
    assert pending(desk, task, started["id"]) == prompt_ids(desk, task)
    desk.hub.clock.advance(recovery.BACKOFF_SECONDS[0] + 1)
    online(desk)
    place(desk)
    device = placed(desk, started["id"])
    desk.walk(started["id"], "vm_assigning", device=device)
    desk.transition(started["id"], "failed", "sandbox_failed", device=device)
    assert mains(desk, task)[-1]["recovery_attempt"] == 2


def test_a_person_who_writes_ends_the_wait(desk: Desk) -> None:
    task, first = desk.started()
    desk.transition(first, "failed", "delivery_failed")
    attempt = mains(desk, task)[-1]
    desk.hub.clock.advance(1)
    follow = desk.prompt_event(desk.scene.writer, task)
    assert desk.prompt(desk.scene.writer, task, follow).json()["session_id"] == attempt["id"]
    assert mains(desk, task)[-1]["not_before"] is None
    # the scheduler's worker placed it right after the answer (#4724): the job's next run finds nothing to place
    assert mains(desk, task)[-1]["device_id"] is not None
    assert place(desk) == 0
    assert pending(desk, task, attempt["id"]) == prompt_ids(desk, task)


@pytest.mark.parametrize("case", PROGRAMS.values(), ids=PROGRAMS)
def test_a_model_sign_in_the_platform_could_not_use(desk: Desk, case: Case) -> None:
    """A session of either agent program found no access although the owner holds a model credential: the
    platform could not use it (a lost or unreadable sign-in) - started again. Without any credential the owner
    must connect one first (ADR-079), and the other program's credential serves the task no better."""
    other_kind = (SECOND if case is FIRST else FIRST).kind
    owner = str(desk.scene.writer.id)
    desk.offline(desk.scene.other_device)  # one device: the sessions of both tasks report from it (ADR-1452)
    # both start before the owner holds a login: the hub's choice of the program (ADR-1027) would wait for one
    task, first = started(desk, case)
    other, second = started(desk, case)
    stored(desk, owner, other_kind, desk.hub.clock() - timedelta(hours=1))
    lacking(desk, case, first)
    desk.transition(first, "failed", case.reason)
    assert len(mains(desk, task)) == 1
    assert task_state(desk, task) == ("failed", case.reason)
    stored(desk, owner, case.kind, desk.hub.clock() - timedelta(hours=1))
    lacking(desk, case, second)
    desk.transition(second, "failed", case.reason)
    assert mains(desk, other)[-1]["recovery_cause"] == case.reason


@pytest.mark.parametrize("release", RELEASES.values(), ids=RELEASES)
@pytest.mark.parametrize("case", WALKS.values(), ids=WALKS)
def test_a_further_subscription_counts_only_when_it_serves_the_task(
    desk: Desk, case: Case, release: str | None
) -> None:
    """An owner without an own access holds a further subscription: the platform tries again only when the task's
    sessions may run on it (`walked`); else the task waits for a login and gets no useless attempt."""
    further(desk, case, str(desk.scene.writer.id), desk.hub.clock() - timedelta(hours=1), release)
    task, first = started(desk, case)
    lacking(desk, case, first)
    desk.transition(first, "failed", case.reason)
    causes = [row["recovery_cause"] for row in mains(desk, task)]
    if walked(release):
        assert causes == [None, case.reason]
    else:
        assert causes == [None]
        assert task_state(desk, task) == ("failed", case.reason)


@pytest.mark.parametrize("case", ["stopped_by_user", "stopping", "closed", "child", "older", "interrupted", "nothing"])
def test_what_is_not_started_again(desk: Desk, case: str) -> None:
    """A user's stop, a session that was ending, a closed task, a child session, a main session a follow-up replaced,
    a turn a user interrupted with nothing waiting, and an idle session with nothing waiting."""
    task, first = desk.started()
    session = first
    if case == "stopping":
        desk.walk(first, "vm_assigning", "prompt_delivering", "working", "stopping")
    elif case == "stopped_by_user":
        desk.walk(first, "vm_assigning", "prompt_delivering", "working")
        response = desk.scene.writer.browser.post(f"/v1/sessions/{first}/control", json={"action": "stop"})
        assert response.status_code == 200, response.text
    elif case == "closed":
        desk.walk(first, "vm_assigning", "prompt_delivering", "working")
        assert desk.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={}).status_code == 200
    elif case == "child":
        desk.walk(first, "vm_assigning", "prompt_delivering", "working")
        session = new_id()
        desk.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth,"
            " state, agent_kind, created_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, id, 1,"
            " 'vm_assigning', agent_kind, created_at FROM hub.session WHERE id = %s",
            session,
            first,
        )
    elif case == "older":
        # the device began to end the session, a follow-up started the next main session meanwhile
        desk.walk(first, "vm_assigning", "prompt_delivering", "working", "stopping")
        desk.hub.clock.advance(1)
        assert desk.prompt(desk.scene.writer, task).json()["session_id"] != first
    elif case == "interrupted":
        desk.walk(first, "vm_assigning", "prompt_delivering", "working")
        desk.hub.clock.advance(1)
        response = desk.scene.writer.browser.post(f"/v1/sessions/{first}/control", json={"action": "interrupt"})
        assert response.status_code == 200, response.text
    else:
        desk.walk(first, "vm_assigning", "prompt_delivering", "working", "idle")
    before = len(mains(desk, task))
    desk.transition(session, "failed", "agent_exited")
    assert len(mains(desk, task)) == before
    assert audit_rows(desk, "session.recovered") == []


def not_before_shown(desk: Desk, session: str) -> Any:
    """`recovery_not_before` of the session's row as the hub serves it."""
    with desk.hub.pool.connection() as connection:
        return rows.session_frame(connection, session)["session"]["recovery_not_before"]


@pytest.mark.parametrize("case", ["stopped", "closed"])
def test_an_attempt_that_ended_while_it_waited_names_no_time(desk: Desk, case: str) -> None:
    """Review 2 of #916: a person stops the waiting attempt, or closes its task, before its time. The attempt ends
    unplaced and keeps `not_before`, but nothing will place it: its row names no time, so the task page never says
    the platform continues by itself (contracts/api/objects.json: null for every other session)."""
    task, first = desk.started()
    desk.transition(first, "failed", "vm_start_failed")
    attempt = mains(desk, task)[-1]
    assert not_before_shown(desk, attempt["id"]) == format_time(attempt["not_before"])
    desk.hub.clock.advance(1)
    if case == "stopped":
        response = desk.scene.writer.browser.post(f"/v1/sessions/{attempt['id']}/control", json={"action": "stop"})
    else:
        response = desk.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert response.status_code == 200, response.text
    ended = mains(desk, task)[-1]
    assert (ended["id"], ended["device_id"]) == (attempt["id"], None)
    assert ended["state"] == "stopped"
    assert ended["not_before"] == attempt["not_before"]
    assert not_before_shown(desk, attempt["id"]) is None
