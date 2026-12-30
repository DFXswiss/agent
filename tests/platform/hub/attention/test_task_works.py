"""U-HUB-tasks (ADR-4581): a task is `idle` only when nothing of it works - a subagent on its way to work and a running
operation of a live session keep it `working` after its main session ended its turn - and a turn the model provider
refused is the reason of the session and of its idle task, with the time of the stop, until that session works again.
The task row, its attention record and the state word the clients show are read after every writer's own transaction:
session transitions, the registration of an operation, its reported steps and the expiry job."""

from __future__ import annotations

from agent_hub.attention.derive import STOP_REPORT_WAIT, agent_state
from agent_hub.operations import jobs as operation_jobs
from tests.platform.hub.attention.support import Situation


def _state(situation: Situation, task: str) -> tuple[str, str | None]:
    return tuple(situation.desk.rows("SELECT state, state_reason FROM hub.task WHERE id = %s", task)[0])


def _word(situation: Situation, task: str) -> str:
    kind = situation.kind(task)
    assert kind is not None
    return agent_state(*kind)


def test_a_task_with_a_working_subagent_and_an_ended_main_session_is_not_idle(situation: Situation) -> None:
    task, session = situation.working()
    situation.hub.clock.advance(1)
    operation, answer = situation.ops.decide(session, "subagent.request", dedupe="helper")
    child = answer["child_session_id"]
    situation.scene.sessions[child] = (task, situation.desk.wg)
    situation.ops.finish(operation)
    # the main session ends its turn while its subagent has not begun to work: the task works on
    situation.step(session, "idle")
    assert _state(situation, task) == ("working", None)
    assert situation.kind(task) == ("working", "subagents")
    situation.step(child, "working")
    assert _state(situation, task) == ("working", None)
    assert (situation.kind(task), _word(situation, task)) == (("working", "subagents"), "working")
    # the subagent's turn ended and nothing of the task runs any more: only now it is idle
    situation.step(child, "idle")
    assert _state(situation, task) == ("idle", None)
    assert (situation.kind(task), _word(situation, task)) == (("done", "idle"), "result")


def test_a_running_operation_of_a_resting_session_keeps_the_task_working(situation: Situation) -> None:
    task, session = situation.working()
    situation.hub.clock.advance(1)
    operation, _answer = situation.ops.decide(session, "github.comment")
    situation.ops.step(operation, "executing")
    situation.step(session, "idle")  # the turn ended, the operation's end wakes the session
    assert _state(situation, task) == ("working", None)
    assert (situation.kind(task), _word(situation, task)) == (("working", "operation"), "working")
    situation.ops.finish(operation)  # the reported step settles the task in its own transaction
    assert _state(situation, task) == ("idle", None)
    assert situation.kind(task) == ("done", "idle")
    # an operation registered while the session rests makes the task work again, and its expiry ends that
    waiting, _answer = situation.ops.decide(session, "github.comment")
    assert _state(situation, task) == ("working", None)
    assert situation.kind(task) == ("working", "operation")
    situation.hub.clock.advance(31 * 60)
    assert operation_jobs.expire(situation.hub.app.state.hub) == 1
    assert situation.ops.state(waiting) == "expired"
    assert _state(situation, task) == ("idle", None)
    assert situation.kind(task) == ("done", "idle")


def test_an_operation_of_an_ended_session_wakes_nobody(situation: Situation) -> None:
    task, session = situation.working()
    situation.hub.clock.advance(1)
    situation.ops.decide(session, "github.comment")
    situation.step(session, "stopped")
    assert _state(situation, task) == ("idle", None)


def test_a_stop_by_the_model_provider_carries_its_reason_and_its_time(situation: Situation) -> None:
    task, session = situation.working()
    situation.hub.clock.advance(60)
    situation.step(session, "idle", "model_rate_limit")
    stopped = situation.hub.clock()
    assert _state(situation, task) == ("idle", "model_rate_limit")
    assert situation.desk.rows("SELECT state, state_reason FROM hub.session WHERE id = %s", session) == [
        ("idle", "model_rate_limit")
    ]
    # the runner reports its continuation in a later item: until that report is due the turn counts as continued
    waiting = situation.record(task)
    assert waiting is not None
    assert (waiting.kind, _word(situation, task)) == (("working", "model_retry"), "paused")
    assert situation.desk.rows("SELECT wait_until FROM hub.task_attention WHERE task_id = %s", task) == [
        (stopped + STOP_REPORT_WAIT,)
    ]
    assert situation.desk.rows("SELECT state_at FROM hub.task WHERE id = %s", task) == [(stopped,)]
    # no continuation was reported: a pause and a resume without a turn do not end the stop, and the task keeps its
    # reason and the time of the stop
    situation.hub.clock.advance(600)
    situation.step(session, "suspended")
    assert _state(situation, task) == ("idle", "model_rate_limit")
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.ref_kind, record.ref_id) == (("blocked", "model_refused"), "session", session)
    assert _word(situation, task) == "failed"
    situation.step(session, "resuming", "platform_wake")
    assert _state(situation, task) == ("starting", None)
    situation.step(session, "idle")
    assert _state(situation, task) == ("idle", "model_rate_limit")
    assert situation.kind(task) == ("blocked", "model_refused")
    assert situation.desk.rows("SELECT state_at FROM hub.task WHERE id = %s", task) == [(stopped,)]
    # the next turn ends it, and a turn that ends normally leaves a plain idle task
    situation.step(session, "working")
    assert _state(situation, task) == ("working", None)
    situation.step(session, "idle")
    assert _state(situation, task) == ("idle", None)
    assert (situation.kind(task), _word(situation, task)) == (("done", "idle"), "result")


def test_a_stop_of_a_subagent_is_the_reason_of_its_idle_task(situation: Situation) -> None:
    task, session = situation.working()
    situation.hub.clock.advance(1)
    operation, answer = situation.ops.decide(session, "subagent.request", dedupe="helper")
    child = answer["child_session_id"]
    situation.scene.sessions[child] = (task, situation.desk.wg)
    situation.ops.finish(operation)
    situation.step(child, "working")
    situation.step(session, "idle")
    # a billing refusal is never continued: the record names the stop at once
    situation.step(child, "idle", "model_billing_error")
    assert _state(situation, task) == ("idle", "model_billing_error")
    assert situation.kind(task) == ("blocked", "model_refused")
    situation.step(child, "stopped")  # an ended session holds no stop
    assert _state(situation, task) == ("idle", None)
