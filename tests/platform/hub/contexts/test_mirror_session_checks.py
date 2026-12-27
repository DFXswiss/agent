"""The checks of a commit and its workflow runs a session's GitHub operation takes from the hub (ADR-2032 S9d and S9e,
`agent_hub.ghmirror.sessionchecks`) on a real PostgreSQL: by the number of a pull request, a full SHA and a branch name;
answered only while the mirror and the pull reader name the same state and counts, so a delivery one of them missed, a
commit neither holds and a re-run of the session's own task go to GitHub as before."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_hub.ghmirror import ci, projector, sessionchecks
from agent_hub.pulls import derive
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
        return seq

    def agree(self, sha: str = HEAD) -> None:
        """The reader's row says what the mirror says."""
        found = ci.head_checks(self.writer, self.double.id, "invented-org", sha, self.now, enabled=True)
        state, counts = (found.state, found.counts) if found.state != ci.UNKNOWN else derive.rollup([])
        self.reader(ci=state, ci_counts=Jsonb(counts))

    def path(self, kind: str = "pull", **change: Any) -> str:
        kind = "checks" if kind == "pull" else kind  # the default of `Scene.read` and `Scene.reason`
        values = {"session": self.session, "operation": self.asking.get(kind), "number": NUMBER, **change}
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
        "statuses": [{"context": "agent/hub", "state": "success"}],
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


def test_a_branch_of_a_fork_is_no_branch_of_the_repository(scene: Checks) -> None:
    scene.send(("status", status(21, "success", 1)))
    scene.agree()
    assert scene.reason(ref="feature") is None
    scene.write("UPDATE hub.gh_pull SET head_repository_id = 8")
    assert scene.reason(ref="feature") == "incomplete"
    assert scene.reason(ref=HEAD) is None


def test_a_head_without_any_check(scene: Checks) -> None:
    assert scene.read() == {"kept": True, "head_sha": HEAD, "check_runs": [], "statuses": []}
    assert scene.read("runs") == {"kept": True, "head_sha": HEAD, "total": 0, "runs": []}
    scene.reader(ci="success", ci_counts=Jsonb({"success": 1}))
    assert scene.reason() == "incomplete"  # the reader found a check the mirror never got
    scene.reader(ci="none", ci_counts=Jsonb({}), head_sha=NEXT_HEAD)
    assert scene.reason() == "incomplete"  # the mirror does not hold this head yet


@pytest.mark.parametrize("conclusion", [None, "success"])
def test_a_head_with_a_workflow_run_alone_is_read_from_github(scene: Checks, conclusion: str | None) -> None:
    """A workflow run arrives before its first check run. Neither witness counts it, so both say there is no check, but
    the commit is not without any: the answer was `total` 0 while GitHub names the run."""
    scene.send(flow(900, 501, conclusion=conclusion))
    for kind in KINDS:
        assert scene.reason(kind) == "incomplete"
    # with its first check run the rows answer again
    scene.send(job(11, 501, "success"))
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
    assert scene.read("runs")["total"] == 0


def test_the_two_witnesses_must_agree(scene: Checks) -> None:
    last = scene.send(("status", status(21, "pending", 1)))
    assert scene.read() == {"kept": False, "reason": "projecting", "through": last}
    assert scene.reason(through=last) == "projecting"  # it stays: the device reads GitHub after its last question
    scene.agree()
    assert scene.reason() is None
    # a run whose workflow run was never delivered leaves the checks unknown
    scene.send(job(11, 501, "success"))
    assert scene.reason() == "not_current"


@pytest.mark.parametrize("state", ["pending", "success", "failure"])
def test_the_hub_s_entry_of_the_light_checks_is_no_check(scene: Checks, state: str) -> None:
    """ADR-2915: neither witness counts `agent/light-checks`, so beside other checks it keeps no answer back. Alone it
    is no answer: GitHub names the entry, and the rows of a head without a counted check are not read."""
    scene.send(("status", status(31, state, 1, context=derive.LIGHT_STATUS)))
    for kind in KINDS:
        assert scene.reason(kind) == "incomplete"
    scene.send(("status", status(32, "success", 2)))
    scene.reader(ci="success", ci_counts=Jsonb({"success": 1}))
    assert scene.read()["statuses"] == [
        {"context": "agent/hub", "state": "success"},
        {"context": derive.LIGHT_STATUS, "state": state},
    ]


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
