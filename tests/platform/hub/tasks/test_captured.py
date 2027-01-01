"""U-HUB-tasks (captured tasks, E-41, ADR-107): `POST /v1/tasks` with only the `task.meta`, the ticket fields of
`PUT /v1/tasks/{task}/fields`, the filters of `GET /v1/workgroups/{wg}/tasks`, the status on start, close and reopen,
the `topic.profile` kind, the main agents that skip a task without an agent, its attention record (`done/idle`: "No
agent" of the overview of the open tasks) and the overview filter and counters of the task dashboard (ADR-108)."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.attention import jobs as attention_jobs
from agent_hub.attention.derive import CATEGORIES, OVERVIEW, WORK_STATES, work_state_of
from agent_hub.attention.read import work_state_clause
from agent_hub.crypto.encoding import b64u_encode, canonical
from agent_hub.stream.publish import MemoryPublisher
from agent_hub.tasks import read
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.events.support import Json
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import Desk, audit_rows, frames, hints


def _topic(desk: Desk, author: Actor | None = None, ref: str | None = None) -> str:
    """A topic of the organization: a `topic.profile` event in its org scope."""
    topic = ref or new_id()
    event = desk.scene.org_event(author or desk.scene.writer, "topic.profile", ref=topic)
    response = desk.scene.post(author or desk.scene.writer, event)
    assert response.status_code == 200, response.text
    return topic


def _meta(desk: Desk, actor: Actor, task: str) -> Json:
    return desk.scene.wg_event(actor, "task.meta", task=task, scope_id=desk.wg, wg=desk.wg)


def _capture(desk: Desk, *, actor: Actor | None = None, task: str | None = None, **body: Any) -> Any:
    who = actor or desk.scene.writer
    task_id = task or new_id()
    return desk.create(who, task_id, events=[_meta(desk, who, task_id)], json_extra=body)


@pytest.fixture(autouse=True)
def _json_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    """`Desk.create` with extra body fields (`json_extra`)."""
    original = Desk.create

    def create(self: Desk, actor: Actor, task: str | None = None, *, json_extra: Any = None, **options: Any) -> Any:
        if not json_extra:
            return original(self, actor, task, **options)
        task_id = task or new_id()
        events = options.pop("events", None) or self.task_events(actor, task_id)
        body = {"task_id": task_id, "wg_id": options.pop("wg", None) or self.wg, "events": events, **json_extra}
        return actor.browser.post("/v1/tasks", json=body, **options)

    monkeypatch.setattr(Desk, "create", create)


def test_start_creates_the_main_session_without_a_first_prompt(desk: Desk, published: MemoryPublisher) -> None:
    """KONZEPT E-56 (`window new`): only the `task.meta` and `start`: the main session is created and placed as for a
    prompt, and Claude Code starts without one; with a prompt, an analysis or for the hosted orchestrator it is
    refused at `/start`."""
    published.clear()
    response = _capture(desk, start=True)
    assert response.status_code == 200, response.text
    body = response.json()
    task = body["task"]
    assert body["session"] is not None
    assert len(body["events"]) == 1
    assert task["main_session_id"] == body["session"]["session_id"]
    assert task["status"] == "inProgress"
    assert desk.rows("SELECT count(*) FROM hub.event WHERE task_id = %s AND kind = 'prompt'", task["task_id"]) == [(0,)]
    assert [hint["type"] for hint in hints(published)] == ["session.start"]
    initial = {"urgency": "normal", "assignee_id": None, "topic_id": None}  # the initial ticket fields (ADR-455)
    assert audit_rows(desk, "task.create")[-1][3] == {"origin": "browser", **initial}
    for refused in (
        desk.create(desk.scene.writer, json_extra={"start": True}),  # with its prompt
        _capture(desk, start=True, analysis={"scope": "wg"}),
        _capture(desk, start=True, orchestrator=True),
    ):
        assert refused.status_code == 400, refused.text
        assert refused.json()["detail"]["pointers"] == ["/start"]


def test_capturing_starts_no_agent(desk: Desk, published: MemoryPublisher) -> None:
    topic = _topic(desk)
    published.clear()
    response = _capture(desk, urgency="high", assignee_id=desk.scene.reader.id, topic_id=topic)
    assert response.status_code == 200, response.text
    body = response.json()
    task = body["task"]
    assert body["session"] is None
    assert len(body["events"]) == 1
    assert (task["state"], task["status"], task["main_session_id"]) == ("idle", "todo", None)
    assert (task["urgency"], task["assignee_id"], task["topic_id"]) == ("high", desk.scene.reader.id, topic)
    assert desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s", task["task_id"]) == [(0,)]
    assert desk.rows("SELECT state FROM hub.task_transition WHERE task_id = %s", task["task_id"]) == [("idle",)]
    assert hints(published) == []
    assert frames(published, "task")[-1]["status"] == "todo"
    assert audit_rows(desk, "task.create")[-1][3] == {
        "origin": "browser",
        "captured": True,
        "urgency": "high",
        "assignee_id": desk.scene.reader.id,
        "topic_id": topic,
    }
    # its attention record says that no agent works on it and it waits for the person it is assigned to (ADR-351;
    # without another person "No agent" of the start page, ADR-108); the main agents know no agent of it
    record = "SELECT category, reason, ref_kind, ref_id::text FROM hub.task_attention WHERE task_id = %s"
    assigned = [("needs_decision", "assigned", "user", desk.scene.reader.id)]
    assert desk.rows(record, task["task_id"]) == assigned
    assert attention_jobs.backfill(desk.hub) == 0
    # a captured task of before ADR-108 (no record) gets it from the backfill
    desk.execute("DELETE FROM hub.task_attention WHERE task_id = %s", task["task_id"])
    assert attention_jobs.backfill(desk.hub) == 1
    assert desk.rows(record, task["task_id"]) == assigned
    people = desk.scene.writer.browser.get(f"/v1/orgs/{desk.org}/people/agents")
    assert people.status_code == 200, people.text
    assert all(row["owner_id"] != desk.scene.writer.id for row in people.json()["people"])
    mine = desk.scene.writer.browser.get(f"/v1/orgs/{desk.org}/main-agents?owner={desk.scene.writer.id}")
    assert (mine.status_code, mine.json()["items"]) == (200, [])
    # other events under the known task ID: a conflict
    again = _capture(desk, task=task["task_id"])
    assert (again.status_code, again.json()) == (409, {"error": "id_conflict"})


def test_a_repeated_capture_answers_the_task(desk: Desk) -> None:
    writer = desk.scene.writer
    task = new_id()
    events = [_meta(desk, writer, task)]
    first = desk.create(writer, task, events=events, json_extra={"urgency": "low"})
    assert first.status_code == 200, first.text
    again = desk.create(writer, task, events=events, json_extra={"urgency": "low"})
    assert again.status_code == 200
    assert again.json()["replayed"] is True
    assert again.json()["session"] is None
    other = desk.create(writer, task, events=events, json_extra={"urgency": "urgent"})
    assert (other.status_code, other.json()) == (409, {"error": "id_conflict"})
    # the same capture repeated with `start` would answer without the session it asks for
    started = desk.create(writer, task, events=events, json_extra={"urgency": "low", "start": True})
    assert (started.status_code, started.json()) == (409, {"error": "id_conflict"})


def test_a_repeated_start_answers_the_task_with_its_session(desk: Desk) -> None:
    writer = desk.scene.writer
    task = new_id()
    events = [_meta(desk, writer, task)]
    first = desk.create(writer, task, events=events, json_extra={"start": True})
    assert first.status_code == 200, first.text
    again = desk.create(writer, task, events=events, json_extra={"start": True})
    assert again.status_code == 200, again.text
    assert again.json()["replayed"] is True
    assert again.json()["session"]["session_id"] == first.json()["session"]["session_id"]


@pytest.mark.parametrize(
    ("extra", "pointer"),
    [
        ({"urgency": "critical"}, "/urgency"),
        ({"assignee_id": "not-a-uuid"}, "/assignee_id"),
        ({"topic_id": "not-a-uuid"}, "/topic_id"),
        ({"analysis": {"scope": "wg"}}, "/analysis"),
    ],
)
def test_capture_refuses_malformed_fields(desk: Desk, extra: dict[str, Any], pointer: str) -> None:
    task = new_id()
    who = desk.scene.writer
    body = {"task_id": task, "wg_id": desk.wg, "events": [_meta(desk, who, task)], **extra}
    response = who.browser.post("/v1/tasks", json=body, extensions={"contract": False})
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["pointers"] == [pointer]


def test_capture_refuses_unknown_people_and_topics(desk: Desk) -> None:
    cases: list[tuple[str, str]] = [
        ("assignee_id", desk.scene.stranger.id),
        ("assignee_id", desk.scene.device.id),
        ("topic_id", new_id()),
    ]
    for name, value in cases:
        pointer = f"/{name}"
        field: dict[str, Any] = {name: value}
        response = _capture(desk, urgency="normal", **field)
        assert response.status_code == 400, response.text
        assert response.json()["detail"]["pointers"] == [pointer]


def test_an_agent_task_carries_the_same_fields(desk: Desk) -> None:
    topic = _topic(desk, desk.scene.reader)
    response = desk.create(desk.scene.writer, json_extra={"urgency": "urgent", "topic_id": topic})
    assert response.status_code == 200, response.text
    task = response.json()["task"]
    assert (task["status"], task["urgency"], task["topic_id"], task["assignee_id"]) == (
        "inProgress",
        "urgent",
        topic,
        None,
    )
    assert response.json()["session"] is not None


def test_the_first_prompt_starts_the_agent(desk: Desk, published: MemoryPublisher) -> None:
    response = _capture(desk)
    task = response.json()["task"]["task_id"]
    published.clear()
    started = desk.prompt(desk.scene.writer, task)
    assert started.status_code == 200, started.text
    row = desk.task(task)
    assert row["status"] == "inProgress"
    assert row["main_session_id"] == started.json()["session_id"]
    assert row["state"] in ("scheduling", "starting")
    assert hints(published, kind="session.start")
    assert desk.rows("SELECT count(*) FROM hub.task_attention WHERE task_id = %s", task) == [(1,)]


def test_fields_change_and_are_audited(desk: Desk, published: MemoryPublisher) -> None:
    task = _capture(desk).json()["task"]["task_id"]
    topic = _topic(desk)
    published.clear()
    path = f"/v1/tasks/{task}/fields"
    body = {"urgency": "urgent", "assignee_id": desk.scene.admin.id, "topic_id": topic, "status": "inProgress"}
    response = desk.scene.writer.browser.put(path, json=body)
    assert response.status_code == 200, response.text
    row = response.json()["task"]
    assert (row["urgency"], row["assignee_id"], row["topic_id"], row["status"], row["state"]) == (
        "urgent",
        desk.scene.admin.id,
        topic,
        "inProgress",
        "idle",
    )
    assert frames(published, "task")[-1]["urgency"] == "urgent"
    assert audit_rows(desk, "task.fields")[-1][3] == {
        "urgency": "urgent",
        "assignee_id": desk.scene.admin.id,
        "topic_id": topic,
        "status": "inProgress",
    }
    # the same values again change nothing; clearing person and topic does
    published.clear()
    same = desk.scene.writer.browser.put(path, json={"urgency": "urgent"})
    assert same.status_code == 200
    assert frames(published, "task") == []
    cleared = desk.scene.writer.browser.put(path, json={"assignee_id": None, "topic_id": None})
    assert (cleared.json()["task"]["assignee_id"], cleared.json()["task"]["topic_id"]) == (None, None)
    assert audit_rows(desk, "task.fields")[-1][3] == {"assignee_id": None, "topic_id": None}


def test_completed_closes_and_todo_reopens(desk: Desk, published: MemoryPublisher) -> None:
    task, main = desk.started()
    desk.walk(main, "prompt_delivering", "working")
    published.clear()
    path = f"/v1/tasks/{task}/fields"
    done = desk.scene.writer.browser.put(path, json={"status": "completed"})
    assert done.status_code == 200, done.text
    assert (done.json()["task"]["state"], done.json()["task"]["status"]) == ("closed", "completed")
    assert desk.session(main)["state"] == "stopping"
    assert [item["session_id"] for item in hints(published, kind="session.control")] == [main]
    assert audit_rows(desk, "task.close")[-1][3] == {"by": "user"}
    reopened = desk.scene.writer.browser.put(path, json={"status": "todo"})
    row = reopened.json()["task"]
    assert (row["state"], row["status"], row["closed_at"]) == ("idle", "todo", None)
    # reopened by its status: its record leaves done/closed (no agent works on it until the next prompt)
    assert desk.rows("SELECT category, reason FROM hub.task_attention WHERE task_id = %s", task) == [("done", "idle")]
    # a follow-up prompt starts a new main session: inProgress again
    desk.transition(main, "stopped")
    assert desk.prompt(desk.scene.writer, task).status_code == 200
    assert desk.task(task)["status"] == "inProgress"


def test_a_captured_task_completes_without_an_agent(desk: Desk) -> None:
    task = _capture(desk).json()["task"]["task_id"]
    done = desk.scene.writer.browser.put(f"/v1/tasks/{task}/fields", json={"status": "completed"})
    assert (done.json()["task"]["state"], done.json()["task"]["status"]) == ("closed", "completed")
    record = "SELECT category, reason FROM hub.task_attention WHERE task_id = %s"
    assert desk.rows(record, task) == [("done", "closed")]
    back = desk.scene.writer.browser.put(f"/v1/tasks/{task}/fields", json={"status": "inProgress"})
    assert (back.json()["task"]["state"], back.json()["task"]["status"]) == ("idle", "inProgress")
    # reopened without an agent: open again, and nobody started an agent on it (HOT-53: "Not started")
    assert desk.rows(record, task) == [("done", "unstarted")]


def test_close_and_reopen_keep_the_status(desk: Desk) -> None:
    """The trigger of migration 0044: every path that closes or reopens keeps closed ⇔ completed."""
    task, main = desk.started()
    closed = desk.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert closed.json()["task"]["status"] == "completed"
    desk.transition(main, "stopped")
    assert desk.prompt(desk.scene.writer, task).status_code == 200
    assert desk.task(task)["status"] == "inProgress"
    # a write that names a state only (the previous hub code)
    desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", task)
    assert desk.rows("SELECT status FROM hub.task WHERE id = %s", task) == [("completed",)]
    desk.execute("UPDATE hub.task SET state = 'idle', closed_at = NULL WHERE id = %s", task)
    assert desk.rows("SELECT status FROM hub.task WHERE id = %s", task) == [("inProgress",)]


def test_fields_rights_and_form(desk: Desk) -> None:
    task = _capture(desk).json()["task"]["task_id"]
    path = f"/v1/tasks/{task}/fields"
    for actor in (desk.scene.reader, desk.scene.stranger):
        response = actor.browser.put(path, json={"urgency": "low"})
        assert (response.status_code, response.json()) == (403, {"error": "forbidden"})
    assert desk.scene.writer.browser.put(f"/v1/tasks/{new_id()}/fields", json={"urgency": "low"}).status_code == 404
    for body, pointer in (
        ({}, ""),
        ({"status": "done"}, "/status"),
        ({"urgency": "critical"}, "/urgency"),
        ({"assignee_id": "x"}, "/assignee_id"),
        ({"topic_id": new_id()}, "/topic_id"),
        ({"assignee_id": desk.scene.stranger.id}, "/assignee_id"),
    ):
        response = desk.scene.writer.browser.put(path, json=body, extensions={"contract": False})
        assert response.status_code == 400, (body, response.text)
        assert response.json()["detail"]["pointers"] == [pointer]


def test_the_list_filters_by_the_fields(desk: Desk) -> None:
    topic = _topic(desk)
    first = _capture(desk, urgency="high", assignee_id=desk.scene.reader.id, topic_id=topic).json()["task"]["task_id"]
    second = _capture(desk).json()["task"]["task_id"]
    third, main = desk.started()
    desk.transition(main, "working")
    base = f"/v1/workgroups/{desk.wg}/tasks?order=activity"

    def listed(query: str) -> list[str]:
        response = desk.scene.reader.browser.get(f"{base}&{query}")
        assert response.status_code == 200, response.text
        return [row["task_id"] for row in response.json()["tasks"]]

    assert listed("status=todo") == [second, first]
    assert listed("status=inProgress") == [third]
    assert listed("urgency=high") == [first]
    assert listed(f"assignee={desk.scene.reader.id}") == [first]
    assert listed("assignee=none") == [third, second]
    assert listed(f"topic={topic}") == [first]
    assert listed("topic=none&status=todo") == [second]
    assert listed("state=idle&urgency=normal") == [second]
    # the overview of the open tasks (the start page's three groups, ADR-108): captured tasks have no agent; the one
    # captured for another person waits for that person (ADR-351)
    assert listed("overview=no_agent") == [second]
    assert listed("overview=working") == [third]
    assert listed("overview=waiting") == [first]
    assert listed("overview=waiting&urgency=high") == [first]
    assert listed("overview=no_agent&urgency=high") == []
    # the same tasks by situation (HOT-53): it waits for the reader as a person, nobody started the other one
    assert listed("situation=person") == [first]
    assert listed("situation=todo") == [second]
    assert listed("situation=working") == [third]
    assert listed("situation=todo&urgency=high") == []
    for query, pointer in (
        ("status=done", "/status"),
        ("urgency=x", "/urgency"),
        ("assignee=x", "/assignee"),
        ("topic=x", "/topic"),
        ("overview=no-agent", "/overview"),
        ("situation=closed", "/situation"),
    ):
        response = desk.scene.reader.browser.get(f"{base}&{query}", extensions={"contract": False})
        assert response.status_code == 400, query
        assert response.json()["detail"]["pointers"] == [pointer]


def _dashboard(desk: Desk) -> dict[str, str]:
    """Four tasks a second apart: a captured urgent task without a person, a captured normal one of the reader, an
    agent task (inProgress) and a completed captured one."""
    found: dict[str, str] = {}
    tasks: list[tuple[str, dict[str, Any]]] = [
        ("urgent", {"urgency": "urgent"}),
        ("mine", {"assignee_id": desk.scene.reader.id}),
        ("done", {}),
    ]
    for name, extra in tasks:
        desk.hub.clock.advance(1)
        found[name] = _capture(desk, **extra).json()["task"]["task_id"]
    desk.hub.clock.advance(1)
    found["agent"], _ = desk.started()
    desk.hub.clock.advance(1)
    response = desk.scene.writer.browser.put(f"/v1/tasks/{found['done']}/fields", json={"status": "completed"})
    assert response.status_code == 200, response.text
    return found


def test_the_dashboard_counters(desk: Desk) -> None:
    """ADR-108 section 1: per status the tasks matching every filter but the status, per urgency every filter
    but the urgency, per overview of the open tasks every filter but the overview, total all of them."""
    found = _dashboard(desk)
    base = f"/v1/orgs/{desk.org}/tasks/counts"

    def counted(query: str = "") -> dict[str, Any]:
        response = desk.scene.reader.browser.get(f"{base}?{query}" if query else base)
        assert response.status_code == 200, response.text
        return dict(response.json())

    everything = counted()
    assert everything == {
        "by_status": {"todo": 2, "inProgress": 1, "completed": 1},
        "by_urgency": {"low": 0, "normal": 3, "high": 0, "urgent": 1},
        # the agent task waits for its start; the open captured task of the reader waits for the reader (ADR-351), the
        # other one has no agent; the completed one is not open
        "by_overview": {"working": 0, "pending": 1, "unknown": 0, "waiting": 1, "no_agent": 1},
        # the same tasks by situation (HOT-53): it waits for the reader as a person, nobody started the other one
        "by_situation": {
            "answer": 0,
            "person": 1,
            "merge": 0,
            "decision": 0,
            "stuck": 0,
            "paused": 0,
            "pull": 0,
            "result": 0,
            "todo": 1,
            "unknown": 0,
            "pending": 1,
            "working": 0,
        },
        # the task states of DFX Work (DFX-WORK-STATES): the same open tasks, and the completed one closed today
        "by_work_state": {
            "merge": 0,
            "waiting": 1,
            "working": 0,
            "pending": 1,
            "unknown": 0,
            "noagent": 1,
            "done": 1,
        },
        "done_today": 1,
        "total": 4,
    }
    assert counted("situation=person")["total"] == 1
    # the task states ignore the overview and the situation, as the situations do, and follow the other filters
    assert counted("situation=person")["by_work_state"] == everything["by_work_state"]
    assert counted("urgency=urgent")["by_work_state"] == {
        "merge": 0,
        "waiting": 0,
        "working": 0,
        "pending": 0,
        "unknown": 0,
        "noagent": 1,
        "done": 0,
    }
    assert counted("state=closed")["by_work_state"] == {**dict.fromkeys(WORK_STATES, 0), "done": 1}
    assert counted("situation=todo")["by_status"] == {"todo": 1, "inProgress": 0, "completed": 0}
    no_agent = counted("overview=no_agent")
    assert (no_agent["by_overview"], no_agent["by_status"], no_agent["total"]) == (
        everything["by_overview"],
        {"todo": 1, "inProgress": 0, "completed": 0},
        1,
    )
    assert counted("urgency=urgent")["by_overview"] == {**dict.fromkeys(OVERVIEW, 0), "no_agent": 1}
    assert counted("overview=waiting")["total"] == 1
    # a task without a record yet is in no overview (the backfill derives it)
    desk.execute("DELETE FROM hub.task_attention WHERE task_id = %s", found["agent"])
    assert counted()["by_overview"] == {**dict.fromkeys(OVERVIEW, 0), "waiting": 1, "no_agent": 1}
    assert attention_jobs.backfill(desk.hub) == 1
    todo = counted("status=todo")
    assert (todo["by_status"], todo["by_urgency"]["normal"], todo["by_urgency"]["urgent"], todo["total"]) == (
        everything["by_status"],
        1,
        1,
        2,
    )
    urgent = counted("urgency=urgent")
    assert (urgent["by_status"]["todo"], urgent["by_status"]["inProgress"], urgent["total"]) == (1, 0, 1)
    assert urgent["by_urgency"] == everything["by_urgency"]
    assert counted(f"assignee={desk.scene.reader.id}")["total"] == 1
    assert counted("assignee=none&topic=none")["total"] == 3
    assert counted("state=closed")["by_status"] == {"todo": 0, "inProgress": 0, "completed": 1}
    assert counted(f"wg={desk.wg}") == everything
    # a workgroup the caller does not read, another organization, a stranger
    assert desk.scene.reader.browser.get(f"{base}?wg={new_id()}").status_code == 404
    assert desk.scene.stranger.browser.get(base).status_code in (403, 404)
    for query, pointer in (
        ("status=done", "/status"),
        ("urgency=x", "/urgency"),
        ("assignee=x", "/assignee"),
        ("topic=x", "/topic"),
        ("wg=x", "/wg"),
        ("state=x", "/state"),
        ("overview=idle", "/overview"),
    ):
        response = desk.scene.reader.browser.get(f"{base}?{query}", extensions={"contract": False})
        assert response.status_code == 400, query
        assert response.json()["detail"]["pointers"] == [pointer]


def test_finished_today_counts_the_closes_of_the_readers_day(desk: Desk) -> None:
    """DFX-WORK-STATES: `done_today` is the part of `done` closed at or after the start of the reader's day (UTC
    without `tz`); a task closed the day before is still `done`, not of today."""
    found = _dashboard(desk)
    base = f"/v1/orgs/{desk.org}/tasks/counts"

    def counted(path: str = base) -> dict[str, Any]:
        response = desk.scene.reader.browser.get(path)
        assert response.status_code == 200, response.text
        return dict(response.json())

    for path in (base, "/v1/me/tasks/counts"):
        today = counted(path)
        assert (today["by_work_state"]["done"], today["done_today"]) == (1, 1), path
    # the close of a closed task is its record's `since`: a day earlier it is no close of today
    desk.execute("UPDATE hub.task_attention SET since = since - interval '1 day' WHERE task_id = %s", found["done"])
    for path in (base, "/v1/me/tasks/counts"):
        earlier = counted(path)
        assert (earlier["by_work_state"]["done"], earlier["done_today"]) == (1, 0), path


def test_the_list_of_finished_today_holds_the_tasks_done_today_counts(desk: Desk) -> None:
    """DFX-WORK-STATES: `done_today=<zone>` keeps in the list exactly the tasks `done_today` counts for a counters
    request in the same zone (`UTC`: one without `tz`), with the other filters; a close of the day before is in none;
    a value that is no zone is refused at `/done_today`."""
    found = _dashboard(desk)
    reader = desk.scene.reader.browser
    counts = f"/v1/orgs/{desk.org}/tasks/counts"

    def listed(query: str) -> set[str]:
        response = reader.get(f"/v1/workgroups/{desk.wg}/tasks?{query}")
        assert response.status_code == 200, response.text
        return {row["task_id"] for row in response.json()["tasks"]}

    def counted(query: str = "") -> int:
        response = reader.get(f"{counts}?{query}" if query else counts)
        assert response.status_code == 200, response.text
        return int(response.json()["done_today"])

    assert listed("done_today=UTC") == {found["done"]}
    assert counted() == 1
    # the reader's day of another zone: the list holds as many as the counters of that zone count, whatever the time
    for zone in ("Europe/Zurich", "Pacific/Kiritimati", "Pacific/Pago_Pago"):
        assert len(listed(f"done_today={zone}")) == counted(f"tz={zone}"), zone
        assert listed(f"done_today={zone}") <= {found["done"]}, zone
    # the other filters still apply
    assert listed("done_today=UTC&work_state=waiting") == set()
    assert listed("done_today=UTC&urgency=urgent") == set()
    # the close is the record's `since`: a day earlier it is no close of today
    desk.execute("UPDATE hub.task_attention SET since = since - interval '1 day' WHERE task_id = %s", found["done"])
    assert (listed("done_today=UTC"), counted()) == (set(), 0)
    assert listed("work_state=done") == {found["done"]}
    for value in ("1", "utc", "localtime", "Europe/Nowhere"):
        response = reader.get(f"/v1/workgroups/{desk.wg}/tasks?done_today={value}", extensions={"contract": False})
        assert response.status_code == 400, value
        assert response.json()["detail"]["pointers"] == ["/done_today"], value


@switched_off
def test_finished_today_is_a_parameter_also_without_work_management(desk: Desk) -> None:
    """DFX-WORK-STATES: the counters count `done_today` also while `work_management` is off (in UTC), so the list
    takes `done_today` then too - the zone is its value, never the gated `tz`."""
    found = _dashboard(desk)
    response = desk.scene.reader.browser.get(f"/v1/workgroups/{desk.wg}/tasks?done_today=UTC")
    assert response.status_code == 200, response.text
    assert [row["task_id"] for row in response.json()["tasks"]] == [found["done"]]


def _relations(node: dict[str, Any], init: bool = False) -> list[tuple[str, bool]]:
    """Every relation a plan node and its children scan, with whether an `InitPlan` above it computes it once."""
    inside = init or node.get("Parent Relationship") == "InitPlan"
    found = [(str(node["Relation Name"]), inside)] if "Relation Name" in node else []
    return found + [item for child in node.get("Plans", []) for item in _relations(child, inside)]


def test_finished_today_reads_the_ids_once_also_in_the_generic_plan(desk: Desk) -> None:
    """ADR-1191 (inventory M56): from the sixth request on a connection psycopg prepares the list's statement and
    PostgreSQL may run its generic plan, which knows no instant. `done_today` reads the IDs of the workgroup's closed
    tasks once, as one value of the statement (an `InitPlan`), so that plan never probes the record of each task of the
    workgroup; the same statement holds the same tasks."""
    found = _dashboard(desk)
    wg = UUID(desk.wg)
    since = desk.hub.clock() - timedelta(days=1)
    more, values = read.TicketFilter(closed_since=since).clauses(wg)
    statement = f"SELECT t.id FROM hub.task t WHERE t.wg_id = %s AND {' AND '.join(more)} ORDER BY t.created_at DESC"
    numbered = statement
    for number in range(1, statement.count("%s") + 1):
        numbered = numbered.replace("%s", f"${number}", 1)
    with desk.hub.pool.connection() as connection:
        ((explained,),) = connection.execute(f"EXPLAIN (GENERIC_PLAN, FORMAT JSON) {numbered}").fetchall()
        plan = json.loads(explained) if isinstance(explained, str) else explained
        rows = [str(row[0]) for row in connection.execute(statement, [wg, *values]).fetchall()]
    scanned = _relations(plan[0]["Plan"])
    assert ("task_attention", True) in scanned, scanned
    assert ("task_attention", False) not in scanned, scanned
    assert rows == [found["done"]]


def test_the_filter_of_a_task_state_holds_the_records_the_state_names(desk: Desk) -> None:
    """DFX-WORK-STATES: the condition of each task state holds exactly the records `work_state_of` gives that state,
    for every reason of every category and the closed task."""
    with desk.hub.pool.connection() as connection:
        for category, (_order, reasons) in CATEGORIES.items():
            for reason in reasons:
                for state in WORK_STATES:
                    clause, values = work_state_clause(state)
                    found = connection.execute(
                        f"SELECT {clause} FROM (VALUES (%s::text, %s::text)) AS a(category, reason)",
                        [*values, category, reason],
                    ).fetchone()
                    assert found is not None
                    assert found[0] is (work_state_of(category, reason) == state), (category, reason, state)


def test_the_list_and_the_counters_of_a_task_state_hold_the_same_tasks(desk: Desk) -> None:
    """DFX-WORK-STATES: `work_state` keeps in the list exactly the tasks `by_work_state` counts for that state; the
    counters take it as a filter of every counter but the overviews, situations and states; another value is refused."""
    found = _dashboard(desk)
    counts = f"/v1/orgs/{desk.org}/tasks/counts"
    reader = desk.scene.reader.browser

    def listed(state: str) -> set[str]:
        response = reader.get(f"/v1/workgroups/{desk.wg}/tasks?work_state={state}")
        assert response.status_code == 200, response.text
        return {row["task_id"] for row in response.json()["tasks"]}

    everything = reader.get(counts).json()
    expected = {
        "merge": set(),
        "waiting": {found["mine"]},
        "working": set(),
        "pending": {found["agent"]},
        "unknown": set(),
        "noagent": {found["urgent"]},
        "done": {found["done"]},
    }
    for state, tasks in expected.items():
        assert listed(state) == tasks, state
        assert everything["by_work_state"][state] == len(tasks), state
        narrowed = reader.get(f"{counts}?work_state={state}").json()
        assert narrowed["total"] == len(tasks), state
        assert (narrowed["by_work_state"], narrowed["by_situation"]) == (
            everything["by_work_state"],
            everything["by_situation"],
        )
        across = reader.get(f"/v1/me/tasks/counts?work_state={state}").json()
        assert across["total"] == len(tasks), state
    assert reader.get(f"{counts}?work_state=done&urgency=urgent").json()["total"] == 0
    for path in (counts, f"/v1/workgroups/{desk.wg}/tasks", "/v1/me/tasks/counts"):
        response = reader.get(f"{path}?work_state=no_agent", extensions={"contract": False})
        assert response.status_code == 400, path
        assert response.json()["detail"]["pointers"] == ["/work_state"]


def test_the_list_by_urgency(desk: Desk) -> None:
    """ADR-108 section 2: `order=urgency`, the most urgent first, then the latest activity, paged."""
    found = _dashboard(desk)
    base = f"/v1/workgroups/{desk.wg}/tasks?order=urgency&limit=1"
    seen: list[str] = []
    target = base
    while True:
        response = desk.scene.reader.browser.get(target)
        assert response.status_code == 200, response.text
        seen += [row["task_id"] for row in response.json()["tasks"]]
        cursor = response.json()["next_before"]
        if cursor is None:
            break
        target = f"{base}&before={cursor}"
    assert seen == [found["urgent"], found["done"], found["agent"], found["mine"]]
    task = new_id()
    unknown_rank = b64u_encode(canonical({"at": 0, "id": task, "rank": 9}))
    # the fields of a valid cursor, but not in its canonical form
    other_form = b64u_encode(json.dumps({"rank": 1, "id": task, "at": 0}).encode())
    for cursor in ("x", "e30", "eyJhdCI6MCwiaWQiOiIwMCIsInJhbmsiOjl9", unknown_rank, other_form):
        response = desk.scene.reader.browser.get(f"{base}&before={cursor}", extensions={"contract": False})
        assert (response.status_code, response.json()["detail"]["pointers"]) == (400, ["/before"])
    response = desk.scene.reader.browser.get(
        f"/v1/workgroups/{desk.wg}/tasks?order=title", extensions={"contract": False}
    )
    assert response.status_code == 400


def test_topics_are_written_by_every_member(desk: Desk) -> None:
    topic = new_id()
    _topic(desk, desk.scene.reader, topic)
    renamed = _topic(desk, desk.scene.admin, topic)
    assert renamed == topic
    found = desk.scene.reader.browser.get(f"/v1/scopes/{desk.org}/events?kinds=topic.profile")
    assert found.status_code == 200
    assert [item["event"]["header"]["ref"] for item in found.json()["events"]] == [topic, topic]
    stranger = desk.scene.org_event(desk.scene.stranger, "topic.profile", ref=new_id())
    assert desk.scene.post(desk.scene.stranger, stranger).status_code in (400, 403)
