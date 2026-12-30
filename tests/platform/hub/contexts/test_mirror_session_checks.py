"""The checks of a commit and its workflow runs a session's GitHub operation takes from the hub (ADR-2032 S9d and S9e,
`agent_hub.ghmirror.sessionchecks`) on a real PostgreSQL: by the number of a pull request, a full SHA and a branch name;
answered only while the mirror and the pull reader name the same state and counts, so a delivery one of them missed, a
commit neither holds and a re-run of the session's own task go to GitHub as before."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_doubles.github import webhooks as gh
from agent_hub.ghmirror import ci, projector, sessionchecks, sessionread
from agent_hub.pulls import derive
from agent_runner.github import merge
from tests.platform.hub.contexts.support import NOT_CONTRACT, error
from tests.platform.hub.contexts.test_core_pull_read import operation
from tests.platform.hub.contexts.test_core_pull_task import CoreOrg, core_org, fresh_budget, ops
from tests.platform.hub.contexts.test_mirror_session_read import NAME, NUMBER, Database, Scene
from tests.platform.hub.ghmirror.support import HEAD, NEXT_HEAD, Sent, stored
from tests.platform.hub.ghmirror.test_checks import ACTIONS, run, status, workflow_run
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id

__all__ = ["core_org", "fresh_budget", "ops"]  # the fixtures of the module they come from
KINDS = ("checks", "runs")
PAGE = "https://github.com/Invented-Org/Mirror/actions/runs/"


class Checks(Scene):
    """The scene of a pull request with deliveries of its head's checks; the reader's rollup is written by `agree`."""

    def __init__(self, ops: Ops, writer: Database, owner: Database) -> None:
        super().__init__(ops, writer, owner)
        kinds = ("github.get_checks", "github.get_job_logs")
        self.asking = {
            kind: operation(ops, self.task, self.session, op_type, state="executing", finished=None)
            for kind, op_type in zip(KINDS, kinds, strict=True)
        }

    def send(self, *payloads: tuple[str, dict[str, Any]]) -> int:
        """Store the deliveries and project them with the checks; the last one's `seq`."""
        return self.deliver(*(Sent(event, payload) for event, payload in payloads))

    def deliver(self, *sent: Sent, at: datetime | None = None) -> int:
        seq = 0
        with self.writer.transaction():
            for item in sent:
                seq = stored(self.writer, item, at or self.now)
            while projector.project_one(self.writer, self.now, checks_on=True) is not None:
                pass
        self.relayed()
        return seq

    def relayed(self) -> None:
        """The reader has read every stored delivery."""
        self.write("UPDATE hub.github_delivery_relay SET seq = (SELECT max(seq) FROM hub.github_delivery_raw)")

    def agree(self, sha: str = HEAD) -> None:
        """The reader's row says what the mirror says."""
        found = ci.head_checks(self.writer, self.double.id, "invented-org", sha, self.now, enabled=True)
        state, counts = (found.state, found.counts) if found.state != ci.UNKNOWN else derive.rollup([])
        self.reader(ci=state, ci_counts=Jsonb(counts))

    def asks_for(self, change: dict[str, Any]) -> tuple[str, object]:
        return ("ref", change["ref"]) if "ref" in change else super().asks_for(change)

    def operation_of(self, kind: str) -> str:
        return self.asking["checks" if kind == "pull" else kind]

    def path(self, kind: str = "pull", **change: Any) -> str:
        kind = "checks" if kind == "pull" else kind  # the default of `Scene.read` and `Scene.reason`
        values = {"session": self.session, "operation": self.asking.get(kind), "number": NUMBER, **change}
        values.setdefault("right_age", 0)
        if "ref" in change and "number" not in change:
            del values["number"]
        query = "&".join(f"{key}={value}" for key, value in values.items() if value is not None and key != "name")
        tail = "checks" if kind == "checks" else "actions/runs"
        return f"/v1/device/github-mirror/{change.get('name', NAME)}/{tail}?{query}"


@pytest.fixture
def scene(ops: Ops, core_org: CoreOrg, writer: Database, owner: Database) -> Checks:
    core_org(ops.scene.org)
    return Checks(ops, writer, owner)


def flow(
    run_id: int, suite: int, *, conclusion: str | None = "success", attempt: int = 1
) -> tuple[str, dict[str, Any]]:
    action = "in_progress" if conclusion is None else "completed"
    payload = workflow_run(attempt, action, 5, conclusion=conclusion, run_id=run_id, suite=suite)
    payload["workflow_run"].update(name="CI", html_url=f"{PAGE}{run_id}")
    return ("workflow_run", payload)


def job(run_id: int, suite: int, conclusion: str | None, *, name: str = "unit") -> tuple[str, dict[str, Any]]:
    state = "in_progress" if conclusion is None else "completed"
    return ("check_run", run(run_id, state, 5, conclusion=conclusion, name=name, suite=suite, app=ACTIONS))


def test_the_checks_of_a_head_by_number_sha_and_branch(scene: Checks) -> None:
    scene.send(
        flow(900, 501, conclusion="failure"),
        job(11, 501, "failure"),
        job(12, 501, "success"),  # the re-run of the job in the same suite replaces it
        job(13, 501, None, name="lint"),
        ("status", status(21, "pending", 1)),
        ("status", status(22, "success", 2)),
    )
    scene.agree()
    answer = scene.read()
    assert answer.pop("as_of")
    assert answer == {
        "kept": True,
        "head_sha": HEAD,
        "check_runs": [
            {"name": "lint", "status": "in_progress", "conclusion": None},
            {"name": "unit", "status": "completed", "conclusion": "success"},
        ],
        "statuses": [{"context": "other/ci", "state": "success"}],
    }
    for ref in (HEAD, "feature"):
        assert scene.read(ref=ref)["check_runs"] == answer["check_runs"]
    # a branch the reader lists, by its name and by its tip
    assert scene.reason(ref="develop") == "incomplete"
    scene.write(
        "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha, ci, ci_counts, read_at)"
        " SELECT gen_random_uuid(), r.org_id, r.id, 'develop', now(), c.head_sha, c.ci, c.ci_counts, c.read_at"
        " FROM hub.core_repo r JOIN hub.core_pull c ON c.repo_id = r.id"
    )
    assert scene.read(ref="develop")["head_sha"] == HEAD
    scene.reader(state="closed")
    assert scene.read(ref=HEAD)["head_sha"] == HEAD
    assert scene.reason(ref="feature") == "incomplete"
    assert scene.reason() == "incomplete"


@pytest.mark.parametrize("app", [(778, "other-ci"), ACTIONS])
@pytest.mark.parametrize("conclusion", ["failure", None])
def test_a_run_another_app_passed_later_is_still_named_to_the_session(
    scene: Checks, conclusion: str | None, app: tuple[int, str]
) -> None:
    """Both witnesses say `success`, since their rollup knows no App; the device judges the rows it gets."""
    status = "completed" if conclusion else "in_progress"
    scene.send(
        *([flow(900, 501, conclusion=conclusion)] if app == ACTIONS else []),
        ("check_run", run(11, status, 5, conclusion=conclusion, name="unit", suite=501, app=app)),
        ("check_run", run(12, "completed", 5, conclusion="success", name="unit", suite=502)),
    )
    found = ci.head_checks(scene.writer, scene.double.id, "invented-org", HEAD, scene.now, enabled=True)
    assert (found.state, found.counts) == ("success", {"success": 1})
    scene.agree()
    named = scene.read()["check_runs"]
    assert sorted(str(one["conclusion"]) for one in named) == sorted([str(conclusion), "success"])
    assert merge.checks_state(named, []) == ("failure" if conclusion else "pending")


def test_a_branch_of_a_fork_is_no_branch_of_the_repository(scene: Checks) -> None:
    scene.send(("status", status(21, "success", 1)))
    scene.agree()
    assert scene.reason(ref="feature") is None
    scene.write("UPDATE hub.gh_pull SET head_repository_id = 8")
    assert scene.reason(ref="feature") == "incomplete"
    assert scene.reason(ref=HEAD) is None


def test_a_head_without_any_check(scene: Checks) -> None:
    assert scene.read() == {"kept": True, "head_sha": HEAD, "check_runs": [], "statuses": []}
    scene.reader(ci="success", ci_counts=Jsonb({"success": 1}))
    assert scene.reason() == "incomplete"  # the reader found a check the mirror never got
    scene.reader(ci="none", ci_counts=Jsonb({}), head_sha=NEXT_HEAD)
    assert scene.reason() == "incomplete"  # the mirror does not hold this head yet


def test_a_head_the_reader_may_not_name_yet(scene: Checks, monkeypatch: pytest.MonkeyPatch) -> None:
    last = scene.send(("status", status(21, "success", 1)))
    scene.agree()

    def unread(event: str, payload: dict[str, Any]) -> None:
        with scene.writer.transaction():
            stored(scene.writer, Sent(event, payload), scene.now)
            while projector.project_one(scene.writer, scene.now, checks_on=True) is not None:
                pass

    unread("status", status(22, "success", 1))
    scene.agree()
    assert scene.reason() is None  # moves no head
    unread("push", gh.push(scene.double, "refs/heads/feature", HEAD, NEXT_HEAD, scene.second))
    for change in ({}, {"ref": "feature"}):
        assert scene.reason(**change) == "projecting"
    assert scene.reason(ref=HEAD) is None  # the commit itself is named
    scene.relayed()
    assert scene.reason() is None
    scene.write("UPDATE hub.github_delivery_relay SET seq = %s", last)
    scene.write("DELETE FROM hub.gh_status WHERE id = 22")
    scene.agree()
    monkeypatch.setattr(sessionread, "AHEAD", 1)
    assert scene.reason() == "projecting"  # as many wait as are looked through


def test_workflow_runs_that_may_be_missing(scene: Checks) -> None:
    assert scene.reason() is None
    assert scene.reason("runs") == "incomplete"  # a run held for an approval has no check run
    scene.send(flow(900, 501), job(11, 501, "success"))
    scene.agree()
    assert scene.reason("runs") is None
    began = scene.writer.execute("SELECT created_at FROM hub.gh_workflow_run").fetchone()
    assert began is not None
    lost = (
        "INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at)"
        " VALUES ('app:1', %s, 'workflow_run', 0, 'failed', %s, now())"
    )
    scene.write(lost, "before", began[0] - timedelta(seconds=1))
    assert scene.reason("runs") is None
    scene.write(lost, "after", began[0])
    assert scene.reason("runs") == "incomplete"
    scene.write("DELETE FROM hub.gh_delivery_gap")
    assert scene.reason("runs") is None
    scene.write("UPDATE hub.gh_workflow_run SET created_at = NULL")
    assert scene.reason("runs") == "incomplete"


@pytest.mark.parametrize("event", ["check_run", "status", "workflow_run"])
def test_a_lost_delivery_of_the_checks(scene: Checks, event: str) -> None:
    """A check that runs again and whose delivery was lost: both witnesses still hold the old green result."""
    scene.send(flow(900, 501), job(11, 501, "success"))
    scene.agree()
    assert scene.reason() is None
    scene.write(
        "INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at)"
        " VALUES ('app:1', 'lost', %s, 0, 'failed', %s, now())",
        event,
        scene.now,
    )
    for kind in KINDS:
        assert scene.reason(kind) == "incomplete"
    scene.write("DELETE FROM hub.gh_check_run")
    scene.agree()
    assert scene.reason() == "incomplete"  # nor is the head answered as one without any check


@pytest.mark.parametrize("kind", KINDS)
def test_a_check_that_runs_again_is_not_answered_with_its_old_green_result(scene: Checks, kind: str) -> None:
    scene.send(flow(900, 501), job(11, 501, "success"), job(12, 501, "success", name="lint"))
    scene.agree()
    assert scene.reason(kind) is None
    scene.send(flow(900, 501, conclusion=None, attempt=2))  # the workflow runs again, its check runs come later
    scene.agree()
    assert scene.reason(kind) == "incomplete"
    scene.send(job(13, 501, None))
    scene.agree()
    assert scene.reason(kind) == "incomplete"  # one of its two check runs is still the one of the first attempt
    scene.send(job(13, 501, "success"), job(14, 501, "success", name="lint"), flow(900, 501, attempt=2))
    scene.agree()
    assert scene.reason(kind) is None
    scene.send(flow(901, 502, conclusion=None))  # another workflow began and none of its check runs is held
    scene.agree()
    assert scene.reason(kind) == "incomplete"
    scene.send(job(15, 502, None, name="build"))
    scene.agree()
    assert scene.reason(kind) is None


@pytest.mark.parametrize("kind", KINDS)
def test_only_with_the_right_and_for_the_registered_commit(scene: Checks, kind: str) -> None:
    scene.send(flow(900, 501), job(11, 501, "success"))
    scene.agree()
    assert scene.reason(kind, right_age=None) == "access"
    assert scene.reason(kind, right_age=sessionread.RIGHT_S + 1) == "access"
    scene.bind(scene.asking[kind], "ref", "feature")
    assert scene.reason(kind, bound=False, ref="feature") is None
    assert scene.reason(kind, bound=False, ref=HEAD) == "access"
    assert scene.reason(kind, bound=False) == "access"


@pytest.mark.parametrize("conclusion", [None, "success"])
def test_a_head_with_a_workflow_run_alone_is_read_from_github(scene: Checks, conclusion: str | None) -> None:
    """A workflow run arrives before its first check run. Neither witness counts it, so both say there is no check, but
    the commit is not without any: the checks were answered as none while the workflow had begun."""
    scene.send(flow(900, 501, conclusion=conclusion))
    for kind in KINDS:
        assert scene.reason(kind) == "incomplete"
    # with its first check run the rows answer again
    scene.send(job(11, 501, conclusion))
    scene.agree()
    assert [found["id"] for found in scene.read("runs")["runs"]] == [900]


def test_a_head_with_a_check_run_the_reader_misses_is_never_without_any(scene: Checks) -> None:
    last = scene.send(flow(900, 501), job(11, 501, "success"))
    for kind in KINDS:
        assert scene.read(kind) == {"kept": False, "reason": "projecting", "through": last}


def test_the_rows_of_another_commit_or_owner_keep_no_answer_back(scene: Checks) -> None:
    scene.send(flow(900, 501), ("status", status(21, "success", 1)))
    scene.write("UPDATE hub.gh_workflow_run SET head_sha = %s", NEXT_HEAD)
    scene.write("UPDATE hub.gh_status SET owner = 'other-org'")
    assert scene.read()["check_runs"] == []


def test_the_two_witnesses_must_agree(scene: Checks) -> None:
    last = scene.send(("status", status(21, "pending", 1)))
    assert scene.read() == {"kept": False, "reason": "projecting", "through": last}
    assert scene.reason(through=last) == "projecting"  # it stays: the device reads GitHub after its last question
    scene.agree()
    assert scene.reason() is None
    # a run whose workflow run was never delivered leaves the checks unknown
    scene.send(job(11, 501, "success"))
    assert scene.reason() == "not_current"


@pytest.mark.parametrize("context", sorted(derive.HUB_STATUSES))
@pytest.mark.parametrize("state", ["pending", "success", "failure"])
def test_the_hub_s_own_statuses_are_no_check(scene: Checks, state: str, context: str) -> None:
    """ADR-2915, ADR-1661: neither witness counts the hub's own statuses, so beside other checks they keep no answer
    back. Alone they are no answer: GitHub names them, and the rows of a head without a counted check are not read."""
    scene.send(("status", status(31, state, 1, context=context)))
    for kind in KINDS:
        assert scene.reason(kind) == "incomplete"
    scene.send(("status", status(32, "success", 2)))
    scene.reader(ci="success", ci_counts=Jsonb({"success": 1}))
    assert scene.read()["statuses"] == [  # newest first (`ci.HeadChecks`)
        {"context": "other/ci", "state": "success"},
        {"context": context, "state": state},
    ]


def test_a_check_run_that_only_shows_a_run_is_not_named_to_a_session(scene: Checks) -> None:
    """ADR-3794: a session waits for the checks of the head, and a shown run is none."""
    scene.send(("status", status(32, "success", 2)))
    scene.send(("check_run", run(77, "in_progress", 5, name="test", suite=9, app=(6080269, "dfx-agent"))))
    scene.reader(ci="success", ci_counts=Jsonb({"success": 1}))
    assert scene.read()["check_runs"] == []


def test_a_step_of_the_projector_between_the_reads(scene: Checks, monkeypatch: pytest.MonkeyPatch) -> None:
    last = scene.send(("status", status(21, "success", 1)))
    scene.agree()
    moved = ci.HeadChecks(ci.UNKNOWN, reasons=("moved",))
    monkeypatch.setattr(ci, "head_checks", lambda *_args, **_kwargs: moved)
    assert scene.read() == {"kept": False, "reason": "projecting", "through": last}


def test_the_runs_with_their_failed_jobs(scene: Checks, monkeypatch: pytest.MonkeyPatch) -> None:
    scene.send(
        flow(900, 501, conclusion="failure"),
        flow(901, 502),
        flow(902, 503, conclusion=None),
        job(11, 501, "failure"),
        job(12, 502, "skipped"),
        job(13, 503, None),
        job(14, 503, "timed_out", name="lint"),
    )
    scene.agree()
    answer = scene.read("runs")
    assert (answer["head_sha"], answer["total"]) == (HEAD, 3)
    entry = {"name": "CI", "event": "pull_request", "run_attempt": 1}
    assert answer["runs"] == [
        {**entry, "id": 902, "status": "in_progress", "conclusion": None, "html_url": PAGE + "902", "failed": True},
        {**entry, "id": 901, "status": "completed", "conclusion": "success", "html_url": PAGE + "901", "failed": False},
        {**entry, "id": 900, "status": "completed", "conclusion": "failure", "html_url": PAGE + "900", "failed": True},
    ]
    monkeypatch.setattr(sessionchecks, "RUNS_SHOWN", 1)
    answer = scene.read("runs", ref=HEAD)
    assert ([found["id"] for found in answer["runs"]], answer["total"]) == ([902], 3)
    scene.write("UPDATE hub.gh_workflow_run SET seq = NULL, source = 'read' WHERE id = 902")
    assert scene.reason("runs") == "incomplete"  # no delivery holds its name and page


@pytest.mark.parametrize("kind", KINDS)
def test_who_is_answered_and_when(scene: Checks, kind: str) -> None:
    other = KINDS[1 - KINDS.index(kind)]
    scene.send(flow(900, 501), job(11, 501, "success"))
    scene.agree()
    assert scene.reason(kind) is None
    assert scene.reason(kind, operation=scene.asking[other]) == "access"
    assert scene.reason(kind, session=new_id()) == "session"
    assert scene.reason(kind, name="invented-org/unknown") == "scope"
    scene.repository(reconciled_at=scene.now - timedelta(seconds=600))
    scene.reader(read_at=scene.now - timedelta(seconds=600))
    assert scene.reason(kind) == "not_current"


def test_only_a_write_that_changes_the_commit_s_checks_counts(scene: Checks) -> None:
    push = operation(scene.ops, scene.task, scene.session, "github.push", state="succeeded", finished=0)
    assert scene.reason(ref=HEAD) is None  # the pushed commit is the one the device names
    assert scene.reason(ref="feature") == "written"
    assert scene.reason() == "written"
    scene.write("UPDATE hub.operation SET type = 'github.rerun' WHERE id = %s", push)
    assert scene.reason(ref=HEAD) == "written"


def test_a_malformed_question(scene: Checks) -> None:
    for kind in KINDS:
        for change, pointers in (
            ({"number": None}, ["/ref", "/number"]),
            ({"number": 7, "ref": "x"}, ["/ref", "/number"]),
            ({"number": 0}, ["/ref", "/number"]),
            ({"ref": "x" * 201}, ["/ref"]),
            ({"operation": "x"}, ["/operation"]),
        ):
            found = scene.client.get(scene.path(kind, **change), extensions=NOT_CONTRACT)
            assert error(found)[0] == 400
            assert found.json()["detail"] == {"pointers": pointers}
        assert scene.client.get(scene.path(kind, name="-/x"), extensions=NOT_CONTRACT).status_code == 404


def test_two_runs_of_one_name_in_different_suites_both_count() -> None:
    def found(run_id: int, suite: int | None) -> ci.Run:
        return ci.Run(run_id, 1, "app", "unit", suite, "completed", "success")

    runs = [found(4, None), found(3, None), found(2, 7), found(1, 8)]
    assert sessionchecks.latest_runs(runs) == runs
    assert sessionchecks.latest_runs([*runs, found(0, 7)]) == runs
