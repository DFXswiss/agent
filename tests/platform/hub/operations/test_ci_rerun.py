"""U-HUB-operations: a session runs ended CI checks of a pull request head again (`ci.rerun`; ADR-889, addendum of
2026-12-29) on a real PostgreSQL. The hub stores the start when it accepts the registration, for the task's owner, by
the rules of a member's rerun, and answers it or the reason it was refused."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.cistart import operations as ci_operations
from agent_hub.pulls import leftovers
from agent_runner.operations import ci_rerun
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.events.support import Json
from tests.platform.hub.operations.support import NOT_CONTRACT, Ops
from tests.platform.hub.operations.test_task_todos import HEAD, NUMBER, REPO, _ours, _repo
from tests.platform.hub.orgs.support import new_id

OTHER_HEAD = "b" * 40
ASKED = {"repo": REPO, "number": NUMBER, "head_sha": HEAD, "checks": ["flow", "coverage"]}
STARTS = "SELECT id::text, actor_id::text, wg_id::text, checks, rerun, state FROM hub.ci_start ORDER BY created_at, id"
AUDITS = (
    "SELECT actor_kind, actor_id::text, session_id::text, result, detail->>'event', detail->>'reason' FROM hub.audit"
    " WHERE action = 'pr.ci_start' AND task_id = %s ORDER BY seq"
)


@pytest.fixture
def asking(ops: Ops) -> tuple[str, str]:
    """A session whose task is linked to the open pull request `NUMBER` at `HEAD`: the task and the session."""
    task, session = ops.session()
    repo = _ours(ops, _repo(ops), task)
    ended(ops, repo, "agent/flow", "failure")
    ended(ops, repo, "agent/coverage", "error")
    return task, session


def ended(ops: Ops, repo: str, context: str, result: str | None, *, head: str = HEAD, kind: str = "status") -> None:
    """What the hub keeps of a check's context on a head: its final `result`, or None while it is pending."""
    ops.desk.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
        " github_id, heavy, read_at) VALUES (%s, %s, %s, %s, %s, '', %s, %s, %s, 1, false, %s)",
        new_id(),
        ops.desk.org,
        repo,
        head,
        kind,
        context,
        "pending" if result is None else "completed",
        result,
        ops.hub.clock(),
    )


def _rerun(ops: Ops, session: str, **changed: Any) -> tuple[Json, Json]:
    body = ops.request(session, ci_operations.TYPE) | {ci_operations.FIELD: ASKED | changed}
    response = ops.register(body)
    assert response.status_code == 200, response.text
    return body, dict(response.json())


def _refused(ops: Ops, session: str, **changed: Any) -> Json:
    _body, answer = _rerun(ops, session, **changed)
    assert answer["state"] == "accepted", answer
    return dict(answer[ci_operations.ANSWER])


def test_a_session_runs_ended_checks_again_for_the_owner_of_its_task(ops: Ops, asking: tuple[str, str]) -> None:
    """No Review 1 is asked for; the start is the operation's, and a repetition answers it and stores no second one."""
    task, session = asking
    body, answer = _rerun(ops, session)
    start = answer[ci_operations.ANSWER]
    assert start == {
        "id": body["operation_id"],
        "repo": REPO,
        "number": NUMBER,
        "head_sha": HEAD,
        "checks": ["coverage", "flow"],
        "state": "open",
        "created_at": start["created_at"],
    }
    owner, wg = ops.desk.rows("SELECT owner_id::text, wg_id::text FROM hub.task WHERE id = %s", task)[0]
    stored = [(body["operation_id"], owner, wg, ["coverage", "flow"], True, "open")]
    assert [tuple(row) for row in ops.desk.rows(STARTS)] == stored
    assert [tuple(row) for row in ops.desk.rows(AUDITS, task)] == [("user", owner, session, "ok", "requested", None)]
    again = ops.register(body).json()
    assert again[ci_operations.ANSWER] == start
    assert [tuple(row) for row in ops.desk.rows(STARTS)] == stored


def test_the_device_reads_a_session_s_rerun_apart_from_a_member_s(ops: Ops, asking: tuple[str, str]) -> None:
    """A controller from before the rule that a rerun starts no heavy check for the first time reads only `reruns`."""
    _task, session = asking
    start = _refused(ops, session, checks=["flow"])
    member = new_id()
    ops.desk.execute(
        "INSERT INTO hub.ci_start"
        " (id, org_id, wg_id, repo, number, head_sha, checks, actor_id, state, created_at, rerun)"
        " SELECT %s, org_id, wg_id, repo, number, head_sha, '{coverage}', actor_id, state, created_at, true"
        " FROM hub.ci_start WHERE id = %s",
        member,
        start["id"],
    )
    found = ops.fleet.client(ops.device).get("/v1/device/ci-starts").json()
    assert [(item["id"], item["checks"]) for item in found["session_reruns"]] == [(start["id"], ["flow"])]
    assert [(item["id"], item["checks"]) for item in found["reruns"]] == [(member, ["coverage"])]
    assert (found["starts"], found["automatic"], found["cut"]) == ([], [], False)


def test_a_refused_rerun_names_its_reason_and_stores_nothing(ops: Ops, asking: tuple[str, str]) -> None:
    task, session = asking
    assert _refused(ops, session, number=999) == {"error": "not_found"}
    assert _refused(ops, session, head_sha=OTHER_HEAD) == {"error": "params_invalid", "reason": "not_the_head"}
    ops.desk.execute("UPDATE hub.core_pull SET state = 'closed' WHERE number = %s", NUMBER)
    body, answer = _rerun(ops, session)
    assert answer[ci_operations.ANSWER] == {"error": "params_invalid", "reason": "not_open"}
    ops.desk.execute("UPDATE hub.core_pull SET state = 'open' WHERE number = %s", NUMBER)
    # a repetition orders nothing, also once the reason is gone
    first = {"error": "params_invalid", "reason": "first_refused"}
    assert ops.register(body).json()[ci_operations.ANSWER] == first
    assert ops.desk.rows(STARTS) == []
    refusals = [(row[3], row[4], row[5]) for row in ops.desk.rows(AUDITS, task)]
    assert refusals == [("denied", "refused", "not_the_head"), ("denied", "refused", "not_open")]


def test_an_open_rerun_of_a_named_check_makes_another_one_a_duplicate(ops: Ops, asking: tuple[str, str]) -> None:
    _task, session = asking
    assert _refused(ops, session, checks=["flow"])["state"] == "open"
    assert _refused(ops, session) == {"error": "params_invalid", "reason": "duplicate"}
    assert _refused(ops, session, checks=["coverage"])["state"] == "open"


def test_a_session_starts_no_check_that_has_not_ended_on_the_head(ops: Ops) -> None:
    """A session never starts a heavy suite itself: without the end of every named check it is refused."""
    task, session = ops.session()
    repo = _ours(ops, _repo(ops), task)
    ended(ops, repo, "agent/flow", "success")
    ended(ops, repo, "agent/lint", "failure", kind="check_run")
    ended(ops, repo, "agent/running", None)
    ended(ops, repo, "agent/older", "failure", head=OTHER_HEAD)
    ended(ops, repo, "foreign", "failure")
    ended(ops, repo, "agent/suite", "failure", kind="check_suite")
    refused = {"error": "params_invalid", "reason": "not_ended"}
    for name in ("never-ran", "running", "older", "foreign", "suite"):
        assert _refused(ops, session, checks=[name]) == refused, name
        assert _refused(ops, session, checks=["flow", name]) == refused, name
    assert ops.desk.rows(STARTS) == []
    assert {(row[3], row[4], row[5]) for row in ops.desk.rows(AUDITS, task)} == {("denied", "refused", "not_ended")}
    assert _refused(ops, session, checks=["flow", "lint"])["state"] == "open"


def test_what_a_heavy_check_left_is_no_end_a_session_may_run_again(ops: Ops, asking: tuple[str, str]) -> None:
    """ADR-4552: the head carries an old end of `agent/coverage`, but its facts name that check heavy."""
    _task, session = asking
    ops.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT p.repo_id, p.number, p.org_id, p.head_sha, p.base,"
        " jsonb_build_object(%s::text, ARRAY['agent/coverage']), true, now(), now() FROM hub.core_pull p"
        " WHERE p.number = %s",
        leftovers.KEY,
        NUMBER,
    )
    assert _refused(ops, session) == {"error": "params_invalid", "reason": "not_ended"}
    assert ops.desk.rows(STARTS) == []
    assert _refused(ops, session, checks=["flow"])["state"] == "open"


def test_a_pull_request_no_task_of_the_workgroup_leads_is_not_found(ops: Ops) -> None:
    _task, session = ops.session()
    _repo(ops)
    assert _refused(ops, session) == {"error": "not_found"}


def test_an_owner_without_write_rights_runs_nothing(ops: Ops, asking: tuple[str, str]) -> None:
    """The permission "Re-run jobs" needs: the session has no more rights than the person it works for."""
    task, session = asking
    row = ops.desk.rows("SELECT owner_id, wg_id FROM hub.task WHERE id = %s", task)[0]
    ops.desk.execute("UPDATE hub.wg_access SET access = 'read' WHERE user_id = %s AND wg_id = %s", *row)
    _body, answer = _rerun(ops, session)
    assert answer in (
        {"state": "accepted", ci_operations.ANSWER: {"error": "rights_denied"}},
        {"state": "denied", "error_code": "rights_denied"},
    )
    assert ops.desk.rows(STARTS) == []


def test_the_field_belongs_to_its_type(ops: Ops, asking: tuple[str, str]) -> None:
    _task, session = asking
    assert ops.decide(session, ci_operations.TYPE)[1] == {"state": "rejected", "error_code": "params_invalid"}
    foreign = ops.register(
        ops.request(session, "task.set_title") | {ci_operations.FIELD: ASKED}, extensions=NOT_CONTRACT
    )
    assert foreign.status_code == 400
    body = ops.request(session, ci_operations.TYPE) | {ci_operations.FIELD: ASKED | {"checks": []}}
    empty = ops.register(body, extensions=NOT_CONTRACT)
    assert empty.status_code == 400
    body = ops.request(session, ci_operations.TYPE) | {ci_operations.FIELD: ASKED | {"checks": ["flow", "flow"]}}
    twice = ops.register(body, extensions=NOT_CONTRACT)
    assert twice.status_code == 400


@switched_off
def test_the_type_is_unknown_where_no_controller_reads_a_start(ops: Ops) -> None:
    _task, session = ops.session()
    assert _rerun(ops, session)[1] == {"state": "rejected", "error_code": "unknown_type"}


def test_hub_and_runner_name_the_same_type_fields_and_reasons() -> None:
    assert (ci_operations.TYPE, ci_operations.FIELD, ci_operations.ANSWER) == (
        ci_rerun.TYPE,
        ci_rerun.FIELD,
        ci_rerun.ANSWER,
    )
    assert set(ci_operations.CiRerun.model_fields) == set(ci_rerun.NAMES)
    assert set(ci_rerun.MESSAGES) == {"not_open", "not_the_head", "duplicate", "not_ended", "first_refused"}
    assert UUID(new_id()).version == 7  # the start takes the operation's ID, a UUIDv7 like its own would be
