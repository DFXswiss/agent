"""U-HUB-sessions (ADR-5798, KONZEPT E-101): what applies of the earlier compaction to the main session of a task is
kept with the task (`agent_hub.sessions.compaction_kept`). Every change of an input writes `hub.task.compaction` in its
own transaction, a read serves the column as it is, and it says what the device state gives that session. The job
`tasks.compaction` writes what no such transaction can, and completes the backfill of the migration.

The further writers are tested where their scenes are: a task a session captures
(`../operations/test_task_capture.py`), a repair of a red branch (`../redrepair/test_repairs.py`), the binding with an
access order (`../models/test_binding.py`), a program chosen again (`../models/test_task_program_stored.py`) and the
hosted orchestrator (`../agents/test_hosted.py`)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Coroutine
from dataclasses import replace
from importlib.resources import files
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK
from agent_hub.jobs import runner
from agent_hub.sessions import compaction, compaction_kept
from agent_hub.sessions.jobs import JOBS
from agent_hub.stream import publish
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.kept import history
from tests.platform.hub.orgs.support import World
from tests.platform.hub.sessions.test_compaction import EARLY, OFF, _create, _late, _named
from tests.platform.hub.sessions.test_device_state import org_desk
from tests.platform.hub.tasks.support import Desk, frames

MIGRATION = "20270102111204_early_compaction"
OPUS, SMALL = "claude-opus-5-5", "claude-sonnet-5-5"
"""Two models of the catalog; `SMALL` has a window below the threshold where a test says so (`_small`), which none of
the catalog's has today."""
PLATFORM: dict[str, Any] = {"agent_program": "claude-code", "provider_family": "openrouter", "access_kind": "platform"}
DEEPSEEK = "deepseek/deepseek-v4.1-flash-1017"
THIRD: dict[str, Any] = {"agent_program": "antigravity-cli", "provider_family": "google", "access_kind": "api_key"}


@pytest.fixture(autouse=True)
def first_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    """The job as after a start of the hub: no pass of this process went before."""
    monkeypatch.setattr(compaction_kept, "STATE", compaction_kept.State())


def _small(monkeypatch: pytest.MonkeyPatch, *models: str) -> None:
    """The models whose window is not larger than the threshold, for what is stored and for the device state alike."""
    monkeypatch.setattr(compaction, "window_of", lambda _catalog, model: 200_000 if model in models else 1_000_000)


def _stored(desk: Desk, task: str) -> Any:
    [(found,)] = desk.rows("SELECT compaction FROM hub.task WHERE id = %s", task)
    return found


def _started(desk: Desk, **more: Any) -> tuple[str, str]:
    response, body = _create(desk, **more)
    assert response.status_code == 200, response.text
    return body["task_id"], response.json()["session"]["session_id"]


def _default(desk: Desk, model: str | None) -> None:
    """The writer's default model, changed on the settings page."""
    body = {"model_access": "auto", "model_id": model, "locale": "en"}
    response = desk.scene.writer.browser.put("/v1/me/settings", json=body)
    assert response.status_code == 200, response.text


def _model(desk: Desk, task: str, model: str) -> None:
    response = desk.scene.writer.browser.put(f"/v1/tasks/{task}/model", json={"model_id": model})
    assert response.status_code == 200, response.text


def _run(desk: Desk) -> int:
    return compaction_kept.run(desk.hub.app.state.hub)


def _lost(caplog: pytest.LogCaptureFixture) -> list[tuple[Any, ...]]:
    """What the job logged as a lost event: the task, its old and its new value."""
    found = [record.args for record in caplog.records if record.msg == compaction_kept.LOST]
    return [(str(args[0]), *args[1:]) for args in found if isinstance(args, tuple)]


def _models_run(desk: Desk) -> None:
    """The devices run a task with a chosen model (ADR-641)."""
    desk.execute("UPDATE hub.device SET features = array_append(features, 'task.model')")


# --- a read serves the column ---


def test_a_read_serves_the_column_and_derives_nothing(world: World) -> None:
    desk = org_desk(world)
    task, _session = desk.started()
    other = {"chosen": False, "early": True, "tokens": 123_456, "reason": None}
    desk.execute("UPDATE hub.task SET compaction = %s::jsonb WHERE id = %s", json.dumps(other), task)
    assert desk.task(task)["compaction"] == other
    listed = desk.scene.writer.browser.get(f"/v1/orgs/{desk.org}/tasks")
    assert listed.status_code == 200, listed.text
    assert [row["compaction"] for row in listed.json()["tasks"] if row["task_id"] == task] == [other]


def test_the_default_of_the_column_is_the_historical_one_of_the_migration(world: World) -> None:
    """A fact of a migration that never changes: it follows no later threshold, so it is compared with no live value."""
    desk = org_desk(world)
    [(found,)] = desk.rows(
        "SELECT pg_get_expr(d.adbin, d.adrelid) FROM pg_attrdef d JOIN pg_attribute a"
        " ON a.attrelid = d.adrelid AND a.attnum = d.adnum WHERE d.adrelid = 'hub.task'::regclass"
        " AND a.attname = 'compaction'"
    )
    assert json.loads(found.split("'")[1]) == {"chosen": True, "early": True, "tokens": 217_000, "reason": None}


def test_a_stored_value_follows_a_threshold_that_changed(
    world: World, monkeypatch: pytest.MonkeyPatch, published: publish.MemoryPublisher, caplog: pytest.LogCaptureFixture
) -> None:
    """The hub starts with a new threshold: `keep` corrects a task in its transaction, the first pass of the job every
    other one, without calling it a lost event."""
    desk = org_desk(world)
    kept, passed = desk.started()[0], desk.started()[0]
    assert (_stored(desk, kept), _stored(desk, passed)) == (EARLY, EARLY)
    monkeypatch.setattr(compaction, "EARLY_COMPACTION_TOKENS", 167_000)
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert compaction_kept.keep(connection, [UUID(kept)]) == [UUID(kept)]
        assert compaction_kept.keep(connection, [UUID(kept)]) == []
    new = {**EARLY, "tokens": 167_000}
    assert (_stored(desk, kept), _stored(desk, passed)) == (new, EARLY)
    published.clear()
    assert _run(desk) == 1
    assert _stored(desk, passed) == new
    assert [(frame["task_id"], frame["compaction"]) for frame in frames(published, "task")] == [(passed, new)]
    assert _lost(caplog) == []


# --- each input writes it ---


def test_the_creation_stores_what_applies_for_the_model_of_the_task(
    world: World, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = org_desk(world)
    _models_run(desk)
    _small(monkeypatch, SMALL)
    task, session = _started(desk, model_id=SMALL)
    assert (_stored(desk, task), _named(fleet, desk, session)) == (_late("window"), None)
    # a captured task has no session yet: what its first one would get
    response, body = _create(desk, captured=True, model_id=SMALL)
    assert response.status_code == 200, response.text
    assert response.json()["task"]["compaction"] == _stored(desk, body["task_id"]) == _late("window")


def test_a_task_without_a_model_follows_its_owners_default(
    world: World, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The model of the session and not the one of the task's own: such a task was shown as early while its session got
    nothing."""
    desk = org_desk(world)
    _small(monkeypatch, DEEPSEEK)
    _default(desk, DEEPSEEK)
    task, session = _started(desk, **PLATFORM)
    assert desk.rows("SELECT model_id FROM hub.task WHERE id = %s", task) == [(None,)]
    assert (_stored(desk, task), _named(fleet, desk, session)) == (_late("window"), None)


def test_a_change_of_the_tasks_model_stores_it(
    world: World, fleet: Fleet, monkeypatch: pytest.MonkeyPatch, published: publish.MemoryPublisher
) -> None:
    desk = org_desk(world)
    _models_run(desk)
    _small(monkeypatch, SMALL)
    task, session = _started(desk)
    assert _stored(desk, task) == EARLY
    _model(desk, task, SMALL)
    assert (_stored(desk, task), _named(fleet, desk, session)) == (_late("window"), None)
    assert frames(published, "task")[-1]["compaction"] == _late("window")
    _model(desk, task, OPUS)
    assert _stored(desk, task) == EARLY


def test_a_change_of_the_handling_stores_it(world: World) -> None:
    desk = org_desk(world)
    task, session = _started(desk, early_compaction=False)
    desk.transition(session, "stopped")
    for handling, expected in (("orchestrator", _late("handling", chosen=False)), ("session", OFF)):
        changed = desk.scene.writer.browser.put(f"/v1/tasks/{task}/handling", json={"handling": handling})
        assert changed.status_code == 200, changed.text
        assert changed.json()["task"]["compaction"] == _stored(desk, task) == expected


def test_a_bound_session_keeps_its_model_and_the_next_one_is_decided_anew(
    world: World, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first transition that reports a model access binds the session (ADR-791): from then on the task shows what
    that session runs with, also after its end; the next session is decided when it is created."""
    desk = org_desk(world)
    _small(monkeypatch, SMALL)
    task, session = _started(desk)
    assert _stored(desk, task) == EARLY
    desk.transition(session, "sandbox_ready", model_access="subscription", model_id=SMALL)
    assert desk.rows("SELECT bound_model_id FROM hub.session WHERE id = %s", session) == [(SMALL,)]
    assert (_stored(desk, task), _named(fleet, desk, session)) == (_late("window"), None)
    desk.transition(session, "stopped")
    assert _stored(desk, task) == _late("window")
    desk.hub.clock.advance(1)
    following = desk.prompt(desk.scene.writer, task).json()["session_id"]
    assert following != session
    assert _stored(desk, task) == EARLY
    assert _named(fleet, desk, following) == compaction.EARLY_COMPACTION_WINDOW


@pytest.mark.parametrize("chosen", [True, False])
@pytest.mark.parametrize(
    "opening",
    [{}, {"handling": "orchestrator"}, {"modes": ["coordinator"]}, {"model_id": SMALL}, THIRD, PLATFORM],
    ids=["session", "orchestrator", "coordinator", "small", "third", "platform"],
)
def test_the_task_says_what_its_main_session_gets(
    world: World, fleet: Fleet, monkeypatch: pytest.MonkeyPatch, *, opening: dict[str, Any], chosen: bool
) -> None:
    desk = org_desk(world)
    _models_run(desk)
    _small(monkeypatch, SMALL)
    task, session = _started(desk, **opening, **({} if chosen else {"early_compaction": False}))
    desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", desk.scene.device.id, session)
    kept = _stored(desk, task)
    assert kept["chosen"] is chosen
    assert kept["early"] is (kept["tokens"] is not None) is (kept["reason"] is None)
    assert kept["early"] is (_named(fleet, desk, session) is not None)


# --- the job ---


def test_a_new_default_model_wakes_the_job_which_follows_it(
    world: World, monkeypatch: pytest.MonkeyPatch, published: publish.MemoryPublisher, caplog: pytest.LogCaptureFixture
) -> None:
    desk = org_desk(world)
    _small(monkeypatch, DEEPSEEK)
    task, _session = _started(desk, **PLATFORM)
    own, _ = _started(desk)  # with a model of its own: the default is none of its inputs
    assert _run(desk) == 0
    desk.hub.clock.advance(3600)
    before = runner.wakes(compaction_kept.JOB)
    _default(desk, DEEPSEEK)
    assert runner.wakes(compaction_kept.JOB) == before + 1
    published.clear()
    assert _run(desk) == 1
    assert (_stored(desk, task), _stored(desk, own)) == (_late("window"), EARLY)
    assert [frame["compaction"] for frame in frames(published, "task")] == [_late("window")]
    _default(desk, DEEPSEEK)  # the same one again: nothing to do
    assert runner.wakes(compaction_kept.JOB) == before + 1
    assert _run(desk) == 0
    assert _lost(caplog) == []


def test_the_first_pass_takes_every_task_and_a_later_one_the_next_of_them(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """What the hub before this change or the migration left: each pass corrects it, but for a closed task whose value
    is decided. What a later one finds, a writer missed: each such task is logged with its old and its new value."""
    desk = org_desk(world)
    closed, *tasks = sorted(desk.started()[0] for _ in range(4))
    _close(desk, closed)
    monkeypatch.setattr(compaction_kept, "BATCH", 2)
    desk.execute("UPDATE hub.task SET handling = 'orchestrator'")
    assert _run(desk) == 3
    assert [_stored(desk, task) for task in tasks] == [_late("handling")] * 3
    assert _lost(caplog) == []
    desk.execute("UPDATE hub.task SET handling = 'session'")
    assert [_run(desk), _run(desk)] == [2, 1]
    assert [_stored(desk, task) for task in (closed, *tasks)] == [EARLY] * 4
    assert _lost(caplog) == [(task, _late("handling"), EARLY) for task in tasks]


# --- a closed task is frozen ---


def _close(desk: Desk, task: str) -> None:
    closed = desk.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert closed.status_code == 200, closed.text


def _closed_before_its_first_session(desk: Desk) -> str:
    """A captured task without a model of its own, closed."""
    response, body = _create(desk, captured=True, **PLATFORM)
    assert response.status_code == 200, response.text
    _close(desk, body["task_id"])
    return str(body["task_id"])


def _decided(desk: Desk, task: str) -> bool:
    [(found,)] = desk.rows("SELECT compaction_decided FROM hub.task WHERE id = %s", task)
    return bool(found)


def _undecided(desk: Desk, task: str) -> None:
    """The row as the migration and the previous hub code leave it: the defaults of the columns."""
    desk.execute("UPDATE hub.task SET compaction = DEFAULT, compaction_decided = DEFAULT WHERE id = %s", task)
    assert (_stored(desk, task), _decided(desk, task)) == (EARLY, False)


@pytest.mark.parametrize("way", ["status", "prompt"])
def test_a_closed_task_keeps_its_value_until_it_is_opened_again(
    world: World, monkeypatch: pytest.MonkeyPatch, published: publish.MemoryPublisher, way: str
) -> None:
    """A new default of the owner reaches it neither by the event nor by the timed pass. The transaction that opens it
    again writes what applies then, without the job, and its frame tells the page."""
    desk = org_desk(world)
    _small(monkeypatch, DEEPSEEK)
    task = _closed_before_its_first_session(desk)
    assert (_run(desk), _stored(desk, task), _decided(desk, task)) == (0, EARLY, True)
    published.clear()
    _default(desk, DEEPSEEK)
    assert _run(desk) == 0  # the pass of the event alone
    assert (_stored(desk, task), compaction_kept.STATE.owners) == (EARLY, set())
    assert _run(desk) == 0  # a timed pass
    assert (_stored(desk, task), _shown(published, task)) == (EARLY, [])

    if way == "status":
        answer = desk.scene.writer.browser.put(f"/v1/tasks/{task}/fields", json={"status": "todo"})
    else:
        answer = desk.prompt(desk.scene.writer, task)
    assert answer.status_code == 200, answer.text
    assert desk.task(task)["state"] != "closed"
    assert _stored(desk, task) == _late("window")
    assert _shown(published, task)[0] == _late("window")


@pytest.mark.parametrize("found_by", ["first pass", "timed pass"])
def test_a_closed_task_nobody_decided_is_decided_exactly_once(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    published: publish.MemoryPublisher,
    caplog: pytest.LogCaptureFixture,
    found_by: str,
) -> None:
    desk = org_desk(world)
    _small(monkeypatch, DEEPSEEK)
    _default(desk, DEEPSEEK)
    if found_by == "timed pass":
        assert _run(desk) == 0  # the first pass of the process is over when the previous hub code writes the row
    task = _closed_before_its_first_session(desk)
    _undecided(desk, task)
    published.clear()
    assert _run(desk) == 1
    assert (_stored(desk, task), _decided(desk, task)) == (_late("window"), True)
    assert _shown(published, task) == [_late("window")]
    assert _lost(caplog) == ([] if found_by == "first pass" else [(task, EARLY, _late("window"))])
    _default(desk, None)
    assert [_run(desk), _run(desk)] == [0, 0]
    assert _stored(desk, task) == _late("window")


def test_a_value_that_is_right_is_only_marked_as_decided(
    world: World, monkeypatch: pytest.MonkeyPatch, published: publish.MemoryPublisher
) -> None:
    """Nothing a page shows changes, so no frame is sent. A task another transaction holds is left for the next walk."""
    desk = org_desk(world)
    _small(monkeypatch, DEEPSEEK)
    held, free = (_closed_before_its_first_session(desk) for _ in range(2))
    for task in (held, free):
        _undecided(desk, task)
    published.clear()
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SELECT 1 FROM hub.task WHERE id = %s FOR UPDATE", (held,))
        assert _run(desk) == 0
    assert (_decided(desk, held), _decided(desk, free)) == (False, True)
    assert _run(desk) == 0
    assert _decided(desk, held)
    assert frames(published, "task") == []
    _default(desk, DEEPSEEK)
    assert [_run(desk), _run(desk)] == [0, 0]
    assert (_stored(desk, held), _stored(desk, free)) == (EARLY, EARLY)


def test_a_task_closed_while_the_pass_comes_to_it_stays_as_it_is(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    desk = org_desk(world)
    _small(monkeypatch, DEEPSEEK)
    task, _ = _started(desk, **PLATFORM)
    _run(desk)
    write = compaction_kept._write

    def closed_first(context: Any, found: UUID) -> Any:
        _close(desk, str(found))
        return write(context, found)

    monkeypatch.setattr(compaction_kept, "_write", closed_first)
    _default(desk, DEEPSEEK)
    assert _run(desk) == 0
    assert (_stored(desk, task), desk.task(task)["state"]) == (EARLY, "closed")


def test_a_late_report_of_its_session_does_not_change_a_closed_task(
    world: World, monkeypatch: pytest.MonkeyPatch, published: publish.MemoryPublisher
) -> None:
    """A closed task gets no frame from a transition of its session, so what it shows stays."""
    desk = org_desk(world)
    _small(monkeypatch, SMALL)
    task, session = _started(desk)
    desk.walk(session, "prompt_delivering", "working")
    _close(desk, task)
    published.clear()
    desk.transition(session, "stopped", model_access="subscription", model_id=SMALL)
    assert desk.rows("SELECT bound_model_id FROM hub.session WHERE id = %s", session) == [(SMALL,)]
    assert (_stored(desk, task), _shown(published, task)) == (EARLY, [])


def test_a_default_the_job_was_not_told_of_is_found_by_the_timed_pass_and_logged(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    desk = org_desk(world)
    _small(monkeypatch, DEEPSEEK)
    task, _ = _started(desk, **PLATFORM)
    _run(desk)
    # the first pass ended the walk at the last task, so only the look at the changed settings finds it
    compaction_kept.STATE.last = UUID(int=2**128 - 1)
    monkeypatch.setattr(compaction_kept, "follow", lambda _owner: None)
    _default(desk, DEEPSEEK)
    assert _run(desk) == 1
    assert _stored(desk, task) == _late("window")
    assert _lost(caplog) == [(task, EARLY, _late("window"))]


def test_a_change_the_timed_pass_meets_before_its_event_is_no_lost_one(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The request has committed and names the person while the timed pass is writing the task already."""
    desk = org_desk(world)
    _small(monkeypatch, DEEPSEEK)
    _started(desk, **PLATFORM)
    _run(desk)
    follow, write = compaction_kept.follow, compaction_kept._write
    monkeypatch.setattr(compaction_kept, "follow", lambda _owner: None)
    _default(desk, DEEPSEEK)

    def told(context: Any, task: UUID) -> Any:
        found = write(context, task)
        follow(UUID(desk.scene.writer.id))
        return found

    monkeypatch.setattr(compaction_kept, "_write", told)
    assert _run(desk) == 1
    assert _lost(caplog) == []


def test_one_task_that_fails_stops_no_other_and_is_tried_again(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    desk = org_desk(world)
    _small(monkeypatch, DEEPSEEK)
    tasks = sorted(_started(desk, **PLATFORM)[0] for _ in range(2))
    _run(desk)
    asked: list[tuple[str, float]] = []
    write = compaction_kept._write
    monkeypatch.setattr(compaction_kept, "next_pass", lambda job, seconds: asked.append((job, seconds)))
    monkeypatch.setattr(
        compaction_kept, "_write", lambda context, task: 1 / 0 if str(task) == tasks[0] else write(context, task)
    )
    _default(desk, DEEPSEEK)
    assert _run(desk) == 1
    assert [_stored(desk, task) for task in tasks] == [EARLY, _late("window")]
    [(job, seconds)] = asked
    assert (job, 0 < seconds <= compaction_kept.FAILED_SECONDS) == (compaction_kept.JOB, True)
    monkeypatch.setattr(compaction_kept, "_write", write)
    left = compaction_kept.STATE.left
    assert [str(task) for task in left] == [tasks[0]]
    compaction_kept.STATE.left = {task: replace(due, at=0.0) for task, due in left.items()}  # its time has come
    assert _run(desk) == 1
    assert _stored(desk, tasks[0]) == _late("window")


def test_a_person_whose_tasks_could_not_be_read_is_looked_at_again(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = org_desk(world)
    _small(monkeypatch, DEEPSEEK)
    task, _ = _started(desk, **PLATFORM)
    _run(desk)
    _default(desk, DEEPSEEK)
    asked: list[float] = []
    look = compaction_kept._look
    monkeypatch.setattr(compaction_kept, "next_pass", lambda _job, seconds: asked.append(seconds))
    monkeypatch.setattr(compaction_kept, "_look", lambda *_args, **_named: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        _run(desk)
    assert asked == [compaction_kept.FAILED_SECONDS]
    monkeypatch.setattr(compaction_kept, "_look", look)
    assert _run(desk) == 1
    assert _stored(desk, task) == _late("window")


# --- within the second of KONZEPT E-105 ---


async def _until(condition: Callable[[], object]) -> None:
    """Wait for `condition`, within the second every event has (CONTRIBUTING E-105)."""
    async with asyncio.timeout(1):
        while not condition():
            await asyncio.sleep(0.005)


def _in_its_loop(desk: Desk, scene: Callable[[], Coroutine[Any, Any, None]]) -> None:
    """`scene` beside the real job in its loop, whose interval is an hour: only an event or the job's own retry begins
    a pass after the first one."""
    [job] = [item for item in JOBS if item.name == compaction_kept.JOB]
    assert (job.wakeable, job.spacing_seconds) == (True, 0)

    async def run() -> None:
        still = replace(job, interval_seconds=3600)
        jobs = runner.JobRunner([still], desk.hub.app.state.hub, workers=1, start_offsets=runner.no_offsets)
        jobs.start()
        try:
            await _until(lambda: compaction_kept.STATE.since)
            await scene()
        finally:
            await jobs.stop()

    asyncio.run(run())


def _shown(published: publish.MemoryPublisher, task: str) -> list[Any]:
    """What the open pages were told of the task, in order."""
    return [frame["compaction"] for frame in frames(published, "task") if frame["task_id"] == task]


def test_a_new_default_reaches_the_page_within_a_second_also_right_behind_a_pass(
    world: World, monkeypatch: pytest.MonkeyPatch, published: publish.MemoryPublisher
) -> None:
    desk = org_desk(world)
    _small(monkeypatch, DEEPSEEK)
    task, _ = _started(desk, **PLATFORM)

    async def told(expected: dict[str, Any]) -> None:
        await _until(lambda: expected in _shown(published, task))

    async def scene() -> None:
        for model, expected in ((DEEPSEEK, _late("window")), (None, EARLY), (DEEPSEEK, _late("window"))):
            published.clear()
            await asyncio.to_thread(_default, desk, model)  # the second and third right behind the pass before
            await told(expected)
            assert await asyncio.to_thread(_stored, desk, task) == expected

    _in_its_loop(desk, scene)


@pytest.mark.parametrize("holds", ["task", "audit"])
def test_what_another_transaction_holds_is_written_within_a_second_of_its_end(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    published: publish.MemoryPublisher,
    caplog: pytest.LogCaptureFixture,
    holds: str,
) -> None:
    """The job waits for no task and only briefly for the audit lock, and tries the task again on its own short
    schedule: the timed pass is an hour away."""
    desk = org_desk(world)
    _small(monkeypatch, DEEPSEEK)
    held, _ = _started(desk, **PLATFORM)
    lock: dict[str, tuple[Any, tuple[Any, ...]]] = {
        "task": ("SELECT 1 FROM hub.task WHERE id = %s FOR UPDATE", (held,)),
        "audit": (WAIT_AUDIT_LOCK, (AUDIT_LOCK,)),
    }

    follow = compaction_kept.follow
    monkeypatch.setattr(compaction_kept, "follow", lambda _owner: None)  # the request needs the audit lock itself

    def tried() -> int:
        return max((due.tries for due in list(compaction_kept.STATE.left.values())), default=0)

    async def scene() -> None:
        await asyncio.to_thread(_default, desk, DEEPSEEK)
        published.clear()
        with desk.hub.pool.connection() as connection, connection.transaction():
            connection.execute(*lock[holds])
            follow(UUID(desk.scene.writer.id))
            await _until(tried)
            async with asyncio.timeout(10):  # held for longer than the whole schedule
                while tried() <= len(compaction_kept.HELD_SECONDS):
                    await asyncio.sleep(0.01)
            assert _late("window") not in _shown(published, held)
        await _until(lambda: _late("window") in _shown(published, held))
        assert await asyncio.to_thread(_stored, desk, held) == _late("window")

    _in_its_loop(desk, scene)
    assert (compaction_kept.STATE.left, _lost(caplog)) == ({}, [])


def test_a_new_default_goes_before_the_first_pass_through_all_tasks(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pass is at other tasks when the event comes: the person's tasks are written before the next of those."""
    desk = org_desk(world)
    _small(monkeypatch, DEEPSEEK)
    mine, _ = _started(desk, **PLATFORM)
    others = [_started(desk)[0] for _ in range(3)]
    desk.execute("UPDATE hub.task SET handling = 'orchestrator' WHERE id = ANY(%s::uuid[])", others)
    order: list[str] = []
    write = compaction_kept._write

    def written(context: Any, task: UUID) -> Any:
        order.append(str(task))
        if len(order) == 1:
            _default(desk, DEEPSEEK)
        return write(context, task)

    monkeypatch.setattr(compaction_kept, "_write", written)
    assert _run(desk) == 4
    assert order[1] == mine
    assert sorted(order) == sorted([mine, *others])


# --- the migration ---


def test_the_migration_enters_what_applies_to_every_task_stored_before(
    world: World, owner: psycopg.Connection[Any]
) -> None:
    """The migration itself over the tasks of the hub before it: the open orchestrators and the program without a
    setting get their reason, every other task the default, nothing else of a row moves and no history version is kept.
    The first pass of the job then writes the closed orchestrator."""
    desk = org_desk(world)
    plain, _ = desk.started()
    hosted, _ = desk.started()
    desk.execute("""UPDATE hub.task SET agent_profile = '{"name": "orchestrator"}' WHERE id = %s""", hosted)
    handled, _ = _started(desk, handling="orchestrator")
    moded, _ = _started(desk, modes=["coordinator"])
    third, _ = _started(desk, **THIRD)
    closed, _ = _started(desk, handling="orchestrator")
    assert desk.scene.writer.browser.post(f"/v1/tasks/{closed}/close", json={}).status_code == 200
    owner.execute(
        "ALTER TABLE hub.task DROP COLUMN compaction, DROP COLUMN compaction_decided, DROP COLUMN early_compaction"
    )
    owner.execute("ALTER TABLE hub.session DROP COLUMN early_compaction")

    def rows() -> tuple[Any, int]:
        found = owner.execute(
            "SELECT to_jsonb(t) - 'compaction' - 'compaction_decided' - 'early_compaction' FROM hub.task t ORDER BY id"
        ).fetchall()
        return found, len(history(desk.hub.pool, "task"))

    before = rows()
    owner.execute(files("agent_hub.db").joinpath("migrations", f"{MIGRATION}.sql").read_text(encoding="utf-8"))
    assert rows() == before
    expected = {
        plain: EARLY,
        hosted: _late("hosted"),
        handled: _late("handling"),
        moded: _late("mode"),
        third: _late("program"),
    }
    assert {task: _stored(desk, task) for task in expected} == expected
    assert _stored(desk, closed) == EARLY
    assert desk.rows("SELECT DISTINCT compaction_decided FROM hub.task") == [(False,)]
    assert _run(desk) == 1
    assert {task: _stored(desk, task) for task in expected} == expected
    assert _stored(desk, closed) == _late("handling")
    assert desk.rows("SELECT DISTINCT compaction_decided FROM hub.task") == [(True,)]
