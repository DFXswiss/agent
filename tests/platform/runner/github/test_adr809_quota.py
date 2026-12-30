"""U-RUN-github ADR-809: follow-ups 3 to 5 of ADR-798 - GitHub's request limit never holds up work.

Each test here is red on the state before ADR-809:

1. the kept answers of a GitHub App's installation tokens were keyed by the token, and GitHub renews an installation
   token every hour (the daemon mints a new one after a `401` too), so every new token started with an empty cache;
2. `github.rebase` (and the branch keeper's merge commit, which left the runner with ADR-1316 P9a) posted every merged
   text as a blob of its own;
3. the background rounds (the branch keeper's then, the conflict watch's now) read every pull request and the tips of
   its branches with REST, one pull request at a time, on the `core` quota.

The load figure of ADR-809 (`test_ten_tasks_waiting_for_ci_through_the_app_cost_less_with_adr_809`) runs the load of
ADR-798 - ten tasks waiting for CI for 20 minutes - through the organization's App, with the watch's rounds, and prints
the counted requests before and after.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import json
from collections.abc import Callable, Coroutine, Iterator, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_doubles.github.repos import CheckRun, CommitStatus, Repo
from agent_runner.github import (
    app,
    commit,
    events,
    gitobj,
    merge,
    merge_base,
    ops,
    pull_text,
    pullbatch,
    pulls,
    quota,
    text_rules,
    watch,
)
from agent_runner.github.client import GitHubClient, GitHubError, GitHubSettings, RateGate
from agent_runner.operations.extensions import CheckFailed

from .conftest import PUBLIC, REPO, TOKEN, GitHub, seed
from .run10_kit import R10, run10
from .test_app import APP_ID, BOT_ID, CLIENT, PEM, PUBLIC_PEM, SLUG
from .test_client import Sleeps
from .test_merge_base import world as merge_world
from .test_watch import Hub, assign, checked_out, with_hub
from .watch_kit import SIGNED, guest

A, B = "a" * 40, "b" * 40
SECOND_TOKEN = "double-user-second-token"  # not a secret: the double only compares it


def run(body: Callable[[], Coroutine[Any, Any, Any]]) -> Any:
    return asyncio.run(body())


def app_world(*, tasks: int = 0) -> dict[str, Any]:
    """The world of `conftest.seed` with the App `octo-agent` (77) installed on `octo-org` for `hello` (41), and
    `tasks` more branches `task-<n>` of `main`, each with its open pull request (#2 onwards)."""
    data = seed()
    data["users"][0]["tokens"].append(SECOND_TOKEN)
    spec = {"id": APP_ID, "slug": SLUG, "client_id": CLIENT, "owner": "octo-org", "bot_id": BOT_ID}
    data["apps"] = [{**spec, "public_key": PUBLIC_PEM}]
    reads = {"checks": "read", "statuses": "read"}  # `github.get_checks` of the load figure
    installation = {"id": 41, "account": "octo-org", "app_id": APP_ID, "repositories": [REPO], "permissions": reads}
    data["installations"].append(installation)
    hello = data["repositories"][0]
    for n in range(tasks):
        hello["branches"].append({"name": f"task-{n}", "from": "main", "commits": [{"files": {f"t{n}.md": f"{n}\n"}}]})
        hello["pulls"].append({"title": f"Task {n}", "head": f"task-{n}", "base": "main", "user": "octo-user"})
    return data


def the_app() -> app.App:
    found = app.app_of(
        {
            "source": "app",
            "login": f"{SLUG}[bot]",
            "user_id": BOT_ID,
            "scopes": [],
            "created_at": "2026-12-05T10:00:00.000Z",
            "app": {
                "app_id": APP_ID,
                "client_id": CLIENT,
                "slug": SLUG,
                "private_key": PEM.decode(),
                "installations": [],
            },
        }
    )
    assert found is not None
    return found


def context_of(github: GitHub) -> SimpleNamespace:
    """A daemon context with the GitHub settings of the double (`client.settings_for` takes them as they are)."""
    settings = GitHubSettings(
        api_url=github.url, web_url=PUBLIC, client_id=None, wall=github.clock, sleep=Sleeps(github)
    )
    return SimpleNamespace(github_settings=settings)


def outcomes(settings: GitHubSettings, endpoint: str) -> dict[str, int]:
    return {key[2]: value for key, value in settings.meter.calls.items() if key[1] == endpoint}


# -- 1. kept answers of an App by installation, repository and permission set ----------------------------------------


def test_the_installation_key_names_the_app_the_installation_the_repository_and_the_permissions() -> None:
    key = quota.installation_key(77, 41, "Hello", {"contents": "read", "metadata": "read"})
    assert key.startswith("installation:")
    assert key == quota.installation_key(77, 41, "hello", {"metadata": "read", "contents": "read"})
    others = [
        quota.installation_key(78, 41, "hello", {"contents": "read", "metadata": "read"}),
        quota.installation_key(77, 42, "hello", {"contents": "read", "metadata": "read"}),
        quota.installation_key(77, 41, "second", {"contents": "read", "metadata": "read"}),
        quota.installation_key(77, 41, None, {"contents": "read", "metadata": "read"}),
        quota.installation_key(77, 41, "hello", {"contents": "write", "metadata": "read"}),
    ]
    assert key not in others
    assert len(set(others)) == len(others)
    assert quota.token_key("ghs_x") != key  # a token's digest never meets an installation's key


def test_a_client_keeps_its_answers_under_the_key_it_is_given(github: GitHub) -> None:
    settings = context_of(github).github_settings
    assert settings.client(TOKEN, "a", cache_key="installation:k").cache_key == "installation:k"
    assert settings.client(TOKEN, "a").cache_key == quota.token_key(TOKEN)
    assert settings.client(None, "a", cache_key="installation:k").cache_key == ""  # no token: nothing is kept


def test_every_token_of_one_installation_key_finds_the_answers_of_the_one_before(start_github: Any) -> None:
    """GitHub renews an installation token every hour and the daemon mints a new one after a `401`: the new token
    finds what the token before kept - an object named by its SHA is answered without a request, the repository while
    its answer is fresh. GitHub's `ETag` follows the token, so a conditional read of the new token is counted (`200`);
    another operation type of the same repository reads with the same read token and finds the same answers (the read
    token of `app.AppTokens.reader`)."""
    github = start_github(world=app_world())
    context = context_of(github)
    settings = context.github_settings
    found = the_app()
    scope = app.Scope("github.merge_base", REPO)  # `contents: write`, `pull_requests: read`
    head = hello(github).refs["refs/heads/main"]
    paths = (f"/repos/{REPO}/git/commits/{head}", f"/repos/{REPO}", f"/repos/{REPO}/pulls/1/files")

    async def read(scope: app.Scope) -> tuple[str, str]:
        async with ops.app_client(context, found, scope) as client:
            for path in paths:
                await client.request("GET", path)
            return client.cache_key, client._read_token or ""  # which token read it

    def seen() -> dict[str, dict[str, int]]:
        return {
            "commit": outcomes(settings, "GET /repos/{r}/git/commits/*"),
            "repository": outcomes(settings, "GET /repos/{r}"),
            "files": outcomes(settings, "GET /repos/{r}/pulls/*/files"),
        }

    async def main() -> None:
        first_key, first_token = await read(scope)
        app.tokens_for(settings).drop(first_token)  # a `401` dropped it
        second_key, second_token = await read(scope)
        assert (first_key, first_token != second_token) == (second_key, True)
        assert seen() == {
            "commit": {"counted": 1, "cached": 1},
            "repository": {"counted": 1, "fresh": 1},
            "files": {"counted": 2},
        }
        github.clock.now += 3600 - app.TOKEN_MARGIN_S  # renewed five minutes before it expires
        third_key, third_token = await read(scope)
        assert (third_key, third_token not in (first_token, second_token)) == (first_key, True)
        assert seen()["commit"] == {"counted": 1, "cached": 2}
        other_key, other_token = await read(app.Scope("github.get_checks", REPO))
        assert (other_key, other_token) == (third_key, third_token)  # another type reads with the same read token
        assert seen()["commit"] == {"counted": 1, "cached": 3}

    run(main)


# -- 2. inline texts for rebase ---------------------------------------------------------------------------------------


def tree_of(files: dict[str, str]) -> tuple[list[dict[str, Any]], dict[str, bytes]]:
    entries = [
        {"path": path, "mode": "100644", "type": "blob", "sha": gitobj.blob_sha(text.encode())}
        for path, text in files.items()
    ]
    return entries, {entry["sha"]: files[entry["path"]].encode() for entry in entries}


def test_upload_tree_writes_texts_inline_and_everything_else_as_one_blob_each() -> None:
    sent: list[tuple[str, Any]] = []
    binary = b"\x00\x01binary"

    async def handle(request: httpx.Request) -> httpx.Response:
        found = json.loads(request.content)
        sent.append((request.url.path, found))
        if request.url.path.endswith("/git/blobs"):
            return httpx.Response(201, json={"sha": gitobj.blob_sha(base64.b64decode(found["content"]))})
        return httpx.Response(201, json={"sha": "t" * 40 if any("content" in e for e in found["tree"]) else B})

    entries, texts = tree_of({"a.md": "a\n", "b.md": "b\n"})
    blob_sha = gitobj.blob_sha(binary)
    entries.append({"path": "c.bin", "mode": "100644", "type": "blob", "sha": blob_sha})
    entries.append({"path": "d.bin", "mode": "100644", "type": "blob", "sha": blob_sha})  # the same content twice
    texts[blob_sha] = binary

    async def read(sha: str) -> bytes:
        return texts[sha]

    async def main() -> None:
        async with GitHubClient(
            api_url="https://api.mock",
            web_url=PUBLIC,
            token=TOKEN,
            wall=lambda: 0.0,
            sleep=asyncio.sleep,
            gate=RateGate(),
            transport=httpx.MockTransport(handle),
        ) as client:
            assert await commit.upload_tree(client, REPO, A, entries, new=set(texts), read=read, tree_sha="t" * 40)
            assert [path for path, _ in sent] == [f"/repos/{REPO}/git/blobs", f"/repos/{REPO}/git/trees"]
            inline = [entry for entry in sent[-1][1]["tree"] if "content" in entry]
            assert [entry["path"] for entry in inline] == ["a.md", "b.md"]
            sent.clear()
            # GitHub builds another tree from the inline texts: they go as blobs, the tree again from the SHAs
            assert await commit.upload_tree(client, REPO, A, entries, new=set(texts), read=read, tree_sha=B)
            assert [path.rsplit("/", 2)[-1] for path, _ in sent] == ["blobs", "trees", "blobs", "blobs", "trees"]

    run(main)


# -- 3. GraphQL batch reads of the background rounds -----------------------------------------------------------------


def node(**changes: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "number": 2,
        "state": "OPEN",
        "merged": False,
        "mergeable": "MERGEABLE",
        "headRefName": "task",
        "headRefOid": A,
        "headRepository": {"nameWithOwner": REPO},
        "headRef": {"target": {"oid": A}},
        "baseRefName": "main",
        "baseRefOid": B,
        "baseRef": {"target": {"oid": B}},
    }
    found.update(changes)
    return found


def test_a_pull_request_of_the_query_in_the_form_of_rest() -> None:
    found = pullbatch.rest(REPO, node())
    assert found is not None
    pull, settled, refs = found
    assert pull == {
        "number": 2,
        "state": "open",
        "merged": False,
        "mergeable": True,
        "head": {"ref": "task", "sha": A, "repo": {"full_name": REPO}},
        "base": {"ref": "main", "sha": B},
    }
    assert (settled, refs) == (True, {"main": B, "task": A})
    conflict = pullbatch.rest(REPO, node(mergeable="CONFLICTING", state="CLOSED"))
    assert conflict is not None
    assert (conflict[0]["mergeable"], conflict[0]["mergeable_state"], conflict[0]["state"]) == (
        False,
        "dirty",
        "closed",
    )
    merged = pullbatch.rest(REPO, node(state="MERGED", mergeable="UNKNOWN", baseRef=None, headRef=None))
    assert merged is not None
    assert (merged[0]["state"], merged[0]["merged"], merged[0]["mergeable"], merged[1], merged[2]) == (
        "closed",
        True,
        None,
        False,
        {},
    )
    forked = pullbatch.rest(REPO, node(headRepository={"nameWithOwner": "someone/hello"}))
    assert forked is not None
    assert forked[2] == {"main": B}  # a fork's branch of the same name is another branch
    gone = pullbatch.rest(REPO, node(headRepository=None))
    assert gone is not None
    assert gone[0]["head"]["repo"] is None
    assert gone[2] == {"main": B}
    # GitHub's ID of the repository of the head where the answer names one (REST's `head.repo.id`)
    named = pullbatch.rest(REPO, node(headRepository={"nameWithOwner": REPO, "databaseId": 2001}))
    assert named is not None
    assert named[0]["head"]["repo"] == {"full_name": REPO, "id": 2001}
    assert pulls.head_repo(named[0]) == {"head_repo_id": 2001}
    for unnamed in (None, "2001", True, 0):
        found = pullbatch.rest(REPO, node(headRepository={"nameWithOwner": REPO, "databaseId": unnamed}))
        assert found is not None
        assert (found[0]["head"]["repo"], pulls.head_repo(found[0])) == ({"full_name": REPO}, {})


@pytest.mark.parametrize(
    "changes",
    [
        {"state": "DRAFT"},
        {"mergeable": True},
        {"number": "2"},
        {"number": True},
        {"headRefName": "a..b"},
        {"baseRefName": None},
        {"headRefOid": "nope"},
        {"baseRefOid": None},
        {"headRepository": {"nameWithOwner": "no slash"}},
        {"headRepository": "octo-org/hello"},
    ],
)
def test_a_node_outside_the_form_is_not_taken(changes: dict[str, Any]) -> None:
    assert pullbatch.rest(REPO, node(**changes)) is None
    assert pullbatch.rest(REPO, None) is None


def test_the_query_names_each_pull_request_by_its_own_variable() -> None:
    text = pullbatch.query(2)
    assert text.startswith("query BackgroundPulls($owner: String!, $name: String!, $n0: Int!, $n1: Int!)")
    assert f"p0: pullRequest(number: $n0) {{ {pullbatch.FIELDS} }}" in text
    assert f"p1: pullRequest(number: $n1) {{ {pullbatch.FIELDS} }}" in text


def batch_of(*numbers: int, repo: str = REPO) -> pullbatch.Batch:
    found = pullbatch.Batch()
    for number in numbers:
        found.want(repo, number)
    found.want("not a repository", 1)  # a name GitHub would never answer is not asked
    return found


async def round_reads(client: GitHubClient, numbers: range) -> list[tuple[str, str, str]]:
    """What a background round reads of each pull request: the pull request, the tips of its base and head."""
    found = []
    for number in numbers:
        pull = await pulls.read_pull(client, REPO, number, settled=False)
        base = await merge_base._tip(client, REPO, pull["base"]["ref"])
        head = await merge_base._tip(client, REPO, pull["head"]["ref"])
        found.append((pull["head"]["sha"], base, head))
    return found


def settings_of(github: GitHub) -> GitHubSettings:
    return GitHubSettings(api_url=github.url, web_url=PUBLIC, client_id=None, wall=github.clock, sleep=asyncio.sleep)


def test_a_round_reads_many_pull_requests_with_one_query(start_github: Any) -> None:
    github = start_github(world=app_world(tasks=10))
    settings = settings_of(github)
    numbers = range(2, 12)

    async def main() -> None:
        async with settings.client(TOKEN, "account:101") as client:
            rest = await round_reads(client, numbers)
        github.double.journal.clear()
        with pullbatch.running(batch_of(*numbers)) as batch:
            async with settings.client(TOKEN, "account:101") as client:
                batched = await round_reads(client, numbers)
                second = await pulls.read_pull(client, REPO, 2)  # mergeable is settled: GitHub computed it
        assert batched == rest
        assert second["mergeable"] is True
        assert github.paths() == ["POST /graphql"]
        assert batch.queries == 1
        assert outcomes(settings, "POST /graphql") == {"counted": 1, "batched": 31}

    run(main)


def test_more_pull_requests_than_one_query_takes_go_in_several(start_github: Any, monkeypatch: Any) -> None:
    github = start_github(world=app_world(tasks=3))
    monkeypatch.setattr(pullbatch, "MAX_PULLS", 2)
    settings = settings_of(github)

    async def main() -> None:
        with pullbatch.running(batch_of(2, 3, 4)) as batch:
            async with settings.client(TOKEN, "account:101") as client:
                await round_reads(client, range(2, 5))
        assert batch.queries == 2
        assert github.paths() == ["POST /graphql", "POST /graphql"]

    run(main)


def test_graphql_counts_against_its_own_budget(start_github: Any) -> None:
    github = start_github(world=app_world(tasks=1))
    settings = settings_of(github)

    async def main() -> None:
        with pullbatch.running(batch_of(2)):
            async with settings.client(TOKEN, "account:101") as client:
                await pulls.read_pull(client, REPO, 2, settled=False)
                core = await client.request("GET", "/user")
        budgets = settings.gate("account:101").budgets
        assert budgets["graphql"].remaining == 4999
        assert core.headers["x-ratelimit-used"] == "1"  # the query is not counted against `core`

    run(main)


def test_answers_of_a_round_reach_only_clients_of_the_same_key(start_github: Any) -> None:
    github = start_github(world=app_world(tasks=1))
    settings = settings_of(github)

    async def main() -> None:
        with pullbatch.running(batch_of(2)):
            async with settings.client(TOKEN, "account:101") as client:
                await pulls.read_pull(client, REPO, 2, settled=False)
            async with settings.client(SECOND_TOKEN, "account:101") as other:  # the same account, another token
                await pulls.read_pull(other, REPO, 2, settled=False)
            async with settings.client(None) as nobody:
                assert await pullbatch.pull(nobody, REPO, 2) is None  # no token: nothing to give
        assert github.paths() == ["POST /graphql", "POST /graphql"]

    run(main)


def test_without_a_round_every_read_is_rest(start_github: Any) -> None:
    github = start_github(world=app_world(tasks=1))
    settings = settings_of(github)

    async def main() -> None:
        async with settings.client(TOKEN, "account:101") as client:
            await round_reads(client, range(2, 3))
            with pullbatch.running(batch_of(2)), pytest.raises(GitHubError):
                # a repository the round does not hold: REST, which names the refusal
                await pulls.read_pull(client, "octo-org/second", 1)
        assert "POST /graphql" not in github.paths()

    run(main)


def test_a_write_to_the_repository_ends_the_answers_of_the_round(start_github: Any) -> None:
    github = start_github(world=app_world(tasks=1))
    settings = settings_of(github)

    async def main() -> None:
        with pullbatch.running(batch_of(2)):
            async with settings.client(TOKEN, "account:101") as client:
                tip = await merge_base._tip(client, REPO, "main")
                ref = {"ref": "refs/heads/moved", "sha": tip}
                await client.request("POST", f"/repos/{REPO}/git/refs", body=ref)
                github.double.journal.clear()
                assert await merge_base._tip(client, REPO, "main") == tip
        assert github.paths() == [f"GET /repos/{REPO}/git/ref/heads/main"]

    run(main)


@pytest.mark.parametrize(
    "fault",
    [
        {"route": "POST /graphql", "kind": "error", "status": 502, "times": 1},
        {"route": "POST /graphql", "kind": "primary_rate_limit", "reset_in": 600, "times": 1},
    ],
)
def test_a_query_that_fails_leaves_every_read_to_rest(start_github: Any, fault: dict[str, Any]) -> None:
    github = start_github(world=app_world(tasks=1))
    github.faults(fault)
    settings = settings_of(github)

    async def main() -> None:
        with pullbatch.running(batch_of(2)) as batch:
            async with settings.client(TOKEN, "account:101") as client:
                pull = await pulls.read_pull(client, REPO, 2, settled=False)
                assert pull["number"] == 2
                await pulls.read_pull(client, REPO, 2, settled=False)  # the query is not asked again in the round
        assert batch.queries == 1
        assert github.paths().count("POST /graphql") == 1
        assert f"GET /repos/{REPO}/pulls/2" in github.paths()

    run(main)


def test_what_the_query_could_not_answer_is_read_with_rest(start_github: Any) -> None:
    github = start_github(world=app_world(tasks=1))
    settings = settings_of(github)

    async def main() -> None:
        with pullbatch.running(batch_of(2, 99)):
            async with settings.client(TOKEN, "account:101") as client:
                with pytest.raises(GitHubError) as missing:
                    await pulls.read_pull(client, REPO, 99)  # GitHub answered `null` for it: REST names the 404
                assert missing.value.kind == "not_found"
                with pytest.raises(CheckFailed):  # not a branch of a wanted pull request: REST
                    await merge_base._tip(client, REPO, "nowhere")
                assert (await pulls.read_pull(client, REPO, 2))["mergeable"] is True
        # `mergeable` was not computed before the query: a caller that reads it gets it from the query asked again
        assert github.paths() == [
            "POST /graphql",
            f"GET /repos/{REPO}/pulls/99",
            f"GET /repos/{REPO}/git/ref/heads/nowhere",
            "POST /graphql",
        ]

    run(main)


def test_a_repository_the_token_does_not_reach_is_read_with_rest(start_github: Any) -> None:
    github = start_github(world=app_world())
    settings = settings_of(github)

    async def main() -> None:
        with pullbatch.running(batch_of(1, repo="octo-org/hidden")):
            async with settings.client(TOKEN, "account:101") as client:
                with pytest.raises(GitHubError) as refused:
                    await pulls.read_pull(client, "octo-org/hidden", 1)
        assert refused.value.kind == "not_found"
        assert github.paths() == ["POST /graphql", "GET /repos/octo-org/hidden/pulls/1"]

    run(main)


def test_an_app_token_reads_the_query_with_its_scope(start_github: Any) -> None:
    """Every App client of the repository reads with its read token (`app.AppTokens.reader`): the watch's and an
    issue reader's client share one key, so the round's one query answers both."""
    github = start_github(world=app_world(tasks=1))
    context = context_of(github)
    found = the_app()

    async def main() -> None:
        with pullbatch.running(batch_of(2)):
            async with ops.app_client(context, found, app.Scope(ops.READ_CONTENTS, REPO)) as client:
                assert (await pulls.read_pull(client, REPO, 2, settled=False))["number"] == 2
            async with ops.app_client(context, found, app.Scope("github.list_issues", REPO)) as client:
                assert (await pulls.read_pull(client, REPO, 2, settled=False))["number"] == 2
        assert github.paths().count("POST /graphql") == 1
        assert f"GET /repos/{REPO}/pulls/2" not in github.paths()

    run(main)


def test_graphql_read_keeps_data_and_errors_and_refuses_other_answers() -> None:
    answers = [
        {"data": {"x": 1}, "errors": [{"type": "NOT_FOUND"}, "odd"]},
        {"data": None, "errors": [{"type": "FORBIDDEN"}]},
        {"data": None},
        {"data": [1]},
        [1],
    ]

    async def handle(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=answers.pop(0))

    async def main() -> None:
        async with GitHubClient(
            api_url="https://api.mock",
            web_url=PUBLIC,
            token=TOKEN,
            wall=lambda: 0.0,
            sleep=asyncio.sleep,
            gate=RateGate(),
            transport=httpx.MockTransport(handle),
        ) as client:
            assert await client.graphql_read("query Q { x }", {}) == ({"x": 1}, [{"type": "NOT_FOUND"}])
            assert await client.graphql_read("query Q { x }", {}) == (None, [{"type": "FORBIDDEN"}])
            for _ in range(3):
                with pytest.raises(GitHubError) as odd:
                    await client.graphql_read("query Q { x }", {})
                assert odd.value.kind == "invalid_response"

    run(main)


def test_a_query_is_a_read_of_its_type_of_work_and_marks_no_write() -> None:
    """A background query waits below the reserve of the `graphql` budget like any background read; it never marks
    the step as writing and never ends the fresh answers of a repository (ADR-798 section 3)."""
    sent: list[str] = []

    async def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request.url.path)
        return httpx.Response(200, json={"data": {}})

    async def main() -> None:
        gate = RateGate()
        gate.budgets["graphql"] = quota.Budget(limit=5000, remaining=1000, reset=600.0)
        note = quota.Note()
        tokens = quota.NOTE.set(note), quota.CALLER.set(("keeper", "s"))
        try:
            async with GitHubClient(
                api_url="https://api.mock",
                web_url=PUBLIC,
                token=TOKEN,
                wall=lambda: 0.0,
                sleep=asyncio.sleep,
                gate=gate,
                transport=httpx.MockTransport(handle),
            ) as client:
                with pytest.raises(GitHubError) as held:
                    await client.graphql_read("query Q { x }", {})
                assert held.value.kind == "rate_limited"
                gate.budgets["graphql"].remaining = 4000
                generation = client.cache.generation("/repos/octo-org/hello")
                assert await client.graphql_read("query Q { x }", {}) == ({}, [])
                assert client.cache.generation("/repos/octo-org/hello") == generation
        finally:
            quota.NOTE.reset(tokens[0])
            quota.CALLER.reset(tokens[1])
        assert sent == ["/graphql"]
        assert not note.wrote

    run(main)


def test_a_read_that_does_not_use_mergeable_reads_once(start_github: Any) -> None:
    """A read of a pull request that does not use `mergeable` (`settled` False) is one `GET`, also while GitHub
    computes `mergeable`; a read that uses it is read again until GitHub has computed it."""
    github = start_github(world=app_world(tasks=2))
    settings = context_of(github).github_settings

    async def main() -> None:
        async with settings.client(TOKEN, "account:101") as client:
            assert (await pulls.read_pull(client, REPO, 2, settled=False))["mergeable"] is None
            assert (await pulls.read_pull(client, REPO, 3))["mergeable"] is not None
        assert github.paths() == [
            f"GET /repos/{REPO}/pulls/2",
            f"GET /repos/{REPO}/pulls/3",
            f"GET /repos/{REPO}/pulls/3",
        ]

    run(main)


TEXTS: dict[str, str | None] = {
    "lf": "EN:\nThe change.\n\n<details>\nMore.\n</details>\n",
    "crlf": "EN:\r\nThe change.\r\n\r\n<details>\r\nMore.\r\n</details>\r\n",
    "null": None,
    "non_ascii": "EN:\nÄnderung für naïve Leser, ✓ 日本語\n",
    "trailing": "EN:\nThe change.   \n\t\n",
}
"""The texts of the parity of the text read: a text GitHub keeps empty is `null` over REST and `""` over GraphQL, which
`pullbatch.rest` gives as `null` (`test_the_author_kind_and_an_empty_text_of_a_node`)."""
_RULE = text_rules.repo_rule(
    (Path(__file__).resolve().parents[4] / "CONTRIBUTING.md").read_text("utf-8"), "CONTRIBUTING.md of o/r at develop"
)
assert _RULE is not None
RULE: text_rules.Rule = _RULE


def texts_world(texts: list[str | None]) -> dict[str, Any]:
    """`app_world` with one pull request per text (#2 onwards), each with that text."""
    data = app_world(tasks=len(texts))
    for spec, text in zip(data["repositories"][0]["pulls"][-len(texts) :], texts, strict=True):
        spec["body"] = text
    return data


def judged_of(pull: dict[str, Any]) -> list[text_rules.Broken]:
    """The judgement of the pull request's title and text under the repository's rule, from what the answer says."""
    many = pull_text.over_ceiling(pull.get("changed_files"))
    facts = pull_text.Facts(RULE, False, pull_text.release_of(pull, REPO), many)
    return pull_text.judged(pull, facts)


def test_the_text_the_query_gives_is_the_text_rest_gives(start_github: Any) -> None:
    """ADR-2032: what the watch's judgement of a title and text reads of a pull request (`watch._text_round`) is the
    same through REST and through the round's query (`pullbatch.pull` with `text`): the title, the text with its line
    endings, an empty one as null, non-ASCII and trailing white space, the author's kind, the changed files, the head,
    the base and its tip - so the text key and the judgement are the same, and the query answers it alone."""
    github = start_github(world=texts_world(list(TEXTS.values())))
    settings = settings_of(github)
    numbers = range(2, 2 + len(TEXTS))

    async def main() -> None:
        async with settings.client(TOKEN, "account:101") as client:
            rest = [await pulls.read_pull(client, REPO, n, settled=False) for n in numbers]  # GitHub computes them
            rest_tip = await merge_base._tip(client, REPO, "main")
        github.double.journal.clear()
        with pullbatch.running(batch_of(*numbers)):
            async with settings.client(TOKEN, "account:101") as client:
                batched = [await pulls.read_pull(client, REPO, n, settled=False, text=True) for n in numbers]
                batched_tip = await merge_base._tip(client, REPO, "main")
        assert github.paths() == ["POST /graphql"]
        assert batched_tip == rest_tip
        fields = ("title", "body", "changed_files")
        for name, by_rest, by_query in zip(TEXTS, rest, batched, strict=True):
            assert {key: by_query[key] for key in fields} == {key: by_rest[key] for key in fields}, name
            assert by_query["user"]["type"] == by_rest["user"]["type"], name
            assert by_query["head"]["sha"] == by_rest["head"]["sha"], name
            assert by_query["base"]["ref"] == by_rest["base"]["ref"], name
            assert watch._text_key(by_query, "rule") == watch._text_key(by_rest, "rule"), name
            assert watch._text_key(by_query, "") == watch._text_key(by_rest, "")
            assert judged_of(by_query) == judged_of(by_rest), name
        assert [pull["body"] for pull in batched] == list(TEXTS.values())  # every text as it is, CRLF kept

    run(main)


def test_a_text_read_of_an_unsettled_pull_request_names_no_count(start_github: Any) -> None:
    """GraphQL answers a new head's `changedFiles` as 0 while its merge state is `UNKNOWN` (ADR-1417 addendum): a
    reader of the text gets the entry with the count named as unknown (None) and no request, a read that is not for the
    text takes the query's answer as before, and the read that needs the count (`pulls.read_counted`) asks the query
    again and takes GitHub's real count from it, or from REST when the query fails or names none."""
    github = start_github(world=app_world(tasks=1))
    settings = settings_of(github)

    async def main() -> None:
        with pullbatch.running(batch_of(2)) as round_:
            async with settings.client(TOKEN, "account:101") as client:
                facts = await round_.facts(client, REPO)
                assert facts is not None
                facts.settled[2] = False  # as GitHub answers while it computes
                facts.pulls[2]["changed_files"] = 0
                github.double.journal.clear()
                for_text = await pulls.read_pull(client, REPO, 2, settled=False, text=True)
                other = await pulls.read_pull(client, REPO, 2, settled=False)
                assert github.paths() == []
                assert for_text["changed_files"] is None
                assert other["changed_files"] == 0
                counted = await pulls.read_counted(client, REPO, 2)
                assert counted["changed_files"] == 1  # task-0 changes t0.md
                assert github.paths() == ["POST /graphql"]
                facts.settled[2] = False  # still unknown after the round asked again: one REST read
                by_rest = await pulls.read_counted(client, REPO, 2)
                assert by_rest["changed_files"] == 1
                assert github.paths() == ["POST /graphql", f"GET /repos/{REPO}/pulls/2"]
            async with settings.client(SECOND_TOKEN, "account:101") as client:  # no entry for its key: REST
                round_.wanted.clear()
                assert (await pulls.read_counted(client, REPO, 2))["changed_files"] == 1

    run(main)


@pytest.mark.parametrize("kind", ["Mannequin", "Organization", None])
def test_a_text_read_takes_no_answer_of_another_author_kind(start_github: Any, kind: str | None) -> None:
    """`pullbatch.rest` names every author kind but `Bot` a `User`; REST names it as it is: a text read takes the
    query's answer only for a user or a bot (`pullbatch.AUTHORS`), so another kind, or no author, is read with REST as
    before and keys the text as before."""
    github = start_github(world=app_world(tasks=1))
    settings = settings_of(github)

    async def main() -> None:
        async with settings.client(TOKEN, "account:101") as client:
            before = await pulls.read_pull(client, REPO, 2, settled=False)
        with pullbatch.running(batch_of(2)) as round_:
            async with settings.client(TOKEN, "account:101") as client:
                facts = await round_.facts(client, REPO)
                assert facts is not None
                assert facts.settled[2]
                assert facts.kinds[2] == "User"
                facts.kinds[2] = kind
                github.double.journal.clear()
                read = await pulls.read_pull(client, REPO, 2, settled=False, text=True)
        assert github.paths() == [f"GET /repos/{REPO}/pulls/2"]
        assert watch._text_key(read, "") == watch._text_key(before, "")

    run(main)


GONE = object()
"""A part of the entry that the answer did not hold."""


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("changed_files", GONE),
        ("changed_files", "1"),
        ("changed_files", True),
        ("changed_files", -1),
        ("title", GONE),
        ("title", None),
        ("body", GONE),
        ("body", 5),
    ],
)
def test_a_text_read_takes_no_answer_without_the_whole_text(start_github: Any, name: str, value: object) -> None:
    """Review 2 of #2326: a settled entry of a user's pull request whose title, text or changed file count is missing or
    out of form is not taken for the text (`pullbatch.textual`): the pull request is read with REST, and REST's answer
    decides the text key and the judgement, as without the round."""
    github = start_github(world=texts_world([TEXTS["lf"]]))
    settings = settings_of(github)
    fields = ("title", "body", "changed_files")

    async def main() -> None:
        async with settings.client(TOKEN, "account:101") as client:
            before = await pulls.read_pull(client, REPO, 2, settled=False)  # GitHub computes it
        with pullbatch.running(batch_of(2)) as round_:
            async with settings.client(TOKEN, "account:101") as client:
                facts = await round_.facts(client, REPO)
                assert facts is not None
                assert facts.settled[2]
                assert pullbatch.textual(facts.pulls[2])
                if value is GONE:
                    del facts.pulls[2][name]
                else:
                    facts.pulls[2][name] = value
                github.double.journal.clear()
                read = await pulls.read_pull(client, REPO, 2, settled=False, text=True)
        assert github.paths() == [f"GET /repos/{REPO}/pulls/2"]
        assert {key: read[key] for key in fields} == {key: before[key] for key in fields}
        assert watch._text_key(read, "rule") == watch._text_key(before, "rule")
        assert judged_of(read) == judged_of(before)

    run(main)


def test_the_whole_text_of_an_entry_an_empty_text_included() -> None:
    whole = {"title": "T", "body": None, "changed_files": 0}
    assert pullbatch.textual(whole)  # an empty text is null, as `GET /pulls/{n}` gives it
    assert pullbatch.textual({**whole, "body": "text"})


def test_a_number_named_for_a_key_is_asked_only_by_the_query_of_that_key(
    start_github: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2326: a reader whose identity is picked names its pull request for its client's key alone
    (`pullbatch.want`): the query of each key asks for its own numbers and no other, the numbers named after that key's
    query was sent are asked together by one more query of that key (ADR-2032 S11), and a reader whose identity is ruled
    out names nothing, so no query asks for it."""
    github = start_github(world=app_world(tasks=4))
    settings = settings_of(github)
    asked: list[Mapping[str, object]] = []
    real = GitHubClient.graphql_try

    async def recorded(self: GitHubClient, text: str, variables: Mapping[str, object]) -> Any:
        asked.append(variables)
        return await real(self, text, variables)

    monkeypatch.setattr(GitHubClient, "graphql_try", recorded)

    async def main() -> None:
        async with (
            settings.client(TOKEN, "account:101") as first,
            settings.client(SECOND_TOKEN, "account:101") as other,
        ):
            pullbatch.want(first, REPO, 5)  # outside a round: nothing named
            with pullbatch.running(pullbatch.Batch()) as round_:
                pullbatch.want(first, REPO, 2)
                pullbatch.want(other, REPO, 3)
                round_.want_for("", REPO, 5)  # no key: nothing named
                round_.want_for(first.cache_key, "not a repository", 5)
                assert (await pulls.read_pull(first, REPO, 2, settled=False))["number"] == 2
                assert (await pulls.read_pull(other, REPO, 3, settled=False))["number"] == 3
                pullbatch.want(first, REPO, 4)  # after the query of its key: one more query, never REST
                pullbatch.want(first, REPO, 5)
                late = await asyncio.gather(*(pulls.read_pull(first, REPO, n, settled=False) for n in (4, 5)))
                assert [found["number"] for found in late] == [4, 5]
                assert (await pulls.read_pull(first, REPO, 3, settled=False))["number"] == 3  # another key's: REST
            assert round_.wanted == {}
            assert round_.keyed == {(first.cache_key, REPO): {2, 4, 5}, (other.cache_key, REPO): {3}}
        assert [[variables[f"n{index}"] for index in range(len(variables) - 2)] for variables in asked] == [
            [2],
            [3],
            [4, 5],
        ]
        assert github.paths() == [*["POST /graphql"] * 3, f"GET /repos/{REPO}/pulls/3"]

    run(main)


def test_the_author_kind_and_an_empty_text_of_a_node() -> None:
    assert pullbatch.kind_of(node(author={"__typename": "Bot"})) == "Bot"
    assert pullbatch.kind_of(node(author={"__typename": "Mannequin"})) == "Mannequin"
    assert pullbatch.kind_of(node(author={"__typename": 1})) is None
    assert pullbatch.kind_of(node(author=None)) is None
    assert pullbatch.kind_of(node()) is None
    assert pullbatch.kind_of(None) is None
    for text in ("", None):
        found = pullbatch.rest(REPO, node(title="T", body=text, author={"__typename": "User"}))
        assert found is not None
        assert found[0]["body"] is None  # `GET /pulls/{n}` gives an empty text as null


def test_a_round_of_the_watch_reads_a_settled_pull_request_from_the_query(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The watch reads `mergeable`: in its first round after a move the query found it `UNKNOWN`, so the round asks the
    query again for it (`pullbatch.Batch.settle`) instead of reading the pull request with REST; the next round takes
    it from its one query."""
    github = start_github(world=merge_world())
    hub = Hub()
    with_hub(monkeypatch, hub)
    files = guest(tmp_path)

    async def body(r: R10) -> None:
        sid, deliverer = await checked_out(r)
        await assign(r, hub, sid)
        before = len(r.journal())
        await watch.run_once(deliverer)
        first = r.journal()[before:]
        assert (first[0], first[1]) == ("POST /graphql", "POST /graphql")
        assert f"GET /repos/{REPO}/pulls/1" not in first
        before = len(r.journal())
        await watch.run_once(deliverer)
        second = r.journal()[before:]
        assert "POST /graphql" in second
        assert f"GET /repos/{REPO}/pulls/1" not in second
        assert hub.reports[-1]["state"] == "clean"

    run10(store_dsn, github, tmp_path, body, guest=files, extra=SIGNED)


# -- the load figure: ten tasks waiting for CI through the App, 20 minutes ---------------------------------------------

TASKS = 10
POLL_S = 20.0
ROUND_S = events.TICK_S
MINUTES = 20
OTHER_PUSH_S = 120.0
AGE_S = 50 * 60.0
"""The age of the installation tokens when the 20 minutes start: GitHub renews them within the window (at 55 min)."""


def hello(github: GitHub) -> Repo:
    found = github.double.world.repo("octo-org", "hello")
    assert found is not None
    return found


@dataclasses.dataclass
class Figures:
    core: int
    graphql: int
    by: dict[str, int]
    """Counted requests by endpoint (`quota.endpoint_of`)."""


@contextlib.contextmanager
def before_adr_809(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The code paths before ADR-809: every installation token keeps its answers under its own digest, the background
    rounds read with REST only (no `pullbatch.running`), and its read of a pull request is read again while GitHub
    computes `mergeable`, as every read was (`pulls.read_pull` without `settled`)."""
    grant, read_pull = app.AppTokens.grant, pulls.read_pull

    async def keyed_by_token(self: app.AppTokens, *args: Any, **kwargs: Any) -> app.Grant:
        return dataclasses.replace(await grant(self, *args, **kwargs), cache_key=None)

    async def always_settled(client: GitHubClient, repo: str, number: int, **_kw: Any) -> dict[str, Any]:
        return await read_pull(client, repo, number)

    monkeypatch.setattr(app.AppTokens, "grant", keyed_by_token)
    monkeypatch.setattr(pulls, "read_pull", always_settled)
    monkeypatch.setattr(pullbatch, "running", lambda _batch: contextlib.nullcontext())
    try:
        yield
    finally:
        monkeypatch.undo()


class Load:
    """`TASKS` sessions poll the checks of their own head every `POLL_S` for `MINUTES` (what `github.get_checks` asks:
    the repository, the check runs, the status), CI changes every head between two polls, another task pushes to the
    base every `OTHER_PUSH_S`; the background round (`TICK_S`, then the branch keeper's, now the conflict watch's) reads
    each pull request once without waiting for `mergeable`. Everything
    acts through the App's installation tokens, which are `AGE_S` old at the start."""

    def __init__(self, github: GitHub) -> None:
        self.github, self.context, self.app = github, context_of(github), the_app()
        self.repo = hello(github)
        self.heads = [self.repo.refs[f"refs/heads/task-{n}"] for n in range(TASKS)]

    async def wait_for_ci(self, n: int) -> None:
        token = quota.CALLER.set(("github.get_checks", f"s{n}"))
        try:
            async with ops.app_client(self.context, self.app, app.Scope("github.get_checks", REPO)) as client:
                await client.request("GET", f"/repos/{REPO}")
                await merge.checks_of(client, REPO, self.heads[n])
        finally:
            quota.CALLER.reset(token)

    async def read(self, n: int) -> None:
        token = quota.CALLER.set(("keeper", f"s{n}"))
        try:
            async with ops.app_client(self.context, self.app, app.Scope(ops.READ_CONTENTS, REPO)) as client:
                assert (await pulls.read_pull(client, REPO, n + 2, settled=False))["number"] == n + 2
        finally:
            quota.CALLER.reset(token)

    async def background_round(self) -> None:
        batch = pullbatch.Batch()
        for n in range(TASKS):
            batch.want(REPO, n + 2)
        with pullbatch.running(batch):
            await asyncio.gather(*(self.read(n) for n in range(TASKS)))

    async def step(self, at: float, number: int) -> None:
        for n, sha in enumerate(self.heads):
            self.repo.check_runs.append(
                CheckRun(10_000 + number * TASKS + n, f"job-{number}", sha, "completed", "success")
            )
            self.repo.statuses.append(CommitStatus(90_000 + number * TASKS + n, sha, f"status-{number}", "pending"))
        if at % OTHER_PUSH_S == 0:  # another task's push moves the base and the repository's answer
            moved = {"repo": REPO, "branch": "main", "commit": {"files": {f"m{number}.md": "m\n"}}}
            self.github.double.world.add_commit(moved)
            self.repo.pushed = int(self.github.clock.now)
        await asyncio.gather(*(self.wait_for_ci(n) for n in range(TASKS)))
        if at % ROUND_S == 0:
            await self.background_round()

    async def figures(self) -> Figures:
        """The counted requests of the window (the double's journal: neither `304` nor the App's own JWT requests) on
        `core` and on `graphql`."""
        await self.step(1.0, 0)  # the tokens are minted and the answers kept, `AGE_S` before the window
        self.github.clock.now += AGE_S
        start = len(self.github.double.journal.records())
        number, at = 1, 0.0
        while at < MINUTES * 60:
            await self.step(at, number)
            number, at = number + 1, at + POLL_S
            self.github.clock.now += POLL_S
        window = self.github.double.journal.records()[start:]
        # the App's own JWT requests (the mint, the installation of the repository) count against the App, not here
        app_own = [r for r in window if r["path"].startswith("/app/") or r["path"].endswith("/installation")]
        counted = [r for r in window if r["status"] != 304 and r not in app_own]
        graphql = sum(1 for r in counted if r["path"] == "/graphql")
        by: dict[str, int] = {}
        for record in counted:
            endpoint = quota.endpoint_of(record["method"], record["path"])
            by[endpoint] = by.get(endpoint, 0) + 1
        return Figures(len(counted) - graphql, graphql, by)


def load(github: GitHub) -> Figures:
    found: Figures = run(Load(github).figures)
    return found


def test_ten_tasks_waiting_for_ci_through_the_app_cost_less_with_adr_809(
    start_github: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with before_adr_809(monkeypatch):
        before = load(start_github(world=app_world(tasks=TASKS)))
    after = load(start_github(world=app_world(tasks=TASKS)))
    rounds = MINUTES * 60 / ROUND_S
    assert before.graphql == 0
    assert after.graphql == rounds  # one query per round for the ten pull requests, on the `graphql` budget
    assert after.core < before.core
    print(
        f"ADR-809 load figure: core {before.core} before, {after.core} after; graphql {before.graphql} before,"
        f" {after.graphql} after; {TASKS} tasks, {MINUTES} min"
    )
    for endpoint in sorted(set(before.by) | set(after.by)):
        print(f"  {endpoint}: {before.by.get(endpoint, 0)} before, {after.by.get(endpoint, 0)} after")
