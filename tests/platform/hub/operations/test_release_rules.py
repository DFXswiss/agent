"""U-HUB-operations: the hosted orchestrator of a person passes on their release of a pull request that changes rules
documents (`github.release_rules`; ADR-4767) on a real PostgreSQL. The hub judges the right of the person whose
orchestrator it is, stores the release or answers the reason it refused it; every other session is denied."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from agent_hub.personacts import rights, rulesops
from agent_runner.operations import rules_release
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.events.support import Json
from tests.platform.hub.merging.support import HEAD, pull, repo_id, set_pull
from tests.platform.hub.merging.test_executor_workflows import kept
from tests.platform.hub.operations.support import NOT_CONTRACT, Ops
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.personacts.support import ACCOUNT, Acts, reached, right
from tests.platform.hub.tasks.support import audit_rows

NAME, NUMBER = "dfxswiss/agent", 61
ASKED = {"repo": "DFXswiss/agent", "number": NUMBER, "head_sha": HEAD}
ROWS = "SELECT number, head_sha, person_id::text, account_id, agent_id, session_id::text FROM hub.rules_release"


@pytest.fixture
def acts(ops: Ops) -> Acts:
    """The writer with a confirmed account, an admin of `NAME`, whose open pull request changes rules documents only."""
    checkpoints = Checkpoints(ops.outbox)
    found = Acts(checkpoints)
    right(checkpoints, "admin", name=NAME)
    pull(checkpoints, NUMBER)
    kept(checkpoints, NUMBER, {"rules_files": "only"})
    return found


def orchestrator(ops: Ops) -> str:
    """The main session of the writer's hosted orchestrator."""
    task, session = ops.session()
    ops.desk.execute(
        "INSERT INTO hub.hosted_orchestrator_task (task_id, user_id, created_at, number) VALUES (%s, %s, %s, 1)",
        task,
        ops.desk.scene.writer.id,
        ops.hub.clock(),
    )
    return session


def _release(ops: Ops, session: str, **changed: Any) -> tuple[Json, Json]:
    body = ops.request(session, rulesops.TYPE) | {rulesops.FIELD: ASKED | changed}
    response = ops.register(body)
    assert response.status_code == 200, response.text
    return body, dict(response.json())


def _answer(ops: Ops, session: str, **changed: Any) -> Json:
    _body, answer = _release(ops, session, **changed)
    assert answer["state"] == "accepted", answer
    return dict(answer[rulesops.ANSWER])


def test_the_hosted_orchestrator_passes_the_release_of_its_person_on(ops: Ops, acts: Acts) -> None:
    session = orchestrator(ops)
    body, answer = _release(ops, session)
    assert answer["state"] == "accepted", answer
    release = answer[rulesops.ANSWER]
    assert (release["number"], release["head_sha"]) == (NUMBER, HEAD)
    stored = [(NUMBER, HEAD, acts.writer.id, ACCOUNT, None, session)]
    assert [tuple(row) for row in ops.desk.rows(ROWS)] == stored
    assert len(audit_rows(ops.desk, "pr.rules_release")) == 1
    # a repeated registration answers the kept release and writes nothing
    assert ops.register(body).json()[rulesops.ANSWER] == release
    assert [tuple(row) for row in ops.desk.rows(ROWS)] == stored
    assert len(audit_rows(ops.desk, "pr.rules_release")) == 1


def test_the_role_in_the_organization_is_enough_without_a_github_account(ops: Ops, acts: Acts) -> None:
    session, checkpoints = orchestrator(ops), acts.checkpoints
    ops.desk.execute("UPDATE hub.github_account SET proof_account = NULL, proof_record = NULL, proof_sig = NULL")
    reached(checkpoints, NAME)
    assert _answer(ops, session) == {"error": "params_invalid", "reason": rights.UNCONFIRMED}
    ops.desk.execute(
        "UPDATE hub.org_member SET role = 'admin' WHERE org_id = %s AND principal_id = %s",
        ops.desk.org,
        acts.writer.id,
    )
    body, answer = _release(ops, session)
    release = answer[rulesops.ANSWER]
    assert (release["number"], release["head_sha"]) == (NUMBER, HEAD)
    assert [tuple(row) for row in ops.desk.rows(ROWS)] == [(NUMBER, HEAD, acts.writer.id, None, None, session)]
    assert ops.register(body).json()[rulesops.ANSWER] == release


def test_no_other_session_releases_anything(ops: Ops, acts: Acts) -> None:
    """An ordinary task session of the same admin wrote the change itself, so it is denied whatever its profile says."""
    _task, session = ops.session()
    assert _release(ops, session)[1] == {"state": "denied", "error_code": "rights_denied"}
    assert ops.desk.rows(ROWS) == []


def test_a_subagent_of_the_orchestrator_releases_nothing(ops: Ops, acts: Acts) -> None:
    """A session of depth above 0 in the orchestrator's own task (`agents.hosted.is_hosted_session`): only the main
    session speaks for the person."""
    session, child = orchestrator(ops), new_id()
    ops.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at) SELECT %s::uuid, task_id, org_id, wg_id, owner_id, device_id, id, 1, 'working', now()"
        " FROM hub.session WHERE id = %s",
        child,
        session,
    )
    ops.scene.sessions[child] = ops.scene.sessions[session]
    assert _release(ops, child)[1] == {"state": "denied", "error_code": "rights_denied"}
    assert ops.desk.rows(ROWS) == []
    assert _release(ops, session)[1]["state"] == "accepted"


def test_a_repetition_answers_the_kept_release_of_a_repository_that_is_overview_only_now(ops: Ops, acts: Acts) -> None:
    """Red on the old state: `first_refused`, although the first registration was accepted. A new registration is
    refused there, and its repetition says so."""
    session = orchestrator(ops)
    body, answer = _release(ops, session)
    ops.desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE full_name = %s", NAME)
    assert ops.register(body).json()[rulesops.ANSWER] == answer[rulesops.ANSWER]
    assert ops.desk.rows("SELECT count(*) FROM hub.rules_release_scope") == [(1,)]
    other, refused = _release(ops, session, head_sha="e" * 40)
    assert refused[rulesops.ANSWER] == {"error": "params_invalid", "reason": "pull_unknown"}
    assert ops.register(other).json()[rulesops.ANSWER] == {"error": "params_invalid", "reason": "first_refused"}


def test_a_refused_release_names_its_reason_and_stores_nothing(
    ops: Ops, acts: Acts, owner: psycopg.Connection[Any]
) -> None:
    session, checkpoints = orchestrator(ops), acts.checkpoints

    def refused(**changed: Any) -> str:
        found = _answer(ops, session, **changed)
        assert found["error"] == "params_invalid"
        return str(found["reason"])

    assert refused(repo="DFXswiss/unknown") == "pull_unknown"
    assert refused(number=NUMBER + 1) == "pull_unknown"
    assert refused(head_sha="e" * 40) == "stale_head"
    for role in ("read", "write", "maintain"):
        right(checkpoints, role, name=NAME)
        assert refused() == rights.MISSING, role
    # the hub's own role may not delete a right, so the database's owner makes it one that was never read
    owner.execute("DELETE FROM hub.github_right WHERE account_id = %s", (ACCOUNT,))
    assert refused() == rights.UNREAD
    right(checkpoints, "admin", name=NAME)
    facts = "UPDATE hub.core_pull_facts SET facts = facts || jsonb_build_object('rules_files', %s::text)"
    for kind, reason in (("mixed", "rules_mixed"), ("none", "rules_unchanged")):
        ops.desk.execute(facts, kind)
        assert refused() == reason
    set_pull(checkpoints, NUMBER, state="closed")
    body, answer = _release(ops, session)
    assert answer[rulesops.ANSWER] == {"error": "params_invalid", "reason": "not_open"}
    # a repetition releases nothing, also once the reason is gone
    set_pull(checkpoints, NUMBER, state="open")
    ops.desk.execute(facts, "only")
    assert ops.register(body).json()[rulesops.ANSWER] == {"error": "params_invalid", "reason": "first_refused"}
    assert ops.desk.rows(ROWS) == []


def test_a_repository_of_several_organizations_of_the_person_is_refused(ops: Ops, acts: Acts) -> None:
    """The release would name none of the two pull requests for certain."""
    session, other = orchestrator(ops), new_id()
    ops.desk.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
        " VALUES (%s, %s, 'user', 'member', 1)",
        other,
        acts.writer.id,
    )
    repo_id(acts.checkpoints, other, NAME)
    assert _answer(ops, session) == {"error": "params_invalid", "reason": "several_orgs"}
    assert ops.desk.rows(ROWS) == []


def test_the_field_belongs_to_its_type(ops: Ops, acts: Acts) -> None:
    session = orchestrator(ops)
    assert ops.decide(session, rulesops.TYPE)[1] == {"state": "rejected", "error_code": "params_invalid"}
    foreign = ops.request(session, "task.set_title") | {rulesops.FIELD: ASKED}
    assert ops.register(foreign, extensions=NOT_CONTRACT).status_code == 400
    for changed in ({"head_sha": "abc"}, {"number": 0}, {"repo": "nonsense"}, {"person": acts.writer.id}):
        body = ops.request(session, rulesops.TYPE) | {rulesops.FIELD: ASKED | changed}
        assert ops.register(body, extensions=NOT_CONTRACT).status_code == 400, changed


def test_hub_and_runner_name_the_same_type_and_fields() -> None:
    assert (rulesops.TYPE, rulesops.FIELD, rulesops.ANSWER) == (
        rules_release.TYPE,
        rules_release.FIELD,
        rules_release.ANSWER,
    )
    assert set(rulesops.RulesRelease.model_fields) == set(rules_release.NAMES)
    assert {"several_orgs", "first_refused", "pull_unknown", "stale_head"} <= set(rules_release.MESSAGES)
