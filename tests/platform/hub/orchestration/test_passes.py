"""The passes of the hosted orchestrator: started by schedule and by event without a prompt of the user, only by the
holder of the claim, and seen and steered by the user."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.attention.derive import CATEGORIES, PULL_LACKS, QUIET_WAITS, UNPROVEN
from agent_hub.audit.chain import AuditHeld
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.orchestration import events, jobs, passes, store
from agent_hub.orchestration.holder import HOSTED, Holder
from agent_hub.orchestration.passes import Facts, Row
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orchestration.hosted_support import PASSES, Hosted
from tests.platform.hub.orchestration.support import Crew, refusal

NOW = datetime(2026, 12, 26, 12, tzinfo=UTC)
HELD_BY = Holder(UUID(int=7), "release-lead")
READY = Facts(phase="running", session=UUID(int=1), session_state="idle", connected=True, watching=True)
"""An orchestrator whose session rests and serves its tools, and a user who watches a task."""


@pytest.fixture
def hosted(crew: Crew) -> Hosted:
    return Hosted(crew)


def claim(holder: Holder, minutes: float) -> store.Claim:
    return store.Claim(holder, NOW, NOW + timedelta(minutes=minutes), "taken")


# --- the decision ---


@pytest.mark.parametrize(
    ("facts", "state", "reason"),
    [
        (Facts(), "none", None),
        (replace(READY, row=Row(paused_at=NOW), claim=claim(HELD_BY, 5)), "paused", None),
        (replace(READY, watching=False, claim=claim(HELD_BY, 5)), "stopped", "no_watched_task"),
        (replace(READY, claim=claim(HELD_BY, 5), stopped_by_person=True), "held", "claim_held"),
        (replace(READY, phase="closed"), "stopped", "task_closed"),
        (replace(READY, phase="ended", stopped_by_person=True), "stopped", "stopped_by_person"),
        (replace(READY, held_up=("credit_exhausted", None)), "stopped", "credit_exhausted"),
        (replace(READY, phase="starting", reason="agent_starting"), "waiting", "agent_starting"),
        (replace(READY, phase="connecting", connected=False), "waiting", "connecting"),
        (replace(READY, prompt_waiting=True), "waiting", "prompt_waiting"),
        (replace(READY, session_state="working"), "running", None),
        (replace(READY, row=Row(pass_id=UUID(int=3)), claim=claim(HOSTED, 5)), "ordered", None),
        (replace(READY, phase="ended", session_state="failed", connected=False), "scheduled", "session_ended"),
        (READY, "scheduled", None),
    ],
)
def test_the_state_of_the_passes(facts: Facts, state: str, reason: str | None) -> None:
    found = passes.standing(facts, NOW)
    assert (found.state, found.reason) == (state, reason)


def test_the_next_pass_is_every_10_minutes_while_tasks_work_else_every_25() -> None:
    last = Row(last_at=NOW - timedelta(minutes=2))
    assert passes.standing(READY, NOW).next_at == NOW  # the first one: at once
    assert passes.standing(replace(READY, row=last), NOW).next_at == NOW + timedelta(minutes=23)
    assert passes.standing(replace(READY, row=last, working=True), NOW).next_at == NOW + timedelta(minutes=8)
    assert passes.standing(replace(READY, row=last, waking=True), NOW).next_at == NOW  # an event: at once
    yields = replace(last, not_before=NOW + timedelta(minutes=9))
    assert passes.standing(replace(READY, row=yields, waking=True), NOW).next_at == NOW + timedelta(minutes=9)
    until = NOW + timedelta(minutes=40)
    quota = passes.standing(replace(READY, row=last, held_up=("model_quota_exhausted", until)), NOW)
    assert (quota.state, quota.until, quota.next_at) == ("stopped", until, until)
    held = passes.standing(replace(READY, row=last, claim=claim(HELD_BY, 40)), NOW)
    assert (held.until, held.next_at) == (until, until)


def test_the_event_of_every_reason_of_an_attention_record() -> None:
    found = {
        (category, reason): events.kind_of(category, reason)
        for category, (_order, reasons) in CATEGORIES.items()
        for reason in reasons
    }
    # work, a wait that ends by itself and a state the hub cannot know are no event, whatever their state word
    # (ADR-4759): the waits for the model provider are shown as paused
    quiet = {key for key in found if key[0] in {"working", "pending", "unknown"}}
    assert quiet >= {("pending", reason) for reason in ("quota_wait", "urgency_hold")}
    assert {key: found[key] for key in quiet} == dict.fromkeys(quiet)
    # the wait for the wake of an agent (ADR-4685) and a silent computer (ADR-1517 section 10) are the only quiet parts
    # of `blocked`
    still = {*QUIET_WAITS, ("blocked", "pulls_unheard")}
    assert {found[key] for key in still} == {None}
    # the turn of a task whose end nobody can prove ended like any other (ADR-4681)
    unproven = {("blocked", reason) for reason in UNPROVEN}
    assert {found[key] for key in unproven} == {"idle"}
    loud = {kind for key, kind in found.items() if key[0] == "blocked" and key not in still | unproven}
    assert loud == {"failed", "stopped"}
    assert found["blocked", "urgency_hold"] == "stopped"
    assert (found["needs_decision", "question"], found["needs_decision", "approval"]) == ("question", "question")
    assert (found["needs_decision", "merge"], found["done", "closed"]) == ("idle", "stopped")
    assert (found["blocked", "session_failed"], found["blocked", "quota_wait"]) == ("failed", "stopped")
    assert {found["done", reason] for reason in ("idle", *PULL_LACKS)} == {"idle"}
    # every other reason but the start of a task wakes, also one that is added later
    silent = {key for key, kind in found.items() if kind is None}
    assert found["needs_decision", "model_refused"] == "question"
    assert silent - quiet == {("done", "unstarted"), *still}


# --- the schedule ---


def test_a_pass_starts_by_itself_and_again_by_the_schedule(hosted: Hosted) -> None:
    assert hosted.sweep() == 1  # no prompt of the user started it
    first = hosted.passed()
    assert (hosted.row().last_pass, hosted.row().last_cause) == (UUID(first["id"]), "schedule")
    seen = hosted.seen()
    assert (seen["state"], seen["next_at"], seen["interval_seconds"]) == (
        "scheduled",
        hosted.crew.later(minutes=25),
        1500,
    )
    assert (seen["last"]["pass_id"], seen["last"]["session_id"]) == (first["id"], hosted.session)
    assert hosted.sweep(24.9) == 0
    assert hosted.sweep(0.1) == 1
    hosted.passed()
    hosted.watched()  # a watched task works
    assert hosted.seen()["next_at"] == hosted.crew.later(minutes=10)
    assert hosted.sweep(9.9) == 0
    assert hosted.sweep(0.1) == 1
    assert hosted.steps() == ["ordered", "delivered", "ordered", "delivered", "ordered"]


def test_the_schedule_outlives_the_session_and_the_process(hosted: Hosted) -> None:
    """Nothing of it lies in a session or in the job's process: a new main session goes on where the last one was."""
    hosted.sweep()
    hosted.passed()
    due = hosted.seen()["next_at"]
    hosted.replace()
    hosted.connect(hosted.session)
    assert hosted.seen()["next_at"] == due
    assert hosted.sweep(25) == 1
    assert hosted.listed()[0]["session_id"] == hosted.session


def test_without_a_watched_task_there_is_no_pass_until_the_user_watches_one(crew: Crew) -> None:
    """An orchestrator that was only created, as by opening its page, costs nothing."""
    hosted = Hosted(crew, watching=False)
    assert [hosted.sweep(minutes) for minutes in (0, 25, 60)] == [0, 0, 0]
    seen = hosted.seen()
    assert (seen["state"], seen["reason"], seen["next_at"]) == ("stopped", "no_watched_task", None)
    assert (seen["last"], seen["holder"], hosted.steps()) == (None, None, [])
    task = hosted.watched()
    assert hosted.seen()["state"] == "scheduled"
    assert hosted.sweep() == 1
    hosted.passed()
    assert crew.main.watch("remove", task)[0] == 200
    hosted.turn(task, "idle")  # neither its event nor the schedule starts one
    assert (hosted.sweep(60), hosted.seen()["reason"], hosted.row().pass_id) == (0, "no_watched_task", None)


def test_an_open_pass_ends_with_the_last_watched_task(crew: Crew) -> None:
    hosted = Hosted(crew, watching=False)
    task = hosted.watched()
    assert hosted.sweep() == 1
    assert len(hosted.listed()) == 1
    assert crew.main.watch("remove", task)[0] == 200
    assert hosted.listed() == []  # not handed over any more, even before the next sweep
    assert (hosted.sweep(), hosted.row().pass_id) == (0, None)
    assert crew.audited(passes.AUDIT)[-1]["reason"] == "no_watched_task"


# --- the events ---


@pytest.mark.parametrize(("state", "kind"), [("idle", "idle"), ("failed", "failed")])
def test_an_event_of_a_watched_task_wakes_at_once(hosted: Hosted, state: str, kind: str) -> None:
    task = hosted.watched()
    hosted.sweep()
    hosted.passed()
    assert hosted.sweep(1) == 0
    hosted.turn(task, state)
    assert hosted.seen()["events"] == 1
    assert hosted.sweep() == 1
    found = hosted.passed()
    assert f"- task {task}: {kind}" in found["text"]
    assert hosted.row().last_cause == "event"
    assert hosted.sweep(1) == 0  # an event wakes once


def test_an_idle_task_with_an_open_pull_request_wakes_at_once(hosted: Hosted) -> None:
    """Its record names what the pull request lacks instead of the idle turn, and a change of that alone is no event."""
    desk, task = hosted.desk, hosted.watched()
    desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
        " SELECT wg_id, 1, %s, task_id, id, now() FROM hub.session WHERE task_id = %s",
        bytes(32),
        task,
    )
    hosted.sweep()
    hosted.passed()
    hosted.turn(task, "idle")
    assert desk.rows("SELECT reason FROM hub.task_attention WHERE task_id = %s", task) == [("pull_unread",)]
    assert hosted.sweep() == 1
    assert f"- task {task}: idle" in hosted.passed()["text"]
    desk.execute("DELETE FROM hub.pr_link WHERE task_id = %s", task)
    hosted.refresh(task)
    assert desk.rows("SELECT reason FROM hub.task_attention WHERE task_id = %s", task) == [("idle",)]
    assert hosted.seen()["events"] == 0


def test_an_end_nobody_proves_is_no_second_event_of_the_same_turn(hosted: Hosted) -> None:
    """The record becomes `blocked/end_unchecked` by time alone and `done/idle` by a later proof (ADR-4681)."""
    desk, task = hosted.desk, hosted.watched()
    hosted.sweep()
    hosted.passed()
    desk.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)"
        " SELECT s.id, 1000 + n, CASE n WHEN 1 THEN 'working' ELSE 'idle' END, %s, %s"
        " FROM hub.session s CROSS JOIN generate_series(1, 2) n WHERE s.task_id = %s",
        *(hosted.hub.clock(), hosted.hub.clock(), task),
    )
    hosted.turn(task, "idle")
    assert hosted.sweep() == 1
    assert f"- task {task}: idle" in hosted.passed()["text"]
    hosted.hub.clock.advance(15 * 60)
    stored = "SELECT category, reason FROM hub.task_attention WHERE task_id = %s"
    for checked, record in ((None, ("blocked", "end_unchecked")), (1002, ("done", "idle"))):
        desk.execute("UPDATE hub.session SET checked_turn_seq = %s WHERE task_id = %s", checked, task)
        hosted.refresh(task)
        assert desk.rows(stored, task) == [record]
        assert hosted.seen()["events"] == 0


def test_an_open_question_of_a_watched_task_wakes_at_once(hosted: Hosted) -> None:
    """From a question a hub before ADR-2911 accepted, over the end of the turn, to the wake."""
    outbox = hosted.crew.checkpoints.outbox
    ops = Ops(outbox, outbox.fleet)
    task, session = ops.session()
    hosted.refresh(task)
    assert hosted.crew.main.watch("add", task)[0] == 200
    hosted.sweep()
    hosted.passed()
    assert hosted.sweep(1) == 0
    ops.finish(ops.asked(session))
    [(_seq, status, error)] = outbox.statuses(outbox.transition(outbox.position() + 1, session, "idle"))
    assert (status, error) == ("ok", None)
    assert hosted.seen()["events"] == 1
    assert hosted.sweep() == 1
    assert f"- task {task}: question" in hosted.passed()["text"]
    assert hosted.row().last_cause == "event"


def test_several_events_close_together_become_one_wake(hosted: Hosted) -> None:
    tasks = [hosted.watched() for _ in range(3)]
    hosted.sweep()
    hosted.passed()
    for task in tasks:
        hosted.turn(task, "idle")
    hosted.turn(tasks[0], "working")
    hosted.turn(tasks[0], "failed")  # two of one task: the newest counts
    assert hosted.sweep(0.25) == 1
    text = hosted.passed()["text"]
    assert [text.count(task) for task in tasks] == [1, 1, 1]
    assert f"- task {tasks[0]}: failed" in text
    assert hosted.steps() == ["ordered", "delivered"] * 2


def test_an_event_during_a_pass_is_not_lost(hosted: Hosted) -> None:
    first, second, third = (hosted.watched() for _ in range(3))
    hosted.turn(first, "idle")
    hosted.sweep()
    hosted.turn(second, "idle")  # the pass is ordered and not handed over yet
    assert second not in hosted.passed()["text"]
    hosted.state("working")
    hosted.turn(third, "idle")  # the pass runs
    assert hosted.sweep(1) == 0
    assert (hosted.seen()["state"], hosted.seen()["events"]) == ("running", 2)
    hosted.rest()
    assert hosted.sweep() == 1
    text = hosted.passed()["text"]
    assert (first in text, second in text, third in text) == (False, True, True)


def test_an_event_recorded_after_the_look_stays_open(crew: Crew) -> None:
    """ADR-2964: the placement of a waiting session records an event without the audit lock, so one may come between the
    look of a pass and its taking: only the event the pass read goes with it, the newer one stays for the next."""
    hosted = Hosted(crew)
    task, other = hosted.watched(), hosted.watched()
    user, now = hosted.user, crew.hub.clock()
    later = now + timedelta(seconds=1)
    with transaction(crew.hub.pool) as connection:
        events.record(connection, [(UUID(task), "idle"), (UUID(other), "idle")], now)
        found = events.opened(connection, user, now)
        assert {event.task for event in found} == {UUID(task), UUID(other)}
        events.record(connection, [(UUID(task), "failed")], later)
        events.take(connection, user, found)
        assert [(event.task, event.kind, event.at) for event in events.opened(connection, user, later)] == [
            (UUID(task), "failed", later)
        ]


def test_only_a_watched_task_of_a_user_with_a_hosted_orchestrator_has_events(crew: Crew) -> None:
    task = crew.task()
    crew.main.watch("add", task)
    now, user = crew.hub.clock(), UUID(crew.user)
    with transaction(crew.hub.pool) as connection:
        events.record(connection, [(UUID(task), "idle")], now)
        assert events.count(connection, user) == 0  # nothing piles up for an orchestrator that may never come
    hosted = Hosted(crew)
    crew.main.watch("add", hosted.task)
    with transaction(crew.hub.pool) as connection:
        events.record(connection, [(UUID(task), "idle"), (UUID(hosted.task), "idle"), (UUID(uuid7()), "idle")], now)
        assert [event.task for event in events.opened(connection, user, now)] == [UUID(task)]  # never its own task
    crew.main.watch("remove", task)
    crew.main.watch("add", task)
    assert hosted.seen()["events"] == 0  # watched anew: from now on


def test_an_event_of_a_task_the_user_reads_no_more_wakes_nobody(hosted: Hosted) -> None:
    hosted.sweep()
    hosted.passed()
    now, gone = hosted.hub.clock(), uuid7()
    hosted.desk.execute(
        "INSERT INTO hub.orchestrator_watch (user_id, task_id, since, event, event_at) VALUES (%s, %s, %s, 'idle', %s)",
        hosted.user,
        gone,
        now,
        now,
    )
    assert hosted.sweep(1) == 0
    assert (hosted.seen()["events"], hosted.row().pass_id) == (0, None)


def test_nothing_tells_of_a_task_whose_workgroup_the_user_reads_no_more(crew: Crew) -> None:
    """Neither the events, the interval nor the state: the watch outlives the access."""
    hosted = Hosted(crew, watching=False)
    task = hosted.watched()
    wg = hosted.apart(task)
    hosted.steer("pause")
    hosted.turn(task, "idle")
    assert hosted.seen()["events"] == 1
    hosted.turn(task, "working")
    assert hosted.seen()["interval_seconds"] == 600
    hosted.revoke(wg)
    seen = hosted.seen()
    assert (seen["events"], seen["interval_seconds"]) == (0, 1500)
    assert hosted.kept(task) == "idle"
    hosted.turn(task, "failed")
    assert (hosted.seen()["events"], hosted.kept(task)) == (0, "idle")  # nothing new is recorded
    assert (hosted.steer("resume")["reason"], hosted.sweep(60), hosted.steps()[-1]) == ("no_watched_task", 0, "resumed")


def test_an_open_pass_counts_only_the_tasks_the_user_still_reads(hosted: Hosted) -> None:
    gone, own = hosted.watched(), hosted.watched()
    wg = hosted.apart(gone)
    hosted.sweep()
    hosted.passed()
    hosted.turn(gone, "idle")
    hosted.turn(own, "idle")
    assert (hosted.sweep(), hosted.seen()["open"]["events"]) == (1, 2)
    hosted.revoke(wg)
    assert hosted.seen()["open"]["events"] == 1


# --- the leads ---


def test_a_task_another_orchestrator_leads_wakes_nobody_and_is_only_reported(hosted: Hosted) -> None:
    led, own = hosted.watched(), hosted.watched()
    hosted.sweep()
    hosted.passed()
    hosted.lead(led, hours=2)
    hosted.turn(led, "idle")
    assert hosted.sweep(1) == 0
    assert hosted.seen()["events"] == 1  # it waits for the next pass
    hosted.turn(own, "idle")
    assert hosted.sweep() == 1
    before, after = hosted.passed()["text"].split("Led by another orchestrator, only to be reported:")
    assert (own in before, led in before, f"- task {led}: idle" in after) == (True, False, True)


def test_older_events_of_led_tasks_do_not_delay_an_own_one(hosted: Hosted, monkeypatch: pytest.MonkeyPatch) -> None:
    led, own = [hosted.watched() for _ in range(3)], hosted.watched()
    hosted.sweep()
    hosted.passed()
    for task in led:
        hosted.lead(task, hours=2)
        hosted.turn(task, "idle")
    hosted.hub.clock.advance(1)
    hosted.turn(own, "idle")
    monkeypatch.setattr(events, "EVENTS_MAX", 2)  # more older events of led tasks than one pass names
    assert hosted.sweep() == 1
    text = hosted.passed()["text"]
    assert (f"- task {own}: idle" in text, sum(task in text for task in led)) == (True, 1)
    assert hosted.seen()["events"] == 2  # they wait for the next pass


def test_an_event_behind_more_events_of_led_tasks_than_a_look_reads_wakes(hosted: Hosted) -> None:
    """A look reads the newest events, so the one that just came is always among them."""
    hosted.sweep()
    hosted.passed()
    now = hosted.hub.clock()
    hosted.desk.execute(
        "INSERT INTO hub.orchestrator_watch (user_id, task_id, since, event, event_at)"
        " SELECT %s, gen_random_uuid(), %s, 'idle', %s FROM generate_series(1, %s)",
        hosted.user,
        now,
        now,
        events.SCAN_MAX,
    )
    hosted.desk.execute(
        "INSERT INTO hub.orchestrator_lead (user_id, target, task_id, holder_agent, holder_name, since, until, way)"
        " SELECT user_id, task_id::text, task_id, user_id, 'release-lead', since, %s, 'set'"
        " FROM hub.orchestrator_watch WHERE user_id = %s AND event_at IS NOT NULL",
        now + timedelta(days=7),
        hosted.user,
    )
    own = hosted.watched()
    hosted.hub.clock.advance(1)
    hosted.turn(own, "idle")
    assert hosted.sweep() == 1
    assert f"- task {own}: idle" in hosted.passed()["text"]


def test_a_led_task_wakes_again_after_the_expiry_or_the_handover(hosted: Hosted) -> None:
    expiring, handed = hosted.watched(), hosted.watched()
    hosted.sweep()
    hosted.passed()
    hosted.lead(expiring, minutes=5)
    hosted.lead(handed, hours=2)
    hosted.turn(expiring, "idle")
    assert hosted.sweep(4.9) == 0
    assert hosted.sweep(0.1) == 1
    assert "Led by another" not in hosted.passed()["text"]
    hosted.turn(handed, "idle")
    assert hosted.sweep(1) == 0
    assert hosted.crew.release.lead("handover", {"task_id": handed}, to={"name": "hosted"})[0] == 200
    assert hosted.sweep() == 1
    assert f"- task {handed}: idle" in hosted.passed()["text"]


# --- the claim ---


def test_a_pass_takes_the_claim_for_the_hosted_orchestrator(hosted: Hosted) -> None:
    hosted.sweep()
    assert hosted.seen()["holder"] == hosted.crew.hosted.holder
    [taken] = hosted.crew.audited(passes.CLAIM_AUDIT)
    assert (taken["step"], taken["holder"], taken["until"]) == ("take", "hosted", hosted.crew.later(minutes=45))
    assert refusal(hosted.crew.main.claim("take"))[1] == "claim_held"
    hosted.passed()
    hosted.sweep(25)
    assert len(hosted.crew.audited(passes.CLAIM_AUDIT)) == 1  # a renewal is no new claim


def test_no_pass_while_a_local_agent_holds_the_claim(hosted: Hosted) -> None:
    task, until = hosted.watched(), hosted.crew.later(minutes=30)
    assert hosted.crew.main.claim("take", seconds=1800)[0] == 200
    hosted.turn(task, "idle")
    assert hosted.sweep(29) == 0
    seen = hosted.seen()
    assert (seen["state"], seen["reason"], seen["until"], seen["next_at"]) == ("held", "claim_held", until, until)
    assert (seen["holder"], hosted.row().pass_id) == (hosted.crew.main.holder, None)
    assert hosted.sweep(1) == 1  # the claim expired: the hosted one takes over, with the event of the time before
    assert task in hosted.passed()["text"]


def test_a_handover_moves_the_passes_at_once(hosted: Hosted) -> None:
    crew = hosted.crew
    assert crew.main.claim("take")[0] == 200
    assert hosted.sweep() == 0
    assert crew.main.claim("handover", to={"name": "hosted"})[0] == 200
    task = hosted.watched()
    hosted.turn(task, "idle")
    assert hosted.sweep() == 1
    [found] = hosted.listed()
    assert crew.hosted.claim("handover", to=crew.away.holder)[0] == 200
    assert hosted.listed() == []  # not handed over any more, even before the next sweep
    assert hosted.sweep() == 0
    assert (hosted.row().pass_id, hosted.seen()["events"]) == (None, 1)  # its event is open again
    assert hosted.report(found["id"])[0] == 404
    assert hosted.crew.audited(passes.AUDIT)[-1]["reason"] == "claim_held"


def test_an_open_pass_whose_claim_expired_leaves_room_for_another_orchestrator(hosted: Hosted) -> None:
    hosted.sweep()
    hosted.lose_claim()  # the session serves no agent tool: nobody hands the pass over
    assert hosted.sweep(44) == 0
    assert hosted.row().pass_id is not None
    hosted.sweep(1)
    assert hosted.crew.audited(passes.AUDIT)[-1]["reason"] == "claim_expired"
    assert (hosted.row().pass_id, hosted.row().not_before) == (None, hosted.hub.clock() + passes.YIELD)
    hosted.lose_claim("claimed")
    assert hosted.sweep(9.9) == 0
    assert hosted.crew.main.claim("take", seconds=600)[0] == 200  # nothing held it back
    assert hosted.sweep(0.1) == 0


def test_a_suspended_session_whose_vm_lost_the_claim_gets_no_pass(hosted: Hosted) -> None:
    """Nobody could hand it over, so none is ordered, the claim stays free and the user sees the reason."""
    hosted.state("suspended")
    hosted.lose_claim()
    assert hosted.sweep() == 0
    seen = hosted.seen()
    assert (seen["state"], seen["reason"], seen["holder"], seen["open"]) == ("waiting", "claim_missing", None, None)
    assert hosted.crew.main.claim("take", seconds=600)[0] == 200
    assert hosted.crew.main.claim("release")[0] == 200
    hosted.lose_claim("claimed")
    assert hosted.sweep() == 1  # a suspended session that serves its tools takes one
    assert hosted.listed()


def test_a_session_that_works_renews_its_claim_and_one_that_rests_does_not(hosted: Hosted) -> None:
    hosted.sweep()
    hosted.passed()
    hosted.state("working")
    hosted.sweep(20)
    assert hosted.crew.main.read()["claim"]["expires_at"] == hosted.crew.later(minutes=25)
    hosted.sweep(5)
    assert hosted.crew.main.read()["claim"]["expires_at"] == hosted.crew.later(minutes=45)


# --- what stops it ---


def test_a_used_up_quota_shows_its_reason_and_the_next_time(hosted: Hosted) -> None:
    until = hosted.hub.clock() + timedelta(minutes=50)
    hosted.state("suspended", "model_quota_exhausted", wait_until=until)
    assert hosted.sweep(30) == 0
    seen = hosted.seen()
    assert (seen["state"], seen["reason"]) == ("stopped", "model_quota_exhausted")
    assert (seen["until"], seen["next_at"]) == (format_time(until), format_time(until))
    assert hosted.sweep(20) == 1  # the quota is back: the pass comes by itself
    assert hosted.listed()


@pytest.mark.parametrize("reason", ["credit_exhausted", "budget_exceeded"])
def test_used_up_credit_or_the_cost_bound_shows_its_reason(hosted: Hosted, reason: str) -> None:
    hosted.sweep()
    hosted.state("suspended", reason)
    assert hosted.listed() == []
    seen = hosted.seen()
    assert (seen["state"], seen["reason"], seen["next_at"]) == ("stopped", reason, None)
    assert seen["open"]["pass_id"] == str(hosted.row().pass_id)  # it goes on once there is credit
    hosted.rest()
    assert len(hosted.listed()) == 1


def test_a_person_s_stop_keeps_the_passes_off_until_the_user_starts_it_again(hosted: Hosted) -> None:
    hosted.sweep()
    answer = hosted.crew.person.client.post(f"/v1/sessions/{hosted.session}/control", json={"action": "stop"})
    assert answer.status_code == 200, answer.text
    hosted.state("stopped")
    assert hosted.sweep(60) == 0
    seen = hosted.seen()
    assert (seen["state"], seen["reason"], seen["next_at"]) == ("stopped", "stopped_by_person", None)
    assert (hosted.row().pass_id, hosted.steps()[-1]) == (None, "cancelled")


# --- the user's steering ---


def test_the_user_pauses_and_resumes_the_passes(hosted: Hosted) -> None:
    task = hosted.watched()
    hosted.turn(task, "idle")
    hosted.sweep()
    paused = hosted.steer("pause")
    assert (paused["state"], paused["paused_at"], paused["next_at"]) == ("paused", hosted.crew.later(), None)
    assert (paused["open"], paused["holder"], paused["events"]) == (None, None, 1)
    assert hosted.steer("pause")["paused_at"] == paused["paused_at"]  # a repeat changes nothing
    assert hosted.sweep(60) == 0
    assert hosted.crew.main.claim("take", seconds=600)[0] == 200  # another orchestrator may run them meanwhile
    assert hosted.crew.main.claim("release")[0] == 200
    assert hosted.steer("resume")["state"] == "scheduled"
    assert hosted.sweep() == 1
    assert task in hosted.passed()["text"]
    assert hosted.steps() == ["ordered", "cancelled", "paused", "resumed", "ordered", "delivered"]


def test_a_pause_keeps_the_claim_until_the_running_pass_ends(hosted: Hosted) -> None:
    """The session works on, so another orchestrator that took the claim would run passes next to it."""
    hosted.sweep()
    hosted.passed()
    hosted.state("working")
    assert hosted.steer("pause")["holder"] == hosted.crew.hosted.holder
    assert refusal(hosted.crew.main.claim("take"))[1] == "claim_held"
    assert hosted.sweep(40) == 0
    assert hosted.crew.main.read()["claim"]["expires_at"] == hosted.crew.later(minutes=45)
    hosted.rest()
    assert hosted.sweep() == 0
    assert (hosted.seen()["state"], hosted.seen()["holder"]) == ("paused", None)
    assert hosted.crew.main.claim("take")[0] == 200


def test_every_orchestrator_of_the_user_steers_them_and_a_session_is_refused(hosted: Hosted) -> None:
    crew = hosted.crew
    for caller in (crew.main, crew.hosted, crew.unnamed, crew.person):
        assert caller.send("GET", PASSES)[0] == 200
        assert caller.send("POST", PASSES, {"action": "resume"})[0] == 200
    for call in (crew.session.send("GET", PASSES), crew.session.send("POST", PASSES, {"action": "pause"})):
        assert (call[0], call[1]["error"]) == (403, "mode_needs_instruction")
    assert hosted.seen()["paused_at"] is None
    for body in ({}, {"action": "stop"}, {"action": "pause", "user": crew.user}):
        assert crew.person.send("POST", PASSES, body, contract=False)[0] == 400


def test_without_a_hosted_orchestrator_there_is_nothing_to_steer(crew: Crew) -> None:
    status, seen = crew.person.send("GET", PASSES)
    assert (status, seen["state"], seen["next_at"], seen["last"]) == (200, "none", None, None)
    assert refusal(crew.person.send("POST", PASSES, {"action": "pause"}))[:2] == (409, "no_orchestrator")


# --- the job ---


def test_one_user_s_failure_or_a_held_audit_lock_stops_no_sweep(
    hosted: Hosted, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    for error in (AuditHeld(), RuntimeError("broken")):

        def fails(*_args: Any, error: Exception = error) -> None:
            raise error

        with monkeypatch.context() as patched:
            patched.setattr(passes, "step", fails)
            assert hosted.sweep() == 0
    assert [record.getMessage() for record in caplog.records if "orchestration.sweep" in record.getMessage()] == [
        f"orchestration.sweep user={hosted.user} failed"
    ]
    assert hosted.sweep() == 1  # looked at again


def test_a_sweep_reads_the_users_page_by_page_and_goes_on_where_it_stopped(
    hosted: Hosted, monkeypatch: pytest.MonkeyPatch
) -> None:
    users = [hosted.user, *(UUID(uuid7()) for _ in range(4))]
    for user in users[1:]:
        hosted.desk.execute(
            "INSERT INTO hub.hosted_orchestrator_task (task_id, user_id, created_at, number) VALUES (%s, %s, now(), 1)",
            hosted.crew.task(),
            user,
        )
        hosted.watch_resting(user)
    looked: list[UUID] = []
    monkeypatch.setattr(passes, "PAGE", 2)
    monkeypatch.setattr(jobs, "SWEEP_LIMIT", 3)
    monkeypatch.setattr(passes, "step", lambda _connection, user, _now: looked.append(user))
    hosted.sweep()
    assert looked == sorted(users)[:4]  # the page that reaches the bound is decided to its end
    context: Any = type("Context", (), {"pool": hosted.hub.pool, "clock": hosted.hub.clock})()
    jobs.sweep(context)
    assert looked == sorted(users)
    assert jobs._after[0] == jobs.FIRST


def test_the_look_at_the_users_runs_without_jit(hosted: Hosted) -> None:
    """Its estimate lies close to the server's threshold, and compiling takes longer than the look (`passes.NO_JIT`)."""
    with transaction(hosted.hub.pool) as connection:
        passes.candidates(connection, hosted.hub.clock(), jobs.FIRST)
        assert connection.execute("SHOW jit").fetchone() == ("off",)
