"""U-HUB-workflowruns, a repository the hub does not coordinate (ADR-3800, KONZEPT E-102): an admin of the organization
re-runs any run of a repository its installation reaches, GitHub judges the run, and the list shows what the deliveries
named. Nobody else learns whether the installation reaches a repository.

Red on the old state: every route answered `404 not_found` for such a repository, though a person with the same rights
re-runs the run on GitHub's page."""

from __future__ import annotations

import shutil
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.workflowruns import jobs, outside
from agent_hub.workflowruns.outside import Rerun
from agent_hub.workflowruns.sender import request_of
from tests.platform.hub.conftest import HubDatabase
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
    reached.run(ident=run, attempt=2, name=OUTSIDE, status="queued", ago=timedelta(0))
    assert reached.show(admin, made)[1]["run"] == {"id": run, "attempt": 2, "status": "queued", "conclusion": None}
    reached.reach(mirrored=False)  # the installation reaches it no longer
    assert reached.show(admin, made)[1]["run"] is None


def test_the_attempt_of_a_run_the_hub_had_not_seen_is_the_one_named_since(reached: Estate) -> None:
    admin = reached.scene.admin
    made = rerun(reached, admin, 77)[1]["id"]
    assert reached.sweep(sender(reached, Provider(201))) == {"sent": 1}
    assert reached.show(admin, made)[1]["run"] is None
    reached.run(ident=77, attempt=3, name=OUTSIDE)  # named before the claim: the attempt that failed
    assert reached.show(admin, made)[1]["run"] is None
    reached.run(ident=77, attempt=4, name=OUTSIDE, status="in_progress", ago=timedelta(0))
    assert reached.show(admin, made)[1]["run"]["attempt"] == 4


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


# --- the table ---

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
NAME = "workflow_run_outside"
OLD_INSERT = (
    "INSERT INTO hub.workflow_run_request (id, org_id, repo, action, workflow, branch, number, head_sha, heavy, run_id,"
    " run_attempt, failed_only, actor_id, agent_id, idempotency_key, state, created_at, lead_agent, lead_name)"
    " VALUES (%(id)s, %(id)s, 'dfxswiss/agent', %(action)s, %(workflow)s, %(branch)s, NULL, %(head)s, true, %(run)s,"
    " %(attempt)s, %(failed)s, %(id)s, NULL, 'migration-0001', 'queued', now(), NULL, NULL)"
)
"""The statement of the hub code before this migration."""
START: dict[str, Any] = {"action": "start", "workflow": "test.yml", "branch": "develop", "head": LEAD}
START |= {"run": None, "attempt": None, "failed": None}
AGAIN = {**START, "action": "rerun", "run": 5, "attempt": 1, "failed": True}


def test_the_previous_hub_code_runs_on_the_new_table(hub_db: HubDatabase, tmp_path: Path) -> None:
    """Rows of the previous schema stay as they were, and what the previous code writes meets the old demands: a row it
    could not write before it cannot write now."""
    previous = tmp_path / "previous"
    previous.mkdir()
    own = next(path.name for path in MIGRATIONS.glob("*.sql") if NAME in path.name)
    files = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.name < own]
    for path in files:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(files)}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        for fields in (START, AGAIN):
            writer.execute(OLD_INSERT, {**fields, "id": uuid4()})
        before = writer.execute("SELECT * FROM hub.workflow_run_request ORDER BY id").fetchall()
        assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)
        after = writer.execute("SELECT * FROM hub.workflow_run_request ORDER BY id").fetchall()
        assert after == [(*row, False) for row in before]
        for fields in (START, AGAIN):
            writer.execute(OLD_INSERT, {**fields, "id": uuid4()})
        for wrong in ("workflow", "branch", "head", "attempt"):
            with pytest.raises(psycopg.errors.CheckViolation, match="workflow_run_request_kept"):
                writer.execute(OLD_INSERT, {**AGAIN, wrong: None, "id": uuid4()})
        with pytest.raises(psycopg.errors.CheckViolation, match="workflow_run_request_attempt"):
            writer.execute(OLD_INSERT, {**START, "attempt": 1, "id": uuid4()})
        assert writer.execute("SELECT count(*) FROM hub.workflow_run_request").fetchone() == (4,)


@pytest.mark.parametrize("change", ["number = 7", "heavy = true"])
def test_a_request_outside_has_no_pull_request_and_no_slot(reached: Estate, change: str) -> None:
    rerun(reached, reached.scene.admin, 5)
    with pytest.raises(psycopg.errors.CheckViolation, match="workflow_run_request_outside"):
        reached.desk.execute(f"UPDATE hub.workflow_run_request SET {change}")


def test_the_previous_hub_code_ends_a_queued_one_and_sends_nothing(
    reached: Estate, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a rollback the previous job reads a queued request without `outside` and judges it as one of a kept
    repository, which it is not."""
    rerun(reached, reached.scene.admin, 5)
    provider = Provider()

    def previous(connection: Any, row: Any, *rest: Any) -> Any:
        return judged(connection, (*row[:23], False), *rest)

    judged = jobs._judged
    monkeypatch.setattr(jobs, "_judged", previous)
    assert reached.sweep(sender(reached, provider)) == {"refused": 1}
    assert (reached.stored(), provider.calls) == ([("refused", "rights_lost")], [])


def test_the_reach_is_the_organizations_own(reached: Estate) -> None:
    with reached.hub.pool.connection() as connection:
        found = outside.reached(connection, UUID(reached.org), OUTSIDE)
        assert found == outside.Outside(OUTSIDE, IDS[OUTSIDE])
        assert outside.reached(connection, uuid4(), OUTSIDE) is None
