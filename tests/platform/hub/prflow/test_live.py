"""U-HUB-prflow live (ADR-1661 step 5; `agent_hub.prflow.live`): the hub carries out its recorded GitHub writes.

The writer over the hub's write installation (`GitHubWriter`) is tested against a fake call for every kind of write;
the job's pass against a real PostgreSQL with a fake writer and a fake assessor: at most once per intent (claimed
before the call, never again after a failure behind it), revalidated against the reader's newest row and the
assessment of the head, refusals and errors recorded, nothing while the writer is unavailable or a switch is off, a
key another process holds left alone; the same pass under different organization permissions (`OrgWriters`), with
the cross-organization denials."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg import sql
from psycopg_pool import ConnectionPool

from agent_hub import features
from agent_hub.crypto.ids import uuid7
from agent_hub.prflow import jobs, live, store
from agent_hub.prflow.live import GitHubWriter, OrgWriters, Unconfigured, Write, WriteRefused, state_of
from agent_hub.prflow.plan import Assessment
from tests.platform.hub.conftest import FixedClock, HubDatabase

REPO = "invented-org/invented-core"
HEAD = "a" * 40
NEXT = "b" * 40
ORG = UUID("01930000-0000-7000-8000-000000000004")
OTHER_ORG = UUID("01930000-0000-7000-8000-000000000005")
RESTING_ORG = UUID("01930000-0000-7000-8000-000000000006")
"""Two more organizations: each organization's own writer decides where the hub writes for it."""
Pool = ConnectionPool[psycopg.Connection[Any]]


class Fake:
    """A call of the write installation that answers from a table and keeps every call."""

    def __init__(self, answers: Mapping[tuple[str, str], tuple[int, Any]] | None = None) -> None:
        self.answers = dict(answers or {})
        self.calls: list[tuple[str, str, Any]] = []

    def __call__(self, method: str, path: str, body: Mapping[str, Any] | None) -> tuple[int, Any]:
        self.calls.append((method, path, body))
        found = self.answers.get((method, path))
        return (200, {}) if found is None else found


def _write(kind: str, **detail: Any) -> Write:
    return Write(REPO, 7, "feature", HEAD, kind, detail, base="develop")


def _page(page: int) -> str:
    return f"/repos/{REPO}/actions/runs?head_sha={HEAD}&per_page=100&page={page}"


RUNS = _page(1)


def _posts(fake: Fake) -> list[str]:
    return [path for method, path, _ in fake.calls if method == "POST"]


@pytest.mark.parametrize(
    ("explanation", "state"),
    [
        ("merge_allowed", "success"),
        ("ready_allowed", "success"),
        ("release_needs_person", "success"),
        ("held:draft_hold:person", "failure"),
        ("review1_defects", "failure"),
        ("light_failed", "failure"),
        ("not_a_route_of_the_chain", "failure"),
        ("conflict", "failure"),
        ("review1_missing", "pending"),
        ("waits_for", "pending"),
        ("earlier_open", "pending"),
        ("assessment_pending", "pending"),
    ],
)
def test_the_status_state_of_an_explanation(explanation: str, state: str) -> None:
    assert state_of(explanation) == state


@pytest.mark.parametrize("explanation", ["review1_missing", "held:draft_hold:held", "merge_allowed"])
def test_a_status_is_posted_on_the_head_as_success_with_its_explanation(explanation: str) -> None:
    """Until part 6 retires the guard, every reader counts a commit status as a check: the hub posts `agent/hub` only
    as `success` and explains in the description, so it never holds a pull request."""
    fake = Fake()
    GitHubWriter(fake, {}).write(_write("status", description=explanation))
    assert fake.calls == [
        (
            "POST",
            f"/repos/{REPO}/statuses/{HEAD}",
            {"state": "success", "context": "agent/hub", "description": explanation},
        )
    ]


@pytest.mark.parametrize(
    ("kind", "mutation"), [("ready", "markPullRequestReadyForReview"), ("draft_hold", "convertPullRequestToDraft")]
)
def test_ready_and_draft_go_through_the_node_of_the_pull_request(kind: str, mutation: str) -> None:
    fake = Fake({("GET", f"/repos/{REPO}/pulls/7"): (200, {"node_id": "PR_node"})})
    GitHubWriter(fake, {}).write(_write(kind))
    assert fake.calls[1][1] == "/graphql"
    assert mutation in fake.calls[1][2]["query"]
    assert fake.calls[1][2]["variables"] == {"id": "PR_node"}


def test_a_pull_request_without_a_node_or_a_graphql_error_is_refused() -> None:
    with pytest.raises(WriteRefused, match="no_node_id"):
        GitHubWriter(Fake(), {}).write(_write("ready"))
    errors = Fake(
        {("GET", f"/repos/{REPO}/pulls/7"): (200, {"node_id": "PR_node"}), ("POST", "/graphql"): (200, {"errors": [1]})}
    )
    with pytest.raises(WriteRefused, match="graphql_error"):
        GitHubWriter(errors, {}).write(_write("ready"))


@pytest.mark.parametrize("kind", ["ci_rerun", "ci_recover"])
def test_the_agent_writer_refuses_preexisting_retry_intents(kind: str) -> None:
    fake = Fake()
    repo = "DFXswiss/Agent"
    writer = GitHubWriter(fake, {repo: ["platform-pr-check.yml"]})
    with pytest.raises(WriteRefused, match="manual_retry"):
        writer.write(dataclasses.replace(_write(kind), repo=repo))
    assert not fake.calls
    writer.write(dataclasses.replace(_write("ci_dispatch"), repo=repo))
    path = f"/repos/{repo}/actions/workflows/platform-pr-check.yml/dispatches"
    assert _posts(fake) == [path]
    # the one retry that is the hub's: the second start of a run that only its time limit ended (`plan.TIME_LIMIT`)
    limited = dataclasses.replace(_write(kind, reason="time_limit"), repo=repo)
    if kind == "ci_recover":
        writer.write(limited)
        assert _posts(fake) == [path, path]
    else:
        with pytest.raises(WriteRefused, match="manual_retry"):
            writer.write(limited)


@pytest.mark.parametrize("kind", ["ci_dispatch", "ci_recover", "ci_rerun"])
def test_no_workflow_of_a_repository_whose_light_checks_the_platform_runs_is_started(kind: str) -> None:
    """DFXswiss/backend (`light.PLATFORM`): its light checks are the CI controller's own, and no runner takes its
    GitHub jobs, so the writer starts or re-runs none of its workflows, also with a list of them and for an intent
    recorded before; it sends nothing."""
    fake = Fake()
    repo = "DFXswiss/Backend"
    writer = GitHubWriter(fake, {repo: ["api-pr.yaml"]})
    with pytest.raises(WriteRefused, match=f"^{live.PLATFORM_CI}$"):
        writer.write(dataclasses.replace(_write(kind), repo=repo))
    assert not fake.calls


def test_cancel_and_rerun_touch_only_the_runs_they_mean() -> None:
    runs = {
        "workflow_runs": [
            {"id": 1, "status": "in_progress"},
            {"id": 2, "status": "queued"},
            {"id": 3, "status": "completed", "conclusion": "failure", "path": ".github/workflows/pr-check.yml"},
            {"id": 4, "status": "completed", "conclusion": "success", "path": ".github/workflows/pr-check.yml"},
            {"id": 5, "status": "completed", "conclusion": "failure", "path": ".github/workflows/heavy-suite.yml"},
            {"id": 6, "status": "completed", "conclusion": "timed_out", "path": ".github/workflows/static.yml"},
            "not a run",
        ]
    }
    light = {REPO: ["pr-check.yml", "static.yml"]}
    fake = Fake({("GET", RUNS): (200, runs)})
    GitHubWriter(fake, {}).write(_write("ci_cancel"))
    assert _posts(fake) == [f"/repos/{REPO}/actions/runs/1/cancel", f"/repos/{REPO}/actions/runs/2/cancel"]
    # a re-run starts only the red light runs again, never a heavy suite (ADR-902)
    fake = Fake({("GET", RUNS): (200, runs)})
    GitHubWriter(fake, light).write(_write("ci_rerun"))
    assert _posts(fake) == [
        f"/repos/{REPO}/actions/runs/3/rerun-failed-jobs",
        f"/repos/{REPO}/actions/runs/6/rerun-failed-jobs",
    ]
    with pytest.raises(WriteRefused, match="no_light_workflows"):
        GitHubWriter(Fake({("GET", RUNS): (200, runs)}), {}).write(_write("ci_rerun"))
    answers: tuple[Any, ...] = ([], {"workflow_runs": None})
    for answer in answers:
        nothing = Fake({("GET", RUNS): (200, answer)})
        GitHubWriter(nothing, {}).write(_write("ci_cancel"))
        assert len(nothing.calls) == 1


def test_the_runs_of_a_head_are_read_page_by_page_up_to_the_bound() -> None:
    full = {"workflow_runs": [{"id": index, "status": "completed"} for index in range(100)]}
    last = {"workflow_runs": [{"id": 1000, "status": "queued"}]}
    fake = Fake({("GET", _page(1)): (200, full), ("GET", _page(2)): (200, last)})
    GitHubWriter(fake, {}).write(_write("ci_cancel"))
    assert [path for method, path, _ in fake.calls if method == "GET"] == [_page(1), _page(2)]
    assert _posts(fake) == [f"/repos/{REPO}/actions/runs/1000/cancel"]
    endless = Fake({("GET", _page(page)): (200, full) for page in range(1, live.RUN_PAGES + 2)})
    GitHubWriter(endless, {}).write(_write("ci_cancel"))
    assert len(endless.calls) == live.RUN_PAGES


def test_a_refusal_never_stops_the_other_runs_and_an_ended_run_is_done() -> None:
    runs = {"workflow_runs": [{"id": index, "status": "in_progress"} for index in (1, 2, 3, 4)]}
    cancel = f"/repos/{REPO}/actions/runs/{{}}/cancel"
    fake = Fake(
        {
            ("GET", RUNS): (200, runs),
            ("POST", cancel.format(1)): (409, {}),
            ("POST", cancel.format(2)): (403, {}),
            ("POST", cancel.format(3)): (500, {}),
        }
    )
    with pytest.raises(WriteRefused, match="github_403"):
        GitHubWriter(fake, {}).write(_write("ci_cancel"))
    assert _posts(fake) == [cancel.format(index) for index in (1, 2, 3, 4)]
    ended = Fake({("GET", RUNS): (200, runs), ("POST", cancel.format(1)): (409, {})})
    GitHubWriter(ended, {}).write(_write("ci_cancel"))  # a run that already ended needs nothing more
    files = {REPO: ["pr-check.yml", "static.yml"]}
    dispatch = f"/repos/{REPO}/actions/workflows/{{}}/dispatches"
    refusing = Fake({("POST", dispatch.format("pr-check.yml")): (422, {})})
    with pytest.raises(WriteRefused, match="github_422"):
        GitHubWriter(refusing, files).write(_write("ci_dispatch"))
    assert _posts(refusing) == [dispatch.format("pr-check.yml"), dispatch.format("static.yml")]


def _held_run(ident: int, **changes: Any) -> dict[str, Any]:
    """An initial `pull_request` run GitHub holds for the head and its branch."""
    run = {
        "id": ident,
        "head_sha": HEAD,
        "head_branch": "feature",
        "event": "pull_request",
        "run_attempt": 1,
        "status": "completed",
        "conclusion": "action_required",
        "path": ".github/workflows/heavy-suite.yml",
        "head_repository": {"full_name": "Fork-Owner/invented-core"},
        "created_at": "2026-12-19T10:00:00Z",
        "pull_requests": [{"number": 7, "head": {"sha": HEAD}, "base": {"sha": BASE}}],
    }
    return {**run, **changes}


BASE = "c" * 40
"""The base commit of the pull request the approvals read (`_approving`)."""
EVENTS = f"/repos/{REPO}/issues/7/events?per_page=100&page=1"


PULL = f"/repos/{REPO}/pulls/7"
SHARED = f"/repos/{REPO}/pulls?state=open&head=fork-owner:feature&per_page=100"
"""The open pull requests of the fork's branch (`GitHubWriter._fork`)."""


def _approving(runs: Any, **answers: tuple[int, Any]) -> Fake:
    """A call that answers the pull request of the fork at the head, the only open pull request of its branch, `runs`
    as the head's runs, and `answers` by path (a POST's path ends in `/approve`)."""
    pull = {
        "state": "open",
        "created_at": "2026-12-19T09:00:00Z",
        "base": {"sha": BASE, "ref": "develop"},
        "head": {"sha": HEAD, "ref": "feature", "repo": {"full_name": "fork-owner/invented-core"}},
    }
    table: dict[tuple[str, str], tuple[int, Any]] = {
        ("GET", PULL): (200, pull),
        ("GET", SHARED): (200, [{"number": 7}]),
        ("GET", RUNS): (200, runs),
    }
    for path, answer in answers.items():
        table[("POST" if path.endswith("approve") else "GET", f"/repos/{REPO}/{path.replace('_', '/')}")] = answer
    return Fake(table)


def test_an_approval_approves_only_the_initial_held_runs_of_this_pull_request_s_fork() -> None:
    """`ci_approve`: every held initial run of exactly the fork, head and branch, whatever its workflow, nothing else -
    neither a run of another fork with the same SHA and branch nor an attempt that is no integer 1."""
    runs = {
        "workflow_runs": [
            _held_run(1),
            _held_run(2, status="action_required", conclusion=None, path=".github/workflows/pr-check.yml"),
            _held_run(3, head_sha=NEXT),
            _held_run(4, head_branch="other"),
            _held_run(5, event="push"),
            _held_run(6, run_attempt=2),
            _held_run(7, conclusion="success"),
            _held_run(8, status="queued", conclusion=None),
            _held_run(9, head_repository={"full_name": "other-fork/invented-core"}),
            _held_run(10, head_repository=None),
            _held_run(11, run_attempt=True),
            "not a run",
        ]
    }
    fake = _approving(runs)
    GitHubWriter(fake, {}).write(_write("ci_approve", cycle="0"))  # needs no light workflows
    assert _posts(fake) == [f"/repos/{REPO}/actions/runs/1/approve", f"/repos/{REPO}/actions/runs/2/approve"]
    assert all(body is None for method, _, body in fake.calls if method == "POST")
    assert [path for method, path, _ in fake.calls if method == "GET"][:2] == [PULL, SHARED]
    nothing = _approving({"workflow_runs": []})
    GitHubWriter(nothing, {}).write(_write("ci_approve"))
    assert _posts(nothing) == []


@pytest.mark.parametrize(
    ("pull", "shared", "code"),
    [
        ({"state": "open", "head": {"sha": NEXT, "ref": "feature", "repo": {"full_name": "fork-owner/x"}}}, None,
         "head_moved"),
        ({"state": "open", "head": {"sha": HEAD, "ref": "other", "repo": {"full_name": "fork-owner/x"}}}, None,
         "head_moved"),
        ({"state": "closed", "head": {"sha": HEAD, "ref": "feature", "repo": {"full_name": "fork-owner/x"}}}, None,
         "head_moved"),
        ({"state": "open", "head": None}, None, "head_moved"),
        ([], None, "head_moved"),
        ({"state": "open", "head": {"sha": HEAD, "ref": "feature", "repo": None}}, None, "no_head_repo"),
        ({"state": "open", "head": {"sha": HEAD, "ref": "feature", "repo": {"full_name": "unnamed"}}}, None,
         "no_head_repo"),
        (None, [{"number": 7}, {"number": 9}], "head_shared"),
        (None, [{"number": 9}], "head_shared"),
        (None, [], "head_shared"),
        (None, {"message": "not a list"}, "head_shared"),
    ],
)  # fmt: skip
def test_an_approval_of_a_moved_head_or_a_shared_fork_branch_is_refused(pull: Any, shared: Any, code: str) -> None:
    """A pull request whose head moved, or a fork branch two open pull requests share: nothing is approved."""
    fake = _approving({"workflow_runs": [_held_run(1)]})
    if pull is not None:  # at the write's base, so only the head, the fork or the branch decides
        fake.answers[("GET", PULL)] = (200, {"base": {"sha": BASE, "ref": "develop"}, **pull} if pull else pull)
    if shared is not None:
        fake.answers[("GET", SHARED)] = (200, shared)
    with pytest.raises(WriteRefused, match=code):
        GitHubWriter(fake, {}).write(_write("ci_approve"))
    assert _posts(fake) == []


def test_an_approval_takes_only_runs_linked_to_this_pull_request_its_base_and_its_cycle() -> None:
    """The guard's `_foreign_or_ambiguous_pull_link` and `_belongs_to_pull`: a held run of the same fork branch and SHA
    that another (closed) pull request, another base or an earlier cycle made is never approved for this one."""
    link = {"number": 7, "head": {"sha": HEAD}, "base": {"sha": BASE}}
    runs = {
        "workflow_runs": [
            _held_run(1),
            _held_run(2, pull_requests=[{**link, "number": 6}]),  # another pull request
            _held_run(3, pull_requests=[{**link, "base": {"sha": "d" * 40}}]),  # another base
            _held_run(4, pull_requests=[{**link, "head": {"sha": NEXT}}]),
            _held_run(5, pull_requests=[link, {**link, "number": 6}]),  # ambiguous
            _held_run(6, pull_requests=["not a link"]),
            _held_run(7, pull_requests=[{**link, "head": None, "base": None}]),
            _held_run(8, pull_requests=None),
            _held_run(9, created_at="2026-12-19T08:59:59Z"),  # before the pull request
            _held_run(10, created_at="yesterday"),
            _held_run(11, created_at=None),
            _held_run(12, created_at="2026-12-19T10:00:00"),  # no zone
        ]
    }
    fake = _approving(runs)
    GitHubWriter(fake, {}).write(_write("ci_approve"))
    assert _posts(fake) == [f"/repos/{REPO}/actions/runs/1/approve"]
    assert EVENTS not in [path for _, path, _ in fake.calls]  # every run is linked: no events read
    # a pull request whose time or base does not read approves nothing
    for broken in ({"created_at": "soon"}, {"base": {"ref": "develop"}}):
        unread = _approving(runs)
        unread.answers[("GET", PULL)] = (200, {**unread.answers[("GET", PULL)][1], **broken})
        GitHubWriter(unread, {}).write(_write("ci_approve"))
        assert _posts(unread) == []


@pytest.mark.parametrize("base", [{"sha": BASE, "ref": "main"}, {"sha": BASE}, None])
def test_an_approval_of_a_pull_request_retargeted_since_its_assessment_is_refused(base: Any) -> None:
    """The facts were assessed for the base the write names (`Write.base`): a pull request retargeted without a push,
    to a base the guard may not enforce, approves nothing (`base_moved`)."""
    fake = _approving({"workflow_runs": [_held_run(1)]})
    fake.answers[("GET", PULL)] = (200, {**fake.answers[("GET", PULL)][1], "base": base})
    with pytest.raises(WriteRefused, match="base_moved"):
        GitHubWriter(fake, {}).write(_write("ci_approve"))
    assert _posts(fake) == []
    unassessed = _approving({"workflow_runs": [_held_run(1)]})
    with pytest.raises(WriteRefused, match="base_moved"):  # a write without its assessed base never approves
        GitHubWriter(unassessed, {}).write(dataclasses.replace(_write("ci_approve"), base=""))


def test_a_pass_records_the_approval_of_a_retargeted_pull_request_as_refused(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """End to end: the write carries the base of the reader's row (`develop`); GitHub's pull request names `main`."""
    repo = _seed(owner)
    key = _intent(owner, repo, "ci_approve", clock())
    fake = _approving({"workflow_runs": [_held_run(1)]})
    fake.answers[("GET", PULL)] = (200, {**fake.answers[("GET", PULL)][1], "base": {"sha": BASE, "ref": "main"}})
    assessor = Assessing(dataclasses.replace(ALLOWING, fork_approval_allowed=True))
    assert live.run_pass(hub_pool, clock(), _org(GitHubWriter(fake, {})), assessor) == {"refused:base_moved": 1}
    assert (_runs(owner), _posts(fake)) == ({key: "refused:base_moved"}, [])


@pytest.mark.parametrize(
    ("events", "approved"),
    [
        ([], True),
        ([{"event": "labeled", "created_at": "2026-12-19T11:00:00Z"}], True),
        ([{"event": "reopened", "created_at": "2026-12-19T09:30:00Z"}], True),  # before the run
        ([{"event": "reopened", "created_at": "2026-12-19T10:00:00Z"}], True),  # at the run's own time
        ([{"event": "reopened", "created_at": "2026-12-19T10:00:01Z"}], False),
        ([{"event": "base_ref_changed", "created_at": "2026-12-19T11:00:00Z"}], False),
        ([{"event": "base_ref_force_pushed", "created_at": "2026-12-19T11:00:00Z"}], False),
        ([{"event": "reopened", "created_at": "unread"}], False),
        (["not an event"], False),
        ({"message": "not a list"}, False),  # an answer out of form proves nothing, as the guard's read refuses it
        (None, False),
    ],
)
def test_a_run_without_links_counts_only_without_a_later_reopen_or_base_change(events: Any, approved: bool) -> None:
    """GitHub lists no pull request for a run of a private fork: with the fork branch's only open pull request (`_fork`)
    it belongs to this one unless the pull request was reopened or its base changed after the run was made."""
    fake = _approving({"workflow_runs": [_held_run(1, pull_requests=[]), _held_run(2, pull_requests=[])]})
    fake.answers[("GET", EVENTS)] = (200, events)
    GitHubWriter(fake, {}).write(_write("ci_approve"))
    expected = [f"/repos/{REPO}/actions/runs/{index}/approve" for index in (1, 2)] if approved else []
    assert _posts(fake) == expected
    assert [path for _, path, _ in fake.calls].count(EVENTS) == 1  # read once for every run without links


def test_the_events_of_a_pull_request_are_read_page_by_page_and_a_refused_read_refuses() -> None:
    full = [{"event": "labeled", "created_at": "2026-12-19T09:00:00Z"}] * 100
    later = [{"event": "reopened", "created_at": "2026-12-19T11:00:00Z"}]
    page = f"/repos/{REPO}/issues/7/events?per_page=100&page={{}}"
    fake = _approving({"workflow_runs": [_held_run(1, pull_requests=[])]})
    fake.answers[("GET", page.format(1))] = (200, full)
    fake.answers[("GET", page.format(2))] = (200, later)
    GitHubWriter(fake, {}).write(_write("ci_approve"))
    assert _posts(fake) == []  # the reopen on the second page counts
    # Review 2: every page within the bound full of other events, a reopen beyond it - the list may go on, so the run
    # without links is never approved (fail closed), and nothing past the bound is read
    renamed = [{"event": "renamed", "created_at": "2026-12-19T09:00:00Z"}] * 100
    endless = _approving({"workflow_runs": [_held_run(1, pull_requests=[])]})
    for number in range(1, live.RUN_PAGES + 1):
        endless.answers[("GET", page.format(number))] = (200, renamed)
    endless.answers[("GET", page.format(live.RUN_PAGES + 1))] = (200, later)
    GitHubWriter(endless, {}).write(_write("ci_approve"))
    assert _posts(endless) == []
    assert sum(1 for _, path, _ in endless.calls if "/events" in path) == live.RUN_PAGES
    # a last page within the bound that is not full ends the list: the run counts
    bounded = _approving({"workflow_runs": [_held_run(1, pull_requests=[])]})
    for number in range(1, live.RUN_PAGES):
        bounded.answers[("GET", page.format(number))] = (200, renamed)
    bounded.answers[("GET", page.format(live.RUN_PAGES))] = (200, renamed[:99])
    GitHubWriter(bounded, {}).write(_write("ci_approve"))
    assert _posts(bounded) == [f"/repos/{REPO}/actions/runs/1/approve"]
    refused = _approving({"workflow_runs": [_held_run(1, pull_requests=[])]})
    refused.answers[("GET", EVENTS)] = (502, {})
    with pytest.raises(WriteRefused, match="github_502"):
        GitHubWriter(refused, {}).write(_write("ci_approve"))
    assert _posts(refused) == []


def test_an_approval_goes_on_past_a_refusal_and_takes_an_ended_or_released_run_as_done() -> None:
    runs = {"workflow_runs": [_held_run(index) for index in (1, 2, 3)]}
    approve = f"/repos/{REPO}/actions/runs/{{}}/approve"
    refusing = _approving(runs, actions_runs_1_approve=(500, {}))
    with pytest.raises(WriteRefused, match="github_500"):
        GitHubWriter(refusing, {}).write(_write("ci_approve"))
    assert _posts(refusing) == [approve.format(index) for index in (1, 2, 3)]
    ended = _approving(runs, actions_runs_2_approve=(409, {}))
    GitHubWriter(ended, {}).write(_write("ci_approve"))
    assert _posts(ended) == [approve.format(index) for index in (1, 2, 3)]
    # next to the approval gate: GitHub answers `403` to a run another approver released; read again, it is done
    released = _approving(
        runs,
        actions_runs_1_approve=(403, {}),
        actions_runs_1=(200, _held_run(1, status="in_progress", conclusion=None)),
    )
    GitHubWriter(released, {}).write(_write("ci_approve"))
    assert (("GET", f"/repos/{REPO}/actions/runs/1", None)) in released.calls
    # a `403` for a run that still waits, that does not read or reads as another run stays a refusal
    for again in ((200, _held_run(1)), (404, {}), (200, _held_run(5, status="in_progress")), (200, ["no run"])):
        still = _approving(runs, actions_runs_1_approve=(403, {}), actions_runs_1=again)
        with pytest.raises(WriteRefused, match="github_403"):
            GitHubWriter(still, {}).write(_write("ci_approve"))
        assert _posts(still) == [approve.format(index) for index in (1, 2, 3)]
    unread = _approving(runs)
    unread.answers[("GET", RUNS)] = (502, {})
    with pytest.raises(WriteRefused, match="github_502"):
        GitHubWriter(unread, {}).write(_write("ci_approve"))


@pytest.mark.parametrize("kind", ["ci_dispatch", "ci_recover"])
def test_a_dispatch_starts_the_named_light_workflows_for_the_head(kind: str) -> None:
    fake = Fake()
    GitHubWriter(fake, {"Invented-Org/Invented-Core": ["pr-check.yml", "static.yml"]}).write(_write(kind))
    body = {"ref": "feature", "inputs": {"head": HEAD, "pr": "7"}}
    assert fake.calls == [
        ("POST", f"/repos/{REPO}/actions/workflows/pr-check.yml/dispatches", body),
        ("POST", f"/repos/{REPO}/actions/workflows/static.yml/dispatches", body),
    ]
    with pytest.raises(WriteRefused, match="no_light_workflows"):
        GitHubWriter(Fake(), {}).write(_write(kind))


def test_a_refusal_of_github_and_an_unknown_kind_are_refused() -> None:
    refusing = Fake({("POST", f"/repos/{REPO}/statuses/{HEAD}"): (403, {})})
    with pytest.raises(WriteRefused, match="github_403"):
        GitHubWriter(refusing, {}).write(_write("status", description="x"))
    with pytest.raises(WriteRefused, match="unknown_kind"):
        GitHubWriter(Fake(), {}).write(_write("merge_request"))
    assert GitHubWriter(Fake(), {}).available()


def test_the_shipped_writer_writes_for_no_organization() -> None:
    """Access is each organization's decision: until the hub's start registers an organization's writer, the shipped
    writer writes for none, in every environment."""
    writer = live.WRITER[0]
    assert isinstance(writer, OrgWriters)
    assert not writer.available()
    assert writer.writer_of(ORG) is None
    with pytest.raises(WriteRefused, match="org_not_authorized"):
        writer.write(dataclasses.replace(_write("status"), org=ORG))
    with pytest.raises(WriteRefused, match="unconfigured"):
        Unconfigured().write(_write("status"))
    assert not Unconfigured().available()


def test_a_write_goes_only_to_the_writer_of_its_own_organization() -> None:
    ours, theirs, resting = Recording(), Recording(), Unconfigured()
    writers = OrgWriters({ORG: ours, OTHER_ORG: theirs, RESTING_ORG: resting})
    writers.write(dataclasses.replace(_write("status"), org=ORG))
    assert (len(ours.writes), theirs.writes) == (1, [])
    # no organization, an unknown one and one whose writer is not available are refused before any call
    for org in (None, UUID(int=1), RESTING_ORG):
        with pytest.raises(WriteRefused, match="org_not_authorized"):
            writers.write(dataclasses.replace(_write("status"), org=org))
    assert (len(ours.writes), theirs.writes) == (1, [])
    assert [writers.writer_of(org) for org in (ORG, OTHER_ORG, RESTING_ORG)] == [ours, theirs, None]


class Recording:
    """A fake writer that keeps every write and refuses or fails by kind; `then` runs after each write it kept."""

    def __init__(self, refuse: str = "", fail: str = "", then: Any = None) -> None:
        self.writes: list[Write] = []
        self.refuse = refuse
        self.fail = fail
        self.then = then

    def available(self) -> bool:
        return True

    def write(self, write: Write) -> None:
        if write.kind == self.refuse:
            raise WriteRefused("not_now")
        if write.kind == self.fail:
            raise RuntimeError("the call broke")
        self.writes.append(write)
        if self.then is not None:
            self.then()


ALLOWING = Assessment(
    head_sha=HEAD,
    review1="clean",
    review2="clean",
    light="missing",
    ready_allowed=True,
    merge_allowed=False,
    holds=("draft_hold:held",),
)
"""An assessment that allows every write decided on it except a re-run (`light` is `missing`)."""


class Assessing:
    """A fake assessor that answers `assessment` (for the head it names, or for the pull request's head) or fails."""

    def __init__(self, assessment: Assessment | None = ALLOWING, *, own_head: bool = True, fail: bool = False) -> None:
        self.assessment = assessment
        self.own_head = own_head
        self.fail = fail
        self.asked = 0

    def assess(self, connection: Any, pull: store.Pull) -> Assessment | None:
        self.asked += 1
        if self.fail:
            connection.execute("SELECT 1 / 0")
        if self.assessment is None or not self.own_head:
            return self.assessment
        return dataclasses.replace(self.assessment, head_sha=pull.view.head_sha)


def _seed(
    owner: psycopg.Connection[Any], *, state: str = "open", head: str = HEAD, name: str = REPO, org: UUID = ORG
) -> UUID:
    repo = UUID(str(uuid7()))
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, %s, now(), 'ok', 60, false)",
        (repo, org, name),
    )
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, 7,"
        " 'Invented change', 'dev-one', true, %s, 'develop', 'feature', %s, now(), now(), 'draft', true, false,"
        " false, now(), 'reconcile')",
        (uuid7(), org, repo, state, head),
    )
    return repo


def _intent(
    owner: psycopg.Connection[Any],
    repo: UUID,
    kind: str,
    at: datetime,
    *,
    head: str = HEAD,
    mode: str = "live",
    org: UUID = ORG,
    reason: str | None = None,
) -> str:
    key = UUID(str(uuid7())).hex * 2
    detail = {"description": "review1_missing", **({} if reason is None else {"reason": reason})}
    owner.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail,"
        " recorded_at) VALUES (%s, %s, %s, 7, %s, %s, %s, %s, %s, %s)",
        (uuid7(), org, repo, head, kind, key, mode, json.dumps(detail), at),
    )
    return key


def _runs(owner: psycopg.Connection[Any]) -> dict[str, str]:
    """The outcome of every intent that has one."""
    rows = owner.execute("SELECT key, outcome FROM hub.core_pull_intent_run WHERE outcome <> 'claimed'")
    return {str(row[0]): str(row[1]) for row in rows}


def _org(writer: live.Writer) -> OrgWriters:
    """`writer` as the registered writer of `ORG`, the organization of every seeded pull request."""
    return OrgWriters({ORG: writer})


def _claims(owner: psycopg.Connection[Any]) -> set[str]:
    rows = owner.execute("SELECT key FROM hub.core_pull_intent_run WHERE outcome = 'claimed'")
    return {str(row[0]) for row in rows}


def test_a_pass_carries_out_each_write_once(hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock) -> None:
    repo = _seed(owner)
    status = _intent(owner, repo, "status", clock())
    ready = _intent(owner, repo, "ready", clock())
    review = _intent(owner, repo, "review_1", clock())
    old = _intent(owner, repo, "status", clock() - live.LIVE_WINDOW - timedelta(minutes=1))
    shadow = _intent(owner, repo, "status", clock(), mode="shadow")
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing()) == {"done": 2}
    assert sorted(write.kind for write in writer.writes) == ["ready", "status"]
    assert _runs(owner) == {status: "done", ready: "done"}
    assert _claims(owner) == {status, ready}  # each claimed before its call
    assert review not in _runs(owner)
    assert old not in _runs(owner)
    assert shadow not in _runs(owner)
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing()) == {}
    assert len(writer.writes) == 2


def test_a_write_whose_outcome_could_not_be_recorded_is_never_written_again(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, migrated_db: HubDatabase
) -> None:
    """The GitHub call happened, then the transaction of its outcome failed (the database refused the insert): the
    claim committed before the call keeps the write from being repeated by every later pass of the window, and counts
    as carried out at its time."""
    repo = _seed(owner)
    key = _intent(owner, repo, "ci_dispatch", clock())
    table = sql.SQL("hub.core_pull_intent_run")
    role = sql.Identifier(migrated_db.writer_role)

    def refuse_the_outcome() -> None:
        owner.execute(sql.SQL("REVOKE INSERT ON {} FROM {}").format(table, role))

    writer = Recording(then=refuse_the_outcome)
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing()) == {"error": 1}
    assert [write.kind for write in writer.writes] == ["ci_dispatch"]
    assert (_claims(owner), _runs(owner)) == ({key}, {})
    owner.execute(sql.SQL("GRANT INSERT ON {} TO {}").format(table, role))
    writer.then = None
    for later in (clock(), clock() + timedelta(seconds=30), clock() + live.LIVE_WINDOW - timedelta(seconds=1)):
        assert live.run_pass(hub_pool, later, _org(writer), Assessing()) == {}
    assert len(writer.writes) == 1
    pull = store.read_pull(owner, repo, 7)
    assert pull is not None
    assert store.read_done(owner, pull, clock()).dispatched_at == clock()


def test_a_moved_or_closed_pull_request_makes_its_writes_stale_but_cancels_its_old_head(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _seed(owner, head=NEXT)
    status = _intent(owner, repo, "status", clock())
    cancel = _intent(owner, repo, "ci_cancel", clock())
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing()) == {"done": 1, "stale": 1}
    assert _runs(owner) == {status: "stale", cancel: "done"}
    assert _claims(owner) == {cancel}  # a stale intent is recorded without a claim
    closed = _seed(owner, state="closed", name="invented-org/closed")
    ready = _intent(owner, closed, "ready", clock())
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing()) == {"stale": 1}
    assert _runs(owner)[ready] == "stale"


def test_a_cancellation_of_the_head_the_open_pull_request_is_at_is_stale(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """A `ci_cancel` made for a head the pull request left never cancels the runs once the branch is back at it."""
    repo = _seed(owner)
    cancel = _intent(owner, repo, "ci_cancel", clock())
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing()) == {"stale": 1}
    assert (_runs(owner), writer.writes) == ({cancel: "stale"}, [])


@pytest.mark.parametrize(
    ("kind", "refusing"),
    [
        ("ready", dataclasses.replace(ALLOWING, ready_allowed=False)),
        ("draft_hold", dataclasses.replace(ALLOWING, holds=())),
        ("ci_dispatch", dataclasses.replace(ALLOWING, review1="defects")),
        ("ci_dispatch", dataclasses.replace(ALLOWING, light="pending")),
        ("ci_recover", dataclasses.replace(ALLOWING, review1="defects")),
        ("ci_recover", dataclasses.replace(ALLOWING, light="passed")),
        ("ci_rerun", ALLOWING),
        ("ci_approve", ALLOWING),
    ],
)
def test_a_write_the_assessment_no_longer_allows_is_stale(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, kind: str, refusing: Assessment
) -> None:
    """The assessment moved since the plan (a person held the head, the light checks came, a re-run turned green):
    the write it was decided on is not made."""
    repo = _seed(owner)
    key = _intent(owner, repo, kind, clock())
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing(refusing)) == {"stale": 1}
    assert (_runs(owner), writer.writes) == ({key: "stale"}, [])


def test_a_rerun_the_assessment_still_allows_is_written(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _seed(owner)
    key = _intent(owner, repo, "ci_rerun", clock())
    writer = Recording()
    assessor = Assessing(dataclasses.replace(ALLOWING, light="failed"))
    assert live.run_pass(hub_pool, clock(), _org(writer), assessor) == {"done": 1}
    assert (_runs(owner), [write.kind for write in writer.writes]) == ({key: "done"}, ["ci_rerun"])


def test_an_approval_the_assessment_still_allows_is_written(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """A `ci_approve` is rechecked on the fresh assessment right before the approval: `fork_approval_allowed`."""
    repo = _seed(owner)
    key = _intent(owner, repo, "ci_approve", clock())
    writer = Recording()
    assessor = Assessing(dataclasses.replace(ALLOWING, fork_approval_allowed=True))
    assert live.run_pass(hub_pool, clock(), _org(writer), assessor) == {"done": 1}
    assert (_runs(owner), [write.kind for write in writer.writes]) == ({key: "done"}, ["ci_approve"])
    assert assessor.asked == 1
    assert writer.writes[0].base == "develop"  # the base of the reader's row the assessment was made for


def test_a_recovery_the_assessment_still_allows_is_written(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """A `ci_recover` is rechecked like the dispatch it repeats: a clean Review 1 and still no light check run."""
    repo = _seed(owner)
    key = _intent(owner, repo, "ci_recover", clock())
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing()) == {"done": 1}
    assert (_runs(owner), [write.kind for write in writer.writes]) == ({key: "done"}, ["ci_recover"])


LIMITED = dataclasses.replace(ALLOWING, light="failed", light_timed_out=True)


@pytest.mark.parametrize(("assessment", "sent"), [(LIMITED, "time_limit"), (ALLOWING, None)], ids=["limited", "lost"])
def test_the_second_start_after_a_time_limit_and_the_recovery_of_a_lost_start_never_both_go_out(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, assessment: Assessment, sent: str | None
) -> None:
    """Both wait for one head: each is written only for its own reason, so the head gets exactly one start."""
    repo = _seed(owner)
    keys = {reason: _intent(owner, repo, "ci_recover", clock(), reason=reason) for reason in (None, "time_limit")}
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing(assessment)) == {"done": 1, "stale": 1}
    assert [write.detail.get("reason") for write in writer.writes] == [sent]
    assert _runs(owner) == {key: "done" if reason == sent else "stale" for reason, key in keys.items()}


def test_only_a_light_run_its_time_limit_ended_after_a_clean_review_1_is_started_once_more() -> None:
    assert live._time_limited(LIMITED)
    assert not live._time_limited(dataclasses.replace(LIMITED, light_timed_out=False))
    assert not live._time_limited(dataclasses.replace(LIMITED, review1="defects"))
    assert not live._time_limited(dataclasses.replace(LIMITED, light="pending"))


@pytest.mark.parametrize(
    "assessor",
    [Assessing(None), Assessing(dataclasses.replace(ALLOWING, head_sha=NEXT), own_head=False), Assessing(fail=True)],
    ids=["no_assessment", "another_head", "assessor_failed"],
)
def test_without_an_assessment_of_the_head_a_write_waits_for_the_next_pass(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, assessor: Assessing
) -> None:
    """A write decided on the assessment is never given up because the hub had none at that moment: nothing is
    recorded, the next pass tries it again, and with an assessment that allows it, it is written."""
    repo = _seed(owner)
    ready = _intent(owner, repo, "ready", clock())
    status = _intent(owner, repo, "status", clock())
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), assessor) == {"deferred": 1, "done": 1}
    assert (_runs(owner), _claims(owner)) == ({status: "done"}, {status})
    assert assessor.asked == 1  # the status needs no assessment
    assert live.run_pass(hub_pool, clock() + timedelta(seconds=30), _org(writer), assessor) == {"deferred": 1}
    assert live.run_pass(hub_pool, clock() + timedelta(seconds=60), _org(writer), Assessing()) == {"done": 1}
    assert _runs(owner) == {status: "done", ready: "done"}
    assert [write.kind for write in writer.writes] == ["status", "ready"]


def test_deferred_intents_never_starve_a_newer_write_of_the_same_pass(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """A full page of `ready` intents without an assessment (a reader throttled for the whole repository) is read past
    in the same pass: the newer cancellation behind it is written at once."""
    repo = _seed(owner, head=NEXT)
    for minutes in range(live.LIVE_LIMIT):
        _intent(owner, repo, "ready", clock() - timedelta(minutes=50) + timedelta(seconds=minutes), head=NEXT)
    cancel = _intent(owner, repo, "ci_cancel", clock())
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing(None)) == {"deferred": live.LIVE_LIMIT, "done": 1}
    assert (_runs(owner), [write.kind for write in writer.writes]) == ({cancel: "done"}, ["ci_cancel"])


def test_a_pass_ends_after_its_limit_of_outcomes_or_of_pages(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _seed(owner)
    statuses = [_intent(owner, repo, "status", clock() - timedelta(seconds=10 - n)) for n in range(3)]
    monkeypatch.setattr(live, "LIVE_LIMIT", 2)
    writer = Recording()
    # a full page that got its outcomes ends the pass; the rest is the next pass's
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing()) == {"done": 2}
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing()) == {"done": 1}
    assert set(_runs(owner)) == set(statuses)
    # pages of deferred intents end after `PAGES`
    for n in range(3):
        _intent(owner, repo, "ready", clock() - timedelta(seconds=5 - n))
    monkeypatch.setattr(live, "LIVE_LIMIT", 1)
    monkeypatch.setattr(live, "PAGES", 2)
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing(None)) == {"deferred": 2}


def test_a_write_deferred_until_its_window_ends_is_never_written(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _seed(owner)
    ready = _intent(owner, repo, "ready", clock())
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing(None)) == {"deferred": 1}
    late = clock() + live.LIVE_WINDOW + timedelta(seconds=1)
    assert live.run_pass(hub_pool, late, _org(writer), Assessing()) == {}
    assert (_runs(owner), writer.writes) == ({}, [])
    pull = store.read_pull(owner, repo, 7)
    assert pull is not None
    # it never ran, so it counts from its record, as a write that did not happen
    assert store.read_done(owner, pull, late).keys == frozenset({ready})


def test_a_write_of_a_repository_no_longer_listed_or_coordinated_is_stale(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    unlisted = _seed(owner)
    owner.execute("UPDATE hub.core_repo SET unlisted_at = now() WHERE id = %s", (unlisted,))
    first = _intent(owner, unlisted, "status", clock())
    uncoordinated = _seed(owner, name="invented-org/uncoordinated")
    owner.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", (uncoordinated,))
    second = _intent(owner, uncoordinated, "status", clock())
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing()) == {"stale": 2}
    assert (_runs(owner), writer.writes) == ({first: "stale", second: "stale"}, [])


def test_a_write_another_process_claimed_after_the_pending_read_is_not_written_again(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _seed(owner)
    key = _intent(owner, repo, "status", clock())
    taken = live._claim

    def other_process_first(connection: Any, row: Any, now: Any, assessor: Any) -> Any:
        owner.execute(
            "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at)"
            " VALUES (%s, %s, %s, 'claimed', now())",
            (uuid7(), ORG, key),
        )
        return taken(connection, row, now, assessor)

    monkeypatch.setattr(live, "_claim", other_process_first)
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer), Assessing()) == {"locked": 1}
    assert (_claims(owner), _runs(owner), writer.writes) == ({key}, {}, [])


def test_a_refusal_of_github_is_recorded_once_with_its_status(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _seed(owner)
    key = _intent(owner, repo, "status", clock())
    refusing = Fake({("POST", f"/repos/{REPO}/statuses/{HEAD}"): (403, {})})
    assert live.run_pass(hub_pool, clock(), _org(GitHubWriter(refusing, {}))) == {"refused:github_403": 1}
    assert _runs(owner) == {key: "refused:github_403"}
    assert live.run_pass(hub_pool, clock(), _org(GitHubWriter(refusing, {}))) == {}
    assert len(refusing.calls) == 1


def test_a_refusal_and_an_error_are_recorded_and_the_pass_goes_on(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _seed(owner)
    refused = _intent(owner, repo, "ready", clock())
    failed = _intent(owner, repo, "ci_rerun", clock())
    done = _intent(owner, repo, "status", clock())
    assessor = Assessing(dataclasses.replace(ALLOWING, light="failed"))
    assert live.run_pass(hub_pool, clock(), _org(Recording(refuse="ready", fail="ci_rerun")), assessor) == {
        "done": 1,
        "failed": 1,
        "refused:not_now": 1,
    }
    assert _runs(owner) == {refused: "refused:not_now", failed: "failed", done: "done"}


def test_an_unknown_pull_request_makes_its_write_stale(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _seed(owner)
    key = _intent(owner, repo, "status", clock())
    owner.execute("UPDATE hub.core_pull SET number = 8 WHERE repo_id = %s", (repo,))
    assert live.run_pass(hub_pool, clock(), _org(Recording()), Assessing()) == {"stale": 1}
    assert _runs(owner) == {key: "stale"}


def test_a_key_another_process_holds_is_left_alone(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, migrated_db: HubDatabase
) -> None:
    repo = _seed(owner)
    key = _intent(owner, repo, "status", clock())
    with migrated_db.connect(migrated_db.owner_role) as other, other.transaction():
        other.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (live.LOCK, key))
        assert live.run_pass(hub_pool, clock(), _org(Recording()), Assessing()) == {"locked": 1}
    assert (_claims(owner), _runs(owner)) == (set(), {})


def test_nothing_runs_without_a_writer_or_with_a_switch_off(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _seed(owner)
    _intent(owner, repo, "status", clock())
    ready = _intent(owner, repo, "ready", clock())
    assert live.run_pass(hub_pool, clock(), _org(Unconfigured())) == {}
    # a single writer that is no `OrgWriters` writes for no organization, however available it is
    assert live.run_pass(hub_pool, clock(), Recording(), Assessing()) == {}  # type: ignore[arg-type]
    assert _runs(owner) == {}
    writer = Recording()
    monkeypatch.setattr(live, "WRITER", [_org(writer)])
    assessor = Assessing()
    monkeypatch.setattr(jobs, "ASSESSOR", [assessor])
    for switches in (
        features.Switches("dev", frozenset({features.HUB_PR_ORCHESTRATION})),
        features.Switches("dev", frozenset({features.HUB_PR_LIVE})),
    ):
        context = SimpleNamespace(pool=hub_pool, clock=clock, config=SimpleNamespace(features=switches))
        assert live.sweep(context) == {}
    assert writer.writes == []
    # the environment decides nothing: the writer the hub's start registered does (the owner's clarification of
    # 2026-12-19), so a hub of DEV with a writer of its own isolated organization works like any other
    both = features.Switches("dev", frozenset({features.HUB_PR_ORCHESTRATION, features.HUB_PR_LIVE}))
    context = SimpleNamespace(pool=hub_pool, clock=clock, config=SimpleNamespace(features=both))
    assert live.sweep(context) == {"done": 2}  # the job asks the shadow job's assessor
    assert (assessor.asked, _runs(owner)[ready]) == (1, "done")


@pytest.mark.parametrize(
    ("authorized", "outcomes"),
    [
        (frozenset(), {}),
        (frozenset({ORG}), {"done": 1, "refused:org_not_authorized": 1}),
        (frozenset({OTHER_ORG}), {"done": 1, "refused:org_not_authorized": 1}),
        (frozenset({ORG, OTHER_ORG}), {"done": 2}),
    ],
)
def test_the_same_pass_writes_for_exactly_the_organizations_with_a_writer(
    hub_pool: Pool,
    owner: psycopg.Connection[Any],
    clock: FixedClock,
    authorized: frozenset[UUID],
    outcomes: dict[str, int],
) -> None:
    """The same code under different organization permissions: each organization's intents are written only through
    its own writer, and an organization without one is refused, never written through another organization's."""
    ours = _seed(owner)
    theirs = _seed(owner, name="invented-org/invented-other", org=OTHER_ORG)
    keys = {
        ORG: _intent(owner, ours, "status", clock()),
        OTHER_ORG: _intent(owner, theirs, "status", clock(), org=OTHER_ORG),
    }
    recording = {org: Recording() for org in (ORG, OTHER_ORG)}
    writers = OrgWriters({org: recording[org] for org in authorized})
    assert live.run_pass(hub_pool, clock(), writers, Assessing()) == outcomes
    for org, writer in recording.items():
        assert [(write.org, write.repo) for write in writer.writes] == (
            [(org, REPO if org == ORG else "invented-org/invented-other")] if org in authorized else []
        )
    expected = {keys[org]: "done" if org in authorized else "refused:org_not_authorized" for org in keys}
    assert _runs(owner) == (expected if authorized else {})


def test_an_intent_for_a_repository_of_another_organization_is_never_written(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """Cross-organization denial: an intent recorded for one organization whose repository belongs to another is
    refused before any writer is asked, even when both organizations have a writer."""
    theirs = _seed(owner, name="invented-org/invented-other", org=OTHER_ORG)
    key = _intent(owner, theirs, "status", clock())  # recorded for ORG
    ours, others = Recording(), Recording()
    writers = OrgWriters({ORG: ours, OTHER_ORG: others})
    assert live.run_pass(hub_pool, clock(), writers, Assessing()) == {live.FOREIGN: 1}
    assert (ours.writes, others.writes, _runs(owner)) == ([], [], {key: live.FOREIGN})
    assert _claims(owner) == set()


def test_the_shipped_assessor_of_a_pass_is_the_hub_s_own_facts(
    hub_pool: Pool, owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    """Without facts of the head the hub's own assessor answers nothing, so a Ready waits and is not written."""
    repo = _seed(owner)
    _intent(owner, repo, "ready", clock())
    writer = Recording()
    assert live.run_pass(hub_pool, clock(), _org(writer)) == {"deferred": 1}
    assert (_runs(owner), writer.writes) == ({}, [])


def test_the_run_table_refuses_rows_out_of_form_and_a_second_outcome(owner: psycopg.Connection[Any]) -> None:
    insert = "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, now())"
    for outcome in ("claimed", "refused:github_422"):
        owner.execute(insert, (uuid7(), ORG, "d" * 64, outcome))
    for key, outcome in (("x" * 64, "done"), ("c" * 64, "refused:Not-Now"), ("c" * 64, "maybe")):
        with pytest.raises(psycopg.errors.CheckViolation):
            owner.execute(insert, (uuid7(), ORG, key, outcome))
    # one claim and one outcome per key at most
    for outcome in ("claimed", "done"):
        with pytest.raises(psycopg.errors.UniqueViolation):
            owner.execute(insert, (uuid7(), ORG, "d" * 64, outcome))
