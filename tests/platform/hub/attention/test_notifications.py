"""U-HUB-attention (notifications): `task.attention` once per occasion to the task owner, workgroup-wide causes once
per owner, workgroup and reason while unread, a further occasion of a task only once the previous notification of
that task was read, nothing for a stuck failed task (`task.failed` covers it), no `task.failed` for a failed task that
needs a decision other than an open question, and no `task.idle` for a task that needs a decision or whose next
instruction still waits for the device (03-api.md section 4.9, ADR-076 section 5 and addendum 2026-12-14; KOR-39)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub import signals as hub_signals
from agent_hub.attention import signals as attention_signals
from agent_hub.attention import store
from agent_hub.attention.derive import PROMPT_WAITS, QUIET_WAITS, RESULT_UNREAD, UNPROVEN
from agent_hub.notifications import rules, signals
from agent_hub.sessions.work import RETRY_STARTS
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.attention.support import Situation
from tests.platform.hub.attention.test_pulls import Pulls
from tests.platform.hub.attention.test_standstill import _gone, _prompted
from tests.platform.hub.operations.test_task_delivered import checked
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.test_queue import announce

pytestmark = pytest.mark.usefixtures("bound")


def _notifications(situation: Situation, kind: str = rules.TASK_ATTENTION) -> list[tuple[Any, ...]]:
    signals.wait()
    return list(
        situation.desk.rows(
            "SELECT recipient_id::text, wg_id::text, task_id::text, ref FROM hub.notification WHERE kind = %s"
            " ORDER BY created_at, id",
            kind,
        )
    )


def test_a_question_notifies_the_owner_once_and_no_idle_notification(
    situation: Situation, published: MemoryPublisher
) -> None:
    task, session = situation.working()
    situation.hub.clock.advance(30)  # long enough working for a task.idle
    situation.ask(session)
    situation.step(session, "idle")
    record = situation.record(task)
    assert record is not None
    expected = [(situation.scene.writer.id, situation.desk.wg, task, f"needs_decision:question:{record.seq}")]
    assert _notifications(situation) == expected
    assert _notifications(situation, rules.TASK_IDLE) == []
    sent = [item.data for item in published.items() if item.frame == "notification"]
    assert [data["kind"] for data in sent] == [rules.TASK_ATTENTION]
    ids: dict[str, UUID | int | str] = {
        "task_id": UUID(task),
        "org_id": UUID(situation.desk.org),
        "wg_id": UUID(situation.desk.wg),
        "owner_id": UUID(situation.scene.writer.id),
        "category": "needs_decision",
        "reason": "question",
        "seq": record.seq,
        "task_state": "idle",
    }
    hub_signals.emit("task.attention", **ids)  # the same occasion again
    assert _notifications(situation) == expected
    situation.ask(session, "human.approval")  # a new occasion, but the first notification is still unread
    assert _notifications(situation) == expected
    situation.desk.execute("UPDATE hub.notification SET read_at = now() WHERE kind = %s", rules.TASK_ATTENTION)
    situation.ask(session, "human.question")  # read: the next occasion notifies again
    assert [row[3] for row in _notifications(situation)] == [
        expected[0][3],
        f"needs_decision:question:{record.seq + 2}",
    ]


def test_a_held_send_notifies_the_person_who_confirms_it_and_not_the_owner(situation: Situation) -> None:
    """ADR-4759: `needs_decision/confirmation` waits for the person its ref names, who need not own the task."""
    owner, person, wg = situation.scene.writer, situation.scene.reader, situation.desk.wg
    task = situation.insert_task(wg, owner.id, state="idle")
    situation.insert_record(task, wg, owner.id, ("needs_decision", "confirmation"), situation.hub.clock())
    situation.desk.execute(
        "UPDATE hub.task_attention SET ref_kind = 'user', ref_id = %s WHERE task_id = %s", person.id, task
    )
    record = situation.record(task)
    assert record is not None
    hub_signals.emit(
        "task.attention",
        task_id=UUID(task),
        org_id=UUID(situation.desk.org),
        wg_id=UUID(wg),
        owner_id=UUID(owner.id),
        category="needs_decision",
        reason="confirmation",
        seq=record.seq,
        task_state="pending",
    )
    assert _notifications(situation) == [(person.id, wg, task, f"needs_decision:confirmation:{record.seq}")]
    # the list "waits for me" and its counter follow the same person
    path = f"/v1/orgs/{situation.desk.org}/attention"
    for actor, listed in ((person, [task]), (owner, [])):
        found = actor.browser.get(path, params={"category": "needs_decision", "mine": "1"})
        assert found.status_code == 200, found.text
        assert [item["task"]["task_id"] for item in found.json()["items"]] == listed


def test_an_idle_task_without_a_decision_still_notifies_idle(situation: Situation) -> None:
    task, session = situation.working()
    situation.hub.clock.advance(30)
    situation.step(session, "idle")
    assert [row[2] for row in _notifications(situation, rules.TASK_IDLE)] == [task]
    assert _notifications(situation) == []


@pytest.mark.parametrize("wait", sorted(QUIET_WAITS))
def test_an_idle_task_that_waits_is_not_told_as_done(situation: Situation, wait: tuple[str, str]) -> None:
    """ADR-4783: a wait that ends by itself notifies nobody, neither as an occasion nor as a finished task."""
    task, session = situation.working()
    situation.hub.clock.advance(30)
    situation.step(session, "idle")
    assert len(_notifications(situation, rules.TASK_IDLE)) == 1  # the same turn without a wait is told

    def told(category: str, reason: str) -> list[str]:
        situation.desk.execute("DELETE FROM hub.notification")
        situation.desk.execute(
            "UPDATE hub.task_attention SET category = %s, reason = %s WHERE task_id = %s", category, reason, task
        )
        with situation.hub.pool.connection() as connection, connection.transaction():
            return [found.kind for found in rules.task_rule(connection, UUID(task), "idle", situation.hub.clock)]

    assert told(*wait) == []
    assert told("done", "idle") == [rules.TASK_IDLE]


def test_a_turn_that_ends_in_a_wait_for_github_is_not_told_as_done(situation: Situation) -> None:
    """ADR-4783: the way through the signals, from the end of a turn beside an operation that waits for GitHub."""
    task, session = situation.working()
    until = situation.hub.clock() + timedelta(minutes=20)
    situation.desk.execute("UPDATE hub.session SET github_wait_until = %s WHERE id = %s", until, session)
    situation.hub.clock.advance(30)
    situation.step(session, "idle")
    assert situation.kind(task) == ("pending", "github_wait")
    assert _notifications(situation, rules.TASK_IDLE) == []
    assert _notifications(situation) == []


def _ends_in_a_retry(situation: Situation) -> tuple[str, str]:
    """A turn of 30 s ends in the wait for its continuation (`blocked/model_retry`): nobody is told."""
    task, session = situation.working()
    until = situation.hub.clock() + timedelta(minutes=20)
    situation.desk.execute("UPDATE hub.session SET retry_wait_until = %s WHERE id = %s", until, session)
    situation.hub.clock.advance(30)
    situation.step(session, "idle")
    assert situation.kind(task) == ("blocked", "model_retry")
    assert _notifications(situation, rules.TASK_IDLE) == []
    return task, session


def test_a_wait_that_ends_without_a_turn_tells_the_end_of_the_turn_before_it(situation: Situation) -> None:
    """ADR-4783: the state of the task does not change with the end of the wait, its record does. The wait is longer
    than the rest after which the hub judges the end of a turn (ADR-4681 section 7), so the guest checked this one."""
    task, session = _ends_in_a_retry(situation)
    assert checked(situation.ops, session) == "ok"
    situation.hub.clock.advance(20 * 60 + RETRY_STARTS.total_seconds())
    assert attention_signals.follow_times(situation.hub.app.state.hub) == 1
    assert situation.kind(task) == ("done", "idle")
    assert [row[2] for row in _notifications(situation, rules.TASK_IDLE)] == [task]
    situation.refresh(task)
    hub_signals.emit(store.RESTED, task_id=UUID(task))
    assert len(_notifications(situation, rules.TASK_IDLE)) == 1  # once


def test_a_wait_that_ends_beside_an_open_pull_request_tells_the_end_as_well(situation: Situation) -> None:
    """Red before: the record became `done/pull_*`, which no signal named, and the owner never heard of the end."""
    task, session = _ends_in_a_retry(situation)
    kept = Pulls(situation)
    kept.task, kept.session = task, session
    kept.pull(1, draft=True)
    situation.hub.clock.advance(20 * 60 + RETRY_STARTS.total_seconds())
    assert attention_signals.follow_times(situation.hub.app.state.hub) == 1
    assert situation.kind(task) == ("done", "pull_draft")
    assert [row[2] for row in _notifications(situation, rules.TASK_IDLE)] == [task]


def _prompted_in_a_long_turn(situation: Situation) -> tuple[str, str, str]:
    """A turn of more than 30 s in which its owner sent a further prompt: the task, its session and that prompt."""
    announce(situation.desk, situation.scene.device)
    task, session = situation.working()
    situation.hub.clock.advance(30)
    event, _at = _prompted(situation, task)
    return task, session, event


@pytest.mark.parametrize("by", ["withdrawal", "refusal"])
def test_a_long_turn_is_told_only_once_the_prompt_behind_it_is_gone(situation: Situation, by: str) -> None:
    """ADR-4783: an instruction that waits for the device goes on by itself, so the task is not done. Red before: the
    owner was told of the rest while the prompt still waited."""
    task, session, event = _prompted_in_a_long_turn(situation)
    situation.step(session, "idle")
    assert situation.kind(task) == PROMPT_WAITS
    assert _notifications(situation, rules.TASK_IDLE) == []
    hub_signals.emit("task.state", task_id=UUID(task), state="idle")  # a late signal of the same rest
    assert _notifications(situation, rules.TASK_IDLE) == []
    _gone(situation, task, session, event, by)
    assert situation.kind(task) == ("done", "idle")
    assert [row[2] for row in _notifications(situation, rules.TASK_IDLE)] == [task]
    hub_signals.emit(store.RESTED, task_id=UUID(task))
    assert len(_notifications(situation, rules.TASK_IDLE)) == 1  # once


def test_the_turn_of_a_prompt_that_waited_tells_the_long_one_before_it(situation: Situation) -> None:
    """What the waiting prompt held back is not lost when its own turn is a short one."""
    task, session, _event = _prompted_in_a_long_turn(situation)
    situation.step(session, "idle")
    situation.step(session, "working")  # takes the prompt
    assert _notifications(situation, rules.TASK_IDLE) == []
    situation.step(session, "idle")  # after one second
    assert situation.kind(task) == ("done", "idle")
    assert [row[2] for row in _notifications(situation, rules.TASK_IDLE)] == [task]


def test_a_prompt_that_goes_without_a_turn_tells_the_end_a_wait_held_back(situation: Situation) -> None:
    """ADR-4783: a prompt that came in the turn may still wait when the wait ends, which is no rest yet. Once it was
    withdrawn the task rests, and the end of its turn is told."""
    task, session, event = _prompted_in_a_long_turn(situation)
    until = situation.hub.clock() + timedelta(minutes=20)
    situation.desk.execute("UPDATE hub.session SET retry_wait_until = %s WHERE id = %s", until, session)
    situation.step(session, "idle")
    assert situation.kind(task) == ("blocked", "model_retry")
    assert checked(situation.ops, session) == "ok"
    situation.hub.clock.advance(20 * 60 + RETRY_STARTS.total_seconds())
    assert attention_signals.follow_times(situation.hub.app.state.hub) == 1
    assert situation.kind(task) == PROMPT_WAITS
    assert _notifications(situation, rules.TASK_IDLE) == []
    _gone(situation, task, session, event, "withdrawal")
    assert situation.kind(task) == ("done", "idle")
    assert [row[2] for row in _notifications(situation, rules.TASK_IDLE)] == [task]


def _told_at_rest(situation: Situation, task: str, record: tuple[str, str] = ("done", "idle")) -> list[str]:
    """Whom the rule tells of the idle task once its wait is over and its record is `record`."""
    situation.desk.execute("UPDATE hub.task_attention SET category = %s, reason = %s WHERE task_id = %s", *record, task)
    situation.desk.execute("UPDATE hub.session SET retry_wait_until = NULL WHERE task_id = %s", task)
    with situation.hub.pool.connection() as connection, connection.transaction():
        told = rules.task_rule(connection, UUID(task), "idle", situation.hub.clock)
    return [str(found.recipient_id) for found in told]


@pytest.mark.parametrize("reason", sorted(set(UNPROVEN) - {RESULT_UNREAD[1]}))
def test_an_end_the_hub_cannot_prove_is_told_after_the_wait(situation: Situation, reason: str) -> None:
    """ADR-4681: such a record starts no notice of its own, so it holds none back of a turn nobody was told of."""
    task, _session = _ends_in_a_retry(situation)
    assert _told_at_rest(situation, task, ("blocked", reason)) == [situation.scene.writer.id]


def test_a_wait_that_ends_after_a_person_wrote_tells_nobody(situation: Situation) -> None:
    """Red before: only the end of a shorter turn asked whether a person wrote since."""
    task, _session = _ends_in_a_retry(situation)
    situation.prompt(task)
    assert _told_at_rest(situation, task) == []


def test_an_end_told_to_an_earlier_owner_is_not_told_again(situation: Situation) -> None:
    """Red before: both looks asked for a notice to the present owner alone."""
    task, session = _ends_in_a_retry(situation)
    assert _told_at_rest(situation, task) == [situation.scene.writer.id]
    situation.desk.execute("UPDATE hub.task SET owner_id = %s WHERE id = %s", situation.scene.reader.id, task)
    assert _told_at_rest(situation, task) == []
    situation.step(session, "working")
    situation.step(session, "idle")  # a short turn
    assert _told_at_rest(situation, task) == []
    assert [row[0] for row in _notifications(situation, rules.TASK_IDLE)] == [situation.scene.writer.id]


def test_a_short_turn_after_a_wait_tells_what_the_wait_held_back(situation: Situation) -> None:
    task, session = _ends_in_a_retry(situation)
    situation.step(session, "working")  # the continuation, which ends the wait
    situation.step(session, "idle")  # after one second
    assert situation.kind(task) == ("done", "idle")
    assert [row[2] for row in _notifications(situation, rules.TASK_IDLE)] == [task]
    situation.step(session, "working")
    situation.step(session, "idle")
    assert len(_notifications(situation, rules.TASK_IDLE)) == 1  # nothing was held back since


def test_a_short_answer_to_a_person_after_a_wait_is_not_told(situation: Situation) -> None:
    """The person wrote after the long turn and reads the answer: as every short turn, it tells nobody."""
    task, session = _ends_in_a_retry(situation)
    situation.prompt(task)
    situation.step(session, "working")
    situation.step(session, "idle")
    assert _notifications(situation, rules.TASK_IDLE) == []


def test_a_failed_task_notifies_once_either_failed_or_needing_a_decision(situation: Situation) -> None:
    stuck, stuck_session = situation.working()
    # a failure of the session's own work: one of the platform gets its automatic next attempt first (HOT-51)
    situation.step(stuck_session, "failed", "oom")
    assert situation.kind(stuck) == ("blocked", "session_failed")
    credit, credit_session = situation.working()
    situation.step(credit_session, "failed", "budget_exceeded")
    record = situation.record(credit)
    assert record is not None
    assert _notifications(situation) == [
        (situation.scene.writer.id, situation.desk.wg, credit, f"needs_decision:credit_empty:{record.seq}")
    ]
    assert [row[2] for row in _notifications(situation, rules.TASK_FAILED)] == [stuck]


def test_a_failed_task_with_an_open_question_still_notifies_the_failure(situation: Situation) -> None:
    """Review 1 of #1229 (ADR-076 addendum 2026-12-14): the record keeps the question after the failure, and the owner,
    told of the question when it opened, still learns that the session failed."""
    task, session = situation.working()
    situation.ask(session)
    situation.step(session, "idle")
    record = situation.record(task)
    assert record is not None
    situation.step(session, "failed", "oom")
    assert situation.kind(task) == ("needs_decision", "question")
    assert _notifications(situation) == [
        (situation.scene.writer.id, situation.desk.wg, task, f"needs_decision:question:{record.seq}")
    ]
    assert [row[2] for row in _notifications(situation, rules.TASK_FAILED)] == [task]


@pytest.mark.parametrize("below", ["nothing", "subagent"])
def test_a_resting_task_shows_the_open_question_of_its_failed_session(situation: Situation, below: str) -> None:
    """Both addenda of 2026-12-14 to ADR-076 together (#1198 and #1229): the main session asked, ended its turn, its VM
    stopped (`suspended` `device_restart`) and the guest reported its agent gone (`agent_exited`). With nothing open
    below it the task rests (`idle`) and its record shows the question (rule 3a); the task did not fail, so the owner
    has the question's `task.attention` and neither `task.failed` nor `task.idle`. With a subagent still at work below
    it the hub starts the main session again with its last instruction (ADR-371 addendum of 2026-12-22, task 01a29fc0):
    the task is `scheduling`, also once the child ended, its record still shows the question and no `task.failed` is
    sent."""
    task, session = situation.started()
    situation.desk.walk(session, "vm_assigning", "prompt_delivering", "working")
    situation.hub.clock.advance(30)  # long enough working for a task.idle
    question = situation.ask(session)
    child = new_id()
    if below == "subagent":
        situation.desk.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth,"
            " state, agent_kind, created_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, id, 1,"
            " 'vm_assigning', agent_kind, created_at FROM hub.session WHERE id = %s",
            child,
            session,
        )
        situation.desk.walk(child, "prompt_delivering", "working")
    situation.step(session, "idle")
    asked = situation.record(task)
    assert asked is not None
    situation.step(session, "suspended", "device_restart")
    situation.step(session, "failed", "agent_exited")
    if below == "subagent":
        situation.step(child, "failed", "agent_exited")
    state = situation.desk.rows("SELECT state FROM hub.task WHERE id = %s", task)[0][0]
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.ref_id, record.seq) == (("needs_decision", "question"), question, asked.seq)
    assert _notifications(situation) == [
        (situation.scene.writer.id, situation.desk.wg, task, f"needs_decision:question:{asked.seq}")
    ]
    assert _notifications(situation, rules.TASK_IDLE) == []
    failed = [row[2] for row in _notifications(situation, rules.TASK_FAILED)]
    if below == "nothing":
        assert (state, failed) == ("idle", [])
    else:
        assert (state, failed) == ("scheduling", [])


def test_workgroup_wide_causes_notify_once_while_unread(situation: Situation) -> None:
    situation.desk.offline(situation.scene.device)
    first = situation.desk.create(situation.scene.writer).json()["task"]["task_id"]
    second = situation.desk.create(situation.scene.writer).json()["task"]["task_id"]
    assert situation.kind(first) == situation.kind(second) == ("blocked", "device_unreachable")
    found = _notifications(situation)
    assert found == [(situation.scene.writer.id, situation.desk.wg, first, "blocked:device_unreachable:wg")]
    situation.desk.execute("UPDATE hub.notification SET read_at = now() WHERE kind = %s", rules.TASK_ATTENTION)
    third = situation.desk.create(situation.scene.writer).json()["task"]["task_id"]
    assert sorted(row[2] for row in _notifications(situation)) == sorted([first, third])


def test_no_notification_when_the_owner_lost_the_workgroup_or_the_occasion_passed(situation: Situation) -> None:
    task, session = situation.working()
    situation.ask(session)
    situation.step(session, "idle")
    record = situation.record(task)
    assert record is not None
    assert len(_notifications(situation)) == 1
    situation.desk.execute("DELETE FROM hub.notification")
    occasion = rules.Occasion(UUID(task), "needs_decision", "question", record.seq + 5, "idle")
    with situation.hub.pool.connection() as connection:
        assert rules.attention_rule(connection, occasion, situation.hub.clock) == []  # not the current occasion
    situation.desk.execute(
        "UPDATE hub.wg_access SET revoked_seq = granted_seq + 1 WHERE wg_id = %s AND user_id = %s",
        situation.desk.wg,
        situation.scene.writer.id,
    )
    current = rules.Occasion(UUID(task), "needs_decision", "question", record.seq, "idle")
    with situation.hub.pool.connection() as connection:
        assert rules.attention_rule(connection, current, situation.hub.clock) == []
