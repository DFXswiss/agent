"""U-HUB-profiles: check H2b of the registration (ADR-094 sections 1 and 3) - no profile keeps every right (A1, E-11),
a profile limits the types of a session, a child is started with a profile within its parent's and never more, a
child without one has its parent's rights, a restriction on the task reaches children started before it, and the
section `agent_profiles` of the device state."""

from __future__ import annotations

from typing import Any

from psycopg.types.json import Jsonb

from agent_hub.device.features import ORCHESTRATOR_LOOKUPS
from agent_hub.milestones.operations import TYPES as MILESTONE_TYPES
from agent_hub.operations.types import OPERATION_TYPES
from agent_hub.profiles.model import (
    BUILTIN,
    ORCHESTRATOR,
    ORCHESTRATOR_NOTES,
    ORCHESTRATOR_ONLY,
    ORCHESTRATOR_OPERATIONS,
)
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id

SUBAGENT = "subagent.request"


def _task_profile(ops: Ops, task: str, name: str | None) -> None:
    snapshot = None if name is None else Jsonb(BUILTIN[name].as_json())
    ops.desk.execute("UPDATE hub.task SET agent_profile = %s WHERE id = %s", snapshot, task)


def _child(ops: Ops, session: str, profile: str | None = None, **options: Any) -> dict[str, Any]:
    body = ops.request(session, SUBAGENT, **options)
    if profile is not None:
        body["child_profile"] = profile
    response = ops.register(body)
    assert response.status_code == 200, response.text
    answer = dict(response.json())
    if "child_session_id" in answer:
        ops.scene.sessions[answer["child_session_id"]] = ops.scene.sessions[session]
    return answer


def test_without_a_profile_every_type_is_accepted(ops: Ops) -> None:
    _task, session = ops.session()
    # person.request needs its request (tests/platform/hub/operations/test_person_request.py, ADR-351), a milestone
    # type its clear field and answers its work (tests/platform/hub/operations/test_milestones.py, ADR-1049), and
    # github.workflow_dispatch its `dispatch_pull`, without which the hub refuses it `params_invalid`
    # (tests/platform/hub/operations/test_dispatch.py, ADR-1259 section 3); task.capture needs its entry
    # (tests/platform/hub/operations/test_task_capture.py, ADR-2778)
    asking = {SUBAGENT, "human.question", "human.approval", "person.request", "github.workflow_dispatch"}
    asking.add("task.capture")
    # a note type needs its pull request (tests/platform/hub/operations/test_pull_notes.py, ADR-2925)
    asking.update({"pull.note", "pull.note_list"})
    asking.add("ci.rerun")  # needs its checks (tests/platform/hub/operations/test_ci_rerun.py, ADR-889)
    # denied to every session but a hosted orchestrator's, whatever its profile (ADR-4767)
    asking |= ORCHESTRATOR_ONLY
    for op_type in sorted(ORCHESTRATOR_ONLY):
        assert ops.decide(session, op_type)[1] == {"state": "denied", "error_code": "rights_denied"}
    # a session's merge is the hub's merge request and answers it (ADR-1905, tests/platform/hub/merging/
    # test_session_merge.py); the scene's hub keeps no pull request, so the request is refused `not_found`
    merge = {"github.merge"}
    # a to-do type needs its clear field (tests/platform/hub/operations/test_task_todos.py)
    todos = {op_type for op_type in OPERATION_TYPES if op_type.startswith("task.todo_")}
    for op_type in sorted(OPERATION_TYPES - asking - MILESTONE_TYPES - merge - todos):
        _operation, answer = ops.decide(session, op_type)
        assert answer == {"state": "accepted"}, op_type
    assert ops.decide(session, "github.merge")[1] == {"state": "accepted", "merge_request": {"error": "not_found"}}
    for op_type in sorted(MILESTONE_TYPES):
        body = ops.request(session, op_type)
        if op_type in ("milestone.list", "milestone.show"):
            body["milestone_query"] = {"milestone_id": new_id()} if op_type == "milestone.show" else {}
        else:
            body["milestone_link"] = {"milestone_id": new_id()}
            if op_type == "milestone.link_pr":
                body["milestone_link"].update({"epoch": 1, "tag": "A" * 43})
        response = ops.register(body)
        assert response.json()["state"] == "accepted", op_type
    child = _child(ops, session)
    assert child["state"] == "accepted"
    assert "child_profile" not in child
    _operation, answer = ops.decide(child["child_session_id"], "github.push")
    assert answer == {"state": "accepted"}


def test_a_task_profile_limits_its_sessions(ops: Ops) -> None:
    task, session = ops.session()
    _task_profile(ops, task, "read_only")
    operation, answer = ops.decide(session, "github.comment")
    assert answer == {"state": "denied", "error_code": "rights_denied"}
    assert ops.audit(operation)[0][:2] == ("operation.denied", "denied")
    assert ops.decide(session, "github.get_pull_request")[1] == {"state": "accepted"}
    # a local rejection stays the runner's
    assert ops.decide(session, "github.comment", local_check="rejected", error_code="params_invalid")[1] == {
        "state": "rejected",
        "error_code": "params_invalid",
    }


def test_deleting_a_branch_has_the_rights_of_a_push_and_its_audit_rows(ops: Ops) -> None:
    """`github.delete_branch` is a write on the repository like `github.push`: a session whose profile lacks the class
    `write` is denied both alike (`rights_denied`, audited), one with it gets both accepted, and the deletion's
    transitions are audited with its type."""
    task, session = ops.session()
    _task_profile(ops, task, "read_only")
    for op_type in ("github.push", "github.delete_branch"):
        operation, answer = ops.decide(session, op_type)
        assert answer == {"state": "denied", "error_code": "rights_denied"}, op_type
        action, result, _kind, _actor, detail = ops.audit(operation)[0]
        assert (action, result, detail["type"]) == ("operation.denied", "denied", op_type)
    _task_profile(ops, task, "development")
    for op_type in ("github.push", "github.delete_branch"):
        operation, answer = ops.decide(session, op_type)
        assert answer == {"state": "accepted"}, op_type
        assert ops.operation(operation)[:2] == ("accepted", None)
        action, result, _kind, _actor, detail = ops.audit(operation)[0]
        assert (action, result, detail["type"]) == ("operation.accepted", "ok", op_type)
    ops.finish(operation)
    rows = [(row[0], row[4]["type"]) for row in ops.audit(operation) if row[0].startswith("operation.")]
    assert rows == [
        ("operation.accepted", "github.delete_branch"),
        ("operation.executing", "github.delete_branch"),
        ("operation.succeeded", "github.delete_branch"),
    ]


def test_a_child_inherits_and_never_exceeds_its_parent(ops: Ops) -> None:
    task, session = ops.session()
    _task_profile(ops, task, "development")
    narrower = _child(ops, session, "read_only")
    child = narrower["child_session_id"]
    assert narrower["child_profile"] == BUILTIN["read_only"].as_json()
    assert ops.desk.rows("SELECT agent_profile FROM hub.session WHERE id = %s", child) == [
        (BUILTIN["read_only"].as_json(),)
    ]
    assert ops.decide(child, "github.commit")[1] == {"state": "denied", "error_code": "rights_denied"}
    # a grandchild cannot regain what its parent lost, with or without a profile of its own
    assert _child(ops, child, "development") == {"state": "denied", "error_code": "rights_denied"}
    inheriting = _child(ops, child)
    assert inheriting["state"] == "accepted"
    assert "child_profile" not in inheriting
    grandchild = inheriting["child_session_id"]
    assert ops.desk.rows("SELECT agent_profile FROM hub.session WHERE id = %s", grandchild) == [(None,)]
    assert ops.decide(grandchild, "github.push")[1] == {"state": "denied", "error_code": "rights_denied"}
    assert ops.decide(grandchild, "github.get_issue")[1] == {"state": "accepted"}
    assert _child(ops, session, "unknown") == {"state": "denied", "error_code": "rights_denied"}


def test_narrowing_the_task_reaches_a_child_started_before(ops: Ops) -> None:
    task, session = ops.session()
    child = _child(ops, session)["child_session_id"]
    assert ops.decide(child, "github.push")[1] == {"state": "accepted"}
    _task_profile(ops, task, "read_only")
    assert ops.decide(child, "github.push")[1] == {"state": "denied", "error_code": "rights_denied"}
    assert ops.decide(session, SUBAGENT)[1]["state"] == "accepted"


def test_the_orchestrator_registers_only_its_lookups_and_the_writes_of_its_mission(ops: Ops) -> None:
    """ADR-912 sections 1 and 2 and ADR-2807 at H2b: a session of a task with the built-in `orchestrator` gets every
    lookup and every coordinating GitHub write accepted and every other type denied (`rights_denied`, audited) -
    commits, merges, verdicts, workflow starts, work VMs, tests, mail, `dfx.debug`, subagents, questions and the task's
    own writes alike. The notes (ADR-2925) pass the profile: the scene's hub keeps no pull request, so they end
    `not_found` instead of denied."""
    task, session = ops.session()
    _task_profile(ops, task, ORCHESTRATOR)
    # the release of a rules pull request needs the session itself to be a hosted orchestrator's, not only its profile
    # (ADR-4767, tests/platform/hub/operations/test_release_rules.py)
    for op_type in sorted(ORCHESTRATOR_OPERATIONS - ORCHESTRATOR_NOTES - ORCHESTRATOR_ONLY):
        assert ops.decide(session, op_type)[1] == {"state": "accepted"}, op_type
    for op_type in sorted(ORCHESTRATOR_NOTES):
        place = {"repo": "example-org/example-repo", "number": 42}
        fields = place | {"class": "merge_blocker"} if op_type == "pull.note" else place
        answer = ops.register(ops.request(session, op_type) | {"pull_note": fields}).json()
        assert answer == {"state": "rejected", "error_code": "not_found"}, op_type
    for op_type in sorted(OPERATION_TYPES - ORCHESTRATOR_OPERATIONS):
        operation, answer = ops.decide(session, op_type)
        assert answer == {"state": "denied", "error_code": "rights_denied"}, op_type
        assert ops.audit(operation)[0][:2] == ("operation.denied", "denied"), op_type


def test_the_builtin_orchestrator_is_never_a_child_profile(ops: Ops) -> None:
    """ADR-320 section 3: only the creation of a hosted orchestrator gives the built-in `orchestrator`, to its task; a
    session with every right cannot give it to a child."""
    _task, session = ops.session()
    assert _child(ops, session, "orchestrator") == {"state": "denied", "error_code": "rights_denied"}
    assert _child(ops, session, "read_only")["state"] == "accepted"


def test_a_replay_answers_the_child_profile_again(ops: Ops) -> None:
    _task, session = ops.session()
    body = ops.request(session, SUBAGENT)
    body["child_profile"] = "merge"
    first = ops.register(body).json()
    again = ops.register(body).json()
    assert again == {**first, "replayed": True}
    assert first["child_profile"] == BUILTIN["merge"].as_json()


def test_the_device_state_names_the_effective_profiles(ops: Ops) -> None:
    task, session = ops.session()
    other_task, other = ops.session()
    _task_profile(ops, task, "review")
    child = _child(ops, session, "read_only")["child_session_id"]
    state = ops.fleet.client(ops.device).get("/v1/device/state").json()
    section = state["agent_profiles"]
    assert section["api"] == 1
    read_only = BUILTIN["read_only"].operations & BUILTIN["review"].operations
    assert section["sessions"][session] == BUILTIN["review"].as_json()
    assert section["sessions"][child] == {"name": "read_only", "operations": sorted(read_only), "reads": "all"}
    assert section["sessions"][other] is None
    assert sorted(section["workgroups"][ops.desk.wg]) == sorted(BUILTIN)
    assert other_task != task


def test_the_orchestrator_lookups_reach_only_a_device_that_announced_them(ops: Ops) -> None:
    """ADR-912 section 4 (`orchestrator.lookups`): a device that has not announced the feature gets the built-in
    `orchestrator` without its lookups - the profile by which its older runner still finds the hosted orchestrator -
    in the sessions and in the workgroup's names, and a profile with `browser.open` but without `browser.input` without
    the browser; a device that announced it gets every profile as it is."""
    task, session = ops.session()
    _task_profile(ops, task, ORCHESTRATOR)
    client = ops.fleet.client(ops.device)

    def announce(*features: str) -> None:
        for device in (ops.scene.device, ops.scene.other_device):
            ops.desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", list(features), device.id)

    # a profile saved with the browser but without the right: an older runner could not keep it from acting in a page
    ops.desk.execute(
        "INSERT INTO hub.agent_profile (scope, scope_id, org_id, name, operations, reads, updated_by, updated_at)"
        " VALUES ('wg', %s, %s, 'looking', %s, 'all', %s, now())",
        ops.desk.wg,
        ops.desk.org,
        ["browser.close", "browser.open", "github.get_issue"],
        ops.scene.writer.id,
    )
    announce("agent.profiles")
    older = client.get("/v1/device/state").json()["agent_profiles"]
    bare = {"name": ORCHESTRATOR, "operations": [], "reads": "all"}
    assert older["sessions"][session] == bare
    assert older["workgroups"][ops.desk.wg][ORCHESTRATOR] == bare
    assert older["workgroups"][ops.desk.wg]["review"] == BUILTIN["review"].as_json()  # it has both: unchanged
    looking = {"name": "looking", "operations": ["browser.close", "github.get_issue"], "reads": "all"}
    assert older["workgroups"][ops.desk.wg]["looking"] == looking  # no browser on such a device (fail closed)
    announce("agent.profiles", ORCHESTRATOR_LOOKUPS)
    newer = client.get("/v1/device/state").json()["agent_profiles"]
    assert newer["sessions"][session] == BUILTIN[ORCHESTRATOR].as_json()
    assert newer["workgroups"][ops.desk.wg][ORCHESTRATOR] == BUILTIN[ORCHESTRATOR].as_json()
    assert newer["workgroups"][ops.desk.wg]["review"] == BUILTIN["review"].as_json()
    assert newer["workgroups"][ops.desk.wg]["looking"]["operations"] == [
        "browser.close",
        "browser.open",
        "github.get_issue",
    ]


def test_the_child_profile_of_the_answer_is_the_one_the_device_gets(ops: Ops) -> None:
    """ADR-912 section 4: a runner stores `child_profile` of the registration's answer and starts the child with it, so
    the answer applies `for_device` like the device state - without `browser.open` for a profile lacking `browser.input`
    on a device that has not announced `orchestrator.lookups`, unchanged on one that has."""
    _task, session = ops.session()
    ops.desk.execute(
        "INSERT INTO hub.agent_profile (scope, scope_id, org_id, name, operations, reads, updated_by, updated_at)"
        " VALUES ('wg', %s, %s, 'looking', %s, 'all', %s, now())",
        ops.desk.wg,
        ops.desk.org,
        ["browser.close", "browser.open", "github.get_issue"],
        ops.scene.writer.id,
    )

    def announce(*features: str) -> None:
        for device in (ops.scene.device, ops.scene.other_device):
            ops.desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", list(features), device.id)

    announce("agent.profiles")
    older = _child(ops, session, "looking")
    assert older["child_profile"] == {
        "name": "looking",
        "operations": ["browser.close", "github.get_issue"],
        "reads": "all",
    }
    announce("agent.profiles", ORCHESTRATOR_LOOKUPS)
    newer = _child(ops, session, "looking")
    assert newer["child_profile"] == {
        "name": "looking",
        "operations": ["browser.close", "browser.open", "github.get_issue"],
        "reads": "all",
    }


def test_a_child_of_an_analysis_task_stays_marked_as_one(ops: Ops) -> None:
    """ADR-097 section 2: a child started with a narrower profile of its own keeps the name `analysis`, so the
    guest's checks keyed on the name (no web search) hold along the chain; a child of an ordinary task keeps its
    profile's name."""
    task, session = ops.session()
    snapshot = {**BUILTIN["analysis"].as_json(), "reads": "workgroup"}
    ops.desk.execute(
        "UPDATE hub.task SET analysis = %s, agent_profile = %s WHERE id = %s",
        Jsonb({"scope": "wg", "since": "2026-11-14T12:00:00.123Z", "until": "2026-11-21T12:00:00.123Z"}),
        Jsonb(snapshot),
        task,
    )
    ops.desk.execute(
        "INSERT INTO hub.agent_profile (scope, scope_id, org_id, name, operations, reads, updated_by, updated_at)"
        " VALUES ('wg', %s, %s, 'triage', %s, 'task', %s, now())",
        ops.desk.wg,
        ops.desk.org,
        ["github.get_issue", "subagent.request"],
        ops.scene.writer.id,
    )
    narrower = _child(ops, session, "triage")
    marked = {"name": "analysis", "operations": ["github.get_issue", "subagent.request"], "reads": "task"}
    assert narrower["child_profile"] == marked
    child = narrower["child_session_id"]
    assert ops.desk.rows("SELECT agent_profile FROM hub.session WHERE id = %s", child) == [(marked,)]
    inheriting = _child(ops, child)
    assert ops.desk.rows("SELECT agent_profile FROM hub.session WHERE id = %s", inheriting["child_session_id"]) == [
        (None,)
    ]
    assert _child(ops, session, "development") == {"state": "denied", "error_code": "rights_denied"}
