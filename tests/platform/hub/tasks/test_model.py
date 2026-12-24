"""U-HUB-tasks (KONZEPT E-65, ADR-641 sections 1 and 2): the model of a task. `POST /v1/tasks` takes `model_id` (also
for a captured task and for a start without a first prompt), `PUT /v1/tasks/{task}/model` chooses or clears it, the
task row and the `task` frame carry it, and the device state names it as the required model of every session of the
task (`model_id_pref` with `model_required`), the owner's default otherwise. A device that has not announced
`task.model` refuses no choice; the hub places, moves and resumes a task with a model only on a device that announced
it, and the task waits `device_outdated` while none does (ADR-641 section 2 as amended 2026-12-12).

These tests run against a hub with the feature `task_handling` off: there a task without a chosen model keeps the
owner's default, as ADR-641 says. With the feature on, the organization's role model is stored on such a task when its
first main session starts (ADR-1012 section 4, tests/platform/hub/tasks/test_handling.py)."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agent_hub.audit import chain
from agent_hub.capacity import room
from agent_hub.failover import sweep
from agent_hub.features import Switches
from agent_hub.scheduler import health, jobs, load
from agent_hub.scheduler.core import Placement
from agent_hub.sessions import prompts
from agent_hub.sessions.taskstate import TaskRow
from agent_hub.sessions.transitions import TransitionRefused
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.conftest import SWITCHED_OFF
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.failover.test_sweep import context_object
from tests.platform.hub.failover.test_sweep import fail as failover_fail
from tests.platform.hub.failover.test_sweep import sweep as failover_sweep
from tests.platform.hub.failover.test_sweep import working as failover_working
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.placement.test_placement import grant_operator
from tests.platform.hub.sessions.test_device_state import org_desk, state
from tests.platform.hub.sessions.test_recovery import placed
from tests.platform.hub.sessions.test_recovery_restore import entry as recovery_entry
from tests.platform.hub.sessions.test_recovery_restore import fail_start, placed_attempt, working_task
from tests.platform.hub.tasks.support import Desk, audit_rows, frames, hints

OPUS_48 = "claude-opus-4-8"
FABLE = "claude-fable-5-2"
NO_CONTRACT = {"extensions": {"contract": False}}
TASK_ROW = "SELECT id, org_id, wg_id, owner_id, state, state_reason FROM hub.task WHERE id = %s"


@pytest.fixture
def switches() -> Switches:
    """The hub of these tests runs with every feature off (module docstring): the fixture `switches` of the hub, so
    also the tests that need no hub run."""
    return SWITCHED_OFF


def _announce(desk: Desk, *devices: Actor) -> None:
    """The devices announce `task.model` (ADR-641 section 1); without arguments both devices of the desk."""
    for device in devices or (desk.scene.device, desk.scene.other_device):
        desk.execute("UPDATE hub.device SET features = '{task.model}' WHERE id = %s", device.id)


def _create(desk: Desk, actor: Actor, model: object, task: str | None = None, **more: Any) -> tuple[Any, Any]:
    task_id = task or new_id()
    body = {"task_id": task_id, "wg_id": desk.wg, "events": desk.task_events(actor, task_id), "model_id": model, **more}
    return actor.browser.post("/v1/tasks", json=body, **NO_CONTRACT), body


def _put(actor: Actor, task: str, model: object, **options: Any) -> Any:
    return actor.browser.put(f"/v1/tasks/{task}/model", json={"model_id": model}, **options)


def test_a_task_is_created_with_its_model_and_a_repeat_must_name_the_same(desk: Desk) -> None:
    writer = desk.scene.writer
    _announce(desk)
    response, body = _create(desk, writer, OPUS_48)
    assert response.status_code == 200, response.text
    assert response.json()["task"]["model_id"] == OPUS_48
    assert desk.rows("SELECT model_id FROM hub.task WHERE id = %s", body["task_id"]) == [(OPUS_48,)]
    assert writer.browser.get(f"/v1/tasks/{body['task_id']}").json()["task"]["model_id"] == OPUS_48
    assert writer.browser.post("/v1/tasks", json=body).json()["replayed"] is True
    without = {key: value for key, value in body.items() if key != "model_id"}
    for changed in ({**body, "model_id": FABLE}, without):
        conflict = writer.browser.post("/v1/tasks", json=changed)
        assert (conflict.status_code, conflict.json()) == (409, {"error": "id_conflict"})
    assert desk.create(writer).json()["task"]["model_id"] is None  # without a choice: the owner's default


@pytest.mark.parametrize(
    ("model", "status", "error"),
    [
        ("claude-unknown-9", 400, "params_invalid"),  # the form of a model ID, unknown to the catalog
        ("claude-mythos-5-2", 400, "params_invalid"),  # withheld by the provider: never allowed
        (None, 400, "request_invalid"),  # null is no model ID
        ("-opus", 400, "request_invalid"),  # not the form of a model ID
    ],
)
def test_a_model_the_platform_cannot_run_is_refused_at_creation(
    desk: Desk, model: object, status: int, error: str
) -> None:
    _announce(desk)
    response, _body = _create(desk, desk.scene.writer, model)
    assert response.status_code == status
    assert response.json()["error"] == error
    if error == "params_invalid" or model is None:
        assert response.json()["detail"] == {"pointers": ["/model_id"]}
    assert desk.rows("SELECT count(*) FROM hub.task") == [(0,)]


def test_a_captured_task_and_a_start_without_a_prompt_keep_their_model(desk: Desk) -> None:
    writer = desk.scene.writer
    _announce(desk)
    for start in (False, True):
        task_id = new_id()
        meta = desk.task_events(writer, task_id)[:1]
        body: dict[str, Any] = {"task_id": task_id, "wg_id": desk.wg, "events": meta, "model_id": FABLE}
        if start:
            body["start"] = True
        response = writer.browser.post("/v1/tasks", json=body)
        assert response.status_code == 200, response.text
        assert (response.json()["task"]["model_id"], response.json()["session"] is not None) == (FABLE, start)


def test_a_writer_chooses_changes_and_clears_the_model(world: World, fleet: Fleet, published: MemoryPublisher) -> None:
    desk = org_desk(world)
    writer, device = desk.scene.writer, desk.scene.device
    desk.execute(
        "INSERT INTO hub.user_settings (user_id, model_access, model_id, locale, updated_at)"
        " VALUES (%s, 'subscription', 'claude-sonnet-5-5', 'de', now())",
        writer.id,
    )
    _announce(desk)
    task, session = desk.started()
    [entry] = state(fleet, device)["sessions"]
    assert (entry["model_access_pref"], entry["model_id_pref"]) == ("subscription", "claude-sonnet-5-5")
    assert "model_required" not in entry  # the owner's default is a preference
    published.clear()
    response = _put(writer, task, OPUS_48)
    assert (response.status_code, response.json()) == (200, {})
    assert [(kind, str(actor), target, detail) for kind, actor, target, detail in audit_rows(desk, "task.model")] == [
        ("user", writer.id, task, {"model_id": OPUS_48})
    ]
    assert [frame["model_id"] for frame in frames(published, "task")] == [OPUS_48]
    reconciles = [str(item.audience.id) for item in published.items() if item.frame == "reconcile"]
    assert reconciles == [device.id]
    [entry] = state(fleet, device)["sessions"]
    assert (entry["session_id"], entry["model_id_pref"], entry["model_required"]) == (session, OPUS_48, True)
    published.clear()
    assert _put(writer, task, OPUS_48).status_code == 200  # unchanged: nothing written, nothing sent
    assert len(audit_rows(desk, "task.model")) == 1
    assert list(published.items()) == []
    assert _put(writer, task, None).status_code == 200
    assert desk.rows("SELECT model_id FROM hub.task WHERE id = %s", task) == [(None,)]
    assert audit_rows(desk, "task.model")[-1][3] == {"model_id": None}
    [entry] = state(fleet, device)["sessions"]
    assert (entry["model_id_pref"], "model_required" in entry) == ("claude-sonnet-5-5", False)


def test_a_child_session_runs_on_the_task_model(world: World, fleet: Fleet) -> None:
    desk = org_desk(world)
    _announce(desk)
    response, body = _create(desk, desk.scene.writer, FABLE)
    assert response.status_code == 200, response.text
    task, main = body["task_id"], response.json()["session"]["session_id"]
    child = new_id()
    desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, id, 1, 'requested', now()"
        " FROM hub.session WHERE id = %s",
        child,
        main,
    )
    found = {item["session_id"]: item for item in state(fleet, desk.scene.device)["sessions"]}
    assert {sid: (found[sid]["model_id_pref"], found[sid]["model_required"]) for sid in (main, child)} == {
        main: (FABLE, True),
        child: (FABLE, True),
    }
    assert found[child]["task_id"] == task


def _newest_main(desk: Desk, task: str) -> tuple[str, str | None]:
    """The task's newest main session and its device."""
    ((session, device),) = desk.rows(
        "SELECT id::text, device_id::text FROM hub.session WHERE task_id = %s AND depth = 0"
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        task,
    )
    return session, device


def _first_reason(desk: Desk, session: str) -> str | None:
    """The reason of the session's first transition (`requested`)."""
    ((reason,),) = desk.rows("SELECT reason FROM hub.session_transition WHERE session_id = %s AND seq = 1", session)
    return None if reason is None else str(reason)


def _requested(desk: Desk, session: str) -> list[tuple[str, str | None]]:
    """`(actor_kind, reason)` of the session's audit rows `session.requested`."""
    return [(row[0], row[3]["reason"]) for row in audit_rows(desk, "session.requested") if row[2] == session]


def test_an_outdated_device_holds_no_model_back_and_takes_no_task_with_one(desk: Desk) -> None:
    """ADR-641 section 2 as amended 2026-12-12 (bug: one device without `task.model` refused every chosen model of
    the org with `409 peer_outdated`): with one outdated device a model is accepted at creation and as a change, the
    task's session goes to the device that runs it although the outdated one is idler, a task without a model still
    goes to the outdated one, and clearing passes."""
    writer, current, old = desk.scene.writer, desk.scene.device, desk.scene.other_device
    _announce(desk, current)
    desk.online(old, load=(1, 1))  # the outdated device would win the order
    desk.online(current, load=(90, 20))
    response, body = _create(desk, writer, OPUS_48)
    assert response.status_code == 200, response.text
    assert response.json()["session"]["device_id"] == current.id
    assert desk.rows("SELECT model_id FROM hub.task WHERE id = %s", body["task_id"]) == [(OPUS_48,)]
    task, session = desk.started()  # without a model: the idler device, outdated or not
    assert desk.session(session)["device_id"] == old.id
    assert _put(writer, task, OPUS_48).status_code == 200
    assert desk.rows("SELECT model_id FROM hub.task WHERE id = %s", task) == [(OPUS_48,)]
    assert _put(writer, task, None).status_code == 200
    assert desk.rows("SELECT model_id FROM hub.task WHERE id = %s", task) == [(None,)]


def test_without_a_device_that_runs_the_model_the_task_waits_device_outdated(desk: Desk) -> None:
    """No device of the workgroup announced `task.model`: a task with a model waits `device_outdated` (category
    `waiting_for_device`) and the sweep keeps it waiting; cleared, its model no longer holds it; once a device
    announces the feature, the sweep places the other one there."""
    writer, current, old = desk.scene.writer, desk.scene.device, desk.scene.other_device
    desk.online(current)
    desk.online(old)
    waiting = []
    for model in (OPUS_48, FABLE):
        response, body = _create(desk, writer, model)
        assert response.status_code == 200, response.text
        assert response.json()["session"]["device_id"] is None
        detail = desk.task(body["task_id"])
        assert (detail["state"], detail["state_reason"]) == ("scheduling", "device_outdated")
        waiting.append((body["task_id"], response.json()["session"]["session_id"]))
    (first, first_session), (second, second_session) = waiting
    hub = desk.hub.app.state.hub
    assert jobs.sweep(hub) == 0
    assert desk.task(first)["state_reason"] == "device_outdated"
    # clearing the model: the task waits for nothing any more
    assert _put(writer, second, None).status_code == 200
    assert jobs.sweep(hub) == 1
    assert desk.session(second_session)["device_id"] in (current.id, old.id)
    assert desk.task(first)["state_reason"] == "device_outdated"
    # a device announces the feature (its next connection after an update)
    _announce(desk, old)
    assert jobs.sweep(hub) == 1
    assert desk.session(first_session)["device_id"] == old.id
    assert desk.task(first)["state"] == "starting"


def test_a_follow_up_of_a_task_with_a_model_starts_only_on_a_device_that_runs_it(desk: Desk) -> None:
    """The next main session of a task with a model (a follow-up after its session ended) goes only to a device that
    announced `task.model`, also when the device it ran on no longer does (a runner downgraded)."""
    writer, current, other = desk.scene.writer, desk.scene.device, desk.scene.other_device
    _announce(desk, current)
    desk.online(current, load=(1, 1))
    desk.online(other, load=(90, 20))
    response, body = _create(desk, writer, OPUS_48)
    task, first = body["task_id"], response.json()["session"]["session_id"]
    assert response.json()["session"]["device_id"] == current.id
    desk.walk(first, "prompt_delivering", "working", "idle")
    desk.transition(first, "stopped")
    desk.execute("UPDATE hub.device SET features = '{}' WHERE id = %s", current.id)
    _announce(desk, other)
    assert desk.prompt(writer, task).status_code == 200
    second, device = _newest_main(desk, task)
    assert second != first
    assert device == other.id
    # nothing runs it any more: the next one waits
    desk.walk(second, "prompt_delivering", "working", "idle", device=other)
    desk.transition(second, "stopped", device=other)
    desk.execute("UPDATE hub.device SET features = '{}' WHERE id = %s", other.id)
    assert desk.prompt(writer, task).status_code == 200
    third, device = _newest_main(desk, task)
    assert (third not in (first, second), device) == (True, None)
    assert desk.task(task)["state_reason"] == "device_outdated"


def test_a_task_with_a_model_moves_only_to_a_device_that_runs_it(desk: Desk) -> None:
    """A move off a failed device (`failover.sweep.target`, ADR-087) or off a device short of room
    (`capacity.room.plan`, ADR-631) offers a device that has not announced `task.model` as no candidate for a task with
    a model, and as a candidate once the model is cleared. `load.elsewhere` judges the model only when its caller
    places a session (`model`): a placement that runs no session never runs it."""
    writer, current, other = desk.scene.writer, desk.scene.device, desk.scene.other_device
    _announce(desk, current)
    desk.online(current)
    desk.online(other)
    response, body = _create(desk, writer, OPUS_48)
    task = body["task_id"]
    assert response.json()["session"]["device_id"] == current.id
    source = load.Source(current.id, "platform", None)  # a failed device whose task may go to any other one

    def candidates(model: bool) -> list[tuple[str, bool]]:
        with desk.hub.pool.connection() as connection:
            found = load.elsewhere(
                connection,
                desk.wg,
                source,
                desk.hub.clock(),
                task_id=task,
                owner=writer.id,
                online_seconds=30,
                model=model,
            )
        return [(item.device_id, item.runs_model) for item in found.candidates]

    def moves() -> tuple[Placement | None, list[str]]:
        now = desk.hub.clock()
        with desk.hub.pool.connection() as connection:
            row = TaskRow(*connection.execute(TASK_ROW, (task,)).fetchone())
            failed = sweep.Failed(current.id, "platform", None, now)
            short = replace(room.device(connection, current.id, now), kind="platform", owner_org=None)
            planned = room.plan(connection, row, short, now, 30)
            return sweep.target(connection, row, failed, now, 30), [item.device_id for item in planned.candidates]

    assert candidates(model=True) == [(other.id, False)]
    assert candidates(model=False) == [(other.id, True)]  # a handed run: the model is no reason
    assert moves() == (None, [])
    assert _put(writer, task, None).status_code == 200
    target, planned = moves()
    assert isinstance(target, Placement)
    assert (target.device_id, planned) == (other.id, [other.id])


def test_choosing_a_model_takes_a_start_back_from_an_outdated_device(desk: Desk, published: MemoryPublisher) -> None:
    """The risk the old gate covered: a main session placed on a device without `task.model` whose start the hub has
    not seen begin (`requested`) when the task's model is chosen would start there on the access default. The hub ends
    it (`failed`, `model_outdated`, `reconcile` to that device) and its successor - a new session ID with the
    undelivered prompt - goes to a device that runs the model (`session.start` there), else it waits
    `device_outdated`; the session ID never goes to a second device, and a late report of the outdated device (it had
    begun the start) is refused. A session that started keeps its device; clearing a model moves nothing."""
    writer, current, old = desk.scene.writer, desk.scene.device, desk.scene.other_device
    _announce(desk, current)
    desk.online(old, load=(1, 1))
    desk.online(current, load=(90, 20))

    def reconciles(device: Any) -> int:
        return sum(1 for item in published.items() if item.frame == "reconcile" and str(item.audience.id) == device.id)

    # placed on the outdated device, its start not seen: ended, its successor goes to the device that runs the model
    task, session = desk.started()
    assert desk.session(session)["device_id"] == old.id
    published.clear()
    assert _put(writer, task, OPUS_48).status_code == 200
    ended = desk.session(session)
    assert (ended["device_id"], ended["state"], ended["state_reason"]) == (old.id, "failed", "model_outdated")
    successor, device = _newest_main(desk, task)
    assert (successor != session, device) == (True, current.id)
    shown = desk.session(successor)  # the row names why it continues: no device failure
    assert (shown["failover_of"], shown["model_outdated"], shown["cut"]) == (session, True, False)
    assert desk.task(task)["state"] == "starting"
    assert reconciles(old) == 1
    assert [hint["session_id"] for hint in hints(published, current, "session.start")] == [successor]
    # its first transition and its audit name the task's model, no device failure
    assert _first_reason(desk, successor) == "model_outdated"
    assert _requested(desk, successor) == [("hub", "model_outdated")]
    # the prompt it had not received goes with the successor (`prompts.RETRY_REASONS` names `model_outdated`)
    with desk.hub.pool.connection() as connection:
        routed = prompts.routing(connection, [task])
    taken = [prompt.event_id for prompt in routed[session].pending]
    assert (len(taken), [prompt.event_id for prompt in routed[successor].pending]) == (1, taken)
    # the outdated device had already begun the start: its late report is refused, nothing moves back
    with pytest.raises(TransitionRefused):  # `failed` is final: the device's outbox item is refused
        desk.transition(session, "vm_assigning", device=old)
    assert desk.session(session)["state"] == "failed"
    assert _newest_main(desk, task) == (successor, current.id)
    # the successor's device delivers that prompt
    desk.walk(successor, "vm_assigning", "prompt_delivering", "working", device=current)
    with desk.hub.pool.connection() as connection:
        routed = prompts.routing(connection, [task])
    assert ([prompt.event_id for prompt in routed[successor].delivered], routed[successor].pending) == (taken, ())
    # a start on a device that runs the model stays where it is
    published.clear()
    assert _put(writer, task, FABLE).status_code == 200
    assert _newest_main(desk, task) == (successor, current.id)
    assert hints(published, kind="session.start") == []
    # a session that started keeps its device and its model; its next session goes to a device that runs the model
    running, started = desk.started()
    desk.walk(started, "prompt_delivering", "working", device=old)
    published.clear()
    assert _put(writer, running, OPUS_48).status_code == 200
    assert (desk.session(started)["device_id"], desk.session(started)["state"]) == (old.id, "working")
    assert hints(published, kind="session.start") == []


def test_the_choice_joins_the_next_append_of_the_audit_chain(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """#2707: the row `task.model` of a choice that takes a start back is appended together with the rows of the
    take-back (one lock, one read of the chain's head and one insert, `chain.held`), first among them, so the chain
    keeps the order of the events; a choice that takes nothing back appends its row alone at the end of the request."""
    writer, current, old = desk.scene.writer, desk.scene.device, desk.scene.other_device
    _announce(desk, current)
    desk.online(old, load=(1, 1))
    desk.online(current, load=(90, 20))
    task, session = desk.started()
    assert desk.session(session)["device_id"] == old.id
    appended: list[list[str]] = []
    original = chain._append

    def counted(connection: Any, rows: Any, *, wait: bool) -> Any:
        appended.append([row.action for row in rows])
        return original(connection, rows, wait=wait)

    monkeypatch.setattr(chain, "_append", counted)
    assert _put(writer, task, OPUS_48).status_code == 200
    joined = [actions for actions in appended if "task.model" in actions]
    assert len(joined) == 1
    assert joined[0][0] == "task.model"
    assert len(joined[0]) > 1
    appended.clear()
    assert _put(writer, task, FABLE).status_code == 200  # its successor runs on a device that runs the model
    assert [actions for actions in appended if "task.model" in actions] == [["task.model"]]
    assert [row[3] for row in audit_rows(desk, "task.model")] == [{"model_id": OPUS_48}, {"model_id": FABLE}]


def test_with_no_device_that_runs_the_model_the_ended_start_is_followed_by_a_waiting_one(
    desk: Desk, published: MemoryPublisher
) -> None:
    """No device runs the model: the queued start on the outdated device is ended, its successor waits
    `device_outdated`; clearing a model moves nothing."""
    writer, old = desk.scene.writer, desk.scene.other_device
    desk.online(old, load=(1, 1))
    waiting, queued = desk.started()
    assert desk.session(queued)["device_id"] == old.id
    published.clear()
    assert _put(writer, waiting, FABLE).status_code == 200
    assert desk.session(queued)["state"] == "failed"
    follower, device = _newest_main(desk, waiting)
    assert (follower != queued, device) == (True, None)
    detail = desk.task(waiting)
    assert (detail["state"], detail["state_reason"]) == ("scheduling", "device_outdated")
    assert [str(item.audience.id) for item in published.items() if item.frame == "reconcile"] == [old.id]
    # clearing a model moves nothing
    plain, kept = desk.started()
    assert _put(writer, plain, None).status_code == 200
    assert desk.session(kept)["device_id"] == old.id


def test_taken_back_starts_are_no_start_failures_of_the_device(desk: Desk) -> None:
    """`model_outdated` is the hub's own reason: three starts ended on the outdated device leave its start-failure
    count at 0 (`agent_hub.scheduler.health`), so it is no `failing` device and a task without a model still goes to
    it; and no automatic attempt of the platform follows (`agent_hub.sessions.recovery`), only the successor."""
    writer, current, old = desk.scene.writer, desk.scene.device, desk.scene.other_device
    _announce(desk, current)
    desk.online(old, load=(1, 1))
    desk.online(current, load=(90, 20))
    for _round in range(3):
        task, session = desk.started()
        assert desk.session(session)["device_id"] == old.id
        assert _put(writer, task, OPUS_48).status_code == 200
        assert desk.session(session)["state_reason"] == "model_outdated"
        assert _newest_main(desk, task)[1] == current.id
    with desk.hub.pool.connection() as connection:
        assert health.failures(connection, desk.hub.clock(), [old.id, current.id]) == {}
    assert desk.rows("SELECT count(*) FROM hub.session WHERE recovery_of IS NOT NULL") == [(0,)]
    _plain, session = desk.started()
    assert desk.session(session)["device_id"] == old.id


def test_an_interrupted_start_with_a_waiting_prompt_continues_by_itself(desk: Desk) -> None:
    """Review 2 of #1059: an interrupt does not hold a waiting start that has an undelivered prompt - choosing a model
    ends it `failed`/`model_outdated` and its successor, placed on the device that runs the model, takes the prompt
    (`failover.successor` returns None for an interrupt only when nothing is taken)."""
    writer, current, old = desk.scene.writer, desk.scene.device, desk.scene.other_device
    _announce(desk, current)
    desk.online(old, load=(1, 1))
    desk.online(current, load=(90, 20))
    task, session = desk.started()  # with its first prompt
    assert desk.session(session)["device_id"] == old.id
    control = writer.browser.post(f"/v1/sessions/{session}/control", json={"action": "interrupt"}, **NO_CONTRACT)
    assert control.status_code == 200, control.text
    assert desk.session(session)["state"] == "requested"  # an interrupt leaves a waiting start where it is
    assert _put(writer, task, OPUS_48).status_code == 200
    ended = desk.session(session)
    assert (ended["state"], ended["state_reason"]) == ("failed", "model_outdated")
    successor, device = _newest_main(desk, task)
    assert (successor != session, device) == (True, current.id)
    with desk.hub.pool.connection() as connection:
        routed = prompts.routing(connection, [task])
    taken = [prompt.event_id for prompt in routed[session].pending]
    assert (len(taken), [prompt.event_id for prompt in routed[successor].pending]) == (1, taken)


def test_a_stopped_start_is_not_ended_for_the_model(desk: Desk) -> None:
    """Review 2 of #1059: a person's stop makes a waiting start with a device `stopping` at once
    (`agent_hub.tasks.service.control`), and only a `requested` start is ended for the model (`OUTDATED_STARTS`):
    choosing a model leaves it `stopping`, no `model_outdated`, and no successor follows."""
    writer, current, old = desk.scene.writer, desk.scene.device, desk.scene.other_device
    _announce(desk, current)
    desk.online(old, load=(1, 1))
    desk.online(current, load=(90, 20))
    alone = new_id()
    response = writer.browser.post(
        "/v1/tasks",
        json={"task_id": alone, "wg_id": desk.wg, "events": desk.task_events(writer, alone)[:1], "start": True},
    )
    assert response.status_code == 200, response.text
    bare = response.json()["session"]["session_id"]
    assert desk.session(bare)["device_id"] == old.id
    control = writer.browser.post(f"/v1/sessions/{bare}/control", json={"action": "stop"}, **NO_CONTRACT)
    assert control.status_code == 200, control.text
    assert desk.session(bare)["state"] == "stopping"
    assert _put(writer, alone, OPUS_48).status_code == 200
    kept = desk.session(bare)
    assert (kept["state"], kept["state_reason"]) == ("stopping", None)
    assert _newest_main(desk, alone) == (bare, old.id)
    assert desk.rows("SELECT count(*) FROM hub.session_transition WHERE reason = 'model_outdated'") == [(0,)]


def test_an_interrupted_start_without_a_prompt_ends_and_nothing_follows(desk: Desk) -> None:
    """A start without a first prompt (`start: true`) that a person interrupted carries nothing over: choosing a model
    ends it on the outdated device, no successor follows (`failover.successor`), and the task is derived."""
    writer, current, old = desk.scene.writer, desk.scene.device, desk.scene.other_device
    _announce(desk, current)
    desk.online(old, load=(1, 1))
    desk.online(current, load=(90, 20))
    alone = new_id()
    response = writer.browser.post(
        "/v1/tasks",
        json={"task_id": alone, "wg_id": desk.wg, "events": desk.task_events(writer, alone)[:1], "start": True},
    )
    assert response.status_code == 200, response.text
    bare = response.json()["session"]["session_id"]
    assert desk.session(bare)["device_id"] == old.id
    control = writer.browser.post(f"/v1/sessions/{bare}/control", json={"action": "interrupt"}, **NO_CONTRACT)
    assert control.status_code == 200, control.text
    assert _put(writer, alone, OPUS_48).status_code == 200
    assert _newest_main(desk, alone) == (bare, old.id)
    assert (desk.session(bare)["state"], desk.task(alone)["state"]) == ("failed", "failed")


@pytest.mark.parametrize("capable", [True, False])
def test_a_start_without_a_prompt_on_an_outdated_device_continues_for_its_person(desk: Desk, capable: bool) -> None:
    """A start without a first prompt (`start: true`) that nobody interrupted, still `requested` on a device without
    `task.model`, when the model is chosen: the choice is answered 200 (a successor that takes no prompt is created at
    once, not a 503 and a rolled back choice), the start ends `failed`/`model_outdated` and its successor - first
    transition and audit `model_outdated`, acting for the person the start was for - runs on the device that runs the
    model, else waits `device_outdated`."""
    writer, current, old = desk.scene.writer, desk.scene.device, desk.scene.other_device
    if capable:
        _announce(desk, current)
        desk.online(current, load=(90, 20))
    desk.online(old, load=(1, 1))
    alone = new_id()
    response = writer.browser.post(
        "/v1/tasks",
        json={"task_id": alone, "wg_id": desk.wg, "events": desk.task_events(writer, alone)[:1], "start": True},
    )
    assert response.status_code == 200, response.text
    bare = response.json()["session"]["session_id"]
    assert desk.session(bare)["device_id"] == old.id
    chosen = _put(writer, alone, OPUS_48)
    assert chosen.status_code == 200, chosen.text
    assert desk.rows("SELECT model_id FROM hub.task WHERE id = %s", alone) == [(OPUS_48,)]
    ended = desk.session(bare)
    assert (ended["state"], ended["state_reason"]) == ("failed", "model_outdated")
    successor, device = _newest_main(desk, alone)
    assert (successor != bare, device) == (True, current.id if capable else None)
    assert desk.rows("SELECT triggered_by::text, failover_of::text FROM hub.session WHERE id = %s", successor) == [
        (writer.id, bare)
    ]
    assert (_first_reason(desk, successor), _requested(desk, successor)) == (
        "model_outdated",
        [("hub", "model_outdated")],
    )
    detail = desk.task(alone)
    expected = ("starting", None) if capable else ("scheduling", "device_outdated")
    assert (detail["state"], detail["state_reason"]) == expected


def test_an_operators_choice_of_an_outdated_device_is_left_for_one_that_runs_the_model(
    desk: Desk, fleet: Fleet
) -> None:
    """A platform operator chooses OLD for a task with a model while NEW runs it: the choice is a preference (rule
    E-78 point 6), so the session starts on NEW at once and the task never waits for OLD. Without a device that runs
    the model the task waits `device_outdated` with no waiting action, also with the operator's choice."""
    writer, old, new = desk.scene.writer, desk.scene.other_device, desk.scene.device
    grant_operator(desk, fleet, writer)  # only a platform operator names a device (rule E-78)
    desk.execute("UPDATE hub.device SET features = array_append(features, 'task.model') WHERE id = %s", new.id)
    desk.online(old, load=(1, 1))
    desk.online(new, load=(90, 20))
    response, body = _create(desk, writer, OPUS_48, placement={"device_id": old.id})
    assert response.status_code == 200, response.text
    assert desk.session(response.json()["session"]["session_id"])["device_id"] == new.id
    desk.execute("UPDATE hub.device SET features = array_remove(features, 'task.model')")
    response, body = _create(desk, writer, OPUS_48, placement={"device_id": old.id})
    assert response.status_code == 200, response.text
    detail = desk.task(body["task_id"])
    assert (detail["state"], detail["state_reason"], detail.get("waiting_action")) == (
        "scheduling",
        "device_outdated",
        None,
    )


def test_the_texts_of_model_outdated_name_both_outcomes() -> None:
    """The ended start's text says what `failover.successor` does: the task goes on by itself in a new session - also
    after a start without a prompt (`test_a_start_without_a_prompt_on_an_outdated_device_continues_for_its_person`) -
    and with the next prompt only after a person interrupted the waiting start while no instruction was waiting
    (`test_an_interrupted_start_without_a_prompt_ends_and_nothing_follows`; with a waiting prompt it goes on by itself,
    `test_an_interrupted_start_with_a_waiting_prompt_continues_by_itself`; a stopped start is never ended for the
    model, `test_a_stopped_start_is_not_ended_for_the_model`). An ended subagent has two outcomes: on
    its parent's device it is stopped there and read ended (`tests/platform/runner/subagents/test_reconcile.py`), on
    another device the parent's request fails and the child reads failed
    (`tests/platform/runner/subagents/test_remote.py`). In both languages; the web catalogs are generated from the
    source texts."""
    root = Path(__file__).resolve().parents[4]
    source = json.loads((root / "web" / "scripts" / "error-texts.json").read_text(encoding="utf-8"))["model_outdated"]
    english, german = source["en"]["body"], source["de"]["body"]
    assert "The task continues by itself in a new session" in english
    assert "only if someone interrupted the waiting start while no instruction was waiting does it continue" in english
    assert "If it waited on the device of its main agent, that device stops it" in english
    assert "the main agent then sees it ended" in english
    assert "if it waited on another device, the main agent's request for it fails" in english
    assert "and the main agent sees it failed" in english
    assert "Die Aufgabe geht von selbst in einer neuen Session" in german
    assert "nur wenn jemand den wartenden Start unterbrochen hat, während keine Anweisung wartete" in german
    assert "Wartete er auf dem Gerät seines Hauptagenten, stoppt ihn dieses Gerät" in german
    assert "sieht ihn dann als beendet" in german
    assert "wartete er auf einem anderen Gerät, schlägt die Anforderung des Hauptagenten fehl" in german
    assert "als fehlgeschlagen" in german
    wrong = ("otherwise with your next prompt", "sonst mit deinem nächsten Prompt", "stopped or", "gestoppt oder")
    assert [text for text in wrong if text in english + german] == []
    for locale in ("en", "de"):
        catalog = json.loads((root / "web" / "src" / "core" / "i18n" / f"errors.{locale}.json").read_text("utf-8"))
        assert catalog["model_outdated"] == source[locale]


def test_the_german_texts_call_the_models_default_standard() -> None:
    """The German catalog calls the default `Standard` everywhere (REVIEW.md, calm pages C10): the actions that offer
    to clear the task's model say so too, never `Voreinstellung`, in the source and the generated catalog."""
    root = Path(__file__).resolve().parents[4]
    source = json.loads((root / "web" / "scripts" / "error-texts.json").read_text(encoding="utf-8"))
    catalog = json.loads((root / "web" / "src" / "core" / "i18n" / "errors.de.json").read_text(encoding="utf-8"))
    for code in ("device_outdated", "model_not_allowed", "model_outdated"):
        for action in (source[code]["de"]["action"], catalog[code]["action"]):
            assert "setze das Modell der Aufgabe auf den Standard zurück" in action, code
            assert "Voreinstellung" not in action, code


def _outdated_scene(desk: Desk) -> tuple[Actor, Actor]:
    """`current` runs the model, `old` does not and is the idler one: a task without a model starts on `old`."""
    current, old = desk.scene.device, desk.scene.other_device
    _announce(desk, current)
    desk.execute("UPDATE hub.device SET features = '{}' WHERE id = %s", old.id)
    desk.online(old, load=(1, 1))
    desk.online(current, load=(90, 20))
    return current, old


def _entry_of(found: dict[str, Any], session: str) -> dict[str, Any]:
    return dict(next(item for item in found["sessions"] if item["session_id"] == session))


def test_the_successor_of_an_ended_start_of_a_new_task_continues_nothing(world: World, fleet: Fleet) -> None:
    """The ended start ran no agent: the successor's entry in `GET /v1/device/state` of the device that runs the model
    names no `resume_from` and no `failovers` entry for it - a new task starts fresh, no emergency restore and no
    \"the device failed\" note; its session row still says how it continues (`model_outdated`)."""
    desk = org_desk(world)
    writer = desk.scene.writer
    current, old = _outdated_scene(desk)
    task, session = desk.started()
    assert desk.session(session)["device_id"] == old.id
    assert _put(writer, task, OPUS_48).status_code == 200
    successor, device = _newest_main(desk, task)
    assert device == current.id
    found = state(fleet, current)
    assert "resume_from" not in _entry_of(found, successor)
    assert [item for item in found["failovers"] if item["session_id"] == successor] == []
    assert desk.session(successor)["model_outdated"] is True


def test_the_successor_of_an_ended_follow_up_resumes_the_session_before_it(world: World, fleet: Fleet) -> None:
    """A follow-up's start waited on the outdated device when the model was chosen: its successor resumes the task's
    earlier session that ran (`resume_from`), not the ended start."""
    desk = org_desk(world)
    writer = desk.scene.writer
    current, old = _outdated_scene(desk)
    task, first = desk.started()
    desk.walk(first, "vm_assigning", "prompt_delivering", "working", "idle", device=old)
    desk.transition(first, "stopped", device=old)
    desk.hub.clock.advance(1)
    assert desk.prompt(writer, task).status_code == 200
    queued, device = _newest_main(desk, task)
    assert (queued != first, device) == (True, old.id)
    assert _put(writer, task, OPUS_48).status_code == 200
    successor, device = _newest_main(desk, task)
    assert (successor not in (first, queued), device) == (True, current.id)
    found = state(fleet, current)
    assert _entry_of(found, successor)["resume_from"] == first
    assert [item for item in found["failovers"] if item["session_id"] == successor] == []


def test_the_successor_of_an_ended_failover_start_continues_the_session_lost_with_its_device(
    world: World, fleet: Fleet
) -> None:
    """Review 2 at c352049e: K works on the device that runs the model, that device fails, the sweep moves the task to
    the outdated device (L, `failover_of` = K, with K's interrupted instruction) and the model is chosen while L still
    waits there. L ran no agent: its successor takes over L's marks and continues K - listed in `failovers` of its
    device with `from_session` = K (the runner reopens K's accepted delivery), `resume_from` K, the checkpoint pinned
    for K (not a later upload), its row no `model_outdated`, K's instruction pending for it - while its first
    transition and audit still say `model_outdated`."""
    desk = org_desk(world)
    writer = desk.scene.writer
    current, old = _outdated_scene(desk)
    task, lost = failover_working(desk, current)
    pinned = context_object(desk, task, lost)
    failover_fail(desk, current)
    assert failover_sweep(desk) == 1
    queued, device = _newest_main(desk, task)
    assert (queued != lost, device) == (True, old.id)
    marks = "SELECT failover_of::text, restore_object::text FROM hub.session WHERE id = %s"
    assert desk.rows(marks, queued) == [(lost, pinned)]
    desk.hub.clock.advance(1)
    context_object(desk, task, lost)  # a late upload of the lost device never changes what is restored
    with desk.hub.pool.connection() as connection:
        interrupted = [prompt.event_id for prompt in prompts.routing(connection, [task])[lost].delivered[-1:]]
    assert len(interrupted) == 1
    desk.hub.clock.advance(1)
    assert _put(writer, task, OPUS_48).status_code == 200
    assert desk.session(queued)["state_reason"] == "model_outdated"
    successor, device = _newest_main(desk, task)
    assert (successor not in (lost, queued), device) == (True, None)  # the device that runs the model is away
    desk.online(current)
    jobs.sweep(desk.hub.app.state.hub)
    assert _newest_main(desk, task) == (successor, current.id)
    assert desk.rows(marks, successor) == [(lost, pinned)]  # L's marks: K and the checkpoint pinned for it
    shown = desk.session(successor)
    assert (shown["failover_of"], shown["model_outdated"], shown["cut"]) == (lost, False, False)
    assert (_first_reason(desk, successor), _requested(desk, successor)) == (
        "model_outdated",
        [("hub", "model_outdated")],
    )
    found = state(fleet, current)
    assert [item for item in found["failovers"] if item["session_id"] == successor] == [
        {"session_id": successor, "from_session": lost, "cancelled_runs": 0}
    ]
    assert _entry_of(found, successor)["resume_from"] == lost
    with desk.hub.pool.connection() as connection:
        routed = prompts.routing(connection, [task])
    assert [prompt.event_id for prompt in routed[successor].pending] == interrupted


def test_an_ended_start_in_between_keeps_a_failed_checkpoint_left_out(desk: Desk) -> None:
    """`start_failures.refused`: the start before the ended one failed from the checkpoint; the ended start never got
    to its restore, so the successor is still not offered the checkpoint (as after a capacity refusal)."""
    writer = desk.scene.writer
    task, _first, checkpoint = working_task(desk)
    one = placed_attempt(desk, task)
    fail_start(desk, one, restored=checkpoint)
    two = placed_attempt(desk, task)
    assert recovery_entry(desk, two)["context_refused"] == {"object_id": checkpoint}
    on = placed(desk, two)
    other = desk.scene.other_device if on.id == desk.scene.device.id else desk.scene.device
    desk.execute("UPDATE hub.device SET features = '{}' WHERE id = %s", on.id)
    _announce(desk, other)
    assert _put(writer, task, OPUS_48).status_code == 200
    assert desk.session(two)["state_reason"] == "model_outdated"
    successor, device = _newest_main(desk, task)
    assert device == other.id
    found = recovery_entry(desk, successor)
    assert "context" not in found
    assert found["context_refused"] == {"object_id": checkpoint}
    assert found["resume_from"] == one


def test_the_task_model_of_a_task(desk: Desk) -> None:
    """`load.task_model`: whether the task's model is chosen; False for an unknown task."""
    _announce(desk)
    response, body = _create(desk, desk.scene.writer, FABLE)
    assert response.status_code == 200, response.text
    plain, _session = desk.started()
    with desk.hub.pool.connection() as connection:
        assert load.task_model(connection, body["task_id"]) is True
        assert load.task_model(connection, plain) is False
        assert load.task_model(connection, new_id()) is False


@pytest.mark.parametrize("case", ["reader", "other_writer", "unknown", "bad_id", "bad_model", "withheld"])
def test_refused_model_writes(desk: Desk, case: str) -> None:
    writer, reader = desk.scene.writer, desk.scene.reader
    _announce(desk)
    task, _session = desk.started()
    caller, path, model = {
        "reader": (reader, task, OPUS_48),
        "other_writer": (desk.scene.admin, task, OPUS_48),  # may write the task, but it runs on its owner's accesses
        "unknown": (writer, new_id(), OPUS_48),
        "bad_id": (writer, "not-a-uuid", OPUS_48),
        "bad_model": (writer, task, "claude-unknown-9"),
        "withheld": (writer, task, "claude-opus-4-1-20250805"),
    }[case]
    response = _put(caller, path, model, **NO_CONTRACT)
    expected = {
        "reader": (403, {"error": "forbidden"}),
        "other_writer": (403, {"error": "forbidden"}),
        "unknown": (404, {"error": "not_found"}),
        "bad_id": (404, {"error": "not_found"}),
        "bad_model": (400, {"error": "params_invalid", "detail": {"pointers": ["/model_id"]}}),
        "withheld": (400, {"error": "params_invalid", "detail": {"pointers": ["/model_id"]}}),
    }[case]
    assert (response.status_code, response.json()) == expected
    assert desk.rows("SELECT model_id FROM hub.task WHERE id = %s", task) == [(None,)]
    assert audit_rows(desk, "task.model") == []


def test_a_malformed_body_is_refused(desk: Desk) -> None:
    task, _session = desk.started()
    for body in ({}, {"model_id": 4}, {"model_id": "-x"}, {"model_id": None, "more": 1}):
        response = desk.scene.writer.browser.put(f"/v1/tasks/{task}/model", json=body, **NO_CONTRACT)
        assert response.status_code == 400, body
        assert response.json()["error"] == "request_invalid"
