"""U-HUB-attention (ADR-4686, KONZEPT E-106): while a due continuation of a refused turn is held behind the answer of
another session on its access, the task goes on saying that it waits and until when; nobody is notified, and the hub
plans no second continuation. Only a device that stays silent past the bound ends that. Against a real PostgreSQL."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.attention import jobs as attention_jobs
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.models import moves
from agent_hub.notifications import rules
from agent_hub.notifications import signals as notification_signals
from agent_hub.sessions import model_wake
from agent_hub.sessions.derive import RETRY_STARTS_S
from tests.platform.hub.attention.support import Situation
from tests.platform.hub.outbox.support import item

RATE = "model_rate_limit"
WAITS = ("blocked", "model_retry")


@pytest.fixture(autouse=True)
def _first_page() -> None:
    model_wake._Cursor.last = model_wake._FIRST


def _refused(situation: Situation, child: bool) -> tuple[str, str]:
    """A task and its session the provider refused just now: the main session, or a subagent of an idle one."""
    task, session = situation.working()
    if child:
        operation, answer = situation.ops.decide(session, "subagent.request", dedupe="helper")
        helper = str(answer["child_session_id"])
        situation.scene.sessions[helper] = (task, situation.desk.wg)
        situation.ops.finish(operation)
        situation.step(helper, "working")
        situation.step(session, "idle")
        session = helper
    situation.step(session, "idle", RATE)
    return task, session


def _report(situation: Situation, session: str, until: datetime | None) -> None:
    """The runner's item `session_wait` with the cause `model_retry`."""
    box = situation.ops.outbox
    body = {
        "session_id": session,
        "wait_until": None if until is None else format_time(until),
        "dfx_choice": False,
        "cause": "model_retry",
        "at": box.now(),
    }
    seq = box.position() + 1
    assert box.statuses(item(seq, "session_wait", body)) == [(seq, "ok", None)]


def _look(situation: Situation) -> None:
    """One pass of the two jobs that look at a waiting task; the hub continues nothing."""
    assert model_wake.run(situation.hub.app.state.hub) == {}
    attention_jobs.recheck(situation.hub.app.state.hub)


def _until(situation: Situation, when: datetime) -> None:
    situation.hub.clock.advance((when - situation.hub.clock()).total_seconds())


def _told(situation: Situation) -> list[Any]:
    notification_signals.wait()
    return list(situation.desk.rows("SELECT ref FROM hub.notification WHERE kind = %s", rules.TASK_ATTENTION))


def _answer(situation: Situation, task: str) -> dict[str, Any]:
    response = situation.scene.writer.browser.get(f"/v1/tasks/{task}")
    assert response.status_code == 200, response.text
    return dict(response.json())


@pytest.mark.parametrize("child", [False, True])
def test_a_held_continuation_of_the_runner_stays_a_wait_that_ends_by_itself(
    situation: Situation, bound: None, child: bool
) -> None:
    del bound
    task, session = _refused(situation, child)
    stopped = situation.hub.clock()
    due = stopped + timedelta(seconds=30)
    _report(situation, session, due)
    _until(situation, due)
    _look(situation)
    assert situation.kind(task) == WAITS  # due at this moment
    ends = due + timedelta(minutes=15)
    _report(situation, session, ends)  # held at the runner's next look
    while situation.hub.clock() < ends - timedelta(seconds=60):
        _look(situation)
        record = situation.record(task)
        assert record is not None
        assert (record.kind, record.since) == (WAITS, stopped)
        assert _answer(situation, task)["retry_at"] == format_time(ends)
        situation.hub.clock.advance(60)
    _until(situation, ends)
    _report(situation, session, None)  # handed over
    _look(situation)
    assert situation.kind(task) == WAITS
    situation.step(session, "working", "platform_prompt")
    assert situation.kind(task) == ("working", "subagents" if child else "working")
    assert _told(situation) == []
    assert situation.desk.rows("SELECT count(*) FROM hub.model_wake") == [(0,)]


@pytest.mark.parametrize("child", [False, True])
def test_a_device_silent_past_the_bound_no_longer_counts_as_continuing(situation: Situation, child: bool) -> None:
    task, session = _refused(situation, child)
    due = situation.hub.clock() + timedelta(minutes=5)
    _report(situation, session, due)
    _until(situation, due + timedelta(seconds=RETRY_STARTS_S - 1))
    attention_jobs.recheck(situation.hub.app.state.hub)
    assert situation.kind(task) == WAITS
    situation.hub.clock.advance(1)
    attention_jobs.recheck(situation.hub.app.state.hub)
    assert situation.kind(task) == ("needs_decision", "model_refused")
    assert _answer(situation, task)["retry_at"] is None


def test_the_end_of_an_access_wait_starts_the_continuation(situation: Situation) -> None:
    """The order names an access again: the runner continues the refused turn now, and the hub plans nothing beside it."""
    task, session = _refused(situation, False)
    now = situation.hub.clock()

    def waits(until: datetime | None) -> list[Any]:
        with transaction(situation.hub.pool) as connection:
            assert moves.wait(connection, UUID(session), until, False, situation.hub.clock())
        situation.refresh(task)
        return list(situation.desk.rows("SELECT retry_wait_until FROM hub.session WHERE id = %s", session))

    assert waits(now + timedelta(hours=2)) == [(None,)]
    assert situation.kind(task) == ("blocked", "quota_wait")
    situation.hub.clock.advance(7200)
    assert waits(None) == [(situation.hub.clock(),)]
    assert situation.kind(task) == WAITS
    _look(situation)
    # a session no refusal stopped keeps nothing
    situation.step(session, "working")
    situation.step(session, "idle")
    assert waits(situation.hub.clock() + timedelta(hours=1)) == [(None,)]
    assert waits(None) == [(None,)]
