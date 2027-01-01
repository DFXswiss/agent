"""U-RUN-github: executors I and pre-checks against the GitHub double (05-runner.md section 12.1, 03-api.md section 9):
results checked against `contracts/ops/<type>.result.json`, the double's journal with the exact REST sequence, and the
failure forms (5xx, 429, secondary limit, 404, 409/422 `branch_exists`, revoked token, missing connection)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from psycopg.types.json import Jsonb

from agent_doubles.github.repos import CheckRun
from agent_guest.schema import SchemaSet
from agent_runner.credentials import identities
from agent_runner.crypto.encoding import body_json
from agent_runner.crypto.ids import uuid7
from agent_runner.github import (
    branches,
    comments,
    labeller,
    merge,
    pullquery,
    pulls,
    quota,
    repos,
    review_once,
    text_gate,
)
from agent_runner.github.client import GitHubError, GitHubOptions
from agent_runner.github.executors import EXECUTORS
from agent_runner.github.op_prechecks import PRECHECKS
from agent_runner.operations import creations, records
from agent_runner.operations.extensions import CheckFailed, OperationContext, OperationFailed, PrecheckRequest
from agent_runner.operations.settings import DEFAULTS
from agent_runner.orgs.db import session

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


def pull(at: datetime, author: int = 101) -> dict[str, Any]:
    """An open pull request as GitHub lists it, opened at `at` by account `author`."""
    stamp = at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"number": 7, "html_url": "https://github.com/o/r/pull/7", "id": 70, "draft": True,
            "user": {"id": author, "login": "octo-user"}, "created_at": stamp}  # fmt: skip


def ctx(env: Env, params: dict[str, Any], created: datetime, session_id: str | None = None, attempt: int = 1) -> Any:
    """`context_for` with the operation's `created_at` and `session_id`."""
    found = context_for(env, params, attempt=attempt)
    operation = SimpleNamespace(**vars(found.operation), created_at=created, session_id=session_id)
    return replace(found, operation=operation)  # type: ignore[arg-type]


PR_PARAMS = {"repo": "o/r", "head": "h", "base": "main", "title": "T", "draft": True}


def test_a_pull_request_the_session_opened_before_its_answer_was_lost_is_no_adoption(store_dsn: str) -> None:
    """D-12, CI-02: a retry (or a later operation of the same session after a restart) that finds the pull request an
    earlier `POST` of the session opened answers it without `existing`, so its link is sealed as created; a pull
    request of another account, or one opened outside the span of every operation of the session that may have sent
    the `POST` without its answer, stays `existing`."""
    opened: list[dict[str, Any]] = []
    posts: list[httpx.Response] = []

    def handle(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return posts.pop(0)
        return httpx.Response(200, json=list(opened))

    async def main() -> None:
        async with kit_env(store_dsn, github_url="https://api.mock") as env:
            env.context.github_options = GitHubOptions(transport=rest_only(handle))
            env.hub.records[(ALICE, "github")] = make_record(github_body())
            await env.add_ck()
            params = PR_PARAMS
            run = EXECUTORS["github.create_pull_request"]
            start = datetime.now(UTC)
            # attempt 1: GitHub opens the pull request, but its answer is lost (502)
            posts.append(httpx.Response(502, json={"message": "Bad Gateway"}))
            with pytest.raises(OperationFailed) as lost:
                await run(ctx(env, params, start))
            assert lost.value.retryable
            opened.append(pull(start + timedelta(seconds=1)))
            # attempt 2 of the same operation finds it: the session's own creation
            assert "existing" not in await run(ctx(env, params, start, attempt=2))
            # before this operation sent a POST (attempt 1) and without an earlier operation, it is an adoption
            assert (await run(ctx(env, params, start)))["existing"] is True
            # another account's pull request, or one opened before the operation, is an adoption
            opened[0] = pull(start + timedelta(seconds=1), author=102)
            assert (await run(ctx(env, params, start, attempt=2)))["existing"] is True
            opened[0] = pull(start - timedelta(seconds=creations.OWN_SKEW_S + 5))
            assert (await run(ctx(env, params, start, attempt=2)))["existing"] is True
            for stamp in ("not a time", "2026-12-06T00:00:00", None):  # no time GitHub vouches for: an adoption
                opened[0] = {**pull(start + timedelta(seconds=1)), "created_at": stamp}
                assert (await run(ctx(env, params, start, attempt=2)))["existing"] is True
            # after a restart the first operation failed as `timeout` (it ran from `start` for a minute); the session's
            # next operation finds the pull request opened within that span
            session_id, first = uuid7(), uuid7()
            async with session(env.context.pool) as conn:
                await records.insert(conn, operation_id=first, session_id=session_id, task_id=uuid7(),
                                     wg_id=uuid7(), org_id=uuid7(), vm_id="vm-00000001", pending_id=uuid7(),
                                     op_type="github.create_pull_request", params=params, requested_at=AT,
                                     idempotency_key=None, local_error=None, actor_id=ALICE)  # fmt: skip
                await conn.execute(
                    "UPDATE runner.operation SET state = 'failed', error_code = 'timeout', created_at = %s,"
                    " updated_at = %s WHERE id = %s",
                    (start, start + timedelta(minutes=1), first),
                )
            later = start + timedelta(hours=3)
            opened[0] = pull(start + timedelta(seconds=1))
            assert "existing" not in await run(ctx(env, params, later, session_id))
            assert (await run(ctx(env, params, later, uuid7())))["existing"] is True  # another session
            # a pull request of the same account opened hours after that operation ended is no creation of the session
            opened[0] = pull(start + timedelta(hours=2))
            assert (await run(ctx(env, params, later, session_id)))["existing"] is True
            # an earlier operation that got its number answered is no lost answer
            opened[0] = pull(start + timedelta(seconds=1))
            async with session(env.context.pool) as conn:
                await conn.execute(
                    "UPDATE runner.operation SET state = 'succeeded', result = %s WHERE id = %s",
                    (Jsonb({"number": 7}), first),
                )
            assert (await run(ctx(env, params, later, session_id)))["existing"] is True

    asyncio.run(main())


async def kept(
    env: Env, session_id: str, state: str, result: dict[str, Any] | None, start: datetime, **changes: Any
) -> str:
    """The stored operation of `session_id` for `PR_PARAMS`: from `start` for a minute, unless `changes` say else."""
    ident = uuid7()
    async with session(env.context.pool) as conn:
        await records.insert(
            conn,
            operation_id=ident,
            session_id=session_id,
            task_id=uuid7(),
            wg_id=uuid7(),
            org_id=uuid7(),
            vm_id="vm-00000001",
            pending_id=uuid7(),
            op_type="github.create_pull_request",
            params={**PR_PARAMS, **changes.get("params", {})},
            requested_at=AT,
            idempotency_key=None,
            local_error=None,
            actor_id=ALICE,
        )
        await conn.execute(
            "UPDATE runner.operation SET state = %s, result = %s, created_at = %s, updated_at = %s WHERE id = %s",
            (
                state,
                None if result is None else Jsonb(result),
                changes.get("created", start),
                changes.get("updated", start + timedelta(minutes=1)),
                ident,
            ),
        )
    return ident


async def creators(env: Env) -> list[str]:
    """The sessions whose stored operation counts as the creation (without `existing`), after `creations.settle`."""
    async with session(env.context.pool) as conn:
        await creations.settle(conn, "O/R")
        cursor = await conn.execute(
            "SELECT session_id::text FROM runner.operation WHERE state = 'succeeded'"
            " AND (result->'existing') IS DISTINCT FROM 'true'::jsonb"
        )
        return [str(row[0]) for row in await cursor.fetchall()]


@pytest.mark.parametrize("found", ["open", "422"])
def test_a_creation_found_again_while_another_session_runs_keeps_its_creator(store_dsn: str, found: str) -> None:
    """Review 2 of #4875, merge blocker: session A opens the pull request and loses the answer; while A's second
    attempt finds it, session B runs for the same head. B then finds it open with its first list (`open`), or gets the
    `422` of its first attempt (`422`). Red before: both ended as `existing`, so CI had no creator. Now A's find is
    undecided while B runs and A's creation once B's result excludes B."""
    opened: list[dict[str, Any]] = []
    empty: list[bool] = []

    def handle(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(422, json={"message": "A pull request already exists for o:h."})
        return httpx.Response(200, json=[] if empty and empty.pop() else list(opened))

    async def main() -> None:
        async with kit_env(store_dsn, github_url="https://api.mock") as env:
            env.context.github_options = GitHubOptions(transport=rest_only(handle))
            env.hub.records[(ALICE, "github")] = make_record(github_body())
            await env.add_ck()
            run = EXECUTORS["github.create_pull_request"]
            start, first, second = datetime.now(UTC), uuid7(), uuid7()
            opened.append(pull(start + timedelta(seconds=1)))
            running = await kept(env, second, "executing", None, start)
            undecided = await run(ctx(env, PR_PARAMS, start, first, attempt=2))
            assert undecided["existing"] is True
            await kept(env, first, "succeeded", undecided, start)
            assert await creators(env) == []  # B may have opened it: nobody counts yet
            empty.extend([True] if found == "422" else [])
            adopted = await run(ctx(env, PR_PARAMS, start, second))
            assert (adopted["existing"], "undecided_at" in adopted) == (True, False)
            async with session(env.context.pool) as conn:
                await conn.execute(
                    "UPDATE runner.operation SET state = 'succeeded', result = %s WHERE id = %s",
                    (Jsonb(adopted), running),
                )
            assert await creators(env) == [first]
            assert undecided["undecided_at"] == opened[0]["created_at"]
            assert "undecided_at" not in records.stripped(undecided)  # no answer, event or sealed result names it
            # a later retry of B finds A's settled creation: A stays the one creator
            again = await run(ctx(env, PR_PARAMS, start, second, attempt=2))
            assert again["existing"] is True

    asyncio.run(main())


def test_an_undecided_find_is_no_proof_that_its_session_opened_nothing(store_dsn: str) -> None:
    """Review 2 of #4875 (security, medium): A opened the pull request, lost the answer and yielded to the running B.
    B, whose own answer was lost as well, then tried again. Red before: A's `existing` counted as proof that A opened
    nothing, so B claimed A's creation. Now both stay undecided, whoever asks first, and nobody is the creator."""
    opened: list[dict[str, Any]] = []

    def handle(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=list(opened))

    async def main() -> None:
        async with kit_env(store_dsn, github_url="https://api.mock") as env:
            env.context.github_options = GitHubOptions(transport=rest_only(handle))
            env.hub.records[(ALICE, "github")] = make_record(github_body())
            await env.add_ck()
            run = EXECUTORS["github.create_pull_request"]
            start, first, second = datetime.now(UTC), uuid7(), uuid7()
            opened.append(pull(start + timedelta(seconds=1)))
            running = await kept(env, second, "executing", None, start)
            await kept(env, first, "succeeded", await run(ctx(env, PR_PARAMS, start, first, attempt=2)), start)
            claimed = await run(ctx(env, PR_PARAMS, start, second, attempt=2))
            assert claimed.get("existing") is True
            assert claimed["undecided_at"] == opened[0]["created_at"]
            async with session(env.context.pool) as conn:
                await conn.execute(
                    "UPDATE runner.operation SET state = 'succeeded', result = %s WHERE id = %s",
                    (Jsonb(claimed), running),
                )
            assert await creators(env) == []

    asyncio.run(main())


def test_a_pull_request_another_session_of_the_account_may_have_opened_is_an_adoption(store_dsn: str) -> None:
    """Follow-up of #4598: the same GitHub account does not tell two sessions apart, so a pull request found after a
    lost answer is the session's own creation only while no operation of another session for the same repository, head
    and base may have opened it - one that runs, or that ran and whose span holds GitHub's `created_at` - unless that
    operation's result excludes it (it found one open already, or names another number or another ID; a missing ID
    excludes nothing). One that never ran, such as a duplicate the hub answered, sent no `POST` and does not count."""
    opened: list[dict[str, Any]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(502, json={"message": "Bad Gateway"})
        return httpx.Response(200, json=list(opened))

    async def main() -> None:
        async with kit_env(store_dsn, github_url="https://api.mock") as env:
            env.context.github_options = GitHubOptions(transport=rest_only(handle))
            env.hub.records[(ALICE, "github")] = make_record(github_body())
            await env.add_ck()
            run = EXECUTORS["github.create_pull_request"]
            start, mine, other = datetime.now(UTC), uuid7(), uuid7()
            opened.append(pull(start + timedelta(seconds=1)))
            assert "existing" not in await run(ctx(env, PR_PARAMS, start, mine, attempt=2))  # nobody else asked

            async def others(state: str, result: dict[str, Any] | None, **changes: Any) -> None:
                """The one operation of the other session: from `start` for a minute, unless `changes` say else."""
                async with session(env.context.pool) as conn:
                    await conn.execute("DELETE FROM runner.operation WHERE session_id = %s", (other,))
                await kept(env, other, state, result, start, **changes)

            async def adopted() -> bool:
                found = await run(ctx(env, PR_PARAMS, start, mine, attempt=2))
                return found.get("existing") is True

            # the other session's POST may have opened it: it lost its answer too, or it still runs
            await others("failed", None)
            assert await adopted()
            await others("executing", None, updated=start - timedelta(minutes=5))
            assert await adopted()
            # the other session recorded the creation, with the same ID or without one
            await others("succeeded", {"number": 7, "id": 70})
            assert await adopted()
            await others("succeeded", {"number": 7})
            assert await adopted()
            # the other session's own find is undecided: it proves nothing
            at = opened[0]["created_at"]
            await others("succeeded", {"number": 7, "id": 70, "existing": True, "undecided_at": at})
            assert await adopted()
            # results that exclude it: found open already, another number, another ID
            excluding: list[dict[str, Any]] = [
                {"number": 7, "id": 70, "existing": True},
                {"number": 8, "id": 80},
                {"number": 7, "id": 71},
            ]
            for result in excluding:
                await others("succeeded", result)
                assert not await adopted(), result
            # the other session's executor never ran, so it sent no POST
            for state in ("received", "accepted", "expired", "duplicate", "denied", "rejected"):
                await others(state, None)
                assert not await adopted(), state
            # another head, or a span that does not hold GitHub's time
            await others("failed", None, params={"head": "other"})
            assert not await adopted()
            await others("failed", None, created=start - timedelta(hours=3), updated=start - timedelta(hours=2))
            assert not await adopted()

    asyncio.run(main())


def test_a_pull_request_found_after_a_422_is_judged_by_the_operation_s_own_span(store_dsn: str) -> None:
    """The `422` of a pull request that exists answers the attempt's own `POST`, which created nothing: on the first
    attempt a pull request of the same account opened within the operation's span is somebody else's (a race of
    another session of that account), an adoption; on a later attempt a lost answer of an earlier one may have opened
    it, so it is the operation's creation; one opened before the operation is an adoption either way."""
    opened: list[dict[str, Any]] = []
    lists = [0]
    now = datetime.now(UTC)

    def handle(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(422, json={"message": "A pull request already exists for o:h."})
        lists[0] += 1  # the first list of each operation is empty: the pull request appears with the POST
        return httpx.Response(200, json=[] if lists[0] % 2 else list(opened))

    async def main() -> None:
        async with kit_env(store_dsn, github_url="https://api.mock") as env:
            env.context.github_options = GitHubOptions(transport=rest_only(handle))
            env.hub.records[(ALICE, "github")] = make_record(github_body())
            await env.add_ck()
            run = EXECUTORS["github.create_pull_request"]
            opened.append(pull(now))
            assert (await run(ctx(env, PR_PARAMS, now - timedelta(seconds=2))))["existing"] is True
            assert "existing" not in await run(ctx(env, PR_PARAMS, now - timedelta(seconds=2), attempt=2))
            opened[0] = pull(now - timedelta(hours=1))
            assert (await run(ctx(env, PR_PARAMS, now - timedelta(seconds=2), attempt=2)))["existing"] is True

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
