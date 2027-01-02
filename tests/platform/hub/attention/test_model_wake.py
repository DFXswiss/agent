"""U-HUB-sessions (ADR-4686): the hub continues a main session the model provider refused when no runner does -
once per stop, by the one schedule with its spread, through the notices of its device, until the bound names it for a
person - and leaves alone what a runner, a person or an order holds. Against a real PostgreSQL."""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.attention import jobs as attention_jobs
from agent_hub.attention import pulls as attention_pulls
from agent_hub.audit.chain import BRIEF_WAIT, AuditRow, append_audit
from agent_hub.db.pool import transaction
from agent_hub.models import jobs, refusals, refused_login
from agent_hub.notices import model_wake as notices
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.notifications import rules
from agent_hub.notifications import signals as notification_signals
from agent_hub.operations import jobs as operation_jobs
from agent_hub.sessions import model_wake, prompts
from agent_hub.sessions.taskstate import lock_task
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.attention.support import Situation, attention_frames
from tests.platform.hub.attention.test_pulls import HEAD, Pulls
from tests.platform.hub.held_lock import brief, held
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows

RATE, OVERLOAD, LOGIN = "model_rate_limit", "model_overloaded", "model_authentication_failed"


@pytest.fixture(autouse=True)
def _first_page() -> Iterator[None]:
    """Every test starts the jobs at the first task (the positions are the process's own)."""
    model_wake._Cursor.last = model_wake._Look.after = model_wake._FIRST
    yield
    model_wake._Cursor.last = model_wake._Look.after = model_wake._FIRST
    model_wake._Look.again = False
    model_wake.WOKEN.clear()


def _run(situation: Situation) -> dict[str, int]:
    return model_wake.run(situation.hub.app.state.hub)


def _refused(situation: Situation, reason: str = RATE) -> tuple[str, str]:
    """A task whose main session's turn the provider refused just now."""
    task, session = situation.working()
    situation.step(session, "idle", reason)
    return task, session


def _wakes(situation: Situation, session: str) -> list[tuple[Any, ...]]:
    return list(
        situation.desk.rows(
            "SELECT event, reason, attempt, due_at FROM hub.model_wake WHERE session_id = %s ORDER BY at, id", session
        )
    )


def _planned(situation: Situation, session: str) -> datetime:
    """The hub plans the session's continuation once its runner's time passed; when it is due."""
    situation.hub.clock.advance(model_wake.GRACE.total_seconds())
    assert _run(situation) == {"planned": 1}
    due: datetime = _wakes(situation, session)[-1][3]
    return due


def _until(situation: Situation, when: datetime) -> None:
    situation.hub.clock.advance((when - situation.hub.clock()).total_seconds())


def _client(situation: Situation) -> Any:
    return situation.ops.fleet.client(situation.ops.device)


def _notices(situation: Situation) -> list[dict[str, Any]]:
    answer = _client(situation).get("/v1/device/notices")
    assert answer.status_code == 200, answer.text
    return [item for item in answer.json()["notices"] if item["line"] == notices.LINE]


def _post(situation: Situation, key: str, session: str, outcome: str = "delivered") -> Any:
    body = {"kind": "supervision", "outcome": outcome, "session_id": session, "covers": [key]}
    return _client(situation).post(f"/v1/device/notices/{key}", json=body)


def _continued(situation: Situation, session: str) -> None:
    """The due continuation reaches the session, which works again."""
    [notice] = _notices(situation)
    situation.step(session, "working", "platform_prompt")
    assert _post(situation, notice["id"], session).json() == {"state": "delivered"}


def test_the_hub_continues_a_refused_session_once(situation: Situation, published: MemoryPublisher) -> None:
    task, session = _refused(situation)
    stopped = situation.hub.clock()
    assert _run(situation) == {}  # the runner's own time
    due = _planned(situation, session)
    assert timedelta(seconds=600) <= due - stopped < timedelta(seconds=1200)
    assert due - stopped == refusals.wait(UUID(session), stopped, model_wake.RUNNER_FIRST)
    # the task shows that it goes on by itself, and until when
    assert situation.kind(task) == ("blocked", "model_retry")
    assert situation.desk.rows("SELECT wait_until FROM hub.task_attention WHERE task_id = %s", task) == [(due,)]
    assert _run(situation) == {}  # decided once, also after a restart of the hub
    assert _notices(situation) == []
    _until(situation, due)
    assert _run(situation) == {}
    assert str(situation.scene.device.id) in [
        str(item.audience.id) for item in published.items() if item.frame == NOTICE_HINT
    ]
    [notice] = _notices(situation)
    assert (notice["kind"], notice["session_id"], notice["covers"]) == ("supervision", session, [notice["id"]])
    assert notice["text"] == notices.TEXT.format(cause="a rate limit")
    assert _notices(situation) == [notice]  # the same prompt until it is delivered, also after a restart of the runner
    assert _post(situation, notice["id"], session, "held").json() == {"state": "open"}
    assert _post(situation, notice["id"], new_id()).status_code == 404
    situation.step(session, "working", "platform_prompt")
    assert _notices(situation) == []  # its turn began: never handed twice
    for _report in range(2):
        assert _post(situation, notice["id"], session).json() == {"state": "delivered"}
    assert [row[0] for row in _wakes(situation, session)] == ["planned", "delivered"]
    found = [(row[0], row[3]["step"], row[3]["reason"]) for row in audit_rows(situation.desk, model_wake.AUDIT)]
    assert found == [("hub", "planned", RATE), ("device", "delivered", RATE)]


def test_a_person_who_writes_first_ends_the_planned_continuation(situation: Situation) -> None:
    task, session = _refused(situation)
    due = _planned(situation, session)
    situation.step(session, "working")
    assert situation.kind(task) == ("working", "working")  # no longer named as one that waits
    situation.step(session, "idle")
    _until(situation, due)
    assert _run(situation) == {}
    assert _notices(situation) == []
    assert situation.kind(task) == ("done", "idle")


def test_two_passes_at_once_plan_one_continuation(situation: Situation) -> None:
    _task, session = _refused(situation)
    situation.hub.clock.advance(30)
    context, now = situation.hub.app.state.hub, situation.hub.clock()
    with transaction(context.pool) as connection:
        [stop] = model_wake.stops(connection, [UUID(_task)], [RATE], now)
    with ThreadPoolExecutor(2) as workers:
        steps = list(workers.map(lambda _n: model_wake._decide(context, stop, now, 5000), range(2)))
    assert sorted(step or "" for step in steps) == ["", "planned"]
    assert len(_wakes(situation, session)) == 1
    with transaction(context.pool) as connection:
        task = lock_task(connection, UUID(_task))
        assert task is not None
        again = model_wake.Wake(stop, "planned", attempt=1, first_at=stop.at, due_at=now)
        assert model_wake.write(connection, task, again, now) is False
    situation.step(session, "working", "platform_prompt")
    assert model_wake._decide(context, stop, now, 5000) is None  # the task works again


@pytest.mark.parametrize("reason", sorted(set(model_wake.REASONS) - {LOGIN}))
def test_at_the_bound_the_stop_is_named_for_a_person(situation: Situation, reason: str) -> None:
    task, session = _refused(situation, reason)
    situation.hub.clock.advance(model_wake.BOUNDS[reason].total_seconds())
    situation.step(session, "working", "platform_prompt")
    situation.step(session, "idle", reason)  # refused again at once
    situation.hub.clock.advance(30)
    assert _run(situation) == {"exhausted": 1}
    assert _run(situation) == {}
    assert _wakes(situation, session) == [("exhausted", reason, 2, None)]
    situation.hub.clock.advance(60)
    attention_jobs.recheck(situation.hub.app.state.hub)
    assert situation.kind(task) == ("needs_decision", "model_refused")
    # the step that names the stop for a person ends the wait whose time passed as well: the task rests with the class
    # of its stop at once, and the comparison finds nothing left to correct (ADR-4759)
    found = situation.desk.rows("SELECT state, state_reason, waits FROM hub.task WHERE id = %s", task)
    assert found == [("idle", reason, [])]
    assert operation_jobs.settle_lagging(situation.hub.app.state.hub) == 0
    assert situation.kind(task) == ("needs_decision", "model_refused")
    assert audit_rows(situation.desk, model_wake.AUDIT)[-1][3]["step"] == "exhausted"
    assert _notices(situation) == []


def _every_link(task: str) -> Any:
    """What a read of every link of `task` finds its pull requests lack, as `attention_jobs._moved` hands it to the
    pass. That job selects by the record's reason, which another writer changes between the two reads of a pass; here
    the record still names the continuation, so the test reads the links of the task itself."""

    def moved(connection: Any, now: datetime) -> dict[UUID, str]:
        with connection.transaction():
            return attention_pulls.lacks_sent(connection, [UUID(task)], now, every=True)()

    return moved


def test_a_task_whose_pull_requests_moved_is_settled_at_its_time_as_well(
    situation: Situation, published: MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5284 and of #5330: the pass that finds the passed time of a continuation also finds that the pull
    requests of the task moved. The task is settled in that pass like every other, never left `pending` for the
    comparison, and its record is derived once, with what the pass knows of pull requests beyond the links a refresh
    reads: here that only a person's merge is missing, so the silent device of the session no longer hides the refusal.
    Red before: the record was first stored and sent as `blocked/pulls_unheard`, without that knowledge."""
    context = situation.hub.app.state.hub
    task, session = _refused(situation, RATE)
    situation.hub.clock.advance(model_wake.BOUNDS[RATE].total_seconds())
    situation.step(session, "working", "platform_prompt")
    situation.step(session, "idle", RATE)
    situation.hub.clock.advance(30)
    assert _run(situation) == {"exhausted": 1}
    # five finished pull requests of the task, of which a refresh reads two links, and a notice its device did not take
    monkeypatch.setattr(attention_pulls, "LINKS", 1)
    monkeypatch.setattr(attention_pulls, "PAGES", 2)
    kept = Pulls(situation)
    kept.task, kept.session = task, session
    for number in range(1, 6):
        kept.pull(number)
        kept.decide(number, "person")
    kept.settle()
    for kind, since in (("notice", None), ("unheard", situation.hub.clock())):
        situation.desk.execute(
            "INSERT INTO hub.core_pull_order (id, org_id, repo_id, number, head_sha, task_id, kind, session_id,"
            " ordered_at, silent_since) VALUES (%s, %s, %s, 1, %s, %s, %s, %s, %s, %s)",
            new_id(),
            situation.desk.org,
            kept.repo(),
            HEAD,
            task,
            kind,
            session,
            situation.hub.clock(),
            since,
        )
    situation.hub.clock.advance(60)
    assert situation.kind(task) == ("blocked", "model_retry")
    monkeypatch.setattr(attention_jobs, "_moved", _every_link(task))
    with context.pool.connection() as connection:
        assert attention_jobs._moved(connection, situation.hub.clock()) == {UUID(task): "merge"}
    published.clear()
    attention_jobs.recheck(context)
    found = situation.desk.rows("SELECT state, state_reason, waits FROM hub.task WHERE id = %s", task)
    assert found == [("idle", RATE, [])]
    assert situation.kind(task) == ("needs_decision", "model_refused")
    # one committed record, so one frame: no reader is sent a reason that was never the committed one
    frames = [data for _wg, data in attention_frames(published) if data["task_id"] == task]
    assert [(data["category"], data["reason"]) for data in frames] == [("needs_decision", "model_refused")]
    assert operation_jobs.settle_lagging(context) == 0
    # a refresh without that knowledge calls the same task unknown behind its silent device: the knowledge decided
    situation.refresh(task)
    assert situation.kind(task) == ("blocked", "pulls_unheard")


def test_each_class_ends_at_its_own_bound(situation: Situation) -> None:
    """An overload after days of a rate limit is the first of its class; only a day of overloads ends it."""
    _task, session = _refused(situation)
    situation.hub.clock.advance(timedelta(days=3).total_seconds())
    for reason, step in ((RATE, "planned"), (OVERLOAD, "planned"), (OVERLOAD, "planned"), (OVERLOAD, "exhausted")):
        situation.step(session, "working", "platform_prompt")
        situation.step(session, "idle", reason)
        situation.hub.clock.advance(30)
        assert _run(situation) == {step: 1}
        situation.hub.clock.advance(timedelta(hours=13).total_seconds())
    assert [row[2] for row in _wakes(situation, session)] == [2, 3, 4, 5]


def test_classes_that_take_turns_end_at_the_longest_bound(situation: Situation) -> None:
    _task, session = _refused(situation)
    found = []
    for turn in range(17):
        situation.hub.clock.advance(timedelta(hours=12).total_seconds())
        situation.step(session, "working", "platform_prompt")
        situation.step(session, "idle", RATE if turn % 2 else OVERLOAD)
        situation.hub.clock.advance(30)
        found.append(_run(situation))
    assert found == [{"planned": 1}] * 15 + [{"exhausted": 1}] * 2


@pytest.mark.parametrize("end", ["person", "typed", "answered", "worked"])
def test_a_new_chain_begins_after_an_answered_or_a_persons_turn(situation: Situation, end: str) -> None:
    _task, session = _refused(situation)
    situation.step(session, "working", "platform_prompt")
    situation.step(session, "idle", RATE)
    if end == "answered":
        situation.step(session, "working", "platform_prompt")
        situation.step(session, "idle")
    reason = {"person": None, "typed": prompts.TYPED_TURN}.get(end, "platform_prompt")
    situation.step(session, "working", reason)
    if end == "worked":
        situation.hub.clock.advance(refusals.WORKED.total_seconds())
    situation.step(session, "idle", OVERLOAD)
    _planned(situation, session)
    assert _wakes(situation, session)[-1][:3] == ("planned", OVERLOAD, 1)


def _paused(situation: Situation, session: str, seconds: float = 0) -> None:
    """The session rests for `seconds` and comes back without a prompt: its runner reports `idle` without a reason."""
    situation.step(session, "suspended")
    situation.hub.clock.advance(seconds)
    situation.step(session, "resuming")
    situation.step(session, "idle")


def test_a_pause_between_two_refusals_leaves_them_one_chain(situation: Situation) -> None:
    task, session = _refused(situation)
    _paused(situation, session)
    situation.step(session, "working", "platform_prompt")
    situation.step(session, "idle", RATE)
    _planned(situation, session)
    assert _wakes(situation, session)[-1][:3] == ("planned", RATE, 2)
    # a pause for hours within the turn is no work, and the bound counts from the first refusal
    situation.step(session, "working", "platform_prompt")
    _paused(situation, session, model_wake.BOUNDS[RATE].total_seconds())
    situation.step(session, "working", "platform_prompt")
    situation.step(session, "idle", RATE)
    situation.hub.clock.advance(30)
    assert _run(situation) == {"exhausted": 1}
    situation.hub.clock.advance(60)
    attention_jobs.recheck(situation.hub.app.state.hub)
    assert situation.kind(task) == ("needs_decision", "model_refused")


PAUSED_TRIES = """
INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at)
SELECT %(session)s::uuid, %(after)s + 5 * n + k.place, k.state, k.reason, x.at, x.at
FROM generate_series(0, %(tries)s - 1) n
CROSS JOIN (VALUES (1, 0, 'working', 'platform_prompt'), (2, 1, 'idle', 'model_rate_limit'), (3, 2, 'suspended', NULL),
  (4, 1200, 'resuming', NULL), (5, 1201, 'idle', NULL)) k(place, seconds, state, reason)
CROSS JOIN LATERAL (SELECT %(since)s + make_interval(mins => 22 * n, secs => k.seconds) AS at) x
"""
"""Refused tries every 22 minutes with a suspension in each wait: five transitions per try."""


@pytest.mark.parametrize(("days", "step"), [(7, "planned"), (9, "exhausted")])
def test_a_pause_in_every_wait_hides_no_part_of_the_chain(situation: Situation, days: int, step: str) -> None:
    """The chain is read as far back as its longest bound, however many transitions lie in it: 9 days of such tries
    are 2,940 of them, and the newest 2,000 reach back 6 days."""
    _task, session = _refused(situation)
    [(after,)] = situation.desk.rows("SELECT max(seq) FROM hub.session_transition WHERE session_id = %s", session)
    since = situation.hub.clock() + timedelta(minutes=22)
    situation.hub.clock.advance(timedelta(days=days).total_seconds())
    tries = days * 24 * 60 // 22
    values = {"session": session, "after": after, "tries": tries - 1, "since": since}
    with transaction(situation.hub.pool) as connection:
        connection.execute(PAUSED_TRIES, values)
    situation.step(session, "working", "platform_prompt")
    situation.step(session, "idle", RATE)
    situation.hub.clock.advance(30)
    assert _run(situation) == {step: 1}
    [(event, reason, attempt, _due)] = _wakes(situation, session)
    assert (event, reason) == (step, RATE)
    assert attempt == tries + 1 if step == "planned" else attempt > 500


def test_an_answered_turn_before_a_pause_ends_the_chain(situation: Situation) -> None:
    _task, session = _refused(situation)
    situation.step(session, "working", "platform_prompt")
    situation.step(session, "idle")
    _paused(situation, session)
    situation.step(session, "working", "platform_prompt")
    situation.step(session, "idle", RATE)
    _planned(situation, session)
    assert _wakes(situation, session)[-1][:3] == ("planned", RATE, 1)


def test_a_stop_another_writer_decided_first_changes_nothing(
    situation: Situation, monkeypatch: pytest.MonkeyPatch
) -> None:
    _task, session = _refused(situation)
    situation.hub.clock.advance(30)
    monkeypatch.setattr(model_wake, "write", lambda *_args, **_kwargs: False)
    assert _run(situation) == {}
    assert situation.desk.rows("SELECT retry_wait_until FROM hub.session WHERE id = %s", session) == [(None,)]


def test_a_continuation_the_runner_named_is_left_to_it(situation: Situation) -> None:
    _task, session = _refused(situation)
    due = situation.hub.clock() + timedelta(minutes=5)
    situation.desk.execute("UPDATE hub.session SET retry_wait_until = %s WHERE id = %s", due, session)
    _until(situation, due)
    assert _run(situation) == {}
    situation.hub.clock.advance(30)  # the runner lost its note of the turn: the hub continues it
    assert _run(situation) == {"planned": 1}


@pytest.mark.parametrize("action", ["stop", "interrupt"])
def test_a_session_a_person_stopped_is_left_alone(situation: Situation, action: str) -> None:
    task, session = _refused(situation)
    situation.hub.clock.advance(30)
    with transaction(situation.hub.pool) as connection:
        append_audit(
            connection,
            AuditRow(
                at=situation.hub.clock(),
                actor_kind="user",
                actor_id=UUID(situation.scene.writer.id),
                action="session.control",
                result="ok",
                org_id=UUID(situation.desk.org),
                wg_id=UUID(situation.desk.wg),
                task_id=UUID(task),
                session_id=UUID(session),
                target_kind="session",
                target_id=session,
                detail={"action": action},
            ),
        )
    assert _run(situation) == {}
    assert _wakes(situation, session) == []


MODES_ON = (
    "SELECT (SELECT count(*) FROM hub.wg_hub_leads WHERE enabled), (SELECT count(*) FROM hub.task_mode"
    " WHERE state = 'on')"
)


def test_the_continuation_needs_neither_the_setting_nor_the_mode(situation: Situation) -> None:
    """The workgroup setting `hub_leads` and the working mode `coordinator` are off and stay off."""
    assert situation.desk.rows(MODES_ON) == [(0, 0)]
    task, session = _refused(situation)
    _until(situation, _planned(situation, session))
    _continued(situation, session)
    assert situation.kind(task) == ("working", "working")
    assert situation.desk.rows(MODES_ON) == [(0, 0)]


def test_a_task_a_person_put_into_the_coordinator_mode_is_left_to_it(situation: Situation) -> None:
    task, session = _refused(situation)
    situation.desk.execute(
        "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at)"
        " VALUES (%s, 'coordinator', 1, 'on', %s, 'web', %s)",
        task,
        situation.scene.writer.id,
        situation.hub.clock(),
    )
    situation.hub.clock.advance(3600)
    assert _run(situation) == {}
    assert _wakes(situation, session) == []


def test_a_pass_with_nothing_to_do_is_two_reads(situation: Situation, monkeypatch: pytest.MonkeyPatch) -> None:
    """Also with a working session; the look at the logins and their notices is two and the bound of its lock waits."""
    situation.working()
    sent: list[Any] = []
    execute, own = psycopg.Connection.execute, threading.get_ident()

    def noted(connection: Any, query: Any, *rest: Any, **options: Any) -> Any:
        # the pool resets lent connections and the bus sends the frames of the setup, each in a thread of its own
        if threading.get_ident() == own:
            sent.append(query)
        return execute(connection, query, *rest, **options)

    monkeypatch.setattr(psycopg.Connection, "execute", noted)
    assert _run(situation) == {}
    assert sent == [model_wake.STOPPED_SQL, model_wake._DUE]
    sent.clear()
    assert model_wake.logins(situation.hub.app.state.hub) == {}
    assert sent == [model_wake.STOPPED_SQL, BRIEF_WAIT, refused_login.OPEN_SQL]


def test_a_held_audit_lock_neither_holds_the_job_nor_loses_a_stop(
    situation: Situation, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-4716 section 7: the pass ends within a moment, stays at its page and decides the stop with the next one."""
    task, session = _refused(situation)
    situation.hub.clock.advance(30)
    monkeypatch.setattr(model_wake, "PAGE_LIMIT", 1)
    for refusals_before in range(2):
        with held(situation.hub.pool):
            assert brief(lambda: _run(situation)) == {}
        assert model_wake.WOKEN.left() == {UUID(task): refusals_before + 1}
        assert model_wake._Cursor.last == model_wake._FIRST
    assert _wakes(situation, session) == []
    assert _run(situation) == {"planned": 1}
    assert model_wake.WOKEN.left() == {}
    assert model_wake._Cursor.last == UUID(task)
    assert len(_wakes(situation, session)) == 1


def test_the_want_of_credit_waits_for_a_person(situation: Situation) -> None:
    task, _session = _refused(situation, "model_billing_error")
    situation.hub.clock.advance(3600)
    assert _run(situation) == {}
    assert situation.kind(task) == ("needs_decision", "model_refused")


def test_many_sessions_refused_at_once_start_apart() -> None:
    at = datetime.fromisoformat("2026-12-31T02:08:41+00:00")
    waits = [refusals.wait(UUID(new_id()), at, 0).total_seconds() for _n in range(400)]
    assert all(10 <= wait < 70.001 for wait in waits)
    assert {int((wait - 10) / 6.1) for wait in waits} == set(range(10))
    for attempt, (after, spread) in [*enumerate(refusals.WAITS), (9, refusals.WAITS[-1])]:
        wait = refusals.wait(UUID(int=7), at, attempt)
        assert wait == refusals.wait(UUID(int=7), at, attempt)
        assert after <= wait.total_seconds() <= after + spread


def test_a_continuation_whose_time_passed_still_starts_spread() -> None:
    at = datetime.fromisoformat("2026-12-31T02:08:41+00:00")
    now = at + timedelta(hours=9)
    stop = model_wake.Stop(UUID(int=1), UUID(int=2), 3, RATE, at)
    first = refusals.spread(stop.session, at, refusals.WAITS[0][1])
    assert model_wake.due(stop, 0, now) == now + first
    login = model_wake.Stop(UUID(int=1), UUID(int=2), 3, LOGIN, at)
    assert model_wake.due(login, 0, at) == at + model_wake.LOGIN_GRACE + first
    assert model_wake.due(login, 0, now) == now + first
    assert model_wake.due(login, 1, at) == at + refusals.wait(login.session, at, 3)
    ends = now + timedelta(hours=2)  # the known end of the access's limit
    assert model_wake.due(stop, 0, now, ends) == model_wake.due(login, 0, now, ends) == ends + first


def test_a_failing_task_stops_no_other(
    situation: Situation, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    broken, _session = _refused(situation)
    _task, session = _refused(situation)
    situation.hub.clock.advance(30)
    plan = model_wake.plan

    def failing(connection: Any, task_id: UUID, *rest: Any) -> str | None:
        if str(task_id) == broken:
            raise RuntimeError("planned to fail")
        return plan(connection, task_id, *rest)

    monkeypatch.setattr(model_wake, "plan", failing)
    with caplog.at_level(logging.ERROR, logger="agent_hub.sessions.model_wake"):
        assert _run(situation) == {"planned": 1}
    assert f"model_wake task_id={broken} failed" in caplog.text
    assert len(_wakes(situation, session)) == 1


def test_the_job_goes_on_after_a_full_page(situation: Situation, monkeypatch: pytest.MonkeyPatch) -> None:
    sessions = [_refused(situation)[1] for _n in range(2)]
    situation.hub.clock.advance(30)
    monkeypatch.setattr(model_wake, "PAGE_LIMIT", 1)
    assert [_run(situation), _run(situation), _run(situation)] == [{"planned": 1}, {"planned": 1}, {}]
    assert [len(_wakes(situation, session)) for session in sessions] == [1, 1]
    [job] = [found for found in jobs.JOBS if found.name == "models.refusal_wake"]
    assert (job.run, job.interval_seconds, job.wakeable) == (model_wake.run, model_wake.JOB_SECONDS, True)
    [job] = [found for found in jobs.JOBS if found.name == "models.refused_logins"]
    assert (job.run, job.interval_seconds, job.wakeable) == (model_wake.logins, model_wake.LOGIN_JOB_SECONDS, True)


def test_a_delivery_that_meets_another_writer(situation: Situation, monkeypatch: pytest.MonkeyPatch) -> None:
    task, session = _refused(situation)
    _until(situation, _planned(situation, session))
    [notice] = _notices(situation)
    with transaction(situation.hub.pool) as holder:
        holder.execute("SELECT 1 FROM hub.task WHERE id = %s FOR UPDATE", (task,))
        assert _post(situation, notice["id"], session).status_code in (409, 429, 503)
    with monkeypatch.context() as patch:
        patch.setattr(notices, "write", lambda *_args, **_kwargs: False)
        assert _post(situation, notice["id"], session).json() == {"state": "delivered"}
    assert [row[0] for row in _wakes(situation, session)] == ["planned"]
    assert _post(situation, notice["id"], session).json() == {"state": "delivered"}


def test_a_login_without_a_subscription_is_one_notice_per_workgroup(situation: Situation, bound: None) -> None:
    del bound
    tasks = [_refused(situation, LOGIN)[0] for _n in range(3)]
    notification_signals.wait()
    assert [situation.kind(task) for task in tasks] == [("needs_decision", "model_refused")] * 3
    assert situation.desk.rows(
        "SELECT recipient_id::text, ref FROM hub.notification WHERE kind = %s", rules.TASK_ATTENTION
    ) == [(situation.scene.writer.id, "needs_decision:model_refused:wg")]


NAMED = {"01a2c6fb": 5, "01a2c7b0-6ea7": 6, "01a2c234": 1, "01a2c87d": 13}
"""How often the main sessions of the named tasks were refused with HTTP 429 on 2026-12-31, from their messages."""


@pytest.mark.parametrize("case", NAMED)
def test_the_refused_main_sessions_of_the_named_tasks_go_on(situation: Situation, case: str) -> None:
    """Every refusal is continued without a person, also when the runner continues none of them."""
    task, session = situation.working()
    for refusal in range(NAMED[case]):
        situation.step(session, "idle", RATE)
        _until(situation, _planned(situation, session))
        assert _wakes(situation, session)[-1][2] == refusal + 1
        _continued(situation, session)
        assert situation.kind(task) == ("working", "working")
    situation.step(session, "idle")
    assert situation.kind(task) == ("done", "idle")
    assert [row[0] for row in _wakes(situation, session)] == ["planned", "delivered"] * NAMED[case]
