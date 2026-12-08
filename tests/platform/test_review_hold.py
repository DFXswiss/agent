"""`scripts/review_hold.py` (ADR-692): the pull request CI of this repository waits for the defect-free Review 1
comment of its head.

The gate and the release decide with the guard's own `first_review_on_head_at` through the guard's real GitHub client
(`agent_cli.a38_guard.GitHubApi`) against a mocked GitHub: only the accepted first-run comment of the pull request's
author that names exactly the current head releases a run. The workflows are read as they are committed and their
jobs are played through GitHub's `needs`/`if` rules for a held, a released and a push run; the held state is then fed
to the guard's real lifecycle check (`agent_cli.pr_lifecycle.ci_state`) with this repository's `.github/pr-guard.json`.
"""

from __future__ import annotations

import base64
import copy
import dataclasses
import hashlib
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
CI_JSON = b'{"checks": [{"name": "platform", "command": "true"}]}\n'
DIGEST = hashlib.sha256(CI_JSON).hexdigest()[:12]
"""The digest the controller stamps in front of its descriptions for `CI_JSON` (`definition.version_of`)."""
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
    ) -> None:
        self.routes: dict[str, Response | Callable[[], Response]] = {}
        self.calls: list[str] = []
        self.posts: list[str] = []
        self.pull = {
            "number": NUMBER,
            "state": state,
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
        # ADR-817: the base's `.agent/ci.json` (its digest stamps the platform's statuses) and the pull requests of the
        # head commit (only this one)
        self.set(
            f"/repos/{REPO}/contents/.agent/ci.json?ref=develop",
            200,
            {"encoding": "base64", "content": base64.encodebytes(CI_JSON).decode()},
        )
        self.set(
            f"/repos/{REPO}/commits/{head}/pulls?per_page=100",
            200,
            [{"number": NUMBER, "state": "open", "head": {"sha": head}, "base": {"ref": "develop"}}],
        )

    def set(self, path: str, status: int, data: Any) -> None:
        self.routes[path] = (status, data, {})

    def request(self, method: str, url: str, body: bytes | None = None) -> Response:
        parsed = urllib.parse.urlparse(url)
        key = parsed.path + (f"?{parsed.query}" if parsed.query else "")
        self.calls.append(f"{method} {key}")
        if method == "POST":
            self.posts.append(key)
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


# --- delegated to the platform CI (ADR-817) -------------------------------------------------------------------------

APP = "agent-ci[bot]"
DELEGATING = dataclasses.replace(hold.CONFIG, platform_ci=(APP,))
STATUSES = f"/repos/{REPO}/commits/{HEAD}/statuses?per_page=100"


def status(
    *, context: str = "agent/ci", login: str = APP, kind: str = "Bot", state: str = "pending", digest: str = DIGEST
) -> dict[str, Any]:
    """A commit status as GitHub lists it; the controller stamps the digest of the base's definition in front."""
    creator = {"login": login, "type": kind, "id": 99}
    return {"context": context, "state": state, "description": f"[{digest}] {state}", "creator": creator}


PULLS_OF_HEAD = f"/repos/{REPO}/commits/{HEAD}/pulls?per_page=100"
DEFINITION = f"/repos/{REPO}/contents/.agent/ci.json?ref=develop"


def test_the_platforms_status_counts_only_under_the_digest_of_the_bases_definition() -> None:
    """ADR-817: a status of an earlier definition (the base changed it; the controller has not posted under the new one
    yet) holds the run as `superseded`; a description without a digest as well. A base without `.agent/ci.json`
    defines no checks: the platform checks nothing of this pull request, and the gate goes on as before."""
    for statuses in ([status(state="success", digest="0" * 12)], [{**status(state="success"), "description": "ok"}]):
        github = GitHub()
        github.set(STATUSES, 200, statuses)
        assert hold.gate(github.api, DELEGATING, event()) == (False, hold.PLATFORM.format(state="superseded"))
    github = GitHub()
    github.set(STATUSES, 200, [{**status(state="success"), "description": None}])
    assert hold.gate(github.api, DELEGATING, event()) == (False, hold.PLATFORM.format(state="superseded"))
    github.set(STATUSES, 200, [status(state="success")])
    github.set(DEFINITION, 404, {"message": "Not Found"})
    assert hold.gate(github.api, DELEGATING, event()) == (False, hold.HELD)
    bads: list[tuple[int, Any]] = [
        (500, {}),
        (200, {"content": "x"}),
        (200, {"encoding": "base64", "content": 5}),
        (200, []),
    ]
    for code, data in bads:
        github.set(DEFINITION, code, data)
        with pytest.raises(hold.HoldError, match=r"\.agent/ci\.json on develop unreadable"):
            hold.gate(github.api, DELEGATING, event())
    github.set(DEFINITION, 200, {"encoding": "base64", "content": "abc"})  # padding missing
    with pytest.raises(hold.HoldError, match=r"\.agent/ci\.json on develop unreadable \("):
        hold.gate(github.api, DELEGATING, event())


def test_a_head_another_pull_request_into_another_base_shares_is_not_delegated() -> None:
    """GitHub keeps statuses per commit: the platform's checks of a second open pull request of the same head (a
    stacked one into a feature branch, under that base's definition) would land on the same `agent/ci`. Such a head is
    gated and tested on GitHub; a closed one, one into the same base and this pull request itself do not count."""
    github = GitHub(comments=[comment(review_body())])
    github.set(STATUSES, 200, [status(state="success")])
    other = {"number": 9, "state": "open", "head": {"sha": HEAD}, "base": {"ref": "feature-x"}}
    github.set(PULLS_OF_HEAD, 200, [other])
    assert hold.gate(github.api, DELEGATING, event()) == (True, hold.RELEASED)
    assert f"GET {DEFINITION}" not in github.calls
    harmless = [
        {**other, "state": "closed"},
        {**other, "base": {"ref": "develop"}},
        {**other, "head": {"sha": OLD}},
        {**other, "number": NUMBER},
    ]
    github.set(PULLS_OF_HEAD, 200, harmless)
    assert hold.gate(github.api, DELEGATING, event()) == (True, hold.DELEGATED)
    github.set(PULLS_OF_HEAD, 200, ["not an object"])
    with pytest.raises(hold.HoldError):
        hold.gate(github.api, DELEGATING, event())


def test_a_head_the_platform_ci_passed_is_delegated_and_one_it_checks_is_held() -> None:
    """The app's `agent/ci` on the head: `success` delegates, every other state holds the run like a head without
    Review 1 - so no required check is green before the platform passed the head. One read either way."""
    for state, decision in (
        ("success", (True, hold.DELEGATED)),
        ("pending", (False, hold.PLATFORM.format(state="pending"))),
        ("failure", (False, hold.PLATFORM.format(state="failure"))),
        ("error", (False, hold.PLATFORM.format(state="error"))),
    ):
        github = GitHub()
        github.set(STATUSES, 200, [status(context="agent/migrations", login="x"), status(state=state)])
        assert hold.gate(github.api, DELEGATING, event()) == decision
        assert github.calls == [
            f"GET /repos/{REPO}/actions/workflows/platform-review-hold.yml",
            f"GET {STATUSES}",
            f"GET {PULLS_OF_HEAD}",
            f"GET {DEFINITION}",
        ]
    github = GitHub()
    github.set(STATUSES, 200, [{**status(), "state": None}])
    assert hold.gate(github.api, DELEGATING, event()) == (False, hold.PLATFORM.format(state="unknown"))


@pytest.mark.parametrize("state", ["pending", "failure", "success"])
def test_without_an_active_release_workflow_a_delegated_head_runs_its_suites_here(state: str) -> None:
    """ADR-692's escape holds for a delegated head too: nothing would release a held run, so the run starts as before
    and the platform's status is not even read."""
    github = GitHub()
    github.set(STATUSES, 200, [status(state=state)])
    github.set(f"/repos/{REPO}/actions/workflows/platform-review-hold.yml", 200, {"state": "disabled_manually"})
    assert hold.gate(github.api, DELEGATING, event()) == (True, hold.NO_RELEASE)
    assert f"GET {STATUSES}" not in github.calls


def test_a_forks_head_is_never_delegated() -> None:
    """ADR-817: only a head of this repository's own branches; a fork's head - also one a session opened from its
    account's fork - is gated and tested on GitHub, and its statuses are not even read."""
    github = GitHub(comments=[comment(review_body())], head_repo=FORK)
    github.set(STATUSES, 200, [status(state="success")])
    assert hold.gate(github.api, DELEGATING, event(head_repo=FORK)) == (True, hold.RELEASED)
    assert f"GET {STATUSES}" not in github.calls


@pytest.mark.parametrize(
    ("statuses", "case"),
    [
        ([], "no status at all"),
        ([status(context="agent/migrations")], "only another context of the app"),
        ([status(context="agent/platform")], "a check's own context, not the aggregate"),
        ([status(login="someone")], "agent/ci of a person"),
        ([status(login=APP, kind="User")], "an account that only carries the app's name"),
        ([status(login="other-app[bot]")], "agent/ci of another app"),
        ([status(login="someone", state="success"), status(state="pending")], "the newest agent/ci is another's"),
        ([status(login="someone", state="success")], "a person's success alone"),
        ([{"context": "agent/ci", "state": "success", "creator": None}], "no creator"),
        ([{"context": "agent/ci", "state": "success"}], "no creator at all"),
    ],
)
def test_only_the_newest_agent_ci_status_of_the_app_delegates(statuses: list[Any], case: str) -> None:
    github = GitHub()
    github.set(STATUSES, 200, statuses)
    assert hold.gate(github.api, DELEGATING, event()) == (False, hold.HELD), case


def test_without_an_app_nothing_is_delegated_and_no_status_is_read() -> None:
    assert hold.CONFIG.platform_ci == ()
    github = GitHub()
    github.set(STATUSES, 200, [status()])
    assert decide(github) == (False, hold.HELD)
    assert f"GET {STATUSES}" not in github.calls


def test_a_release_pull_request_is_neither_held_nor_delegated() -> None:
    """ADR-817: the release pull request runs its suites here as before, also when the controller checks it under its
    release rule and its agent/ci is not success yet; its statuses are not even read."""
    for state in ("pending", "failure", "success"):
        github = GitHub()
        github.set(STATUSES, 200, [status(state=state)])
        decision = hold.gate(github.api, DELEGATING, event(base_ref="staging", head_ref="develop"))
        assert decision == (True, hold.RELEASE_PULL)
        assert github.calls == []


def test_a_delegating_gate_holds_the_reviewed_head_it_does_not_delegate_until_review_1() -> None:
    github = GitHub(comments=[comment(review_body())])
    github.set(STATUSES, 200, [])
    assert hold.gate(github.api, DELEGATING, event()) == (True, hold.RELEASED)


@pytest.mark.parametrize(("status_code", "data"), [(500, {"message": "boom"}), (200, ["not an object"])])
def test_unreadable_statuses_hold_the_run(status_code: int, data: Any) -> None:
    github = GitHub()
    github.set(STATUSES, status_code, data)
    with pytest.raises((GuardError, hold.HoldError)):
        hold.gate(github.api, DELEGATING, event())


# --- the release ----------------------------------------------------------------------------------------------------

TEST, STATIC, WEB, RUNNER = hold.CONFIG.workflows
RUNS = f"/repos/{REPO}/actions/runs?head_sha={HEAD}&event=pull_request&per_page=100"


def released(runs: list[dict[str, Any]], **kwargs: Any) -> GitHub:
    github = GitHub(comments=[comment(review_body())], **kwargs)
    github.set(RUNS, 200, {"total_count": len(runs), "workflow_runs": runs})
    return github


def held_jobs(github: GitHub, run_id: int, step: str | None = "failure") -> None:
    github.set(f"/repos/{REPO}/actions/runs/{run_id}/jobs?filter=latest&per_page=100", 200, jobs(step))
    github.set(f"/repos/{REPO}/actions/runs/{run_id}", 200, run(run_id, TEST))


def test_a_delegated_head_is_released_by_the_platforms_success_and_only_by_it() -> None:
    """ADR-817: while the app's `agent/ci` is not `success` nothing is re-run (no attempt is spent); its success
    re-runs the held runs without asking for the Review 1 comment (the platform held for it); a person's status or a
    fork's head goes the way of every other head (the Review 1 comment)."""
    github = GitHub()  # no Review 1 comment at all
    github.set(RUNS, 200, {"total_count": 1, "workflow_runs": [run(2, TEST)]})
    held_jobs(github, 2)
    github.set(f"/repos/{REPO}/actions/runs/2/rerun", 201, {})
    for state in ("pending", "failure"):
        github.set(STATUSES, 200, [status(state=state)])
        assert hold.release_pull(github.api(), DELEGATING, repo=REPO, number=NUMBER) == []
    assert not any("/comments" in call for call in github.calls)
    github.set(STATUSES, 200, [status(state="success")])
    assert hold.release_pull(github.api(), DELEGATING, repo=REPO, number=NUMBER) == ["rerun:2"]
    assert not any("/comments" in call for call in github.calls)
    # a person's success is no release: without a Review 1 comment nothing runs
    github.set(STATUSES, 200, [status(login="someone", state="success"), status(state="pending")])
    assert hold.release_pull(github.api(), DELEGATING, repo=REPO, number=NUMBER) == []
    # without the switch the statuses are not read
    calls = len(github.calls)
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER) == []
    assert not any("/statuses" in call for call in github.calls[calls:])


def test_the_release_re_runs_the_held_runs_of_the_reviewed_head() -> None:
    runs = [
        run(1, TEST, at=BEFORE),  # an older attempt of the same workflow and head: the newest decides
        run(2, TEST),
        run(3, STATIC),
        run(4, WEB, status="in_progress"),  # still running: left to the next sweep
        run(5, RUNNER, attempt=hold.MAX_ATTEMPTS),  # held after two re-runs: left failed
        run(6, ".github/workflows/other.yml"),  # not held by this rule
        run(7, STATIC, sha=OLD),  # another head
        run(8, WEB, repo=FORK),  # another head repository
    ]
    github = released(runs)
    held_jobs(github, 2)
    held_jobs(github, 3, "cancelled")
    github.set(f"/repos/{REPO}/actions/runs/2/rerun", 201, {})
    github.set(f"/repos/{REPO}/actions/runs/3/rerun", 201, {})
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER) == ["rerun:2", "rerun:3"]
    assert github.posts == [f"/repos/{REPO}/actions/runs/2/rerun", f"/repos/{REPO}/actions/runs/3/rerun"]


def test_a_run_whose_gate_never_ran_because_its_checkout_failed_is_held_too() -> None:
    github = released([run(2, TEST)])
    held_jobs(github, 2, "skipped")
    github.set(f"/repos/{REPO}/actions/runs/2/rerun", 201, {})
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER) == ["rerun:2"]


def test_the_release_leaves_a_run_whose_gate_passed() -> None:
    github = released([run(2, TEST), run(3, STATIC)])
    held_jobs(github, 2, "success")
    held_jobs(github, 3, None)
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER) == []
    assert github.posts == []


def test_the_release_dry_run_writes_nothing() -> None:
    github = released([run(2, TEST)])
    held_jobs(github, 2)
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER, dry_run=True) == ["dry-run:rerun:2"]
    assert github.posts == []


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
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER) == ["rerun:2:already"]


def test_a_fork_pull_request_is_released_through_a_re_run_of_its_own_run() -> None:
    github = released([run(2, TEST, repo=FORK)], head_repo=FORK)
    held_jobs(github, 2)
    github.set(f"/repos/{REPO}/actions/runs/2/rerun", 201, {})
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER) == ["rerun:2"]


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


def sweep_github(runs_failed: list[dict[str, Any]], runs_cancelled: list[dict[str, Any]]) -> GitHub:
    """Open pull requests 7 (head HEAD, its Review 1 posted), 8 (head OLD, its Review 1 posted), 11 (head `c...`, no
    comment) and three that cannot be read (a number that is no integer, no head SHA, no author)."""
    github = GitHub()
    github.set(
        f"/repos/{REPO}/pulls?state=open&per_page=100",
        200,
        [
            {"number": 7, "head": {"sha": HEAD}, "user": {"id": AUTHOR}},
            {"number": 8, "head": {"sha": OLD}, "user": {"id": AUTHOR}},
            {"number": 11, "head": {"sha": "c" * 40}, "user": {"id": AUTHOR}},
            {"number": "9", "head": {"sha": BASE}, "user": {"id": AUTHOR}},
            {"number": 10, "head": {"sha": None}, "user": {"id": AUTHOR}},
            {"number": 12, "head": {"sha": "d" * 40}, "user": None},
        ],
    )
    github.set(f"/repos/{REPO}/issues/7/comments?per_page=100", 200, [comment(review_body())])
    github.set(f"/repos/{REPO}/issues/8/comments?per_page=100", 200, [comment(review_body(head=OLD))])
    github.set(f"/repos/{REPO}/issues/11/comments?per_page=100", 200, [comment("LGTM")])
    github.set(
        f"/repos/{REPO}/actions/runs?event=pull_request&status=failure&per_page=100",
        200,
        {"workflow_runs": runs_failed},
    )
    github.set(
        f"/repos/{REPO}/actions/runs?event=pull_request&status=cancelled&per_page=100",
        200,
        {"workflow_runs": runs_cancelled},
    )
    for status_ in ("queued", "in_progress"):
        github.set(STALE.format(status=status_), 200, {"workflow_runs": []})
    return github


STALE = "/repos/" + REPO + "/actions/runs?event=pull_request&status={status}&per_page=100"


def test_the_sweep_cancels_the_runs_of_heads_no_open_pull_request_has() -> None:
    """ADR-817: a closed pull request's queued and running runs of the held workflows and of the guard's event signal
    are cancelled; a run of an open pull request's current head, a push and another workflow are left alone."""
    github = sweep_github([], [])
    readable = [
        {"number": 7, "head": {"sha": HEAD}, "user": {"id": AUTHOR}},
        {"number": 8, "head": {"sha": OLD}, "user": {"id": AUTHOR}},
    ]
    unreadable = github.routes[f"/repos/{REPO}/pulls?state=open&per_page=100"]
    github.set(f"/repos/{REPO}/pulls?state=open&per_page=100", 200, readable)
    closed = "f" * 40
    github.set(
        STALE.format(status="queued"),
        200,
        {
            "workflow_runs": [
                run(31, TEST, sha=closed, status="queued"),
                run(32, hold.CONFIG.event_workflow, sha=closed, status="queued"),
                run(33, TEST, sha=HEAD, status="queued"),  # pull request 7's current head
                run(34, ".github/workflows/a38-guard.yml", sha=closed, status="queued"),
                {"id": "35", "path": TEST, "head_sha": closed},  # no readable ID
                {"id": 37, "path": TEST, "head_sha": None},  # no readable head: it could be an open one's
                {"id": 38, "path": TEST},
            ]
        },
    )
    # pull request 8's current head is running: never touched
    github.set(STALE.format(status="in_progress"), 200, {"workflow_runs": [run(36, RUNNER, sha=OLD)]})
    github.set(f"/repos/{REPO}/actions/runs/31/cancel", 202, {})
    github.set(
        f"/repos/{REPO}/actions/runs/32/cancel", 409, {"message": "Cannot cancel a workflow run that is completed."}
    )
    github.calls.clear()
    assert hold.stale_runs(github.api(), hold.CONFIG, REPO) == [31, 32]
    # the runs before the open pull requests: a push between the reads finds its new head among the open ones
    assert [call.split("?")[0] for call in github.calls] == [
        f"GET /repos/{REPO}/actions/runs",
        f"GET /repos/{REPO}/actions/runs",
        f"GET /repos/{REPO}/pulls",
    ]
    result = hold.release(github.api(), hold.CONFIG, event_name="schedule", payload={}, repo=REPO)
    assert result == {"ok": True, "writes": ["cancel:31", "cancel:32:ended"], "errors": []}
    dry = hold.release(github.api(), hold.CONFIG, event_name="schedule", payload={}, repo=REPO, dry_run=True)
    assert dry["writes"] == ["dry-run:cancel:31", "dry-run:cancel:32"]
    every = hold.release(
        github.api(), hold.CONFIG, event_name="workflow_dispatch", payload={"inputs": {"all_open": "true"}}, repo=REPO
    )
    assert every["writes"] == ["cancel:31", "cancel:32:ended"]
    # a comment or a dispatch for one pull request releases only; it cancels nothing
    posts = len(github.posts)
    hold.release(github.api(), hold.CONFIG, event_name="workflow_dispatch", payload={"inputs": {"pr": "9"}}, repo=REPO)
    hold.release(github.api(), hold.CONFIG, event_name="workflow_dispatch", payload={"inputs": None}, repo=REPO)
    assert len(github.posts) == posts
    # a refused cancel or an unreadable list is an error of the result, never an exception
    github.set(f"/repos/{REPO}/actions/runs/31/cancel", 403, {"message": "denied"})
    refused = hold.release(github.api(), hold.CONFIG, event_name="schedule", payload={}, repo=REPO)
    assert refused["errors"] == ["stale runs: cancel of workflow run 31 answered HTTP 403"]
    github.set(STALE.format(status="queued"), 500, {"message": "boom"})
    assert hold.release(github.api(), hold.CONFIG, event_name="schedule", payload={}, repo=REPO)["errors"][
        0
    ].startswith("stale runs: ")
    # an open pull request that cannot be read (pull request 12 of the fixture has no author): nothing is cancelled,
    # its runs could be the current head's
    github.set(STALE.format(status="queued"), 200, {"workflow_runs": [run(31, TEST, sha=closed, status="queued")]})
    github.routes[f"/repos/{REPO}/pulls?state=open&per_page=100"] = unreadable
    with pytest.raises(hold.HoldError, match="an open pull request is unreadable"):
        hold.stale_runs(github.api(), hold.CONFIG, REPO)
    # without the event signal configured only the held workflows count
    github.routes[f"/repos/{REPO}/pulls?state=open&per_page=100"] = (200, [], {})
    github.set(STALE.format(status="in_progress"), 200, {"workflow_runs": []})
    plain = dataclasses.replace(hold.CONFIG, event_workflow="")
    github.set(STALE.format(status="queued"), 200, {"workflow_runs": [run(32, hold.CONFIG.event_workflow, sha=closed)]})
    assert hold.stale_runs(github.api(), plain, REPO) == []


def test_the_stale_sweep_reads_the_pages_of_a_backlog() -> None:
    """ADR-817: GitHub lists the newest runs first, so a closed pull request's runs, the oldest of a backlog of more
    than 100, sit on a later page; the sweep reads page by page until a page is short, `total_count` is reached or
    `STALE_PAGES` pages are read."""
    github = sweep_github([], [])
    github.set(
        f"/repos/{REPO}/pulls?state=open&per_page=100",
        200,
        [{"number": 7, "head": {"sha": HEAD}, "user": {"id": AUTHOR}}],
    )
    closed = "f" * 40
    page = "/repos/" + REPO + "/actions/runs?event=pull_request&status={status}&page={page}&per_page=100"
    newest = [run(100 + n, TEST, sha=HEAD, status="queued") for n in range(hold.LIST_RUNS)]
    github.set(STALE.format(status="queued"), 200, {"total_count": 102, "workflow_runs": newest})
    github.set(
        page.format(status="queued", page=2),
        200,
        {"total_count": 102, "workflow_runs": [run(41, TEST, sha=closed, status="queued"), run(42, TEST, sha=HEAD)]},
    )
    # a full page whose `total_count` says it is the last one ends the reads as well
    github.set(STALE.format(status="in_progress"), 200, {"total_count": 100, "workflow_runs": newest})
    github.calls.clear()
    assert hold.stale_runs(github.api(), hold.CONFIG, REPO) == [41]
    assert [call for call in github.calls if "actions/runs" in call] == [
        f"GET {STALE.format(status='queued')}",
        f"GET {page.format(status='queued', page=2)}",
        f"GET {STALE.format(status='in_progress')}",
    ]
    # full pages without a readable `total_count` end after `STALE_PAGES` pages
    github.set(STALE.format(status="queued"), 200, {"workflow_runs": newest})
    for number in range(2, hold.STALE_PAGES + 2):
        github.set(page.format(status="queued", page=number), 200, {"workflow_runs": newest})
    github.calls.clear()
    assert hold.stale_runs(github.api(), hold.CONFIG, REPO) == []
    assert sum("status=queued" in call for call in github.calls) == hold.STALE_PAGES


def test_the_sweep_names_a_delegated_head_the_platform_passed() -> None:
    """ADR-817: a held head without a Review 1 comment of its own is named once the app's `agent/ci` is `success` (a
    missed status event); a fork's head is not asked, and statuses it cannot read name the pull request for its
    release to report."""
    github = sweep_github([run(4, WEB, sha="c" * 40), run(5, TEST, sha="d" * 40)], [])
    base = {"ref": "develop"}
    github.routes[f"/repos/{REPO}/pulls?state=open&per_page=100"] = (
        200,
        [
            {
                "number": 11,
                "head": {"sha": "c" * 40, "repo": {"full_name": REPO}},
                "user": {"id": AUTHOR},
                "base": base,
            },
            {
                "number": 13,
                "head": {"sha": "d" * 40, "repo": {"full_name": FORK}},
                "user": {"id": AUTHOR},
                "base": base,
            },
        ],
        {},
    )
    github.set(f"/repos/{REPO}/commits/{'c' * 40}/pulls?per_page=100", 200, [])
    github.set(f"/repos/{REPO}/issues/13/comments?per_page=100", 200, [])
    statuses = f"/repos/{REPO}/commits/{'c' * 40}/statuses?per_page=100"
    github.set(statuses, 200, [status(state="pending")])
    assert hold.sweep_numbers(github.api(), DELEGATING, REPO) == []
    github.set(statuses, 200, [status(state="success")])
    assert hold.sweep_numbers(github.api(), DELEGATING, REPO) == [11]
    assert hold.sweep_numbers(github.api(), hold.CONFIG, REPO) == []  # switched off: no status is read
    github.set(statuses, 200, ["not an object"])
    assert hold.sweep_numbers(github.api(), DELEGATING, REPO) == [11]
    assert not any(f"/commits/{'d' * 40}/statuses" in call for call in github.calls)


def test_the_sweep_names_open_pull_requests_whose_held_head_has_a_candidate_review_1() -> None:
    github = sweep_github(
        [
            run(1, TEST),
            run(2, ".github/workflows/other.yml", sha=OLD),
            run(3, STATIC, sha=BASE),
            run(4, WEB, sha="c" * 40),  # pull request 11: held, but no Review 1 comment
            run(6, STATIC),  # a second held run of the same head names its pull request once
            run(7, TEST, sha="d" * 40),  # pull request 12 has no readable author
            run(8, TEST, sha="e" * 39 + "f"),  # no open pull request has this head
        ],
        [run(5, RUNNER, sha=OLD, conclusion="cancelled")],
    )
    assert hold.sweep_numbers(github.api(), hold.CONFIG, REPO) == [7, 8]


def many_held(count: int, reviewed: set[int]) -> GitHub:
    """`count` open pull requests 100.. with one held run each, the newest last; those in `reviewed` have their
    Review 1 posted."""
    github = GitHub()
    shas = [f"{index + 1:040x}" for index in range(count)]
    github.set(
        f"/repos/{REPO}/pulls?state=open&per_page=100",
        200,
        [{"number": 100 + index, "head": {"sha": sha}, "user": {"id": AUTHOR}} for index, sha in enumerate(shas)],
    )
    for index, sha in enumerate(shas):
        body = [comment(review_body(head=sha))] if 100 + index in reviewed else []
        github.set(f"/repos/{REPO}/issues/{100 + index}/comments?per_page=100", 200, body)
    failed = [run(index, TEST, sha=sha, at=f"2026-12-07T10:{index:02d}:00Z") for index, sha in enumerate(shas)]
    github.set(
        f"/repos/{REPO}/actions/runs?event=pull_request&status=failure&per_page=100", 200, {"workflow_runs": failed}
    )
    github.set(
        f"/repos/{REPO}/actions/runs?event=pull_request&status=cancelled&per_page=100", 200, {"workflow_runs": []}
    )
    for status_ in ("queued", "in_progress"):
        github.set(STALE.format(status=status_), 200, {"workflow_runs": []})
    return github


def test_the_sweep_finds_a_reviewed_head_behind_newer_pushes_without_review() -> None:
    """The pull requests still being pushed have the newest held runs; the reviewed one whose release was missed is
    older and is still found."""
    github = many_held(12, reviewed={101})
    assert hold.sweep_numbers(github.api(), hold.CONFIG, REPO) == [101]


def test_the_sweep_releases_at_most_sweep_pulls_and_reads_at_most_sweep_checks() -> None:
    count = hold.SWEEP_CHECKS + 5
    everyone = many_held(count, reviewed=set(range(100, 100 + count)))
    newest = list(range(100 + count - hold.SWEEP_PULLS, 100 + count))
    assert hold.sweep_numbers(everyone.api(), hold.CONFIG, REPO) == newest
    oldest_only = many_held(count, reviewed={100})
    assert hold.sweep_numbers(oldest_only.api(), hold.CONFIG, REPO) == []
    assert sum("/comments" in call for call in oldest_only.calls) == hold.SWEEP_CHECKS


@pytest.mark.parametrize(
    ("event_name", "payload", "numbers"),
    [
        ("issue_comment", {"issue": {"number": 7, "pull_request": {}}}, [7]),
        ("issue_comment", {"issue": {"number": 7}}, []),
        ("issue_comment", {"issue": {"number": "7", "pull_request": {}}}, []),
        # not a trigger of the release workflow (every run would leave a check run on the default branch's tip)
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
        # ADR-817: the platform CI's agent/ci success names the open pull requests of that head; who posted it is
        # checked by their release
        ("status", {"context": "agent/ci", "state": "success", "sha": OLD}, [8]),
        ("status", {"context": "agent/ci", "state": "success", "sha": "f" * 40}, []),
        ("status", {"context": "agent/ci", "state": "pending", "sha": HEAD}, []),
        ("status", {"context": "agent/migrations", "state": "success", "sha": HEAD}, []),
        ("status", {"context": "agent/ci", "state": "success", "sha": None}, []),
    ],
)
def test_each_release_event_names_the_pull_requests_it_may_release(
    event_name: str, payload: dict[str, Any], numbers: list[int]
) -> None:
    github = sweep_github([run(1, TEST)], [])
    found = hold.event_numbers(github.api(), hold.CONFIG, event_name=event_name, payload=payload, repo=REPO)
    assert found == numbers


def test_a_failure_to_find_the_pull_requests_is_an_error_of_the_result_not_an_exception() -> None:
    github = GitHub()
    github.set(f"/repos/{REPO}/pulls?state=open&per_page=100", 502, {"message": "Bad Gateway"})
    result = hold.release(github.api(), hold.CONFIG, event_name="schedule", payload={}, repo=REPO)
    assert result == {"ok": False, "writes": [], "errors": ["schedule: GitHub API HTTP 502 while paginating"]}
    bad = hold.release(github.api(), hold.CONFIG, event_name="issue_comment", payload={"issue": None}, repo=REPO)
    assert bad == {"ok": False, "writes": [], "errors": ["issue_comment: issue is not an object"]}


def test_a_pull_request_whose_comments_the_sweep_cannot_read_is_released_and_names_its_error() -> None:
    github = sweep_github([run(1, TEST), run(2, TEST, sha=OLD)], [])
    github.set(f"/repos/{REPO}/issues/8/comments?per_page=100", 403, {"message": "denied"})
    assert hold.sweep_numbers(github.api(), hold.CONFIG, REPO) == [7, 8]


def test_one_pull_request_that_fails_does_not_stop_the_others() -> None:
    github = sweep_github([run(2, TEST), run(3, TEST, sha=OLD)], [])
    github.set(RUNS, 200, {"workflow_runs": [run(2, TEST)]})
    github.set(f"/repos/{REPO}/issues/{NUMBER}/comments?per_page=100", 200, [comment(review_body())])
    held_jobs(github, 2)
    github.set(f"/repos/{REPO}/actions/runs/2/rerun", 201, {})
    # pull request 8 is unreadable
    result = hold.release(github.api(), hold.CONFIG, event_name="schedule", payload={}, repo=REPO)
    assert result == {
        "ok": False,
        "writes": ["rerun:2"],
        # the fixture's open pull requests 10 and 12 cannot be read: the sweep cancels no run (ADR-817)
        "errors": [
            "#8: GitHub API not found (404) for /repos/o/r/pulls/8",
            "stale runs: an open pull request is unreadable",
        ],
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


def test_the_gate_command_names_a_delegated_head_in_its_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`delegated=true` in `$GITHUB_OUTPUT`, which the job `review 1` passes on; a held or released head writes none."""
    github = GitHub()
    github.set(STATUSES, 200, [status(state="pending")])
    factory_ = lambda token: GitHubApi(token, request_fn=github.request)  # noqa: E731
    assert hold.main(["gate"], env=gate_env(tmp_path), api_factory=factory_, config=DELEGATING) == 1
    held = hold.PLATFORM.format(state="pending")
    assert f"::error title=review 1::{held}" in capsys.readouterr().out
    assert held in (tmp_path / "summary.md").read_text(encoding="utf-8")
    github.set(STATUSES, 200, [status(state="success")])
    factory = lambda token: GitHubApi(token, request_fn=github.request)  # noqa: E731
    output = tmp_path / "output"
    env = gate_env(tmp_path, GITHUB_OUTPUT=str(output))
    assert hold.main(["gate"], env=env, api_factory=factory, config=DELEGATING) == 0
    assert output.read_text(encoding="utf-8") == "delegated=true\n"
    assert f"review 1: {hold.DELEGATED} ({HEAD[:12]})" in capsys.readouterr().out
    assert hold.DELEGATED in (tmp_path / "summary.md").read_text(encoding="utf-8")
    # outside Actions (no output file) the answer is only printed
    assert hold.main(["gate"], env=gate_env(tmp_path), api_factory=factory, config=DELEGATING) == 0
    github.set(STATUSES, 200, [])
    github.set(f"/repos/{REPO}/issues/{NUMBER}/comments?per_page=100", 200, [comment(review_body())])
    output.unlink()
    assert hold.main(["gate"], env=env, api_factory=factory, config=DELEGATING) == 0
    assert not output.exists()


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
    assert json.loads(capsys.readouterr().out) == {"errors": [], "ok": True, "writes": ["rerun:2"]}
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


def gate_steps(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [step for step in steps if step.get("name") in ("Sources of the review hold (default branch)", "review 1")]


def test_every_held_workflow_runs_the_gate_from_the_default_branch_before_any_pull_request_code() -> None:
    for path in hold.CONFIG.workflows:
        jobs_ = workflow(path)["jobs"]
        carriers = [name for name, job in jobs_.items() if gate_steps(job.get("steps", []))]
        assert carriers, path
        for name in carriers:
            steps = jobs_[name]["steps"]
            source, step = gate_steps(steps)
            # first in the job: no checkout of the pull request and no install runs before the decision
            assert steps[:2] == [source, step], (path, name)
            assert source["if"] == step["if"] == "github.event_name == 'pull_request'"
            assert source["with"]["ref"] == "${{ github.event.repository.default_branch }}"
            assert source["with"]["persist-credentials"] is False
            assert step["working-directory"] == source["with"]["path"] == ".review-hold"
            assert step["run"].splitlines()[-1] == "PYTHONPATH=src python3 -P scripts/review_hold.py gate"
            # attacker-controlled values reach the step as data only, never as shell text
            assert "${{" not in step["run"]
            assert step["env"]["HOLD_HEAD"] == "${{ github.event.pull_request.head.sha }}"
            assert step["env"]["HOLD_HEAD_REF"] == "${{ github.event.pull_request.head.ref }}"
        # the read-only token may read the pull request, its comments and the head's statuses (ADR-817), and nothing is
        # writable
        assert workflow(path)["permissions"] == {
            "contents": "read",
            "actions": "read",
            "pull-requests": "read",
            "issues": "read",
            "statuses": "read",
        }, path
        assert not {"pull_request_target", "issue_comment", "workflow_run"} & set(workflow(path)[True]), path


def test_the_release_workflow_starts_on_comments_and_its_schedule_and_checks_out_only_the_default_branch() -> None:
    release = workflow(hold.CONFIG.release_workflow)
    # no workflow_run: every run, also a skipped one, leaves a check run on the head of the release pull request, and
    # the completion of every suite run would add one
    # `status` (ADR-817): the platform CI's agent/ci success releases a delegated head
    assert set(release[True]) == {"issue_comment", "status", "schedule", "workflow_dispatch"}
    assert release[True]["schedule"] == [{"cron": "7,37 * * * *"}]
    assert release["permissions"] == {
        "actions": "write",
        "contents": "read",
        "issues": "read",
        "pull-requests": "read",
        "statuses": "read",
    }
    (job,) = release["jobs"].values()
    # no concurrency group: a replaced pending run would end cancelled on the head of the release pull request
    assert "concurrency" not in job
    assert "concurrency" not in release
    source, release_step = job["steps"]
    assert source["uses"].startswith("actions/checkout@")
    assert source["with"]["ref"] == "${{ github.event.repository.default_branch }}"
    assert source["with"]["persist-credentials"] is False
    assert release_step["run"] == "PYTHONPATH=src python3 -P scripts/review_hold.py release"
    assert release_step["env"] == {"GH_TOKEN": "${{ github.token }}"}
    assert release_step["working-directory"] == source["with"]["path"]


@pytest.mark.parametrize(
    ("event_name", "github_event", "starts"),
    [
        ("issue_comment", {"issue": {"pull_request": {}}, "comment": {"body": review_body()}}, True),
        ("issue_comment", {"issue": {"pull_request": {}}, "comment": {"body": "LGTM"}}, False),
        ("issue_comment", {"issue": {}, "comment": {"body": review_body()}}, False),
        ("schedule", {}, True),
        ("workflow_dispatch", {}, True),
        ("status", {"context": "agent/ci", "state": "success"}, True),
        ("status", {"context": "agent/ci", "state": "pending"}, False),
        ("status", {"context": "agent/migrations", "state": "success"}, False),
        ("status", {"context": "dfx pr guard", "state": "failure"}, False),
    ],
)
def test_the_release_job_starts_only_for_what_can_release(
    event_name: str, github_event: dict[str, Any], starts: bool
) -> None:
    (job,) = workflow(hold.CONFIG.release_workflow)["jobs"].values()
    text = " ".join(job["if"].split())
    assert text.startswith("${{")
    assert text.endswith("}}")
    text = text[3:-2]
    text = re.sub(
        r"contains\(github\.event\.comment\.body, 'A38-REVIEW:v1'\)",
        repr("A38-REVIEW:v1" in str(github_event.get("comment", {}).get("body", ""))),
        text,
    )
    for key in ("context", "state"):
        text = text.replace(f"github.event.{key}", repr(str(github_event.get(key, ""))))
    text = text.replace("github.event_name", repr(event_name))
    text = text.replace(
        "github.event.issue.pull_request", repr(bool(github_event.get("issue", {}).get("pull_request") is not None))
    )
    text = text.replace("&&", " and ").replace("||", " or ")
    assert re.fullmatch(r"[\sA-Za-z0-9_'=!():/-]*", text), text
    assert eval(text, {"__builtins__": {}}, {}) is starts  # the alphabet above leaves only literals and operators


# GitHub's rules for one run, for the expressions these workflows use: a job without `if` runs when every job it needs
# succeeded, else it is skipped; `always()` and `!cancelled()` run it anyway, and an `if` without such a status function
# also needs every job it needs to have succeeded (GitHub adds `success()`). A step without `if` runs while the job has
# not failed, a step whose `if` has no status function likewise only then. Every other expression is refused, so a new
# one needs this player first.
_EXPR = re.compile(r"needs\.([A-Za-z0-9_-]+)\.result")
_OUTPUT = re.compile(r"needs\.([A-Za-z0-9_-]+)\.outputs\.([A-Za-z0-9_-]+)")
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
DECIDES_NOTHING = frozenset({"scope", "plan"})
"""Jobs that read the pull request's file list or change and test nothing: they run held or not and carry no test's
check."""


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
    # the gate's own step output in the single-job workflows is the job output of `review 1` elsewhere (ADR-817)
    text = text.replace("steps.review.outputs.delegated", repr(found.get(("review-1", "delegated"), "")))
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
    review_1: str,
    inputs: Mapping[str, bool] | None = None,
    outputs: Mapping[tuple[str, str], str] | None = None,
) -> dict[str, str]:
    """The conclusion of every job of one run. `review_1` is what the step `review 1` ends with; every other step
    passes, except a step whose script is `exit 1`; `outputs` are those of the `scope` and `plan` jobs (`FULL` by
    default). A job that calls a reusable workflow of this repository ends as the jobs of that workflow do, played with
    the job's `with` as its inputs."""
    jobs_ = workflow(path)["jobs"]
    results: dict[str, str] = {}
    pending = list(jobs_)
    while pending:
        name = next(n for n in pending if all(need in results for need in _needs(jobs_[n])))
        pending.remove(name)
        job = jobs_[name]
        needs = {need: results[need] for need in _needs(job)}
        condition = job.get("if")
        succeeded = all(r == "success" for r in needs.values())
        if condition is None:
            runs = succeeded
        else:
            runs = evaluate(condition, event_name=event_name, needs=needs, inputs=inputs, outputs=outputs)
            runs = runs and (succeeded or not _status_free(condition))
        if not runs:
            results[name] = "skipped"
            continue
        if "uses" in job:
            called = {
                key: evaluate(str(value), event_name=event_name, needs=needs, inputs=inputs, outputs=outputs)
                for key, value in (job.get("with") or {}).items()
            }
            inner = play(
                job["uses"].removeprefix("./"), event_name=event_name, review_1=review_1, inputs=called, outputs=outputs
            )
            results[name] = "failure" if "failure" in inner.values() else "success"
            continue
        status = "success"
        for step in job.get("steps", []):
            if "if" in step:
                if status != "success" and _status_free(step["if"]):
                    continue
                if not evaluate(step["if"], event_name=event_name, needs=needs, inputs=inputs, outputs=outputs):
                    continue
            elif status != "success":
                continue
            if step.get("name") == "review 1":
                status = "success" if review_1 == "success" else "failure"
            elif "exit 1" in str(step.get("run", "")):
                status = "failure"
        results[name] = status
    return results


def _needs(job: Mapping[str, Any]) -> list[str]:
    needs = job.get("needs", [])
    return [needs] if isinstance(needs, str) else list(needs)


# The jobs that decide each held workflow (ADR-552 names them for Ready); a held run fails each of them.
DECIDING = {TEST: "pytest", STATIC: "static", WEB: "web", RUNNER: "combine"}


@pytest.mark.parametrize("scope", sorted(SCOPES))
@pytest.mark.parametrize("path", hold.CONFIG.workflows)
def test_a_held_run_never_looks_green(path: str, scope: str) -> None:
    outputs = SCOPES[scope]
    held = play(path, event_name="pull_request", review_1="failure", outputs=outputs)
    released = play(path, event_name="pull_request", review_1="success", outputs=outputs)
    assert held[DECIDING[path]] == "failure"
    for name, job in workflow(path)["jobs"].items():
        if name in DECIDES_NOTHING:
            # held or not, as the scope of the change has it (`plan` serves only a code change)
            expected = released[name]
        elif released[name] == "skipped":
            # the scope of the change rules the job out: it has nothing to check, held or not
            expected = "skipped"
        else:
            # a check that carries a job's own name fails; only a matrix job, whose check keeps the unexpanded name of
            # the matrix while it never starts, is skipped
            expected = "skipped" if (job.get("strategy") or {}).get("matrix") else "failure"
        assert held[name] == expected, (path, scope, name)


def first_step_that_runs(path: str, job: str, *, review_1_result: str) -> str:
    """The step a job of a held run executes first (the held guard steps carry an `if`)."""
    for step in workflow(path)["jobs"][job].get("steps", []):
        condition = step.get("if")
        needs = {
            "review-1": review_1_result,
            "scope": "success",
            "shard": "skipped",
            "runner": "skipped",
            "docs": "skipped",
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
        (".github/workflows/platform-guest-linux.yml", "guest-linux"),
    ],
)
def test_a_held_job_fails_before_it_checks_out_or_installs_anything(path: str, job: str) -> None:
    assert first_step_that_runs(path, job, review_1_result="failure") == "The run is not held for Review 1"


@pytest.mark.parametrize("path", hold.CONFIG.workflows)
def test_a_released_run_and_a_push_run_every_job(path: str) -> None:
    for event_name, review_1 in (("pull_request", "success"), ("push", "skipped")):
        ran = play(path, event_name=event_name, review_1=review_1, outputs=FULL)
        # every job runs and passes; only the docs job, which runs for documentation alone, is ruled out
        others = {name: result for name, result in ran.items() if result != "success"}
        assert others == ({"docs": "skipped"} if path == RUNNER else {}), (path, event_name)
    # documentation alone in the platform areas: the docs job instead of the shards and the guest tests, no legacy
    # suite; the deciding job passes
    narrow = play(path, event_name="pull_request", review_1="success", outputs=NARROW)
    assert narrow[DECIDING[path]] == "success", path
    assert "failure" not in narrow.values(), path


def steps_that_run(path: str, job: str, outputs: Mapping[tuple[str, str], str]) -> list[str]:
    """The steps of a job of a run whose jobs it needs all passed (the single-job workflows need none)."""
    needs = dict.fromkeys(_needs(workflow(path)["jobs"][job]), "success")
    return [
        str(step.get("name") or step.get("uses") or step.get("run"))
        for step in workflow(path)["jobs"][job].get("steps", [])
        if "if" not in step or evaluate(step["if"], event_name="pull_request", needs=needs, outputs=outputs)
    ]


@pytest.mark.parametrize("scope", sorted(SCOPES))
@pytest.mark.parametrize("path", hold.CONFIG.workflows)
def test_a_delegated_head_runs_no_suite_and_its_deciding_job_passes(path: str, scope: str) -> None:
    """ADR-817: the platform CI passed the head. No test, install or checkout of the pull request runs here; only the
    jobs that read the change (`scope`, `plan`), the gate and the deciding job run, and the deciding job passes."""
    outputs = {**SCOPES[scope], ("review-1", "delegated"): "true"}
    ran = play(path, event_name="pull_request", review_1="success", outputs=outputs)
    deciding = DECIDING[path]
    assert ran[deciding] == "success", (path, scope)
    assert "failure" not in ran.values(), (path, scope)
    assert {name for name, result in ran.items() if result != "skipped"} <= DECIDES_NOTHING | {"review-1", deciding}
    gate = ("Sources of the review hold (default branch)", "review 1")
    for job in {deciding, "review-1"} & set(workflow(path)["jobs"]):
        for step in steps_that_run(path, job, outputs):
            assert step in gate or step.startswith(("The platform CI passed this head", "The scope of")), (path, step)
    # held runs and released runs that are not delegated keep every check as before (the other tests of this module)
    assert play(path, event_name="pull_request", review_1="success", outputs=SCOPES[scope]) == play(
        path, event_name="pull_request", review_1="success", outputs={**SCOPES[scope], ("review-1", "delegated"): ""}
    )


def test_a_code_change_skips_only_what_its_plan_left_out() -> None:
    """A code change whose selection leaves the Linux guest tests out (scripts/ci_plan.py, #621) skips them, and only
    them besides the docs job, and the run passes; held, `plan` still answers and the run fails at `combine`, and a
    `plan` that failed answers nothing, so the guest tests run."""
    released = play(RUNNER, event_name="pull_request", review_1="success", outputs=SELECTED)
    others = {name: result for name, result in released.items() if result != "success"}
    assert others == {"docs": "skipped", "guest-linux": "skipped"}
    held = play(RUNNER, event_name="pull_request", review_1="failure", outputs=SELECTED)
    assert (held["plan"], held["guest-linux"], held["combine"]) == ("success", "skipped", "failure")
    unanswered = {**FULL, ("plan", "guest_linux"): ""}
    assert play(RUNNER, event_name="pull_request", review_1="success", outputs=unanswered)["guest-linux"] == "success"


def test_the_guard_lifecycle_refuses_a_held_head_and_accepts_the_released_one() -> None:
    """`ci_state` of the guard with this repository's lifecycle configuration, on the check runs a held head and a
    released head produce (`play`)."""
    lifecycle = json.loads((ROOT / ".github/pr-guard.json").read_text(encoding="utf-8"))["lifecycle"]

    def state(
        review_1: str,
        *,
        release_run: str | None = None,
        outputs: Mapping[tuple[str, str], str] | None = None,
        statuses: list[dict[str, Any]] | None = None,
    ) -> list[str]:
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
            results = play(path, event_name="pull_request", review_1=review_1, outputs=outputs)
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
        github.set(f"/repos/{REPO}/commits/{HEAD}/statuses?per_page=100", 200, statuses or [])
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

    held = state("failure")
    assert "CI not green: .github/workflows/test.yml (failure)" in held
    assert "Required CI check not green: .github/workflows/test.yml / pytest" in held
    for name in ("review 1", "static", "web", "combine"):
        assert f"CI check not green: {name} (failure)" in held
    assert state("success") == []
    # the release workflow is ignored by the lifecycle like the guard itself: a failed or cancelled release run on the
    # head of the release pull request never holds it
    assert state("success", release_run="failure") == []
    assert state("success", release_run="cancelled") == []
    assert hold.CONFIG.release_workflow in lifecycle["ignored_workflows"]
    # ADR-817: a head is delegated only once the app's agent/ci is success; then every GitHub check passes without its
    # suites. Before that the gate holds it, which the held case above covers. A status another account posts later is
    # one more status of the head: anything but success blocks Ready.
    delegated = {**FULL, ("review-1", "delegated"): "true"}
    assert state("success", outputs=delegated, statuses=[status(state="success"), status(state="pending")]) == []
    late = [status(login="someone", state="failure"), status(state="success")]
    assert state("success", outputs=delegated, statuses=late) == ["CI status not green: agent/ci (failure)"]
