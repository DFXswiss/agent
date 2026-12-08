"""`scripts/review_hold.py` (ADR-823, amending ADR-692): the heavy pull request CI of this repository starts only when
the pull request carries the label `CI`, is ready for review, or has the defect-free Review 1 comment of its head.

The gate and the release decide with the guard's own `first_review_on_head_at` through the guard's real GitHub client
(`agent_cli.a38_guard.GitHubApi`) against a mocked GitHub: besides the label and ready for review, only the accepted
first-run comment of the pull request's author that names exactly the current head releases a run, and it sets the
label. The workflows are read as they are committed and their jobs are played through GitHub's `needs`/`if` rules for
a held, a released, an undecided and a push run; the held state is then fed to the guard's real lifecycle check
(`agent_cli.pr_lifecycle.ci_state`) with this repository's `.github/pr-guard.json`.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import re
import subprocess
import sys
import urllib.parse
from collections.abc import Callable, Mapping
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
import yaml

from agent_cli.a38_errors import GuardError
from agent_cli.a38_guard import GITHUB_ACTIONS_BOT_ID, GitHubApi
from agent_cli.a38_review import REVIEW_BEGIN, REVIEW_END, render_review_record
from agent_cli.pr_lifecycle import ci_state

ROOT = Path(__file__).resolve().parents[2]


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("review_hold_under_test", ROOT / "scripts" / "review_hold.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


hold = load()

REPO = "o/r"
FORK = "fork-owner/r"
NUMBER = 7
HEAD = "a" * 40
OLD = "b" * 40
BASE = "e" * 40
AUTHOR = 10
OTHER = 11
HEAD_AT = "2026-12-07T10:00:00Z"
AFTER = "2026-12-07T11:00:00Z"
BEFORE = "2026-12-07T09:00:00Z"
Response = tuple[int, Any, dict[str, str]]


def review_body(*, head: str = HEAD, defects: int = 0, second: bool = False) -> str:
    """A review comment in the shape the guard counts (v1, no REVIEW.md at the base), as in the guard's own tests."""
    ids = ("conformity-b", "logic-b") if second else ("conformity-a", "logic-a")
    lanes = [{"id": lane, "result": "pass", "status": "complete"} for lane in ids]
    payload: dict[str, Any] = {"schema": "a38-review/v1", "head": head, "passes": 2, "defects": defects, "lanes": lanes}
    shown = copy.deepcopy(payload)
    shown["lanes"] = [
        {**lane, "provider": "Acme", "model": "Acme model", "model_number": "acme-1", "prompt": "Review this in full."}
        for lane in lanes
    ]
    visible = (
        "EN:\nSecond review with Acme model\nNo defects.\n\nDE:\nZweiter Review mit Acme model\nKeine Mängel.\n\n"
        if second
        else "EN:\nFirst review with Acme model\nReady after 2 review passes.\nThe change is covered.\n\n"
        "DE:\nErster Review mit Acme model\nBereit nach 2 Review-Durchläufen.\nDie Änderung ist abgedeckt.\n\n"
    )
    return (
        visible
        + "<details>\n<summary>Details</summary>\n\n"
        + render_review_record(shown, rules_bound=False)
        + f"{REVIEW_BEGIN}\n```json\n{json.dumps(payload)}\n```\n{REVIEW_END}\n"
    )


def comment(body: str, *, user: int = AUTHOR, at: str = AFTER, ident: int = 1) -> dict[str, Any]:
    return {"id": ident, "body": body, "user": {"id": user}, "created_at": at}


def run(
    ident: int,
    path: str,
    *,
    sha: str = HEAD,
    status: str = "completed",
    attempt: int = 1,
    repo: str = REPO,
    conclusion: str = "failure",
    at: str = AFTER,
) -> dict[str, Any]:
    return {
        "id": ident,
        "path": path,
        "head_sha": sha,
        "status": status,
        "conclusion": conclusion,
        "run_attempt": attempt,
        "head_repository": {"full_name": repo},
        "created_at": at,
        "event": "pull_request",
    }


def jobs(step_conclusion: str | None) -> dict[str, Any]:
    steps = [{"name": "Set up job", "conclusion": "success"}]
    if step_conclusion is not None:
        steps.append({"name": "review 1", "conclusion": step_conclusion})
    return {"jobs": [{"name": "other", "steps": None}, {"name": "review 1", "steps": steps}]}


class GitHub:
    """A mocked api.github.com for the guard's client: the pull request, its comments and the facts the guard reads."""

    def __init__(
        self,
        *,
        comments: list[dict[str, Any]] | None = None,
        head: str = HEAD,
        head_repo: str = REPO,
        state: str = "open",
        draft: object = True,
        labels: list[Any] | None = None,
    ) -> None:
        self.routes: dict[str, Response | Callable[[], Response]] = {}
        self.calls: list[str] = []
        self.posts: list[str] = []
        self.bodies: list[Any] = []
        self.pull = {
            "number": NUMBER,
            "state": state,
            "draft": draft,
            "labels": [] if labels is None else labels,
            "user": {"id": AUTHOR},
            "head": {"sha": head, "ref": "feature", "repo": {"full_name": head_repo}},
            "base": {"sha": BASE, "ref": "develop"},
        }
        self.set(f"/repos/{REPO}/pulls/{NUMBER}", 200, self.pull)
        self.set(f"/repos/{REPO}/issues/{NUMBER}/comments?per_page=100", 200, comments or [])
        self.set("/user", 403, {"message": "Resource not accessible by integration"})
        self.set(
            "/users/github-actions%5Bbot%5D",
            200,
            {"id": GITHUB_ACTIONS_BOT_ID, "login": "github-actions[bot]", "type": "Bot"},
        )
        self.set(f"/repos/{REPO}/commits/{head}", 200, {"sha": head, "commit": {"committer": {"date": HEAD_AT}}})
        self.set(f"/repos/{REPO}/commits/{BASE}", 200, {"sha": BASE, "commit": {"committer": {"date": BEFORE}}})
        self.set(f"/repos/{REPO}/contents/REVIEW.md?ref={BASE}", 404, {"message": "Not Found"})
        self.set(
            f"/repos/{REPO}/pulls/{NUMBER}/files?per_page=100",
            200,
            [{"filename": "scripts/x.py", "status": "modified"}],
        )
        self.set(f"/repos/{REPO}/actions/workflows/platform-review-hold.yml", 200, {"state": "active"})

    def set(self, path: str, status: int, data: Any) -> None:
        self.routes[path] = (status, data, {})

    def request(self, method: str, url: str, body: bytes | None = None) -> Response:
        parsed = urllib.parse.urlparse(url)
        key = parsed.path + (f"?{parsed.query}" if parsed.query else "")
        self.calls.append(f"{method} {key}")
        if method == "POST":
            self.posts.append(key)
            self.bodies.append(json.loads(body) if body else None)
        found = self.routes.get(key, (404, {"message": "Not Found"}, {}))
        return found() if callable(found) else found

    def api(self) -> GitHubApi:
        return GitHubApi("token", request_fn=self.request, sleep_fn=lambda _seconds: None)


@pytest.fixture(autouse=True)
def actions_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """The guard's client resolves its own identity as the Actions bot, as on GitHub's runners."""
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.delenv("A38_ACTOR_APP_SLUG", raising=False)


def event(**changes: Any) -> Any:
    values = {
        "repo": REPO,
        "number": NUMBER,
        "head": HEAD,
        "base_ref": "develop",
        "head_repo": REPO,
        "head_ref": "feature",
    }
    values.update(changes)
    return hold.PullEvent(**values)


def decide(github: GitHub, **changes: Any) -> tuple[bool, str]:
    result: tuple[bool, str] = hold.gate(github.api, hold.CONFIG, event(**changes))
    return result


# --- the trigger decision -------------------------------------------------------------------------------------------


def test_the_accepted_review_1_comment_of_exactly_the_head_starts_the_run() -> None:
    github = GitHub(comments=[comment(review_body())])
    assert decide(github) == (True, hold.RELEASED)
    assert hold.review_1_at(github.api(), repo=REPO, number=NUMBER, head=HEAD) == AFTER


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"labels": [{"name": "CI"}]}, hold.LABELLED),
        ({"labels": [{"name": "bug"}, {"name": "ci"}]}, hold.LABELLED),  # GitHub compares label names without case
        ({"draft": False}, hold.READY),
        ({"draft": False, "labels": [{"name": "CI"}]}, hold.LABELLED),
    ],
)
def test_the_label_ci_or_ready_for_review_starts_the_run_without_reading_comments(
    changes: dict[str, Any], reason: str
) -> None:
    """The owner's trigger (2026-12-08): the label `CI` or ready for review; two reads, no comment is read."""
    github = GitHub(**changes)
    assert decide(github) == (True, reason)
    assert github.calls == [
        f"GET /repos/{REPO}/actions/workflows/platform-review-hold.yml",
        f"GET /repos/{REPO}/pulls/{NUMBER}",
    ]


@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"draft": None},  # a pull request that does not say whether it is a draft is one
        {"draft": "false"},
        {"labels": [{"name": "CI-later"}, {"name": None}, "CI", {"label": "CI"}]},
        {"labels": "CI"},
    ],
)
def test_a_draft_without_the_label_waits_for_its_review_1(changes: dict[str, Any]) -> None:
    assert decide(GitHub(**changes)) == (False, hold.HELD)
    assert decide(GitHub(comments=[comment(review_body())], **changes)) == (True, hold.RELEASED)


def test_a_pull_request_that_cannot_be_read_fails_the_gate() -> None:
    github = GitHub()
    github.set(f"/repos/{REPO}/pulls/{NUMBER}", 200, ["not an object"])
    with pytest.raises(hold.HoldError, match="pull request unavailable"):
        decide(github)


@pytest.mark.parametrize(
    "change",
    [
        {"head": {"sha": "short"}},
        {"base": {"sha": None}},
        {"base": "develop"},
        {"user": {"id": "10"}},
        {"user": {"id": 0}},
        {"user": None},
    ],
)
def test_unreadable_facts_of_the_pull_request_fail_the_review_1_check(change: dict[str, Any]) -> None:
    github = GitHub(comments=[comment(review_body())])
    github.set(f"/repos/{REPO}/pulls/{NUMBER}", 200, github.pull | change)
    with pytest.raises(hold.HoldError, match="pull request unavailable"):
        decide(github)


def test_the_oldest_accepted_comment_counts_and_a_newer_one_never_hides_it() -> None:
    github = GitHub(comments=[comment(review_body(), at="2026-12-07T12:00:00Z", ident=2), comment(review_body())])
    assert hold.review_1_at(github.api(), repo=REPO, number=NUMBER, head=HEAD) == AFTER


@pytest.mark.parametrize(
    ("comments", "case"),
    [
        ([], "no comment"),
        ([comment(review_body(head=OLD))], "comment for an older head"),
        ([comment(review_body(defects=1))], "Review 1 with a defect"),
        ([comment(review_body(second=True))], "a second run is no Review 1"),
        ([comment(review_body().replace(REVIEW_END, ""))], "malformed: end marker missing"),
        ([comment(review_body().replace('"defects": 0', '"defects": 0, "defects": 0'))], "malformed: duplicate key"),
        ([comment(review_body().replace('"defects": 0', '"defects": false'))], "malformed: defects not a number"),
        ([comment(review_body().replace("```json", "```"))], "malformed: no json fence"),
        ([{"id": 1, "body": None, "user": {"id": AUTHOR}, "created_at": AFTER}], "malformed: no body"),
        (["not an object"], "malformed: not an object"),
        ([comment(review_body(), user=OTHER)], "untrusted author: another account"),
        ([comment(review_body(), user=GITHUB_ACTIONS_BOT_ID)], "untrusted author: the guard's own identity"),
        (
            [{"id": 1, "body": review_body(), "user": {"id": "10"}, "created_at": AFTER}],
            "untrusted author: no numeric ID",
        ),
        ([{"id": 1, "body": review_body(), "user": None, "created_at": AFTER}], "untrusted author: no user"),
        ([comment(review_body(), at=BEFORE)], "posted before the head commit"),
    ],
)
def test_nothing_else_starts_the_run(comments: list[Any], case: str) -> None:
    assert decide(GitHub(comments=comments)) == (False, hold.HELD), case


@pytest.mark.parametrize(
    "item",
    [
        comment(review_body(), user=OTHER),
        comment(review_body(defects=1)),
        comment(review_body(head=OLD)),
        comment("LGTM"),
    ],
)
def test_a_comment_that_cannot_count_costs_no_more_than_three_reads(item: dict[str, Any]) -> None:
    """The gate shares the token's quota with every other run: a held head costs the release workflow's state, the
    pull request and its comments; the guard's facts are read only for a comment of the author for this head."""
    github = GitHub(comments=[item])
    assert decide(github) == (False, hold.HELD)
    assert github.calls == [
        f"GET /repos/{REPO}/actions/workflows/platform-review-hold.yml",
        f"GET /repos/{REPO}/pulls/{NUMBER}",
        f"GET /repos/{REPO}/issues/{NUMBER}/comments?per_page=100",
    ]


def test_a_fork_accounts_comment_on_a_fork_pull_request_does_not_start_it() -> None:
    """A fork pull request: a comment of any account but the pull request's author releases nothing, also one that
    copies the author's well-formed body."""
    github = GitHub(comments=[comment(review_body(), user=OTHER)], head_repo=FORK)
    assert decide(github, head_repo=FORK) == (False, hold.HELD)
    github = GitHub(comments=[comment(review_body())], head_repo=FORK)
    assert decide(github, head_repo=FORK) == (True, hold.RELEASED)


def test_a_head_the_pull_request_moved_past_waits_for_its_own_comment() -> None:
    """A push after Review 1: the run of the old head finds the pull request on a newer head and stays held."""
    github = GitHub(comments=[comment(review_body(head=OLD))], head=HEAD)
    assert decide(github, head=OLD) == (False, hold.HELD)


def test_the_release_pull_requests_of_this_repository_are_not_held() -> None:
    """ADR-758: `develop` -> `staging` and `staging` -> `main` are the release pull requests."""
    assert hold.CONFIG.release_pairs == (("staging", "develop"), ("main", "staging"))
    github = GitHub()
    assert decide(github, base_ref="staging", head_ref="develop") == (True, hold.RELEASE_PULL)
    assert decide(github, base_ref="main", head_ref="staging") == (True, hold.RELEASE_PULL)
    assert github.calls == []
    # The same branch names from a fork, or another pair of branches, wait: `develop` -> `main` skips an environment.
    assert decide(github, base_ref="staging", head_ref="develop", head_repo=FORK) == (False, hold.HELD)
    assert decide(github, base_ref="main", head_ref="staging", head_repo=FORK) == (False, hold.HELD)
    assert decide(github, base_ref="main", head_ref="develop") == (False, hold.HELD)
    assert decide(github, base_ref="develop", head_ref="develop") == (False, hold.HELD)
    assert decide(github, base_ref="develop", head_ref="staging") == (False, hold.HELD)
    assert decide(github, base_ref="main", head_ref="feature") == (False, hold.HELD)


OFF = hold.HoldConfig(
    enabled=False, workflows=(), release_workflow=".github/workflows/x.yml", release_pairs=(("main", "develop"),)
)


def test_a_hold_that_is_off_starts_every_run_without_reading_github() -> None:
    github = GitHub()
    assert hold.gate(github.api, OFF, event()) == (True, hold.OFF)
    assert github.calls == []


@pytest.mark.parametrize(("status", "data"), [(200, {"state": "disabled_manually"}), (404, {"message": "Not Found"})])
def test_no_run_waits_while_nothing_would_release_it(status: int, data: dict[str, Any]) -> None:
    """A disabled or missing release workflow would leave every held run held: the gate lets the run start instead."""
    github = GitHub()
    github.set(f"/repos/{REPO}/actions/workflows/platform-review-hold.yml", status, data)
    assert decide(github) == (True, hold.NO_RELEASE)
    assert not any("/comments" in call for call in github.calls)


@pytest.mark.parametrize(("status", "data"), [(500, {}), (200, []), (200, {"state": None})])
def test_an_unreadable_release_workflow_holds_the_run(status: int, data: Any) -> None:
    github = GitHub()
    github.set(f"/repos/{REPO}/actions/workflows/platform-review-hold.yml", status, data)
    with pytest.raises(hold.HoldError, match="state of the release workflow unreadable"):
        decide(github)


@pytest.mark.parametrize(
    ("route", "status", "message"),
    [
        (f"/repos/{REPO}/pulls/{NUMBER}", 404, "pull request unavailable"),
        (f"/repos/{REPO}/commits/{HEAD}", 500, "head commit time unavailable"),
        (f"/repos/{REPO}/contents/REVIEW.md?ref={BASE}", 500, "review rules unavailable"),
    ],
)
def test_an_unreadable_fact_holds_the_run(route: str, status: int, message: str) -> None:
    github = GitHub(comments=[comment(review_body())])
    github.set(route, status, {"message": "boom"})
    with pytest.raises(hold.HoldError, match=message):
        decide(github)


def test_unreadable_comments_hold_the_run() -> None:
    github = GitHub()
    github.set(f"/repos/{REPO}/issues/{NUMBER}/comments?per_page=100", 403, {"message": "denied"})
    with pytest.raises(GuardError):
        decide(github)


# --- the release ----------------------------------------------------------------------------------------------------

TEST, WEB, RUNNER = hold.CONFIG.workflows
STATIC = ".github/workflows/platform-static.yml"
"""Lint, format and types: a light check that runs on every push and is never held (ADR-823)."""
RUNS = f"/repos/{REPO}/actions/runs?head_sha={HEAD}&event=pull_request&per_page=100"
LABELS = f"/repos/{REPO}/issues/{NUMBER}/labels"


def released(runs: list[dict[str, Any]], *, comments: list[dict[str, Any]] | None = None, **kwargs: Any) -> GitHub:
    """A draft without the label whose current head has its Review 1 comment (unless `comments` says otherwise)."""
    github = GitHub(comments=[comment(review_body())] if comments is None else comments, **kwargs)
    github.set(RUNS, 200, {"total_count": len(runs), "workflow_runs": runs})
    github.set(LABELS, 200, [{"name": hold.LABEL}])
    return github


def held_jobs(github: GitHub, run_id: int, step: str | None = "skipped") -> None:
    github.set(f"/repos/{REPO}/actions/runs/{run_id}/jobs?filter=latest&per_page=100", 200, jobs(step))
    github.set(f"/repos/{REPO}/actions/runs/{run_id}", 200, run(run_id, TEST))


def test_platform_static_is_a_light_check_that_is_never_held() -> None:
    assert STATIC not in hold.CONFIG.workflows
    assert hold.CONFIG.workflows == (TEST, WEB, RUNNER)


def test_the_release_sets_the_label_and_re_runs_the_held_runs_of_the_reviewed_head() -> None:
    runs = [
        run(1, TEST, at=BEFORE),  # an older attempt of the same workflow and head: the newest decides
        run(2, TEST, conclusion="success"),  # held under ADR-823: its heavy jobs were skipped, the run succeeded
        run(3, RUNNER),
        run(4, WEB, status="in_progress"),  # still running: left to the next sweep
        run(6, ".github/workflows/other.yml"),  # not held by this rule
        run(7, RUNNER, sha=OLD),  # another head
        run(8, WEB, repo=FORK),  # another head repository
        run(9, STATIC),  # a light check: never held
    ]
    github = released(runs)
    held_jobs(github, 2)
    held_jobs(github, 3, "failure")  # held by the gate before ADR-823
    github.set(f"/repos/{REPO}/actions/runs/2/rerun", 201, {})
    github.set(f"/repos/{REPO}/actions/runs/3/rerun", 201, {})
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER) == [
        "label:CI",
        "rerun:2",
        "rerun:3",
    ]
    assert github.posts == [LABELS, f"/repos/{REPO}/actions/runs/2/rerun", f"/repos/{REPO}/actions/runs/3/rerun"]
    assert github.bodies[0] == {"labels": ["CI"]}


def test_a_run_at_its_last_attempt_is_left_as_it_is() -> None:
    github = released([run(5, RUNNER, attempt=hold.MAX_ATTEMPTS)])
    held_jobs(github, 5)
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER) == []
    assert github.posts == []


@pytest.mark.parametrize("step", ["failure", "cancelled"])
def test_a_run_held_by_the_gate_before_adr_823_is_held_too(step: str) -> None:
    github = released([run(2, TEST)])
    held_jobs(github, 2, step)
    github.set(f"/repos/{REPO}/actions/runs/2/rerun", 201, {})
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER) == ["label:CI", "rerun:2"]


def test_the_release_leaves_a_run_whose_gate_passed() -> None:
    github = released([run(2, TEST), run(3, WEB)])
    held_jobs(github, 2, "success")
    held_jobs(github, 3, None)
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER) == []
    assert github.posts == []


def test_the_release_dry_run_writes_nothing() -> None:
    github = released([run(2, TEST)])
    held_jobs(github, 2)
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER, dry_run=True) == [
        "dry-run:label:CI",
        "dry-run:rerun:2",
    ]
    assert github.posts == []


@pytest.mark.parametrize(
    "changes", [{"labels": [{"name": "CI"}]}, {"draft": False}, {"draft": False, "labels": [{"name": "ci"}]}]
)
def test_the_label_or_ready_for_review_releases_without_reading_comments(changes: dict[str, Any]) -> None:
    """The event `labeled` (CI) or `ready_for_review`, and the sweep for such a pull request: the held runs of the
    current head start again; no comment is read and no label is set."""
    github = released([run(2, TEST)], comments=[], **changes)
    held_jobs(github, 2)
    github.set(f"/repos/{REPO}/actions/runs/2/rerun", 201, {})
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER) == ["rerun:2"]
    assert not any("/comments" in call for call in github.calls)
    assert github.posts == [f"/repos/{REPO}/actions/runs/2/rerun"]


def test_a_review_comment_sets_the_label_also_without_a_held_run() -> None:
    """A Review 1 posted while no run is held (all runs still going, or a ready pull request): the label is set, so
    every later push of the pull request runs its heavy CI."""
    github = released([run(2, TEST, status="in_progress")], draft=False)
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER, review=True) == ["label:CI"]
    labelled_already = released([run(2, TEST, status="in_progress")], labels=[{"name": "CI"}])
    assert hold.release_pull(labelled_already.api(), hold.CONFIG, repo=REPO, number=NUMBER, review=True) == []
    assert not any("/comments" in call for call in labelled_already.calls)


def test_a_label_github_refuses_re_runs_nothing() -> None:
    github = released([run(2, TEST)])
    held_jobs(github, 2)
    github.set(LABELS, 403, {"message": "denied"})
    with pytest.raises(hold.HoldError, match="label CI answered HTTP 403"):
        hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER)
    assert github.posts == [LABELS]


def test_the_release_re_runs_nothing_without_the_comment_or_for_a_closed_pull_request() -> None:
    github = released([run(2, TEST)])
    held_jobs(github, 2)
    github.set(f"/repos/{REPO}/issues/{NUMBER}/comments?per_page=100", 200, [comment(review_body(head=OLD))])
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER) == []
    assert any("/comments" in call for call in github.calls)  # a held run: the comment was checked, and holds
    closed = released([run(2, TEST)], state="closed")
    assert hold.release_pull(closed.api(), hold.CONFIG, repo=REPO, number=NUMBER) == []
    assert github.posts == closed.posts == []
    assert not any("/actions/" in call for call in closed.calls)


def test_a_head_without_a_held_run_costs_no_read_of_its_comments() -> None:
    """A reviewed head whose suites ran and failed on their own stays among the failed runs the sweep reads; the
    release finds no held run there and does not run the guard's check of the comment."""
    github = released([run(2, TEST), run(3, STATIC, status="in_progress")])
    held_jobs(github, 2, "success")
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER) == []
    assert not any("/comments" in call for call in github.calls)


@pytest.mark.parametrize(
    "now",
    [run(2, TEST, status="queued", conclusion=""), run(2, TEST, attempt=2)],
)
def test_a_run_another_release_already_started_is_not_an_error(now: dict[str, Any]) -> None:
    """A review comment and the schedule can release the same head at once; GitHub refuses the second re-run."""
    github = released([run(2, TEST)])
    held_jobs(github, 2)
    github.set(f"/repos/{REPO}/actions/runs/2/rerun", 403, {"message": "This workflow is already running"})
    github.set(f"/repos/{REPO}/actions/runs/2", 200, now)
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER) == ["label:CI", "rerun:2:already"]


def test_a_fork_pull_request_is_released_through_a_re_run_of_its_own_run() -> None:
    github = released([run(2, TEST, repo=FORK)], head_repo=FORK)
    held_jobs(github, 2)
    github.set(f"/repos/{REPO}/actions/runs/2/rerun", 201, {})
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER) == ["label:CI", "rerun:2"]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda g: g.set(f"/repos/{REPO}/actions/runs/2/rerun", 403, {"message": "denied"}), "answered HTTP 403"),
        (lambda g: g.set(RUNS, 200, {"workflow_runs": [run(2, TEST) | {"id": "2"}]}), "id or attempt unreadable"),
        (lambda g: g.set(RUNS, 200, {"workflow_runs": [run(2, TEST) | {"run_attempt": None}]}), "id or attempt"),
        (lambda g: g.set(RUNS, 200, {"workflow_runs": None}), "workflow runs is not a list"),
        (lambda g: g.set(RUNS, 200, ["not an object"]), "workflow run list is not an object"),
        (lambda g: g.set(RUNS, 200, {"workflow_runs": ["x"]}), "workflow run is not an object"),
        (lambda g: g.set(RUNS, 200, {"workflow_runs": [run(2, TEST) | {"head_repository": None}]}), "run head repo"),
        (
            lambda g: g.set(f"/repos/{REPO}/actions/runs/2/jobs?filter=latest&per_page=100", 200, {"jobs": [1]}),
            "job is not an object",
        ),
        (
            lambda g: g.set(
                f"/repos/{REPO}/actions/runs/2/jobs?filter=latest&per_page=100", 200, {"jobs": [{"steps": [1]}]}
            ),
            "step is not an object",
        ),
        (
            lambda g: g.set(
                f"/repos/{REPO}/actions/runs/2/jobs?filter=latest&per_page=100", 200, {"jobs": [{"steps": 1}]}
            ),
            "steps is not a list",
        ),
    ],
)
def test_a_malformed_answer_re_runs_nothing(change: Callable[[GitHub], None], message: str) -> None:
    github = released([run(2, TEST)])
    held_jobs(github, 2)
    change(github)
    with pytest.raises(hold.HoldError, match=message):
        hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER)


@pytest.mark.parametrize(
    "pull",
    [
        {"state": "open", "head": {"sha": "not-a-sha", "repo": {"full_name": REPO}}},
        {"state": "open", "head": {"sha": HEAD, "repo": {"full_name": None}}},
        {"state": "open", "head": {"sha": HEAD, "repo": "o/r"}},
        {"state": "open", "head": None},
    ],
)
def test_an_unreadable_pull_request_head_re_runs_nothing(pull: dict[str, Any]) -> None:
    github = released([run(2, TEST)])
    github.set(f"/repos/{REPO}/pulls/{NUMBER}", 200, pull)
    with pytest.raises(hold.HoldError):
        hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER)


def test_a_pull_request_whose_fork_was_deleted_is_no_error() -> None:
    """GitHub keeps such a pull request open with `head.repo` null; none of its runs can be matched or re-run."""
    github = released([run(2, TEST)])
    github.set(f"/repos/{REPO}/pulls/{NUMBER}", 200, {"state": "open", "head": {"sha": HEAD, "repo": None}})
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER) == []
    assert github.posts == []


LABELLED_HEAD = "f" * 40
READY_HEAD = "1" * 40
SIGNAL = hold.CONFIG.signal_workflow


def signal_run(
    *,
    path: str = SIGNAL,
    conclusion: str = "success",
    event: str = "pull_request",
    sha: str = LABELLED_HEAD,
    repo: str = REPO,
) -> dict[str, Any]:
    """The `workflow_run` of a completed run of the signal workflow, as GitHub sends it to the release workflow."""
    return {
        "path": path,
        "conclusion": conclusion,
        "event": event,
        "head_sha": sha,
        "head_repository": {"full_name": repo},
        "pull_requests": [{"number": 99}],  # never read: empty for a fork, and not a trusted read
    }


def completed_route(path: str) -> str:
    """One page of a held workflow's completed `pull_request` runs, the sweep's only list of runs."""
    name = path.rsplit("/", 1)[-1]
    return f"/repos/{REPO}/actions/workflows/{name}/runs?event=pull_request&status=completed&per_page=100"


def jobs_route(run_id: int) -> str:
    return f"/repos/{REPO}/actions/runs/{run_id}/jobs?filter=latest&per_page=100"


def sweep_github(runs: dict[str, list[dict[str, Any]]], held: set[int]) -> GitHub:
    """Open pull requests 7 (head HEAD, its Review 1 posted), 8 (head OLD, its Review 1 posted), 11 (head `c...`, no
    comment), 13 (a draft with the label `CI`), 14 (ready for review) and three that cannot be read (a number that is
    no integer, no head SHA, no author). `runs` are the completed runs of each held workflow; the runs in `held` have
    their step `review 1` skipped, every other run's passed."""
    github = GitHub()
    github.set(
        f"/repos/{REPO}/pulls?state=open&per_page=100",
        200,
        [
            {"number": 7, "head": {"sha": HEAD}, "user": {"id": AUTHOR}, "draft": True, "labels": []},
            {"number": 8, "head": {"sha": OLD}, "user": {"id": AUTHOR}, "draft": True},
            {"number": 11, "head": {"sha": "c" * 40}, "user": {"id": AUTHOR}, "draft": True},
            {
                "number": 13,
                "head": {"sha": LABELLED_HEAD, "repo": {"full_name": REPO}},
                "user": {"id": AUTHOR},
                "labels": [{"name": "CI"}],
            },
            {
                "number": 14,
                "head": {"sha": READY_HEAD, "repo": {"full_name": REPO}},
                "user": {"id": AUTHOR},
                "draft": False,
            },
            {"number": "9", "head": {"sha": BASE}, "user": {"id": AUTHOR}},
            {"number": 10, "head": {"sha": None}, "user": {"id": AUTHOR}},
            {"number": 12, "head": {"sha": "d" * 40}, "user": None},
        ],
    )
    github.set(f"/repos/{REPO}/issues/7/comments?per_page=100", 200, [comment(review_body())])
    github.set(f"/repos/{REPO}/issues/8/comments?per_page=100", 200, [comment(review_body(head=OLD))])
    github.set(f"/repos/{REPO}/issues/11/comments?per_page=100", 200, [comment("LGTM")])
    for path in hold.CONFIG.workflows:
        mine = runs.get(path, [])
        github.set(completed_route(path), 200, {"workflow_runs": mine})
        for item in mine:
            github.set(jobs_route(item["id"]), 200, jobs("skipped" if item["id"] in held else "success"))
    return github


def test_the_sweep_names_open_pull_requests_with_a_held_run_and_a_trigger_that_may_be_met() -> None:
    github = sweep_github(
        {
            TEST: [
                run(1, TEST, conclusion="success"),  # pull request 7: held, its Review 1 posted
                run(7, TEST, sha="d" * 40),  # pull request 12 has no readable author
                run(8, TEST, sha="e" * 39 + "f"),  # no open pull request has this head
                run(9, TEST, sha=LABELLED_HEAD, conclusion="success"),  # pull request 13: labelled, held
            ],
            WEB: [
                run(4, WEB, sha="c" * 40),  # pull request 11: held, but no Review 1 comment
                run(10, WEB, sha=READY_HEAD, conclusion="success"),  # pull request 14: ready, held
            ],
            RUNNER: [
                run(5, RUNNER, sha=OLD, conclusion="cancelled"),  # pull request 8: held, its Review 1 posted
                run(6, RUNNER),  # a second held run of the head of pull request 7 names it once
            ],
        },
        held={1, 4, 5, 6, 7, 8, 9, 10},
    )
    assert hold.sweep_numbers(github.api(), hold.CONFIG, REPO) == [7, 8, 13, 14]
    # the label and ready need no comment read
    assert not any(f"/issues/{number}/comments" in call for call in github.calls for number in (13, 14))


def test_the_sweep_names_no_pull_request_whose_newest_runs_are_released() -> None:
    """A pull request whose newest run of each held workflow ran its jobs is not named, also when it carries the label,
    and an older held run of the same workflow and head does not count: the newest decides, as in the release."""
    github = sweep_github(
        {
            TEST: [
                run(2, TEST, sha=LABELLED_HEAD, conclusion="success"),
                run(1, TEST, sha=LABELLED_HEAD, at=BEFORE),  # held, but older than run 2 (GitHub lists newest first)
                run(3, TEST, conclusion="success"),  # pull request 7: released
                run(4, TEST, sha=READY_HEAD, attempt=hold.MAX_ATTEMPTS),  # held at its last attempt: never re-run
            ]
        },
        held={1, 4},
    )
    assert hold.sweep_numbers(github.api(), hold.CONFIG, REPO) == []
    assert not any("/comments" in call for call in github.calls)
    assert jobs_route(1) not in " ".join(github.calls)
    assert jobs_route(4) not in " ".join(github.calls)


def many_held(
    count: int, *, reviewed: set[int], labelled: set[int] | None = None, held: set[int] | None = None
) -> GitHub:
    """`count` open pull requests 100.. with one completed run of `test` each, the newest last; those in `reviewed`
    have their Review 1 posted, those in `labelled` carry the label `CI`, and the runs of those in `held` (all by
    default) are held."""
    labelled = labelled or set()
    github = GitHub()
    shas = [f"{index + 1:040x}" for index in range(count)]
    numbers = [100 + index for index in range(count)]
    github.set(
        f"/repos/{REPO}/pulls?state=open&per_page=100",
        200,
        [
            {
                "number": number,
                "head": {"sha": sha},
                "user": {"id": AUTHOR},
                "labels": [{"name": "CI"}] if number in labelled else [],
            }
            for number, sha in zip(numbers, shas, strict=True)
        ],
    )
    runs = []
    for index, (number, sha) in enumerate(zip(numbers, shas, strict=True)):
        body = [comment(review_body(head=sha))] if number in reviewed else []
        github.set(f"/repos/{REPO}/issues/{number}/comments?per_page=100", 200, body)
        runs.append(run(index, TEST, sha=sha, at=f"2026-12-07T10:{index:02d}:00Z", conclusion="success"))
        is_held = held is None or number in held
        github.set(jobs_route(index), 200, jobs("skipped" if is_held else "success"))
    github.set(completed_route(TEST), 200, {"workflow_runs": runs})
    for path in (WEB, RUNNER):
        github.set(completed_route(path), 200, {"workflow_runs": []})
    return github


def test_the_sweep_finds_a_reviewed_head_behind_newer_pushes_without_review() -> None:
    """The pull requests still being pushed have the newest held runs; the reviewed one whose release was missed is
    older and is still found."""
    github = many_held(12, reviewed={101})
    assert hold.sweep_numbers(github.api(), hold.CONFIG, REPO) == [101]


def test_the_sweep_finds_an_old_held_run_behind_more_labelled_pull_requests_than_it_names() -> None:
    """Review 2 of #823: more than `SWEEP_PULLS` labelled pull requests whose newest runs ran, and one older labelled
    pull request whose run is held: only that one is named, and the others take no place."""
    count = hold.SWEEP_PULLS + 5
    numbers = set(range(100, 100 + count))
    github = many_held(count, reviewed=set(), labelled=numbers, held={100})
    assert hold.sweep_numbers(github.api(), hold.CONFIG, REPO) == [100]
    assert not any("/comments" in call for call in github.calls)


def test_the_sweep_releases_at_most_sweep_pulls_and_reads_at_most_sweep_reads() -> None:
    count = hold.SWEEP_PULLS + 5
    everyone = many_held(count, reviewed=set(range(100, 100 + count)))
    newest = list(range(100 + count - hold.SWEEP_PULLS, 100 + count))
    assert hold.sweep_numbers(everyone.api(), hold.CONFIG, REPO) == newest
    # nobody reviewed: two reads per pull request (its jobs, its comments) until the budget is spent
    many = hold.SWEEP_READS // 2 + 5
    nobody = many_held(many, reviewed={100})
    assert hold.sweep_numbers(nobody.api(), hold.CONFIG, REPO) == []
    reads = sum("/comments" in call or "/jobs" in call for call in nobody.calls)
    assert reads == hold.SWEEP_READS


def test_the_sweep_stops_between_the_jobs_and_the_comments_when_the_budget_is_spent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hold, "SWEEP_READS", 1)
    github = many_held(1, reviewed={100})
    assert hold.sweep_numbers(github.api(), hold.CONFIG, REPO) == []
    assert sum("/jobs" in call for call in github.calls) == 1
    assert not any("/comments" in call for call in github.calls)


def test_the_sweep_stops_between_two_runs_of_a_head_when_the_budget_is_spent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hold, "SWEEP_READS", 1)
    github = sweep_github(
        {TEST: [run(1, TEST, sha=LABELLED_HEAD)], WEB: [run(2, WEB, sha=LABELLED_HEAD, at=BEFORE)]}, held={2}
    )
    assert hold.sweep_numbers(github.api(), hold.CONFIG, REPO) == []
    assert jobs_route(2) not in " ".join(github.calls)


def test_the_sweep_skips_runs_it_cannot_identify_and_names_a_pull_request_whose_jobs_it_cannot_read() -> None:
    github = sweep_github(
        {
            TEST: [run(1, TEST) | {"id": "1"}, run(2, TEST, sha=LABELLED_HEAD) | {"run_attempt": None}],
            WEB: [run(3, WEB, sha=READY_HEAD)],
        },
        held=set(),
    )
    github.set(jobs_route(3), 403, {"message": "denied"})
    assert hold.sweep_numbers(github.api(), hold.CONFIG, REPO) == [14]


def test_a_sweep_whose_run_list_is_malformed_names_nothing() -> None:
    github = sweep_github({}, held=set())
    github.set(completed_route(WEB), 200, {"workflow_runs": None})
    with pytest.raises(hold.HoldError, match="workflow runs is not a list"):
        hold.sweep_numbers(github.api(), hold.CONFIG, REPO)
    github.set(completed_route(WEB), 200, {"workflow_runs": [{"head_sha": None}]})
    assert hold.sweep_numbers(github.api(), hold.CONFIG, REPO) == []


@pytest.mark.parametrize(
    ("event_name", "payload", "numbers"),
    [
        ("issue_comment", {"issue": {"number": 7, "pull_request": {}}}, [7]),
        ("issue_comment", {"issue": {"number": 7}}, []),
        ("issue_comment", {"issue": {"number": "7", "pull_request": {}}}, []),
        # a workflow_run of anything but the signal names nothing
        ("workflow_run", {"workflow_run": run(1, TEST) | {"head_branch": "feature"}}, []),
        ("workflow_dispatch", {"inputs": {"pr": "7"}}, [7]),
        ("workflow_dispatch", {"inputs": {"pr": "0"}}, []),
        ("workflow_dispatch", {"inputs": {"pr": "x"}}, []),
        ("workflow_dispatch", {"inputs": {"pr": "²"}}, []),  # a digit int() cannot read
        ("workflow_dispatch", {"inputs": {"pr": "", "all_open": "true"}}, [7]),
        ("workflow_dispatch", {"inputs": {"all_open": True}}, [7]),
        ("workflow_dispatch", {}, []),
        ("schedule", {}, [7]),
        ("push", {}, []),
        # the signal of the label `CI` or of ready for review: the open pull request of the run's head and head
        # repository, found through the API (pull request 13: the head `f...` of this repository; 14 has another head)
        ("workflow_run", {"workflow_run": signal_run()}, [13]),
        ("workflow_run", {"workflow_run": signal_run(path=SIGNAL + "@refs/heads/develop")}, [13]),
        ("workflow_run", {"workflow_run": signal_run(conclusion="skipped")}, []),  # another label skipped the signal
        ("workflow_run", {"workflow_run": signal_run(event="push")}, []),
        ("workflow_run", {"workflow_run": signal_run(repo=FORK)}, []),  # no open pull request of that fork's head
        ("workflow_run", {"workflow_run": signal_run(sha="x")}, []),
        ("workflow_run", {"workflow_run": signal_run() | {"path": None}}, []),
        ("workflow_run", {"workflow_run": signal_run() | {"head_repository": {"full_name": None}}}, []),
    ],
)
def test_each_release_event_names_the_pull_requests_it_may_release(
    event_name: str, payload: dict[str, Any], numbers: list[int]
) -> None:
    github = sweep_github({TEST: [run(1, TEST)]}, held={1})
    found = hold.event_numbers(github.api(), hold.CONFIG, event_name=event_name, payload=payload, repo=REPO)
    assert found == numbers


def test_a_failure_to_find_the_pull_requests_is_an_error_of_the_result_not_an_exception() -> None:
    github = GitHub()
    github.set(f"/repos/{REPO}/pulls?state=open&per_page=100", 502, {"message": "Bad Gateway"})
    result = hold.release(github.api(), hold.CONFIG, event_name="schedule", payload={}, repo=REPO)
    assert result == {"ok": False, "writes": [], "errors": ["schedule: GitHub API HTTP 502 while paginating"]}
    bad = hold.release(github.api(), hold.CONFIG, event_name="issue_comment", payload={"issue": None}, repo=REPO)
    assert bad == {"ok": False, "writes": [], "errors": ["issue_comment: issue is not an object"]}
    signal = hold.release(github.api(), hold.CONFIG, event_name="workflow_run", payload={}, repo=REPO)
    assert signal == {"ok": False, "writes": [], "errors": ["workflow_run: workflow run is not an object"]}
    lost = hold.release(
        github.api(),
        hold.CONFIG,
        event_name="workflow_run",
        payload={"workflow_run": signal_run() | {"head_repository": None}},
        repo=REPO,
    )
    assert lost == {"ok": False, "writes": [], "errors": ["workflow_run: run head repository is not an object"]}


def test_the_signal_matches_only_readable_open_pull_requests_of_its_head() -> None:
    github = GitHub()
    github.set(
        f"/repos/{REPO}/pulls?state=open&per_page=100",
        200,
        [
            {"number": 20, "head": {"sha": LABELLED_HEAD, "repo": {"full_name": REPO}}},
            {"number": 21, "head": {"sha": LABELLED_HEAD, "repo": None}},  # its fork was deleted
            {"number": "22", "head": {"sha": LABELLED_HEAD, "repo": {"full_name": REPO}}},
            {"number": 23, "head": {"sha": LABELLED_HEAD, "repo": {"full_name": FORK}}},
            {"number": 19, "head": {"sha": LABELLED_HEAD, "repo": {"full_name": REPO}}},  # two pull requests, one head
        ],
    )
    payload = {"workflow_run": signal_run()}
    assert hold.event_numbers(github.api(), hold.CONFIG, event_name="workflow_run", payload=payload, repo=REPO) == [
        19,
        20,
    ]


def test_a_pull_request_whose_comments_the_sweep_cannot_read_is_released_and_names_its_error() -> None:
    github = sweep_github({TEST: [run(1, TEST), run(2, TEST, sha=OLD)]}, held={1, 2})
    github.set(f"/repos/{REPO}/issues/8/comments?per_page=100", 403, {"message": "denied"})
    assert hold.sweep_numbers(github.api(), hold.CONFIG, REPO) == [7, 8]


def test_one_pull_request_that_fails_does_not_stop_the_others() -> None:
    github = sweep_github({TEST: [run(2, TEST), run(3, TEST, sha=OLD)]}, held={2, 3})
    github.set(RUNS, 200, {"workflow_runs": [run(2, TEST)]})
    github.set(f"/repos/{REPO}/issues/{NUMBER}/comments?per_page=100", 200, [comment(review_body())])
    held_jobs(github, 2)
    github.set(f"/repos/{REPO}/actions/runs/2/rerun", 201, {})
    github.set(LABELS, 200, [{"name": hold.LABEL}])
    # pull request 8 is unreadable
    result = hold.release(github.api(), hold.CONFIG, event_name="schedule", payload={}, repo=REPO)
    assert result == {
        "ok": False,
        "writes": ["label:CI", "rerun:2"],
        "errors": ["#8: GitHub API not found (404) for /repos/o/r/pulls/8"],
    }
    assert hold.release(github.api(), OFF, event_name="schedule", payload={}, repo=REPO) == {
        "ok": True,
        "writes": [],
        "errors": [],
        "reason": hold.OFF,
    }


# --- the command line -----------------------------------------------------------------------------------------------


def gate_env(tmp_path: Path, **changes: str) -> dict[str, str]:
    env = {
        "GH_TOKEN": "token",
        "HOLD_REPO": REPO,
        "HOLD_PR": str(NUMBER),
        "HOLD_HEAD": HEAD,
        "HOLD_BASE_REF": "develop",
        "HOLD_HEAD_REPO": REPO,
        "HOLD_HEAD_REF": "feature",
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
    }
    env.update(changes)
    return env


def test_the_gate_command_holds_and_releases(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    github = GitHub()
    factory = lambda token: GitHubApi(token, request_fn=github.request)  # noqa: E731
    assert hold.main(["gate"], env=gate_env(tmp_path), api_factory=factory) == 1
    assert f"::error title=review 1::{hold.HELD}" in capsys.readouterr().out
    assert hold.HELD in (tmp_path / "summary.md").read_text(encoding="utf-8")
    github.set(f"/repos/{REPO}/issues/{NUMBER}/comments?per_page=100", 200, [comment(review_body())])
    assert hold.main(["gate"], env=gate_env(tmp_path), api_factory=factory) == 0
    assert f"review 1: {hold.RELEASED} ({HEAD[:12]})" in capsys.readouterr().out
    # without a summary file the hold is still printed
    github.set(f"/repos/{REPO}/issues/{NUMBER}/comments?per_page=100", 200, [])
    assert hold.main(["gate"], env=gate_env(tmp_path, GITHUB_STEP_SUMMARY=""), api_factory=factory) == 1


def test_the_gate_command_answers_released_as_a_step_output(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """`gate --output "$GITHUB_OUTPUT"` (ADR-823): a held run is a step that passes with `released=false`, so its heavy
    jobs are skipped instead of failed; a released one passes with `released=true`."""
    github = GitHub()
    factory = lambda token: GitHubApi(token, request_fn=github.request)  # noqa: E731
    output = tmp_path / "output"
    argv = ["gate", "--output", str(output)]
    assert hold.main(argv, env=gate_env(tmp_path), api_factory=factory) == 0
    assert output.read_text(encoding="utf-8") == "released=false\n"
    out = capsys.readouterr().out
    assert f"CI trigger: {hold.HELD} ({HEAD[:12]}): heavy CI held" in out
    assert "::error" not in out
    assert "Set the label `CI`" in (tmp_path / "summary.md").read_text(encoding="utf-8")
    github.pull["labels"] = [{"name": "CI"}]
    assert hold.main(argv, env=gate_env(tmp_path), api_factory=factory) == 0
    assert output.read_text(encoding="utf-8") == "released=false\nreleased=true\n"
    assert f"CI trigger: {hold.LABELLED} ({HEAD[:12]}): heavy CI starts" in capsys.readouterr().out
    # a gate that cannot decide fails its step and writes no output, so the deciding jobs run and fail
    github.set(f"/repos/{REPO}/pulls/{NUMBER}", 404, {"message": "Not Found"})
    assert hold.main(argv, env=gate_env(tmp_path), api_factory=factory) == 1
    assert output.read_text(encoding="utf-8") == "released=false\nreleased=true\n"
    assert "::error title=review 1::pull request unavailable" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"HOLD_PR": "x"}, "HOLD_PR or HOLD_HEAD"),
        ({"HOLD_PR": "0"}, "HOLD_PR or HOLD_HEAD"),
        ({"HOLD_HEAD": "abc"}, "HOLD_PR or HOLD_HEAD"),
        ({"HOLD_REPO": "no-slash"}, "repository must be owner/name"),
        ({"GH_TOKEN": ""}, "GH_TOKEN is not set"),
    ],
)
def test_a_gate_without_its_facts_holds(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], changes: dict[str, str], message: str
) -> None:
    github = GitHub()
    factory = lambda token: GitHubApi(token, request_fn=github.request)  # noqa: E731
    assert hold.main(["gate"], env=gate_env(tmp_path, **changes), api_factory=factory) == 1
    assert message in capsys.readouterr().out


def test_the_release_command_reads_the_event_of_the_release_workflow(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    github = released([run(2, TEST)])
    held_jobs(github, 2)
    github.set(f"/repos/{REPO}/actions/runs/2/rerun", 201, {})
    payload = tmp_path / "event.json"
    payload.write_text(json.dumps({"issue": {"number": NUMBER, "pull_request": {}}}), encoding="utf-8")
    env = {
        "GH_TOKEN": "token",
        "GITHUB_EVENT_NAME": "issue_comment",
        "GITHUB_EVENT_PATH": str(payload),
        "GITHUB_REPOSITORY": REPO,
    }
    factory = lambda token: GitHubApi(token, request_fn=github.request)  # noqa: E731
    assert hold.main(["release"], env=env, api_factory=factory) == 0
    assert json.loads(capsys.readouterr().out) == {"errors": [], "ok": True, "writes": ["label:CI", "rerun:2"]}
    assert hold.main(["release", "--dry-run"], env=env, api_factory=factory) == 0
    capsys.readouterr()
    # a pull request that fails to release is a warning, never a red run on the default branch's tip
    github.set(f"/repos/{REPO}/actions/runs/2/rerun", 403, {})
    assert hold.main(["release"], env=env, api_factory=factory) == 0
    out = capsys.readouterr().out
    assert f"::warning title=review 1::#{NUMBER}: re-run of workflow run 2 answered HTTP 403" in out
    assert json.loads(out.splitlines()[-1])["ok"] is False
    payload.write_text("[]", encoding="utf-8")
    assert hold.main(["release"], env=env, api_factory=factory) == 1
    assert "event payload is not an object" in capsys.readouterr().out
    assert (
        hold.main(["release"], env=env | {"GITHUB_EVENT_PATH": str(tmp_path / "missing.json")}, api_factory=factory)
        == 1
    )


def test_the_release_command_of_a_hold_that_is_off_uses_the_guard_client_and_reads_nothing(tmp_path: Path) -> None:
    payload = tmp_path / "event.json"
    payload.write_text("{}", encoding="utf-8")
    env = {
        "GH_TOKEN": "token",
        "GITHUB_EVENT_NAME": "schedule",
        "GITHUB_EVENT_PATH": str(payload),
        "GITHUB_REPOSITORY": REPO,
    }
    assert hold.main(["release"], env=env, config=OFF) == 0
    assert hold.main(["gate"], env=gate_env(tmp_path), config=OFF) == 0


def test_the_script_runs_as_the_workflows_start_it(tmp_path: Path) -> None:
    """`PYTHONPATH=src python3 -P scripts/review_hold.py gate` from a checkout of the default branch, no install."""
    env = {key: value for key, value in os.environ.items() if not key.startswith(("HOLD_", "GH_TOKEN"))}
    env["PYTHONPATH"] = "src"
    done = subprocess.run(
        [sys.executable, "-P", "scripts/review_hold.py", "gate"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert done.returncode == 1
    assert "::error title=review 1::HOLD_PR or HOLD_HEAD" in done.stdout


# --- the workflows as committed ---------------------------------------------------------------------------------------


def workflow(path: str) -> dict[Any, Any]:
    """A committed workflow; PyYAML reads the bare key `on` as True."""
    data: dict[Any, Any] = yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))
    return data


SOURCE = "Sources of the review hold (default branch)"
TRIGGER = "CI trigger"
LIGHT = frozenset({"scope"})
"""Jobs that start in a held run: they read the pull request's file list and test nothing (ADR-823)."""


def test_every_held_workflow_decides_in_the_job_review_1_from_the_default_branch() -> None:
    """The job `review 1` checks out the default branch only, decides with its script and answers `released`; its step
    `review 1` runs only in a released run (the release finds a held run by that skipped step). Every other job that
    may check out the pull request's code waits for it, except the light `scope`."""
    for path in hold.CONFIG.workflows:
        data = workflow(path)
        jobs_ = data["jobs"]
        job = jobs_["review-1"]
        assert job["name"] == "review 1", path
        assert job["outputs"] == {"released": "${{ steps.gate.outputs.released }}"}, path
        source, trigger, marker = job["steps"]
        assert source["name"] == SOURCE
        assert source["if"] == "github.event_name == 'pull_request'"
        assert source["with"]["ref"] == "${{ github.event.repository.default_branch }}"
        assert source["with"]["persist-credentials"] is False
        assert source["with"]["path"] == ".review-hold"
        assert trigger["name"] == TRIGGER
        assert trigger["id"] == "gate"
        assert "if" not in trigger  # a push writes released=true itself
        script = trigger["run"]
        assert 'PYTHONPATH=src python3 -P scripts/review_hold.py gate --output "$GITHUB_OUTPUT"' in script
        # the default branch's gate before ADR-823 still decides, through its exit code
        assert "if PYTHONPATH=src python3 -P scripts/review_hold.py gate; then released=true; fi" in script
        assert 'echo "released=true" >> "$GITHUB_OUTPUT"' in script
        # attacker-controlled values reach the step as data only, never as shell text
        assert "${{" not in script
        assert trigger["env"]["HOLD_HEAD"] == "${{ github.event.pull_request.head.sha }}"
        assert trigger["env"]["HOLD_HEAD_REF"] == "${{ github.event.pull_request.head.ref }}"
        assert marker == {
            "name": hold.STEP,
            "if": "steps.gate.outputs.released == 'true'",
            "run": 'echo "CI trigger met, the heavy jobs of this run start"',
        }
        for name, other in jobs_.items():
            if name in LIGHT | {"review-1"}:
                continue
            needs = other.get("needs", [])
            assert "review-1" in ([needs] if isinstance(needs, str) else needs), (path, name)
        # the read-only token may read the pull request and its comments, and nothing is writable
        assert data["permissions"] == {
            "contents": "read",
            "actions": "read",
            "pull-requests": "read",
            "issues": "read",
        }, path
        assert not {"pull_request_target", "issue_comment", "workflow_run"} & set(data[True]), path
        # the default event types only: a label or ready for review starts no new run here (an unrelated label would
        # cancel a running suite); the release workflow re-runs the held run instead
        assert "types" not in (data[True]["pull_request"] or {}), path


@pytest.mark.parametrize(
    "path",
    [
        ".github/workflows/test.yml",
        ".github/workflows/platform-runner.yml",
        ".github/workflows/platform-web.yml",
        STATIC,
        ".github/workflows/platform-release-source.yml",
    ],
)
def test_a_new_head_still_cancels_the_runs_of_the_old_head(path: str) -> None:
    """The owner's correction of 2026-12-08: on a pull request, superseded runs are cancelled."""
    concurrency = workflow(path)["concurrency"]
    assert concurrency["cancel-in-progress"] is True
    assert "github.event.pull_request.number" in concurrency["group"]


def test_platform_static_runs_on_every_push_without_a_gate() -> None:
    data = workflow(STATIC)
    assert data["permissions"] == {"contents": "read"}
    (job,) = data["jobs"].values()
    assert "needs" not in job
    assert "if" not in job
    assert not any("review_hold" in str(step) or step.get("name") == hold.STEP for step in job["steps"])


def test_the_release_workflow_starts_on_comments_the_signal_and_its_schedule_from_the_default_branch() -> None:
    release = workflow(hold.CONFIG.release_workflow)
    # workflow_run names only the signal: every run, also a skipped one, leaves a check run on the head of the release
    # pull request, and the completion of every suite run would add one
    assert set(release[True]) == {"issue_comment", "workflow_run", "schedule", "workflow_dispatch"}
    assert release[True]["workflow_run"] == {"workflows": ["platform ci signal"], "types": ["completed"]}
    assert workflow(SIGNAL)["name"] == "platform ci signal"
    assert release[True]["schedule"] == [{"cron": "7,37 * * * *"}]
    # issues: write sets the label CI; nothing else is writable but re-runs
    assert release["permissions"] == {
        "actions": "write",
        "contents": "read",
        "issues": "write",
        "pull-requests": "read",
    }
    (job,) = release["jobs"].values()
    # no concurrency group: a replaced pending run would end cancelled on the head of the release pull request
    assert "concurrency" not in job
    assert "concurrency" not in release
    source, release_step = job["steps"]
    # the default branch only, never the pull request's head
    assert source["uses"].startswith("actions/checkout@")
    assert source["with"]["ref"] == "${{ github.event.repository.default_branch }}"
    assert source["with"]["persist-credentials"] is False
    assert release_step["run"] == "PYTHONPATH=src python3 -P scripts/review_hold.py release"
    assert release_step["env"] == {"GH_TOKEN": "${{ github.token }}"}
    assert release_step["working-directory"] == source["with"]["path"]


def test_the_signal_runs_without_permissions_or_pull_request_code() -> None:
    """GitHub restricts pull_request_target on public repositories: the label `CI` and ready for review reach the
    release through this permissionless signal, as pull request events reach the guard through `a38 pr event`."""
    signal = workflow(SIGNAL)
    assert signal[True] == {"pull_request": {"types": ["labeled", "ready_for_review"]}}
    assert signal["permissions"] == {}
    (job,) = signal["jobs"].values()
    assert job["if"] == "github.event.action == 'ready_for_review' || github.event.label.name == 'CI'"
    (step,) = job["steps"]
    assert "uses" not in step
    assert "${{" not in step["run"]  # the event's values reach the step as data only
    assert not any(
        "pull_request_target" in str(workflow(path).get(True)) for path in (SIGNAL, hold.CONFIG.release_workflow)
    )


@pytest.mark.parametrize(
    ("action", "label", "starts"),
    [("labeled", "CI", True), ("labeled", "ci", True), ("labeled", "bug", False), ("ready_for_review", "", True)],
)
def test_the_signal_job_runs_only_for_the_label_ci_and_ready_for_review(action: str, label: str, starts: bool) -> None:
    (job,) = workflow(SIGNAL)["jobs"].values()
    text = job["if"]
    # GitHub compares strings without case
    text = text.replace("github.event.label.name == 'CI'", repr(label.casefold() == "ci"))
    text = text.replace("github.event.action", repr(action)).replace("||", " or ")
    assert re.fullmatch(r"[\sA-Za-z0-9_'=]*", text), text
    assert eval(text, {"__builtins__": {}}, {}) is starts  # the alphabet above leaves only literals and operators


@pytest.mark.parametrize(
    ("event_name", "github_event", "starts"),
    [
        ("issue_comment", {"issue": {"pull_request": {}}, "comment": {"body": review_body()}}, True),
        ("issue_comment", {"issue": {"pull_request": {}}, "comment": {"body": "LGTM"}}, False),
        ("issue_comment", {"issue": {}, "comment": {"body": review_body()}}, False),
        ("workflow_run", {"workflow_run": {"conclusion": "success"}}, True),
        ("workflow_run", {"workflow_run": {"conclusion": "skipped"}}, False),  # the signal of another label
        ("workflow_run", {"workflow_run": {"conclusion": "failure"}}, False),
        ("schedule", {}, True),
        ("workflow_dispatch", {}, True),
    ],
)
def test_the_release_job_starts_only_for_what_can_release(
    event_name: str, github_event: dict[str, Any], starts: bool
) -> None:
    (job,) = workflow(hold.CONFIG.release_workflow)["jobs"].values()
    text = job["if"].strip()
    assert text.startswith("${{")
    assert text.endswith("}}")
    text = text[3:-2]
    text = re.sub(
        r"contains\(github\.event\.comment\.body, 'A38-REVIEW:v1'\)",
        repr("A38-REVIEW:v1" in str(github_event.get("comment", {}).get("body", ""))),
        text,
    )
    text = text.replace(
        "github.event.workflow_run.conclusion", repr(github_event.get("workflow_run", {}).get("conclusion", ""))
    )
    text = text.replace("github.event_name", repr(event_name))
    text = text.replace(
        "github.event.issue.pull_request", repr(bool(github_event.get("issue", {}).get("pull_request") is not None))
    )
    text = text.replace("&&", " and ").replace("||", " or ")
    assert re.fullmatch(r"[\sA-Za-z0-9_'=!():-]*", text), text
    assert eval(text, {"__builtins__": {}}, {}) is starts  # the alphabet above leaves only literals and operators


# GitHub's rules for one run, for the expressions these workflows use: a job without `if` runs when every job it needs
# succeeded, else it is skipped; `always()` and `!cancelled()` run it anyway, and an `if` without such a status function
# also needs every job it needs to have succeeded (GitHub adds `success()`). A step without `if` runs while the job has
# not failed, a step whose `if` has no status function likewise only then. Every other expression is refused, so a new
# one needs this player first.
_EXPR = re.compile(r"needs\.([A-Za-z0-9_-]+)\.result")
_OUTPUT = re.compile(r"needs\.([A-Za-z0-9_-]+)\.outputs\.([A-Za-z0-9_-]+)")
_STEP_OUTPUT = re.compile(r"steps\.([A-Za-z0-9_-]+)\.outputs\.([A-Za-z0-9_-]+)")
_STATUS = ("always()", "cancelled()", "success()", "failure()")
# The outputs of the `scope` jobs of test.yml and platform-runner.yml and of the job `plan` of platform-runner.yml: a
# change that needs every test (also every push), one of Markdown files alone in the platform areas (no legacy suite;
# the docs job instead of the shards and the guest tests), and a code change whose selection leaves the Linux guest
# tests out (#621).
FULL = {
    ("scope", "code"): "true",
    ("scope", "legacy"): "true",
    ("scope", "readers"): "",
    ("plan", "guest_linux"): "true",
}
NARROW = {("scope", "code"): "false", ("scope", "legacy"): "false", ("scope", "readers"): ""}
SELECTED = {**FULL, ("plan", "guest_linux"): "false"}
SCOPES = {"full": FULL, "narrow": NARROW, "selected": SELECTED}
GATES = {"released": ("success", "true"), "held": ("success", "false"), "undecided": ("failure", "")}
"""How the step `CI trigger` ends and what it answers as `released`: the trigger met (also every push), not met, and a
gate that could not decide (a fact it cannot read)."""


def _status_free(expression: object) -> bool:
    return not any(function in str(expression) for function in _STATUS)


def evaluate(
    expression: str,
    *,
    event_name: str,
    needs: Mapping[str, str],
    inputs: Mapping[str, bool] | None = None,
    outputs: Mapping[tuple[str, str], str] | None = None,
) -> bool:
    text = expression.strip()
    if text.startswith("${{") and text.endswith("}}"):
        text = text[3:-2].strip()
    text = text.replace("!cancelled()", "True").replace("always()", "True")
    text = text.replace("github.event_name", repr(event_name))
    found = FULL if outputs is None else outputs
    text = _OUTPUT.sub(lambda match: repr(found.get((match.group(1), match.group(2)), "")), text)
    text = _STEP_OUTPUT.sub(lambda match: repr(found.get(("steps." + match.group(1), match.group(2)), "")), text)
    text = _EXPR.sub(lambda match: repr(needs[match.group(1)]), text)
    text = re.sub(r"inputs\.([A-Za-z0-9_-]+)", lambda match: repr(bool((inputs or {}).get(match.group(1)))), text)
    text = text.replace("&&", " and ").replace("||", " or ")
    assert re.fullmatch(r"[\sA-Za-z0-9_'=!()-]*", text), expression
    assert "!" not in text.replace("!=", ""), expression
    result: bool = eval(text, {"__builtins__": {}}, {})  # the alphabet above leaves only literals and operators
    return result


def play(
    path: str,
    *,
    event_name: str,
    gate: str,
    inputs: Mapping[str, bool] | None = None,
    outputs: Mapping[tuple[str, str], str] | None = None,
) -> dict[str, str]:
    """The conclusion of every job of one run. `gate` (`GATES`) is how the step `CI trigger` ends and what it answers;
    every other step passes, except a step whose script is `exit 1`; `outputs` are those of the `scope` and `plan` jobs
    (`FULL` by default). A job that calls a reusable workflow of this repository ends as the jobs of that workflow do,
    played with the job's `with` as its inputs."""
    jobs_ = workflow(path)["jobs"]
    step_status, released = GATES[gate]
    answered = {**(FULL if outputs is None else outputs), ("steps.gate", "released"): released}
    results: dict[str, str] = {}
    pending = list(jobs_)
    while pending:
        name = next(n for n in pending if all(need in results for need in _needs(jobs_[n])))
        pending.remove(name)
        job = jobs_[name]
        needs = {need: results[need] for need in _needs(job)}
        # a job's outputs exist only once it ran; `review 1` answers what its step `CI trigger` wrote
        known = {**answered, ("review-1", "released"): released if results.get("review-1") else ""}
        condition = job.get("if")
        succeeded = all(r == "success" for r in needs.values())
        if condition is None:
            runs = succeeded
        else:
            runs = evaluate(condition, event_name=event_name, needs=needs, inputs=inputs, outputs=known)
            runs = runs and (succeeded or not _status_free(condition))
        if not runs:
            results[name] = "skipped"
            continue
        if "uses" in job:
            called = {
                key: evaluate(str(value), event_name=event_name, needs=needs, inputs=inputs, outputs=known)
                for key, value in (job.get("with") or {}).items()
            }
            inner = play(
                job["uses"].removeprefix("./"), event_name=event_name, gate=gate, inputs=called, outputs=outputs
            )
            results[name] = "failure" if "failure" in inner.values() else "success"
            continue
        status = "success"
        for step in job.get("steps", []):
            if "if" in step:
                if status != "success" and _status_free(step["if"]):
                    continue
                if not evaluate(step["if"], event_name=event_name, needs=needs, inputs=inputs, outputs=known):
                    continue
            elif status != "success":
                continue
            if step.get("name") == TRIGGER:
                status = step_status
            elif "exit 1" in str(step.get("run", "")):
                status = "failure"
        results[name] = status
    return results


def _needs(job: Mapping[str, Any]) -> list[str]:
    needs = job.get("needs", [])
    return [needs] if isinstance(needs, str) else list(needs)


# The jobs that decide each held workflow (ADR-552 names them for Ready).
DECIDING = {TEST: "pytest", WEB: "web", RUNNER: "combine"}


@pytest.mark.parametrize("scope", sorted(SCOPES))
@pytest.mark.parametrize("path", hold.CONFIG.workflows)
def test_a_held_run_starts_no_heavy_job_and_fails_none(path: str, scope: str) -> None:
    """ADR-823: a held run is not started only to fail or to be cancelled - every job that tests something is skipped,
    the job `review 1` and the light `scope` pass, and nothing fails."""
    outputs = SCOPES[scope]
    held = play(path, event_name="pull_request", gate="held", outputs=outputs)
    assert held[DECIDING[path]] == "skipped"
    assert held["review-1"] == "success"
    for name in workflow(path)["jobs"]:
        expected = "success" if name in LIGHT | {"review-1"} else "skipped"
        assert held[name] == expected, (path, scope, name)


@pytest.mark.parametrize("scope", sorted(SCOPES))
@pytest.mark.parametrize("path", hold.CONFIG.workflows)
def test_a_gate_that_cannot_decide_never_looks_green(path: str, scope: str) -> None:
    outputs = SCOPES[scope]
    undecided = play(path, event_name="pull_request", gate="undecided", outputs=outputs)
    released = play(path, event_name="pull_request", gate="released", outputs=outputs)
    assert undecided[DECIDING[path]] == "failure"
    assert undecided["review-1"] == "failure"
    for name, job in workflow(path)["jobs"].items():
        if name in LIGHT:
            expected = released[name]
        elif name == "plan" or released[name] == "skipped" or (job.get("strategy") or {}).get("matrix"):
            # `plan` and the matrix shards need a decided `review 1`; a job the scope rules out has nothing to check
            expected = "skipped"
        else:
            expected = "failure"
        if name == "review-1":
            continue
        assert undecided[name] == expected, (path, scope, name)


def first_step_that_runs(path: str, job: str, *, review_1_result: str) -> str:
    """The step a job of an undecided run executes first (the guard steps carry an `if`)."""
    for step in workflow(path)["jobs"][job].get("steps", []):
        condition = step.get("if")
        needs = {
            "review-1": review_1_result,
            "scope": "success",
            "shard": "skipped",
            "runner": "skipped",
            "docs": "skipped",
            "plan": "skipped",
            "timing": "failure",
            "guest-linux": "failure",
        }
        if condition is None or evaluate(condition, event_name="pull_request", needs=needs, inputs={"held": True}):
            return str(step.get("name") or step.get("uses") or step.get("run"))
    return ""


@pytest.mark.parametrize(
    ("path", "job"),
    [
        (TEST, "timing"),
        (TEST, "pytest"),
        (RUNNER, "combine"),
        (RUNNER, "docs"),
        (WEB, "web"),
        (".github/workflows/platform-guest-linux.yml", "guest-linux"),
    ],
)
def test_an_undecided_job_fails_before_it_checks_out_or_installs_anything(path: str, job: str) -> None:
    assert first_step_that_runs(path, job, review_1_result="failure") == "The CI trigger was decided"


@pytest.mark.parametrize("path", hold.CONFIG.workflows)
def test_a_released_run_and_a_push_run_every_job(path: str) -> None:
    for event_name in ("pull_request", "push"):
        ran = play(path, event_name=event_name, gate="released", outputs=FULL)
        # every job runs and passes; only the docs job, which runs for documentation alone, is ruled out
        others = {name: result for name, result in ran.items() if result != "success"}
        assert others == ({"docs": "skipped"} if path == RUNNER else {}), (path, event_name)
    # documentation alone in the platform areas: the docs job instead of the shards and the guest tests, no legacy
    # suite; the deciding job passes
    narrow = play(path, event_name="pull_request", gate="released", outputs=NARROW)
    assert narrow[DECIDING[path]] == "success", path
    assert "failure" not in narrow.values(), path


def test_a_code_change_skips_only_what_its_plan_left_out() -> None:
    """A code change whose selection leaves the Linux guest tests out (scripts/ci_plan.py, #621) skips them, and only
    them besides the docs job, and the run passes; held, `plan` does not start either, and a `plan` that failed answers
    nothing, so the guest tests run."""
    released = play(RUNNER, event_name="pull_request", gate="released", outputs=SELECTED)
    others = {name: result for name, result in released.items() if result != "success"}
    assert others == {"docs": "skipped", "guest-linux": "skipped"}
    held = play(RUNNER, event_name="pull_request", gate="held", outputs=SELECTED)
    assert (held["plan"], held["guest-linux"], held["combine"]) == ("skipped", "skipped", "skipped")
    unanswered = {**FULL, ("plan", "guest_linux"): ""}
    assert play(RUNNER, event_name="pull_request", gate="released", outputs=unanswered)["guest-linux"] == "success"


def test_the_guard_lifecycle_refuses_a_held_head_and_accepts_the_released_one() -> None:
    """`ci_state` of the guard with this repository's lifecycle configuration, on the check runs a held, an undecided
    and a released head produce (`play`): a skipped required check is never green."""
    lifecycle = json.loads((ROOT / ".github/pr-guard.json").read_text(encoding="utf-8"))["lifecycle"]

    def state(gate: str, *, release_run: str | None = None) -> list[str]:
        github = GitHub()
        runs: list[dict[str, Any]] = []
        checks: list[dict[str, Any]] = []
        if release_run is not None:
            # a run of the release workflow on the default branch's tip, which is the head of the release pull request
            runs.append(run(9, hold.CONFIG.release_workflow, conclusion=release_run) | {"check_suite_id": 900})
            checks.append(
                {
                    "id": 999,
                    "name": "release",
                    "status": "completed",
                    "conclusion": release_run,
                    "check_suite": {"id": 900},
                    "app": {"id": 15368},
                }
            )
        for index, path in enumerate(hold.CONFIG.workflows, start=1):
            results = play(path, event_name="pull_request", gate=gate)
            conclusion = "failure" if "failure" in results.values() else "success"
            runs.append(run(index, path, conclusion=conclusion) | {"check_suite_id": 100 + index, "pull_requests": []})
            for job, result in results.items():
                # GitHub names a check after the job's name; a matrix job that never started keeps its placeholder
                name = str(workflow(path)["jobs"][job].get("name", job))
                if result != "skipped":
                    name = name.replace("${{ matrix.shard }}", "1")
                checks.append(
                    {
                        "id": 1000 + len(checks),
                        "name": name,
                        "status": "completed",
                        "conclusion": result,
                        "check_suite": {"id": 100 + index},
                        "app": {"id": 15368},
                    }
                )
        github.set(
            f"/repos/{REPO}/actions/runs?head_sha={HEAD}&per_page=100&page=1",
            200,
            {"total_count": len(runs), "workflow_runs": runs},
        )
        github.set(
            f"/repos/{REPO}/commits/{HEAD}/check-runs?filter=latest&per_page=100&page=1",
            200,
            {"total_count": len(checks), "check_runs": checks},
        )
        github.set(f"/repos/{REPO}/commits/{HEAD}/statuses?per_page=100", 200, [])
        assessment = SimpleNamespace(
            repo=REPO, pr=NUMBER, head_sha=HEAD, base_ref="develop", ok=False, status="fail", report_status="missing"
        )
        pull: dict[str, Any] = {
            "labels": [],
            "head": {"sha": HEAD, "repo": {"full_name": REPO}},
            "merge_commit_sha": None,
        }
        reasons, _latest = ci_state(github.api(), assessment, lifecycle, pull)
        return reasons

    held = state("held")
    # no check failed, but the required `pytest` and `combine` did not run: no Ready, no merge signal
    assert "Required CI check not green: .github/workflows/test.yml / pytest" in held
    assert "Required CI check not green: .github/workflows/platform-runner.yml / combine" in held
    assert not any("(failure)" in reason or "(cancelled)" in reason for reason in held)
    undecided = state("undecided")
    assert "CI not green: .github/workflows/test.yml (failure)" in undecided
    for name in ("review 1", "web", "combine", "pytest"):
        assert f"CI check not green: {name} (failure)" in undecided
    assert state("released") == []
    # the release workflow is ignored by the lifecycle like the guard itself: a failed or cancelled release run on the
    # head of the release pull request never holds it
    assert state("released", release_run="failure") == []
    assert state("released", release_run="cancelled") == []
    assert hold.CONFIG.release_workflow in lifecycle["ignored_workflows"]
