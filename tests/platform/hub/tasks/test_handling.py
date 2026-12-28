"""U-HUB-tasks (ADR-1012 sections 1, 4 and 6): how a task is handled and the organization's role models.

`POST /v1/tasks` takes `handling` (`todo` for a captured task, `session` or `orchestrator` with the prompt or
`start`), the task row carries it, `PUT /v1/tasks/{task}/handling` changes it while no main session runs, the first
agent of a to-do makes it `session`, a handling a person chose stores the organization's role model when no model was
chosen, `GET`/`PUT /v1/orgs/{org}/task-handling` read and set the organization's setting, and everything new is gone
while the feature switch `task_handling` is off.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.handling import settings as handling_settings
from agent_hub.handling import task as handling_task
from agent_hub.scheduler import load
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.conftest import SWITCHED_OFF, switched_off
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.sessions.test_device_state import org_desk, state
from tests.platform.hub.tasks.support import Desk, audit_rows, frames

FABLE, OPUS = "claude-fable-5-2", handling_settings.DEFAULTS["session_model"]
"""DFX's orchestrator model and its executor and single-session model (`handling.settings.DEFAULTS`;
decisions/CLI-355.md decision 9 and its amendments)."""
OWN_OPUS = "claude-opus-5-6" if OPUS == "claude-opus-5-5" else "claude-opus-5-5"
"""The other Opus model of the catalog, not DFX's setting: a row that names it is an organization's own choice and
stays when DFX's setting changes (the amendments to decisions/CLI-355.md decision 9 move it between the two)."""
DEFAULTS: dict[str, Any] = {
    "orchestrator_model": FABLE,
    "executor_model": OPUS,
    "session_model": OPUS,
    "default_handling": "session",
    "default_modes": [],
}
NO_CONTRACT: dict[str, Any] = {"extensions": {"contract": False}}
ANALYSIS = '{"scope": "wg", "since": "2026-11-14T12:00:00.123Z", "until": "2026-11-21T12:00:00.123Z"}'
TEAM = {
    **DEFAULTS,
    "orchestrator_model": OPUS,
    "session_model": "claude-sonnet-5-5",
    "default_handling": "orchestrator",
}


def _announce(desk: Desk) -> None:
    """Both devices announce `task.model`: they run a task with a model, also a role model (ADR-641 section 2 as
    amended 2026-12-12); a device without it is no candidate of such a task."""
    for device in (desk.scene.device, desk.scene.other_device):
        desk.execute("UPDATE hub.device SET features = '{task.model}' WHERE id = %s", device.id)


def _create(desk: Desk, *, captured: bool = False, checked: bool = True, **more: Any) -> tuple[Any, dict[str, Any]]:
    writer = desk.scene.writer
    task_id = new_id()
    events = desk.task_events(writer, task_id)
    body = {"task_id": task_id, "wg_id": desk.wg, "events": events[:1] if captured else events, **more}
    return writer.browser.post("/v1/tasks", json=body, **({} if checked else NO_CONTRACT)), body


def _stored(desk: Desk, task: str) -> tuple[Any, ...]:
    return desk.rows("SELECT handling, model_id FROM hub.task WHERE id = %s", task)[0]


def _put(actor: Actor, task: str, handling: object) -> Any:
    options = {} if handling in ("todo", "session", "orchestrator") else NO_CONTRACT
    return actor.browser.put(f"/v1/tasks/{task}/handling", json={"handling": handling}, **options)


def _setting(desk: Desk, actor: Actor, values: dict[str, Any] | None = None) -> Any:
    path = f"/v1/orgs/{desk.org}/task-handling"
    return actor.browser.get(path) if values is None else actor.browser.put(path, json=values)


# ------------------------------------------------------------------------------------------- POST /v1/tasks


def test_a_chosen_handling_is_stored_with_its_role_model_and_a_repeat_names_the_same(desk: Desk) -> None:
    _announce(desk)
    response, body = _create(desk, handling="orchestrator")
    assert response.status_code == 200, response.text
    assert (response.json()["task"]["handling"], response.json()["task"]["model_id"]) == ("orchestrator", FABLE)
    assert audit_rows(desk, "task.create")[-1][3]["handling"] == "orchestrator"
    assert desk.scene.writer.browser.post("/v1/tasks", json=body).json()["replayed"] is True
    without = {key: value for key, value in body.items() if key != "handling"}
    assert desk.scene.writer.browser.post("/v1/tasks", json=without).json()["replayed"] is True
    other = desk.scene.writer.browser.post("/v1/tasks", json={**body, "handling": "session"})
    assert (other.status_code, other.json()) == (409, {"error": "id_conflict"})
    response, body = _create(desk, handling="session")
    assert _stored(desk, body["task_id"]) == ("session", OPUS)
    _chosen, body = _create(desk, handling="session", model_id=FABLE)
    assert _stored(desk, body["task_id"]) == ("session", FABLE)  # the person's model wins
    assert desk.scene.writer.browser.post("/v1/tasks", json=body).json()["replayed"] is True
    _todo, body = _create(desk, captured=True, handling="todo")
    assert _stored(desk, body["task_id"]) == ("todo", None)  # a to-do starts nothing and stores no model
    assert audit_rows(desk, "task.create")[-1][3]["handling"] == "todo"
    started, body = _create(desk, captured=True, start=True, handling="orchestrator")
    assert started.status_code == 200, started.text
    assert started.json()["session"] is not None
    assert _stored(desk, body["task_id"]) == ("orchestrator", FABLE)


def test_without_a_handling_the_organizations_preselection_and_role_model_apply(desk: Desk) -> None:
    _announce(desk)
    response, body = _create(desk)
    assert response.status_code == 200, response.text
    assert _stored(desk, body["task_id"]) == ("session", OPUS)  # DFX's preselection and single-session model
    assert "handling" not in audit_rows(desk, "task.create")[-1][3]
    captured, body = _create(desk, captured=True)
    assert (captured.json()["task"]["handling"], _stored(desk, body["task_id"])) == ("todo", ("todo", None))
    # the organization's preselected handling applies to a task that names none, with the model of that role
    assert _setting(desk, desk.scene.admin, TEAM).status_code == 200
    _response, body = _create(desk)
    assert _stored(desk, body["task_id"]) == ("orchestrator", OPUS)  # never the owner's default for the no-code role
    assert _setting(desk, desk.scene.admin, {**TEAM, "default_handling": "todo"}).status_code == 200
    _response, body = _create(desk)
    assert _stored(desk, body["task_id"]) == ("session", "claude-sonnet-5-5")  # a preselected to-do: one session
    _response, body = _create(desk, handling="session")
    assert _stored(desk, body["task_id"]) == ("session", "claude-sonnet-5-5")  # the team's role model


def test_a_repeat_replays_after_the_setting_changed_but_not_after_the_person_chose_a_model(desk: Desk) -> None:
    """A lost answer is repeated with the same request: the role model the hub stored then still matches, whatever
    the organization's setting says now; a model the person chose since does not (ADR-1012 section 4)."""
    _announce(desk)
    writer = desk.scene.writer
    response, body = _create(desk)
    assert response.status_code == 200, response.text
    assert _stored(desk, body["task_id"]) == ("session", OPUS)
    assert _setting(desk, desk.scene.admin, {**DEFAULTS, "session_model": "claude-sonnet-5-5"}).status_code == 200
    again = writer.browser.post("/v1/tasks", json=body)
    assert (again.status_code, again.json()["replayed"]) == (200, True)
    assert writer.browser.put(f"/v1/tasks/{body['task_id']}/model", json={"model_id": OPUS}).status_code == 200
    refused = writer.browser.post("/v1/tasks", json=body)
    assert (refused.status_code, refused.json()) == (409, {"error": "id_conflict"})


# ------------------------------------------------------- with the agent programs of ADR-1027 (decisions of 2026-12-13)

CODEX: dict[str, Any] = {"agent_program": "codex-app-server", "provider_family": "openai", "access_kind": "api_key"}
GOOGLE: dict[str, Any] = {"agent_program": "antigravity-cli", "provider_family": "google", "access_kind": "api_key"}
CLAUDE_KEY: dict[str, Any] = {"agent_program": "claude-code", "provider_family": "claude", "access_kind": "api_key"}
DFX_ACCESS: dict[str, Any] = {
    "agent_program": "claude-code",
    "provider_family": "openrouter",
    "access_kind": "platform",
}
SONNET = "claude-sonnet-5-5"


def _agent_default(desk: Desk, combination: dict[str, str], model: str | None = None) -> None:
    """An admin sets the workgroup's default combination (ADR-1027 section 4) with `model` (null: none)."""
    path = f"/v1/workgroups/{desk.wg}/agent-default"
    response = desk.scene.admin.browser.put(path, json={**combination, "model_id": model})
    assert response.status_code == 200, response.text


def _by_role(desk: Desk, task: str) -> tuple[Any, ...]:
    return desk.rows("SELECT handling, model_id, model_by_role FROM hub.task WHERE id = %s", task)[0]


def test_a_workgroup_default_that_names_a_model_precedes_the_role_model(desk: Desk) -> None:
    """Decision (a): the workgroup's default combination is the more specific, admin-set rule - its model is the task's
    model as ADR-1027 stores it (a choice), and the role model applies only to a task that gets no model at all."""
    _announce(desk)
    _agent_default(desk, CLAUDE_KEY, SONNET)
    response, body = _create(desk, handling="orchestrator")
    assert response.status_code == 200, response.text
    assert _by_role(desk, body["task_id"]) == ("orchestrator", SONNET, False)
    assert response.json()["task"]["combination"] == {**CLAUDE_KEY, "model_id": SONNET}
    # a default without a model leaves the task the role model of its handling, a preference
    _agent_default(desk, CLAUDE_KEY)
    _response, body = _create(desk, handling="orchestrator")
    assert _by_role(desk, body["task_id"]) == ("orchestrator", FABLE, True)
    # the person's model wins over both
    _response, body = _create(desk, handling="session", model_id=FABLE)
    assert _by_role(desk, body["task_id"]) == ("session", FABLE, False)


@pytest.mark.parametrize("program", ["first", "second"])
def test_an_orchestrator_session_runs_on_the_first_and_the_second_agent_program(desk: Desk, program: str) -> None:
    """Decision (b) as amended: like every session type (ADR-1027 section 13), a task handled by an orchestrator session
    runs on either program - named or the workgroup's default -, and a task pinned to it becomes one. The third
    program is refused at `/agent_program`, its default gives the first program, and a task pinned to it never becomes
    an orchestrator task (`409 combination_unavailable`, reason `profile`); `session` and `todo` work with any."""
    named = CLAUDE_KEY if program == "first" else CODEX
    _announce(desk)
    response, body = _create(desk, handling="orchestrator", **named)
    assert response.status_code == 200, response.text
    # the role model only where the combination allows it (decision (c))
    model = FABLE if program == "first" else None
    assert response.json()["task"]["combination"] == {**named, "model_id": model}
    _agent_default(desk, named)
    response, body = _create(desk, handling="orchestrator")
    assert response.json()["task"]["combination"] == {**named, "model_id": model}
    captured, body = _create(desk, captured=True, handling="todo")
    assert captured.json()["task"]["combination"] == {**named, "model_id": None}
    changed = _put(desk.scene.writer, body["task_id"], "orchestrator")
    assert changed.status_code == 200, changed.text
    assert _stored(desk, body["task_id"])[0] == "orchestrator"
    refused, _body = _create(desk, handling="orchestrator", **GOOGLE)
    assert (refused.status_code, refused.json()["detail"]) == (400, {"pointers": ["/agent_program"]})
    _agent_default(desk, GOOGLE)
    response, body = _create(desk, handling="orchestrator")
    assert response.status_code == 200, response.text
    assert response.json()["task"]["combination"]["agent_program"] == "claude-code"
    session, body = _create(desk, handling="session")
    assert session.json()["task"]["combination"] == {**GOOGLE, "model_id": None}
    changed = _put(desk.scene.writer, body["task_id"], "orchestrator")
    assert (changed.status_code, changed.json()) == (
        409,
        {"error": "combination_unavailable", "detail": {"reason": "profile"}},
    )
    assert _stored(desk, body["task_id"]) == ("session", None)
    captured, body = _create(desk, captured=True, handling="todo")
    assert captured.status_code == 200, captured.text
    assert _stored(desk, body["task_id"]) == ("todo", None)


def test_a_role_model_is_stored_only_where_the_tasks_combination_allows_it(desk: Desk) -> None:
    """Decision (c): a task pinned to Codex, or to DFX access, gets no Claude role model and runs as without one
    (ADR-1027's own default); a task pinned to a Claude family keeps its role model as before."""
    _announce(desk)
    codex, body = _create(desk, handling="session", **CODEX)
    assert codex.status_code == 200, codex.text
    assert _by_role(desk, body["task_id"]) == ("session", None, False)
    assert codex.json()["task"]["combination"] == {**CODEX, "model_id": None}
    _dfx, body = _create(desk, handling="session", **DFX_ACCESS)
    assert _by_role(desk, body["task_id"]) == ("session", None, False)
    claude, body = _create(desk, handling="session", **CLAUDE_KEY)
    assert _by_role(desk, body["task_id"]) == ("session", OPUS, True)
    assert claude.json()["task"]["combination"] == {**CLAUDE_KEY, "model_id": OPUS}


def _entry(fleet: Fleet, device: Actor, session: str) -> dict[str, Any]:
    """The session's entry of the device's `GET /v1/device/state`."""
    found = {item["session_id"]: item for item in state(fleet, device)["sessions"]}
    return dict(found[session])


def test_a_role_model_is_a_preference_placed_on_any_device_and_not_required(world: World, fleet: Fleet) -> None:
    """ADR-1012 section 4: the role model the hub stored is a preference, not a choice - no device decides it, the
    task is placed like one without a model (also on a device that has not announced `task.model`), and the device
    state names it as `model_id_pref` without `model_required`, so the access fallback still applies."""
    desk = org_desk(world)
    desk.execute("UPDATE hub.device SET features = '{}'")  # no device of the workgroup runs a chosen model
    response, body = _create(desk, handling="orchestrator")
    assert response.status_code == 200, response.text
    task, session = body["task_id"], response.json()["session"]["session_id"]
    assert desk.rows("SELECT handling, model_id, model_by_role FROM hub.task WHERE id = %s", task) == [
        ("orchestrator", FABLE, True)
    ]
    assert desk.placed(response)["session"]["device_id"] == desk.scene.device.id
    with desk.hub.pool.connection() as connection:
        assert load.task_model(connection, task) is False
    entry = _entry(fleet, desk.scene.device, session)
    assert entry["model_id_pref"] == FABLE
    assert "model_required" not in entry


def test_a_persons_model_is_required_and_only_a_device_that_runs_it_takes_the_task(world: World, fleet: Fleet) -> None:
    """A model a person chose - at creation, or with `PUT /v1/tasks/{task}/model` on a task with a role model, which
    clears the mark - is a choice (ADR-641 section 2 as amended): required, and placed only on a device that announced
    `task.model`; without one the task waits `device_outdated`."""
    desk = org_desk(world)
    desk.execute("UPDATE hub.device SET features = '{}'")
    response, body = _create(desk, handling="session", model_id=FABLE)
    assert response.status_code == 200, response.text
    assert response.json()["session"]["device_id"] is None
    assert desk.task(body["task_id"])["state_reason"] == "device_outdated"
    # a role model the person then chooses as their own: the mark goes, and the placement filters from then on
    response, body = _create(desk, handling="session")
    task, session = body["task_id"], response.json()["session"]["session_id"]
    assert desk.placed(response)["session"]["device_id"] == desk.scene.device.id
    chosen = desk.scene.writer.browser.put(f"/v1/tasks/{task}/model", json={"model_id": OPUS})
    assert chosen.status_code == 200, chosen.text
    assert desk.rows("SELECT model_id, model_by_role FROM hub.task WHERE id = %s", task) == [(OPUS, False)]
    with desk.hub.pool.connection() as connection:
        assert load.task_model(connection, task) is True
    # the start on the device without `task.model` is taken back, and its successor waits for a device that runs it
    assert desk.session(session)["state"] == "failed"
    assert desk.task(task)["state_reason"] == "device_outdated"
    # with the feature announced the person's model is required in the device state
    desk.execute("UPDATE hub.device SET features = '{task.model}' WHERE id = %s", desk.scene.device.id)
    response, body = _create(desk, handling="session", model_id=FABLE)
    entry = _entry(fleet, desk.scene.device, response.json()["session"]["session_id"])
    assert (entry["model_id_pref"], entry["model_required"]) == (FABLE, True)


@pytest.mark.parametrize(
    ("captured", "more"),
    [
        (True, {"handling": "session"}),  # a captured task is only a to-do
        (True, {"handling": "orchestrator"}),
        (False, {"handling": "todo"}),  # a task with its prompt is no to-do
        (False, {"handling": "team"}),
        (False, {"handling": None}),
        (False, {"handling": "orchestrator", "analysis": {"scope": "wg"}}),  # an analysis is one session
    ],
)
def test_a_handling_that_does_not_fit_is_refused(desk: Desk, captured: bool, more: dict[str, Any]) -> None:
    response, _body = _create(desk, captured=captured, checked=False, **more)
    assert (response.status_code, response.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/handling"]}},
    )
    assert desk.rows("SELECT count(*) FROM hub.task") == [(0,)]


def test_the_hosted_orchestrator_and_an_analysis_are_created_as_one_session(desk: Desk) -> None:
    """`for_new_task` with `special`: whatever the organization preselects, they are `session` (ADR-1012 section 1)."""
    assert _setting(desk, desk.scene.admin, TEAM).status_code == 200  # the team preselects the orchestrator
    with desk.hub.pool.connection() as connection:
        org = UUID(desk.org)
        on, off = desk.hub.config.features, SWITCHED_OFF

        def handled(named: str | None, *, captured: bool = False, special: bool = False, switches: Any = on) -> str:
            return handling_task.for_new_task(
                connection, org, named, captured=captured, special=special, switches=switches
            )

        assert handled(None, special=True) == "session"
        assert handled(None) == "orchestrator"
        assert handled(None, captured=True) == "todo"
        assert handled("session") == "session"
        assert handled(None, switches=off) == "session"  # off: no preselection of the organization applies
        assert handled(None, captured=True, switches=off) == "todo"


# ------------------------------------------------------------------------------- PUT /v1/tasks/{task}/handling


def test_a_writer_chooses_the_handling_of_a_to_do_before_its_agent_starts(
    desk: Desk, published: MemoryPublisher
) -> None:
    _announce(desk)
    writer = desk.scene.writer
    _captured, body = _create(desk, captured=True)
    task = body["task_id"]
    published.clear()
    response = _put(writer, task, "orchestrator")
    assert response.status_code == 200, response.text
    assert response.json()["task"]["handling"] == "orchestrator"
    assert [frame["handling"] for frame in frames(published, "task")] == ["orchestrator"]
    assert [(row[0], row[2], row[3]) for row in audit_rows(desk, "task.handling")] == [
        ("user", task, {"handling": "orchestrator"})
    ]
    assert _put(writer, task, "orchestrator").status_code == 200  # unchanged: nothing written
    assert len(audit_rows(desk, "task.handling")) == 1
    # its first agent starts as an orchestrator session with the role model
    assert desk.prompt(writer, task).status_code == 200
    assert _stored(desk, task) == ("orchestrator", FABLE)
    refused = _put(writer, task, "session")
    assert (refused.status_code, refused.json()) == (409, {"error": "conflict", "detail": {"reason": "running"}})
    assert writer.browser.post(f"/v1/tasks/{task}/close", json={}).status_code == 200
    closed = _put(writer, task, "session")
    assert (closed.status_code, closed.json()) == (409, {"error": "conflict", "detail": {"reason": "closed"}})


def test_the_first_prompt_of_a_to_do_starts_one_session_with_its_role_model(desk: Desk) -> None:
    _announce(desk)
    _captured, body = _create(desk, captured=True)
    task = body["task_id"]
    assert desk.prompt(desk.scene.writer, task).status_code == 200
    assert _stored(desk, task) == ("session", OPUS)
    assert [row[3] for row in audit_rows(desk, "task.handling")] == [{"handling": "session"}]
    # a further prompt creates no second change
    assert desk.prompt(desk.scene.writer, task).status_code == 200
    assert len(audit_rows(desk, "task.handling")) == 1


def test_a_change_of_the_role_brings_its_model_unless_a_person_chose_one(desk: Desk) -> None:
    """ADR-1012 section 4: a model the hub stored as a role model follows a change between `session` and
    `orchestrator`; a model the person chose stays."""
    _announce(desk)
    writer = desk.scene.writer
    _captured, body = _create(desk, captured=True)
    task = body["task_id"]
    assert desk.prompt(writer, task).status_code == 200
    desk.execute("UPDATE hub.session SET state = 'stopped', ended_at = now() WHERE task_id = %s", task)
    assert _stored(desk, task) == ("session", OPUS)
    assert _put(writer, task, "orchestrator").status_code == 200
    assert _stored(desk, task) == ("orchestrator", FABLE)
    assert [row[3] for row in audit_rows(desk, "task.model")] == [{"model_id": FABLE}]
    assert _put(writer, task, "session").status_code == 200
    assert _stored(desk, task) == ("session", OPUS)
    # the person's model stays through every change
    chosen = writer.browser.put(f"/v1/tasks/{task}/model", json={"model_id": "claude-sonnet-5-5"})
    assert chosen.status_code == 200, chosen.text
    assert _put(writer, task, "orchestrator").status_code == 200
    assert _stored(desk, task) == ("orchestrator", "claude-sonnet-5-5")
    # a task created with the person's model keeps it too; one created with the hub's role model follows
    _response, body = _create(desk, model_id="claude-sonnet-5-5")
    desk.execute("UPDATE hub.session SET state = 'stopped', ended_at = now() WHERE task_id = %s", body["task_id"])
    assert _put(writer, body["task_id"], "orchestrator").status_code == 200
    assert _stored(desk, body["task_id"]) == ("orchestrator", "claude-sonnet-5-5")
    _response, body = _create(desk)
    desk.execute("UPDATE hub.session SET state = 'stopped', ended_at = now() WHERE task_id = %s", body["task_id"])
    assert _put(writer, body["task_id"], "orchestrator").status_code == 200
    assert _stored(desk, body["task_id"]) == ("orchestrator", FABLE)
    # two roles with the same model: a change writes no model and audits none
    equal = {**DEFAULTS, "orchestrator_model": OPUS}
    assert _setting(desk, desk.scene.admin, equal).status_code == 200
    _response, same = _create(desk)
    desk.execute("UPDATE hub.session SET state = 'stopped', ended_at = now() WHERE task_id = %s", same["task_id"])
    audited = len(audit_rows(desk, "task.model"))
    assert _put(writer, same["task_id"], "orchestrator").status_code == 200
    assert _stored(desk, same["task_id"]) == ("orchestrator", OPUS)
    assert len(audit_rows(desk, "task.model")) == audited
    # no device decides it any more: without a device that announced `task.model` the role model still follows
    desk.execute("UPDATE hub.device SET features = '{}'")
    assert _put(writer, body["task_id"], "session").status_code == 200
    assert _stored(desk, body["task_id"]) == ("session", OPUS)


def test_an_organization_that_stored_another_opus_model_keeps_it(desk: Desk) -> None:
    """The amendments to CLI-355 decision 9: DFX's Opus model is the role model only where DFX's setting applies (no
    row); an organization whose row names the other Opus model chose it, so its new tasks keep it, and a task stored
    with a role model keeps that one when the default changes."""
    _announce(desk)
    _response, before = _create(desk)
    assert _stored(desk, before["task_id"]) == ("session", OPUS)  # no row: DFX's setting
    own = {**DEFAULTS, "executor_model": OWN_OPUS, "session_model": OWN_OPUS}
    assert _setting(desk, desk.scene.admin, own).json()["settings"] == own
    _response, body = _create(desk)
    assert _stored(desk, body["task_id"]) == ("session", OWN_OPUS)
    assert _stored(desk, before["task_id"]) == ("session", OPUS)


def test_a_task_that_had_an_agent_never_becomes_a_to_do_again(desk: Desk) -> None:
    writer = desk.scene.writer
    _captured, body = _create(desk, captured=True)
    task = body["task_id"]
    assert desk.prompt(writer, task).status_code == 200
    # its main session ended: the handling may change, but never back to a to-do
    desk.execute("UPDATE hub.session SET state = 'stopped', ended_at = now() WHERE task_id = %s", task)
    refused = _put(writer, task, "todo")
    assert (refused.status_code, refused.json()) == (409, {"error": "conflict", "detail": {"reason": "started"}})
    assert _put(writer, task, "orchestrator").status_code == 200
    assert _stored(desk, task)[0] == "orchestrator"
    # a captured task that never had an agent may go back to a to-do
    _captured, body = _create(desk, captured=True)
    assert _put(writer, body["task_id"], "session").status_code == 200
    assert _put(writer, body["task_id"], "todo").status_code == 200


def test_a_chosen_session_gets_its_role_model_and_a_chosen_model_stays(desk: Desk) -> None:
    _announce(desk)
    writer = desk.scene.writer
    _captured, body = _create(desk, captured=True)
    assert _put(writer, body["task_id"], "session").status_code == 200
    assert desk.prompt(writer, body["task_id"]).status_code == 200
    assert _stored(desk, body["task_id"]) == ("session", OPUS)
    _captured, body = _create(desk, captured=True, model_id=FABLE)
    assert _put(writer, body["task_id"], "session").status_code == 200
    assert desk.prompt(writer, body["task_id"]).status_code == 200
    assert _stored(desk, body["task_id"]) == ("session", FABLE)


@pytest.mark.parametrize("kind", ["orchestrator", "analysis"])
def test_the_hosted_orchestrator_and_an_analysis_stay_one_session(desk: Desk, kind: str) -> None:
    _captured, body = _create(desk, captured=True)
    task = body["task_id"]
    desk.execute("UPDATE hub.task SET handling = 'session' WHERE id = %s", task)
    if kind == "orchestrator":
        desk.execute(
            'UPDATE hub.task SET agent_profile = \'{"name": "orchestrator", "operations": [], "reads": "all"}\''
            " WHERE id = %s",
            task,
        )
    else:
        desk.execute("UPDATE hub.task SET analysis = %s WHERE id = %s", ANALYSIS, task)
    response = _put(desk.scene.writer, task, "orchestrator")
    assert (response.status_code, response.json()) == (403, {"error": "forbidden", "detail": {"reason": kind}})
    assert _put(desk.scene.writer, task, "session").status_code == 200


def test_who_may_change_the_handling(desk: Desk) -> None:
    _captured, body = _create(desk, captured=True)
    task = body["task_id"]
    assert _put(desk.scene.reader, task, "session").status_code == 403
    assert _put(desk.scene.stranger, task, "session").status_code in (403, 404)
    assert _put(desk.scene.writer, new_id(), "session").status_code == 404
    wrong = _put(desk.scene.writer, task, "team")
    assert wrong.status_code == 400
    assert _stored(desk, task) == ("todo", None)


# ------------------------------------------------------------------------------- the organization's setting


def test_the_organization_reads_and_an_admin_sets_its_role_models(desk: Desk) -> None:
    admin, writer, reader = desk.scene.admin, desk.scene.writer, desk.scene.reader
    expected = {"settings": DEFAULTS, "defaults": DEFAULTS, "stored": False, "set_at": None}
    assert (_setting(desk, reader).status_code, _setting(desk, reader).json()) == (200, expected)
    assert _setting(desk, writer, TEAM).status_code == 403  # only an admin
    assert _setting(desk, desk.scene.stranger).status_code in (403, 404)
    response = _setting(desk, admin, TEAM)
    assert response.status_code == 200, response.text
    answer = response.json()
    assert (answer["settings"], answer["defaults"], answer["stored"]) == (TEAM, DEFAULTS, True)
    assert answer["set_at"] is not None
    first = {**TEAM, "default_modes": "none"}  # the first row records every value, a list as flat text
    assert [(row[0], row[2], row[3]) for row in audit_rows(desk, "org.task_handling")] == [("user", desk.org, first)]
    assert _setting(desk, admin, TEAM).json() == answer  # unchanged: nothing written
    assert len(audit_rows(desk, "org.task_handling")) == 1
    changed = _setting(desk, admin, {**TEAM, "executor_model": FABLE})
    assert changed.json()["settings"]["executor_model"] == FABLE
    assert audit_rows(desk, "org.task_handling")[-1][3] == {"executor_model": FABLE}
    assert desk.rows("SELECT count(*) FROM hub.row_history WHERE table_name = 'org_task_handling'") == [(1,)]
    # back to the defaults: a row with DFX's values
    assert _setting(desk, admin, DEFAULTS).json()["settings"] == DEFAULTS


def test_an_admin_sets_the_default_modes_and_a_client_of_before_keeps_them(desk: Desk) -> None:
    """ADR-1417 addendum "The default is a setting": none until an admin sets `coordinator`; a request without the
    field, as a client of before sends it, keeps the stored one; the hub itself gives a task no mode by it."""
    admin = desk.scene.admin
    before = {name: value for name, value in DEFAULTS.items() if name != "default_modes"}
    assert _setting(desk, admin, before).json()["settings"] == DEFAULTS  # the first row without the field: none
    chosen = _setting(desk, admin, {**DEFAULTS, "default_modes": ["coordinator"]})
    assert chosen.status_code == 200, chosen.text
    assert (chosen.json()["settings"]["default_modes"], chosen.json()["defaults"]) == (["coordinator"], DEFAULTS)
    assert audit_rows(desk, "org.task_handling")[-1][3] == {"default_modes": "coordinator"}
    kept = _setting(desk, admin, {**before, "default_handling": "orchestrator"}).json()["settings"]
    assert kept == {**DEFAULTS, "default_handling": "orchestrator", "default_modes": ["coordinator"]}
    assert audit_rows(desk, "org.task_handling")[-1][3] == {"default_handling": "orchestrator"}
    response, body = _create(desk)
    assert response.status_code == 200, response.text
    assert desk.rows("SELECT count(*) FROM hub.task_mode WHERE task_id = %s", body["task_id"]) == [(0,)]
    emptied = _setting(desk, admin, {**kept, "default_modes": []}).json()["settings"]
    assert emptied["default_modes"] == []
    assert audit_rows(desk, "org.task_handling")[-1][3] == {"default_modes": "none"}


@pytest.mark.parametrize("modes", [["a38"], ["coordinator", "coordinator"], "coordinator", None])
def test_only_the_coordinator_may_be_a_default_mode(desk: Desk, modes: object) -> None:
    refused = desk.scene.admin.browser.put(
        f"/v1/orgs/{desk.org}/task-handling", json={**DEFAULTS, "default_modes": modes}, **NO_CONTRACT
    )
    assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")
    assert desk.rows("SELECT count(*) FROM hub.org_task_handling") == [(0,)]


def test_the_column_of_the_default_modes_takes_only_the_two_flat_lists(desk: Desk) -> None:
    """Hub migration `20261228012000_org_default_modes_flat`: a nested or shifted list, which the answer and the backup
    do not take, is refused by the table itself, and so is every other mode."""
    assert _setting(desk, desk.scene.admin, DEFAULTS).status_code == 200
    change = "UPDATE hub.org_task_handling SET default_modes = %s::text[] WHERE org_id = %s"
    for wrong in ("{{coordinator}}", "[0:0]={coordinator}", "{coordinator,coordinator}", "{a38}", "{NULL}"):
        with pytest.raises(psycopg.errors.CheckViolation):
            desk.execute(change, wrong, desk.org)
    for right in ("{coordinator}", "{}"):
        desk.execute(change, right, desk.org)


def test_a_model_the_platform_cannot_run_is_refused_in_the_setting(desk: Desk) -> None:
    wrong = {**DEFAULTS, "executor_model": "claude-unknown-9", "session_model": "claude-mythos-5-2"}
    response = desk.scene.admin.browser.put(f"/v1/orgs/{desk.org}/task-handling", json=wrong, **NO_CONTRACT)
    assert (response.status_code, response.json()) == (
        400,
        {"error": "params_invalid", "detail": {"pointers": ["/executor_model", "/session_model"]}},
    )
    malformed = desk.scene.admin.browser.put(
        f"/v1/orgs/{desk.org}/task-handling", json={**DEFAULTS, "default_handling": "team"}, **NO_CONTRACT
    )
    assert malformed.status_code == 400
    assert desk.rows("SELECT count(*) FROM hub.org_task_handling") == [(0,)]


# ------------------------------------------------------------------------------- the feature switch


@switched_off
def test_with_the_feature_off_nothing_of_it_is_served(desk: Desk) -> None:
    _announce(desk)
    response, _body = _create(desk, handling="session")
    assert (response.status_code, response.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/handling"]}},
    )
    captured, body = _create(desk, captured=True)
    assert captured.json()["task"]["handling"] == "todo"
    assert _put(desk.scene.writer, body["task_id"], "orchestrator").status_code == 404
    assert _setting(desk, desk.scene.reader).status_code == 404
    assert _setting(desk, desk.scene.admin, TEAM).status_code == 404
    assert desk.prompt(desk.scene.writer, body["task_id"]).status_code == 200
    assert _stored(desk, body["task_id"]) == ("session", None)  # the first agent: one session, as before
    # a row stored while the feature was on preselects nothing and gives no role model while it is off
    desk.execute(
        "INSERT INTO hub.org_task_handling (org_id, orchestrator_model, executor_model, session_model,"
        " default_handling, set_by, set_at) VALUES (%s, %s, %s, %s, 'orchestrator', %s, now())",
        desk.org,
        FABLE,
        OPUS,
        OPUS,
        desk.scene.admin.id,
    )
    response, body = _create(desk)
    assert response.status_code == 200, response.text
    assert _stored(desk, body["task_id"]) == ("session", None)
