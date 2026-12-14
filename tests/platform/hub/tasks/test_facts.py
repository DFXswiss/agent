"""U-HUB-tasks (facts): the facts of tasks and sessions the hub computes once for every client
(contracts/changes/TASK-SESSION-FACTS.md, KONZEPT E-58) - runtime, last change, actions, running state, controls,
effective profile, the ended session's interruption, the newest model switch and the device's presence - on the
routes, the live frames and the shared fixture `task-get.response/valid/facts.json` that the web client's and the
agent tool's tests show as well."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.profiles import model, store
from agent_hub.sessions import rows
from agent_hub.stream.publish import MemoryPublisher
from agent_hub.tasks import read
from tests.platform.hub.conftest import contracts_registry
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk, frames

Json = dict[str, Any]
FIXTURES = Path(__file__).resolve().parents[4] / "contracts" / "fixtures" / "api"
SHARED = FIXTURES / "task-get.response" / "valid" / "facts.json"
REVIEW: Json = {"name": "review", "operations": ["github.comment", "review.verdict"], "reads": "workgroup"}
OPEN_ACTIONS = ["close", "rename_agent", "set_identity", "set_profile", "set_modes"]
MERGE: Json = {"name": "merge", "operations": ["github.merge", "review.verdict"], "reads": "task"}


def answer(desk: Desk, task: str) -> Json:
    response = desk.scene.writer.browser.get(f"/v1/tasks/{task}")
    assert response.status_code == 200, response.text
    body: Json = response.json()
    contracts_registry().validate("api/task-get.response.json", body)
    return body


def session_answer(desk: Desk, session: str) -> Json:
    response = desk.scene.writer.browser.get(f"/v1/sessions/{session}")
    assert response.status_code == 200, response.text
    body: Json = response.json()
    contracts_registry().validate("api/session-get.response.json", body)
    return body


def test_runtime_ends_with_the_end_runs_with_the_clock_and_else_is_not_shown() -> None:
    start = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
    assert rows.runtime(start, start + timedelta(seconds=3723, microseconds=999), False) == {
        "runtime_ms": 3_723_000,
        "runtime_since": None,
    }
    # an end before the start (clocks of two writers) is no negative runtime
    assert rows.runtime(start, start - timedelta(seconds=1), True)["runtime_ms"] == 0
    assert rows.runtime(start, None, True) == {"runtime_ms": None, "runtime_since": "2026-11-21T12:00:00.000Z"}
    assert rows.runtime(start, None, False) == {"runtime_ms": None, "runtime_since": None}


def test_the_actions_of_a_task_follow_its_state() -> None:
    main = str(new_id())
    assert rows.task_actions("closed", None, main, None) == []
    assert rows.task_actions("working", None, main, None) == OPEN_ACTIONS
    # an analysis task never changes its profile; a task without a main session may start an agent
    assert rows.task_actions("idle", {"scope": "wg"}, None, None) == [
        "close",
        "rename_agent",
        "set_identity",
        "set_modes",
        "start_agent",
    ]
    # a task with the built-in orchestrator never changes its profile either (ADR-320 section 3); another profile may
    orchestrator = {"name": "orchestrator", "operations": [], "reads": "all"}
    assert rows.task_actions("working", None, main, orchestrator) == [
        "close",
        "rename_agent",
        "set_identity",
        "set_modes",
    ]
    assert rows.task_actions("working", None, main, {"name": "review", "operations": [], "reads": "all"}) == (
        OPEN_ACTIONS
    )


def test_running_and_controls_follow_the_session_state() -> None:
    assert rows.session_facts("requested") == {"running": True, "controls": ["stop"]}
    assert rows.session_facts("working") == {"running": True, "controls": ["interrupt", "stop"]}
    assert rows.session_facts("suspended") == {"running": True, "controls": ["stop"]}
    assert rows.session_facts("stopping") == {"running": True, "controls": []}
    assert rows.session_facts("stopped") == {"running": False, "controls": []}
    assert rows.session_facts("failed") == {"running": False, "controls": []}


def test_the_shared_fixture_is_what_the_hub_computes() -> None:
    """The committed fixture the web client renders and the agent tool prints: valid, and every fact in it is what
    the hub's own functions compute from the fixture's stored fields."""
    body: Json = json.loads(SHARED.read_text(encoding="utf-8"))
    contracts_registry().validate("api/task-get.response.json", body)
    task = body["task"]
    times = {name: parse_time(task[name]) for name in ("created_at", "state_at", "last_activity_at")}
    assert task["last_change_at"] == format_time(max(times["state_at"], times["last_activity_at"]))
    assert {key: task[key] for key in ("runtime_ms", "runtime_since")} == rows.runtime(
        times["created_at"], None, task["state"] != "closed"
    )
    assert task["actions"] == rows.task_actions(
        task["state"], task["analysis"], task["main_session_id"], task["agent_profile"]
    )
    by_id = {item["session"]["session_id"]: item["session"] for item in body["sessions"]}
    for session in by_id.values():
        assert {key: session[key] for key in ("running", "controls")} == rows.session_facts(session["state"])
        ended = None if session["ended_at"] is None else parse_time(session["ended_at"])
        clock = session["running"] and session["state"] != "suspended"
        assert {key: session[key] for key in ("runtime_ms", "runtime_since")} == rows.runtime(
            parse_time(session["first_working_at"] or session["created_at"]), ended, clock
        )
        chain, current = [], session
        while current is not None:
            chain.append(current["agent_profile"])
            current = by_id.get(current["parent_session_id"] or "")
        found = store.intersect(
            profile for profile in map(model.from_json, [*chain, task["agent_profile"]]) if profile is not None
        )
        assert session["effective_profile"] == (None if found is None else found.as_json())


def test_task_and_session_rows_carry_the_facts_on_routes_and_frames(desk: Desk, published: MemoryPublisher) -> None:
    desk.online(desk.scene.device)
    task, main = desk.started()
    body = answer(desk, task)
    row, session = body["task"], body["sessions"][0]["session"]
    assert row["last_change_at"] == max(row["state_at"], row["last_activity_at"])
    assert (row["runtime_ms"], row["runtime_since"]) == (None, row["created_at"])
    assert row["actions"] == OPEN_ACTIONS
    assert (session["running"], session["controls"]) == (True, ["stop"])
    assert session["runtime_since"] == session["created_at"]
    assert session["effective_profile"] is None
    assert body["model_switch"] is None
    published.clear()
    desk.walk(main, "prompt_delivering", "working")
    working = frames(published, "session")[-1]["session"]
    assert working["controls"] == ["interrupt", "stop"]
    assert working["runtime_since"] == working["first_working_at"]
    desk.hub.clock.advance(5)
    desk.transition(main, "suspended")
    paused = desk.session(main)
    assert (paused["running"], paused["runtime_ms"], paused["runtime_since"]) == (True, None, None)
    desk.hub.clock.advance(5)
    desk.transition(main, "stopped")
    ended = desk.session(main)
    assert (ended["running"], ended["controls"], ended["runtime_since"]) == (False, [], None)
    assert ended["runtime_ms"] == (parse_time(ended["ended_at"]) - parse_time(ended["first_working_at"])) // timedelta(
        milliseconds=1
    )
    published.clear()
    desk.hub.clock.advance(7)
    closing = desk.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert closing.status_code == 200, closing.text
    closed = frames(published, "task")[-1]
    assert closed["actions"] == []
    assert closed["runtime_ms"] == (parse_time(closed["closed_at"]) - parse_time(closed["created_at"])) // timedelta(
        milliseconds=1
    )
    assert closed["runtime_since"] is None


def test_an_ended_session_is_no_longer_interrupted(desk: Desk) -> None:
    desk.online(desk.scene.device)
    task, main = desk.started()
    desk.walk(main, "prompt_delivering", "working")
    since = desk.hub.clock()
    desk.execute("UPDATE hub.session SET interrupted_at = %s WHERE id = %s", since, main)
    assert desk.session(main)["interrupted_at"] == format_time(since)
    desk.transition(main, "stopped")
    assert desk.session(main)["interrupted_at"] is None
    assert answer(desk, task)["sessions"][0]["session"]["interrupted_at"] is None


def test_the_effective_profile_is_served_for_every_session(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    many = store.effective_many

    def counted(connection: Any, ids: Any, **options: Any) -> Any:
        calls.append(len(ids))
        return many(connection, ids, **options)

    monkeypatch.setattr(store, "effective_many", counted)
    desk.online(desk.scene.device)
    task, main = desk.started()
    # the task's snapshot as `PUT /v1/tasks/{task}/agent-profile` stores it (tests/platform/hub/profiles)
    desk.execute("UPDATE hub.task SET agent_profile = %s WHERE id = %s", Jsonb(REVIEW), task)
    child = new_id()
    desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at, agent_profile) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, 'working', %s, %s)",
        child,
        task,
        desk.org,
        desk.wg,
        desk.scene.writer.id,
        desk.scene.device.id,
        main,
        desk.hub.clock(),
        Jsonb(MERGE),
    )
    calls.clear()
    sessions = {item["session"]["session_id"]: item["session"] for item in answer(desk, task)["sessions"]}
    # one query for the effective profiles of all the task's sessions
    assert calls == [2]
    assert sessions[main]["effective_profile"] == REVIEW
    # the child is named after its own snapshot and has no more than its task
    expected = {"name": "merge", "operations": ["review.verdict"], "reads": "task"}
    assert sessions[str(child)]["effective_profile"] == expected
    assert session_answer(desk, str(child))["session"]["effective_profile"] == expected
    with desk.hub.pool.connection() as connection:
        # the limit applies before anything is computed; a task without sessions asks nothing
        calls.clear()
        assert [item["session_id"] for item in rows.task_sessions(connection, task, 1)] == [main]
        assert calls == [1]
        assert rows.task_sessions(connection, new_id(), 5) == []
        assert calls == [1]
        # the frames of a profile change: every session with its newest transition (none yet for the child)
        calls.clear()
        sent = rows.task_session_frames(connection, task)
        assert calls == [2]
        assert [frame["session"]["session_id"] for frame in sent] == [main, str(child)]
        assert [frame["session"]["effective_profile"] for frame in sent] == [REVIEW, expected]
        assert sent[0]["transition"] == rows.session_frame(connection, main)["transition"] is not None
        assert sent[1]["transition"] is None
        for frame in sent:
            contracts_registry().validate("ws/sse/session.json", frame)
        # an unknown session is left out; the single read is the same rule
        found = store.effective_many(connection, [main, str(child), str(new_id())])
        assert {key: value.as_json() for key, value in found.items() if value is not None} == {
            main: REVIEW,
            str(child): expected,
        }
        assert store.effective(connection, new_id()) is None


def test_get_task_reads_at_most_sessions_max_sessions(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(read, "SESSIONS_MAX", 1)
    desk.online(desk.scene.device)
    task, main = desk.started()
    desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, 'working', %s)",
        new_id(),
        task,
        desk.org,
        desk.wg,
        desk.scene.writer.id,
        desk.scene.device.id,
        main,
        desk.hub.clock(),
    )
    assert [item["session"]["session_id"] for item in answer(desk, task)["sessions"]] == [main]


def test_the_task_names_its_newest_model_switch(desk: Desk) -> None:
    desk.online(desk.scene.device)
    task, main = desk.started()
    detail: Json = {
        "from_access": "subscription",
        "to_access": "api_key",
        "from_model": "claude-opus-5-5",
        "to_model": None,
        "cause": "exhausted",
        "until": "2026-11-21T13:00:00.000Z",
    }
    with desk.hub.pool.connection() as connection, connection.transaction():
        for cause in ("unusable", "exhausted"):
            desk.hub.clock.advance(1)
            append_audit(
                connection,
                AuditRow(
                    at=desk.hub.clock(),
                    actor_kind="device",
                    action="session.model_switched",
                    result="ok",
                    actor_id=UUID(desk.scene.device.id),
                    org_id=UUID(desk.org),
                    wg_id=UUID(desk.wg),
                    task_id=UUID(task),
                    session_id=UUID(main),
                    detail={**detail, "cause": cause},
                ),
            )
    found = answer(desk, task)["model_switch"]
    assert found == {"at": format_time(desk.hub.clock()), "session_id": main, **detail}


def test_the_session_names_whether_its_device_is_online(desk: Desk) -> None:
    desk.online(desk.scene.device)
    _task, main = desk.started()
    assert session_answer(desk, main)["device_online"] is True
    desk.offline(desk.scene.device)
    assert session_answer(desk, main)["device_online"] is False
    desk.execute("UPDATE hub.session SET device_id = NULL WHERE id = %s", main)
    assert session_answer(desk, main)["device_online"] is None
