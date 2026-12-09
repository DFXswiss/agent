"""`scripts/review_hold.py` (ADR-863, amending ADR-854, ADR-823 and ADR-692): the heavy pull request CI of this
repository starts only when the pull request carries the label `CI` (or by a manual run).

The gate and the release decide through the guard's real GitHub client (`agent_cli.a38_guard.GitHubApi`) against a
mocked GitHub: only the label `CI` (or, for a head the platform CI checks, its `agent/ci` success) releases a run;
ready for review and the defect-free Review 1 comment of the author release nothing, no comment is read and no label is
set. The workflows are read as they are committed and their jobs are played through GitHub's `needs`/`if` rules for a
held, a released, an undecided and a manual run; the held state is then fed to the guard's real lifecycle check
(`agent_cli.pr_lifecycle.ci_state`) with this repository's `.github/pr-guard.json`.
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
        # ADR-854: the sweep still reads the completed runs of `platform-web`, held until then (`former_workflows`)
        self.set(
            f"/repos/{REPO}/actions/workflows/platform-web.yml/runs?event=pull_request&status=completed&per_page=100",
            200,
            {"workflow_runs": []},
        )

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


GATE_READS = [
    f"GET /repos/{REPO}/actions/workflows/platform-review-hold.yml",
    f"GET /repos/{REPO}/pulls/{NUMBER}",
]
"""The two reads of every gate of a head the platform CI does not check: the release workflow's state and the pull
request; no comment is ever read (ADR-863)."""


@pytest.mark.parametrize(
    "changes",
    [
        {"labels": [{"name": "CI"}]},
        {"labels": [{"name": "bug"}, {"name": "ci"}]},  # GitHub compares label names without case
        {"draft": False, "labels": [{"name": "CI"}]},
        {"labels": [{"name": "CI"}], "comments": [comment(review_body())]},
    ],
)
def test_the_label_ci_starts_the_run_without_reading_comments(changes: dict[str, Any]) -> None:
    """The owner's trigger (ADR-863, 2026-12-09): only the label `CI`; two reads, no comment is read."""
    github = GitHub(**changes)
    assert decide(github) == (True, hold.LABELLED)
    assert github.calls == GATE_READS


@pytest.mark.parametrize(
    ("changes", "case"),
    [
        ({}, "a draft without anything"),
        ({"draft": False}, "ready for review"),
        ({"comments": [comment(review_body())]}, "the defect-free Review 1 comment of exactly this head"),
        ({"draft": False, "comments": [comment(review_body())]}, "ready and Review 1 together"),
        ({"comments": [comment(review_body(second=True))]}, "a second review run"),
        ({"draft": None}, "no draft flag"),
        ({"labels": [{"name": "CI-later"}, {"name": None}, "CI", {"label": "CI"}]}, "labels that are not CI"),
        ({"labels": "CI"}, "labels that are no list"),
    ],
)
def test_neither_ready_for_review_nor_the_review_1_comment_starts_the_run(changes: dict[str, Any], case: str) -> None:
    """ADR-863: ready for review and the defect-free Review 1 comment no longer start the heavy suites; the gate does
    not even read the comments."""
    github = GitHub(**changes)
    assert decide(github) == (False, hold.HELD), case
    assert github.calls == GATE_READS, case


def test_unreadable_comments_do_not_matter_to_the_gate() -> None:
    github = GitHub()
    github.set(f"/repos/{REPO}/issues/{NUMBER}/comments?per_page=100", 403, {"message": "denied"})
    assert decide(github) == (False, hold.HELD)
    github.pull["labels"] = [{"name": "CI"}]
    assert decide(github) == (True, hold.LABELLED)


def test_a_pull_request_that_cannot_be_read_fails_the_gate() -> None:
    github = GitHub()
    github.set(f"/repos/{REPO}/pulls/{NUMBER}", 200, ["not an object"])
    with pytest.raises(hold.HoldError, match="pull request unavailable"):
        decide(github)


def test_a_fork_pull_request_starts_only_with_the_label() -> None:
    """A fork pull request: the author's Review 1 comment releases nothing; the label `CI`, which only an account with
    triage access can set, does."""
    github = GitHub(comments=[comment(review_body())], head_repo=FORK, draft=False)
    assert decide(github, head_repo=FORK) == (False, hold.HELD)
    github.pull["labels"] = [{"name": "CI"}]
    assert decide(github, head_repo=FORK) == (True, hold.LABELLED)


def test_a_release_pull_request_starts_its_suites_only_with_the_label_ci() -> None:
    """ADR-758: `develop` -> `staging` and `staging` -> `main` are the release pull requests. ADR-854, ADR-863: their
    heavy suites run only on request - the label `CI` -, never because of a comment, which is not even read, and never
    because they are ready for review; a held one names the release pull request in its reason."""
    assert hold.CONFIG.release_pairs == (("staging", "develop"), ("main", "staging"))
    for base_ref, head_ref in hold.CONFIG.release_pairs:
        github = GitHub(comments=[comment(review_body())])
        assert decide(github, base_ref=base_ref, head_ref=head_ref) == (False, hold.RELEASE_HELD)
        assert not any("/comments" in call for call in github.calls)
        github.pull["labels"] = [{"name": "CI"}]
        assert decide(github, base_ref=base_ref, head_ref=head_ref) == (True, hold.LABELLED)
        ready = GitHub(draft=False)
        assert decide(ready, base_ref=base_ref, head_ref=head_ref) == (False, hold.RELEASE_HELD)
    github = GitHub()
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
        (f"/repos/{REPO}/pulls/{NUMBER}", 403, "pull request unavailable"),
    ],
)
def test_an_unreadable_fact_holds_the_run(route: str, status: int, message: str) -> None:
    github = GitHub(labels=[{"name": "CI"}])
    github.set(route, status, {"message": "boom"})
    with pytest.raises(hold.HoldError, match=message):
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
    github = GitHub(labels=[{"name": "CI"}])
    github.set(STATUSES, 200, [status(state="success")])
    other = {"number": 9, "state": "open", "head": {"sha": HEAD}, "base": {"ref": "feature-x"}}
    github.set(PULLS_OF_HEAD, 200, [other])
    assert hold.gate(github.api, DELEGATING, event()) == (True, hold.LABELLED)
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
    github = GitHub(labels=[{"name": "CI"}], head_repo=FORK)
    github.set(STATUSES, 200, [status(state="success")])
    assert hold.gate(github.api, DELEGATING, event(head_repo=FORK)) == (True, hold.LABELLED)
    assert f"GET {STATUSES}" not in github.calls
    github.pull["labels"] = []
    assert hold.gate(github.api, DELEGATING, event(head_repo=FORK)) == (False, hold.HELD)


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


def test_a_release_pull_request_is_never_delegated() -> None:
    """ADR-817: the release pull request runs its suites here, also when the controller checks it under its release
    rule; its statuses are not even read. ADR-854: only the label `CI` starts them."""
    for state in ("pending", "failure", "success"):
        github = GitHub()
        github.set(STATUSES, 200, [status(state=state)])
        release = event(base_ref="staging", head_ref="develop")
        assert hold.gate(github.api, DELEGATING, release) == (False, hold.RELEASE_HELD)
        github.pull["labels"] = [{"name": "CI"}]
        assert hold.gate(github.api, DELEGATING, release) == (True, hold.LABELLED)
        assert f"GET {STATUSES}" not in github.calls


def test_a_delegating_gate_decides_a_head_without_the_apps_status_by_the_label_alone() -> None:
    """ADR-863: a head the platform does not check waits for the label also while delegation is on; its Review 1
    comment and ready for review release nothing."""
    github = GitHub(comments=[comment(review_body())], draft=False)
    github.set(STATUSES, 200, [])
    assert hold.gate(github.api, DELEGATING, event()) == (False, hold.HELD)
    assert not any("/comments" in call for call in github.calls)
    github.pull["labels"] = [{"name": "CI"}]
    assert hold.gate(github.api, DELEGATING, event()) == (True, hold.LABELLED)


def test_the_label_does_not_start_a_head_the_platform_checks() -> None:
    """ADR-823 meets ADR-817: the label `CI` starts the suites on GitHub only for a head the platform does not check;
    for one it checks, its `agent/ci` alone decides, so the suites never run twice. Without the app's status the label
    starts the run as ADR-863 says."""
    github = GitHub(labels=[{"name": "CI"}])
    github.set(STATUSES, 200, [status(state="pending")])
    assert hold.gate(github.api, DELEGATING, event()) == (False, hold.PLATFORM.format(state="pending"))
    assert f"GET /repos/{REPO}/pulls/{NUMBER}" not in github.calls
    github.set(STATUSES, 200, [status(state="success")])
    assert hold.gate(github.api, DELEGATING, event()) == (True, hold.DELEGATED)
    github.set(STATUSES, 200, [])
    assert hold.gate(github.api, DELEGATING, event())[0] is True


@pytest.mark.parametrize(("status_code", "data"), [(500, {"message": "boom"}), (200, ["not an object"])])
def test_unreadable_statuses_hold_the_run(status_code: int, data: Any) -> None:
    github = GitHub()
    github.set(STATUSES, status_code, data)
    with pytest.raises((GuardError, hold.HoldError)):
        hold.gate(github.api, DELEGATING, event())


# --- the release ----------------------------------------------------------------------------------------------------

TEST, RUNNER = hold.CONFIG.workflows
STATIC = ".github/workflows/platform-static.yml"
"""Lint, format and types: a light check that runs on every push and is never held (ADR-823)."""
WEB = ".github/workflows/platform-web.yml"
"""Lint, types, Vitest and build of the web client: a light check that runs on every push and is never held
(ADR-854)."""
RUNS = f"/repos/{REPO}/actions/runs?head_sha={HEAD}&event=pull_request&per_page=100"
LABELS = f"/repos/{REPO}/issues/{NUMBER}/labels"


def released(runs: list[dict[str, Any]], **kwargs: Any) -> GitHub:
    """A draft that carries the label `CI` (unless `labels` says otherwise) with `runs` for its current head."""
    kwargs.setdefault("labels", [{"name": hold.LABEL}])
    github = GitHub(**kwargs)
    github.set(RUNS, 200, {"total_count": len(runs), "workflow_runs": runs})
    return github


def held_jobs(github: GitHub, run_id: int, step: str | None = "skipped") -> None:
    github.set(f"/repos/{REPO}/actions/runs/{run_id}/jobs?filter=latest&per_page=100", 200, jobs(step))
    github.set(f"/repos/{REPO}/actions/runs/{run_id}", 200, run(run_id, TEST))


def test_the_light_checks_are_never_held() -> None:
    assert STATIC not in hold.CONFIG.workflows
    assert WEB not in hold.CONFIG.workflows
    assert hold.CONFIG.workflows == (TEST, RUNNER)
    assert hold.CONFIG.former_workflows == (WEB,)


def test_a_held_run_of_platform_web_from_before_adr_854_is_still_re_run() -> None:
    """Review 2 of #854: a head pushed before ADR-854 has a held `platform-web` run; once the trigger is met it is
    re-run with the others, so `web` does not stay skipped on that head until a new push."""
    github = released([run(2, TEST), run(5, WEB)])
    held_jobs(github, 2)
    held_jobs(github, 5)
    for run_id in (2, 5):
        github.set(f"/repos/{REPO}/actions/runs/{run_id}/rerun", 201, {})
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER) == ["rerun:2", "rerun:5"]
    sweep = sweep_github({TEST: [], WEB: [run(5, WEB, sha=LABELLED_HEAD, conclusion="success")]}, held={5})
    assert hold.sweep_numbers(sweep.api(), hold.CONFIG, REPO) == [13]


def test_the_release_re_runs_the_held_runs_of_the_labelled_head_and_sets_no_label() -> None:
    runs = [
        run(1, TEST, at=BEFORE),  # an older attempt of the same workflow and head: the newest decides
        run(2, TEST, conclusion="success"),  # held under ADR-823: its heavy jobs were skipped, the run succeeded
        run(3, RUNNER),
        run(6, ".github/workflows/other.yml"),  # not held by this rule
        run(7, RUNNER, sha=OLD),  # another head
        run(8, RUNNER, repo=FORK),  # another head repository
        run(5, WEB),  # held until ADR-854, but its gate passed
        run(9, STATIC),  # a light check: never held
    ]
    github = released(runs)
    held_jobs(github, 5, "success")
    held_jobs(github, 2)
    held_jobs(github, 3, "failure")  # held by the gate before ADR-823
    github.set(f"/repos/{REPO}/actions/runs/2/rerun", 201, {})
    github.set(f"/repos/{REPO}/actions/runs/3/rerun", 201, {})
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER) == ["rerun:2", "rerun:3"]
    assert github.posts == [f"/repos/{REPO}/actions/runs/2/rerun", f"/repos/{REPO}/actions/runs/3/rerun"]
    assert LABELS not in github.posts
    assert not any("/comments" in call for call in github.calls)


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
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER) == ["rerun:2"]


def test_the_release_leaves_a_run_whose_gate_passed() -> None:
    github = released([run(2, TEST), run(3, RUNNER)])
    held_jobs(github, 2, "success")
    held_jobs(github, 3, None)
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER) == []
    assert github.posts == []


def test_the_release_dry_run_writes_nothing() -> None:
    github = released([run(2, TEST)])
    held_jobs(github, 2)
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER, dry_run=True) == [
        "dry-run:rerun:2",
    ]
    assert github.posts == []


@pytest.mark.parametrize("labels", [[{"name": "CI"}], [{"name": "ci"}]])
def test_the_label_releases_without_reading_comments(labels: list[Any]) -> None:
    """The event `labeled` (CI), and the sweep for such a pull request: the held runs of the current head start again;
    no comment is read and no label is set."""
    github = released([run(2, TEST)], labels=labels, draft=False)
    held_jobs(github, 2)
    github.set(f"/repos/{REPO}/actions/runs/2/rerun", 201, {})
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER) == ["rerun:2"]
    assert not any("/comments" in call for call in github.calls)
    assert github.posts == [f"/repos/{REPO}/actions/runs/2/rerun"]


@pytest.mark.parametrize(
    "changes",
    [
        {"draft": False},
        {"comments": [comment(review_body())]},
        {"draft": False, "comments": [comment(review_body())]},
    ],
)
def test_ready_for_review_and_the_review_1_comment_release_nothing(changes: dict[str, Any]) -> None:
    """ADR-863: a held run of a pull request without the label stays held, also when it is ready for review or has the
    defect-free Review 1 comment of its head; no label is set, no comment and not even its runs are read."""
    github = released([run(2, TEST)], labels=[], **changes)
    held_jobs(github, 2)
    github.set(f"/repos/{REPO}/actions/runs/2/rerun", 201, {})
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER) == []
    assert github.posts == []
    assert github.calls == [f"GET /repos/{REPO}/pulls/{NUMBER}"]


def test_the_release_re_runs_nothing_without_the_label_or_for_a_closed_pull_request() -> None:
    github = released([run(2, TEST)], labels=[])
    held_jobs(github, 2)
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER) == []
    assert not any("/actions/" in call for call in github.calls)
    closed = released([run(2, TEST)], state="closed")
    assert hold.release_pull(closed.api(), hold.CONFIG, repo=REPO, number=NUMBER) == []
    assert github.posts == closed.posts == []
    assert not any("/actions/" in call for call in closed.calls)


def test_a_labelled_head_without_a_held_run_re_runs_nothing() -> None:
    """A labelled head whose suites ran and failed on their own stays among the failed runs the sweep reads; the release
    finds no held run there and re-runs nothing."""
    github = released([run(2, TEST), run(3, STATIC, status="in_progress")])
    held_jobs(github, 2, "success")
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER) == []
    assert not any("/comments" in call for call in github.calls)


@pytest.mark.parametrize(
    "now",
    [run(2, TEST, status="queued", conclusion=""), run(2, TEST, attempt=2)],
)
def test_a_run_another_release_already_started_is_not_an_error(now: dict[str, Any]) -> None:
    """The label's signal and the schedule can release the same head at once; GitHub refuses the second re-run."""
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
    ("labels", "statuses", "writes"),
    [
        ([], [status(state="pending")], []),
        ([{"name": "CI"}], [status(state="pending")], []),  # the label does not release a head the platform checks
        ([], [status(state="success")], ["rerun:2"]),  # its success does, whatever the label
        ([], [], []),  # no app status: the label decides, and there is none
        ([{"name": "CI"}], [], ["rerun:2"]),
    ],
)
def test_a_head_the_platform_checks_is_released_by_its_status_alone(
    labels: list[Any], statuses: list[Any], writes: list[str]
) -> None:
    """ADR-817 with ADR-863: an own head is released by the app's `agent/ci` success; without the app's status only the
    label releases it."""
    github = released([run(2, TEST)], labels=labels)
    held_jobs(github, 2)
    github.set(STATUSES, 200, statuses)
    github.set(f"/repos/{REPO}/actions/runs/2/rerun", 201, {})
    assert hold.release_pull(github.api(), DELEGATING, repo=REPO, number=NUMBER) == writes
    nothing_held = released([run(2, TEST)], labels=labels)
    held_jobs(nothing_held, 2, "success")
    nothing_held.set(STATUSES, 200, statuses)
    assert hold.release_pull(nothing_held.api(), DELEGATING, repo=REPO, number=NUMBER) == []
    assert f"GET {STATUSES}" not in nothing_held.calls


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


# --- release pull requests (ADR-854) --------------------------------------------------------------------------------

ALL_RUNS = f"/repos/{REPO}/actions/runs?head_sha={HEAD}&per_page=100"
DEVELOP_TIP = f"/repos/{REPO}/git/ref/heads/develop"
CI_LABEL = [{"name": "CI"}]


def dispatches(path: str) -> str:
    return f"/repos/{REPO}/actions/workflows/{path.rsplit('/', 1)[-1]}/dispatches"


def run_count(path: str) -> str:
    """GitHub's count of one workflow's runs, of any event, for the head."""
    return f"/repos/{REPO}/actions/workflows/{path.rsplit('/', 1)[-1]}/runs?head_sha={HEAD}&per_page=1"


def release_github(*, runs: list[dict[str, Any]] | None = None, tip: str = HEAD, **kwargs: Any) -> GitHub:
    """The release pull request `develop` -> `staging` (number NUMBER, head HEAD) with `runs` of any event; `tip` is
    the tip of `develop`. The list of all runs of the head is full of the default branch's other runs (every comment,
    schedule and status run carries its tip), so a run of a held workflow is found only by its own count."""
    github = GitHub(**kwargs)
    github.pull["base"] = {"sha": BASE, "ref": "staging"}
    github.pull["head"] = {"sha": HEAD, "ref": "develop", "repo": {"full_name": REPO}}
    listed = runs or []
    pulls = [item for item in listed if item["event"] == "pull_request"]
    github.set(RUNS, 200, {"total_count": len(pulls), "workflow_runs": pulls})
    others = [run(100 + index, ".github/workflows/a38-guard.yml") for index in range(100)]
    github.set(ALL_RUNS, 200, {"total_count": 100 + len(listed), "workflow_runs": others})
    for path in hold.CONFIG.workflows:
        mine = [item for item in listed if item["path"] == path and item["head_sha"] == HEAD]
        github.set(run_count(path), 200, {"total_count": len(mine), "workflow_runs": mine[:1]})
        github.set(dispatches(path), 204, None)
    github.set(DEVELOP_TIP, 200, {"ref": "refs/heads/develop", "object": {"sha": tip}})
    return github


@pytest.mark.parametrize("changes", [{}, {"draft": False}])
def test_a_release_pull_request_without_the_label_is_left_as_it_is(changes: dict[str, Any]) -> None:
    """No Review 1 releases a release pull request, so its comments are not even read, and ready for review is no
    request for it either: nothing starts."""
    github = release_github(comments=[comment(review_body())], **changes)
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER) == []
    assert github.posts == []
    assert not any("/comments" in call or "/actions/runs" in call for call in github.calls)


@pytest.mark.parametrize("changes", [{"labels": CI_LABEL}, {"labels": CI_LABEL, "draft": False}])
def test_a_release_pull_request_without_any_run_is_started_by_hand_on_its_branch(changes: dict[str, Any]) -> None:
    """The release automation opens it with the workflow token, which starts no run: the label `CI` starts every held
    workflow by hand on `develop`, whose tip is the head; a run of another head does not count."""
    github = release_github(runs=[run(9, TEST, sha=OLD) | {"event": "workflow_dispatch"}], **changes)
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER) == [
        "dispatch:test.yml",
        "dispatch:platform-runner.yml",
    ]
    assert github.posts == [dispatches(TEST), dispatches(RUNNER)]
    assert github.bodies == [{"ref": "develop"}, {"ref": "develop"}]
    assert not any("/comments" in call for call in github.calls)


def test_a_release_pull_request_re_runs_its_held_runs_and_starts_only_what_never_ran() -> None:
    manual = run(5, RUNNER, conclusion="success") | {"event": "workflow_dispatch"}
    github = release_github(runs=[run(2, TEST, conclusion="success"), manual], labels=CI_LABEL)
    held_jobs(github, 2)
    github.set(f"/repos/{REPO}/actions/runs/2/rerun", 201, {})
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER) == ["rerun:2"]
    assert f"GET {DEVELOP_TIP}" not in github.calls
    github = release_github(runs=[run(2, TEST, conclusion="success")], labels=CI_LABEL)
    held_jobs(github, 2)
    github.set(f"/repos/{REPO}/actions/runs/2/rerun", 201, {})
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER) == [
        "rerun:2",
        "dispatch:platform-runner.yml",
    ]


def test_a_held_run_hidden_among_the_default_branchs_other_runs_is_re_run_and_never_started_twice() -> None:
    """Review 1 of #854: the head of the release pull request is the default branch's tip, whose list of runs fills
    with the guard's and the release's runs; the held runs are found by each workflow's own count, never by that list,
    so no workflow runs twice."""
    github = release_github(
        runs=[run(2, TEST, conclusion="success"), run(3, RUNNER, conclusion="success")], labels=CI_LABEL
    )
    held_jobs(github, 2)
    held_jobs(github, 3)
    github.set(f"/repos/{REPO}/actions/runs/2/rerun", 201, {})
    github.set(f"/repos/{REPO}/actions/runs/3/rerun", 201, {})
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER) == ["rerun:2", "rerun:3"]
    assert not any("/dispatches" in post for post in github.posts)
    assert f"GET {ALL_RUNS}" not in github.calls


@pytest.mark.parametrize("data", [{"total_count": None}, {"total_count": "1"}, {}])
def test_an_unreadable_run_count_starts_nothing(data: dict[str, Any]) -> None:
    github = release_github(labels=CI_LABEL)
    github.set(run_count(TEST), 200, data)
    with pytest.raises(hold.HoldError, match=r"the run count of test\.yml is unreadable"):
        hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER)
    assert github.posts == []


def test_a_release_branch_that_moved_on_is_not_started_by_hand() -> None:
    """A manual run tests the branch's tip: once `develop` moved past the head, the new head's own pull request event
    starts its runs, and the old head gets none."""
    github = release_github(tip=OLD, labels=CI_LABEL)
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER) == []
    assert github.posts == []


def test_the_dry_run_names_the_manual_runs_and_starts_none() -> None:
    github = release_github(labels=CI_LABEL)
    assert hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER, dry_run=True) == [
        "dry-run:dispatch:test.yml",
        "dry-run:dispatch:platform-runner.yml",
    ]
    assert github.posts == []


def test_a_manual_run_github_refuses_is_an_error() -> None:
    """For example a branch whose workflow has no `workflow_dispatch` yet."""
    github = release_github(labels=CI_LABEL)
    github.set(dispatches(TEST), 422, {"message": "Workflow does not have 'workflow_dispatch' trigger"})
    with pytest.raises(hold.HoldError, match=r"manual run of test\.yml on develop answered HTTP 422"):
        hold.release_pull(github.api(), hold.CONFIG, repo=REPO, number=NUMBER)


def test_the_release_of_a_release_pull_request_never_reads_the_platforms_status() -> None:
    """ADR-817: a release pull request is never delegated, also when the controller posts `agent/ci` on its head."""
    github = release_github(runs=[run(2, TEST, conclusion="success")], labels=CI_LABEL)
    github.set(STATUSES, 200, [status(state="pending")])
    held_jobs(github, 2)
    github.set(f"/repos/{REPO}/actions/runs/2/rerun", 201, {})
    assert hold.release_pull(github.api(), DELEGATING, repo=REPO, number=NUMBER) == [
        "rerun:2",
        "dispatch:platform-runner.yml",
    ]
    assert f"GET {STATUSES}" not in github.calls


RELEASE_HEAD = "2" * 40


def release_sweep(labels: list[Any], *, draft: bool = True) -> GitHub:
    """One open pull request: the release pull request 20 (`develop` -> `staging`, opened by the release automation)
    with a held run of `test` and the platform's `agent/ci` success on its head."""
    github = GitHub()
    github.set(
        f"/repos/{REPO}/pulls?state=open&per_page=100",
        200,
        [
            {
                "number": 20,
                "head": {"sha": RELEASE_HEAD, "ref": "develop", "repo": {"full_name": REPO}},
                "base": {"ref": "staging"},
                "user": {"id": GITHUB_ACTIONS_BOT_ID},
                "draft": draft,
                "labels": labels,
            }
        ],
    )
    github.set(completed_route(TEST), 200, {"workflow_runs": [run(1, TEST, sha=RELEASE_HEAD, conclusion="success")]})
    github.set(completed_route(RUNNER), 200, {"workflow_runs": []})
    github.set(jobs_route(1), 200, jobs("skipped"))
    github.set(f"/repos/{REPO}/commits/{RELEASE_HEAD}/statuses?per_page=100", 200, [status(state="success")])
    for path, count in ((TEST, 1), (RUNNER, 1)):
        github.set(release_count(path), 200, {"total_count": count, "workflow_runs": []})
    return github


def release_count(path: str) -> str:
    """GitHub's count of one workflow's runs for the head of the release pull request 20."""
    return f"/repos/{REPO}/actions/workflows/{path.rsplit('/', 1)[-1]}/runs?head_sha={RELEASE_HEAD}&per_page=1"


@pytest.mark.parametrize("config", [hold.CONFIG, DELEGATING])
def test_the_sweep_names_a_held_release_pull_request_only_with_its_trigger(config: Any) -> None:
    """Neither a comment nor the platform's status releases it (ADR-854, ADR-817): neither is read; nor does ready for
    review."""
    for labels, draft, numbers in (([], True, []), ([], False, []), (CI_LABEL, True, [20])):
        github = release_sweep(labels, draft=draft)
        assert hold.sweep_numbers(github.api(), config, REPO) == numbers
        assert not any("/statuses" in call or "/comments" in call for call in github.calls)


def test_the_sweep_tries_a_triggered_release_pull_request_again_whose_suite_never_started() -> None:
    """Review 2 of #854: a start by hand that failed (or a lost signal) leaves a labelled release pull request without
    any run of a held workflow; the sweep names it, so its release starts the suite again. One whose workflows all ran
    is not named, nor one without its trigger; a count it cannot read names it, so its release names the error."""
    github = release_sweep(CI_LABEL)
    github.set(completed_route(TEST), 200, {"workflow_runs": []})
    assert hold.sweep_numbers(github.api(), hold.CONFIG, REPO) == []
    github.set(release_count(RUNNER), 200, {"total_count": 0, "workflow_runs": []})
    assert hold.sweep_numbers(github.api(), hold.CONFIG, REPO) == [20]
    github.set(release_count(TEST), 500, {"message": "boom"})
    assert hold.sweep_numbers(github.api(), hold.CONFIG, REPO) == [20]
    untriggered = release_sweep([])
    untriggered.set(release_count(TEST), 200, {"total_count": 0, "workflow_runs": []})
    assert hold.sweep_numbers(untriggered.api(), hold.CONFIG, REPO) == []
    assert not any("/runs?head_sha=" in call for call in untriggered.calls)


def test_the_sweep_checks_the_release_pull_requests_within_its_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    github = release_sweep(CI_LABEL)
    github.set(completed_route(TEST), 200, {"workflow_runs": []})
    github.set(release_count(RUNNER), 200, {"total_count": 0, "workflow_runs": []})
    monkeypatch.setattr(hold, "SWEEP_READS", 1)
    assert hold.sweep_numbers(github.api(), hold.CONFIG, REPO) == []
    assert f"GET {release_count(RUNNER)}" not in github.calls
    # Review 2 of #854: the release pull requests are checked before the held drafts spend the reads
    drafts = release_sweep(CI_LABEL)
    drafts.set(release_count(RUNNER), 200, {"total_count": 0, "workflow_runs": []})
    route = drafts.routes[f"/repos/{REPO}/pulls?state=open&per_page=100"]
    assert isinstance(route, tuple)
    pulls = route[1]
    pulls.append({"number": 30, "head": {"sha": OLD}, "user": {"id": AUTHOR}, "draft": True, "labels": []})
    newer = run(31, TEST, sha=OLD, conclusion="success", at="2026-12-07T12:00:00Z")
    drafts.set(completed_route(TEST), 200, {"workflow_runs": [newer]})
    drafts.set(jobs_route(31), 200, jobs("skipped"))
    monkeypatch.setattr(hold, "SWEEP_READS", 2)
    assert hold.sweep_numbers(drafts.api(), hold.CONFIG, REPO) == [20]
    assert jobs_route(31) not in " ".join(drafts.calls)
    monkeypatch.setattr(hold, "SWEEP_PULLS", 0)
    monkeypatch.setattr(hold, "SWEEP_READS", 10)
    assert hold.sweep_numbers(github.api(), hold.CONFIG, REPO) == []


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
    comment), 13 (a draft with the label `CI`), 14 (ready for review), 12 (no author, which the release no longer needs)
    and two that cannot be read (a number that is no integer, no head SHA). Only 13 carries the label `CI`. `runs` are
    the completed runs of each held workflow; the runs in `held` have their step `review 1` skipped, every other run's
    passed."""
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
    for path in (*hold.CONFIG.workflows, *hold.CONFIG.former_workflows):
        mine = runs.get(path, [])
        github.set(completed_route(path), 200, {"workflow_runs": mine})
        for item in mine:
            github.set(jobs_route(item["id"]), 200, jobs("skipped" if item["id"] in held else "success"))
    for status_ in ("queued", "in_progress"):
        github.set(STALE.format(status=status_), 200, {"workflow_runs": []})
    return github


STALE = "/repos/" + REPO + "/actions/runs?event=pull_request&status={status}&per_page=100"


def test_the_sweep_cancels_the_runs_of_heads_no_open_pull_request_has() -> None:
    """ADR-817: a closed pull request's queued and running runs of the held workflows and of the guard's event signal
    are cancelled; a run of an open pull request's current head, a push and another workflow are left alone."""
    github = sweep_github({}, held=set())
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
    # a comment, the signal or a dispatch for one pull request releases only; it cancels nothing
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
    # an open pull request that cannot be read (pull request 10 of the fixture has no head SHA): nothing is cancelled,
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
    github = sweep_github({}, held=set())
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


def delegated_sweep() -> GitHub:
    """Open pull requests 11 (a draft of this repository, head `c...`, no comment), 13 (a fork's draft, head `d...`)
    and 15 (this repository, head `9...`, the label `CI`), each with a held run of `test`."""
    own, fork, labelled_ = "c" * 40, "d" * 40, "9" * 40
    github = sweep_github(
        {TEST: [run(4, TEST, sha=own), run(5, TEST, sha=fork), run(6, TEST, sha=labelled_)]}, held={4, 5, 6}
    )
    base = {"ref": "develop"}
    github.set(
        f"/repos/{REPO}/pulls?state=open&per_page=100",
        200,
        [
            {"number": 11, "head": {"sha": own, "repo": {"full_name": REPO}}, "user": {"id": AUTHOR}, "base": base},
            {"number": 13, "head": {"sha": fork, "repo": {"full_name": FORK}}, "user": {"id": AUTHOR}, "base": base},
            {
                "number": 15,
                "head": {"sha": labelled_, "repo": {"full_name": REPO}},
                "user": {"id": AUTHOR},
                "base": base,
                "labels": [{"name": "CI"}],
            },
        ],
    )
    for sha in (own, labelled_):
        github.set(f"/repos/{REPO}/commits/{sha}/pulls?per_page=100", 200, [])
    github.set(DEFINITION, 200, {"encoding": "base64", "content": base64.b64encode(CI_JSON).decode()})
    return github


def test_the_sweep_names_a_delegated_head_the_platform_passed() -> None:
    """ADR-817: a held head the platform CI checks is named once the app's `agent/ci` is `success` (a missed status
    event), whatever its label; a fork's head is not asked, and statuses it cannot read name the pull request for its
    release to report."""
    github = delegated_sweep()
    own = f"/repos/{REPO}/commits/{'c' * 40}/statuses?per_page=100"
    labelled_ = f"/repos/{REPO}/commits/{'9' * 40}/statuses?per_page=100"
    github.set(own, 200, [status(state="pending")])
    github.set(labelled_, 200, [status(state="pending")])
    # the label does not release a head the platform checks: only its success does
    assert hold.sweep_numbers(github.api(), DELEGATING, REPO) == []
    github.set(own, 200, [status(state="success")])
    assert hold.sweep_numbers(github.api(), DELEGATING, REPO) == [11]
    # switched off: no status is read, and the label releases as ADR-823 says
    github.calls.clear()
    assert hold.sweep_numbers(github.api(), hold.CONFIG, REPO) == [15]
    assert not any("/statuses" in call for call in github.calls)
    # a head without the app's status is decided by its trigger
    github.set(labelled_, 200, [])
    assert hold.sweep_numbers(github.api(), DELEGATING, REPO) == [11, 15]
    github.set(own, 200, ["not an object"])
    assert hold.sweep_numbers(github.api(), DELEGATING, REPO) == [11, 15]
    assert not any(f"/commits/{'d' * 40}/statuses" in call for call in github.calls)
    # an own head without the app's status and without the label is not named, whatever else it has (ADR-863)
    github.set(own, 200, [])
    assert hold.sweep_numbers(github.api(), DELEGATING, REPO) == [15]
    # the fork's draft without the label costs no read at all (ADR-863)
    assert jobs_route(5) not in " ".join(github.calls)
    assert not any("/comments" in call for call in github.calls)


def test_the_sweep_counts_the_reads_of_the_platforms_status(monkeypatch: pytest.MonkeyPatch) -> None:
    """The statuses, the pull requests of the head and the base's definition take `_PLATFORM_READS` of the budget; a
    budget that cannot pay them stops the sweep before it reads them."""
    github = delegated_sweep()
    # pull request 15 has the newest run; without the app's status its label releases it
    github.set(f"/repos/{REPO}/commits/{'9' * 40}/statuses?per_page=100", 200, [])
    monkeypatch.setattr(hold, "SWEEP_READS", 1 + hold._PLATFORM_READS)
    assert hold.sweep_numbers(github.api(), DELEGATING, REPO) == [15]
    monkeypatch.setattr(hold, "SWEEP_READS", hold._PLATFORM_READS)
    github.calls.clear()
    assert hold.sweep_numbers(github.api(), DELEGATING, REPO) == []
    assert sum("/jobs" in call for call in github.calls) == 1
    assert not any("/statuses" in call for call in github.calls)


def test_the_sweep_names_only_labelled_pull_requests_with_a_held_run() -> None:
    """ADR-863: a held run whose pull request is ready for review or has its Review 1 comment is not named; such a pull
    request costs the sweep no read at all, and no comment is read."""
    github = sweep_github(
        {
            TEST: [
                run(1, TEST, conclusion="success"),  # pull request 7: held, its Review 1 posted
                run(7, TEST, sha="d" * 40),  # pull request 12: held, no label
                run(8, TEST, sha="e" * 39 + "f"),  # no open pull request has this head
                run(9, TEST, sha=LABELLED_HEAD, conclusion="success"),  # pull request 13: labelled, held
            ],
            RUNNER: [
                run(4, RUNNER, sha="c" * 40),  # pull request 11: held, no comment
                run(10, RUNNER, sha=READY_HEAD, conclusion="success"),  # pull request 14: ready, held
                run(5, RUNNER, sha=OLD, conclusion="cancelled"),  # pull request 8: held, its Review 1 posted
                run(6, RUNNER, sha=LABELLED_HEAD, at=BEFORE),  # a second held run of pull request 13 names it once
            ],
        },
        held={1, 4, 5, 6, 7, 8, 9, 10},
    )
    assert hold.sweep_numbers(github.api(), hold.CONFIG, REPO) == [13]
    assert not any("/comments" in call for call in github.calls)
    for run_id in (1, 4, 5, 7, 10):
        assert jobs_route(run_id) not in " ".join(github.calls), run_id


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
    count: int, *, labelled: set[int], reviewed: set[int] | None = None, held: set[int] | None = None
) -> GitHub:
    """`count` open pull requests 100.. with one completed run of `test` each, the newest last; those in `labelled`
    carry the label `CI`, those in `reviewed` have their Review 1 posted (which releases nothing, ADR-863), and the runs
    of those in `held` (all by default) are held."""
    reviewed = reviewed or set()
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
    github.set(completed_route(RUNNER), 200, {"workflow_runs": []})
    return github


def test_the_sweep_finds_a_labelled_head_behind_newer_pushes_without_the_label() -> None:
    """The pull requests still being pushed have the newest held runs, some with their Review 1 posted; the labelled
    one whose release was missed is older and is still found, and the others cost no read."""
    github = many_held(12, labelled={101}, reviewed=set(range(102, 112)))
    assert hold.sweep_numbers(github.api(), hold.CONFIG, REPO) == [101]
    assert sum("/jobs" in call for call in github.calls) == 1
    assert not any("/comments" in call for call in github.calls)


def test_the_sweep_finds_an_old_held_run_behind_more_labelled_pull_requests_than_it_names() -> None:
    """Review 2 of #823: more than `SWEEP_PULLS` labelled pull requests whose newest runs ran, and one older labelled
    pull request whose run is held: only that one is named, and the others take no place."""
    count = hold.SWEEP_PULLS + 5
    numbers = set(range(100, 100 + count))
    github = many_held(count, labelled=numbers, held={100})
    assert hold.sweep_numbers(github.api(), hold.CONFIG, REPO) == [100]
    assert not any("/comments" in call for call in github.calls)


def test_the_sweep_releases_at_most_sweep_pulls_and_reads_at_most_sweep_reads() -> None:
    count = hold.SWEEP_PULLS + 5
    everyone = many_held(count, labelled=set(range(100, 100 + count)))
    newest = list(range(100 + count - hold.SWEEP_PULLS, 100 + count))
    assert hold.sweep_numbers(everyone.api(), hold.CONFIG, REPO) == newest
    # labelled pull requests whose runs all ran: one read each (its jobs) until the budget is spent
    many = hold.SWEEP_READS + 5
    ran = many_held(many, labelled=set(range(100, 100 + many)), held=set())
    assert hold.sweep_numbers(ran.api(), hold.CONFIG, REPO) == []
    assert sum("/jobs" in call for call in ran.calls) == hold.SWEEP_READS
    # nobody labelled, everybody reviewed: no read at all (ADR-863)
    nobody = many_held(many, labelled=set(), reviewed=set(range(100, 100 + many)))
    assert hold.sweep_numbers(nobody.api(), hold.CONFIG, REPO) == []
    assert not any("/comments" in call or "/jobs" in call for call in nobody.calls)


def test_the_sweep_stops_between_two_runs_of_a_head_when_the_budget_is_spent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hold, "SWEEP_READS", 1)
    github = sweep_github(
        {TEST: [run(1, TEST, sha=LABELLED_HEAD)], RUNNER: [run(2, RUNNER, sha=LABELLED_HEAD, at=BEFORE)]}, held={2}
    )
    assert hold.sweep_numbers(github.api(), hold.CONFIG, REPO) == []
    assert jobs_route(2) not in " ".join(github.calls)


def test_the_sweep_skips_runs_it_cannot_identify_and_names_a_pull_request_whose_jobs_it_cannot_read() -> None:
    github = sweep_github(
        {
            TEST: [run(1, TEST) | {"id": "1"}, run(2, TEST, sha=LABELLED_HEAD) | {"run_attempt": None}],
            RUNNER: [run(3, RUNNER, sha=LABELLED_HEAD, at=BEFORE)],
        },
        held=set(),
    )
    github.set(jobs_route(3), 403, {"message": "denied"})
    assert hold.sweep_numbers(github.api(), hold.CONFIG, REPO) == [13]


def test_a_sweep_whose_run_list_is_malformed_names_nothing() -> None:
    github = sweep_github({}, held=set())
    github.set(completed_route(RUNNER), 200, {"workflow_runs": None})
    with pytest.raises(hold.HoldError, match="workflow runs is not a list"):
        hold.sweep_numbers(github.api(), hold.CONFIG, REPO)
    github.set(completed_route(RUNNER), 200, {"workflow_runs": [{"head_sha": None}]})
    assert hold.sweep_numbers(github.api(), hold.CONFIG, REPO) == []


@pytest.mark.parametrize(
    ("event_name", "payload", "numbers"),
    [
        # ADR-863: a comment, also the Review 1 comment of a pull request, names nothing
        ("issue_comment", {"issue": {"number": 7, "pull_request": {}}, "comment": {"body": review_body()}}, []),
        ("issue_comment", {"issue": {"number": 7}}, []),
        ("issue_comment", {"issue": None}, []),
        # a workflow_run of anything but the signal names nothing
        ("workflow_run", {"workflow_run": run(1, TEST) | {"head_branch": "feature"}}, []),
        ("workflow_dispatch", {"inputs": {"pr": "7"}}, [7]),
        ("workflow_dispatch", {"inputs": {"pr": "0"}}, []),
        ("workflow_dispatch", {"inputs": {"pr": "x"}}, []),
        ("workflow_dispatch", {"inputs": {"pr": "²"}}, []),  # a digit int() cannot read
        ("workflow_dispatch", {"inputs": {"pr": "", "all_open": "true"}}, [13]),
        ("workflow_dispatch", {"inputs": {"all_open": True}}, [13]),
        ("workflow_dispatch", {}, []),
        ("schedule", {}, [13]),
        ("push", {}, []),
        # the signal of the label `CI`: the open pull request of the run's head and head repository, found through the
        # API (pull request 13: the head `f...` of this repository; 14 has another head)
        ("workflow_run", {"workflow_run": signal_run()}, [13]),
        ("workflow_run", {"workflow_run": signal_run(path=SIGNAL + "@refs/heads/develop")}, [13]),
        ("workflow_run", {"workflow_run": signal_run(conclusion="skipped")}, []),  # another label skipped the signal
        ("workflow_run", {"workflow_run": signal_run(event="push")}, []),
        ("workflow_run", {"workflow_run": signal_run(repo=FORK)}, []),  # no open pull request of that fork's head
        ("workflow_run", {"workflow_run": signal_run(sha="x")}, []),
        ("workflow_run", {"workflow_run": signal_run() | {"path": None}}, []),
        ("workflow_run", {"workflow_run": signal_run() | {"head_repository": {"full_name": None}}}, []),
        # ADR-817: the platform CI's agent/ci success names the open pull requests of that head; who posted it is
        # checked by their release
        ("status", {"context": "agent/ci", "state": "success", "sha": OLD}, [8]),
        ("status", {"context": "agent/ci", "state": "success", "sha": "f" * 39 + "0"}, []),
        ("status", {"context": "agent/ci", "state": "pending", "sha": HEAD}, []),
        ("status", {"context": "agent/migrations", "state": "success", "sha": HEAD}, []),
        ("status", {"context": "agent/ci", "state": "success", "sha": None}, []),
    ],
)
def test_each_release_event_names_the_pull_requests_it_may_release(
    event_name: str, payload: dict[str, Any], numbers: list[int]
) -> None:
    """The held run of pull request 7 (its Review 1 posted, no label) is never named; that of pull request 13 (the label
    `CI`) is named by the sweep."""
    github = sweep_github({TEST: [run(1, TEST), run(2, TEST, sha=LABELLED_HEAD)]}, held={1, 2})
    found = hold.event_numbers(github.api(), hold.CONFIG, event_name=event_name, payload=payload, repo=REPO)
    assert found == numbers
    assert not any("/comments" in call for call in github.calls)


def test_a_failure_to_find_the_pull_requests_is_an_error_of_the_result_not_an_exception() -> None:
    github = GitHub()
    github.set(f"/repos/{REPO}/pulls?state=open&per_page=100", 502, {"message": "Bad Gateway"})
    result = hold.release(github.api(), hold.CONFIG, event_name="schedule", payload={}, repo=REPO)
    assert result == {"ok": False, "writes": [], "errors": ["schedule: GitHub API HTTP 502 while paginating"]}
    # ADR-863: a comment releases nothing and reads nothing, whatever its payload
    calls = len(github.calls)
    comment_event = hold.release(
        github.api(), hold.CONFIG, event_name="issue_comment", payload={"issue": None}, repo=REPO
    )
    assert comment_event == {"ok": True, "writes": [], "errors": []}
    assert len(github.calls) == calls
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


def test_one_pull_request_that_fails_does_not_stop_the_others() -> None:
    github = sweep_github({TEST: [run(2, TEST), run(3, TEST, sha=LABELLED_HEAD)]}, held={2, 3})
    # pull request 7 carries the label `CI` as well
    route = github.routes[f"/repos/{REPO}/pulls?state=open&per_page=100"]
    assert isinstance(route, tuple)
    route[1][0]["labels"] = CI_LABEL
    github.pull["labels"] = CI_LABEL
    github.set(RUNS, 200, {"workflow_runs": [run(2, TEST)]})
    held_jobs(github, 2)
    github.set(f"/repos/{REPO}/actions/runs/2/rerun", 201, {})
    # pull request 13 is unreadable
    result = hold.release(github.api(), hold.CONFIG, event_name="schedule", payload={}, repo=REPO)
    assert result == {
        "ok": False,
        "writes": ["rerun:2"],
        # the fixture's open pull request 10 cannot be read: the sweep cancels no run (ADR-817)
        "errors": [
            "#13: GitHub API not found (404) for /repos/o/r/pulls/13",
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
    # ADR-863: the defect-free Review 1 comment does not start the run; the label does
    github.set(f"/repos/{REPO}/issues/{NUMBER}/comments?per_page=100", 200, [comment(review_body())])
    assert hold.main(["gate"], env=gate_env(tmp_path), api_factory=factory) == 1
    capsys.readouterr()
    github.pull["labels"] = [{"name": "CI"}]
    assert hold.main(["gate"], env=gate_env(tmp_path), api_factory=factory) == 0
    assert f"review 1: {hold.LABELLED} ({HEAD[:12]})" in capsys.readouterr().out
    # without a summary file the hold is still printed
    github.pull["labels"] = []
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
    summary = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert "Set the label `CI` (or run the workflow by hand); platform-review-hold then starts" in summary
    assert "Ready for review and the Review 1 comment start nothing (ADR-863)." in summary
    github.pull["labels"] = [{"name": "CI"}]
    assert hold.main(argv, env=gate_env(tmp_path), api_factory=factory) == 0
    assert output.read_text(encoding="utf-8") == "released=false\nreleased=true\n"
    assert f"CI trigger: {hold.LABELLED} ({HEAD[:12]}): heavy CI starts" in capsys.readouterr().out
    # a gate that cannot decide fails its step and writes no output, so the deciding jobs run and fail
    github.set(f"/repos/{REPO}/pulls/{NUMBER}", 404, {"message": "Not Found"})
    assert hold.main(argv, env=gate_env(tmp_path), api_factory=factory) == 1
    assert output.read_text(encoding="utf-8") == "released=false\nreleased=true\n"
    assert "::error title=review 1::pull request unavailable" in capsys.readouterr().out


def test_the_gate_command_names_a_delegated_head_in_its_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """ADR-817: a head the platform CI passed writes `released=true` and `delegated=true`, which the job `review 1`
    passes on; one it checks and has not passed writes `released=false`, so its heavy jobs are skipped; the gate before
    ADR-823's output (exit code only) writes no `delegated`, so such a head runs its suites here."""
    github = GitHub()
    factory = lambda token: GitHubApi(token, request_fn=github.request)  # noqa: E731
    output = tmp_path / "output"
    argv = ["gate", "--output", str(output)]
    github.set(STATUSES, 200, [status(state="pending")])
    assert hold.main(argv, env=gate_env(tmp_path), api_factory=factory, config=DELEGATING) == 0
    assert output.read_text(encoding="utf-8") == "released=false\n"
    held = hold.PLATFORM.format(state="pending")
    assert f"CI trigger: {held} ({HEAD[:12]}): heavy CI held" in capsys.readouterr().out
    assert held in (tmp_path / "summary.md").read_text(encoding="utf-8")
    output.unlink()
    github.set(STATUSES, 200, [status(state="success")])
    assert hold.main(argv, env=gate_env(tmp_path), api_factory=factory, config=DELEGATING) == 0
    assert output.read_text(encoding="utf-8") == "released=true\ndelegated=true\n"
    assert f"CI trigger: {hold.DELEGATED} ({HEAD[:12]}): heavy CI starts" in capsys.readouterr().out
    assert hold.DELEGATED in (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert hold.main(["gate"], env=gate_env(tmp_path), api_factory=factory, config=DELEGATING) == 0
    assert f"review 1: {hold.DELEGATED}" in capsys.readouterr().out
    assert output.read_text(encoding="utf-8") == "released=true\ndelegated=true\n"


def test_the_gate_command_tells_how_a_held_release_pull_request_starts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Review 2 of #854: a held release pull request is never delegated; its step summary names the label `CI`, the one
    request that starts it (ADR-854), not the platform CI."""
    github = GitHub(draft=False)
    factory = lambda token: GitHubApi(token, request_fn=github.request)  # noqa: E731
    output = tmp_path / "output"
    env = gate_env(tmp_path, HOLD_BASE_REF="staging", HOLD_HEAD_REF="develop")
    assert hold.main(["gate", "--output", str(output)], env=env, api_factory=factory) == 0
    assert output.read_text(encoding="utf-8") == "released=false\n"
    assert f"CI trigger: {hold.RELEASE_HELD} ({HEAD[:12]}): heavy CI held" in capsys.readouterr().out
    summary = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert f"{hold.RELEASE_HELD} (`{HEAD}`): the heavy jobs are skipped. Set the label `CI`;" in summary
    assert "platform CI" not in summary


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
    # ADR-863: a comment event releases nothing, also for a labelled pull request
    assert hold.main(["release"], env=env, api_factory=factory) == 0
    assert json.loads(capsys.readouterr().out) == {"errors": [], "ok": True, "writes": []}
    assert github.posts == []
    payload.write_text(json.dumps({"inputs": {"pr": str(NUMBER)}}), encoding="utf-8")
    env["GITHUB_EVENT_NAME"] = "workflow_dispatch"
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
        assert job["outputs"] == {
            "released": "${{ steps.gate.outputs.released }}",
            "delegated": "${{ steps.gate.outputs.delegated }}",  # ADR-817: the platform CI passed this head
        }, path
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
        # the read-only token may read the pull request, its comments and the head's statuses (ADR-817), and nothing is
        # writable
        assert data["permissions"] == {
            "contents": "read",
            "actions": "read",
            "pull-requests": "read",
            "issues": "read",
            "statuses": "read",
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


@pytest.mark.parametrize("path", [STATIC, WEB])
def test_the_light_checks_run_on_every_push_without_a_gate(path: str) -> None:
    """ADR-823 and ADR-854: lint, format, types and the web client's unit tests and build run on every push of a pull
    request and of develop, staging and main, in one job of at most nine minutes."""
    data = workflow(path)
    assert data["permissions"] == {"contents": "read"}
    assert set(data[True]) == {"pull_request", "push"}
    assert data[True]["push"] == {"branches": ["develop", "staging", "main"]}
    (job,) = data["jobs"].values()
    assert "needs" not in job
    assert "if" not in job
    assert job["timeout-minutes"] <= 9
    assert not any("review_hold" in str(step) or step.get("name") == hold.STEP for step in job["steps"])
    assert not any("if" in step for step in job["steps"])


HEAVY = (TEST, RUNNER, ".github/workflows/platform-guest-linux.yml", ".github/workflows/platform-web-e2e.yml")
"""The heavy suites (ADR-854, ADR-863): they run only on request - the label `CI` on a pull request, or a manual run -,
never on a push to a branch, on a schedule, on ready for review or on the Review 1 comment."""


@pytest.mark.parametrize("path", HEAVY)
def test_a_heavy_suite_never_starts_on_a_push_or_a_schedule(path: str) -> None:
    triggers = set(workflow(path)[True])
    assert "workflow_dispatch" in triggers, path
    assert not {"push", "schedule", "workflow_run", "merge_group"} & triggers, path
    assert triggers <= {"pull_request", "workflow_dispatch", "workflow_call"}, path
    # a pull request run waits for its trigger in the job `review 1`; only the reusable guest tests and the end-to-end
    # suite have no pull request event at all
    assert ("pull_request" in triggers) is (path in hold.CONFIG.workflows), path


def test_the_release_workflow_starts_on_the_signal_and_its_schedule_never_on_a_comment() -> None:
    release = workflow(hold.CONFIG.release_workflow)
    # workflow_run names only the signal: every run, also a skipped one, leaves a check run on the head of the release
    # pull request, and the completion of every suite run would add one; `status` (ADR-817): the platform CI's agent/ci
    # success releases a delegated head; no `issue_comment` (ADR-863): a comment releases nothing
    assert set(release[True]) == {"workflow_run", "status", "schedule", "workflow_dispatch"}
    assert release[True]["workflow_run"] == {"workflows": ["platform ci signal"], "types": ["completed"]}
    assert workflow(SIGNAL)["name"] == "platform ci signal"
    assert release[True]["schedule"] == [{"cron": "7,37 * * * *"}]
    # it sets no label (ADR-863): nothing is writable but re-runs and manual runs; statuses: the platform CI's (ADR-817)
    assert release["permissions"] == {
        "actions": "write",
        "contents": "read",
        "issues": "read",
        "pull-requests": "read",
        "statuses": "read",
    }
    assert "issue_comment" not in hold._EVENTS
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
    """GitHub restricts pull_request_target on public repositories: the label `CI` reaches the release through this
    permissionless signal, as pull request events reach the guard through `a38 pr event`. Ready for review is no
    request any more (ADR-863), so the signal does not listen for it."""
    signal = workflow(SIGNAL)
    assert signal[True] == {"pull_request": {"types": ["labeled"]}}
    assert signal["permissions"] == {}
    (job,) = signal["jobs"].values()
    assert job["if"] == "github.event.label.name == 'CI'"
    (step,) = job["steps"]
    assert "uses" not in step
    assert "${{" not in step["run"]  # the event's values reach the step as data only
    assert not any(
        "pull_request_target" in str(workflow(path).get(True)) for path in (SIGNAL, hold.CONFIG.release_workflow)
    )


@pytest.mark.parametrize(
    ("action", "label", "starts"),
    [("labeled", "CI", True), ("labeled", "ci", True), ("labeled", "bug", False), ("ready_for_review", "", False)],
)
def test_the_signal_job_runs_only_for_the_label_ci(action: str, label: str, starts: bool) -> None:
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
        ("workflow_run", {"workflow_run": {"conclusion": "success"}}, True),
        ("workflow_run", {"workflow_run": {"conclusion": "skipped"}}, False),  # the signal of another label
        ("workflow_run", {"workflow_run": {"conclusion": "failure"}}, False),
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
    assert "comment" not in text  # ADR-863: no comment starts the release
    text = text.replace(
        "github.event.workflow_run.conclusion", repr(github_event.get("workflow_run", {}).get("conclusion", ""))
    )
    for key in ("context", "state"):
        text = text.replace(f"github.event.{key}", repr(str(github_event.get(key, ""))))
    text = text.replace("github.event_name", repr(event_name))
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
_STEP_OUTPUT = re.compile(r"steps\.([A-Za-z0-9_-]+)\.outputs\.([A-Za-z0-9_-]+)")
_STATUS = ("always()", "cancelled()", "success()", "failure()")
# The outputs of the `scope` jobs of test.yml and platform-runner.yml and of the job `plan` of platform-runner.yml: a
# change that needs every test (also every manual run), one of Markdown files alone in the platform areas (no legacy
# suite; the docs job instead of the shards and the guest tests), and a code change whose selection leaves the Linux
# guest tests out (#621).
FULL = {
    ("scope", "code"): "true",
    ("scope", "legacy"): "true",
    ("scope", "readers"): "",
    ("plan", "guest_linux"): "true",
}
NARROW = {("scope", "code"): "false", ("scope", "legacy"): "false", ("scope", "readers"): ""}
SELECTED = {**FULL, ("plan", "guest_linux"): "false"}
SCOPES = {"full": FULL, "narrow": NARROW, "selected": SELECTED}
GATES = {
    "released": ("success", "true"),
    "held": ("success", "false"),
    "undecided": ("failure", ""),
    "delegated": ("success", "true"),
}
"""How the step `CI trigger` ends and what it answers as `released`: the trigger met (also every manual run), not met, a
gate that could not decide (a fact it cannot read), and a head the platform CI passed (ADR-817: also
`delegated=true`)."""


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
    delegated = "true" if gate == "delegated" else ""
    answered = {
        **(FULL if outputs is None else outputs),
        ("steps.gate", "released"): released,
        ("steps.gate", "delegated"): delegated,
    }
    results: dict[str, str] = {}
    pending = list(jobs_)
    while pending:
        name = next(n for n in pending if all(need in results for need in _needs(jobs_[n])))
        pending.remove(name)
        job = jobs_[name]
        needs = {need: results[need] for need in _needs(job)}
        # a job's outputs exist only once it ran; `review 1` answers what its step `CI trigger` wrote
        known = {
            **answered,
            ("review-1", "released"): released if results.get("review-1") else "",
            ("review-1", "delegated"): delegated if results.get("review-1") else "",
        }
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
DECIDING = {TEST: "pytest", RUNNER: "combine"}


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
        (".github/workflows/platform-guest-linux.yml", "guest-linux"),
    ],
)
def test_an_undecided_job_fails_before_it_checks_out_or_installs_anything(path: str, job: str) -> None:
    assert first_step_that_runs(path, job, review_1_result="failure") == "The CI trigger was decided"


@pytest.mark.parametrize("path", hold.CONFIG.workflows)
def test_a_released_run_and_a_manual_run_every_job(path: str) -> None:
    for event_name in ("pull_request", "workflow_dispatch"):
        ran = play(path, event_name=event_name, gate="released", outputs=FULL)
        # every job runs and passes; only the docs job, which runs for documentation alone, is ruled out
        others = {name: result for name, result in ran.items() if result != "success"}
        assert others == ({"docs": "skipped"} if path == RUNNER else {}), (path, event_name)
    # documentation alone in the platform areas: the docs job instead of the shards and the guest tests, no legacy
    # suite; the deciding job passes
    narrow = play(path, event_name="pull_request", gate="released", outputs=NARROW)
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
    ran = play(path, event_name="pull_request", gate="delegated", outputs=SCOPES[scope])
    deciding = DECIDING[path]
    assert ran[deciding] == "success", (path, scope)
    assert "failure" not in ran.values(), (path, scope)
    assert {name for name, result in ran.items() if result != "skipped"} <= LIGHT | {"plan", "review-1", deciding}
    outputs = {**SCOPES[scope], ("review-1", "released"): "true", ("review-1", "delegated"): "true"}
    for step in steps_that_run(path, deciding, outputs):
        assert step.startswith(("The platform CI passed this head", "The scope of", "The CI trigger")), (path, step)
    # a head the platform has not passed yet is held like any other (the held tests of this module)
    assert play(path, event_name="pull_request", gate="held", outputs=SCOPES[scope])[deciding] == "skipped"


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

    def state(gate: str, *, release_run: str | None = None, statuses: list[dict[str, Any]] | None = None) -> list[str]:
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

    held = state("held")
    # no check failed, but the required `pytest` and `combine` did not run: no Ready, no merge signal
    assert "Required CI check not green: .github/workflows/test.yml / pytest" in held
    assert "Required CI check not green: .github/workflows/platform-runner.yml / combine" in held
    assert not any("(failure)" in reason or "(cancelled)" in reason for reason in held)
    undecided = state("undecided")
    assert "CI not green: .github/workflows/test.yml (failure)" in undecided
    for name in ("review 1", "combine", "pytest"):
        assert f"CI check not green: {name} (failure)" in undecided
    assert state("released") == []
    # the release workflow is ignored by the lifecycle like the guard itself: a failed or cancelled release run on the
    # head of the release pull request never holds it
    assert state("released", release_run="failure") == []
    assert state("released", release_run="cancelled") == []
    assert hold.CONFIG.release_workflow in lifecycle["ignored_workflows"]
    # ADR-817: a head is delegated only once the app's agent/ci is success; then every GitHub check passes without its
    # suites. Before that the gate holds it, which the held case above covers. A status another account posts later is
    # one more status of the head: anything but success blocks Ready.
    assert state("delegated", statuses=[status(state="success"), status(state="pending")]) == []
    late = [status(login="someone", state="failure"), status(state="success")]
    assert state("delegated", statuses=late) == ["CI status not green: agent/ci (failure)"]
