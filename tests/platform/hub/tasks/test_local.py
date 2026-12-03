"""U-HUB-tasks (local sessions, E-47, ADR-308 second revision): `POST /v1/tasks` with `local_session: true` and no
placement - the starter's computer is no device -, `POST /v1/sessions/{session}/local` (state, heartbeat, control),
the text log of a local session written by its starter or the starter's agent (E7 `session_starter`), the silence of a
local session (`local_unreachable`), `POST /v1/sessions/{session}/input` and the prompts a live local session refuses;
the migration that ends the local sessions of the first version (0065)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.db.migrate import default_directory
from agent_hub.scheduler import reschedule
from agent_hub.sessions import localinput
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.agents.own import own_agent
from tests.platform.hub.events.support import Json
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import Desk, audit_rows, hints


def _local(desk: Desk, actor: Actor, *, task: str | None = None, **extra: Any) -> Any:
    task_id = task or new_id()
    meta = desk.scene.wg_event(actor, "task.meta", task=task_id, scope_id=desk.wg, wg=desk.wg)
    body = {"task_id": task_id, "wg_id": desk.wg, "events": [meta], "local_session": True, **extra}
    return actor.browser.post("/v1/tasks", json=body), meta


def _started(desk: Desk, actor: Actor | None = None) -> tuple[str, str]:
    response, _ = _local(desk, actor or desk.scene.writer)
    assert response.status_code == 200, response.text
    body = response.json()
    return body["task"]["task_id"], body["session"]["session_id"]


def _report(actor: Actor, session: str, state: str, **extra: Any) -> Any:
    return actor.browser.post(f"/v1/sessions/{session}/local", json={"state": state, **extra})


def _log(desk: Desk, actor: Actor, task: str, session: str, kind: str = "session.output") -> Json:
    fields = {"task": task, "session": session, "scope_id": desk.wg, "wg": desk.wg}
    return desk.scene.wg_event(actor, kind, **fields)


def _input(desk: Desk, actor: Actor, task: str, session: str, **extra: Any) -> Json:
    fields = {"task": task, "session": session, "scope_id": desk.wg, "wg": desk.wg, **extra}
    return desk.scene.wg_event(actor, "session.input", **fields)


def _post_events(actor: Actor, *events: Json) -> Any:
    return actor.browser.post("/v1/events", json={"events": [{"event": event} for event in events]})


def test_a_local_task_has_no_device(desk: Desk, published: MemoryPublisher) -> None:
    published.clear()
    response, meta = _local(desk, desk.scene.writer)
    assert response.status_code == 200, response.text
    body = response.json()
    session = body["session"]
    assert (session["state"], session["device_id"]) == ("requested", None)
    row = desk.session(session["session_id"])
    assert (row["local_session"], row["triggered_by"], row["device_id"]) == (True, desk.scene.writer.id, None)
    # no device is asked, no device state lists it
    assert hints(published, desk.scene.device, "session.start") == []
    assert hints(published, desk.scene.other_device, "session.start") == []
    assert audit_rows(desk, "task.create")[-1][3] == {
        "origin": "browser",
        "local": True,
        "urgency": "normal",
        "assignee_id": None,
        "topic_id": None,
    }
    task = body["task"]["task_id"]
    assert desk.rows("SELECT placement_device_id FROM hub.task WHERE id = %s", task) == [(None,)]
    # the same request again answers the task; without `local` it is a conflict
    again = desk.scene.writer.browser.post(
        "/v1/tasks", json={"task_id": task, "wg_id": desk.wg, "events": [meta], "local_session": True}
    )
    assert (again.status_code, again.json()["replayed"]) == (200, True)
    plain = desk.scene.writer.browser.post("/v1/tasks", json={"task_id": task, "wg_id": desk.wg, "events": [meta]})
    assert (plain.status_code, plain.json()) == (409, {"error": "id_conflict"})


def test_a_platform_task_replayed_as_local_is_a_conflict(desk: Desk) -> None:
    desk.online(desk.scene.device)
    task = new_id()
    created = desk.create(desk.scene.writer, task)
    assert created.status_code == 200, created.text
    response, _ = _local(desk, desk.scene.writer, task=task)
    assert (response.status_code, response.json()) == (409, {"error": "id_conflict"})


@pytest.mark.parametrize(
    "change",
    [
        {"events": "two"},
        {"placement": {"device_id": "device"}},  # the first version's form: a device is named
        {"analysis": {"scope": "wg"}},
    ],
)
def test_a_local_task_refuses_other_forms(desk: Desk, change: dict[str, Any]) -> None:
    writer = desk.scene.writer
    task = new_id()
    body: dict[str, Any] = {
        "task_id": task,
        "wg_id": desk.wg,
        "events": desk.task_events(writer, task)[:1],
        "local_session": True,
    }
    if change.get("events") == "two":
        body["events"] = desk.task_events(writer, task)
    elif "placement" in change:
        body["placement"] = {"device_id": desk.scene.device.id}
    else:
        body.update(change)
    response = writer.browser.post("/v1/tasks", json=body, extensions={"contract": False})
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["pointers"] == ["/local"]


def test_a_local_task_is_never_the_hosted_orchestrator(desk: Desk) -> None:
    writer = desk.scene.writer
    task = new_id()
    body = {
        "task_id": task,
        "wg_id": desk.wg,
        "events": desk.task_events(writer, task)[:1],
        "local_session": True,
        "orchestrator": True,
    }
    response = writer.browser.post("/v1/tasks", json=body)
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["pointers"] == ["/orchestrator"]
    assert desk.rows("SELECT count(*) FROM hub.task WHERE id = %s", task) == [(0,)]


def test_the_starters_agent_reports_the_session_and_its_heartbeat(desk: Desk) -> None:
    task, session = _started(desk)
    writer = desk.scene.writer
    answer = _report(writer, session, "working")
    assert (answer.status_code, answer.json()) == (200, {"state": "working", "control": None})
    assert desk.session(session)["state"] == "working"
    assert desk.task(task)["state"] == "working"
    # the heartbeat: the same state again, no transition and no audit row
    count = len(audit_rows(desk, "session.working"))
    seen = desk.rows("SELECT local_seen_at FROM hub.session WHERE id = %s", session)
    desk.hub.clock.advance(30)
    assert _report(writer, session, "working").json() == {"state": "working", "control": None}
    assert len(audit_rows(desk, "session.working")) == count
    assert desk.rows("SELECT local_seen_at FROM hub.session WHERE id = %s", session) != seen
    # a control of the browser reaches the next heartbeat once
    assert writer.browser.post(f"/v1/sessions/{session}/control", json={"action": "interrupt"}).status_code == 200
    assert _report(writer, session, "working").json()["control"] == "interrupt"
    assert _report(writer, session, "working").json()["control"] is None
    assert writer.browser.post(f"/v1/sessions/{session}/control", json={"action": "stop"}).status_code == 200
    assert desk.session(session)["state"] == "working"  # the bridge ends the tmux session, then reports it
    assert _report(writer, session, "working").json()["control"] == "stop"
    assert _report(writer, session, "stopped").json() == {"state": "stopped", "control": None}
    assert desk.session(session)["state"] == "stopped"
    # an ended session refuses everything
    response = _report(writer, session, "working")
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")


def test_closing_the_task_stops_the_local_session_on_the_computer_as_well(desk: Desk) -> None:
    """Review of #399: the close ends the session at the hub and keeps the `stop` for the starter's agent, whose
    heartbeats - refused otherwise for an ended session - get it until it reports the end, so Claude Code does not run
    on unlogged, also when an answer is lost."""
    task, session = _started(desk)
    writer = desk.scene.writer
    assert _report(writer, session, "working").status_code == 200
    closed = writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert closed.status_code == 200, closed.text
    assert desk.session(session)["state"] == "stopped"
    for _ in range(2):  # the first answer may never reach the agent
        answer = _report(writer, session, "working")
        assert (answer.status_code, answer.json()) == (200, {"state": "stopped", "control": "stop"})
    assert desk.session(session)["state"] == "stopped"
    # the bridge ends the tmux session and reports the end, the heartbeat of an ended session: the stop is done
    assert _report(writer, session, "stopped").json() == {"state": "stopped", "control": None}
    response = _report(writer, session, "working")
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
    # the rest of the text log after the close still comes from the starter's agent
    assert _post_events(writer, _log(desk, writer, task, session)).status_code == 200


def test_an_ended_local_session_keeps_no_control(desk: Desk) -> None:
    _, session = _started(desk)
    writer = desk.scene.writer
    assert _report(writer, session, "working").status_code == 200
    assert _report(writer, session, "stopped").status_code == 200
    with desk.hub.pool.connection() as connection:
        assert localinput.keep_control(connection, UUID(session), "stop") is False
    assert desk.rows("SELECT local_control FROM hub.session WHERE id = %s", session) == [(None,)]
    response = _report(writer, session, "working")
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")


def test_a_starting_local_session_needs_no_device(desk: Desk) -> None:
    """Review of #399: a local session waits for its starter's agent, not for a device of the workgroup."""
    task, _ = _started(desk)
    assert desk.task(task)["state"] == "scheduling"
    found = desk.rows("SELECT category, reason FROM hub.task_attention WHERE task_id = %s", task)
    assert found == [("working", "starting")]


def test_the_starters_own_agent_reports_as_the_starter_does(desk: Desk) -> None:
    _, session = _started(desk)
    own = own_agent(desk.hub, desk.scene.writer, [desk.scene.draft])
    assert _report(own.actor, session, "working").status_code == 200
    other = own_agent(desk.hub, desk.scene.admin, [desk.scene.draft])
    response = _report(other.actor, session, "working")
    assert (response.status_code, response.json()["error"]) == (403, "forbidden")


def test_a_failure_is_reported_with_its_reason(desk: Desk) -> None:
    _, session = _started(desk)
    response = _report(desk.scene.writer, session, "failed", reason="agent_start_failed")
    assert response.status_code == 200, response.text
    row = desk.session(session)
    assert (row["state"], row["state_reason"]) == ("failed", "agent_start_failed")
    _, other = _started(desk)
    response = desk.scene.writer.browser.post(
        f"/v1/sessions/{other}/local", json={"state": "failed", "reason": "nope"}, extensions={"contract": False}
    )
    assert response.status_code == 400


def test_the_local_route_refuses_others_and_other_sessions(desk: Desk) -> None:
    _, session = _started(desk)
    response = _report(desk.scene.admin, session, "working")
    assert (response.status_code, response.json()["error"]) == (403, "forbidden")
    response = _report(desk.scene.reader, session, "working")
    assert response.status_code == 403
    assert _report(desk.scene.writer, new_id(), "working").status_code == 404
    desk.online(desk.scene.device)
    _, platform_session = desk.started()
    response = _report(desk.scene.writer, platform_session, "working")
    assert (response.status_code, response.json()["error"]) == (403, "forbidden")
    response = desk.scene.writer.browser.post(
        f"/v1/sessions/{session}/local", json={"state": "suspended"}, extensions={"contract": False}
    )
    assert response.status_code == 400
    # a state the session machine refuses names the hub's state
    assert _report(desk.scene.writer, session, "stopped").status_code == 200
    assert _report(desk.scene.writer, session, "working").status_code == 400


def test_the_text_log_is_written_by_the_starter_or_the_starters_agent_only(desk: Desk) -> None:
    task, session = _started(desk)
    writer = desk.scene.writer
    response = _post_events(writer, _log(desk, writer, task, session))
    assert response.status_code == 200, response.text
    own = own_agent(desk.hub, writer, [desk.scene.draft])
    status = _log(desk, own.actor, task, session, "session.status")
    assert _post_events(own.actor, status).status_code == 200
    stored = desk.rows("SELECT kind, author_id::text FROM hub.event WHERE session_id = %s ORDER BY scope_seq", session)
    assert stored == [("session.output", writer.id), ("session.status", own.actor.id)]
    # another writer of the workgroup, and anybody on a session that is not local: E7
    admin = desk.scene.admin
    response = _post_events(admin, _log(desk, admin, task, session))
    assert (response.status_code, response.json()["error"]) == (400, "author_not_writer")
    desk.online(desk.scene.device)
    other_task, platform_session = desk.started()
    response = _post_events(writer, _log(desk, writer, other_task, platform_session))
    assert (response.status_code, response.json()["error"]) == (400, "author_not_writer")
    # a person writes no hook or file records, not even of the own local session
    response = _post_events(writer, _log(desk, writer, task, session, "session.hook"))
    assert (response.status_code, response.json()["error"]) == (400, "kind_not_allowed")


def test_a_silent_local_session_fails_unreachable(desk: Desk) -> None:
    _, quiet = _started(desk)
    _, beating = _started(desk)
    assert _report(desk.scene.writer, quiet, "working").status_code == 200
    context = SimpleNamespace(pool=desk.hub.pool, clock=desk.hub.clock)
    assert localinput.unreachable_pass(context) == 0
    desk.hub.clock.advance(localinput.UNREACHABLE_SECONDS - 60)
    assert _report(desk.scene.writer, beating, "working").status_code == 200
    desk.hub.clock.advance(120)
    assert localinput.unreachable_pass(context) == 1
    row = desk.session(quiet)
    assert (row["state"], row["state_reason"]) == ("failed", "local_unreachable")
    assert desk.session(beating)["state"] == "working"
    assert localinput.unreachable_pass(context) == 0


def test_a_stop_kept_through_the_silence_reaches_the_agent_of_the_failed_session(desk: Desk) -> None:
    """Follow-up to #399: the person stopped the session, then the computer slept for 10 minutes; the session failed
    with `local_unreachable` while the stop was kept. The agent's next call gets it, and the agent's report of the
    final state - without a reason, which the agent does not know - is the heartbeat that clears it."""
    _, session = _started(desk)
    writer = desk.scene.writer
    assert _report(writer, session, "working").status_code == 200
    assert writer.browser.post(f"/v1/sessions/{session}/control", json={"action": "stop"}).status_code == 200
    context = SimpleNamespace(pool=desk.hub.pool, clock=desk.hub.clock)
    desk.hub.clock.advance(localinput.UNREACHABLE_SECONDS + 60)
    assert localinput.unreachable_pass(context) == 1
    assert (desk.session(session)["state"], desk.session(session)["state_reason"]) == ("failed", "local_unreachable")
    answer = _report(writer, session, "working")
    assert (answer.status_code, answer.json()) == (200, {"state": "failed", "control": "stop"})
    ended = _report(writer, session, "failed")
    assert (ended.status_code, ended.json()) == (200, {"state": "failed", "control": None})
    assert desk.rows("SELECT local_control FROM hub.session WHERE id = %s", session) == [(None,)]
    row = desk.session(session)
    assert (row["state"], row["state_reason"]) == ("failed", "local_unreachable")  # unchanged
    response = _report(writer, session, "working")
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
    # a transition to `failed` still needs a reason of the closed list
    _, other = _started(desk)
    refused = writer.browser.post(
        f"/v1/sessions/{other}/local", json={"state": "failed"}, extensions={"contract": False}
    )
    assert refused.status_code == 400


def test_the_stopped_report_of_a_followed_session_clears_the_stop_kept_through_the_silence(desk: Desk) -> None:
    """Follow-up to #399: the bridge kept following the session through the sleep; it kills the tmux session on the
    kept stop and reports `stopped`, its own end. That is the end of the failed session too: it clears the stop and
    leaves the session's final state and reason. Without a kept stop an ended session still refuses another state."""
    _, session = _started(desk)
    _, quiet = _started(desk)
    writer = desk.scene.writer
    assert _report(writer, session, "working").status_code == 200
    assert _report(writer, quiet, "working").status_code == 200
    assert writer.browser.post(f"/v1/sessions/{session}/control", json={"action": "stop"}).status_code == 200
    context = SimpleNamespace(pool=desk.hub.pool, clock=desk.hub.clock)
    desk.hub.clock.advance(localinput.UNREACHABLE_SECONDS + 60)
    assert localinput.unreachable_pass(context) == 2
    answer = _report(writer, session, "working")
    assert (answer.status_code, answer.json()) == (200, {"state": "failed", "control": "stop"})
    ended = _report(writer, session, "stopped")
    assert (ended.status_code, ended.json()) == (200, {"state": "failed", "control": None})
    assert desk.rows("SELECT local_control FROM hub.session WHERE id = %s", session) == [(None,)]
    row = desk.session(session)
    assert (row["state"], row["state_reason"]) == ("failed", "local_unreachable")  # unchanged
    assert _report(writer, session, "stopped").status_code == 400  # the stop is done: refused again
    response = _report(writer, quiet, "stopped")  # failed without a kept stop
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
    assert desk.session(quiet)["state"] == "failed"


def test_the_starter_writes_text_messages_into_a_live_local_session(desk: Desk) -> None:
    task, session = _started(desk)
    event = _input(desk, desk.scene.writer, task, session)
    response = desk.scene.writer.browser.post(f"/v1/sessions/{session}/input", json={"event": event})
    assert response.status_code == 200, response.text
    seq = response.json()["scope_seq"]
    assert desk.rows("SELECT kind FROM hub.event WHERE id = %s", event["header"]["id"]) == [("session.input",)]
    again = desk.scene.writer.browser.post(f"/v1/sessions/{session}/input", json={"event": event})
    assert (again.status_code, again.json()["scope_seq"]) == (200, seq)
    own = own_agent(desk.hub, desk.scene.writer, [desk.scene.draft])
    response = own.actor.browser.post(
        f"/v1/sessions/{session}/input", json={"event": _input(desk, own.actor, task, session)}
    )
    assert response.status_code == 200, response.text


def test_input_is_refused_to_others_and_to_other_sessions(desk: Desk) -> None:
    task, session = _started(desk)
    admin = desk.scene.admin
    response = admin.browser.post(f"/v1/sessions/{session}/input", json={"event": _input(desk, admin, task, session)})
    assert (response.status_code, response.json()["error"]) == (403, "input_forbidden")
    wrong = _input(desk, desk.scene.writer, new_id(), session)
    response = desk.scene.writer.browser.post(f"/v1/sessions/{session}/input", json={"event": wrong})
    assert (response.status_code, response.json()["detail"]["pointers"]) == (400, ["/event/header/task"])
    bad = {"header": "x", "ct": "", "sig": ""}
    response = desk.scene.writer.browser.post(
        f"/v1/sessions/{session}/input", json={"event": bad}, extensions={"contract": False}
    )
    assert (response.status_code, response.json()["detail"]["pointers"]) == (400, ["/event/header"])
    response = desk.scene.writer.browser.post(
        f"/v1/sessions/{new_id()}/input", json={"event": _input(desk, desk.scene.writer, task, session)}
    )
    assert response.status_code == 404
    desk.online(desk.scene.device)
    other_task, other_session = desk.started()
    event = _input(desk, desk.scene.writer, other_task, other_session)
    response = desk.scene.writer.browser.post(f"/v1/sessions/{other_session}/input", json={"event": event})
    assert (response.status_code, response.json()["error"]) == (403, "input_forbidden")
    assert _report(desk.scene.writer, session, "stopped").status_code == 200
    event = _input(desk, desk.scene.writer, task, session)
    response = desk.scene.writer.browser.post(f"/v1/sessions/{session}/input", json={"event": event})
    assert (response.status_code, response.json()["error"]) == (409, "session_ended")


def test_text_messages_never_come_through_the_generic_events_route(desk: Desk) -> None:
    task, session = _started(desk)
    event = _input(desk, desk.scene.writer, task, session)
    response = desk.scene.writer.browser.post(
        "/v1/events", json={"events": [{"event": {"header": "x"}}, {"event": event}]}, extensions={"contract": False}
    )
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["pointers"] == ["/events/1/event/header/kind"]


def test_a_live_local_session_takes_no_prompts(desk: Desk) -> None:
    task, session = _started(desk)
    response = desk.prompt(desk.scene.writer, task)
    assert (response.status_code, response.json()["error"]) == (409, "session_local")
    assert _report(desk.scene.writer, session, "stopped").status_code == 200
    desk.online(desk.scene.device)
    response = desk.prompt(desk.scene.writer, task)
    assert response.status_code == 200, response.text
    assert response.json()["session_id"] != session


def test_a_local_session_takes_no_vm_slot_and_no_device(desk: Desk) -> None:
    desk.offline(desk.scene.other_device)
    room = {"vm_memory_budget_mib": 65536, "vm_memory_used_mib": 0, "vm_slots_total": 8, "vm_slots_free": 1}
    desk.set_capacity(desk.scene.device, {**room, "pool_ready": 0})
    _, session = _started(desk)
    assert _report(desk.scene.writer, session, "working").status_code == 200
    response = desk.create(desk.scene.writer)
    assert response.status_code == 200, response.text
    assert response.json()["session"]["device_id"] == desk.scene.device.id


def test_the_scheduler_never_places_a_local_session(desk: Desk, published: MemoryPublisher) -> None:
    """A local session waits in `requested` for its starter's agent, without a device: the scheduler's waiting sessions
    leave it out, also when a device of the workgroup connects (review of #399)."""
    _, session = _started(desk)
    desk.online(desk.scene.device)
    published.clear()
    assert reschedule.reschedule(desk.hub.app.state.hub, [UUID(desk.wg)]) == 0
    with desk.hub.pool.connection() as connection:
        assert reschedule.waiting_wgs(connection, desk.hub.clock()) == []
    row = desk.session(session)
    assert (row["state"], row["device_id"]) == ("requested", None)
    assert hints(published, desk.scene.device, "session.start") == []


def test_the_migration_ends_the_local_sessions_of_the_first_version(desk: Desk) -> None:
    """0065: a local session of the first version ran on a device; no runner follows it any more."""
    old_task, old = _started(desk)
    new_task, new = _started(desk)
    desk.execute("UPDATE hub.session SET device_id = %s, state = 'working' WHERE id = %s", desk.scene.device.id, old)
    desk.execute("UPDATE hub.task SET state = 'working', state_reason = NULL WHERE id = %s", old_task)
    before = desk.rows("SELECT state FROM hub.task WHERE id = %s", new_task)
    text = default_directory().joinpath("0065_local_sessions_without_device.sql").read_text(encoding="utf-8")
    for statement in text.split(";\n")[2:]:  # the columns exist already: only the ending of the old sessions
        if statement.strip():
            desk.execute(statement)
    assert desk.session(old)["state"] == "stopped"
    assert desk.session(new)["state"] == "requested"
    assert desk.rows(
        "SELECT state FROM hub.session_transition WHERE session_id = %s ORDER BY seq DESC LIMIT 1", old
    ) == [("stopped",)]
    # the task of the ended session is idle with a transition; the task of the new local session is untouched
    assert desk.rows("SELECT state, state_reason FROM hub.task WHERE id = %s", old_task) == [("idle", None)]
    assert desk.rows(
        "SELECT state FROM hub.task_transition WHERE task_id = %s ORDER BY seq DESC LIMIT 1", old_task
    ) == [("idle",)]
    assert desk.rows("SELECT state FROM hub.task WHERE id = %s", new_task) == before
