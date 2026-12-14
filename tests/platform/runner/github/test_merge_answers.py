"""U-RUN-github (KOR-51, ADR-094 sections 4-6): how `github.merge`, `github.list_reviews` and `github.get_checks` treat
GitHub's answers (a mock transport), and the push guard of the merge rules."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_runner.github import access, merge, push
from agent_runner.github.client import GitHubOptions
from agent_runner.operations.extensions import CheckFailed, PrecheckResult
from agent_runner.operations.settings import MergeCriteria

from .conftest import REPO
from .run10_kit import R10, MockDouble, known_user, refused, run10

HEAD = "a" * 40
PULL = {
    "state": "open",
    "merged": False,
    "draft": False,
    "head": {"sha": HEAD, "ref": "feature", "repo": {"full_name": REPO}},
    "base": {"ref": "develop", "repo": {"full_name": REPO}},
}
MERGE = {"repo": REPO, "number": 1, "head_sha": HEAD}
MERGED = (200, {"merged": True, "sha": "b" * 40})


def mock(
    pulls: list[dict[str, Any]] | None = None, **answers: tuple[int, Any]
) -> Callable[[httpx.Request], httpx.Response]:
    """Answers by the last path part (`pull`, `merge`, `reviews`, `runs`, `status`); `pulls`: the answers of
    `GET …/pulls/1` in turn, the last one for every later read."""
    reads = iter(pulls or [])
    last: list[dict[str, Any]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if pulls is not None and path.endswith("/pulls/1") and request.method == "GET":
            last[:] = [next(reads, last[0] if last else pulls[-1])]
            return httpx.Response(200, json=last[0])
        for key, suffix in (
            ("merge", "/pulls/1/merge"),
            ("reviews", "/pulls/1/reviews"),
            ("pull", "/pulls/1"),
            ("runs", "/check-runs"),
            ("status", "/status"),
        ):
            if path.endswith(suffix):
                status, body = answers.get(key, (200, PULL if key == "pull" else {}))
                return httpx.Response(status, json=body)
        if path.endswith(f"/repos/{REPO}"):
            return httpx.Response(200, json={"full_name": REPO, "default_branch": "main", "private": True})
        return httpx.Response(404, json={})

    return handle


def scenario(
    store_dsn: str,
    tmp_path: Path,
    answers: dict[str, Any],
    body: Callable[[R10], Any],
    pulls: list[dict[str, Any]] | None = None,
) -> None:
    async def run(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(mock(pulls, **answers)))
        await body(r)

    run10(store_dsn, MockDouble(), tmp_path, run)


def pull(base: object = "develop", head: object = "feature", repo: object = REPO) -> dict[str, Any]:
    """The pull request with another base and head branch, and the head's repository (None: a deleted fork; a
    string: its `full_name`; anything else as it is)."""
    owner = None if repo is None else {"full_name": repo} if isinstance(repo, str) else repo
    return {**PULL, "head": {"sha": HEAD, "ref": head, "repo": owner}, "base": {"ref": base}}


@pytest.mark.parametrize(
    ("found", "code"),
    [
        (pull(base="staging"), "merge_release_base"),  # into staging, from a feature branch
        (pull(base="main"), "merge_release_base"),  # into main
        (pull(base="main", head="staging"), "merge_release_base"),  # the release pull request staging -> main
        (pull(base="develop", head="main"), "merge_release_base"),  # a release branch of the repository into develop
        (pull(base="feature-y", head="develop"), "merge_release_base"),  # develop into any other base
        (pull(base="feature-y", head="staging", repo="OCTO-ORG/HELLO"), "merge_release_base"),  # the name in any case
        (pull(base=None), "merge_release_base"),  # the base does not read: fail closed
        (pull(base=""), "merge_release_base"),
        (pull(head=None), "merge_release_base"),  # the head branch does not read
        (pull(head="develop", repo={"name": "hello"}), "merge_release_base"),  # nor does the release head's repository
        ({**PULL, "base": "develop"}, "upstream_error"),  # no base object at all: GitHub's answer does not read
    ],
)
def test_a_release_is_refused_in_the_pre_check(
    store_dsn: str, tmp_path: Path, found: dict[str, Any], code: str
) -> None:
    """Owner order of 2026-12-14 (#1223): the platform merges no release - a base `staging` or `main`, or a head
    `develop`, `staging` or `main` of the same repository into any base - and refuses one whose base or head does not
    read; nothing is merged."""

    async def body(r: R10) -> None:
        op = await r.run(await r.session(), "github.merge", MERGE)
        assert refused(op) == code
        if code == "merge_release_base":
            assert op.answer is not None
            assert "a person merges releases" in op.answer["error"]["message"]

    scenario(store_dsn, tmp_path, {"pull": (200, found), "merge": MERGED}, body)


@pytest.mark.parametrize(
    "found",
    [
        PULL,  # a feature branch into develop
        pull(base="develop", head="develop", repo="fork/hello"),  # develop of a fork is no release of this repository
        pull(base="develop", head="main", repo=None),  # a release-named branch of a deleted fork
    ],
)
def test_a_pull_request_that_is_no_release_is_merged(store_dsn: str, tmp_path: Path, found: dict[str, Any]) -> None:
    async def body(r: R10) -> None:
        op = await r.run(await r.session(), "github.merge", MERGE)
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        assert op.result["merged"] is True

    scenario(store_dsn, tmp_path, {"pull": (200, found), "merge": MERGED}, body)


def test_the_executor_reads_the_release_again_right_before_the_merge_call(store_dsn: str, tmp_path: Path) -> None:
    """A pull request retargeted onto main after its pre-check passed: the executor's own read right before the merge
    call refuses it (the operation fails, it is not rejected), and the merge call is never made."""
    calls: list[str] = []

    async def body(r: R10) -> None:
        op = await r.run(await r.session(), "github.merge", MERGE)
        assert op.answer is not None
        assert op.answer["status"] == "failed", op.answer
        assert op.answer["error"]["code"] == "merge_release_base"

    def record(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        return handler(request)

    handler = mock([PULL, PULL, pull(base="main")], merge=MERGED)

    async def run(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(record))
        await body(r)

    run10(store_dsn, MockDouble(), tmp_path, run)
    assert f"PUT /repos/{REPO}/pulls/1/merge" not in calls
    assert calls.count(f"GET /repos/{REPO}/pulls/1") >= 3


@pytest.mark.parametrize(
    ("answers", "code"),
    [
        ({"pull": (404, {})}, "not_found"),
        ({"pull": (500, {})}, "upstream_error"),
        ({"pull": (200, {**PULL, "draft": True})}, "merge_unsupported"),
    ],
)
def test_the_pre_check(store_dsn: str, tmp_path: Path, answers: dict[str, Any], code: str) -> None:
    async def body(r: R10) -> None:
        op = await r.run(await r.session(), "github.merge", MERGE)
        if any(status >= 500 for status, _ in answers.values()):
            op = await r.ok.gave_up(op)  # GitHub failed: held first (HOT-52)
        assert refused(op) == code

    scenario(store_dsn, tmp_path, answers, body)


def test_a_protected_base(store_dsn: str, tmp_path: Path) -> None:
    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=["develop"])
        assert refused(await r.run(await r.session(), "github.merge", MERGE)) == "branch_protected"

    scenario(store_dsn, tmp_path, {}, body)


@pytest.mark.parametrize(
    ("merged", "code"),
    [
        ((409, {"message": "Head branch was modified."}), "merge_outdated"),
        ((405, {"message": "not mergeable"}), "rights_denied"),
        ((422, {}), "upstream_error"),
        ((200, {"merged": False, "sha": HEAD}), "upstream_error"),
    ],
)
def test_github_answers_the_merge(store_dsn: str, tmp_path: Path, merged: tuple[int, Any], code: str) -> None:
    async def body(r: R10) -> None:
        op = await r.run(await r.session(), "github.merge", MERGE)
        assert op.state == "failed"
        assert op.answer is not None
        assert op.answer["error"]["code"] == code

    scenario(store_dsn, tmp_path, {"merge": merged}, body)


def test_malformed_reviews_and_checks(store_dsn: str, tmp_path: Path) -> None:
    reviews = [{"id": 5, "user": {"login": "x"}, "state": "APPROVED", "commit_id": HEAD, "body": None}, {"id": "bad"}]
    answers = {"reviews": (200, reviews), "runs": (200, {"check_runs": "x"}), "status": (200, {"statuses": []})}

    async def body(r: R10) -> None:
        sid = await r.session()
        listed = await r.run(sid, "github.list_reviews", {"repo": REPO, "number": 1})
        assert listed.result is not None, listed.answer
        assert [item["id"] for item in listed.result["reviews"]] == [5]
        checks = await r.run(sid, "github.get_checks", {"repo": REPO, "ref": HEAD})
        assert checks.state == "failed"

    scenario(store_dsn, tmp_path, answers, body)


def test_the_push_guard_of_the_merge_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    async def checked(_request: Any) -> PrecheckResult:
        return PrecheckResult(dedupe={"x": 1})

    class Client:
        async def __aenter__(self) -> object:
            return object()

        async def __aexit__(self, *_exc: object) -> None:
            return None

    async def repository(_github: object, _repo: str) -> dict[str, Any]:
        return {"default_branch": "main"}

    monkeypatch.setattr(push, "check", checked)
    monkeypatch.setattr(access, "client", lambda _request: Client())
    monkeypatch.setattr(access, "repository", repository)

    def request(branch: str, rules: MergeCriteria, separate: bool = False) -> Any:
        settings = SimpleNamespace(merge_criteria=rules, separate_duties=separate)
        return SimpleNamespace(params={"repo": REPO, "branch": branch}, settings=settings)

    assert asyncio.run(merge.guarded_push(request("main", MergeCriteria()))).dedupe == {"x": 1}
    assert asyncio.run(merge.guarded_push(request("feature", MergeCriteria(passed_verdicts=1)))).dedupe == {"x": 1}
    with pytest.raises(CheckFailed) as failed:
        asyncio.run(merge.guarded_push(request("main", MergeCriteria(), separate=True)))
    assert failed.value.code == "branch_protected"
