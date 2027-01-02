"""U-HUB-profiles (ADR-1012 section 2): the orchestrator session writes no code itself - the platform refuses it.

The main session of a task whose handling is `orchestrator` works with the built-in `task_orchestrator`, computed by
the hub from the task's handling (`agent_hub.profiles.store.effective_many`): H2b of the registration accepts its
coordination and denies every type that writes or runs code; its children are not bound by it (they execute the
work), a child profile is checked against the ceiling without it, nobody assigns it, and the registration's answer
always names the child's own profile and the executor model the child runs on (ADR-1012 section 4).
"""

from __future__ import annotations

from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_hub.handling import settings as handling_settings
from agent_hub.models import access
from agent_hub.operations.types import OPERATION_TYPES
from agent_hub.profiles import device_state, model, store
from agent_hub.profiles.model import BUILTIN, COORDINATION_WRITES, TASK_ORCHESTRATOR
from agent_hub.scheduler import settings
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id

SUBAGENT = "subagent.request"
CODE = (
    "github.commit",
    "github.push",
    "github.rebase",
    "github.merge_base",
    "github.create_branch",
    "github.create_pull_request",
    "test.run",
    "workvm.request",
    "workvm.release",
    "mac.request",
    "mac.release",
    "security.report",
    "web.request",
    "host.exec",
    "host.file",
    "cloudflare.pages_deploy",
    "cloudflare.pages_rollback",
)
"""The types that write or run code, and the deploys (ADR-1012 section 2): every one is denied to an orchestrator
session, also the laptop bridge's commands and files (`host.exec`, `host.file`, ADR-904 stage S4a)."""
COORDINATION = (
    SUBAGENT,
    "subagent.instruct",
    "subagent.stop",
    "review.verdict",
    "github.comment",
    "github.get_pull_request",
    "github.list_reviews",
    "github.checkout",
    "github.merge",
    "github.update_pull_request",
    "human.question",
    "task.complete",
)
"""Coordination an orchestrator session keeps (ADR-1012 section 2)."""
EXECUTOR = handling_settings.DEFAULTS["executor_model"]
"""DFX's executor model (`handling.settings.DEFAULTS`; decisions/CLI-355.md decision 9 and its amendments)."""
ORCHESTRATOR_MODEL, HAIKU = "claude-fable-5-2", "claude-haiku-4-5"


def _orchestrating(ops: Ops) -> tuple[str, str]:
    """A task handled by `orchestrator` and its working main session."""
    task, session = ops.session()
    ops.desk.execute("UPDATE hub.task SET handling = 'orchestrator' WHERE id = %s", task)
    return task, session


def _child(ops: Ops, session: str, profile: str | None = None, model: str | None = None) -> dict[str, Any]:
    body = ops.request(session, SUBAGENT)
    if profile is not None:
        body["child_profile"] = profile
    if model is not None:
        body["child_model"] = model
    response = ops.register(body)
    assert response.status_code == 200, response.text
    answer = dict(response.json())
    if "child_session_id" in answer:
        ops.scene.sessions[answer["child_session_id"]] = ops.scene.sessions[session]
    return answer


def _requested(ops: Ops, child: str) -> Any:
    return ops.desk.rows("SELECT requested_model FROM hub.session WHERE id = %s", child)[0][0]


def test_the_profile_holds_coordination_and_nothing_that_writes_code() -> None:
    profile = BUILTIN[TASK_ORCHESTRATOR]
    assert set(COORDINATION) <= profile.operations
    assert not set(CODE) & profile.operations
    assert profile.operations >= COORDINATION_WRITES
    assert "browser.input" not in profile.operations
    assert profile.reads == "all"


def test_the_main_session_of_an_orchestrator_task_is_refused_every_code_operation(ops: Ops) -> None:
    _task, session = _orchestrating(ops)
    for op_type in CODE:
        operation, answer = ops.decide(session, op_type)
        assert answer == {"state": "denied", "error_code": "rights_denied"}, op_type
        assert ops.audit(operation)[0][:2] == ("operation.denied", "denied"), op_type
    allowed = BUILTIN[TASK_ORCHESTRATOR].operations
    for op_type in sorted(OPERATION_TYPES - allowed):
        assert ops.decide(session, op_type)[1] == {"state": "denied", "error_code": "rights_denied"}, op_type
    for op_type in COORDINATION:
        # a subagent: the tests below; a merge and a question: their answers below
        if op_type not in (SUBAGENT, "github.merge", "human.question"):
            assert ops.decide(session, op_type)[1] == {"state": "accepted"}, op_type
    # the profile keeps the question, the hub refuses it to every session (ADR-2911)
    assert ops.decide(session, "human.question")[1] == {"state": "rejected", "error_code": "question_needs_reason"}
    # the profile keeps `github.merge`: the hub's merge request of the task owner (ADR-1905), here of a pull request the
    # scene's hub does not keep
    assert ops.decide(session, "github.merge")[1] == {"state": "accepted", "merge_request": {"error": "not_found"}}
    with ops.hub.pool.connection() as connection:
        found = store.effective(connection, session)
    assert found is not None
    assert found.name == TASK_ORCHESTRATOR


def test_a_session_task_keeps_every_right(ops: Ops) -> None:
    _task, session = ops.session()
    for op_type in ("github.commit", "github.push", "test.run"):
        assert ops.decide(session, op_type)[1] == {"state": "accepted"}, op_type
    plain = _child(ops, session)
    assert "child_profile" not in plain  # an ordinary session's answer is as before
    assert _requested(ops, plain["child_session_id"]) is None  # no executor model outside an orchestrator task


def test_its_children_execute_the_work_with_the_rights_of_the_task(ops: Ops) -> None:
    task, session = _orchestrating(ops)
    child = _child(ops, session)
    assert child["state"] == "accepted"
    assert child["child_profile"] is None  # every right: the runner never falls back to the parent's profile
    worker = child["child_session_id"]
    for op_type in ("github.commit", "github.push", "test.run", "workvm.request"):
        assert ops.decide(worker, op_type)[1] == {"state": "accepted"}, op_type
    # a child profile is checked against the ceiling without the computed profile
    developer = _child(ops, session, "development")
    assert developer["child_profile"] == BUILTIN["development"].as_json()
    assert ops.decide(developer["child_session_id"], "github.push")[1] == {"state": "accepted"}
    # a person's narrower task profile still binds everybody, and the main session keeps the name
    ops.desk.execute("UPDATE hub.task SET agent_profile = %s WHERE id = %s", Jsonb(BUILTIN["review"].as_json()), task)
    assert ops.decide(worker, "github.push")[1] == {"state": "denied", "error_code": "rights_denied"}
    assert _child(ops, session, "development") == {"state": "denied", "error_code": "rights_denied"}
    with ops.hub.pool.connection() as connection:
        found = store.effective(connection, session)
        ceiling = store.effective(connection, session, computed=False)
    assert found is not None
    assert ceiling is not None
    assert found.name == TASK_ORCHESTRATOR
    assert found.operations == BUILTIN[TASK_ORCHESTRATOR].operations & BUILTIN["review"].operations
    assert ceiling == BUILTIN["review"]


@pytest.mark.parametrize("name", [TASK_ORCHESTRATOR, "orchestrator"])
def test_nobody_gives_the_platforms_own_profiles_to_a_child(ops: Ops, name: str) -> None:
    _task, session = _orchestrating(ops)
    assert _child(ops, session, name) == {"state": "denied", "error_code": "rights_denied"}


def test_a_replay_names_the_child_profile_and_model_again(ops: Ops) -> None:
    _task, session = _orchestrating(ops)
    body = ops.request(session, SUBAGENT)
    first = ops.register(body).json()
    again = ops.register(body).json()
    assert again == {**first, "replayed": True}
    assert first["child_profile"] is None


def test_a_child_without_a_model_runs_on_the_executor_model(ops: Ops) -> None:
    _task, session = _orchestrating(ops)
    default = _child(ops, session)["child_session_id"]
    assert _requested(ops, default) == EXECUTOR  # DFX's default without a setting of the organization
    ops.desk.execute(
        "INSERT INTO hub.org_task_handling (org_id, orchestrator_model, executor_model, session_model,"
        " default_handling, set_by, set_at) VALUES (%s, 'claude-fable-5-2', 'claude-sonnet-5-5', 'claude-opus-5-5',"
        " 'session', %s, now())",
        ops.desk.org,
        ops.scene.admin.id,
    )
    team = _child(ops, session)["child_session_id"]
    assert _requested(ops, team) == "claude-sonnet-5-5"
    own = _child(ops, session, model="claude-haiku-4-5")["child_session_id"]
    assert _requested(ops, own) == "claude-haiku-4-5"  # a model of the request wins
    state = ops.fleet.client(ops.device).get("/v1/device/state").json()
    entries = {item["session_id"]: item for item in state["sessions"]}
    # the executor model the hub chose is a preference (ADR-1012 section 4); the request's own model is required
    assert entries[team]["model_id_pref"] == "claude-sonnet-5-5"
    assert "model_required" not in entries[team]
    assert (entries[own]["model_id_pref"], entries[own]["model_required"]) == ("claude-haiku-4-5", True)
    assert ops.desk.rows(
        "SELECT id::text, requested_by_role FROM hub.session WHERE id IN (%s, %s, %s) ORDER BY id", team, own, default
    ) == sorted([(team, True), (own, False), (default, True)])


def _by_role(ops: Ops, session: str) -> tuple[Any, Any]:
    """`(requested_model, requested_by_role)` of a session."""
    found = ops.desk.rows("SELECT requested_model, requested_by_role FROM hub.session WHERE id = %s", session)[0]
    return found[0], found[1]


def test_the_executor_model_is_the_default_of_every_subagent_at_any_depth(ops: Ops) -> None:
    """ADR-1012 section 4: a subagent of an executing subagent - depth 2 and below - that names no model prefers the
    executor model too (never the orchestrator model of the main session), registered through `subagent.request`; a
    child of a subagent whose request named its own model inherits that model's binding as before, unless a person chose
    the task's model, which it then runs on (that case: `models/test_role_preference.py`)."""
    task, session = _orchestrating(ops)
    # as a task handled by `orchestrator` is created: the organization's role model, a preference
    ops.desk.execute("UPDATE hub.task SET model_id = %s, model_by_role = true WHERE id = %s", ORCHESTRATOR_MODEL, task)
    child = _child(ops, session)["child_session_id"]
    grandchild = _child(ops, child)["child_session_id"]  # depth 2
    assert ops.desk.rows("SELECT depth FROM hub.session WHERE id = %s", grandchild) == [(2,)]
    assert _by_role(ops, grandchild) == (EXECUTOR, True)
    great = _child(ops, grandchild)["child_session_id"]  # depth 3
    assert _by_role(ops, great) == (EXECUTOR, True)
    # a grandchild that names its model: required, its own
    named = _child(ops, child, model=HAIKU)["child_session_id"]
    assert _by_role(ops, named) == (HAIKU, False)
    ops.desk.execute(
        "UPDATE hub.session SET bound_family = 'claude', bound_model_id = %s WHERE id = %s", HAIKU, named
    )  # its runner carried out an order on that model
    # below a subagent whose request named its model: nothing named, the binding of that model as before - the task's
    # role model does not stand in for it (ADR-791 section 2, `access.CHOSEN_MODEL`)
    below = _child(ops, named)["child_session_id"]
    assert _by_role(ops, below) == (None, False)
    with ops.hub.pool.connection() as connection:
        assert access.model_of(connection, below) == {"model_id": HAIKU, "required": True}
    entries = {
        item["session_id"]: item for item in ops.fleet.client(ops.device).get("/v1/device/state").json()["sessions"]
    }
    assert entries[grandchild]["model_id_pref"] == EXECUTOR
    assert "model_required" not in entries[grandchild]
    # placed on another device than its parent: the device state names the parent's binding for it
    other = ops.scene.other_device
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", other.id, below)
    listed = {item["session_id"]: item for item in ops.fleet.client(other).get("/v1/device/state").json()["sessions"]}
    assert listed[below]["binding"] == {"family": "claude", "model_id": HAIKU}
    assert listed[below]["binding"]["model_id"] != ORCHESTRATOR_MODEL


def _pinned(ops: Ops, task: str, family: str, kind: str) -> None:
    """The task pinned to the first agent program with `family` and `kind` (ADR-1027, `hub.task_combination`)."""
    ops.desk.execute(
        "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
        " VALUES (%s, 'claude-code', %s, %s, now())",
        task,
        family,
        kind,
    )


def test_the_executor_model_only_where_the_tasks_combination_allows_it(ops: Ops) -> None:
    """Decision (c) of 2026-12-13 on ADR-1027: a subagent of an orchestrator task pinned to DFX access gets no executor
    model (a Claude model, which that combination does not run) and runs as without one; one pinned to a Claude family
    gets it as before."""
    settings.bind(ops.hub.config)  # the hub's catalog and switches, as the registration reads them
    try:
        dfx_task, dfx = _orchestrating(ops)
        _pinned(ops, dfx_task, "openrouter", "platform")
        assert _by_role(ops, _child(ops, dfx)["child_session_id"]) == (None, False)
        claude_task, claude = _orchestrating(ops)
        _pinned(ops, claude_task, "claude", "subscription")
        assert _by_role(ops, _child(ops, claude)["child_session_id"]) == (EXECUTOR, True)
    finally:
        settings.unbind()


def test_the_device_state_names_the_computed_profile_of_the_main_session_only(ops: Ops) -> None:
    _task, session = _orchestrating(ops)
    child = _child(ops, session)["child_session_id"]
    ops.desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", ["orchestrator.lookups"], ops.device.id)
    section = ops.fleet.client(ops.device).get("/v1/device/state").json()["agent_profiles"]
    assert section["sessions"][session] == BUILTIN[TASK_ORCHESTRATOR].as_json()
    assert section["sessions"][child] is None
    assert section["workgroups"][ops.desk.wg][TASK_ORCHESTRATOR] == BUILTIN[TASK_ORCHESTRATOR].as_json()


APPLIED = {
    "withheld_tools": ["Edit", "NotebookEdit", "Write"],
    "brief": "orchestrator_session",
    "children_at_hub": True,
}
"""What the hub decides a device applies to the orchestrator session beyond its types (rule E-76, ADR-1012 section
2): runner and guest apply it without knowing the profile's name."""
DEVELOPMENT = {**BUILTIN["development"].as_json(), "children_at_hub": True}
"""`development` as such a device gets it: the hub checks the reviewer it orders (`model.orders_reviews`)."""


def test_the_hub_decides_what_the_orchestrator_session_withholds(ops: Ops) -> None:
    """Second review of #1012 (rule E-76): to a device that announced `profile.tools` the device state and the
    registration's `child_profile` carry the withheld tools, the brief and `children_at_hub` for the orchestrator main
    session only - never for one of its children, also not for a child started with a profile, whose
    `development` carries `children_at_hub` alone (it orders reviews); an older device gets the profile without them,
    which its parser would refuse."""
    _task, session = _orchestrating(ops)
    ops.desk.execute(
        "UPDATE hub.device SET features = %s WHERE id = %s",
        ["orchestrator.lookups", "profile.tools"],
        ops.device.id,
    )
    plain = _child(ops, session)
    assert plain["child_profile"] is None
    developer = _child(ops, session, "development")
    assert developer["child_profile"] == DEVELOPMENT  # nothing withheld from the child
    grandchild = _child(ops, developer["child_session_id"], "read_only")
    assert grandchild["child_profile"] == BUILTIN["read_only"].as_json()
    section = ops.fleet.client(ops.device).get("/v1/device/state").json()["agent_profiles"]
    assert section["sessions"][session] == {**BUILTIN[TASK_ORCHESTRATOR].as_json(), **APPLIED}
    assert section["sessions"][plain["child_session_id"]] is None
    assert section["sessions"][developer["child_session_id"]] == DEVELOPMENT
    assert section["workgroups"][ops.desk.wg][TASK_ORCHESTRATOR] == {**BUILTIN[TASK_ORCHESTRATOR].as_json(), **APPLIED}
    assert section["workgroups"][ops.desk.wg]["development"] == DEVELOPMENT
    # a session task's main session gets nothing beyond its types
    _other, ordinary = ops.session()
    listed = ops.fleet.client(ops.device).get("/v1/device/state").json()["agent_profiles"]["sessions"]
    assert listed[ordinary] is None
    # an older device: the same profiles without the fields
    ops.desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", ["orchestrator.lookups"], ops.device.id)
    older = ops.fleet.client(ops.device).get("/v1/device/state").json()["agent_profiles"]
    assert older["sessions"][session] == BUILTIN[TASK_ORCHESTRATOR].as_json()
    assert older["workgroups"][ops.desk.wg][TASK_ORCHESTRATOR] == BUILTIN[TASK_ORCHESTRATOR].as_json()
    assert older["workgroups"][ops.desk.wg]["development"] == BUILTIN["development"].as_json()


def test_only_the_computed_profile_carries_what_a_device_applies(ops: Ops) -> None:
    """`model.applied` gives the fields to `task_orchestrator` alone - a profile that orders reviews gets
    `children_at_hub`, so the runner leaves its reviewer to the hub -, and `device_json` adds them only for a device
    that announced `profile.tools`."""
    assert model.applied(BUILTIN[TASK_ORCHESTRATOR]).as_json() == APPLIED
    for name, profile in BUILTIN.items():
        if name != TASK_ORCHESTRATOR:
            marked = {"children_at_hub": True} if name == "development" else {}
            assert model.applied(profile).as_json() == marked, name
    with ops.hub.pool.connection() as connection:
        found = store.effective(connection, _orchestrating(ops)[1])
    assert found is not None
    assert device_state.device_json(found, lookups=True, tools=True) == {**found.as_json(), **APPLIED}
    assert device_state.device_json(found, lookups=True, tools=False) == found.as_json()


def test_orchestrating_names_only_the_main_session_of_an_orchestrator_task(ops: Ops) -> None:
    _task, session = _orchestrating(ops)
    child = _child(ops, session)["child_session_id"]
    _other, plain = ops.session()
    with ops.hub.pool.connection() as connection:
        assert store.orchestrating(connection, session)
        assert not store.orchestrating(connection, child)
        assert not store.orchestrating(connection, plain)
        assert not store.orchestrating(connection, new_id())


def test_no_person_assigns_the_profile_to_a_task(ops: Ops) -> None:
    task, _session = _orchestrating(ops)
    response = ops.scene.writer.browser.put(f"/v1/tasks/{task}/agent-profile", json={"profile": TASK_ORCHESTRATOR})
    assert (response.status_code, response.json()) == (
        403,
        {"error": "forbidden", "detail": {"reason": TASK_ORCHESTRATOR}},
    )
    assert ops.desk.rows("SELECT agent_profile FROM hub.task WHERE id = %s", task) == [(None,)]
