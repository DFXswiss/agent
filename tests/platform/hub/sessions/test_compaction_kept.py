"""U-HUB-sessions (ADR-5798, KONZEPT E-101): what applies of the earlier compaction to the main session of a task is
kept with the task (`agent_hub.sessions.compaction_kept`). Every change of an input writes `hub.task.compaction` in its
own transaction, a read serves the column as it is, and it says what the device state gives that session. The job
`tasks.compaction` writes what no such transaction can, and completes the backfill of the migration.

The further writers are tested where their scenes are: a task a session captures
(`../operations/test_task_capture.py`), a repair of a red branch (`../redrepair/test_repairs.py`), the binding with an
access order (`../models/test_binding.py`), a program chosen again (`../models/test_task_program_stored.py`) and the
hosted orchestrator (`../agents/test_hosted.py`)."""

from __future__ import annotations

import json
from importlib.resources import files
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK
from agent_hub.jobs import runner
from agent_hub.sessions import compaction, compaction_kept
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
    monkeypatch.setattr(compaction_kept._Passes, "since", None)
    monkeypatch.setattr(compaction_kept._Passes, "last", UUID(int=0))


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


def test_the_default_of_the_column_is_what_the_rule_says_of_an_ordinary_task(world: World) -> None:
    desk = org_desk(world)
    [(found,)] = desk.rows(
        "SELECT pg_get_expr(d.adbin, d.adrelid) FROM pg_attrdef d JOIN pg_attribute a"
        " ON a.attrelid = d.adrelid AND a.attnum = d.adnum WHERE d.adrelid = 'hub.task'::regclass"
        " AND a.attname = 'compaction'"
    )
    assert json.loads(found.split("'")[1]) == compaction.stored([True, False, "session", False, True], None, None)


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
    world: World, monkeypatch: pytest.MonkeyPatch, published: publish.MemoryPublisher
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


def test_the_first_pass_takes_every_task_and_a_later_one_the_next_of_them(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the hub before this change or the migration left: each pass corrects it, a closed task too."""
    desk = org_desk(world)
    tasks = sorted(desk.started()[0] for _ in range(3))
    closed = tasks[0]
    assert desk.scene.writer.browser.post(f"/v1/tasks/{closed}/close", json={}).status_code == 200
    monkeypatch.setattr(compaction_kept, "BATCH", 2)
    desk.execute("UPDATE hub.task SET handling = 'orchestrator'")
    assert _run(desk) == 3
    assert [_stored(desk, task) for task in tasks] == [_late("handling")] * 3
    desk.execute("UPDATE hub.task SET handling = 'session'")
    assert [_run(desk), _run(desk)] == [2, 1]
    assert [_stored(desk, task) for task in tasks] == [EARLY] * 3


@pytest.mark.parametrize("holds", ["task", "audit"])
def test_what_another_transaction_holds_is_left_to_the_next_pass(
    world: World, monkeypatch: pytest.MonkeyPatch, holds: str
) -> None:
    """The job waits for no task and only briefly for the audit lock; the next pass starts where the one that left a
    task did, so a default changed long before is not missed."""
    desk = org_desk(world)
    _small(monkeypatch, DEEPSEEK)
    held, _ = _started(desk, **PLATFORM)
    assert _run(desk) == 0
    since = compaction_kept._Passes.since
    desk.hub.clock.advance(3600)
    _default(desk, DEEPSEEK)
    lock: dict[str, tuple[Any, tuple[Any, ...]]] = {
        "task": ("SELECT 1 FROM hub.task WHERE id = %s FOR UPDATE", (held,)),
        "audit": (WAIT_AUDIT_LOCK, (AUDIT_LOCK,)),
    }
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(*lock[holds])
        assert _run(desk) == 0
    assert (_stored(desk, held), compaction_kept._Passes.since) == (EARLY, since)
    desk.hub.clock.advance(3600)
    assert _run(desk) == 1
    assert _stored(desk, held) == _late("window")
    assert compaction_kept._Passes.since != since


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
    owner.execute("ALTER TABLE hub.task DROP COLUMN compaction, DROP COLUMN early_compaction")
    owner.execute("ALTER TABLE hub.session DROP COLUMN early_compaction")

    def rows() -> tuple[Any, int]:
        found = owner.execute(
            "SELECT to_jsonb(t) - 'compaction' - 'early_compaction' FROM hub.task t ORDER BY id"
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
    assert _run(desk) == 1
    assert {task: _stored(desk, task) for task in expected} == expected
    assert _stored(desk, closed) == _late("handling")
