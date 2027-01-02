"""U-HUB-sessions (ADR-064 section 1a, `agent_hub.sessions.overflow`): the hub - not the device - ends a session whose
conversation stays too long for the model and starts it again with a new conversation.

The incident of 2026-12-10: every turn of a session ended on "Prompt is too long" because its compaction was refused,
and every new session of the task restored the same conversation. The device now only reports facts (audit
`session.context_fact`); the hub leaves the session alone while the agent program compacts after the failed turn, and
ends it `failed`/`context_overflow` only when no compaction finished within `GRACE_SECONDS`."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from uuid import UUID

import pytest

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.contexts.outbox import CONTEXT_FACT, RENEWAL_WATCHED, SUSPENSION_READ
from agent_hub.crypto.encoding import format_time
from agent_hub.device.decisions import PRESSURE_IDLE_SECONDS
from agent_hub.failover import jobs as failover_jobs
from agent_hub.sessions import overflow, recovery
from agent_hub.sessions.effects import Effects
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.failover.test_sweep import context_object
from tests.platform.hub.failover.test_watchdog import context, keep_online, mains, reconciled
from tests.platform.hub.sessions.test_recovery import place, placed
from tests.platform.hub.sessions.test_recovery_restore import entry
from tests.platform.hub.tasks.support import Desk

GRACE = overflow.GRACE_SECONDS


def run(desk: Desk) -> int:
    return overflow.run(context(desk))


def facts(desk: Desk, session: str, **times: datetime | None) -> None:
    """Set the session's fact columns with the guest's times, as `agent_hub.contexts.outbox.context_fact` stores them
    from the device, and the hub's receive time of this report (now)."""
    for column, value in times.items():
        desk.execute(f"UPDATE hub.session SET {column} = %s WHERE id = %s", value, session)
    desk.execute("UPDATE hub.session SET context_fact_received_at = %s WHERE id = %s", desk.hub.clock(), session)


def watched(desk: Desk, session: str, at: datetime) -> None:
    """The stored audit row of `renewal_watched`, which a runner that reports new conversations sends with the overflow
    of that time (`agent_hub.contexts.outbox`)."""
    proof(desk, session, RENEWAL_WATCHED, at)


def journal_read(desk: Desk, session: str) -> None:
    """The stored audit row of `suspension_read`: the runner has read the guest's journal up to a suspension."""
    proof(desk, session, SUSPENSION_READ, desk.hub.clock())


def proof(desk: Desk, session: str, fact: str, at: datetime) -> None:
    ((org, wg, task),) = desk.rows("SELECT org_id, wg_id, task_id FROM hub.session WHERE id = %s", session)
    with desk.hub.pool.connection() as connection, connection.transaction():
        append_audit(
            connection,
            AuditRow(
                at=desk.hub.clock(),
                actor_kind="device",
                action=CONTEXT_FACT,
                result="ok",
                org_id=org,
                wg_id=wg,
                task_id=task,
                session_id=UUID(session),
                detail={"fact": fact, "at": format_time(at)},
            ),
        )


def too_long(desk: Desk) -> tuple[str, str, datetime]:
    """A task whose session's turn ended failed after the provider refused its prompt as too long; `(task, session,
    time of the failed turn)`."""
    task, first = desk.started()
    device = placed(desk, first)  # the device the session runs on reports its transitions
    desk.walk(first, "vm_assigning", "prompt_delivering", "working", device=device)
    context_object(desk, task, first)
    desk.walk(first, "idle", device=device)
    now = desk.hub.clock()
    facts(desk, first, overflow_at=now, turn_failed_at=now)
    return task, first, now


def test_a_compaction_after_the_failed_turn_leaves_the_session_alone(desk: Desk) -> None:
    """The order of the incident, now working: "Prompt is too long" (`StopFailure`), then the agent program's own
    compaction (`PreCompact`, its summary request in the gateway's window, `PostCompact`): the session recovered."""
    _task, first, at = too_long(desk)
    facts(
        desk,
        first,
        compaction_started_at=at + timedelta(seconds=5),
        compaction_finished_at=at + timedelta(seconds=40),
    )
    desk.hub.clock.advance(GRACE * 3)
    keep_online(desk)
    assert run(desk) == 0
    assert desk.session(first)["state"] == "idle"


def test_a_conversation_that_stays_too_long_is_ended_and_started_again(desk: Desk, published: MemoryPublisher) -> None:
    """No compaction finished within the grace: the hub ends the session `context_overflow`, tells its device to
    reconcile and starts the next attempt with the failed turn's instruction; that attempt restores no checkpoint of
    the failed session (`context_refused` with the reason, and the session named in `overflowed_sessions`)."""
    task, first, _at = too_long(desk)
    desk.hub.clock.advance(GRACE - 1)
    keep_online(desk)
    assert run(desk) == 0
    desk.hub.clock.advance(1)
    keep_online(desk)
    published.clear()
    assert run(desk) == 1
    found = mains(desk, task)
    assert found[0][1:3] == ("failed", "context_overflow")
    assert found[1][1:] == ("requested", None, "context_overflow")
    assert reconciled(published) == [desk.session(first)["device_id"]]
    assert desk.rows("SELECT redeliver_event_id IS NOT NULL FROM hub.session WHERE id = %s", first) == [(True,)]
    assert run(desk) == 0  # ended once
    desk.hub.clock.advance(max(recovery.BACKOFF_SECONDS) + 1)
    keep_online(desk)
    assert place(desk) == 1
    refused = entry(desk, found[1][0])["context_refused"]
    assert refused["reason"] == "context_overflow"
    assert entry(desk, found[1][0])["overflowed_sessions"] == [first]


@pytest.mark.parametrize("compacted", [False, True])
def test_a_session_of_the_second_program_is_ended_by_the_same_facts(desk: Desk, compacted: bool) -> None:
    """Ended after the grace; a conversation shortened in its terminal meanwhile leaves the session alone."""
    _task, first, at = too_long(desk)
    desk.execute(
        "INSERT INTO hub.session_combination (session_id, agent_program, provider_family, access_kind, model_id,"
        " created_at) VALUES (%s, 'codex-app-server', 'openai', 'subscription', 'model-1', %s)",
        first,
        at,
    )
    if compacted:
        facts(desk, first, compaction_finished_at=at + timedelta(seconds=40))
    desk.hub.clock.advance(GRACE)
    keep_online(desk)
    assert run(desk) == (0 if compacted else 1)
    found = desk.session(first)
    assert (found["state"], found["state_reason"]) == (("idle", None) if compacted else ("failed", "context_overflow"))


@pytest.mark.parametrize("program", [None, "codex-app-server"])
@pytest.mark.parametrize("reason", [None, "vm_lost", "credit_exhausted", "model_quota_exhausted"])
def test_a_session_paused_for_room_within_the_grace_is_still_ended(
    desk: Desk, published: MemoryPublisher, program: str | None, reason: str | None
) -> None:
    """Both timers together: while sessions wait for room the device pauses a resting session after
    `PRESSURE_IDLE_SECONDS`, half of the grace. The hub ends it all the same once the grace passed and starts the next
    attempt, of either agent program; one paused for a reason of its own is its device's to continue."""
    task, first, at = too_long(desk)
    watched(desk, first, at)
    if program is not None:
        desk.execute(
            "INSERT INTO hub.session_combination (session_id, agent_program, provider_family, access_kind, model_id,"
            " created_at) VALUES (%s, %s, 'openai', 'subscription', 'model-1', %s)",
            first,
            program,
            at,
        )
    assert PRESSURE_IDLE_SECONDS < GRACE
    desk.hub.clock.advance(PRESSURE_IDLE_SECONDS)
    desk.transition(first, "suspended", reason, device=placed(desk, first))
    journal_read(desk, first)
    desk.hub.clock.advance(GRACE - PRESSURE_IDLE_SECONDS - 1)
    keep_online(desk)
    assert run(desk) == 0
    desk.hub.clock.advance(1)
    keep_online(desk)
    published.clear()
    if reason in ("credit_exhausted", "model_quota_exhausted"):
        assert run(desk) == 0
        assert [row[1:3] for row in mains(desk, task)] == [("suspended", reason)]
        return
    assert run(desk) == 1
    found = mains(desk, task)
    assert found[0][1:3] == ("failed", "context_overflow")
    assert found[1][1:] == ("requested", None, "context_overflow")
    assert reconciled(published) == [desk.session(first)["device_id"]]


@pytest.mark.parametrize("case", ["old_runner", "runner_upgraded_later", "hub_deployed_later", "older_overflow"])
def test_a_suspended_session_is_left_where_a_new_conversation_could_have_stayed_unknown(desk: Desk, case: str) -> None:
    """Review 2 of #5501: the person leaves the too-long conversation, nobody tells the hub, and the session - which
    could be resumed - was ended for it. An older runner never reports a new conversation, an older hub rejected the
    report with the mark of the overflow, and neither a later upgrade of the device nor a later deploy of the hub makes
    the lost one known. The mark of an older overflow proves nothing about a newer one."""
    task, first, at = too_long(desk)
    if case == "older_overflow":
        watched(desk, first, at - timedelta(seconds=30))
    desk.hub.clock.advance(PRESSURE_IDLE_SECONDS)
    desk.walk(first, "suspended", device=placed(desk, first))
    journal_read(desk, first)
    if case == "runner_upgraded_later":
        desk.execute("UPDATE hub.device SET runner_version = '999999' WHERE id = %s", desk.session(first)["device_id"])
    desk.hub.clock.advance(GRACE * 3)
    keep_online(desk)
    if case == "hub_deployed_later":  # the facts this hub gets from now on carry the mark, of their own times
        watched(desk, first, desk.hub.clock())
    assert run(desk) == 0
    assert [row[1:3] for row in mains(desk, task)] == [("suspended", None)]
    with desk.hub.pool.connection() as connection:  # and once more under the lock
        assert not overflow.handle(connection, UUID(task), UUID(first), desk.hub.clock(), Effects())
    facts(desk, first, overflow_at=at + timedelta(seconds=1))
    watched(desk, first, at + timedelta(seconds=1))  # an overflow the hub would have learnt the end of
    desk.hub.clock.advance(GRACE)
    keep_online(desk)
    assert run(desk) == 1
    assert mains(desk, task)[0][1:3] == ("failed", "context_overflow")


@pytest.mark.parametrize("case", ["unread", "read_before_a_resume", "resumed_since_the_overflow"])
def test_a_suspended_session_is_left_until_its_journal_is_read_up_to_this_suspension(desk: Desk, case: str) -> None:
    """The runner reports its pause before it has read what the guest wrote until then, among it perhaps a new
    conversation. Without the proof for this suspension the hub waits, however long: the VM may be gone with the
    journal. The proof of the suspension before a resume does not count, and neither does one of a session that was
    resumed since the overflow, because what its former VM still held is never read. A new overflow counts again."""
    task, first, at = too_long(desk)
    device = placed(desk, first)
    watched(desk, first, at)
    desk.walk(first, "suspended", device=device)
    if case != "unread":
        if case == "read_before_a_resume":
            journal_read(desk, first)
        desk.walk(first, "resuming", "suspended", device=device)
        if case == "resumed_since_the_overflow":
            journal_read(desk, first)
    desk.hub.clock.advance(GRACE * 3)
    keep_online(desk)
    assert run(desk) == 0
    with desk.hub.pool.connection() as connection:  # and once more under the lock
        assert not overflow.handle(connection, UUID(task), UUID(first), desk.hub.clock(), Effects())
    assert [row[1:3] for row in mains(desk, task)] == [("suspended", None)]
    if case == "unread":
        journal_read(desk, first)  # the runner comes to it at last, and found no new conversation
    else:
        desk.walk(first, "resuming", "working", "idle", device=device)
        now = desk.hub.clock()
        facts(desk, first, overflow_at=now, turn_failed_at=now)
        watched(desk, first, now)
        desk.walk(first, "suspended", device=device)
        journal_read(desk, first)
        desk.hub.clock.advance(GRACE)
        keep_online(desk)
    assert run(desk) == 1
    assert mains(desk, task)[0][1:3] == ("failed", "context_overflow")


def test_a_paused_session_whose_conversation_fits_again_is_left(desk: Desk) -> None:
    _task, first, at = too_long(desk)
    watched(desk, first, at)
    facts(desk, first, compaction_finished_at=at + timedelta(seconds=40))
    desk.hub.clock.advance(PRESSURE_IDLE_SECONDS)
    desk.walk(first, "suspended", device=placed(desk, first))
    journal_read(desk, first)
    desk.hub.clock.advance(GRACE * 3)
    keep_online(desk)
    assert run(desk) == 0
    assert desk.session(first)["state"] == "suspended"


def test_the_look_at_paused_sessions_keeps_the_statements_plan(desk: Desk) -> None:
    """The same plan as the statement that looked at idle sessions only: the state is a filter in both, no index of
    its own; the one that differs is the filter's text and the estimate."""
    too_long(desk)
    now = desk.hub.clock()
    before = re.sub(r"\(s\.state = 'idle' OR .*?\)\)\)", "s.state = 'idle'", overflow._CANDIDATES, count=1)
    assert before != overflow._CANDIDATES
    assert "suspended" not in before
    plans = []
    for statement in (before, overflow._CANDIDATES):
        rows = desk.rows(f"EXPLAIN (COSTS OFF) {statement}", now, now)
        plans.append([str(line) for (line,) in rows if "Filter:" not in str(line) and "Cond:" not in str(line)])
    assert plans[0] == plans[1]


def test_a_compaction_that_started_gets_its_own_grace(desk: Desk) -> None:
    _task, first, at = too_long(desk)
    desk.hub.clock.advance(GRACE - 10)
    facts(desk, first, compaction_started_at=at + timedelta(seconds=GRACE - 10))  # reaches the hub now
    desk.hub.clock.advance(11)  # the grace after the failed turn passed, not after the compaction's start
    keep_online(desk)
    assert run(desk) == 0  # the compaction runs
    desk.hub.clock.advance(GRACE)
    keep_online(desk)
    assert run(desk) == 1  # it never finished


def test_a_summary_request_refused_as_too_long_ends_the_session(desk: Desk) -> None:
    """Review finding: the failed turn, then the agent program's compaction (`PreCompact`), whose summary request the
    provider refuses as too long as well - the gateway reports a newer overflow, and no `PostCompact` and no new turn
    end follows. That conversation cannot be compacted: the session is ended after the grace of that last fact."""
    _task, first, at = too_long(desk)
    desk.hub.clock.advance(5)
    facts(desk, first, compaction_started_at=at + timedelta(seconds=5))
    desk.hub.clock.advance(10)
    facts(desk, first, overflow_at=at + timedelta(seconds=15))  # newer than the failed turn
    desk.hub.clock.advance(GRACE - 1)
    keep_online(desk)
    assert run(desk) == 0  # the grace of the second overflow runs
    desk.hub.clock.advance(1)
    keep_online(desk)
    assert run(desk) == 1
    assert desk.session(first)["state"] == "failed"


def test_a_compaction_that_finished_after_a_second_overflow_leaves_the_session_alone(desk: Desk) -> None:
    """The same order, but the agent program's retry of the summary fit: `PostCompact` after the second overflow."""
    _task, first, at = too_long(desk)
    facts(
        desk,
        first,
        compaction_started_at=at + timedelta(seconds=5),
        overflow_at=at + timedelta(seconds=15),
        compaction_finished_at=at + timedelta(seconds=40),
    )
    desk.hub.clock.advance(GRACE * 3)
    keep_online(desk)
    assert run(desk) == 0


def test_an_answer_after_the_overflow_ends_nothing_later(desk: Desk) -> None:
    """Review finding: the provider refused one request as too long (a side request, or one the agent program retried
    smaller), then accepted the agent's next request (`answered`) - no compaction, no turn end in between - and that
    turn failed later for another reason. The conversation fit again: nothing is ended. A newer overflow counts
    again."""
    _task, first, at = too_long(desk)
    facts(desk, first, answered_at=at + timedelta(seconds=2), turn_failed_at=at + timedelta(seconds=90))
    desk.hub.clock.advance(GRACE * 3)
    keep_online(desk)
    assert run(desk) == 0
    later = at + timedelta(seconds=120)
    facts(desk, first, overflow_at=later, turn_failed_at=later + timedelta(seconds=1))
    desk.hub.clock.advance(GRACE + 1)
    keep_online(desk)
    assert run(desk) == 1


def test_a_turn_that_finished_after_the_overflow_keeps_a_soon_failure_from_ending_it(desk: Desk) -> None:
    """The agent program got past the overflow and finished a turn (`turn_finished`), and the next turn failed soon
    after for another reason - within `TURN_SPAN_SECONDS` of the overflow and without an `answered`: nothing is
    ended."""
    _task, first, at = too_long(desk)
    facts(desk, first, turn_finished_at=at + timedelta(seconds=30), turn_failed_at=at + timedelta(seconds=60))
    desk.hub.clock.advance(GRACE * 3)
    keep_online(desk)
    assert run(desk) == 0


def test_a_turn_that_fails_long_after_the_overflow_ends_nothing(desk: Desk) -> None:
    """The failed turn end is not the overflow's consequence when it comes more than `TURN_SPAN_SECONDS` after it (an
    overflow at 10:00, a failed turn end at 11:30); at the bound it still is."""
    _task, first, at = too_long(desk)
    span = timedelta(seconds=overflow.TURN_SPAN_SECONDS)
    facts(desk, first, turn_failed_at=at + span + timedelta(milliseconds=1))
    desk.hub.clock.advance(GRACE + 1)
    keep_online(desk)
    assert run(desk) == 0
    facts(desk, first, turn_failed_at=at + span)  # an older report never replaces a newer one at the hub; set here
    desk.hub.clock.advance(GRACE + 1)
    keep_online(desk)
    assert run(desk) == 1


def test_an_overflow_the_client_got_past_ends_nothing_later(desk: Desk) -> None:
    """Review finding: an overflow, then a turn that finished (the agent program got past it without compacting, or a
    `/clear`), then days later an unrelated failed turn (a rate limit): the old overflow ends nothing."""
    _task, first, at = too_long(desk)
    facts(desk, first, turn_finished_at=at + timedelta(seconds=30))
    later = at + timedelta(days=2)
    desk.hub.clock.advance(2 * 86400)
    facts(desk, first, turn_failed_at=later)
    desk.hub.clock.advance(GRACE + 1)
    keep_online(desk)
    assert run(desk) == 0
    # a new overflow after that finished turn counts again
    facts(desk, first, overflow_at=later + timedelta(seconds=1), turn_failed_at=later + timedelta(seconds=1))
    desk.hub.clock.advance(GRACE + 1)
    keep_online(desk)
    assert run(desk) == 1


@pytest.mark.parametrize(
    "case",
    ["compacted_before", "no_failed_turn", "newest_turn_finished", "working", "device_away"],
)
def test_only_a_session_whose_conversation_stays_too_long_is_ended(desk: Desk, case: str) -> None:
    _task, first, at = too_long(desk)
    if case == "compacted_before":  # an older compaction does not count: the overflow came after it
        facts(desk, first, compaction_finished_at=at - timedelta(seconds=1))
    elif case == "no_failed_turn":  # an overflow, but no turn of the session ever failed
        facts(desk, first, turn_failed_at=None)
    elif case == "newest_turn_finished":  # an old failed turn, then one that finished: the newest end is no failure
        facts(desk, first, turn_failed_at=at - timedelta(seconds=2), turn_finished_at=at - timedelta(seconds=1))
    elif case == "working":
        desk.walk(first, "working", device=placed(desk, first))
    desk.hub.clock.advance(GRACE + 1)
    if case != "device_away":
        keep_online(desk)
    ended = run(desk)
    assert ended == (1 if case == "compacted_before" else 0)


def test_a_session_that_changed_meanwhile_is_left(desk: Desk) -> None:
    """`handle` reads the facts again under the lock: a compaction that finished after the candidates were read."""
    task, first, at = too_long(desk)
    facts(desk, first, compaction_finished_at=at + timedelta(seconds=1))
    desk.hub.clock.advance(GRACE + 1)
    with desk.hub.pool.connection() as connection:
        assert not overflow.handle(connection, UUID(task), UUID(first), desk.hub.clock(), Effects())


def test_a_session_whose_task_another_transaction_holds_is_left(desk: Desk) -> None:
    """`handle` locks the task row `SKIP LOCKED`: while another transaction holds it, the session is left for the next
    pass, which ends it."""
    task, first, _at = too_long(desk)
    desk.hub.clock.advance(GRACE + 1)
    keep_online(desk)
    with desk.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.task WHERE id = %s FOR UPDATE", (task,))
        with desk.hub.pool.connection() as connection, connection.transaction():
            assert not overflow.handle(connection, UUID(task), UUID(first), desk.hub.clock(), Effects())
    assert desk.session(first)["state"] == "idle"
    assert run(desk) == 1


def test_an_overflowed_child_is_ended_without_an_attempt(desk: Desk) -> None:
    """A subagent session (depth 1) whose conversation stays too long is ended `context_overflow` like a main session,
    but no attempt follows (ADR-371 repeats main sessions only); its main session and the task are left as they are."""
    task, first = desk.started()
    device = placed(desk, first)
    desk.walk(first, "vm_assigning", "prompt_delivering", "working", device=device)
    child = "01900000-0000-7000-8000-00000000c0f1"
    desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " agent_kind, created_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, id, 1, 'idle',"
        " agent_kind, created_at FROM hub.session WHERE id = %s",
        child,
        first,
    )
    now = desk.hub.clock()
    facts(desk, child, overflow_at=now, turn_failed_at=now)
    desk.hub.clock.advance(GRACE + 1)
    keep_online(desk)
    assert run(desk) == 1
    assert desk.rows("SELECT state, state_reason FROM hub.session WHERE id = %s", child) == [
        ("failed", "context_overflow")
    ]
    assert len(mains(desk, task)) == 1
    assert desk.session(first)["state"] == "working"
    assert desk.task(task)["state"] == "working"


def test_a_main_session_without_a_next_attempt_is_ended(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The task used up its automatic attempts (`recovery.planned` plans none): the session is still ended
    `context_overflow`, no new session starts, and the task's state is derived from its sessions."""
    task, _first, _at = too_long(desk)
    monkeypatch.setattr(recovery, "attempt_number", lambda *_a: recovery.MAX_ATTEMPTS + 1)
    desk.hub.clock.advance(GRACE + 1)
    keep_online(desk)
    assert run(desk) == 1
    found = mains(desk, task)
    assert len(found) == 1
    assert found[0][1:3] == ("failed", "context_overflow")
    # the task's state is derived from its sessions now that no attempt takes over (`record`, `derive`)
    assert (desk.task(task)["state"], desk.task(task)["state_reason"]) == ("failed", "context_overflow")


def test_the_job_runs_with_the_failover_jobs() -> None:
    assert ("sessions.overflow", overflow.INTERVAL_SECONDS) in [
        (job.name, job.interval_seconds) for job in failover_jobs.JOBS
    ]
