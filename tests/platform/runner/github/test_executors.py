"""U-RUN-github: executors I and pre-checks against the GitHub double (05-runner.md section 12.1, 03-api.md section 9):
results checked against `contracts/ops/<type>.result.json`, the double's journal with the exact REST sequence, and the
failure forms (5xx, 429, secondary limit, 404, 409/422 `branch_exists`, revoked token, missing connection)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_doubles.github.repos import CheckRun
from agent_guest.schema import SchemaSet
from agent_runner.credentials import identities
from agent_runner.crypto.encoding import body_json
from agent_runner.crypto.ids import uuid7
from agent_runner.github import (
    branches,
    comments,
    gitdata,
    labeller,
    merge,
    pullquery,
    pulls,
    quota,
    repos,
    review_once,
    text_gate,
)
from agent_runner.github.client import GitHubClient, GitHubError, GitHubOptions
from agent_runner.github.executors import EXECUTORS
from agent_runner.github.op_prechecks import PRECHECKS
from agent_runner.operations import records
from agent_runner.operations.extensions import CheckFailed, OperationContext, OperationFailed, PrecheckRequest
from agent_runner.operations.settings import DEFAULTS

from ..credentials.identity_kit import session_of
from ..credentials.kit import ALICE, RELEASED_WG, Env, github_body, kit_env, make_record
from ..sync.fakehub import CONTRACTS
from .conftest import OTHER_TOKEN, REPO, TOKEN, GitHub
from .run10_kit import no_pushes, rest, rest_only

SCHEMAS = SchemaSet(CONTRACTS)
AT = "2026-12-06T00:00:00.000Z"
Executor = Callable[[OperationContext], Awaitable[dict[str, Any]]]


def context_for(env: Env, params: dict[str, Any], **kw: Any) -> OperationContext:
    return OperationContext(
        context=env.context,
        operation=SimpleNamespace(
            id=uuid7(),
            type="github.test",
            actor_id=kw.get("owner", ALICE),
            owner_id=kw.get("owner", ALICE),
            wg_id=RELEASED_WG,
            checked=kw.get("checked"),
        ),  # type: ignore[arg-type]
        session=SimpleNamespace(owner_id=kw.get("owner", ALICE), id=uuid7()),  # type: ignore[arg-type]
        params=params,
        data=kw.get("data", {}),
        attempt=kw.get("attempt", 1),
        env=SimpleNamespace(log=lambda _line: None),
    )


def with_env(dsn: str, github: GitHub, body: Callable[[Env], Awaitable[None]], *, token: str | None = TOKEN) -> None:
    async def main() -> None:
        async with kit_env(dsn, github_url=github.url, github_wall=github.clock) as env:
            if token is not None:
                env.hub.records[(ALICE, "github")] = make_record(github_body(token=token))
                await env.add_ck()
            await body(env)

    asyncio.run(main())
    assert github.failures() == []


def result_ok(op_type: str, result: dict[str, Any]) -> None:
    """The executor's result as the session gets it: without its device-only keys (`records.DEVICE_ONLY`, which
    `pipeline._finish` keeps in the plain column alone), of the contract's shape."""
    assert SCHEMAS.errors(f"ops/{op_type}.result.json", records.stripped(result)) == []


async def execute(env: Env, op_type: str, params: dict[str, Any], **kw: Any) -> dict[str, Any]:
    result: dict[str, Any] = await EXECUTORS[op_type](context_for(env, params, **kw))
    result_ok(op_type, result)
    return result


async def fails(env: Env, op_type: str, params: dict[str, Any], **kw: Any) -> OperationFailed:
    with pytest.raises(OperationFailed) as failed:
        await EXECUTORS[op_type](context_for(env, params, **kw))
    return failed.value


def test_list_repositories_lists_every_installation_repository_once_with_allowed(
    store_dsn: str, github: GitHub
) -> None:
    async def body(env: Env) -> None:
        data = {"allowed": ["octo-org/hello"]}
        result = await execute(env, "github.list_repositories", {}, data=data)
        assert result == {
            "repositories": [
                {"repo": REPO, "default_branch": "main", "private": True, "allowed": True},
                {"repo": "octo-org/second", "default_branch": "main", "private": False, "allowed": False},
            ]
        }
        assert github.journal() == [
            "GET /user/installations?per_page=100",
            "GET /user/installations/31/repositories?per_page=100",
        ]

    with_env(store_dsn, github, body)


def test_list_repositories_of_unreadable_settings_allow_nothing(store_dsn: str, github: GitHub) -> None:
    async def body(env: Env) -> None:
        # restricted without a list (stored settings that no longer open): fail closed, every entry not allowed
        result = await execute(env, "github.list_repositories", {}, data={"allowed": [], "restricted": True})
        assert [entry["allowed"] for entry in result["repositories"]] == [False, False]
        # no restriction: every entry allowed
        result = await execute(env, "github.list_repositories", {}, data={"allowed": [], "restricted": False})
        assert [entry["allowed"] for entry in result["repositories"]] == [True, True]

    with_env(store_dsn, github, body)


def test_list_repositories_leaves_out_entries_outside_the_contract(store_dsn: str) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/user/installations":
            return httpx.Response(200, json={"installations": [{"id": 1}, {"id": 2}]})
        if request.url.path == "/user/installations/1/repositories":
            good = {"full_name": "o/a", "default_branch": "main", "private": False}
            return httpx.Response(
                200,
                json={
                    "repositories": [
                        good,
                        {**good, "full_name": "bad name"},
                        {**good, "default_branch": "-x"},
                        {**good, "private": "no"},
                        "x",
                    ]
                },
            )
        return httpx.Response(
            200, json={"repositories": [{"full_name": "O/A", "default_branch": "dev", "private": True}]}
        )

    async def main() -> None:
        async with kit_env(store_dsn, github_url="https://api.mock") as env:
            env.context.github_options = GitHubOptions(transport=rest_only(handle))
            env.hub.records[(ALICE, "github")] = make_record(github_body())
            await env.add_ck()
            ctx = context_for(env, {})
            result = await EXECUTORS["github.list_repositories"](ctx)
            # no allow-list in the pre-check data: every listed repository is allowed (KOR-30)
            assert result == {
                "repositories": [{"repo": "o/a", "default_branch": "main", "private": False, "allowed": True}]
            }
            assert f"runner.github repositories_skipped operation_id={ctx.operation.id} count=4" in env.log()

    asyncio.run(main())


def test_get_pull_request_returns_the_pull_request_files_and_comments(store_dsn: str, github: GitHub) -> None:
    async def body(env: Env) -> None:
        result = await execute(env, "github.get_pull_request", {"repo": REPO, "number": 1, "brief": False})
        assert (result["number"], result["title"], result["state"], result["draft"]) == (1, "Feature", "open", False)
        assert result["head"]["ref"] == "feature"
        assert result["base"]["ref"] == "main"
        assert result["url"] == "https://github.example/octo-org/hello/pull/1"
        assert [(f["path"], f["status"]) for f in result["files"]] == [("src/app.py", "modified")]
        assert "patch" in result["files"][0]
        assert [(c["author"], c["body"]) for c in result["comments"]] == [("other-user", "Looks good.")]
        assert result["truncated"] is False
        # GitHub starts computing `mergeable` on the first read: the operation asks once and answers it unknown
        assert (result["mergeable"], result["mergeable_state"]) == (None, "unknown")
        assert github.journal() == [
            f"GET /repos/{REPO}/pulls/1",
            f"GET /repos/{REPO}/pulls/1/files?per_page=100",
            f"GET /repos/{REPO}/issues/1/comments?per_page=100",
        ]
        again = await execute(env, "github.get_pull_request", {"repo": REPO, "number": 1, "brief": False})
        assert (again["mergeable"], again["mergeable_state"]) == (True, "clean")  # a later operation reads it
        assert github.journal()[3] == f"GET /repos/{REPO}/pulls/1"
        assert (await fails(env, "github.get_pull_request", {"repo": REPO, "number": 99})).code == "not_found"

    with_env(store_dsn, github, body)


def test_get_pull_request_cuts_to_the_contract_and_the_event_budget(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    pull = {
        "number": 5,
        "title": "t" * 2000,
        "body": "b" * 300000,
        "state": "closed",
        "draft": True,
        "head": {"ref": "h", "sha": "a" * 40},
        "base": {"ref": "main", "sha": "b" * 40},
        "html_url": "https://github.com/o/r/pull/5",
    }
    files = [
        {"filename": "a.txt", "status": "added", "additions": 1, "deletions": 0, "patch": "+a"},
        {"filename": "big.txt", "status": "modified", "additions": 1, "deletions": 1, "patch": "x" * 5000},
        {"filename": "bin", "status": "modified", "additions": 0, "deletions": 0},
        {"filename": "/abs", "status": "added", "additions": 1, "deletions": 0},
        {"filename": "odd", "status": "weird", "additions": 1, "deletions": 0},
        {"filename": "neg", "status": "added", "additions": -1, "deletions": 0},
        "x",
    ]
    comments_page = [
        {"id": 1, "user": {"login": "dependabot[bot]"}, "body": "c" * 300000, "created_at": "2026-01-01T00:00:00Z"},
        {"id": 2, "user": None, "body": "x", "created_at": "2026-01-01T00:00:00Z"},
        {"id": 3, "user": {"login": "u"}, "body": None, "created_at": "2026-01-01T00:00:00Z"},
    ]

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/files"):
            return httpx.Response(200, json=files)
        if path.endswith("/comments"):
            return httpx.Response(200, json=comments_page)
        return httpx.Response(200, json=pull)

    monkeypatch.setattr(pulls, "RESULT_BUDGET", 600_000)
    monkeypatch.setattr(pulls, "PATCH_LIMIT", 100)
    monkeypatch.setattr(pulls, "MAX_FILES", 5)
    full = {"repo": "o/r", "number": 5, "brief": False}

    async def main() -> None:
        async with kit_env(store_dsn, github_url="https://api.mock") as env:
            env.context.github_options = GitHubOptions(transport=rest_only(handle))
            env.hub.records[(ALICE, "github")] = make_record(github_body())
            await env.add_ck()
            result = await EXECUTORS["github.get_pull_request"](context_for(env, full))
            result_ok("github.get_pull_request", result)
            assert len(result["title"]) == 1024
            assert len(result["body"]) == 262144
            assert [f["path"] for f in result["files"]] == ["a.txt", "big.txt", "bin"]
            assert [f.get("patch") for f in result["files"]] == ["+a", None, None]
            assert [c["id"] for c in result["comments"]] == [1, 3]
            assert result["comments"][1]["body"] == ""
            assert result["truncated"] is True
            pull.update(state="merged")
            with pytest.raises(OperationFailed) as invalid:
                await EXECUTORS["github.get_pull_request"](context_for(env, full))
            assert invalid.value.code == "upstream_error"
            pull.update(state="open", head={"ref": "-bad", "sha": "a" * 40})
            with pytest.raises(OperationFailed):
                await EXECUTORS["github.get_pull_request"](context_for(env, full))

    asyncio.run(main())


def test_get_pull_request_fits_a_large_pull_request_into_one_event(store_dsn: str) -> None:
    pull = {
        "number": 9,
        "title": "Large",
        "body": "ü" * 150000,
        "state": "open",
        "draft": False,
        "head": {"ref": "h", "sha": "a" * 40},
        "base": {"ref": "main", "sha": "b" * 40},
        "html_url": "https://github.com/o/r/pull/9",
    }
    files = [
        {"filename": f"f{n}.txt", "status": "modified", "additions": 1, "deletions": 1, "patch": "p" * 2000}
        for n in range(300)
    ]
    comments_page = [
        {"id": n, "user": {"login": "u"}, "body": "c" * 1000, "created_at": "2026-01-01T00:00:00Z"}
        for n in range(1, 301)
    ]

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/files"):
            return httpx.Response(200, json=files)
        if path.endswith("/comments"):
            return httpx.Response(200, json=comments_page)
        return httpx.Response(200, json=pull)

    async def main() -> None:
        async with kit_env(store_dsn, github_url="https://api.mock") as env:
            env.context.github_options = GitHubOptions(transport=rest_only(handle))
            env.hub.records[(ALICE, "github")] = make_record(github_body())
            await env.add_ck()
            result = await execute(env, "github.get_pull_request", {"repo": "o/r", "number": 9, "brief": False})
            assert len(body_json(result)) <= pulls.RESULT_BUDGET
            assert result["truncated"] is True  # newest comments left out
            # the body gives way first, down to one character, which the next answer continues
            assert result["body"] == "ü"
            assert (result["body_offset"], result["body_next_offset"]) == (0, 1)
            kept = [c["id"] for c in result["comments"]]
            assert 0 < len(kept) < 300
            assert kept == list(range(1, len(kept) + 1))  # the oldest comments stay
            assert len(result["files"]) == 300
            comments_page[:] = comments_page[:10]
            pull["body"] = "short"
            fitted = await execute(env, "github.get_pull_request", {"repo": "o/r", "number": 9, "brief": False})
            assert len(body_json(fitted)) <= pulls.RESULT_BUDGET
            assert len(fitted["comments"]) == 10
            assert (fitted["body"], fitted["body_next_offset"]) == ("short", None)
            assert 0 < sum("patch" in f for f in fitted["files"]) < 300
            pull["title"] = "t" * 1000
            pull["body"] = "b" * 262144
            files[:] = [{**f, "filename": "x" * 4000 + str(n)} for n, f in enumerate(files[:60])]
            squeezed = await execute(env, "github.get_pull_request", {"repo": "o/r", "number": 9, "brief": False})
            assert len(body_json(squeezed)) <= pulls.RESULT_BUDGET

    asyncio.run(main())


def test_create_branch_from_a_branch_or_sha_and_branch_exists(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(env: Env) -> None:
        main_sha = github.repo()["refs"]["refs/heads/main"]
        result = await execute(env, "github.create_branch", {"repo": REPO, "branch": "work", "from": "main"})
        assert result == {"branch": "work", "sha": main_sha}
        assert github.repo()["refs"]["refs/heads/work"] == main_sha
        assert github.journal() == [
            f"POST /{REPO}.git/git-upload-pack",
            f"GET /{REPO}.git/info/refs?service=git-receive-pack",
            f"POST /{REPO}.git/git-receive-pack",
        ]
        assert (await execute(env, "github.create_branch", {"repo": REPO, "branch": "w2", "from": main_sha}))[
            "sha"
        ] == main_sha
        short = await execute(env, "github.create_branch", {"repo": REPO, "branch": "w3", "from": main_sha[:7]})
        assert short["sha"] == main_sha
        exists = await fails(env, "github.create_branch", {"repo": REPO, "branch": "work", "from": "feature"})
        assert (exists.code, exists.retryable) == ("branch_exists", False)
        missing = await fails(env, "github.create_branch", {"repo": REPO, "branch": "w4", "from": "nope"})
        assert missing.code == "not_found"
        # a retry that finds the branch it created itself succeeds
        again = await execute(env, "github.create_branch", {"repo": REPO, "branch": "work", "from": "main"}, attempt=2)
        assert again == {"branch": "work", "sha": main_sha}
        other = await fails(env, "github.create_branch", {"repo": REPO, "branch": "work", "from": "feature"}, attempt=2)
        assert other.code == "branch_exists"
        no_pushes(monkeypatch)  # GitHub's REST answer names what is wrong
        github.faults({"route": "POST /repos/{owner}/{repo}/git/refs", "kind": "error", "status": 500, "times": 1})
        server = await fails(env, "github.create_branch", {"repo": REPO, "branch": "w5", "from": "main"})
        assert (server.code, server.retryable) == ("upstream_error", True)
        github.faults({"route": "POST /repos/{owner}/{repo}/git/refs", "kind": "retry_after", "retry_after": 3})
        limited = await fails(env, "github.create_branch", {"repo": REPO, "branch": "w5", "from": "main"})
        assert (limited.code, limited.retryable, limited.retry_after) == ("upstream_error", True, 3.0)
        github.faults({"route": "POST /repos/{owner}/{repo}/git/refs", "kind": "secondary_rate_limit"})
        secondary = await fails(env, "github.create_branch", {"repo": REPO, "branch": "w5", "from": "main"})
        assert (secondary.retryable, secondary.retry_after) == (True, 60.0)
        bad_sha = await fails(env, "github.create_branch", {"repo": REPO, "branch": "w6", "from": "0" * 40})
        assert bad_sha.code == "upstream_error"

    with_env(store_dsn, github, body)


def test_create_branch_maps_a_409_to_branch_exists(store_dsn: str) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(409, json={"message": "Conflict"})
        if request.url.path.endswith("/heads/b"):
            return httpx.Response(404, json={"message": "Not Found"})
        return httpx.Response(200, json={"object": {"sha": "a" * 40}})

    async def main() -> None:
        async with kit_env(store_dsn, github_url="https://api.mock") as env:
            env.context.github_options = GitHubOptions(transport=rest_only(handle))
            env.hub.records[(ALICE, "github")] = make_record(github_body())
            await env.add_ck()
            failed = await fails(env, "github.create_branch", {"repo": "o/r", "branch": "b", "from": "main"})
            assert failed.code == "branch_exists"
            unreadable = await fails(
                env, "github.create_branch", {"repo": "o/r", "branch": "b", "from": "main"}, attempt=2
            )
            assert unreadable.code == "branch_exists"

    asyncio.run(main())


def delete_params(branch: str, sha: str, repo: str = REPO) -> dict[str, Any]:
    return {"repo": repo, "branch": branch, "expected_sha": sha}


def test_delete_branch_deletes_at_the_expected_head_and_names_the_commit(store_dsn: str, github: GitHub) -> None:
    """The branch is deleted while its head is `expected_sha`; the result names that commit, with which
    `github.create_branch` makes the branch again, and the repository's open pull requests that had the branch as
    their head or as their base."""

    async def body(env: Env) -> None:
        refs = github.repo()["refs"]
        topic, feature = refs["refs/heads/topic"], refs["refs/heads/feature"]
        result = await execute(env, "github.delete_branch", delete_params("topic", topic))
        assert result == {"branch": "topic", "sha": topic, "pull_requests": []}
        assert "refs/heads/topic" not in github.repo()["refs"]
        assert github.journal() == [
            f"POST /{REPO}.git/git-upload-pack",
            f"GET /repos/{REPO}/pulls?state=open&head=octo-org%3Atopic&per_page=100",
            f"GET /repos/{REPO}/pulls?state=open&base=topic&per_page=100",
            f"GET /{REPO}.git/info/refs?service=git-receive-pack",
            f"POST /{REPO}.git/git-receive-pack",
        ]
        restored = await execute(env, "github.create_branch", {"repo": REPO, "branch": "topic", "from": result["sha"]})
        assert restored == {"branch": "topic", "sha": topic}
        assert github.repo()["refs"]["refs/heads/topic"] == topic
        # the result names the open pull request from the branch, which GitHub closes, and the one into the branch
        into = {"repo": REPO, "head": "topic", "base": "feature", "title": "Into feature", "draft": True}
        based = (await execute(env, "github.create_pull_request", into))["number"]
        assert based != 1
        with_pull = await execute(env, "github.delete_branch", delete_params("feature", feature))
        assert with_pull == {"branch": "feature", "sha": feature, "pull_requests": sorted([1, based])}
        assert "refs/heads/feature" not in github.repo()["refs"]
        assert {pull["number"]: pull["state"] for pull in github.repo()["pulls"]}[1] == "closed"

    with_env(store_dsn, github, body)


def test_delete_branch_refuses_another_head_and_a_missing_branch(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A branch at another commit than `expected_sha` stays, and the refusal names the head found - also when the
    branch moved between the read and the deletion; a branch that does not exist is reported as that."""

    async def body(env: Env) -> None:
        refs = github.repo()["refs"]
        main, topic = refs["refs/heads/main"], refs["refs/heads/topic"]
        moved = await fails(env, "github.delete_branch", delete_params("topic", main))
        assert (moved.code, moved.retryable) == ("non_fast_forward", False)
        assert moved.message == f"head_changed: the branch is at {topic}, not at expected_sha; nothing was deleted."
        assert github.journal() == [f"POST /{REPO}.git/git-upload-pack"]  # the read alone: nothing was asked to go
        missing = await fails(env, "github.delete_branch", delete_params("nope", main))
        assert (missing.code, missing.message, missing.retryable) == ("not_found", "The branch does not exist.", False)
        assert github.repo()["refs"] == refs

        # the branch gets a commit after the read: GitHub compares the old commit itself and deletes nothing
        listed = branches._open_from

        async def commit_in_between(*args: Any) -> list[int]:
            found = await listed(*args)
            github.double.world.add_commit({"repo": REPO, "branch": "topic", "commit": {"files": {"docs/b.md": "b\n"}}})
            return found

        monkeypatch.setattr(branches, "_open_from", commit_in_between)
        raced = await fails(env, "github.delete_branch", delete_params("topic", topic))
        now = github.repo()["refs"]["refs/heads/topic"]
        assert now != topic
        assert (raced.code, raced.retryable) == ("non_fast_forward", False)
        assert raced.message == f"head_changed: the branch is at {now}, not at expected_sha; nothing was deleted."
        assert not [line for line in github.journal() if line.startswith("DELETE ")]

    with_env(store_dsn, github, body)


def add_commit_to_topic(github: GitHub) -> None:
    github.double.world.add_commit({"repo": REPO, "branch": "topic", "commit": {"files": {"docs/c.md": "c\n"}}})


def test_delete_branch_never_deletes_a_branch_a_commit_reached_before_the_deletion(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A branch is never deleted without a comparison of its head made at GitHub itself. A commit that arrives between
    the read of the head and the deletion stays on the branch, and the operation is no success: when it arrives before
    the command of the push reaches GitHub, GitHub refuses the command; when the push gets no answer and the commit
    arrives right after the head was read again, nothing else deletes the branch."""

    async def body(env: Env) -> None:
        topic = github.repo()["refs"]["refs/heads/topic"]
        sent = GitHubClient.receive_pack

        async def commit_before_the_command(self: GitHubClient, *args: Any) -> int:
            add_commit_to_topic(github)
            return await sent(self, *args)

        with monkeypatch.context() as patched:
            patched.setattr(GitHubClient, "receive_pack", commit_before_the_command)
            raced = await fails(env, "github.delete_branch", delete_params("topic", topic))
        first = github.repo()["refs"]["refs/heads/topic"]
        assert first != topic
        assert (raced.code, raced.retryable) == ("non_fast_forward", False)
        assert raced.message == f"head_changed: the branch is at {first}, not at expected_sha; nothing was deleted."

        read, reads = gitdata.tip, 0

        async def commit_after_the_second_read(*args: Any, **kw: Any) -> str | None:
            nonlocal reads
            found = await read(*args, **kw)
            reads += 1
            if reads == 2:
                add_commit_to_topic(github)
            return found

        async def no_answer(*_args: Any) -> int:
            raise GitHubError("unreachable", retryable=True)

        with monkeypatch.context() as patched:
            patched.setattr(GitHubClient, "receive_pack", no_answer)
            patched.setattr(gitdata, "tip", commit_after_the_second_read)
            unanswered = await fails(env, "github.delete_branch", delete_params("topic", first))
        assert reads == 2
        second = github.repo()["refs"]["refs/heads/topic"]
        assert second not in (topic, first)  # the branch stays, with the commit that arrived
        assert (unanswered.code, unanswered.retryable) == ("upstream_error", True)
        assert not [line for line in github.journal() if line.startswith("DELETE ")]

    with_env(store_dsn, github, body)


def test_delete_branch_counts_a_deletion_that_took_effect_as_deleted_on_a_later_attempt(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The push deletes the branch, its answer is lost and the read of the head after it fails: that attempt ends as a
    failure of the moment, and the next attempt of the same operation, which finds no branch, ends as deleted with the
    pull requests read before - never as `not_found`. Another operation on the branch that is gone is `not_found`."""

    async def body(env: Env) -> None:
        feature = github.repo()["refs"]["refs/heads/feature"]
        params = delete_params("feature", feature)
        first = context_for(env, params)
        sent, read, reads = GitHubClient.receive_pack, gitdata.tip, 0

        async def lost(self: GitHubClient, *args: Any) -> int:
            await sent(self, *args)
            raise GitHubError("unreachable", retryable=True)

        async def second_read_fails(*args: Any, **kw: Any) -> str | None:
            nonlocal reads
            reads += 1
            if reads == 2:
                raise GitHubError("unreachable", retryable=True)
            return await read(*args, **kw)

        with monkeypatch.context() as patched:
            patched.setattr(GitHubClient, "receive_pack", lost)
            patched.setattr(gitdata, "tip", second_read_fails)
            with pytest.raises(OperationFailed) as open_outcome:
                await EXECUTORS["github.delete_branch"](first)
        assert reads == 2
        assert (open_outcome.value.code, open_outcome.value.retryable) == ("upstream_error", True)
        assert "refs/heads/feature" not in github.repo()["refs"]  # the deletion took effect
        sent_before = len(github.journal())

        other = await fails(env, "github.delete_branch", params)  # another operation never deleted this branch
        assert (other.code, other.retryable) == ("not_found", False)
        later = OperationContext(
            context=first.context,
            operation=first.operation,
            session=first.session,
            params=params,
            data={},
            attempt=2,
            env=first.env,
        )
        done = await EXECUTORS["github.delete_branch"](later)
        result_ok("github.delete_branch", done)
        assert done == {"branch": "feature", "sha": feature, "pull_requests": [1]}
        # each of the two later runs read the head and asked for nothing else
        assert github.journal()[sent_before:] == [f"POST /{REPO}.git/git-upload-pack"] * 2
        again = await fails(env, "github.delete_branch", params)
        assert again.code == "not_found"

    with_env(store_dsn, github, body)


def test_delete_branch_passes_the_refusal_of_github_on_unchanged(store_dsn: str, github: GitHub) -> None:
    """A branch a rule of GitHub protects: the operation ends with GitHub's own reason unchanged, not retryable, the
    branch stays, and no other request deletes it."""

    async def body(env: Env) -> None:
        topic = github.repo()["refs"]["refs/heads/topic"]
        found = github.double.world.repo("octo-org", "hello")
        assert found is not None
        found.branch_rules["topic"] = [{"type": "deletion"}]
        refused = await fails(env, "github.delete_branch", delete_params("topic", topic))
        assert (refused.code, refused.retryable) == ("upstream_error", False)
        assert refused.message == (
            "GitHub refused the deletion of the branch: "
            "ng refs/heads/topic push declined due to repository rule violations"
        )
        assert github.repo()["refs"]["refs/heads/topic"] == topic
        assert not [line for line in github.journal() if line.startswith("DELETE ")]
        assert "runner.github git_push_refused reason=" in env.log()

    with_env(store_dsn, github, body)


def test_delete_branch_never_rewrites_a_refusal_of_the_push_request(store_dsn: str) -> None:
    """GitHub refuses the request of the push itself, a right the token lacks: the operation ends with exactly that
    status, not retryable, and no request deletes the branch."""
    sha, asked = "a" * 40, []

    def handle(request: httpx.Request) -> httpx.Response:
        asked.append(request.method)
        if request.url.path.endswith("/pulls"):
            return httpx.Response(200, json=[])
        return httpx.Response(200, json={"object": {"sha": sha}})

    async def main() -> None:
        async with kit_env(store_dsn, github_url="https://api.mock") as env:
            env.context.github_options = GitHubOptions(transport=rest_only(handle))
            env.hub.records[(ALICE, "github")] = make_record(github_body())
            await env.add_ck()
            refused = await fails(env, "github.delete_branch", delete_params("b", sha, "o/r"))
            assert (refused.code, refused.retryable) == ("upstream_error", False)
            assert refused.message is not None
            assert refused.message.startswith("GitHub refused the request: ")
            assert " answered HTTP 403 (forbidden)" in refused.message
            assert "DELETE" not in asked

    asyncio.run(main())


def test_delete_branch_reports_an_unreachable_github_as_that(store_dsn: str) -> None:
    """GitHub not reachable is a failure of the moment (`upstream_error`, retryable), never a refusal."""

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route to host", request=request)

    async def main() -> None:
        async with kit_env(store_dsn, github_url="https://api.mock") as env:
            env.context.github_options = GitHubOptions(transport=httpx.MockTransport(down))
            env.hub.records[(ALICE, "github")] = make_record(github_body())
            await env.add_ck()
            failed = await fails(env, "github.delete_branch", delete_params("b", "a" * 40, "o/r"))
            assert (failed.code, failed.retryable) == ("upstream_error", True)
            assert failed.message is None or "refused" not in failed.message

    asyncio.run(main())


def test_delete_branch_reports_a_5xx_and_a_429_as_failures_of_the_moment(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A `5xx` and a `429` of GitHub are `upstream_error` with `retryable`, never a refusal, the branch stays and no
    other request deletes it; a push whose answer is lost has deleted the branch when it is gone afterwards."""

    async def body(env: Env) -> None:
        refs = github.repo()["refs"]
        topic, feature = refs["refs/heads/topic"], refs["refs/heads/feature"]
        sent = GitHubClient.receive_pack

        async def lost(self: GitHubClient, *args: Any) -> int:
            await sent(self, *args)
            raise GitHubError("unreachable", retryable=True)

        with monkeypatch.context() as patched:
            patched.setattr(GitHubClient, "receive_pack", lost)
            done = await execute(env, "github.delete_branch", delete_params("feature", feature))
        assert done == {"branch": "feature", "sha": feature, "pull_requests": [1]}
        assert "refs/heads/feature" not in github.repo()["refs"]
        for route in ("GET /{owner}/{repo}.git/info/refs", "POST /{owner}/{repo}.git/git-receive-pack"):
            github.faults({"route": route, "kind": "error", "status": 502, "times": 5})
            server = await fails(env, "github.delete_branch", delete_params("topic", topic))
            assert (server.code, server.retryable) == ("upstream_error", True)
            github.faults({"route": route, "kind": "retry_after", "retry_after": 3})
            limited = await fails(env, "github.delete_branch", delete_params("topic", topic))
            assert (limited.code, limited.retryable) == ("upstream_error", True)
            github.faults()
        assert github.repo()["refs"]["refs/heads/topic"] == topic
        assert not [line for line in github.journal() if line.startswith("DELETE ")]
        done = await execute(env, "github.delete_branch", delete_params("topic", topic))
        assert done == {"branch": "topic", "sha": topic, "pull_requests": []}
        assert "refs/heads/topic" not in github.repo()["refs"]

    with_env(store_dsn, github, body)


def test_create_pull_request_opens_a_draft_or_returns_the_existing_one(store_dsn: str, github: GitHub) -> None:
    async def body(env: Env) -> None:
        params = {"repo": REPO, "head": "topic", "base": "main", "title": "Topic", "body": "Text.", "draft": True}
        created = await execute(env, "github.create_pull_request", params)
        assert created["draft"] is True
        assert "existing" not in created
        assert created["url"] == f"https://github.example/{REPO}/pull/{created['number']}"
        assert github.journal() == [
            f"GET /repos/{REPO}/pulls?head=octo-org%3Atopic&base=main&state=open",
            f"POST /repos/{REPO}/pulls",
        ]
        existing = await execute(env, "github.create_pull_request", {**params, "head": "feature", "draft": False})
        assert (existing["number"], existing["existing"]) == (1, True)
        assert github.paths()[-1] == f"GET /repos/{REPO}/pulls"
        without_body = {k: v for k, v in params.items() if k != "body"}
        same = await execute(env, "github.create_pull_request", without_body)
        assert same == {**created, "existing": True}
        no_commits = {**params, "head": "main", "base": "topic"}
        assert (await fails(env, "github.create_pull_request", no_commits)).code == "upstream_error"
        unknown = {**params, "head": "nope"}
        assert (await fails(env, "github.create_pull_request", unknown)).code == "not_found"

    with_env(store_dsn, github, body)


PAGE_PREFIX = f"https://agent.example.org/github/{REPO}/pull/"


def test_create_pull_request_with_the_hubs_page_address_writes_it_first_and_reads_nothing_after(
    store_dsn: str, github: GitHub
) -> None:
    """PR-2279 with ADR-2032 pull request B: the second write with the page address first is the one extra request of a
    creation, and its own answer is the result - no read after it; without the hub's answer the creation is as above."""

    async def body(env: Env) -> None:
        params = {"repo": REPO, "head": "topic", "base": "main", "title": "Topic", "body": "Text.", "draft": True}
        created = await execute(env, "github.create_pull_request", params, checked={"pull_page": PAGE_PREFIX})
        number = created["number"]
        assert created["url"] == f"https://github.example/{REPO}/pull/{number}"
        assert github.journal() == [
            f"GET /repos/{REPO}/pulls?head=octo-org%3Atopic&base=main&state=open",
            f"POST /repos/{REPO}/pulls",
            f"PATCH /repos/{REPO}/pulls/{number}",
        ]
        sent = [r["body"] for r in github.double.journal.records() if r["method"] == "PATCH"]
        assert sent == [{"body": f"{PAGE_PREFIX}{number}\n\nText."}]
        stored = next(p for p in github.repo()["pulls"] if p["number"] == number)
        assert stored["body"] == f"{PAGE_PREFIX}{number}\n\nText."

    with_env(store_dsn, github, body)


def test_create_pull_request_answers_a_pull_request_opened_meanwhile(store_dsn: str) -> None:
    lists: list[list[Any]] = [[], [{"number": 7, "html_url": "https://github.com/o/r/pull/7", "id": 70, "draft": True}]]

    def handle(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(
                422,
                json={
                    "message": "Validation Failed",
                    "errors": [{"message": "A pull request already exists for o:h."}],
                },
            )
        return httpx.Response(200, json=lists.pop(0) if lists else {"not": "a list"})

    async def main() -> None:
        async with kit_env(store_dsn, github_url="https://api.mock") as env:
            env.context.github_options = GitHubOptions(transport=rest_only(handle))
            env.hub.records[(ALICE, "github")] = make_record(github_body())
            await env.add_ck()
            params = {"repo": "o/r", "head": "h", "base": "main", "title": "T", "draft": True}
            found = await execute(env, "github.create_pull_request", params)
            assert found == {
                "number": 7,
                "url": "https://github.com/o/r/pull/7",
                "id": 70,
                "draft": True,
                "existing": True,
            }
            assert (await fails(env, "github.create_pull_request", params)).code == "upstream_error"

    asyncio.run(main())


def test_create_pull_request_with_a_race_that_left_nothing_open(store_dsn: str) -> None:
    posts = [
        httpx.Response(422, json={"message": "A pull request already exists for o:h."}),
        httpx.Response(502, json={"message": "Bad Gateway"}),
    ]

    def handle(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return posts.pop(0)
        return httpx.Response(200, json=[])

    async def main() -> None:
        async with kit_env(store_dsn, github_url="https://api.mock") as env:
            env.context.github_options = GitHubOptions(transport=rest_only(handle))
            env.hub.records[(ALICE, "github")] = make_record(github_body())
            await env.add_ck()
            params = {"repo": "o/r", "head": "h", "base": "main", "title": "T", "draft": True}
            assert (await fails(env, "github.create_pull_request", params)).code == "upstream_error"
            server = await fails(env, "github.create_pull_request", params)
            assert (server.code, server.retryable) == ("upstream_error", True)

    asyncio.run(main())


def test_comment_posts_once_and_unknown_numbers_are_not_found(store_dsn: str, github: GitHub) -> None:
    async def body(env: Env) -> None:
        result = await execute(env, "github.comment", {"repo": REPO, "number": 1, "body": "Done."})
        assert result["url"].startswith(f"https://github.example/{REPO}/pull/1#issuecomment-")
        assert github.journal() == [f"POST /repos/{REPO}/issues/1/comments"]
        assert [c["body"] for c in github.repo()["comments"]][-1] == "Done."
        assert (await fails(env, "github.comment", {"repo": REPO, "number": 42, "body": "x"})).code == "not_found"

    with_env(store_dsn, github, body)


def test_a_report_whose_record_alone_counts_is_not_posted(store_dsn: str, github: GitHub) -> None:
    """Pull request records, switch `records_decide`: the hub stored the local CI record and answered `post: false`
    (`local_ci_record.alone`), so nothing is checked or posted and the result says so without a comment."""

    async def body(env: Env) -> None:
        checked = {"local_ci_record": {"accepted": True, "post": False}}
        params = {"repo": REPO, "number": 1, "body": "Local CI report."}
        result = await execute(env, "github.comment", params, checked=checked)
        assert result == {"local_ci_record": {"accepted": True, "posted": False}}
        assert github.journal() == []
        # any other answer of the hub posts the comment
        posted = await execute(env, "github.comment", params, checked={"local_ci_record": {"accepted": True}})
        assert posted["url"].startswith(f"https://github.example/{REPO}/pull/1#issuecomment-")
        assert github.journal() == [f"POST /repos/{REPO}/issues/1/comments"]

    with_env(store_dsn, github, body)


def test_answers_with_non_https_urls_are_upstream_errors(store_dsn: str, start_github: Any) -> None:
    github = start_github(public=None)

    async def body(env: Env) -> None:
        failed = await fails(env, "github.comment", {"repo": REPO, "number": 1, "body": "x"})
        assert (failed.code, failed.retryable) == ("upstream_error", False)

    with_env(store_dsn, github, body)


def test_operations_need_the_owners_usable_connection(store_dsn: str, github: GitHub) -> None:
    async def body(env: Env) -> None:
        params = {"repo": REPO, "number": 1, "body": "x"}
        assert (await fails(env, "github.comment", params)).code == "github_not_connected"
        assert (await fails(env, "github.comment", params, owner=None)).code == "github_not_connected"
        env.hub.records[(ALICE, "github")] = make_record(github_body(token="revoked-token"))
        await env.add_ck()
        revoked = await fails(env, "github.comment", params)
        assert (revoked.code, revoked.retryable) == ("github_not_connected", False)
        assert revoked.message is not None
        async with env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.credential_cache")
        env.hub.records[(ALICE, "github")] = make_record({**github_body(), "token": "has space"})
        assert (await fails(env, "github.comment", params)).code == "github_not_connected"
        async with env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.credential_cache")
        env.hub.tamper.append("bad_signature")
        unreachable = await fails(env, "github.comment", params)
        assert (unreachable.code, unreachable.retryable) == ("upstream_error", True)

    with_env(store_dsn, github, body, token=None)


def precheck_request(env: Env, op_type: str, params: dict[str, Any], owner: str | None = ALICE) -> PrecheckRequest:
    settings = type(DEFAULTS)(
        repositories=frozenset({REPO, "octo-org/hidden"}), protected_branches=(), pr_draft_default=True
    )
    return PrecheckRequest(
        context=env.context,
        operation=SimpleNamespace(id=uuid7(), type=op_type, actor_id=owner, owner_id=owner, wg_id=RELEASED_WG),  # type: ignore[arg-type]
        session=session_of(owner),  # type: ignore[arg-type]
        settings=settings,
        params=params,
    )


async def own(env: Env, owner: str = ALICE) -> dict[str, Any]:
    """The pre-check data of an operation that acts with the owner's primary record (KOR-47)."""
    async with env.pool.connection() as conn:
        record_id = await identities.primary_id(conn, owner)
    return {
        "github_identity": record_id,
        "identity_owner": owner,
        "identity_kind": "user",
        "identity_primary": True,
        "acting_user": owner,
    }


async def refused(env: Env, op_type: str, params: dict[str, Any], **kw: Any) -> str:
    with pytest.raises(CheckFailed) as failed:
        await PRECHECKS[op_type](precheck_request(env, op_type, params, **kw))
    assert failed.value.error()["code"] == failed.value.code
    return failed.value.code


def test_prechecks_check_connection_and_repository_access(store_dsn: str, github: GitHub) -> None:
    async def body(env: Env) -> None:
        assert set(PRECHECKS) == set(EXECUTORS)
        listed = await PRECHECKS["github.list_repositories"](precheck_request(env, "github.list_repositories", {}))
        assert listed.data == {"allowed": ["octo-org/hello", "octo-org/hidden"], "restricted": True, **await own(env)}
        assert github.journal() == ["GET /user"]  # the account check of the token, once per record version
        for op_type in (
            "github.get_pull_request",
            "github.create_branch",
            "github.create_pull_request",
            "github.comment",
        ):
            # a new pull request carries a text, judged by the comment gate (ADR-382), and is a draft (ADR-1298)
            params: dict[str, Any] = {
                "repo": REPO,
                "head": "feature",
                "base": "main",
                "title": "T",
                "body": "One sentence.",
            }
            params = {**params, "draft": True} if op_type == "github.create_pull_request" else params
            found = await PRECHECKS[op_type](precheck_request(env, op_type, params))
            # a comment that is no review record names that fact for the hub and reads nothing more (ADR-1145), and a
            # type that may write labels names whether the account may label (`labeller.MAY_LABEL`, #2050)
            facts = (
                {review_once.DATA: review_once.NOT_A_REVIEW.registration(), labeller.MAY_LABEL: True}
                if op_type == "github.comment"
                else {}
            )
            assert (found.dedupe, found.data) == ({}, {**facts, **await own(env)})
        # the rule of the text comes over the Git protocol (`absent.contents`), which costs no counted request
        # the repository's answer is fresh for `quota.FRESH_REPO_S` (ADR-798): asked once, then given again
        assert rest(github.paths()) == ["GET /user", f"GET /repos/{REPO}"]
        assert await refused(env, "github.comment", {"repo": "octo-org/hidden"}) == "repo_not_accessible"
        assert await refused(env, "github.comment", {"repo": REPO}, owner=None) == "identity_forbidden"
        assert await refused(env, "github.list_repositories", {}, owner=None) == "identity_forbidden"
        github.clock.now += quota.FRESH_REPO_S  # the fresh answer ended: the repository is asked again
        github.faults({"route": "GET /repos/{owner}/{repo}", "kind": "error", "status": 503, "times": 1})
        assert await refused(env, "github.comment", {"repo": REPO}) == "upstream_error"
        env.hub.records[(ALICE, "github")] = make_record(github_body(token=OTHER_TOKEN + "-revoked"), version=2)
        async with env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.credential_cache")
        assert await refused(env, "github.comment", {"repo": REPO}) == "github_not_connected"
        async with env.pool.connection() as conn:
            await conn.execute("DELETE FROM runner.credential_cache")
        env.hub.tamper.append("bad_signature")
        assert await refused(env, "github.list_repositories", {}) == "upstream_error"

    with_env(store_dsn, github, body)


def test_the_modules_expose_their_executors() -> None:
    # part I; RUN-10 adds checkout, commit and push (asserted in its own suites)
    assert {
        "github.list_repositories": repos.execute,
        "github.get_pull_request": pulls.execute_get,
        "github.create_branch": branches.execute,
        "github.create_pull_request": pulls.execute_create,
        "github.comment": comments.execute,
    }.items() <= EXECUTORS.items()
    # the comment gate, then the facts of the review comments (ADR-1145)
    assert PRECHECKS["github.comment"].__wrapped__ is review_once.checked  # type: ignore[attr-defined]
    assert PRECHECKS["github.update_pull_request"].__wrapped__ is text_gate.checked  # type: ignore[attr-defined]


def test_a_brief_pull_request_holds_the_header_and_the_state_of_the_checks(store_dsn: str, github: GitHub) -> None:
    """Without `brief`, the default (HOT-52): no body, files or comments - the answer of any pull request stays small
    enough to read - but the head, `mergeable` and the state of the head's checks."""

    async def body(env: Env) -> None:
        result = await execute(env, "github.get_pull_request", {"repo": REPO, "number": 1})
        result_ok("github.get_pull_request", result)
        assert (result["brief"], result["body"], result["files"], result["comments"]) == (True, None, [], [])
        assert (result["number"], result["state"], result["draft"], result["head"]["ref"]) == (
            1,
            "open",
            False,
            "feature",
        )
        # GitHub starts computing `mergeable` on the first read: one query, the answer unknown
        assert (result["mergeable"], result["mergeable_state"]) == (None, "unknown")
        assert result["checks"]["state"] in ("success", "failure", "pending", "none")
        again = await execute(env, "github.get_pull_request", {"repo": REPO, "number": 1})
        assert (again["mergeable"], again["mergeable_state"]) == (True, "clean")  # a later operation reads it
        journal = github.journal()
        assert not any("/files" in line or "/comments" in line for line in journal)
        # the pull request and its head's checks with one GraphQL query (`pullquery`) per operation, no REST read
        assert [line for line in journal if line.startswith("POST /graphql")] == ["POST /graphql"] * 2
        assert not any("/pulls/1" in line or "/check-runs" in line for line in journal)
        assert not any(line.partition("?")[0].endswith("/status") for line in journal)

    with_env(store_dsn, github, body)


def test_a_brief_pull_request_without_its_query_reads_with_rest(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the query cannot answer (`pullquery.brief` None), the brief answer reads the pull request and the head's
    check runs and combined status with REST, as before."""

    async def no_query(*_args: Any) -> None:
        return None

    monkeypatch.setattr(pullquery, "brief", no_query)

    async def body(env: Env) -> None:
        result = await execute(env, "github.get_pull_request", {"repo": REPO, "number": 1})
        # one read of the pull request, `mergeable` as GitHub first answers it (unknown), not read again
        assert (result["mergeable"], result["mergeable_state"], result["brief"]) == (None, "unknown", True)
        journal = github.journal()
        assert [line for line in journal if line == f"GET /repos/{REPO}/pulls/1"] == [f"GET /repos/{REPO}/pulls/1"]
        assert any("/check-runs" in line for line in journal)
        # the combined status, asked with `per_page` (ADR-871)
        assert any(line.partition("?")[0].endswith("/status") for line in journal)

    with_env(store_dsn, github, body)


CHECK_RUNS = "GET /repos/{owner}/{repo}/commits/{ref}/check-runs"


def test_a_brief_pull_request_names_its_checks_and_goes_without_them_when_github_refuses_them(
    store_dsn: str, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`brief: true`: the state of the head's checks as `github.get_checks` gives it (a failed run: `failure`); when
    GitHub refuses reading the checks for good the answer keeps the header and goes without `checks` (unknown); a
    failure a retry may mend fails the read, so the operation waits for GitHub; a refused token fails it as any read."""
    hello = github.double.world.repo("octo-org", "hello")
    assert hello is not None
    head = str(hello.refs["refs/heads/feature"])
    hello.check_runs.append(CheckRun(902, "ci", head, "completed", "failure"))
    params = {"repo": REPO, "number": 1, "brief": True}
    query = pullquery.brief

    async def no_query(*_args: Any) -> None:
        return None

    async def body(env: Env) -> None:
        result = await execute(env, "github.get_pull_request", params)  # the query names the failed run
        assert (result["head"]["sha"], result["checks"], result["truncated"]) == (head, {"state": "failure"}, False)
        assert query is pullquery.brief
        monkeypatch.setattr(pullquery, "brief", no_query)  # the REST reads of the checks from here on
        result = await execute(env, "github.get_pull_request", params)
        assert (result["head"]["sha"], result["checks"], result["truncated"]) == (head, {"state": "failure"}, False)
        github.clock.now += quota.FRESH_CHECKS_S  # ADR-798: the kept checks answer ends, the next read asks GitHub
        github.faults({"route": CHECK_RUNS, "kind": "error", "status": 502, "times": 1})
        failed = await fails(env, "github.get_pull_request", params)
        assert (failed.code, failed.retryable) == ("upstream_error", True)

        async def forbidden(*_args: Any) -> dict[str, Any]:
            raise GitHubError("forbidden", status=403)

        with monkeypatch.context() as patched:
            patched.setattr(merge, "checks_of", forbidden)
            refused = await execute(env, "github.get_pull_request", params)
        assert "checks" not in refused
        assert (refused["brief"], refused["head"]["sha"], refused["mergeable"]) == (True, head, True)

        async def revoked(*_args: Any) -> dict[str, Any]:
            raise GitHubError("unauthorized", status=401)

        with monkeypatch.context() as patched:  # a refused token is told as in any read, not hidden
            patched.setattr(merge, "checks_of", revoked)
            unauthorized = await fails(env, "github.get_pull_request", params)
        assert unauthorized.code == "github_not_connected"

    with_env(store_dsn, github, body)
