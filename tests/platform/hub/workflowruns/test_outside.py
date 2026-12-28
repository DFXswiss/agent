"""U-HUB-workflowruns, a repository the hub does not coordinate (ADR-3800, KONZEPT E-102): an admin of the organization
re-runs any run of a repository its installation reaches, GitHub judges the run, and the list shows what the deliveries
named. Nobody else learns whether the installation reaches a repository.

Red on the old state: every route answered `404 not_found` for such a repository, though a person with the same rights
re-runs the run on GitHub's page."""

from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from agent_hub.db import migrate
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.workflowruns import jobs, outside, store
from agent_hub.workflowruns.outside import Rerun
from agent_hub.workflowruns.sender import request_of
from tests.platform.hub.merging.support import hosted_client, local_client, repo_id, session_client

from .support import AGENT, FORK, IDS, LEAD, OUTSIDE, Coordinating, Estate, Provider, refusal, sender

NOT_FOUND = (404, {"error": "not_found"})
ADMIN_ONLY = (403, {"error": "forbidden", "detail": {"reason": "org_admin"}})
RELEASE = "release.yaml"


@pytest.fixture
def reached(estate: Estate) -> Estate:
    """The installation reaches `OUTSIDE`, which the organization does not list."""
    estate.reach(OUTSIDE)
    return estate


def rerun(estate: Estate, actor: Any, run: int, **more: Any) -> tuple[int, Any]:
    return estate.rerun(actor, run, repo="DFXswiss/example", **more)


# --- who and where ---


def test_an_admin_reruns_a_run_the_reviewed_list_would_deny(reached: Estate) -> None:
    """The workflow's name holds `release` and its branch is develop: no rule of the hub holds it there."""
    run = reached.run(name=OUTSIDE, file=RELEASE)
    status, body = rerun(reached, reached.scene.admin, run)
    assert status == 200, body
    shown = ("repo", "action", "workflow", "branch", "number", "head_sha", "run_id", "failed_only", "state", "outside")
    assert {key: body[key] for key in shown} == {
        "repo": OUTSIDE,
        "action": "rerun",
        "workflow": RELEASE,
        "branch": "develop",
        "number": None,
        "head_sha": LEAD,
        "run_id": run,
        "failed_only": True,
        "state": "queued",
        "outside": True,
    }
    assert reached.results() == [("ok", "workflow_run_request", "requested", None)]


def test_an_admins_agents_ask_alike_and_a_session_is_refused(reached: Estate) -> None:
    admin, run = reached.scene.admin.id, reached.run(name=OUTSIDE, file=RELEASE)
    for client in (local_client(reached.checkpoints, admin), hosted_client(reached.checkpoints, admin)):
        assert rerun(reached, client, run)[0] == 200
    refused = rerun(reached, session_client(reached.checkpoints, admin), run)
    assert refused == (403, {"error": "mode_needs_instruction"})


def test_only_an_admin_learns_what_the_installation_reaches(reached: Estate) -> None:
    scene = reached.scene
    for member in (scene.writer, scene.reader):
        for repo in (OUTSIDE, "dfxswiss/unknown"):
            assert reached.rerun(member, 5, repo=repo) == ADMIN_ONLY
            assert reached.overview(member, repo=repo) == ADMIN_ONLY
    assert reached.rerun(scene.admin, 5, repo="dfxswiss/unknown") == NOT_FOUND
    assert reached.overview(scene.admin, repo="dfxswiss/unknown") == NOT_FOUND
    assert rerun(reached, scene.stranger, 5)[0] in (403, 404)
    assert reached.stored() == []


def test_only_who_asked_and_an_admin_read_the_request(reached: Estate) -> None:
    """It names the repository, the branch and the commit, so another member gets the answer of an unknown ID."""
    scene = reached.scene
    made = rerun(reached, scene.admin, reached.run(name=OUTSIDE))[1]["id"]
    for member in (scene.writer, scene.reader):
        assert reached.show(member, made) == reached.show(member, str(uuid4())) == NOT_FOUND
    assert reached.show(scene.admin, made)[1]["repo"] == OUTSIDE
    role = "UPDATE hub.org_member SET role = %s WHERE principal_id = %s"
    reached.desk.execute(role, "admin", scene.writer.id)
    assert reached.show(scene.writer, made)[1]["repo"] == OUTSIDE  # an admin who did not ask
    reached.desk.execute(role, "member", scene.admin.id)
    assert reached.show(scene.admin, made)[1]["repo"] == OUTSIDE  # who asked, no admin any more


def test_every_member_still_reads_a_request_of_a_coordinated_repository(estate: Estate) -> None:
    made = estate.start(estate.scene.admin)[1]["id"]
    assert estate.show(estate.scene.reader, made)[0] == 200


def test_a_listed_repository_without_coordination_is_outside_too(estate: Estate) -> None:
    estate.reach(AGENT)
    estate.desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", repo_id(estate.checkpoints))
    status, body = estate.rerun(estate.scene.admin, estate.run())
    assert (status, body["outside"]) == (200, True), body


def test_a_start_there_is_refused_with_its_reason(reached: Estate) -> None:
    assert reached.start(reached.scene.admin, RELEASE, repo=OUTSIDE) == refusal("start_outside")
    assert reached.results() == [("denied", "org", "refused", "start_outside")]
    assert reached.stored() == []


# --- what the hub holds of the run ---


@pytest.mark.parametrize("mirrored", [True, False])
def test_a_run_the_hub_never_saw_is_stored_for_github_to_judge(estate: Estate, mirrored: bool) -> None:
    estate.reach(OUTSIDE, mirrored=mirrored)
    status, body = rerun(estate, estate.scene.admin, 5, all=True)
    assert (status, body["run_id"], body["failed_only"]) == (200, 5, False), body
    assert (body["workflow"], body["branch"], body["head_sha"]) == (None, None, None)


def test_a_run_of_a_fork_and_of_github_itself_name_no_branch_and_no_file(reached: Estate) -> None:
    admin = reached.scene.admin
    fork = rerun(reached, admin, reached.run(name=OUTSIDE, file=RELEASE, head_repository=FORK))[1]
    assert (fork["workflow"], fork["branch"], fork["head_sha"]) == (RELEASE, None, LEAD)
    own = reached.run(name=OUTSIDE, file="placeholder.yml")
    reached.desk.execute(
        "UPDATE hub.gh_workflow_run SET workflow_file = 'dynamic/dependabot/dependabot-updates' WHERE id = %s", own
    )
    assert rerun(reached, admin, own)[1]["workflow"] is None


def test_the_same_key_answers_the_first_request(reached: Estate) -> None:
    admin, run = reached.scene.admin, reached.run(name=OUTSIDE)
    first = rerun(reached, admin, run, idempotency_key="outside-0001")
    assert rerun(reached, admin, run, idempotency_key="outside-0001") == first
    mismatch = rerun(reached, admin, run, all=True, idempotency_key="outside-0001")
    assert mismatch == refusal("idempotency_mismatch")
    assert len(reached.stored()) == 1


# --- the job ---


@pytest.mark.parametrize(("every", "path"), [(False, "rerun-failed-jobs"), (True, "rerun")])
def test_the_job_sends_it_once_and_shows_the_attempt_it_made(reached: Estate, every: bool, path: str) -> None:
    admin, run = reached.scene.admin, reached.run(name=OUTSIDE, file=RELEASE)
    made = rerun(reached, admin, run, all=every)[1]["id"]
    provider = Provider(201)
    # not listed, so `permitted` is false of it: the write asks whether the installation reaches it
    assert reached.sweep(sender(reached, provider, permitted=False)) == {"sent": 1}
    assert provider.calls == [("POST", f"/repos/{OUTSIDE}/actions/runs/{run}/{path}", None)]
    assert provider.clients == [("coordinator", "actions.runs", OUTSIDE)]
    assert reached.sweep(sender(reached, provider)) == {}
    assert reached.show(admin, made)[1]["run"] is None
    reached.run(ident=run, attempt=3, name=OUTSIDE, ago=timedelta(0))  # somebody else's, before the own one is seen
    assert reached.show(admin, made)[1]["run"] is None
    reached.run(ident=run, attempt=2, name=OUTSIDE, status="queued", ago=timedelta(0))
    assert reached.show(admin, made)[1]["run"] == {"id": run, "attempt": 2, "status": "queued", "conclusion": None}
    reached.reach(mirrored=False)  # the installation reaches it no longer
    assert reached.show(admin, made)[1]["run"] is None


def test_a_later_attempt_of_a_run_the_hub_had_not_seen_is_never_shown_as_its_own(reached: Estate) -> None:
    """Nothing tells which attempt the re-run followed. Red on the old state: the newest attempt named since the claim
    was shown, also one somebody else made later."""
    admin = reached.scene.admin
    made = rerun(reached, admin, 77)[1]["id"]
    assert reached.sweep(sender(reached, Provider(201))) == {"sent": 1}
    for attempt in (3, 4, 5):
        reached.run(ident=77, attempt=attempt, name=OUTSIDE, ago=timedelta(0))
        assert reached.show(admin, made)[1]["run"] is None


def test_the_attempt_the_mirror_learns_by_the_claim_is_the_one_it_followed(reached: Estate) -> None:
    admin = reached.scene.admin
    made = rerun(reached, admin, 77)[1]["id"]
    reached.run(ident=77, attempt=3, name=OUTSIDE)
    assert reached.sweep(sender(reached, Provider(201))) == {"sent": 1}
    assert reached.show(admin, made)[1]["run"] is None
    reached.run(ident=77, attempt=5, name=OUTSIDE, ago=timedelta(0))
    assert reached.show(admin, made)[1]["run"] is None
    reached.run(ident=77, attempt=4, name=OUTSIDE, status="in_progress", ago=timedelta(0))
    assert reached.show(admin, made)[1]["run"]["attempt"] == 4


def test_a_rerun_without_a_usable_answer_shows_no_attempt(reached: Estate) -> None:
    """GitHub may have made none, so the next attempt can be somebody else's."""
    admin, run = reached.scene.admin, reached.run(name=OUTSIDE)
    made = rerun(reached, admin, run)[1]["id"]
    assert reached.sweep(sender(reached, Provider(502))) == {"unsettled": 1}
    reached.run(ident=run, attempt=2, name=OUTSIDE, ago=timedelta(0))
    assert reached.show(admin, made)[1]["run"] is None


def test_a_claim_without_an_outcome_ends_unsettled_and_is_never_sent_again(reached: Estate) -> None:
    rerun(reached, reached.scene.admin, 5)
    reached.desk.execute(
        "UPDATE hub.workflow_run_outside SET state = 'claimed', claimed_at = %s", reached.hub.clock() - 2 * jobs.STUCK
    )
    provider = Provider()
    assert reached.sweep(sender(reached, provider)) == {"unsettled": 1}
    assert (reached.stored(), provider.calls) == ([("unsettled", "no_outcome")], [])
    assert reached.results()[-1] == ("failed", "workflow_run_request", "unsettled", "no_outcome")


def test_the_requests_of_both_tables_go_out_in_the_order_they_were_asked(reached: Estate) -> None:
    admin, provider = reached.scene.admin, Provider(201)
    rerun(reached, admin, 5)
    reached.start(admin)
    rerun(reached, admin, 6)
    assert reached.sweep(sender(reached, provider)) == {"sent": 3}
    paths = [path.removeprefix("/repos/") for _method, path, _body in provider.calls]
    assert [path.split("/actions/")[0] for path in paths] == [OUTSIDE, AGENT, OUTSIDE]


@pytest.mark.parametrize(
    ("answer", "state", "reason"),
    [
        (404, "refused", "http_404"),
        (403, "refused", "http_403"),
        (502, "unsettled", "http_502"),
        (DfxAppError("timeout"), "unsettled", "timeout"),
    ],
)
def test_github_judges_the_run(reached: Estate, answer: int | Exception, state: str, reason: str) -> None:
    made = rerun(reached, reached.scene.admin, 5)[1]["id"]
    assert reached.sweep(sender(reached, Provider(answer))) == {state: 1}
    shown = reached.show(reached.scene.admin, made)[1]
    assert (shown["state"], shown["reason"], shown["head_sha"]) == (state, reason, None)
    assert reached.results()[-1][2:] == (state, reason)


def test_it_waits_for_the_scope_and_is_refused_where_the_installation_does_not_reach(reached: Estate) -> None:
    provider = Provider()
    rerun(reached, reached.scene.admin, 5)
    assert reached.sweep(sender(reached, provider, undecided=OUTSIDE)) == {"waiting": 1}
    # the scope decided before the claim and no longer at the write: the claim is given back
    assert reached.sweep(sender(reached, provider, undecided=OUTSIDE, decided=(True, False))) == {"waiting": 1}
    assert reached.stored() == [("queued", None)]
    assert reached.sweep(sender(reached, provider, reached=False)) == {"refused": 1}
    assert reached.stored() == [("refused", "not_installed")]
    assert provider.clients == []


CHANGES = [
    ("UPDATE hub.org_member SET role = 'member' WHERE role = 'admin'", "rights_lost"),
    ("UPDATE hub.installation_reach SET repos = '{}'", "rights_lost"),
    ("UPDATE hub.core_repo SET full_name = 'dfxswiss/example' WHERE full_name = 'dfxswiss/app'", "repository_kept"),
]


@pytest.mark.parametrize("claimed", [False, True])
@pytest.mark.parametrize(("change", "reason"), CHANGES)
def test_it_is_judged_again_at_the_claim_and_before_the_call(
    reached: Estate, change: str, reason: str, claimed: bool
) -> None:
    class Late(Provider):
        def role(self, role: str) -> Any:
            if claimed:
                assert reached.stored() == [("claimed", None)]
                reached.desk.execute(change)
            return super().role(role)

    provider = Late()
    rerun(reached, reached.scene.admin, 5)
    if not claimed:
        reached.desk.execute(change)
    assert reached.sweep(sender(reached, provider)) == {"refused": 1}
    assert reached.stored() == [("refused", reason)]
    assert (len(provider.clients), provider.calls) == (int(claimed), [])


def test_a_run_somebody_reran_meanwhile_does_not_run_twice(reached: Estate) -> None:
    run, provider = reached.run(name=OUTSIDE), Provider()
    rerun(reached, reached.scene.admin, run)
    reached.run(ident=run, attempt=2, name=OUTSIDE)
    assert reached.sweep(sender(reached, provider)) == {"refused": 1}
    assert reached.stored() == [("refused", "run_changed")]
    rerun(reached, reached.scene.admin, 5)  # of a run it had not seen the hub knows no attempt to compare
    reached.run(ident=5, attempt=2, name=OUTSIDE)
    assert reached.sweep(sender(reached, provider)) == {"sent": 1}
    assert len(provider.calls) == 1


def test_a_request_for_the_other_form_never_reaches_the_reviewed_path(estate: Estate) -> None:
    """The write of a kept repository still asks `permission`, never the wider `reachable`."""
    coordinating = Coordinating(estate.org, permitted=False)
    estate.start(estate.scene.admin)
    writer = sender(estate, Provider())
    writer._coordination = coordinating
    assert estate.sweep(writer) == {"refused": 1}
    assert (estate.stored(), coordinating.asked) == ([("refused", "not_installed")], [])
    order = Rerun(UUID(estate.org), OUTSIDE, 5, True)
    assert request_of(order) == ("actions.runs", f"/repos/{OUTSIDE}/actions/runs/5/rerun-failed-jobs", None)


# --- the list ---


def test_the_list_shows_what_the_deliveries_named(reached: Estate) -> None:
    admin = reached.scene.admin
    older = reached.run(name=OUTSIDE, file=RELEASE, ago=timedelta(hours=1))
    newer = reached.run(name=OUTSIDE, file="test.yml", branch="feature")
    status, body = reached.overview(admin, repo="DFXswiss/example")
    assert status == 200, body
    assert (body["repo"], body["workflows"], body["outside"], body["cut"]) == (OUTSIDE, [], True, False)
    assert [(run["id"], run["workflow"], run["kind"]) for run in body["runs"]] == [
        (newer, "test.yml", None),
        (older, RELEASE, None),
    ]
    of_branch = reached.overview(admin, repo=OUTSIDE, branch="develop")[1]["runs"]
    assert [run["id"] for run in of_branch] == [older]


def test_a_repository_the_mirror_does_not_hold_is_never_shown_as_current(estate: Estate) -> None:
    estate.reach(OUTSIDE, mirrored=False)
    body = estate.overview(estate.scene.admin, repo=OUTSIDE)[1]
    assert (body["runs"], body["current"], body["outside"]) == ([], False, True)


# --- the table, and the hub code before it ---

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
OLD_COLUMNS = (
    "id, org_id, repo, action, workflow, branch, number, head_sha, heavy, run_id, run_attempt, failed_only, actor_id,"
    " agent_id, idempotency_key, state, reason, created_at, claimed_at, ended_at, made_run_id, lead_agent, lead_name"
)
OLD_INSERT = (
    "INSERT INTO hub.workflow_run_request (id, org_id, repo, action, workflow, branch, number, head_sha, heavy, run_id,"
    " run_attempt, failed_only, actor_id, agent_id, idempotency_key, state, created_at, lead_agent, lead_name)"
    " VALUES (gen_random_uuid(), %(org)s, 'dfxswiss/agent', 'start', 'test.yml', 'develop', NULL, %(head)s, true, NULL,"
    " NULL, NULL, %(user)s, NULL, 'previous-0001', 'queued', %(now)s, NULL, NULL)"
    f" RETURNING {OLD_COLUMNS}"
)
OLD_QUEUED = (
    "SELECT id, org_id, repo, created_at FROM hub.workflow_run_request WHERE state = 'queued'"
    " AND (created_at, id) > (%(after)s, %(last)s) AND NOT (created_at > %(open)s AND (org_id, repo) IN"
    " (SELECT w.org_id, w.repo FROM unnest(%(orgs)s::uuid[], %(repos)s::text[]) AS w (org_id, repo)))"
    " ORDER BY created_at, id LIMIT %(limit)s"
)
OLD_SETTLE = (
    "UPDATE hub.workflow_run_request SET state = 'unsettled', reason = 'no_outcome', ended_at = %(now)s WHERE id IN"
    " (SELECT id FROM hub.workflow_run_request WHERE state = 'claimed' AND claimed_at < %(now)s"
    " ORDER BY claimed_at, id LIMIT %(limit)s FOR NO KEY UPDATE SKIP LOCKED) RETURNING id, org_id, action, actor_id,"
    " agent_id"
)
OLD_READS = {
    "ONE": f"SELECT {OLD_COLUMNS} FROM hub.workflow_run_request WHERE id = %(id)s AND org_id = %(org)s",
    "REPEATED": f"SELECT {OLD_COLUMNS} FROM hub.workflow_run_request WHERE org_id = %(org)s AND actor_id = %(user)s"
    " AND idempotency_key = %(key)s",
    "HELD": f"SELECT {OLD_COLUMNS} FROM hub.workflow_run_request WHERE id = %(id)s AND state = 'queued'"
    " FOR NO KEY UPDATE SKIP LOCKED",
    "QUEUED": OLD_QUEUED,
    "SETTLE": OLD_SETTLE,
    "REQUESTS": "SELECT id, state, action, workflow, run_id, run_attempt, claimed_at, made_run_id"
    " FROM hub.workflow_run_request WHERE org_id = %(org)s AND repo = %(repo)s AND branch = %(branch)s"
    " AND state <> 'refused'",
}
"""The statements with which the hub code before ADR-3800 (`agent_hub.workflowruns` of `limits.api` 19) shows, repeats,
lists, holds, settles and counts requests."""


@pytest.mark.parametrize("state", ["queued", "claimed", "sent"])
def test_the_previous_hub_code_finds_no_request_outside_the_list(reached: Estate, state: str) -> None:
    """A hub rolled back to it would show every row it finds to every member and send every queued one. Red on the old
    state: the request stood in the table these statements read."""
    admin = reached.scene.admin
    run = reached.run(name=OUTSIDE)
    made = rerun(reached, admin, run, idempotency_key="rollback-0001")[1]["id"]
    now = reached.hub.clock()
    ended, claimed = now if state == "sent" else None, None if state == "queued" else now - 2 * jobs.STUCK
    reached.desk.execute(
        "UPDATE hub.workflow_run_outside SET state = %s, claimed_at = %s, ended_at = %s", state, claimed, ended
    )
    values = {"id": made, "org": reached.org, "user": admin.id, "key": "rollback-0001", "repo": OUTSIDE, "now": now}
    values |= {"branch": "develop", "after": jobs.FIRST[0], "last": jobs.FIRST[1], "open": now, "limit": jobs.LIMIT}
    values |= {"orgs": [], "repos": [], "head": LEAD}
    with reached.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        for name, statement in OLD_READS.items():
            assert connection.execute(statement, values).fetchall() == [], name
        own = connection.execute(OLD_INSERT, values).fetchone()  # and it works on with its own table
        assert own is not None
        assert [row[0] for row in connection.execute(OLD_QUEUED, values).fetchall()] == [own[0]]
    assert reached.stored() == [(state, None)]


def test_what_waited_through_a_rollback_ends_expired(reached: Estate) -> None:
    rerun(reached, reached.scene.admin, 5)
    reached.hub.clock.advance(store.OPEN_FOR.total_seconds())
    provider = Provider()
    assert reached.sweep(sender(reached, provider)) == {"refused": 1}
    assert (reached.stored(), provider.calls) == ([("refused", "expired")], [])


def test_the_migration_changes_no_existing_table() -> None:
    [path] = MIGRATIONS.glob("*_workflow_run_outside.sql")
    code = "\n".join(line for line in path.read_text().splitlines() if not line.startswith("--"))
    assert "ALTER" not in code
    assert set(re.findall(r"hub\.workflow_run_\w+", code)) == {outside.TABLE}


def test_a_request_there_names_a_run_and_a_state_that_fits(reached: Estate) -> None:
    rerun(reached, reached.scene.admin, 5)
    for change in ("run_id = NULL", "failed_only = NULL", "state = 'sent'", "reason = 'expired'", "run_attempt = 0"):
        with pytest.raises(psycopg.errors.IntegrityError):
            reached.desk.execute(f"UPDATE hub.workflow_run_outside SET {change}")


def test_the_reach_is_the_organizations_own(reached: Estate) -> None:
    with reached.hub.pool.connection() as connection:
        found = outside.reached(connection, UUID(reached.org), OUTSIDE)
        assert found == outside.Outside(OUTSIDE, IDS[OUTSIDE])
        assert outside.reached(connection, uuid4(), OUTSIDE) is None
