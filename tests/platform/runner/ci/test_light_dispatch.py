"""U-RUN-ci (ADR-902 addendum of 2026-12-18, hub-only merge): the CI controller dispatches the light workflows a
repository names in its trusted `.github/pr-guard.json` (`lifecycle.light_workflows`) itself, where the gate
`ci-after-review-1.yml` is gone - after the defect-free Review 1 comment of the current head, once per pull request and
head, only for a pull request of the repository itself into `develop` from a branch that is not long-lived, only a
workflow whose file at the head declares the input `head`, with exactly the inputs it declares among `pr`, `head` and
`base`. A repository without the key keeps the gate."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_cli.pr_guard_config import PrGuardConfigError, load_pr_guard_config
from agent_runner.ci import light
from agent_runner.ci.controller import Controller
from agent_runner.ci.github import AppGitHub, GitHubUnavailable, Pull

from .kit import REPO, SHA, config
from .test_controller import NEW, _controller, _tick
from .test_gate_start import AUTHOR, review_comment
from .test_github import PEM

BRANCH = "feature/light"


def pull(
    sha: str = NEW,
    *,
    number: int = 9,
    draft: bool = False,
    labels: tuple[str, ...] = (),
    base: str = "develop",
    head_ref: str | None = BRANCH,
    same_repository: bool = True,
) -> Pull:
    return Pull(number, sha, base, draft=draft, head_ref=head_ref, same_repository=same_repository, labels=labels)


def gate(control: Controller, found: Pull) -> None:
    """`_gate` for `found` alone, the pull request GitHub lists (its head is what `head_of` answers)."""
    github: Any = control.github
    github.open = [found]
    asyncio.run(control._gate(control.config.repositories[0], found))


# --- the controller (`Controller._light`) ---------------------------------------------------------------------------


def test_a_reviewed_head_gets_its_light_workflows_dispatched_once(tmp_path: Path) -> None:
    control, _link, github, _clock, logs = _controller(tmp_path)
    github.light = ("pr.yml", "lint.yml")
    github.reviewed.add(NEW)
    github.open = [pull()]
    for _round in range(3):
        _tick(control)
    assert github.light_dispatches == [
        ("pr.yml", BRANCH, {"pr": "9", "head": NEW, "base": "develop"}),
        ("lint.yml", BRANCH, {"pr": "9", "head": NEW, "base": "develop"}),
    ]
    assert github.gates == []  # the gate is never started for such a repository
    assert f"ci.gate number=9 sha={NEW[:12]} outcome=light pr.yml=dispatched lint.yml=dispatched" in logs
    assert (control.config.repositories[0].key, 9, NEW) in control.gated


def test_only_the_inputs_the_workflow_declares_are_passed_and_one_without_head_is_skipped(tmp_path: Path) -> None:
    control, _link, github, _clock, logs = _controller(tmp_path)
    github.light = ("pr.yml", "old.yml", "none.yml")
    github.inputs = {"pr.yml": frozenset({"pr", "head", "extra"}), "old.yml": frozenset({"pr"}), "none.yml": None}
    github.reviewed.add(NEW)
    gate(control, pull())
    assert github.light_dispatches == [("pr.yml", BRANCH, {"pr": "9", "head": NEW})]
    assert "outcome=light pr.yml=dispatched old.yml=skipped none.yml=skipped" in logs[-1]
    gate(control, pull())
    assert len(github.light_dispatches) == 1  # a skipped workflow is not asked again for the head


def test_no_dispatch_without_the_review_1_comment_of_the_head(tmp_path: Path) -> None:
    """A wrong poster, a block with defects, a Review 2 or a block of an older head: `first_review` finds none (its
    reads are tested below and in `test_gate_start.py`), so nothing starts and the head is asked again later."""
    control, _link, github, clock, _logs = _controller(tmp_path)
    github.light = ("pr.yml",)
    gate(control, pull())
    assert github.light_dispatches == []
    assert control.gated == {}
    github.reviewed.add(NEW)
    clock[0] += control.config.poll_seconds
    gate(control, pull())
    assert [name for name, _ref, _inputs in github.light_dispatches] == ["pr.yml"]


def test_a_stale_head_gets_nothing_and_the_new_head_its_own_dispatch(tmp_path: Path) -> None:
    control, _link, github, clock, _logs = _controller(tmp_path)
    github.light = ("pr.yml",)
    github.reviewed.add(SHA)  # Review 1 of the old head only
    github.open = [pull(SHA)]
    _tick(control)
    github.open = [pull(NEW)]  # pushed: the comment names the old head
    _tick(control)
    _tick(control)
    assert [inputs["head"] for _name, _ref, inputs in github.light_dispatches] == [SHA]
    github.reviewed.add(NEW)
    clock[0] += control.config.poll_seconds
    _tick(control)
    _tick(control)
    assert [inputs["head"] for _name, _ref, inputs in github.light_dispatches] == [SHA, NEW]


def test_a_replay_of_the_same_comment_starts_nothing_again_also_after_a_restart(tmp_path: Path) -> None:
    control, link, github, clock, logs = _controller(tmp_path)
    github.light = ("pr.yml",)
    github.reviewed.add(NEW)
    github.open = [pull()]
    for _round in range(3):
        _tick(control)
    assert len(github.light_dispatches) == 1
    ledger = json.loads(control.ledger.read_text(encoding="utf-8"))
    assert ledger["gated"][0][1:] == [9, NEW]
    restarted = Controller(control.config, link, github, logs.append, clock=lambda: clock[0], wall=lambda: 1_000_000.0)
    _tick(restarted)
    _tick(restarted)
    assert len(github.light_dispatches) == 1


def test_a_run_on_the_head_already_is_not_dispatched_again(tmp_path: Path) -> None:
    """A dispatch before a restart that lost the ledger, or a person's start: the run on the head counts."""
    control, _link, github, _clock, logs = _controller(tmp_path)
    github.light = ("pr.yml",)
    github.reviewed.add(NEW)
    github.light_runs[("pr.yml", NEW)] = github.now  # created after the Review 1 comment (at 0)
    gate(control, pull())
    assert github.light_dispatches == []
    assert "outcome=light pr.yml=ran" in logs[-1]


def test_a_dispatch_that_landed_on_a_newer_tip_does_not_stand_for_that_tip(tmp_path: Path) -> None:
    """Review 2 of #1683 at c5650fcf: a push between the head read and the dispatch lands the run on the new tip with
    `inputs.head` the old head; its first step fails it. After the Review 1 comment of the new tip that run was created
    before it, so it is no start of the new head's light checks: they are dispatched."""
    control, _link, github, clock, logs = _controller(tmp_path)
    github.light = ("pr.yml",)
    github.reviewed.add(SHA)
    github.review_times[SHA] = 500.0
    github.branch_tips[BRANCH] = NEW  # pushed after the head read, before the dispatch reached GitHub
    gate(control, pull(SHA))
    assert github.light_dispatches == [("pr.yml", BRANCH, {"pr": "9", "head": SHA, "base": "develop"})]
    assert ("pr.yml", NEW) in github.light_runs  # the run is on the new tip (and fails its head check there)
    github.reviewed.add(NEW)
    github.review_times[NEW] = github.now + 500.0  # Review 1 of the new tip, after that run
    clock[0] += control.config.poll_seconds
    gate(control, pull(NEW))
    assert [inputs["head"] for _name, _ref, inputs in github.light_dispatches] == [SHA, NEW]
    assert f"ci.gate number=9 sha={NEW[:12]} outcome=light pr.yml=dispatched" in logs
    assert (control.config.repositories[0].key, 9, NEW) in control.gated


def test_a_head_that_moved_before_the_dispatch_starts_nothing(tmp_path: Path) -> None:
    control, _link, github, clock, logs = _controller(tmp_path)
    github.light = ("pr.yml",)
    github.reviewed.update({SHA, NEW})
    github.tips[9] = NEW  # GitHub names the new head already, the poll still the old one
    gate(control, pull(SHA))
    assert github.light_dispatches == []
    assert f"ci.light_moved number=9 sha={SHA[:12]}" in logs
    assert control.gated == {}
    clock[0] += control.config.poll_seconds
    gate(control, pull(NEW))
    assert [inputs["head"] for _name, _ref, inputs in github.light_dispatches] == [NEW]


def test_a_draft_needs_the_label_ci(tmp_path: Path) -> None:
    control, _link, github, clock, _logs = _controller(tmp_path)
    github.light = ("pr.yml",)
    github.reviewed.add(NEW)
    gate(control, pull(draft=True, labels=("bug",)))
    assert github.light_dispatches == []
    assert github.reviews == []  # nothing read at GitHub for it
    clock[0] += control.config.poll_seconds
    gate(control, pull(draft=True, labels=("CI",)))
    assert [name for name, _ref, _inputs in github.light_dispatches] == ["pr.yml"]


@pytest.mark.parametrize(
    "found",
    [
        pull(same_repository=False),  # a fork's pull request
        pull(base="staging"),  # another base than develop
        pull(head_ref="Develop"),  # a back-merge from a long-lived branch (compared without case)
        pull(head_ref=None),  # no readable head branch
    ],
)
def test_never_for_a_fork_another_base_or_a_long_lived_head(tmp_path: Path, found: Pull) -> None:
    control, _link, github, _clock, _logs = _controller(tmp_path)
    github.light = ("pr.yml",)
    github.reviewed.add(NEW)
    gate(control, found)
    assert github.light_dispatches == []
    assert github.reviews == []  # refused before any read of the comments
    assert control.gated == {}


@pytest.mark.parametrize(
    "call", ["light_workflows", "first_review", "light_started", "workflow_inputs", "head_of", "dispatch_light"]
)
def test_a_github_outage_starts_nothing_and_is_asked_again(tmp_path: Path, call: str) -> None:
    """GitHub answers `5xx` (or does not answer): nothing is marked done, the gate is not started instead, and the
    head is asked again after the poll interval."""
    control, _link, github, clock, logs = _controller(tmp_path)
    github.light = ("pr.yml",)
    github.reviewed.add(NEW)
    github.fail[call] = ["server_error"]
    gate(control, pull())
    assert "ci.github_failed call=gate error=server_error" in logs
    assert github.light_dispatches == []
    assert github.gates == []
    assert control.gated == {}
    clock[0] += control.config.poll_seconds
    gate(control, pull())
    assert [name for name, _ref, _inputs in github.light_dispatches] == ["pr.yml"]


def test_a_failed_second_dispatch_does_not_repeat_the_first(tmp_path: Path) -> None:
    control, _link, github, clock, logs = _controller(tmp_path)
    github.light = ("pr.yml", "lint.yml")
    github.reviewed.add(NEW)
    calls = {"n": 0}
    dispatch = github.dispatch_light

    async def flaky(repository: Any, workflow: str, ref: str, inputs: dict[str, str]) -> str:
        calls["n"] += 1
        if calls["n"] == 2:
            raise GitHubUnavailable("server_error")
        return await dispatch(repository, workflow, ref, inputs)

    github.dispatch_light = flaky  # type: ignore[method-assign]
    gate(control, pull())
    clock[0] += control.config.poll_seconds
    gate(control, pull())
    assert [name for name, _ref, _inputs in github.light_dispatches] == ["pr.yml", "lint.yml"]
    assert "outcome=light pr.yml=ran lint.yml=dispatched" in logs[-1]


def test_a_repository_without_the_key_keeps_the_gate(tmp_path: Path) -> None:
    control, _link, github, _clock, logs = _controller(tmp_path)
    github.reviewed.add(NEW)
    gate(control, pull())
    assert github.gates == [(9, "develop")]
    assert github.light_dispatches == []
    assert f"ci.gate number=9 sha={NEW[:12]} outcome=dispatched" in logs


def test_the_configuration_is_read_at_most_once_per_poll_interval(tmp_path: Path) -> None:
    control, _link, github, clock, _logs = _controller(tmp_path)
    github.light = ("pr.yml",)
    for number in (9, 10, 11):
        gate(control, pull(number=number))
    assert github.light_reads == 1
    clock[0] += control.config.poll_seconds
    gate(control, pull(number=12))
    assert github.light_reads == 2


# --- the reads and the dispatch at GitHub (`AppGitHub`) -------------------------------------------------------------

LIFECYCLE: dict[str, Any] = {
    "enabled": True,
    "auto_ready": False,
    "required_workflows": [".github/workflows/pr.yml"],
    "ignored_workflows": [],
    "light_workflows": [".github/workflows/pr.yml", ".github/workflows/lint.yml"],
}
GUARD: dict[str, Any] = {
    "schema": "pr-guard/v1",
    "a38": {"enforce": ["develop"], "exclude": ["main"], "default": "enforce"},
    "lifecycle": LIFECYCLE,
}
WORKFLOW = """name: pr
on:
  pull_request:
    branches: [staging]
  workflow_dispatch:
    inputs:
      pr:
        type: string
      head:
        type: string
      base:
        type: string
jobs: {}
"""


def contents(text: str) -> dict[str, Any]:
    return {"content": base64.b64encode(text.encode()).decode(), "encoding": "base64"}


class Repo:
    """GitHub's answers for the light path; `None` for a route answers `404`."""

    def __init__(self) -> None:
        self.files: dict[tuple[str, str], str | None] = {
            (".github/pr-guard.json", "main"): json.dumps(GUARD),
            (".github/workflows/pr.yml", NEW): WORKFLOW,
        }
        self.runs: dict[str, int | None] = {"pr.yml": 0}
        self.dispatch_status = 204
        self.dispatched: list[tuple[str, Any]] = []
        self.asked: list[str] = []
        self.queries: list[str] = []
        """The query of every request, in the order of `asked`."""
        self.comments: list[Any] = [review_comment(NEW)]
        self.head = NEW
        """The pull request's head as `GET /pulls/9` answers it."""
        self.created: list[str] = []
        """The `created` filter of every read of a light workflow's runs."""

    def __call__(self, request: httpx.Request) -> httpx.Response:  # noqa: PLR0911 - one answer per route
        path, query = request.url.path, request.url.params
        self.asked.append(path)
        self.queries.append(request.url.query.decode())
        prefix = f"/repos/{REPO}"
        if path.endswith("/access_tokens"):
            return httpx.Response(201, json={"token": "t", "expires_at": "2099-01-15T09:00:00Z"})
        if path == prefix:
            return httpx.Response(200, json={"default_branch": "main"})
        if path == f"{prefix}/issues/9/comments":
            return httpx.Response(200, json=self.comments)
        if path == f"{prefix}/pulls/9":
            return httpx.Response(200, json={"user": {"id": AUTHOR}, "head": {"sha": self.head}})
        if path.startswith(f"{prefix}/contents/"):
            # without `ref` GitHub reads the default branch, as `GET /repos/{repo}` names it here
            text = self.files.get((path[len(f"{prefix}/contents/") :], query.get("ref", "main")))
            if text is None:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(200, json=contents(text))
        if path.endswith("/dispatches"):
            self.dispatched.append((path.split("/")[-2], json.loads(request.content)))
            return httpx.Response(self.dispatch_status, json={"message": "answer"})
        if path.endswith("/runs"):
            self.created.append(query.get("created", ""))
            count = self.runs.get(path.split("/")[-2])
            if count is None:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(200, json={"total_count": count, "workflow_runs": []})
        return httpx.Response(404, json={"message": "Not Found"})


def app(repo: Repo) -> AppGitHub:
    async def sleep(_seconds: float) -> None:
        return None

    return AppGitHub(
        config(), lambda: PEM, transport=httpx.MockTransport(repo), wall=lambda: 1_800_000_000.0, sleep=sleep
    )


def run(coroutine: Any) -> Any:
    return asyncio.run(coroutine)


def test_the_trusted_file_of_the_default_branch_names_the_light_workflows() -> None:
    repo = Repo()
    found = run(app(repo).light_workflows(config().repositories[0]))
    assert found == ("pr.yml", "lint.yml")


def test_the_light_workflows_cost_one_request_without_a_read_of_the_repository() -> None:
    """Row B-067 of docs/platform/github-request-inventory/runner-background.md: the trusted file is read without
    `ref`, so GitHub reads it at the tip of the default branch and no `GET /repos/{repo}` names that branch first - one
    request instead of two, and the one left is conditional (`304` while the file is unchanged, not counted). The
    repository's own answer changes with every push to any branch, so before this its read was counted on almost every
    poll. The answer is the same: the file of the default branch."""
    repo = Repo()
    repo.files[(".github/pr-guard.json", "other")] = json.dumps(WITHOUT_KEY)  # never read: not the default branch
    found = run(app(repo).light_workflows(config().repositories[0]))
    assert found == ("pr.yml", "lint.yml")
    asked = zip(repo.asked, repo.queries, strict=True)
    reads = [(path, query) for path, query in asked if not path.endswith("/access_tokens")]
    assert reads == [(f"/repos/{REPO}/contents/.github/pr-guard.json", "")]  # before: `/repos/{REPO}`, then `?ref=main`


WITHOUT_KEY: dict[str, Any] = {
    **GUARD,
    "lifecycle": {key: value for key, value in LIFECYCLE.items() if key != "light_workflows"},
}


@pytest.mark.parametrize("text", [None, json.dumps(WITHOUT_KEY)])
def test_no_file_or_no_key_keeps_the_gate(text: str | None) -> None:
    repo = Repo()
    repo.files[(".github/pr-guard.json", "main")] = text
    assert run(app(repo).light_workflows(config().repositories[0])) is None


def test_a_file_the_guard_refuses_is_no_answer() -> None:
    repo = Repo()
    repo.files[(".github/pr-guard.json", "main")] = json.dumps({**GUARD, "lifecycle": {**LIFECYCLE, "x": 1}})
    with pytest.raises(GitHubUnavailable, match="config_invalid"):
        run(app(repo).light_workflows(config().repositories[0]))


def test_the_inputs_are_read_from_the_file_at_the_head() -> None:
    repo = Repo()
    github = app(repo)
    repository = config().repositories[0]
    assert run(github.workflow_inputs(repository, "pr.yml", NEW)) == frozenset({"pr", "head", "base"})
    assert run(github.workflow_inputs(repository, "lint.yml", NEW)) is None  # no file at the head


def test_a_run_on_the_head_is_found_and_a_missing_workflow_has_none() -> None:
    repo = Repo()
    github = app(repo)
    repository = config().repositories[0]
    since = 1_800_000_000.0  # 2027-01-15T08:00:00Z
    assert run(github.light_started(repository, "pr.yml", NEW, since)) is False
    repo.runs["pr.yml"] = 1
    assert run(github.light_started(repository, "pr.yml", NEW, since)) is True
    # only the runs created since the head's Review 1 comment are asked for
    assert repo.created == [">=2027-01-15T08:00:00Z", ">=2027-01-15T08:00:00Z"]
    repo.runs["pr.yml"] = None
    assert run(github.light_started(repository, "pr.yml", NEW, since)) is False


def test_the_head_of_the_pull_request_is_read_at_github() -> None:
    repo = Repo()
    assert run(app(repo).head_of(config().repositories[0], 9)) == NEW
    repo.head = "not a sha"
    assert run(app(repo).head_of(config().repositories[0], 9)) is None


def test_no_review_1_has_no_time() -> None:
    repo = Repo()
    repo.comments = [review_comment(NEW, user=5)]
    assert run(app(repo).first_review_at(config().repositories[0], 9, NEW)) is None


@pytest.mark.parametrize(("status", "answer"), [(204, "dispatched"), (404, "absent"), (422, "refused")])
def test_the_dispatch_names_the_branch_and_the_inputs(status: int, answer: str) -> None:
    repo = Repo()
    repo.dispatch_status = status
    inputs = {"pr": "9", "head": NEW}
    assert run(app(repo).dispatch_light(config().repositories[0], "pr.yml", BRANCH, inputs)) == answer
    assert repo.dispatched[0] == ("pr.yml", {"ref": BRANCH, "inputs": inputs})


@pytest.mark.parametrize("status", [403, 500, 502])
def test_another_answer_of_the_dispatch_is_unavailable(status: int) -> None:
    repo = Repo()
    repo.dispatch_status = status
    with pytest.raises(GitHubUnavailable):
        run(app(repo).dispatch_light(config().repositories[0], "pr.yml", BRANCH, {"head": NEW}))


@pytest.mark.parametrize(
    "comment",
    [
        review_comment(NEW, user=5),  # another poster than the pull request's author
        {**review_comment(NEW), "body": review_comment(NEW)["body"].replace('"defects": 0', '"defects": 1')},
        review_comment(SHA),  # a Review 1 of an older head
        review_comment(NEW, second=True),  # a Review 2 is no Review 1
    ],
)
def test_no_review_1_is_found_for_a_wrong_poster_defects_an_old_head_or_review_2(comment: dict[str, Any]) -> None:
    repo = Repo()
    repo.comments = [comment]
    assert run(app(repo).first_review(config().repositories[0], 9, NEW)) is False


# --- the pure parts (`agent_runner.ci.light`) -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "inputs"),
    [
        (WORKFLOW, frozenset({"pr", "head", "base"})),
        ("on: workflow_dispatch\n", frozenset()),
        ("on: [push, workflow_dispatch]\n", frozenset()),
        ("on:\n  push:\n  workflow_dispatch:\n", frozenset()),
        ("on:\n  workflow_dispatch:\n    inputs:\n      head: # the head\n        type: string\n", frozenset({"head"})),
        ("on:\n  push:\n    branches: [main]\n", None),
        ("name: x\njobs: {}\n", None),
    ],
)
def test_the_declared_inputs_are_read_as_the_gate_read_them(text: str, inputs: frozenset[str] | None) -> None:
    assert light.dispatch_inputs(text) == inputs


def test_the_inputs_of_a_dispatch_are_those_declared() -> None:
    assert light.inputs_for(frozenset({"head", "base", "x"}), number=4, head=NEW, base="develop") == {
        "head": NEW,
        "base": "develop",
    }


def test_the_names_of_the_configuration() -> None:
    assert light.workflows_of(load_pr_guard_config(json.dumps(GUARD))) == ("pr.yml", "lint.yml")
    assert light.workflows_of({}) is None
    assert light.workflows_of(None) is None


@pytest.mark.parametrize(
    "value",
    [
        [],
        "pr.yml",
        ["pr.yml"],
        [".github/workflows/pr.yml", ".github/workflows/pr.yml"],
        [f".github/workflows/w{index}.yml" for index in range(17)],
    ],
)
def test_the_guard_s_loader_refuses_a_bad_list(value: Any) -> None:
    """The hub's copy refuses the same (`tests/platform/hub/automerge/rules/test_guard_config_parity.py`)."""
    text = json.dumps({**GUARD, "lifecycle": {**LIFECYCLE, "light_workflows": value}})
    with pytest.raises(PrGuardConfigError, match="light_workflows"):
        load_pr_guard_config(text)


def test_the_guard_s_loader_refuses_an_ignored_light_workflow_and_keeps_a_good_list() -> None:
    lifecycle = {**LIFECYCLE, "ignored_workflows": [".github/workflows/lint.yml"]}
    with pytest.raises(PrGuardConfigError, match="overlap"):
        load_pr_guard_config(json.dumps({**GUARD, "lifecycle": lifecycle}))
    found = load_pr_guard_config(json.dumps(GUARD))
    assert found["lifecycle"]["light_workflows"] == LIFECYCLE["light_workflows"]
