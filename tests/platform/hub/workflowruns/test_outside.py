"""U-HUB-workflowruns, a repository the hub does not coordinate (ADR-3800, KONZEPT E-102): an admin of the organization
re-runs any run of a repository its installation reaches, GitHub judges the run, and the list shows what the deliveries
named. Nobody else learns whether the installation reaches a repository.

Red on the old state: every route answered `404 not_found` for such a repository, though a person with the same rights
re-runs the run on GitHub's page."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from agent_hub.db import migrate
from agent_hub.deliveryledger import ledger, listing, sources
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.workflowruns import jobs, outside, store
from agent_hub.workflowruns.outside import Rerun
from agent_hub.workflowruns.sender import request_of
from tests.platform.hub.merging.support import hosted_client, local_client, repo_id, session_client

from .support import (
    AGENT,
    FORK,
    HOOK,
    IDS,
    LEAD,
    OUTSIDE,
    Coordinating,
    Estate,
    Provider,
    compared,
    missed,
    refusal,
    sender,
)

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
def test_the_job_sends_it_once(reached: Estate, every: bool, path: str) -> None:
    admin, run = reached.scene.admin, reached.run(name=OUTSIDE, file=RELEASE)
    made = rerun(reached, admin, run, all=every)[1]["id"]
    provider = Provider(201)
    # not listed, so `permitted` is false of it: the write asks whether the installation reaches it
    assert reached.sweep(sender(reached, provider, permitted=False)) == {"sent": 1}
    assert provider.calls == [("POST", f"/repos/{OUTSIDE}/actions/runs/{run}/{path}", None)]
    assert provider.clients == [("coordinator", "actions.runs", OUTSIDE)]
    assert reached.sweep(sender(reached, provider)) == {}
    shown = reached.show(admin, made)[1]
    assert (shown["state"], shown["run_id"], shown["run"]) == ("sent", run, None)


@pytest.mark.parametrize("known", [True, False])
def test_no_attempt_is_ever_called_its_own(reached: Estate, known: bool) -> None:
    """Somebody else's re-run after attempt 1 reached GitHub first: theirs is attempt 2, the own one is 3, and the
    delivery of 2 comes last. Red on the old state: attempt 2 was shown as the request's own."""
    admin, run = reached.scene.admin, reached.run(name=OUTSIDE) if known else 77
    made = rerun(reached, admin, run)[1]["id"]
    assert reached.sweep(sender(reached, Provider(201))) == {"sent": 1}
    for attempt in (3, 2, 4):
        reached.run(ident=run, attempt=attempt, name=OUTSIDE, ago=timedelta(0))
        assert reached.show(admin, made)[1]["run"] is None
    listed = reached.overview(admin, repo=OUTSIDE)[1]["runs"]
    assert [(item["id"], item["attempt"]) for item in listed] == [(run, 4)]


def test_the_claim_keeps_the_attempt_the_mirror_learned_meanwhile(reached: Estate) -> None:
    rerun(reached, reached.scene.admin, 77)
    reached.run(ident=77, attempt=3, name=OUTSIDE)
    assert reached.sweep(sender(reached, Provider(201))) == {"sent": 1}
    assert reached.desk.rows("SELECT run_attempt FROM hub.workflow_run_outside") == [(3,)]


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


def current(estate: Estate, **query: str) -> bool:
    status, body = estate.overview(estate.scene.admin, repo=OUTSIDE, **query)
    assert (status, body["outside"]) == (200, True), body
    return bool(body["current"])


def test_the_list_is_current_only_while_no_delivery_of_a_run_is_missing(reached: Estate) -> None:
    """Red on the old state: the list said `current` though the hub knew that a delivery of a run never came."""
    reached.run(name=OUTSIDE)
    assert not current(reached)  # nothing was compared with GitHub's list, so nothing is proven
    compared(reached)
    missed(reached, event="push")
    missed(reached, repository=IDS[AGENT])
    missed(reached, closed_by="stored")  # it came with a redelivery
    assert current(reached)
    assert current(reached, branch="develop")
    missed(reached, event="workflow_run", ago=86_400)  # older than the shown run, which it would stand below
    assert not current(reached)
    assert not current(reached, branch="develop")  # a gap names no branch
    assert reached.overview(reached.scene.admin)[1]["current"] is True  # a coordinated repository is judged as before


@pytest.mark.parametrize(
    "gap",
    [
        {"event": "workflow_run"},
        {"event": None},
        {"event": "workflow_run", "repository": None},
        {"event": "workflow_run", "closed_by": "expired"},
    ],
)
def test_any_delivery_that_may_have_been_a_runs_counts(reached: Estate, gap: dict[str, Any]) -> None:
    compared(reached)
    assert current(reached)
    missed(reached, **gap)
    assert not current(reached)


def test_of_a_cut_list_only_what_came_after_its_oldest_run_counts(reached: Estate) -> None:
    compared(reached)
    for number in range(store.SHOWN + 1):
        reached.run(name=OUTSIDE, ago=timedelta(minutes=number))
    missed(reached, event="workflow_run", ago=3600)
    assert current(reached)
    missed(reached, event="workflow_run", ago=600)
    assert not current(reached)


@pytest.mark.parametrize("health", [{"ago": 95}, {"unlisted": 3600}])
def test_a_comparison_that_proves_nothing_is_not_current(reached: Estate, health: dict[str, Any]) -> None:
    """The last one is too long ago, or GitHub's list had a hole."""
    compared(reached, **health)
    assert not current(reached)


@pytest.fixture
def other(reached: Estate, monkeypatch: pytest.MonkeyPatch) -> str:
    """A second webhook the hub expects beside `HOOK`, which was compared a moment ago."""
    monkeypatch.setattr(sources, "expected", lambda config: frozenset({HOOK, "app:2"}))
    compared(reached)
    return "app:2"


def looked(estate: Estate, hook: str, *, error: str | None = None, ago: float = 0) -> None:
    """The ledger asked GitHub for the list of `hook` `ago` seconds ago: compared, or failed with `error`."""
    at = estate.hub.clock() - timedelta(seconds=ago)
    if error is None:
        change = "UPDATE hub.gh_hook_health SET compared_at = %s, error = NULL, error_at = NULL WHERE hook = %s"
        estate.desk.execute(change, at, hook)
    else:
        change = "UPDATE hub.gh_hook_health SET error_at = %s, error = %s WHERE hook = %s"
        estate.desk.execute(change, at, error, hook)


def never(estate: Estate, hook: str) -> None:
    """The ledger holds a row of `hook` and never compared its list."""
    compared(estate, hook)
    estate.desk.execute("UPDATE hub.gh_hook_health SET compared_at = NULL WHERE hook = %s", hook)


def test_an_expected_webhook_that_was_never_compared_holds_the_list_back(reached: Estate, other: str) -> None:
    """Red on the old state: only the webhooks compared within a day of the newest comparison were asked for."""
    assert not current(reached)  # the ledger holds no row of it
    never(reached, other)
    assert not current(reached)
    looked(reached, other, error="unauthorized")
    assert not current(reached)
    looked(reached, other)
    assert current(reached)


def test_an_expected_webhook_a_day_behind_holds_the_list_back_until_it_is_compared(reached: Estate, other: str) -> None:
    """Red on the old state: a webhook a day behind the others was taken for a former one."""
    compared(reached, other, ago=2 * 86_400, floor=3 * 86_400)
    assert not current(reached)
    looked(reached, other)
    assert current(reached)


def test_an_app_without_a_webhook_holds_nothing_back(reached: Estate, other: str) -> None:
    never(reached, other)
    looked(reached, other, error="hook_missing", ago=95)
    assert not current(reached)  # GitHub said so too long ago
    looked(reached, other, error="hook_missing")
    assert current(reached)
    looked(reached, HOOK, error="hook_missing")
    assert current(reached)  # it was compared a moment ago all the same
    reached.desk.execute("UPDATE hub.gh_hook_health SET compared_at = compared_at - interval '95 seconds'")
    assert not current(reached)  # no webhook is compared, so nothing is proven


def test_an_app_that_lost_its_webhook_after_a_hole_in_its_list_holds_the_list_back(reached: Estate, other: str) -> None:
    compared(reached, other, ago=3600, unlisted=7200)
    looked(reached, other, error="hook_missing")
    assert not current(reached)


def test_a_former_webhook_does_not_count(reached: Estate) -> None:
    compared(reached)
    compared(reached, "app:3", ago=3600)  # the hub does not expect it any more
    assert current(reached)


def test_without_an_expected_webhook_nothing_is_proven(reached: Estate, monkeypatch: pytest.MonkeyPatch) -> None:
    compared(reached)
    monkeypatch.setattr(sources, "expected", lambda config: frozenset())
    assert not current(reached)


def test_the_ledger_calls_a_webhook_compared_as_long() -> None:
    assert outside.COMPARED_FOR.total_seconds() == ledger.COMPARED_SECONDS
    assert "hook_missing" in listing.CODES  # the code `outside.WHOLE` names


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
    " NULL, NULL, %(user)s, NULL, %(mine)s, 'queued', %(now)s, NULL, NULL)"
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
    values |= {"orgs": [], "repos": [], "head": LEAD, "mine": "previous-0001"}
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


def previous(estate: Estate, key: str, user: str | None = None) -> tuple[str, Any]:
    """The insert of the hub code before ADR-3800 in a coordinated repository, with its values."""
    values = {"org": estate.org, "user": user or estate.scene.admin.id, "mine": key, "head": LEAD}
    return OLD_INSERT, {**values, "now": estate.hub.clock()}


def beyond(estate: Estate, key: str) -> tuple[str, Any]:
    """The insert of a re-run outside the list, with its values."""
    ran = (OUTSIDE, "test.yml", "develop", LEAD, 5, 1, True)
    return outside.INSERT, (uuid4(), estate.org, *ran, estate.scene.admin.id, None, key, estate.hub.clock())


def test_after_a_rollback_the_key_of_a_request_outside_is_taken(reached: Estate) -> None:
    """The previous hub code finds no such key in its table and inserts. Red on the old state: it stored a second
    request with the key, and after the upgrade either could answer."""
    admin, key = reached.scene.admin, "rollback-0001"
    status, first = rerun(reached, admin, 5, idempotency_key=key)
    assert status == 200, first
    with reached.hub.pool.connection() as connection:
        with pytest.raises(psycopg.errors.UniqueViolation) as raised, connection.transaction():
            connection.execute(*previous(reached, key))
        said = raised.value.diag
        assert (said.message_primary, said.message_detail) == ("the idempotency key is taken", None)
        connection.execute(*previous(reached, "rollback-0002"))  # another key and another user's are free
        connection.execute(*previous(reached, key, reached.scene.writer.id))
    assert rerun(reached, admin, 5, idempotency_key=key) == (200, first)  # after the upgrade


def test_the_key_of_a_request_of_the_previous_hub_code_is_taken_outside(reached: Estate) -> None:
    key = "rollback-0001"
    with reached.hub.pool.connection() as connection:
        connection.execute(*previous(reached, key))
        with pytest.raises(psycopg.errors.UniqueViolation), connection.transaction():
            connection.execute(*beyond(reached, key))
    assert rerun(reached, reached.scene.admin, 5, idempotency_key=key) == refusal("idempotency_mismatch")
    assert reached.stored() == [("queued", None)]


@pytest.mark.parametrize("outside_first", [True, False])
def test_of_two_inserts_of_one_key_at_once_one_is_stored(reached: Estate, outside_first: bool) -> None:
    """Neither takes the hub's own lock: the database alone holds it."""
    first, second = beyond(reached, "race-0001"), previous(reached, "race-0001")
    if not outside_first:
        first, second = second, first

    def late() -> None:
        with reached.hub.pool.connection() as connection:
            connection.execute(*second)

    with ThreadPoolExecutor(1) as pool:
        with reached.hub.pool.connection() as connection, connection.transaction():
            connection.execute(*first)
            waiting = pool.submit(late)
            with pytest.raises(TimeoutError):
                waiting.result(timeout=1)
        with pytest.raises(psycopg.errors.UniqueViolation):
            waiting.result(timeout=30)
    assert reached.stored() == [("queued", None)]


@pytest.mark.parametrize("restoring", [False, True])
def test_the_key_has_one_lock_and_a_restore_takes_none(reached: Estate, restoring: bool) -> None:
    """The trigger takes the lock both hub versions hold (`store.KEY_LOCK`), so no two orders of locks exist."""
    held = "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid()"
    with reached.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        if restoring:
            connection.execute("SELECT set_config('agent_hub.restoring', 'on', true)")
        else:
            connection.execute(store.KEY_LOCK, (f"{reached.org}:{reached.scene.admin.id}:lock-0001",))
        connection.execute(*previous(reached, "lock-0001"))
        assert connection.execute(held).fetchone() == (0 if restoring else 1,)


def test_the_migration_adds_only_a_trigger_to_an_existing_table() -> None:
    [path] = MIGRATIONS.glob("*_workflow_run_outside.sql")
    code = "\n".join(line for line in path.read_text().splitlines() if not line.startswith("--"))
    assert "ALTER" not in code
    existing = [line.strip() for line in code.splitlines() if "hub.workflow_run_request" in line]
    assert existing == [
        "PERFORM 1 FROM hub.workflow_run_request r",
        "CREATE TRIGGER workflow_run_key BEFORE INSERT ON hub.workflow_run_request",
    ]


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
