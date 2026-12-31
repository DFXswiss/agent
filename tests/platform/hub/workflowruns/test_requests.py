"""U-HUB-workflowruns (contracts/changes/WORKFLOW-RUNS.md): a user's agent asks the hub to start or re-run a permitted
workflow; the hub checks it on its own facts, stores it once and answers at once. Who may ask, what may run where, one
heavy run at a time per branch - also between concurrent requests on real connections - and what the hub shows of it.

Red on the old state: no route; a suite on develop, staging or main started only on GitHub's page."""

from __future__ import annotations

import json
import threading
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.ghmirror.checks import reason_object
from agent_hub.workflowruns import slots, store, target
from tests.platform.hub.contexts.support import NOT_CONTRACT, error
from tests.platform.hub.merging.support import (
    HEAD,
    hosted_client,
    local_client,
    pull,
    repo_id,
    session_client,
)
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows

from .support import (
    AGENT,
    APP,
    FORK,
    GITHUB,
    LEAD,
    MAKER,
    NAMED,
    REMOVED,
    REMOVED_MAKER,
    SECOND,
    SUITE,
    THIRD,
    Estate,
    Provider,
    refusal,
    sender,
)

# --- who ---


def test_an_admin_starts_a_suite_on_develop(estate: Estate) -> None:
    admin = estate.scene.admin
    status, body = estate.start(admin)
    assert status == 200, body
    assert {key: body[key] for key in ("repo", "action", "workflow", "branch", "number", "head_sha", "state")} == {
        "repo": AGENT,
        "action": "start",
        "workflow": SUITE,
        "branch": "develop",
        "number": None,
        "head_sha": LEAD,
        "state": "queued",
    }
    assert (body["actor_id"], body["run_id"], body["failed_only"], body["run"]) == (admin.id, None, None, None)
    assert body["outside"] is False
    [row] = audit_rows(estate.desk, store.AUDIT)
    assert (row[1], row[2], row[3]) == (
        UUID(admin.id),
        body["id"],
        {"event": "requested", "action": "start", "reason": None},
    )
    assert estate.show(estate.scene.reader, body["id"]) == (200, body)


def test_a_local_agent_and_the_hosted_orchestrator_ask_alike(estate: Estate) -> None:
    """The same user and input give both the same answer, and each row names the acting agent."""
    admin = estate.scene.admin.id
    local, hosted = local_client(estate.checkpoints, admin), hosted_client(estate.checkpoints, admin)
    first, second = estate.start(local, branch="develop"), estate.start(hosted, branch="staging")
    assert (first[0], second[0]) == (200, 200), (first, second)
    volatile = {"id", "created_at", "branch"}
    assert {k: v for k, v in first[1].items() if k not in volatile} == {
        k: v for k, v in second[1].items() if k not in volatile
    }
    assert estate.start(local, "agent-core-dev.yaml") == estate.start(hosted, "agent-core-dev.yaml")
    kept = estate.desk.rows("SELECT agent_id FROM hub.workflow_run_request ORDER BY created_at")
    audited = estate.desk.rows(
        "SELECT agent_id FROM hub.audit WHERE action = %s AND detail->>'event' = 'requested' ORDER BY seq", store.AUDIT
    )
    assert kept == audited
    assert None not in {row[0] for row in kept}
    assert len(set(kept)) == 2


def test_a_session_a_member_without_the_right_and_a_stranger_are_refused(estate: Estate) -> None:
    scene = estate.scene
    session = session_client(estate.checkpoints, scene.admin.id)
    assert estate.start(session) == (403, {"error": "mode_needs_instruction"})
    for member in (scene.writer, scene.reader):
        assert estate.start(member) == (403, {"error": "forbidden", "detail": {"reason": "org_admin"}})
    assert estate.start(scene.stranger)[0] in (403, 404)
    made = estate.start(scene.admin)[1]["id"]
    assert estate.show(scene.stranger, made)[0] in (403, 404)
    assert estate.overview(scene.stranger)[0] in (403, 404)
    assert len(estate.stored()) == 1


def test_a_writer_of_a_task_of_the_pull_request_starts_on_its_branch(estate: Estate) -> None:
    estate.pull(7)
    refused = estate.start(estate.scene.reader, MAKER, "feature", repo=APP)
    assert refused == (403, {"error": "forbidden", "detail": {"reason": "wg_write"}})
    status, body = estate.start(estate.scene.writer, MAKER, "feature", repo=APP)
    assert (status, body["number"], body["head_sha"]) == (200, 7, HEAD), body


def test_an_admin_of_the_organization_needs_no_workgroup_of_the_pull_request(estate: Estate) -> None:
    estate.pull(7, reviewed=False)
    for table in ("core_pull", "gh_pull"):  # the link stays at 7, so no task is linked to 8
        estate.desk.execute(f"UPDATE hub.{table} SET number = 8")
    estate.review(8)
    assert estate.start(estate.scene.writer, MAKER, "feature", repo=APP)[0] == 403
    assert estate.start(estate.scene.admin, MAKER, "feature", repo=APP)[0] == 200


def test_a_repository_or_request_of_another_organization_does_not_exist(estate: Estate) -> None:
    admin = estate.scene.admin
    pull(estate.checkpoints, 44, org=new_id(), name="dfxswiss/other")
    assert estate.start(admin, repo="DFXswiss/other") == (404, {"error": "not_found"})
    assert estate.overview(admin, repo="DFXswiss/other") == (404, {"error": "not_found"})
    made = estate.start(admin)[1]["id"]
    estate.desk.execute("UPDATE hub.workflow_run_request SET org_id = %s", new_id())
    assert estate.show(admin, made) == (404, {"error": "not_found"})
    assert estate.show(admin, new_id()) == (404, {"error": "not_found"})


# --- one request per key ---


def test_the_same_key_answers_the_first_request(estate: Estate) -> None:
    admin, run = estate.scene.admin, estate.run(branch="main")
    first = estate.start(admin, idempotency_key="start-0001")
    assert first[0] == 200
    assert estate.start(admin, idempotency_key="start-0001") == first
    again = estate.rerun(admin, run, idempotency_key="rerun-0001")
    assert again[0] == 200, again
    assert estate.rerun(admin, run, idempotency_key="rerun-0001") == again
    mismatch = refusal("idempotency_mismatch")
    assert estate.start(admin, branch="staging", idempotency_key="start-0001") == mismatch
    assert estate.rerun(admin, run, all=True, idempotency_key="rerun-0001") == mismatch
    assert estate.rerun(admin, run, idempotency_key="start-0001") == mismatch
    assert len(estate.stored()) == 2
    assert [row[2] for row in estate.results()] == ["requested", "requested"]


def at_once(estate: Estate, bodies: list[dict[str, Any]]) -> list[tuple[int, Any]]:
    """Every body sent by the admin at the same moment, each on a client and database connection of its own."""
    clients = [local_client(estate.checkpoints, estate.scene.admin.id) for _ in bodies]
    barrier, answers = threading.Barrier(len(bodies)), []

    def send(client: Any, body: dict[str, Any]) -> None:
        barrier.wait()
        answers.append(error(client.post(estate.requests, json={"repo": AGENT, "action": "start", **body})))

    threads = [threading.Thread(target=send, args=pair) for pair in zip(clients, bodies, strict=True)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return answers


def test_of_concurrent_starts_on_one_branch_exactly_one_is_stored(estate: Estate) -> None:
    files = [SUITE, SECOND, THIRD, NAMED]
    answers = at_once(
        estate,
        [{"workflow": file, "branch": "develop", "idempotency_key": f"race-{file[:-4]}"} for file in files],
    )
    assert sorted(status for status, _body in answers) == [200, 409, 409, 409], answers
    [made] = [body["id"] for status, body in answers if status == 200]
    assert [answer for answer in answers if answer[0] == 409] == [refusal("run_active", request=made)] * 3
    assert estate.stored() == [("queued", None)]


def test_concurrent_repetitions_of_one_key_store_one_request(estate: Estate) -> None:
    answers = at_once(estate, [{"workflow": SUITE, "branch": "develop", "idempotency_key": "same-0001"}] * 4)
    assert {status for status, _body in answers} == {200}, answers
    assert len({body["id"] for _status, body in answers}) == 1
    assert len(estate.stored()) == 1


# --- what may run where ---


@pytest.mark.parametrize(
    ("workflow", "branch"),
    [
        ("platform-release-gate.yml", "main"),  # the hard deny
        ("agent-core-dev.yaml", "develop"),  # deploys, though its name passes the deny
        (SUITE, "feature"),  # starts on develop, staging and main alone
        (REMOVED, "develop"),  # a heavy suite, which no start runs (ADR-4554)
        (REMOVED, "staging"),
        (REMOVED, "feature"),
        ("platform-static.yml", "develop"),  # a light check of a push is re-run, never started
    ],
)
def test_a_pair_off_the_reviewed_list_is_refused(estate: Estate, workflow: str, branch: str) -> None:
    assert estate.start(estate.scene.admin, workflow, branch) == refusal("not_permitted")
    assert estate.results() == [("denied", "org", "refused", "not_permitted")]
    assert estate.stored() == []


def test_the_branch_must_be_kept_or_the_head_of_one_own_open_pull_request(estate: Estate) -> None:
    admin = estate.scene.admin

    def asked(branch: str = "feature") -> tuple[int, Any]:
        return estate.start(admin, MAKER, branch, repo=APP)

    estate.desk.execute("UPDATE hub.core_branch SET head_sha = NULL WHERE name = 'staging'")
    assert estate.start(admin, branch="staging") == refusal("branch_unknown")
    estate.desk.execute("UPDATE hub.core_branch SET unlisted_at = now() WHERE name = 'main'")
    assert estate.start(admin, branch="main") == refusal("branch_unknown")
    assert asked() == refusal("no_open_pull")
    estate.pull(1, branch="fork", head_repository=FORK)
    assert asked("fork") == refusal("fork_head")
    estate.pull(2, branch="unseen", head_repository=None)
    assert asked("unseen") == refusal("head_unknown")
    estate.pull(3)
    estate.pull(4, head_repository=FORK)  # a fork's branch of the same name is not in the way
    assert asked()[0] == 200
    estate.pull(5, branch="twice")
    estate.pull(6, branch="twice")
    assert asked("twice") == refusal("several_pulls")
    estate.desk.execute("UPDATE hub.core_pull SET state = 'closed'")
    assert asked() == refusal("no_open_pull")


ON_A_PULL = [(AGENT, "platform-static.yml"), (APP, MAKER)]
"""A light check and an artefact workflow, each of a repository that has it."""


@pytest.mark.parametrize(("name", "workflow"), ON_A_PULL)
def test_every_workflow_on_a_pull_request_needs_the_clean_review_1_of_the_head(
    estate: Estate, name: str, workflow: str
) -> None:
    """GitHub runs the branch's own workflow file, so nothing runs before a review of exactly this head."""
    writer = estate.scene.writer
    estate.pull(7, name=name, reviewed=False)
    assert estate.start(writer, workflow, "feature", repo=name) == refusal("review1_missing")
    estate.review(7, name=name)
    estate.facts(7, "e" * 40, "no_defect", name=name)  # a review of an older head
    assert estate.start(writer, workflow, "feature", repo=name) == refusal("review1_missing")
    estate.facts(7, HEAD, "defects", name=name)
    assert estate.start(writer, workflow, "feature", repo=name) == refusal("review1_missing")
    estate.facts(7, HEAD, "no_defect", name=name)
    status, body = estate.start(writer, workflow, "feature", repo=name)
    assert (status, body["number"]) == (200, 7), body


@pytest.mark.parametrize(("name", "workflow"), ON_A_PULL)
def test_a_rerun_on_a_pull_request_needs_the_clean_review_1_of_the_head(
    estate: Estate, name: str, workflow: str
) -> None:
    estate.pull(7, name=name, reviewed=False)
    run = estate.run(name=name, file=workflow, branch="feature", head=HEAD, event="push")
    assert estate.rerun(estate.scene.admin, run, repo=name) == refusal("review1_missing")
    estate.review(7, name=name)
    assert estate.rerun(estate.scene.admin, run, repo=name)[0] == 200


PULL_ROW = "UPDATE hub.gh_pull SET {} WHERE number = 7"
OPENED = (
    "INSERT INTO hub.gh_sync_reason (id, kind, object_id, repository_id, cause, detail, seq, opened_at, owner)"
    " VALUES (gen_random_uuid(), '{}', {}, 4712, 'tie', NULL, 1, now(), 'dfxswiss')"
)
DOUBTS: dict[str, tuple[str, str]] = {
    "another head in the mirror": (PULL_ROW.format("head_sha = repeat('e', 40)"), "not_the_head"),
    "ended in the mirror": (PULL_ROW.format("state = 'closed'"), "no_open_pull"),
    "another branch in the mirror": (PULL_ROW.format("head_ref = 'renamed'"), "head_unknown"),
    "an open reason of the pull request": (OPENED.format("pull", 4712007), "head_unknown"),
    "an open reason of the repository": (OPENED.format("repository", 4712), "head_unknown"),
    "a rebuild": ("UPDATE hub.gh_position SET rebuild_requested_at = now() WHERE name = 'projector'", "head_unknown"),
    "an old read": ("UPDATE hub.core_pull SET read_at = read_at - interval '3 minutes'", "head_unknown"),
    "a repository not read": ("UPDATE hub.core_repo SET read_error = 'forbidden'", "head_unknown"),
}
"""What the hub learned of pull request 7 beside its older reviewed row, and the reason nothing runs then."""


@pytest.mark.parametrize("name", DOUBTS)
def test_a_reviewed_head_counts_only_while_both_witnesses_name_it(estate: Estate, name: str) -> None:
    """Red before: the review of the reader's older row started the branch, whatever the mirror already held of it."""
    change, reason = DOUBTS[name]
    estate.pull(7)
    run = estate.run(name=APP, file=MAKER, branch="feature", head=HEAD, event="push")
    estate.desk.execute(change)
    assert estate.start(estate.scene.writer, MAKER, "feature", repo=APP) == refusal(reason)
    assert estate.rerun(estate.scene.writer, run, repo=APP) == refusal(reason)
    assert estate.stored() == []


def test_a_waiting_delivery_of_a_pull_request_holds_its_branches(estate: Estate) -> None:
    """The push may be in it. Other deliveries hold nothing before the projector is late."""
    writer = estate.scene.writer
    estate.pull(7)
    estate.delivery("issue_comment")
    estate.delivery("pull_request", name=AGENT)
    assert estate.start(writer, MAKER, "feature", repo=APP)[0] == 200
    estate.release()
    estate.delivery("pull_request")
    assert estate.start(writer, MAKER, "feature", repo=APP) == refusal("head_unknown")


def test_a_late_projector_holds_every_branch_of_a_pull_request(estate: Estate) -> None:
    estate.pull(7)
    estate.delivery("issue_comment", ago=30)
    assert estate.start(estate.scene.writer, MAKER, "feature", repo=APP) == refusal("head_unknown")


MOVED = "e" * 40


@pytest.mark.parametrize("projected", [False, True])
def test_a_delivered_push_holds_its_branch_until_the_reader_confirms_the_head(estate: Estate, projected: bool) -> None:
    """Red before: both witnesses still named the reviewed head after the push, so the branch started at its new one."""
    writer = estate.scene.writer
    estate.pull(7)
    run = estate.run(name=APP, file=MAKER, branch="feature", head=HEAD, event="push")
    estate.desk.execute("UPDATE hub.core_repo SET reconciled_at = %s", estate.hub.clock())
    estate.push(MOVED, projected=projected)
    assert estate.start(writer, MAKER, "feature", repo=APP) == refusal("head_unknown")
    assert estate.rerun(writer, run, repo=APP) == refusal("head_unknown")
    estate.read(7, by="delivery")  # GitHub may have sent it before the push
    assert estate.start(writer, MAKER, "feature", repo=APP) == refusal("head_unknown")
    estate.read(7)  # GitHub may still show the old head right after the push
    assert estate.start(writer, MAKER, "feature", repo=APP) == refusal("head_unknown")
    assert estate.rerun(writer, run, repo=APP) == refusal("head_unknown")
    assert estate.stored() == []
    estate.settle(7)
    assert estate.start(writer, MAKER, "feature", repo=APP)[0] == 200


GRACE = target.GRACE.total_seconds()


@pytest.mark.parametrize("compared", [False, True])
@pytest.mark.parametrize(("after", "free"), [(0.2, False), (GRACE - 1, False), (GRACE, False), (GRACE + 1, True)])
def test_only_a_read_after_the_grace_confirms_the_head(
    estate: Estate, after: float, free: bool, compared: bool
) -> None:
    """Red before: a read that began 0.2 s after the push and still got the old head from GitHub freed the branch. The
    comparison of the whole repository confirms the head as the read of the pull request does."""
    estate.pull(7)
    estate.push(MOVED, projected=True)
    if compared:
        estate.hub.clock.advance(after)
        estate.desk.execute("UPDATE hub.core_repo SET reconciled_at = %s", estate.hub.clock())
    else:
        estate.read(7, after=after)
    answer = estate.start(estate.scene.writer, MAKER, "feature", repo=APP)
    assert answer[0] == 200 if free else answer == refusal("head_unknown"), answer


def test_only_a_push_of_the_branch_to_another_commit_holds_it(estate: Estate) -> None:
    writer = estate.scene.writer
    estate.pull(7)
    estate.push(HEAD)
    estate.push(MOVED, ref="refs/heads/other")
    estate.push(MOVED, ref="refs/tags/feature")
    estate.push(MOVED, name=AGENT)
    assert estate.start(writer, MAKER, "feature", repo=APP)[0] == 200
    estate.release()

    def held() -> bool:
        found = estate.start(writer, MAKER, "feature", repo=APP) == refusal("head_unknown")
        estate.settle(7)
        return found

    estate.push("0" * 40)  # the branch was deleted
    assert held()
    estate.push(MOVED)
    estate.push(HEAD)  # GitHub may deliver the two out of order
    assert held()
    for body in (b"{}", b"no json"):
        estate.delivery("push", body=body)
        assert held()
    assert not held()


@pytest.mark.parametrize("bound", ["LOOK", "PUSH_BYTES"])
def test_more_pushes_than_are_read_hold_the_branch(estate: Estate, monkeypatch: pytest.MonkeyPatch, bound: str) -> None:
    estate.pull(7)
    estate.push(HEAD)
    monkeypatch.setattr(target, bound, 1)
    assert estate.start(estate.scene.writer, MAKER, "feature", repo=APP) == refusal("head_unknown")


def test_large_pushes_of_other_branches_hold_nothing(estate: Estate, monkeypatch: pytest.MonkeyPatch) -> None:
    """Red before: the bodies of every branch's pushes counted, so a few large merges held each branch. Only a body
    whose head tells another ref in plain is left out."""
    writer = estate.scene.writer
    estate.pull(7)
    for ref in ("refs/heads/other", "refs/heads/feature-2", "refs/heads/feature/2", "refs/tags/feature"):
        estate.push(MOVED, ref=ref)
    with monkeypatch.context() as patch:
        patch.setattr(target, "PUSH_BYTES", 1)
        assert estate.start(writer, MAKER, "feature", repo=APP)[0] == 200
    estate.release()
    escaped = json.dumps({"ref": "refs/heads/feature", "after": MOVED}).replace("/", "\\/")
    for body in (escaped, json.dumps({"after": MOVED, "ref": "refs/heads/feature"})):
        estate.delivery("push", body=body.encode())
        assert estate.start(writer, MAKER, "feature", repo=APP) == refusal("head_unknown")
        estate.settle(7)


def test_forks_never_hide_a_pull_request_of_the_repository_itself(estate: Estate) -> None:
    """Red before: the limit counted the forks' pull requests first, so the second one of the repository was cut."""
    writer = estate.scene.writer
    for number in range(1, target.PULLS_MAX + 1):
        estate.pull(number, head_repository=FORK, reviewed=False)
    assert estate.start(writer, MAKER, "feature", repo=APP) == refusal("fork_head")
    estate.pull(20)
    status, body = estate.start(writer, MAKER, "feature", repo=APP)
    assert (status, body.get("number")) == (200, 20), body
    estate.release()
    estate.pull(21)
    assert estate.start(writer, MAKER, "feature", repo=APP) == refusal("several_pulls")


# --- a re-run ---


def test_a_finished_run_runs_again(estate: Estate) -> None:
    """On develop also a run of an older commit; the request names the commit the run tested."""
    run = estate.run(head="e" * 40)
    status, body = estate.rerun(estate.scene.admin, run)
    assert status == 200, body
    assert (
        body["action"],
        body["workflow"],
        body["branch"],
        body["head_sha"],
        body["run_id"],
        body["failed_only"],
    ) == (
        "rerun",
        SUITE,
        "develop",
        "e" * 40,
        run,
        True,
    )


def test_a_run_that_cannot_run_again_is_refused(estate: Estate) -> None:
    admin = estate.scene.admin
    assert estate.rerun(admin, 5) == refusal("run_unknown")
    assert estate.rerun(admin, estate.run(file=None)) == refusal("run_unknown")
    assert estate.rerun(admin, estate.run(branch=None)) == refusal("run_unknown")
    held = estate.run(conclusion="action_required")
    assert estate.rerun(admin, held) == refusal("run_held")
    assert estate.rerun(admin, held, all=True) == refusal("run_held")
    assert estate.rerun(admin, estate.run(file="platform-release-gate.yml")) == refusal("not_permitted")
    assert estate.rerun(admin, estate.run(file="agent-core-dev.yaml")) == refusal("not_permitted")
    passed = estate.run(conclusion="success", branch="main")
    assert estate.rerun(admin, passed) == refusal("nothing_failed")
    assert estate.rerun(admin, passed, all=True)[0] == 200
    going = estate.run()
    estate.run(ident=going, attempt=2, status="in_progress")
    assert estate.rerun(admin, going) == refusal("run_active", run_id=going)


def test_a_run_of_a_pull_request_runs_again_only_at_the_current_head(estate: Estate) -> None:
    estate.pull(7, name=AGENT)
    old = estate.run(file="platform-static.yml", branch="feature", head="e" * 40)
    assert estate.rerun(estate.scene.writer, old) == refusal("not_the_head")
    new = estate.run(file="platform-static.yml", branch="feature", head=HEAD, event="push")
    assert estate.rerun(estate.scene.writer, new)[0] == 200


def test_a_rerun_never_repeats_inputs_the_hub_does_not_know(estate: Estate) -> None:
    """Red before: a run somebody dispatched with `ref` of an unreviewed branch ran again on develop's slot."""
    admin = estate.scene.admin
    for event in ("workflow_dispatch", None):
        assert estate.rerun(admin, estate.run(file=NAMED, event=event)) == refusal("inputs_unknown")
    pushed = estate.run(file="platform-static.yml", event="push")
    assert estate.rerun(admin, pushed)[0] == 200  # no dispatch, no input
    plain = estate.run(file=SECOND, branch="staging", event="workflow_dispatch")
    assert estate.rerun(admin, plain)[0] == 200  # its dispatch takes none


def test_a_run_the_hub_started_itself_runs_again_with_its_inputs(estate: Estate) -> None:
    admin, provider = estate.scene.admin, Provider(200, data={"workflow_run_id": 77})
    assert estate.start(admin, NAMED)[0] == 200
    assert estate.sweep(sender(estate, provider)) == {"sent": 1}
    assert provider.calls[0][2]["inputs"] == {"ref": "develop"}
    estate.run(ident=77, file=NAMED, event="workflow_dispatch", ago=timedelta(0))
    assert estate.rerun(admin, 77)[0] == 200


# --- one heavy run at a time ---


def test_an_unfinished_run_holds_its_branch_whoever_started_it(estate: Estate) -> None:
    admin = estate.scene.admin
    run = estate.run(file=SECOND, status="in_progress")
    assert estate.start(admin) == refusal("run_active", run_id=run)
    assert estate.start(admin, branch="staging")[0] == 200  # another branch has a slot of its own
    estate.desk.execute("UPDATE hub.gh_workflow_run SET status = 'completed', conclusion = 'success'")
    assert estate.start(admin)[0] == 200


def test_only_what_may_still_run_holds_a_branch(estate: Estate) -> None:
    admin = estate.scene.admin
    estate.run(file="platform-static.yml", status="queued")  # a light check
    estate.run(name=APP, file=MAKER, status="queued")  # another repository
    estate.run(status="queued", ago=slots.ENDED_AFTER + timedelta(minutes=1))  # its end was lost long ago
    ended = estate.run(status="in_progress")
    estate.run(ident=ended, attempt=2)  # its newest attempt has ended
    assert estate.start(admin)[0] == 200
    unnamed = estate.run(branch=None, status="queued")  # kept before the hub kept the branch: it may be any
    assert estate.start(admin, branch="main") == refusal("run_active", run_id=unnamed)


def test_a_run_of_an_unknown_workflow_leaves_its_branch_unknown(estate: Estate) -> None:
    """Red before: a run whose workflow file the hub does not know held no slot, though it may be a heavy one."""
    admin = estate.scene.admin
    run = estate.run(file=None, status="in_progress")
    assert estate.start(admin) == refusal("runs_unknown")
    assert estate.start(admin, branch="staging")[0] == 200
    heavy = estate.run(file=SECOND, status="queued", ago=timedelta(minutes=1))
    assert estate.start(admin) == refusal("run_active", run_id=heavy)  # a known one is named first
    classified = "UPDATE hub.gh_workflow_run SET workflow_file = '.github/workflows/platform-static.yml' WHERE id = %s"
    ended = "UPDATE hub.gh_workflow_run SET status = 'completed', conclusion = 'success' WHERE id = %s"
    estate.desk.execute(ended, heavy)
    assert estate.start(admin) == refusal("runs_unknown")
    estate.desk.execute(classified, run)
    assert estate.start(admin)[0] == 200
    other = estate.run(file=None, branch="main", status="queued")
    assert estate.start(admin, branch="main") == refusal("runs_unknown")
    estate.desk.execute(ended, other)
    assert estate.start(admin, branch="main")[0] == 200


def test_a_forks_run_on_a_branch_of_the_same_name_is_not_the_repositorys(estate: Estate) -> None:
    """The mirror keeps a fork's `develop` with the fork's repository ID: it holds no slot here, is never re-run, is no
    run of develop in the list, and is not taken for the run a start made."""
    admin = estate.scene.admin
    estate.run(head_repository=FORK, status="queued")
    ended = estate.run(head_repository=FORK)
    assert estate.rerun(admin, ended) == refusal("fork_head")
    light = estate.run(file="platform-static.yml", head_repository=FORK)
    assert estate.rerun(admin, light) == refusal("fork_head")
    assert estate.overview(admin, branch="develop")[1]["runs"] == []
    assert {run["branch"] for run in estate.overview(admin)[1]["runs"]} == {f"{FORK}:develop"}
    status, made = estate.start(admin)
    assert status == 200, made
    now = estate.hub.clock()
    estate.desk.execute("UPDATE hub.workflow_run_request SET state = 'sent', claimed_at = %s, ended_at = %s", now, now)
    estate.run(head_repository=FORK, status="in_progress", ago=timedelta(0))
    assert estate.show(admin, made["id"])[1]["run"] is None


def test_a_run_of_an_unknown_repository_is_never_the_repositorys_own(estate: Estate) -> None:
    """A row written before the mirror kept the repository of the branch: it may be a fork's, so it is not re-run and is
    no run of develop in the list; it may be the repository's, so while it goes on it holds the slot."""
    admin = estate.scene.admin
    assert estate.rerun(admin, estate.run(head_repository=None)) == refusal("run_unknown")
    assert estate.overview(admin, branch="develop")[1]["runs"] == []
    assert [run["branch"] for run in estate.overview(admin)[1]["runs"]] == [None]
    going = estate.run(head_repository=None, status="queued")
    assert estate.start(admin) == refusal("run_active", run_id=going)
    assert estate.start(admin, branch="main")[0] == 200


def test_a_run_of_a_removed_heavy_workflow_holds_nothing_and_never_runs_again(estate: Estate) -> None:
    """A run of a heavy suite from before its workflow was removed (ADR-4554) is no run of the list."""
    admin = estate.scene.admin
    estate.run(file=REMOVED, status="in_progress")
    assert estate.start(admin)[0] == 200
    ended = estate.run(file=REMOVED)
    assert estate.rerun(admin, ended) == refusal("not_permitted")
    assert estate.rerun(admin, ended, all=True) == refusal("not_permitted")
    shown = {run["id"]: (run["workflow"], run["kind"]) for run in estate.overview(admin)[1]["runs"]}
    assert shown[ended] == (REMOVED, None)


def test_a_run_of_the_removed_baseline_workflow_stays_readable_and_never_runs_again(estate: Estate) -> None:
    """`APP` made its visual baselines in a workflow once. Its past runs are still shown, whatever branch still has the
    file, and the hub offers no start or re-run of it anywhere."""
    admin = estate.scene.admin
    estate.pull(7)
    for branch in ("feature", "develop", "staging", "main"):
        assert estate.start(admin, REMOVED_MAKER, branch, repo=APP) == refusal("not_permitted")
        head = HEAD if branch == "feature" else LEAD
        run = estate.run(name=APP, file=REMOVED_MAKER, branch=branch, head=head, event="push")
        assert estate.rerun(admin, run, repo=APP) == refusal("not_permitted")
        assert estate.rerun(admin, run, repo=APP, all=True) == refusal("not_permitted")
        status, body = estate.overview(admin, repo=APP, branch=branch)
        assert status == 200, body
        assert [(item["id"], item["workflow"], item["kind"], item["conclusion"]) for item in body["runs"]] == [
            (run, REMOVED_MAKER, None, "failure")
        ]
        assert REMOVED_MAKER not in {item["workflow"] for item in body["workflows"]}
    assert estate.stored() == []
    estate.run(name=APP, file=REMOVED_MAKER, branch="feature", head=HEAD, status="in_progress")
    assert estate.start(admin, MAKER, "feature", repo=APP)[0] == 200  # one that still runs holds no slot


def test_the_same_light_check_twice_on_one_branch_is_refused(estate: Estate) -> None:
    writer = estate.scene.writer
    estate.pull(7, name=AGENT)
    run = estate.run(file="platform-static.yml", branch="feature", head=HEAD, status="queued")
    assert estate.start(writer, "platform-static.yml", "feature") == refusal("run_active", run_id=run)
    status, body = estate.start(writer, "platform-pr-check.yml", "feature")
    assert status == 200, body
    assert estate.start(writer, "platform-pr-check.yml", "feature") == refusal("run_active", request=body["id"])


def test_a_sent_request_holds_its_branch_until_its_run_is_seen_and_ended(estate: Estate) -> None:
    admin = estate.scene.admin
    made = estate.start(admin)[1]["id"]
    estate.desk.execute(
        "UPDATE hub.workflow_run_request SET state = 'sent', claimed_at = %s, ended_at = %s",
        estate.hub.clock(),
        estate.hub.clock(),
    )
    assert estate.start(admin, SECOND) == refusal("run_active", request=made)
    run = estate.run(status="in_progress", ago=timedelta(0))
    assert estate.start(admin, SECOND) == refusal("run_active", run_id=run)
    shown = estate.show(admin, made)[1]
    assert shown["run"] == {"id": run, "attempt": 1, "status": "in_progress", "conclusion": None}
    estate.desk.execute("UPDATE hub.gh_workflow_run SET status = 'completed', conclusion = 'success'")
    assert estate.start(admin, SECOND)[0] == 200


def test_a_start_is_bound_to_the_run_github_named(estate: Estate) -> None:
    """Red before: the first run of the workflow after the claim was taken, so a person's own ended run freed the slot
    of a start whose run the hub had not seen yet."""
    admin = estate.scene.admin
    made = estate.start(admin)[1]["id"]
    assert estate.sweep(sender(estate, Provider(200, data={"workflow_run_id": 88}))) == {"sent": 1}
    estate.run(conclusion="success", event="workflow_dispatch", ago=timedelta(0))
    assert estate.show(admin, made)[1]["run"] is None
    assert estate.start(admin, SECOND) == refusal("run_active", request=made)
    estate.run(ident=88, conclusion="success", event="workflow_dispatch", ago=timedelta(0))
    assert estate.show(admin, made)[1]["run"]["id"] == 88
    assert estate.start(admin, SECOND)[0] == 200


def test_a_start_github_named_no_run_for_takes_only_the_one_it_can_be(estate: Estate) -> None:
    admin = estate.scene.admin
    made = estate.start(admin)[1]["id"]
    assert estate.sweep(sender(estate, Provider(204))) == {"sent": 1}
    estate.run(conclusion="success", event="push", ago=timedelta(0))  # no dispatch
    estate.run(conclusion="success", event="workflow_dispatch", ago=-slots.UNSEEN - timedelta(minutes=1))  # too late
    assert estate.show(admin, made)[1]["run"] is None
    first = estate.run(conclusion="success", event="workflow_dispatch", ago=timedelta(0))
    assert estate.show(admin, made)[1]["run"]["id"] == first
    estate.run(conclusion="success", event="workflow_dispatch", ago=timedelta(0))
    assert estate.show(admin, made)[1]["run"] is None  # either may be its run
    assert estate.start(admin, SECOND) == refusal("run_active", request=made)


def test_a_sent_request_without_a_run_frees_its_branch_after_a_while(estate: Estate) -> None:
    admin, run = estate.scene.admin, estate.run()
    made = estate.rerun(admin, run)[1]["id"]
    claimed = estate.hub.clock()
    estate.desk.execute(
        "UPDATE hub.workflow_run_request SET state = 'unsettled', reason = 'timeout', claimed_at = %s, ended_at = %s",
        claimed,
        claimed,
    )
    assert estate.start(admin) == refusal("run_active", request=made)
    assert estate.show(admin, made)[1]["run"] is None
    estate.desk.execute("UPDATE hub.workflow_run_request SET claimed_at = %s", claimed - slots.UNSEEN)
    assert estate.start(admin)[0] == 200


def test_nothing_starts_while_the_hub_may_not_know_every_run(estate: Estate) -> None:
    admin, desk = estate.scene.admin, estate.desk
    desk.execute("UPDATE hub.gh_position SET rebuild_requested_at = now() WHERE name = 'projector'")
    assert estate.start(admin) == refusal("runs_unknown")
    assert estate.overview(admin)[1]["current"] is False
    desk.execute("UPDATE hub.gh_position SET rebuild_requested_at = NULL WHERE name = 'projector'")
    desk.execute("UPDATE hub.core_repo SET github_id = NULL WHERE id = %s", repo_id(estate.checkpoints))
    assert estate.start(admin) == refusal("runs_unknown")
    desk.execute("UPDATE hub.core_repo SET github_id = %s WHERE id = %s", GITHUB[AGENT], repo_id(estate.checkpoints))
    assert estate.overview(admin)[1]["current"] is True
    with estate.hub.pool.connection() as connection:
        found = target.repository(connection, UUID(estate.org), AGENT)
        assert slots.known(connection, found, estate.hub.clock(), enabled=True) is True
        assert slots.known(connection, found, estate.hub.clock(), enabled=False) is False


REASON = (
    "INSERT INTO hub.gh_sync_reason (id, kind, object_id, repository_id, owner, cause, seq, opened_at, closed_at,"
    " closed_seq, head_sha) VALUES (gen_random_uuid(), %s, %s, 4711, 'dfxswiss', %s, 1, %s, %s, %s, repeat('e', 40))"
)
SETTLED = "UPDATE hub.gh_sync_reason SET closed_at = %s, closed_seq = seq WHERE closed_at IS NULL"
"""Every open reason is closed, as the mirror does it; it deletes none."""


def test_nothing_starts_while_a_delivery_of_a_run_of_the_branch_is_unsettled(estate: Estate) -> None:
    """Red before: a run whose delivery the projector could not apply was missing, and its branch counted as free; then
    the run was looked up by the whole object of the reason, so a run of one branch held every other one."""
    admin, desk, now = estate.scene.admin, estate.desk, estate.hub.clock()

    def unsettled(kind: str, ident: int | None, cause: str, ago: timedelta = timedelta(0)) -> None:
        desk.execute(SETTLED, now)
        closed = (now, 1) if kind == "delivery" else (None, None)
        desk.execute(REASON, kind, ident, cause, now - ago, *closed)

    def answers(branch: str) -> Any:
        status, body = estate.start(admin, branch=branch)
        estate.release()
        return status if status == 200 else body["detail"]["reason"]

    unkept, elsewhere = reason_object(5, 1), estate.run(branch="main")
    unsettled("workflow_run", unkept, "failed")  # the mirror holds no row of it: it may be any branch's
    assert (answers("develop"), answers("main")) == ("runs_unknown", "runs_unknown")
    assert estate.overview(admin)[1]["current"] is False
    for attempt in (1, 2, None):  # the kept attempt, one the mirror lacks, one the delivery did not name readably
        unsettled("workflow_run", reason_object(elsewhere, attempt), "failed")
        assert (answers("develop"), answers("main")) == (200, "runs_unknown"), attempt
        shown = [estate.overview(admin, branch=branch)[1]["current"] for branch in ("develop", "main")]
        assert shown == [True, False], attempt
    unsettled("workflow_run", unkept, "tie")
    assert answers("develop") == 200
    unsettled("workflow_run", unkept, "failed", slots.ENDED_AFTER)
    assert answers("develop") == 200
    unsettled("repository", 4711, "moved")
    assert answers("develop") == "runs_unknown"
    for event, answer in (("check_run", 200), ("workflow_run", "runs_unknown")):  # delivery 1, then 2
        estate.delivery(event, name=AGENT)
        desk.execute(SETTLED, now)
        seq = desk.rows("SELECT max(seq) FROM hub.github_delivery_raw")[0][0]
        desk.execute(REASON, "delivery", None, "unreadable", now, now, 1)
        desk.execute("UPDATE hub.gh_sync_reason SET seq = %s, closed_seq = %s", seq, seq)
        assert answers("develop") == answer


# --- what the hub shows ---


def test_the_overview_names_the_permitted_workflows_and_the_newest_runs(estate: Estate) -> None:
    reader = estate.scene.reader
    older = estate.run(ago=timedelta(hours=2), conclusion="success")
    newer = estate.run(ident=older + 500, branch="main", file="deploy.yml")
    estate.run(ident=newer, attempt=2, branch="main", file=None, status="queued")
    status, body = estate.overview(reader)
    assert status == 200, body
    assert (body["repo"], body["current"], body["cut"], body["outside"]) == (AGENT, True, False, False)
    suite = next(entry for entry in body["workflows"] if entry["workflow"] == SUITE)
    leads = ["develop", "staging", "main"]
    assert suite == {"workflow": SUITE, "kind": "artefact", "start": leads, "rerun": leads}
    shown = [(run["id"], run["attempt"], run["workflow"], run["kind"], run["branch"]) for run in body["runs"]]
    assert shown == [(newer, 2, None, None, "main"), (older, 1, SUITE, "artefact", "develop")]
    of_branch = estate.overview(reader, branch="develop")[1]["runs"]
    assert [run["id"] for run in of_branch] == [older]


def test_the_overview_says_when_it_left_runs_out(estate: Estate) -> None:
    for _ in range(store.SHOWN):
        estate.run()
    assert estate.overview(estate.scene.reader)[1]["cut"] is False
    estate.run()
    body = estate.overview(estate.scene.reader)[1]
    assert (len(body["runs"]), body["cut"]) == (store.SHOWN, True)


@pytest.mark.parametrize(
    ("query", "pointer"),
    [({}, "/repo"), ({"repo": "agent"}, "/repo"), ({"repo": "DFXswiss/agent", "branch": "a b"}, "/branch")],
)
def test_a_query_out_of_form_is_refused(estate: Estate, query: dict[str, str], pointer: str) -> None:
    answer = estate.scene.reader.browser.get(estate.listed, params=query, extensions=NOT_CONTRACT)
    assert error(answer) == (400, {"error": "request_invalid", "detail": {"pointers": [pointer]}})


@pytest.mark.parametrize(
    "body",
    [
        {"action": "start", "workflow": SUITE},
        {"action": "start", "workflow": SUITE, "branch": "develop", "run_id": 5},
        {"action": "start", "workflow": SUITE, "branch": "develop", "all": True},
        {"action": "rerun"},
        {"action": "rerun", "run_id": 5, "branch": "develop"},
        {"action": "start", "workflow": SUITE, "branch": "develop", "run_id": None},
        {"action": "rerun", "run_id": 5, "branch": None},
        {"action": "rerun", "run_id": 5, "workflow": None},
        {"action": "start", "workflow": SUITE, "branch": "develop", "inputs": {}},
    ],
)
def test_a_body_that_mixes_a_start_and_a_rerun_is_refused(estate: Estate, body: dict[str, Any]) -> None:
    sent = {"repo": AGENT, "idempotency_key": "form-0001", **body}
    answer = estate.scene.admin.browser.post(estate.requests, json=sent, extensions=NOT_CONTRACT)
    assert (answer.status_code, answer.json()["error"]) == (400, "request_invalid")
    assert estate.stored() == []
