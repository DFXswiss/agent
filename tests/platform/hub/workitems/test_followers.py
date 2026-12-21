"""U-HUB-workitems (ADR-906 section 2; ADR-1191, rule E-87; inventory V39): the sub-tasks that follow their parent -
to another topic, or under another epic - are written with a fixed number of statements, whatever their number
(`agent_hub.workitems.task_fields.after_update`), and the request answers, audits, frames and refuses exactly as the
per-sub-task code before it did.

- **The same answers.** `PER_ROW` below is the code of `develop` before the repair (one read, one audit append and one
  frame read per sub-task), `PER_ROW_TRIGGERS` its triggers (every moved sub-task ran its own triggers: tree, key,
  history). Each scene runs `put_fields` twice on the same database state, once with that code and those triggers and
  once with the shipped ones (migration `20261221202327_task_followers_set_based`), each in a savepoint that is rolled
  back, on one connection and one transaction (one `now()`), as the hub's role, with the same clock and actor: the
  answer (or the refusal), the effects (frames and signals, in their order), the audit rows the request appended
  (every column: `seq`, `hash`, `prev_hash`, the detail), the history rows (`hub.row_history` without its own ID and
  clock, in their order), the notifications and watchers, the rows of the tasks, their keys and the key counters must
  be equal. The history triggers the shipped trigger writes for are those of `agent_hub.storage.history.HISTORY`.
- **Statements.** The statements of a move do not grow with the sub-tasks.
- **No way around the history.** The hub's role that sets `hub.task_follow` itself skips no trigger, and a session of
  the owner moves the sub-tasks row by row, each kept once.
- **Concurrency.** Two parents moved at once, and a sub-task written while its parent moves: both writes land, no
  answer other than `200` or the documented `409 conflict`, no lost update.
- **Invariant 2.** The rows a move appends stand together in the chain (one request's rows hold the audit lock to the
  commit) and are rows of the moved task and its sub-tasks alone, all in the task's workgroup: the `seq` numbers of a
  request reveal no task its reader does not read, for 0, 1 and 50 sub-tasks."""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest
from psycopg import sql

from agent_hub.db.pool import SESSION
from agent_hub.errors import HubError
from agent_hub.http import timing
from agent_hub.sessions import rows
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import Actor, TaskRow, audit
from agent_hub.storage.history import HISTORY
from agent_hub.tasks import fields as registry
from agent_hub.tasks.fields import Connection, put_fields
from agent_hub.workitems import task_fields
from agent_hub.workitems.store import KEY_NUMBER_MAX
from agent_hub.workitems.task_fields import _BEFORE, _FOLLOWED, KEY_NUMBER, PARENT_ID, PARENT_MOVED, STATUS, TOPIC
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.sprints.support import scrum, sprint_of
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workflows.support import Flow, assign, move, status
from tests.platform.hub.workitems.support import (
    capture,
    fields,
    refusal,
    second_wg,
    start,
    stored,
    task_of,
    topic,
    typed,
)

Json = dict[str, Any]

# ------------------------------------------------------------------------------- the per-row code before the repair

_ROW = "id, org_id, wg_id, owner_id, state, state_reason"
_STATE = (
    "SELECT t.id, t.status, t.status_id, t.resolution_id,"
    " (SELECT k.number FROM hub.task_key k WHERE k.task_id = t.id AND k.ended_at IS NULL), t.sprint_id"
    " FROM hub.task t WHERE t.id = ANY(%s::uuid[])"
)


def _subtasks(connection: Connection, task: UUID) -> list[TaskRow]:
    return [
        TaskRow(*row)
        for row in connection.execute(
            f"SELECT {_ROW} FROM hub.task WHERE parent_id = %s AND hub.task_level(issue_type, type_id) = 'subtask'"
            " ORDER BY created_at, id",
            (task,),
        ).fetchall()
    ]


def _per_row_settle(
    connection: Connection, task: TaskRow, current: Mapping[str, Any], changes: Mapping[str, Any], on: bool
) -> dict[str, Any]:
    result = task_fields._settled(connection, task, current, changes, on)
    moved = TOPIC in result and result[TOPIC] != current[TOPIC]
    ids = [task.id, *(child.id for child in _subtasks(connection, task.id))] if moved else []
    _BEFORE.set({row[0]: row[1:] for row in connection.execute(_STATE, (ids,)).fetchall()} if ids else {})
    return result


def _per_row_followed(connection: Connection, task: UUID, before: tuple[Any, ...] | None) -> dict[str, Any]:
    after = cast(tuple[Any, ...], connection.execute(_STATE, ([task],)).fetchone())[1:]
    return {
        name: value if name in (STATUS, KEY_NUMBER) or value is None else str(value)
        for name, old, value in zip(_FOLLOWED, before or (None,) * len(_FOLLOWED), after, strict=True)
        if old != value
    }


def _per_row_after_update(  # noqa: PLR0917 - the signature of the extension point
    connection: Connection,
    task: TaskRow,
    changed: Mapping[str, Any],
    now: datetime,
    actor: Actor,
    effects: Effects,
    *,
    previous: Mapping[str, Any],
) -> None:
    del previous
    before = _BEFORE.get({})
    _BEFORE.set({})
    if TOPIC not in changed and PARENT_ID not in changed:
        return
    for child in _subtasks(connection, task.id):
        if TOPIC in changed:
            topic_id = changed[TOPIC]
            detail = {TOPIC: None if topic_id is None else str(topic_id), "cause": PARENT_MOVED}
            detail.update(_per_row_followed(connection, child.id, before.get(child.id)))
            audit(connection, actor, "task.fields", child, now, detail=detail)
        effects.org_frame(child.org_id, "task", rows.task_json(connection, child.id) or {})


def _per_row_detail(connection: Connection, task: TaskRow, changed: Mapping[str, Any]) -> dict[str, Any]:
    if TOPIC not in changed:
        return {}
    found = _per_row_followed(connection, task.id, _BEFORE.get({}).get(task.id))
    return {name: value for name, value in found.items() if name not in changed}


PER_ROW = {
    "settle": (task_fields.settle, _per_row_settle),
    "after": (task_fields.after_update, _per_row_after_update),
    "detail": (task_fields.audit_detail, _per_row_detail),
}
"""The steps of the areas this test swaps: the shipped one and the per-row one of `develop` before the repair."""

_KEEP_TASK = "EXECUTE FUNCTION hub.keep_row('task', 'id', 'id', '', '{}', '')"
PER_ROW_TRIGGERS = "\n".join(
    [
        "CREATE OR REPLACE FUNCTION hub.task_subtask_topic() RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER AS $$",
        "BEGIN",
        "  IF NEW.topic_id IS DISTINCT FROM OLD.topic_id THEN",
        "    UPDATE hub.task SET topic_id = NEW.topic_id",
        "      WHERE parent_id = NEW.id AND issue_type IN ('subtask', 'custom')",
        "        AND hub.task_level(issue_type, type_id) = 'subtask' AND topic_id IS DISTINCT FROM NEW.topic_id;",
        "  END IF;",
        "  RETURN NULL;",
        "END",
        "$$;",
        "ALTER FUNCTION hub.task_subtask_topic() RESET ALL;",
        "DROP TRIGGER task_subtask_topic ON hub.task;",
        "CREATE TRIGGER task_subtask_topic AFTER UPDATE OF topic_id ON hub.task",
        "  FOR EACH ROW EXECUTE FUNCTION hub.task_subtask_topic();",
        "DROP TRIGGER task_key_assign ON hub.task;",
        "CREATE TRIGGER task_key_assign AFTER INSERT OR UPDATE OF topic_id ON hub.task",
        "  FOR EACH ROW EXECUTE FUNCTION hub.task_key_assign();",
        "DROP TRIGGER task_tree ON hub.task;",
        "CREATE TRIGGER task_tree BEFORE INSERT OR UPDATE OF parent_id, issue_type, type_id, topic_id, wg_id, color",
        "  ON hub.task FOR EACH ROW EXECUTE FUNCTION hub.task_tree();",
        "DROP TRIGGER task_key_history ON hub.task_key;",
        "CREATE TRIGGER task_key_history AFTER DELETE OR UPDATE ON hub.task_key",
        "  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'topic_id,number', '', '', '');",
        *(
            f"DROP TRIGGER task_{suffix} ON hub.task;"
            f" CREATE TRIGGER task_{suffix} AFTER UPDATE ON hub.task FOR EACH ROW"
            f" WHEN ({' OR '.join(f'OLD.{c} IS DISTINCT FROM NEW.{c}' for c in watched.split(','))})"
            f" {_KEEP_TASK.format(watched)};"
            for suffix, watched in (
                ("history", "moved_at,move_after_turn"),
                ("history_dates", "start_date,due_date"),
                ("history_rank", "rank"),
                ("history_sprint", "sprint_id,points"),
                ("history_time", "estimate_seconds,remaining_seconds"),
                ("history_tree", "issue_type,type_id,parent_id,color,topic_id"),
                ("history_workflow", "status_id,resolution_id"),
            )
        ),
    ]
)
"""The triggers of `develop` before the repair (migrations `20261212172315_issue_types`,
`20261216070634_task_history_when` and those after it): the sub-tasks moved by one update, each row with its own
triggers."""


@contextmanager
def per_row(monkeypatch: pytest.MonkeyPatch, connection: Connection, database: HubDatabase) -> Iterator[None]:
    """The fields route with the per-row code of the hierarchy's area in place of the shipped one, and the per-row
    triggers in place of the shipped ones in the open transaction of `connection` (installed as the superuser, then
    back to the hub's role)."""
    connection.execute("RESET ROLE")
    connection.execute(cast(Any, PER_ROW_TRIGGERS))
    connection.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(database.writer_role)))
    with monkeypatch.context() as patch:
        for name, (shipped, old) in PER_ROW.items():
            steps = registry.hooks(name)
            assert shipped in steps, f"the shipped step {name} is not discovered"
            patch.setitem(registry._hooks, name, [old if step is shipped else step for step in steps])
        yield


@contextmanager
def as_the_hub(database: HubDatabase) -> Iterator[Connection]:
    """A connection of the superuser with the hub's session settings (`agent_hub.db.pool.SESSION`) that acts as the
    hub's role (`SET ROLE`), so a step can install the per-row triggers in its transaction."""
    with database.admin(autocommit=False) as connection:
        connection.execute(SESSION)
        connection.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(database.writer_role)))
        connection.commit()
        yield connection


# ------------------------------------------------------------------------------------------ one request, rolled back


def _since(connection: Connection) -> Json:
    """What the outcome compares against: the chain's head, the clock of the history and the notifications so far."""
    seq = connection.execute("SELECT coalesce(max(seq), 0) FROM hub.audit").fetchone()
    stamp = connection.execute("SELECT clock_timestamp()").fetchone()
    notes = connection.execute("SELECT coalesce(array_agg(id), '{}') FROM hub.notification").fetchone()
    return {"seq": cast(tuple[Any], seq)[0], "at": cast(tuple[Any], stamp)[0], "notes": cast(tuple[Any], notes)[0]}


def _outcome(desk: Desk, connection: Connection, task: str, changes: Json) -> Json:
    """The request through `put_fields` on `connection` - the route's transaction becomes a savepoint in the open one
    -, and everything it stored and answered."""
    context = desk.hub.app.state.hub
    pool = SimpleNamespace(connection=lambda: _hold(connection))
    shim = SimpleNamespace(clock=context.clock, config=context.config, pool=pool)
    since = _since(connection)
    parsed = registry.requested(changes, context.config.features)
    try:
        body, effects = put_fields(cast(Any, shim), UUID(desk.scene.writer.id), UUID(task), parsed)
        answer: Any = ("answer", body, effects.frames, effects.signals)
    except HubError as error:
        answer = ("refusal", error.code, error.detail)
    audits = connection.execute(
        "SELECT row_to_json(a)::text FROM hub.audit a WHERE seq > %s ORDER BY seq", (since["seq"],)
    ).fetchall()
    history = connection.execute(
        "SELECT table_name, op, row_key::text, old_values::text, sel_kind, sel_id FROM hub.row_history"
        " WHERE changed_at > %s ORDER BY changed_at, row_key::text",
        (since["at"],),
    ).fetchall()
    notes = connection.execute(
        "SELECT recipient_id, kind, org_id, wg_id, task_id, ref, created_at FROM hub.notification"
        " WHERE NOT (id = ANY(%s)) ORDER BY recipient_id, kind, task_id",
        (since["notes"],),
    ).fetchall()
    watchers = connection.execute(
        "SELECT task_id, user_id, since, source FROM hub.task_watcher ORDER BY task_id, user_id"
    ).fetchall()
    tasks = connection.execute(
        "SELECT row_to_json(t)::text FROM hub.task t WHERE t.wg_id = %s ORDER BY t.id", (desk.wg,)
    ).fetchall()
    keys = connection.execute("SELECT row_to_json(k)::text FROM hub.task_key k ORDER BY 1").fetchall()
    counters = connection.execute("SELECT row_to_json(c)::text FROM hub.topic_key_counter c ORDER BY 1").fetchall()
    return {
        "answer": answer,
        "audits": audits,
        "history": history,
        "notes": notes,
        "watchers": watchers,
        "tasks": tasks,
        "keys": keys,
        "counters": counters,
    }


@contextmanager
def _hold(connection: Connection) -> Iterator[Connection]:
    yield connection


def same(
    desk: Desk,
    database: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    task: str,
    changes: Json,
    *,
    prepare: str | None = None,
) -> Json:
    """The outcome of the request with the per-row code and triggers and with the shipped ones, on the same state
    (`prepare`, a statement of the superuser, changes it first); asserted equal."""
    found: dict[str, Json] = {}
    with as_the_hub(database) as connection, connection.transaction(force_rollback=True):
        if prepare is not None:
            connection.execute("RESET ROLE")
            connection.execute(cast(Any, prepare))
            connection.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(database.writer_role)))
        for name in ("per_row", "shipped"):
            with connection.transaction(force_rollback=True):
                if name == "per_row":
                    with per_row(monkeypatch, connection, database):
                        found[name] = _outcome(desk, connection, task, changes)
                else:
                    found[name] = _outcome(desk, connection, task, changes)
    for part in found["per_row"]:
        assert found["shipped"][part] == found["per_row"][part], f"{changes}: {part} differs"
    return found["shipped"]


# ----------------------------------------------------------------------------------------------------------- the scene


@dataclass
class Scene:
    a: str
    b: str
    sprint: str
    epics: tuple[str, str]
    stories: dict[int, str]
    subs: dict[int, list[str]]
    in_b: str
    review: str


def scene(desk: Desk) -> Scene:
    """Topic `a` with a workflow of an own status `review`, topic `b` with another workflow and keys; a Scrum board of
    `a` with a planned sprint; two epics; stories with 0, 1 and 3 sub-tasks (created at different times; the story of
    3 and one of its sub-tasks in `review`, one sub-task completed, the story in the sprint with its sub-tasks, and a
    watcher on the story and on a sub-task); a story of `b` with 2 sub-tasks."""
    review = new_id()
    first = Flow(desk, statuses=[status(review, "inProgress")])
    first.transitions = [
        move(new_id(), None, review),
        move(new_id(), None, first.done),
        move(new_id(), None, first.todo),
    ]
    first.saved()
    second = Flow(desk).saved()
    a, b = topic(desk), topic(desk)
    assert assign(desk, a, first.id).status_code == 200
    assert assign(desk, b, second.id).status_code == 200
    assert start(desk, b).status_code == 200
    board, _topic = scrum(desk, a)
    sprint = sprint_of(desk, board)
    epics = (task_of(desk, "epic", topic_id=a), task_of(desk, "epic", topic_id=a))
    stories: dict[int, str] = {}
    subs: dict[int, list[str]] = {}
    for count in (0, 1, 3):
        stories[count] = task_of(desk, "story", epics[0], topic_id=a)
        subs[count] = []
        for _ in range(count):
            desk.hub.clock.advance(1)
            subs[count].append(task_of(desk, "subtask", stories[count]))
    big, little = stories[3], subs[3]
    for task in (big, little[0]):
        assert fields(desk, task, {"status": "inProgress", "status_id": review}).status_code == 200
    assert fields(desk, little[1], {"status": "completed"}).status_code == 200
    assert fields(desk, big, {"sprint_id": sprint}).status_code == 200
    for task in (big, little[2]):
        assert fields(desk, task, {"assignee_id": desk.scene.admin.id}).status_code == 200
    in_b = task_of(desk, "story", epics[1], topic_id=b)
    for _ in range(2):
        task_of(desk, "subtask", in_b)
    return Scene(a, b, sprint, epics, stories, subs, in_b, review)


def _audit_rows(found: Json) -> list[Json]:
    import json  # noqa: PLC0415 - only here

    return [json.loads(row[0]) for row in found["audits"]]


# --------------------------------------------------------------------------------------------------- the same answers


def test_a_move_answers_audits_and_frames_as_the_per_row_code(
    desk: Desk, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    built = scene(desk)
    for count, story in built.stories.items():
        for changes in ({"topic_id": built.b}, {"topic_id": None}, {"parent_id": built.epics[1]}):
            found = same(desk, migrated_db, monkeypatch, story, changes)
            assert found["answer"][0] == "answer"
            followed = [row for row in _audit_rows(found) if row["detail"].get("cause") == PARENT_MOVED]
            assert len(followed) == (count if TOPIC in changes else 0)
            frames = [frame for frame in found["answer"][2] if frame[1] == "task"]
            assert len(frames) == 1 + count
    big = built.stories[3]
    several: list[Json] = [
        {"parent_id": built.epics[1], "topic_id": built.b},
        {"topic_id": built.b, "urgency": "high", "assignee_id": None},
        {"sprint_id": None},
        {"urgency": "low"},
    ]
    for each in several:
        assert same(desk, migrated_db, monkeypatch, big, each)["answer"][0] == "answer"
    # a status of the story, taken or refused by the workflow of its topic: the same either way
    for changes in ({"status": "completed"}, {"status": "todo"}, {"topic_id": built.b, "status": "todo"}):
        same(desk, migrated_db, monkeypatch, big, changes)
    review: Json = {"status": "inProgress", "status_id": built.review}
    assert same(desk, migrated_db, monkeypatch, built.stories[1], review)["answer"][0] == "answer"
    # the story of `b` back to `a`: its sub-tasks' keys end
    found = same(desk, migrated_db, monkeypatch, built.in_b, {"topic_id": built.a})
    followed = [row["detail"] for row in _audit_rows(found) if row["detail"].get("cause") == PARENT_MOVED]
    assert [detail["key_number"] for detail in followed] == [None, None]
    # a sub-task under a story of another topic: it moves itself and has no sub-tasks to follow
    assert same(desk, migrated_db, monkeypatch, built.subs[3][0], {"parent_id": built.in_b})["answer"][0] == "answer"


def test_a_refusal_is_the_per_row_code_s(desk: Desk, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch) -> None:
    built = scene(desk)
    sub = built.subs[3][0]
    for task, changes in (
        (sub, {"topic_id": built.b}),
        (built.stories[3], {"issue_type": "epic"}),
        (built.stories[1], {"parent_id": sub}),
        (built.stories[3], {"sprint_id": new_id()}),
    ):
        found = same(desk, migrated_db, monkeypatch, task, changes)
        assert found["answer"][0] == "refusal", found["answer"]
        assert found["audits"] == []


@pytest.mark.parametrize("room", [4, 3, 0])
def test_the_keys_of_a_topic_end_as_with_the_per_row_triggers(
    desk: Desk, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, room: int
) -> None:
    """The story of 3 sub-tasks (all three without a key) to topic `b`, whose counter leaves `room` numbers: 4 take the
    story and its sub-tasks; with 3 or none the per-row triggers refused at the first one beyond, the shipped trigger
    refuses before it numbers them; either way the same answer (`409`, `keys_exhausted`) and nothing stored."""
    built = scene(desk)
    prepare = f"UPDATE hub.topic_key_counter SET last = {KEY_NUMBER_MAX - room} WHERE topic_id = '{built.b}'"
    found = same(desk, migrated_db, monkeypatch, built.stories[3], {"topic_id": built.b}, prepare=prepare)
    if room == 4:
        assert found["answer"][0] == "answer"
        last = [row for row in found["counters"] if built.b in row[0]]
        assert f'"last":{KEY_NUMBER_MAX}' in last[0][0]
    else:
        assert found["answer"] == ("refusal", "conflict", {"reason": "keys_exhausted"})
        assert found["audits"] == []


def test_the_shipped_trigger_keeps_what_the_history_triggers_watch(migrated_db: HubDatabase) -> None:
    """`hub.task_subtask_topic()` writes the rows of the history triggers of `hub.task` itself: their watched columns in
    the order of their names, with the arguments of `agent_hub.storage.history.HISTORY`."""
    with migrated_db.admin() as admin:
        found = admin.execute("SELECT pg_get_functiondef('hub.task_subtask_topic'::regproc)").fetchone()
    body = str(cast(tuple[Any], found)[0])
    named = [tuple(columns.split(",")) for columns in re.findall(r"\(\d, '\{([a-z_,]+)\}'", body)]
    kept = sorted(HISTORY["task"], key=lambda each: each.suffix)
    assert named == [each.watched for each in kept]
    for each in kept:
        assert each.arguments() == ("task", "id", "id", "", ",".join(each.watched), ""), each.suffix
        assert each.followed, each.suffix
    (key,) = HISTORY["task_key"]
    assert key.arguments() == ("org", "org_id", "topic_id,number", "", "", "")
    assert "'task_key', jsonb_build_object('topic_id', e.topic_id, 'number', e.number)" in body


def _kept(desk: Desk, tasks: list[str], topic_id: str, since: Any) -> list[tuple[Any, ...]]:
    """The history rows of `tasks` and of the keys of `topic_id` written after `since`, in their order."""
    return desk.rows(
        "SELECT table_name, row_key ->> 'id', old_values::text FROM hub.row_history WHERE changed_at > %s"
        " AND ((table_name = 'task' AND row_key ->> 'id' = ANY(%s))"
        " OR (table_name = 'task_key' AND row_key ->> 'topic_id' = %s)) ORDER BY changed_at",
        since,
        tasks,
        topic_id,
    )


@pytest.mark.parametrize("role", ["writer", "owner"])
def test_no_session_skips_the_history_of_a_move(desk: Desk, migrated_db: HubDatabase, role: str) -> None:
    """The hub's role that sets `hub.task_follow` itself skips no trigger (the triggers skip only for the function that
    runs as the owner), and a session of the owner moves the sub-tasks row by row: each moved row is kept once and
    numbered once, as by the request."""
    a, b = topic(desk), topic(desk)
    assert start(desk, a).status_code == 200
    assert start(desk, b).status_code == 200
    story, subs = _story(desk, a, 3)
    name = migrated_db.writer_role if role == "writer" else migrated_db.owner_role
    since = desk.rows("SELECT clock_timestamp()")[0][0]
    with migrated_db.connect(name, autocommit=True) as connection:
        connection.execute(SESSION)
        connection.execute("SET hub.task_follow = 'on'")
        connection.execute("UPDATE hub.task SET topic_id = %s WHERE id = %s", (b, story))
    kept = _kept(desk, [story, *subs], a, since)
    for task in (story, *subs):
        assert [row[2] for row in kept if row[0] == "task" and row[1] == task] == [f'{{"topic_id": "{a}"}}'], task
    assert len([row for row in kept if row[0] == "task_key"]) == 4
    keys = desk.rows(
        "SELECT task_id, count(*) FROM hub.task_key WHERE topic_id = %s AND ended_at IS NULL GROUP BY 1", b
    )
    assert sorted(str(row[0]) for row in keys) == sorted([story, *subs])
    assert {row[1] for row in keys} == {1}


def test_the_statements_of_a_move_do_not_grow_with_the_sub_tasks(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    a, b = topic(desk), topic(desk)
    assert start(desk, b).status_code == 200
    epic = task_of(desk, "epic", topic_id=a)
    counted: dict[int, list[int]] = {}
    for count in (1, 5, 25):
        story = task_of(desk, "story", epic, topic_id=a)
        for _ in range(count):
            assert typed(desk, capture(desk), "subtask", story).status_code == 200
        counted[count] = []
        for body in ({"topic_id": b}, {"parent_id": task_of(desk, "epic", topic_id=a)}):
            figures = timing.Timings()
            monkeypatch.setattr(timing, "TIMINGS", figures)
            assert fields(desk, story, body).status_code == 200
            found = figures.snapshot()
            counted[count].append(sum(s.count for s in found.statements if s.owner.startswith("PUT /v1/tasks/{task}")))
    assert counted[1] == counted[5] == counted[25], counted


# ------------------------------------------------------------------------------------------------------- concurrency


def _waiting(desk: Desk) -> int:
    with desk.hub.pool.connection() as connection:
        found = connection.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND datname = current_database()"
        ).fetchone()
    return int(found[0]) if found else 0


def _race(desk: Desk, first: Callable[[Any], None], second: Callable[[], Any]) -> Any:
    """`first(connection)` in an open transaction, then `second()` in a thread, which must wait for a lock `first`
    holds; then `first` commits. The result of `second`."""
    out: dict[str, Any] = {}

    def run() -> None:
        try:
            out["result"] = second()
        except BaseException as error:
            out["error"] = error

    with desk.hub.pool.connection() as connection:
        with connection.transaction():
            first(connection)
            thread = threading.Thread(target=run)
            thread.start()
            deadline = time.monotonic() + 10
            while _waiting(desk) == 0:
                assert time.monotonic() < deadline, "the second writer never waited"
                time.sleep(0.02)
        thread.join(30)
    assert not thread.is_alive()
    if "error" in out:
        raise out["error"]
    return out["result"]


def _story(desk: Desk, topic_id: str, count: int) -> tuple[str, list[str]]:
    story = task_of(desk, "story", topic_id=topic_id)
    return story, [task_of(desk, "subtask", story) for _ in range(count)]


def _followers_audited(desk: Desk, task: str) -> int:
    return int(
        desk.rows(
            "SELECT count(*) FROM hub.audit WHERE task_id = %s AND action = 'task.fields'"
            " AND detail ->> 'cause' = 'parent_moved'",
            task,
        )[0][0]
    )


def test_two_parents_move_at_once(desk: Desk) -> None:
    a, b = topic(desk), topic(desk)
    assert start(desk, b).status_code == 200
    one, one_subs = _story(desk, a, 3)
    two, two_subs = _story(desk, a, 3)
    # the first move holds the trees' lock (and its sub-tasks' rows) in an open transaction; the second waits for it
    found = _race(
        desk,
        lambda connection: connection.execute("UPDATE hub.task SET topic_id = %s WHERE id = %s", (b, one)),
        lambda: fields(desk, two, {"topic_id": b}),
    )
    assert found.status_code == 200, found.text
    assert {stored(desk, task)[4] for task in (one, two, *one_subs, *two_subs)} == {b}
    assert [_followers_audited(desk, task) for task in two_subs] == [1, 1, 1]
    # and two requests at the same time, each its own parent: both land, each sub-task audited once
    three, three_subs = _story(desk, a, 4)
    four, four_subs = _story(desk, a, 4)
    answers: list[Any] = []
    gate = threading.Barrier(2)

    def send(task: str) -> None:
        gate.wait()
        answers.append(fields(desk, task, {"topic_id": b}))

    threads = [threading.Thread(target=send, args=(task,)) for task in (three, four)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert sorted(answer.status_code for answer in answers) == [200, 200], [answer.text for answer in answers]
    assert [_followers_audited(desk, task) for task in (*three_subs, *four_subs)] == [1] * 8
    assert {stored(desk, task)[4] for task in (*three_subs, *four_subs)} == {b}


def test_a_sub_task_written_while_its_parent_moves_keeps_both_writes(desk: Desk) -> None:
    a, b = topic(desk), topic(desk)
    assert start(desk, b).status_code == 200
    story, subs = _story(desk, a, 2)
    # the sub-task's own write holds its row; the parent's move waits for it and then moves it too
    found = _race(
        desk,
        lambda connection: connection.execute("UPDATE hub.task SET urgency = 'urgent' WHERE id = %s", (subs[0],)),
        lambda: fields(desk, story, {"topic_id": b}),
    )
    assert found.status_code == 200, found.text
    assert desk.rows("SELECT urgency, topic_id FROM hub.task WHERE id = %s", subs[0])[0] == ("urgent", UUID(b))
    assert _followers_audited(desk, subs[0]) == 1
    # the parent's move holds the sub-tasks' rows; the sub-task's write through the route waits and lands after it
    found = _race(
        desk,
        lambda connection: connection.execute("UPDATE hub.task SET topic_id = %s WHERE id = %s", (a, story)),
        lambda: fields(desk, subs[1], {"urgency": "high"}),
    )
    assert found.status_code == 200, found.text
    assert found.json()["task"]["topic_id"] == a
    assert desk.rows("SELECT urgency, topic_id FROM hub.task WHERE id = %s", subs[1])[0] == ("high", UUID(a))


def test_a_deadlock_of_a_move_is_the_documented_conflict(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    a, b = topic(desk), topic(desk)
    story, _subs = _story(desk, a, 2)

    def deadlock(*_args: Any, **_kwargs: Any) -> None:
        raise psycopg.errors.DeadlockDetected("deadlock detected")

    monkeypatch.setattr(task_fields, "append_audits", deadlock)
    assert refusal(fields(desk, story, {"topic_id": b})) == (409, "conflict", {"reason": "hierarchy"})
    assert stored(desk, story)[4] == a


# -------------------------------------------------------------------------------------------------------- invariant 2


@pytest.mark.parametrize("count", [0, 1, 50])
def test_the_rows_of_a_move_reveal_no_unread_task(desk: Desk, count: int) -> None:
    a, b = topic(desk), topic(desk)
    assert start(desk, b).status_code == 200
    # a tree of the same topic in a workgroup the writer does not read (the admin's), which the move must not touch
    hidden, admin = second_wg(desk), desk.scene.admin
    hidden_story = capture(desk, admin, hidden)
    assert fields(desk, hidden_story, {"issue_type": "story", "topic_id": a}, actor=admin).status_code == 200
    for _ in range(3):
        sub = capture(desk, admin, hidden)
        assert fields(desk, sub, {"issue_type": "subtask", "parent_id": hidden_story}, actor=admin).status_code == 200
    story, subs = _story(desk, a, count)
    head = int(desk.rows("SELECT max(seq) FROM hub.audit")[0][0])
    assert fields(desk, story, {"topic_id": b}).status_code == 200
    found = desk.rows("SELECT seq, task_id, wg_id FROM hub.audit WHERE seq > %s ORDER BY seq", head)
    seqs = [row[0] for row in found]
    assert seqs == list(range(head + 1, head + 1 + len(found))), "the request's rows do not stand together"
    assert {str(row[1]) for row in found} == {story, *subs}
    assert {str(row[2]) for row in found} == {desk.wg}
    assert len(found) == 1 + count
