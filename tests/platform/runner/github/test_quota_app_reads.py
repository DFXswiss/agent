"""U-RUN-github ADR-1052: the GitHub requests of the organization's App identity.

On 2026-12-12 about 1 343 GitHub operations an hour of about 55 tasks used up the `core` quota of the App's
installation within 35 minutes. Four levers, each tested here and measured by the load figure at the end
(`test_the_requests_of_each_operation_type_before_and_after`):

1. one read token per installation and repository (`app.AppTokens.reader`): every operation type reads with one
   permission set, so all of them share one key of kept answers, one `ETag` per answer and one fresh window;
2. a brief `github.get_pull_request` with one GraphQL query (`pullquery`) instead of the REST reads of the pull
   request and of its head's checks;
3. the conflict watch's round asks its GraphQL query again while GitHub computes `mergeable`
   (`pullbatch.Batch.settle`) instead of reading each pull request with REST;
4. the A38 guard's reads of a file at a commit and of a compare of two commits from the immutable cache
   (`quota.immutable`).
"""

from __future__ import annotations

import contextlib
import dataclasses
from collections.abc import Awaitable, Callable, Iterator
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from agent_doubles.github.repos import CheckRun, CommitStatus
from agent_runner.github import app, merge, ops, pull_update, pullbatch, pullquery, pulls, quota
from agent_runner.github.client import PER_PAGE, GitHubClient, GitHubError, RateGate
from agent_runner.operations import records
from agent_runner.operations.extensions import OperationContext
from agent_runner.operations.records import Operation

from ..workvm.kit import session
from .conftest import PUBLIC, REPO, TOKEN, GitHub
from .test_adr809_quota import app_world, context_of, hello, run, the_app

A, B, C = "a" * 40, "b" * 40, "c" * 40
READ = "double-read-token"  # not a secret: the mock only compares it


def mock(handle: Callable[[httpx.Request], httpx.Response]) -> GitHubClient:
    async def answer(request: httpx.Request) -> httpx.Response:
        return handle(request)

    return GitHubClient(
        api_url="https://api.mock",
        web_url=PUBLIC,
        token=TOKEN,
        wall=lambda: 0.0,
        sleep=_no_sleep,
        gate=RateGate(),
        transport=httpx.MockTransport(answer),
    )


async def _no_sleep(_seconds: float) -> None:
    return None


# -- 1. one read token per installation and repository -----------------------------------------------------------------


def test_the_read_token_asks_for_every_read_permission_and_writes_nothing() -> None:
    assert set(app.READER.values()) == {"read"}
    assert "workflows" not in app.READER
    for wants in app.WANTED.values():
        assert app.shared(wants) <= app.READ_ALL  # every type's shared permissions are read by it
    assert app.BRIEF | app.TEXT | app.REVIEW <= app.READ_ALL
    assert app.wanted(app.READER_TYPE) == dict(app.READER)


def test_the_read_token_holds_no_organization_permission() -> None:
    """`repositories: [<name>]` of a mint narrows no organization permission: the read token of one repository would
    reach the whole organization with one. `github.approval_gate` asks for the organization's Actions variables."""
    assert "organization_actions_variables" in app.WANTED["github.approval_gate"]
    assert not [name for name in app.READER if name.startswith("organization_")]
    assert "actions_variables" not in app.READER  # read by `github.approval_gate` alone
    assert set(app.READER) == {
        "actions",
        "checks",
        "contents",
        "issues",
        "metadata",
        "pull_requests",
        "statuses",
    }


def test_the_approval_gate_reads_with_its_own_token(start_github: Any) -> None:
    github = start_github(world=app_world())
    context, found = context_of(github), the_app()

    async def main() -> None:
        tokens = app.tokens_for(context.github_settings)
        async with ops.jwt_client(context, found) as signer:
            assert await tokens.reader(signer, found, app.Scope("github.approval_gate", REPO), 0.0) is None

    run(main)


def test_a_client_reads_with_its_read_token_and_writes_with_its_own() -> None:
    seen: list[tuple[str, str]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.headers["authorization"]))
        if request.url.path == "/graphql":
            return httpx.Response(200, json={"data": {}})
        return httpx.Response(200, json={}, headers={"etag": '"e"'})

    async def main() -> None:
        async with mock(handle) as client:
            before = client.cache_key
            client.read_with(READ, "installation:reader")
            assert client.cache_key == "installation:reader" != before
            await client.request("GET", f"/repos/{REPO}")
            await client.request("POST", f"/repos/{REPO}/issues", body={"title": "t"})
            await client.graphql_read("query Q { x }", {})
            await client.graphql(pull_update.TO_DRAFT, {"id": "PR_1"})  # a mutation the runner sends (ADR-1298)
            await client.download(f"/repos/{REPO}/tarball/{A}", lambda _chunk: None, max_bytes=10)
        assert seen == [
            ("GET", f"Bearer {READ}"),
            ("POST", f"Bearer {TOKEN}"),
            ("POST", f"Bearer {READ}"),
            ("POST", f"Bearer {TOKEN}"),
            ("GET", f"Bearer {READ}"),
        ]

    run(main)


def test_a_client_without_a_token_takes_no_read_token() -> None:
    client = GitHubClient(
        api_url="https://api.mock", web_url=PUBLIC, token=None, wall=lambda: 0.0, sleep=_no_sleep, gate=RateGate()
    )
    client.read_with(READ, "installation:reader")
    assert client.cache_key == ""
    assert client._headers(read=True).get("Authorization") is None
    run(client.aclose)


def test_no_read_token_without_a_repository_or_for_a_scope_that_reads_more(
    start_github: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=app_world())
    context, found = context_of(github), the_app()

    async def main() -> None:
        tokens = app.tokens_for(context.github_settings)
        async with ops.jwt_client(context, found) as signer:
            assert await tokens.reader(signer, found, app.Scope("github.list_repositories", None), 0.0) is None
            wider = {**app.CHECKS, "secret_scanning_alerts": "read"}
            monkeypatch.setitem(cast(dict[str, Any], app.WANTED), "github.get_checks", wider)
            assert await tokens.reader(signer, found, app.Scope("github.get_checks", REPO), 0.0) is None
            monkeypatch.undo()
            reader = await tokens.reader(signer, found, app.Scope("github.get_checks", REPO), 0.0)
            assert reader is not None
            assert reader.cache_key is not None
        async with ops.app_client(context, found, app.Scope("github.get_checks", REPO)) as client:
            assert client._read_token == reader.token
            assert client.cache_key == reader.cache_key
        async with ops.app_client(context, found, app.Scope("github.list_issues", REPO)) as client:
            assert client.cache_key == reader.cache_key  # another type, the same key

    run(main)


def test_a_refused_token_drops_the_read_token_too(start_github: Any) -> None:
    github = start_github(world=app_world())
    context, found = context_of(github), the_app()
    scope = app.Scope("github.get_checks", REPO)

    async def main() -> None:
        async with ops.app_client(context, found, scope) as client:
            first = client._read_token
        with pytest.raises(GitHubError):
            async with ops.app_client(context, found, scope):
                raise GitHubError("unauthorized")
        async with ops.app_client(context, found, scope) as client:
            assert client._read_token != first

    run(main)


def test_a_refused_token_without_a_read_token_drops_its_own(start_github: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    github = start_github(world=app_world())
    context, found = context_of(github), the_app()
    scope = app.Scope("github.get_checks", REPO)

    async def no_reader(*_args: Any) -> None:
        return None

    monkeypatch.setattr(app.AppTokens, "reader", no_reader)

    async def main() -> None:
        async with ops.app_client(context, found, scope) as client:
            first = client._token
            assert client._read_token is None
        with pytest.raises(GitHubError):
            async with ops.app_client(context, found, scope):
                raise GitHubError("unauthorized")
        async with ops.app_client(context, found, scope) as client:
            assert client._token != first

    run(main)


def test_the_repository_answer_of_an_app_is_fresh_whatever_its_push_says() -> None:
    raw = b'{"size": 1, "permissions": {"push": false}}'
    assert not quota.keeps(f"/repos/{REPO}", raw)
    assert quota.keeps(f"/repos/{REPO}", raw, app=True)
    assert quota.keeps(f"/repos/{REPO}/pulls/1", b"")


# -- 4. a file at a commit and a compare of two commits never change ---------------------------------------------------


@pytest.mark.parametrize(
    ("path", "params", "fixed"),
    [
        (f"/repos/{REPO}/contents/REVIEW.md", {"ref": A}, True),
        (f"/repos/{REPO}/contents/docs/a.md", {"ref": A}, True),
        (f"/repos/{REPO}/contents", {"ref": A}, True),
        (f"/repos/{REPO}/contents/REVIEW.md", {"ref": "main"}, False),
        (f"/repos/{REPO}/contents/REVIEW.md", {}, False),
        (f"/repos/{REPO}/contents/REVIEW.md", {"ref": A, "page": "2"}, False),
        (f"/repos/{REPO}/compare/{A}...{B}", {}, True),
        (f"/repos/{REPO}/compare/{A}...{B}", {"page": "2"}, False),
        (f"/repos/{REPO}/compare/main...{B}", {}, False),
        (f"/repos/{REPO}/git/trees/{A}", {"recursive": "1"}, True),
        (f"/repos/{REPO}/git/trees/{A}", {"page": "1"}, False),
        (f"/repos/{REPO}/pulls/1", {}, False),
    ],
)
def test_what_never_changes(path: str, params: dict[str, str], fixed: bool) -> None:
    assert quota.immutable("GET", path, params) is fixed
    assert quota.immutable("POST", path, params) is False


def test_the_guard_reads_a_file_at_the_base_and_a_compare_once() -> None:
    sent: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(str(request.url).removeprefix("https://api.mock"))
        return httpx.Response(200, json={"sha": A}, headers={"etag": '"e"'})

    async def main() -> None:
        async with mock(handle) as client:
            for _ in range(2):
                await client.request("GET", f"/repos/{REPO}/contents/REVIEW.md?ref={A}")
                await client.request("GET", f"/repos/{REPO}/compare/{A}...{B}")
                await client.request("GET", f"/repos/{REPO}/contents/REVIEW.md?ref={A}&ref={B}")  # twice: asks
                await client.request("GET", f"/repos/{REPO}/contents/REVIEW.md?ref={A}", params={"ref": B})  # asks
        assert len(sent) == 6

    run(main)


# -- 2. a brief pull request with one GraphQL query --------------------------------------------------------------------


def commit_node(**changes: Any) -> dict[str, Any]:
    page = {"hasNextPage": False}
    found: dict[str, Any] = {
        "oid": A,
        "checkSuites": {
            "pageInfo": page,
            "nodes": [{"checkRuns": {"pageInfo": page, "nodes": [{"status": "COMPLETED", "conclusion": "SUCCESS"}]}}],
        },
        "status": {"contexts": [{"context": "ci/lint", "state": "SUCCESS"}]},
    }
    found.update(changes)
    return found


def pull_node(**changes: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "number": 1,
        "title": "Feature",
        "state": "OPEN",
        "isDraft": False,
        "url": f"{PUBLIC}/{REPO}/pull/1",
        "mergeable": "MERGEABLE",
        "mergeStateStatus": "CLEAN",
        "headRefName": "feature",
        "headRefOid": A,
        "baseRefName": "main",
        "baseRefOid": B,
        "commits": {"nodes": [{"commit": commit_node()}]},
    }
    found.update(changes)
    return found


def test_the_query_names_the_pull_request_in_the_form_of_rest() -> None:
    assert pullquery.rest(pull_node()) == {
        "number": 1,
        "title": "Feature",
        "body": None,
        "state": "open",
        "draft": False,
        "html_url": f"{PUBLIC}/{REPO}/pull/1",
        "mergeable": True,
        "mergeable_state": "clean",
        "head": {"ref": "feature", "sha": A},
        "base": {"ref": "main", "sha": B},
    }
    # GitHub's ID of the repository of the head where the answer names one, in REST's place (`head.repo.id`)
    named = pullquery.rest(pull_node(headRepository={"databaseId": 2002}))
    assert named is not None
    assert named["head"] == {"ref": "feature", "sha": A, "repo": {"id": 2002}}
    assert pulls.head_repo(named) == {"head_repo_id": 2002}
    for unnamed in (None, {}, {"databaseId": None}, {"databaseId": "2002"}, {"databaseId": True}):
        found = pullquery.rest(pull_node(headRepository=unnamed))
        assert found is not None
        assert (found["head"], pulls.head_repo(found)) == ({"ref": "feature", "sha": A}, {})
    merged = pullquery.rest(pull_node(state="MERGED", mergeable="UNKNOWN", mergeStateStatus="UNKNOWN"))
    assert merged is not None
    assert (merged["state"], merged["mergeable"], merged["mergeable_state"]) == ("closed", None, "unknown")
    dirty = pullquery.rest(pull_node(mergeable="CONFLICTING", mergeStateStatus="DIRTY", isDraft=True))
    assert dirty is not None
    assert (dirty["mergeable"], dirty["mergeable_state"], dirty["draft"]) == (False, "dirty", True)


@pytest.mark.parametrize(
    "changes",
    [
        {"number": "1"},
        {"number": True},
        {"isDraft": None},
        {"state": "DRAFT"},
        {"mergeable": True},
        {"mergeStateStatus": "SOMETHING"},
        {"title": None},
        {"url": 1},
        {"headRefName": None},
        {"headRefOid": "nope"},
        {"baseRefOid": None},
    ],
)
def test_a_pull_request_outside_the_form_is_not_taken(changes: dict[str, Any]) -> None:
    assert pullquery.rest(pull_node(**changes)) is None
    assert pullquery.rest(None) is None


def test_the_state_of_the_checks_as_rest_judges_it() -> None:
    assert pullquery.checks_state(pull_node(), A) == "success"
    failed = commit_node(
        status={"contexts": [{"context": "a", "state": "SUCCESS"}, {"context": "b", "state": "ERROR"}]}
    )
    assert pullquery.checks_state(pull_node(commits={"nodes": [{"commit": failed}]}), A) == "failure"
    # the hub's own explanation of the head is no check of it (ADR-1661 step 5), as REST's reading leaves it out
    hub = commit_node(
        status={"contexts": [{"context": "a", "state": "SUCCESS"}, {"context": "agent/hub", "state": "FAILURE"}]}
    )
    assert pullquery.checks_state(pull_node(commits={"nodes": [{"commit": hub}]}), A) == "success"
    waiting = commit_node(
        checkSuites={
            "pageInfo": {"hasNextPage": False},
            "nodes": [{"checkRuns": {"pageInfo": {"hasNextPage": False}, "nodes": [{"status": "IN_PROGRESS"}]}}],
        },
        status=None,
    )
    assert pullquery.checks_state(pull_node(commits={"nodes": [{"commit": waiting}]}), A) == "pending"
    nothing = commit_node(checkSuites={"pageInfo": {"hasNextPage": False}, "nodes": []}, status=None)
    assert pullquery.checks_state(pull_node(commits={"nodes": [{"commit": nothing}]}), A) == "none"


def _runs(nodes: object, more: bool = False) -> dict[str, Any]:
    return {
        "pageInfo": {"hasNextPage": False},
        "nodes": [{"checkRuns": {"pageInfo": {"hasNextPage": more}, "nodes": nodes}}],
    }


@pytest.mark.parametrize(
    "commit",
    [
        commit_node(oid=C),  # another commit than the head
        commit_node(checkSuites=None),  # refused
        commit_node(checkSuites={"pageInfo": {"hasNextPage": True}, "nodes": []}),
        commit_node(checkSuites=_runs([], more=True)),
        commit_node(checkSuites=_runs([{"status": "DONE"}])),
        commit_node(checkSuites=_runs([{"status": "COMPLETED", "conclusion": "MAYBE"}])),
        commit_node(checkSuites={"pageInfo": {"hasNextPage": False}, "nodes": ["odd"]}),
        commit_node(status={"contexts": [{"context": "a", "state": "EXPECTED"}]}),
        commit_node(status={"contexts": [{"state": "SUCCESS"}]}),  # no context
        commit_node(status={"contexts": [{"context": "a", "state": "SUCCESS"}] * (PER_PAGE + 1)}),
        commit_node(status={"contexts": None}),
        commit_node(status={"contexts": ["odd"]}),
    ],
)
def test_checks_the_query_cannot_name_as_rest_are_left_to_rest(commit: dict[str, Any]) -> None:
    assert pullquery.checks_state(pull_node(commits={"nodes": [{"commit": commit}]}), A) is None


def test_no_head_commit_is_left_to_rest() -> None:
    assert pullquery.checks_state(pull_node(commits={"nodes": []}), A) is None
    assert pullquery.checks_state(pull_node(commits=None), A) is None


def answering(*answers: Any) -> tuple[GitHubClient, list[float]]:
    queue, slept = list(answers), []

    def handle(_request: httpx.Request) -> httpx.Response:
        found = queue.pop(0)
        return found if isinstance(found, httpx.Response) else httpx.Response(200, json=found)

    client = mock(handle)

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    client.sleep = sleep
    return client, slept


def data(node: Any, errors: list[Any] | None = None) -> dict[str, Any]:
    found: dict[str, Any] = {"data": {"repository": {"pullRequest": node}}}
    if errors:
        found["errors"] = errors
    return found


def test_the_query_is_asked_once_and_an_unknown_mergeable_is_null() -> None:
    """ADR-2032: one query per answer; `mergeable` GitHub still computes is null (unknown), not asked again."""
    unknown = pull_node(mergeable="UNKNOWN", mergeStateStatus="UNKNOWN")
    client, slept = answering(data(unknown), data(pull_node()))

    async def main() -> None:
        async with client:
            found = await pullquery.brief(client, REPO, 1)
        assert found is not None
        assert (found[0]["mergeable"], found[0]["mergeable_state"], found[1]) == (None, "unknown", "success")

    run(main)
    assert slept == []


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(502, json={"message": "Server Error"}),
        {"data": None, "errors": [{"type": "FORBIDDEN"}]},
        data(None, [{"type": "NOT_FOUND"}]),
        {"data": {"repository": None}, "errors": [{"type": "NOT_FOUND"}]},
        data(pull_node(state="DRAFT")),
    ],
)
def test_a_query_that_cannot_answer_leaves_everything_to_rest(answer: Any) -> None:
    client, _slept = answering(answer)

    async def main() -> None:
        async with client:
            assert await pullquery.brief(client, REPO, 1) is None

    run(main)


def test_an_error_at_a_part_leaves_the_checks_to_rest() -> None:
    refused = {"type": "FORBIDDEN", "path": ["repository", "pullRequest", "commits"]}
    client, _slept = answering(data(pull_node(), [refused]))

    async def main() -> None:
        async with client:
            assert await pullquery.brief(client, REPO, 1) == (pullquery.rest(pull_node()), None)

    run(main)


def operation_context(params: dict[str, Any]) -> OperationContext:
    """What the pipeline hands an executor, of the real classes (`OperationContext`, `Operation`, `LocalSession`): a
    field an executor starts to read is here as soon as its class has it, and the type check names a new field of the
    context or the session. The daemon context has no hub (`sync.runtime` None): the brief read goes to GitHub, as
    these figures measure."""
    row: dict[str, Any] = {field.name: None for field in dataclasses.fields(Operation)}
    local = session()
    row.update(id="0193000e-0000-7000-8000-000000000001", session_id=local.id, task_id=local.task_id)
    row.update(type="github.get_pull_request", params=params)
    return OperationContext(
        context=SimpleNamespace(identity=None),
        operation=Operation(**row),
        session=local,
        params=params,
        data={},
        attempt=1,
        env=None,
    )


def brief_of(client: GitHubClient, number: int) -> Awaitable[dict[str, Any]]:
    return pulls.get_pull_request(operation_context({"repo": REPO, "number": number}), client)


@pytest.mark.parametrize("checks", ["pass", "fail", "pending", "none"])
def test_the_brief_answer_of_the_query_is_the_answer_of_rest(
    start_github: Any, monkeypatch: pytest.MonkeyPatch, checks: str
) -> None:
    """The same pull request answered from the query and from REST, against the double: one answer."""
    github = start_github(world=app_world(tasks=1))
    repo = hello(github)
    head = repo.refs["refs/heads/task-0"]
    if checks != "none":
        conclusion = {"pass": "success", "fail": "failure"}.get(checks)
        repo.check_runs.append(CheckRun(7001, "ci", head, "completed" if conclusion else "in_progress", conclusion))
        repo.statuses.append(CommitStatus(7002, head, "lint", "success"))
    settings = context_of(github).github_settings

    async def query_less(*_args: Any) -> None:
        return None

    async def main() -> None:
        async with settings.client(TOKEN, "account:101") as client:
            # the first read starts GitHub's computation of `mergeable` and answers it unknown (one query, ADR-2032)
            assert (await brief_of(client, 2))["mergeable"] is None
            queried = await brief_of(client, 2)
            assert set(github.paths()) == {"POST /graphql"}  # the query alone, no REST read of the checks
            monkeypatch.setattr(pullquery, "brief", query_less)
            read = await brief_of(client, 2)
        # one answer, also of the head's repository ID both name (`headRepository.databaseId`, REST's
        # `head.repo.id`), which this device's plain column alone keeps
        assert queried == read
        assert queried["head_repo_id"] == repo.id
        assert "head_repo_id" not in records.stripped(queried)
        assert queried["checks"] == {
            "state": {"pass": "success", "fail": "failure", "pending": "pending", "none": "none"}[checks]
        }

    run(main)


def test_the_query_of_a_token_without_checks_leaves_them_to_rest(start_github: Any) -> None:
    """An App installation without `checks`: the query answers the pull request and refuses its check suites
    (`FORBIDDEN`); the checks are read with REST, whose refusal leaves the answer without them, as before."""
    world = app_world(tasks=1)
    world["installations"][-1]["permissions"] = {"pull_requests": "read", "statuses": "read"}
    github = start_github(world=world)
    context = context_of(github)

    async def main() -> None:
        scope = app.Scope("github.get_pull_request", REPO, reads=app.BRIEF)
        async with ops.app_client(context, the_app(), scope) as client:
            answer = await brief_of(client, 2)
        assert "checks" not in answer
        assert answer["brief"] is True
        assert "POST /graphql" in github.paths()
        assert any(path.endswith("/check-runs") for path in github.paths())

    run(main)


# -- 6. a query with a REST fallback never waits for the `graphql` budget ----------------------------------------------


@contextlib.contextmanager
def noting(note: quota.Note) -> Iterator[quota.Note]:
    token = quota.NOTE.set(note)
    try:
        yield note
    finally:
        quota.NOTE.reset(token)


@pytest.mark.parametrize("blocked", [2400.0, 30.0])  # beyond and within `RATE_WAIT_MAX_S`
def test_a_used_up_graphql_budget_leaves_the_brief_read_to_rest_at_once_and_no_wait_for_it(blocked: float) -> None:
    """Review 2 of #1052: the `graphql` gate blocked, the brief read goes to REST at once (no query, no sleep), and when
    REST then fails with a `502` the step's note holds no wait for the `graphql` reset: the pipeline retries after its
    delays instead of holding the operation as `github_quota` until that reset."""
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(502, json={"message": "Server Error"})

    client, slept = mock(handle), []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    client.sleep = sleep
    client.gate.budget("graphql").blocked_until = blocked

    async def main() -> None:
        async with client:
            with noting(quota.Note()) as note, pytest.raises(GitHubError) as failed:
                await brief_of(client, 1)
        assert failed.value.kind == "server_error"
        assert (note.seconds, note.transient) == (None, True)  # REST's own failure, not the query's wait

    run(main)
    assert seen == [f"/repos/{REPO}/pulls/1"]
    assert slept == []


def test_github_s_refusal_of_the_query_for_its_budget_is_not_waited_for() -> None:
    """GitHub answers the query that the `graphql` budget is used up for 30 s: no wait, no second query, REST reads."""
    exhausted = httpx.Response(
        403,
        json={"message": "API rate limit exceeded"},
        headers={
            "x-ratelimit-resource": "graphql",
            "x-ratelimit-limit": "5000",
            "x-ratelimit-remaining": "0",
            "x-ratelimit-reset": "30",
        },
    )
    client, slept = answering(exhausted, data(pull_node()))

    async def main() -> None:
        async with client:
            with noting(quota.Note()) as note:
                assert await pullquery.brief(client, REPO, 1) is None
        assert note.seconds is None

    run(main)
    assert slept == []


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(429, json={"message": "slow down"}, headers={"retry-after": "50"}),
        httpx.Response(502, json={"message": "Server Error"}),
    ],
)
def test_a_failed_query_leaves_the_step_s_note_as_it_was(answer: httpx.Response) -> None:
    client, _slept = answering(answer)

    async def main() -> None:
        async with client:
            with noting(quota.Note(seconds=5.0)) as note:
                assert await pullquery.brief(client, REPO, 1) is None
        assert (note.seconds, note.transient) == (5.0, False)

    run(main)


def test_a_query_without_a_fallback_still_waits_for_its_budget() -> None:
    client, slept = answering({"data": {"x": 1}})
    client.gate.budget("graphql").blocked_until = 30.0

    async def main() -> None:
        async with client:
            with pytest.raises(GitHubError, match="rate_limited"):
                await client.graphql_try("query Q { x }", {})
            assert await client.graphql_read("query Q { x }", {}) == ({"x": 1}, [])

    run(main)
    assert slept == [30.0]


@pytest.mark.parametrize("settle", [False, True])
def test_a_used_up_graphql_budget_leaves_the_round_s_reads_to_rest_without_its_wait(
    start_github: Any, settle: bool
) -> None:
    """The background round's query and its ask again (`Batch.settle`): the `graphql` gate blocked, REST reads at once
    and the note holds no wait for the `graphql` reset."""
    github = start_github(world=app_world(tasks=1))
    settings = context_of(github).github_settings

    async def main() -> None:
        with pullbatch.running(batch(2)) as round_:
            async with settings.client(TOKEN, "account:101") as client:
                if settle:
                    facts = await round_.facts(client, REPO)
                    assert facts is not None
                    facts.settled[2] = False
                client.gate.budget("graphql").blocked_until = client.wall() + 2400
                with noting(quota.Note()) as note:
                    pull = await pulls.read_pull(client, REPO, 2)
        assert pull["number"] == 2
        assert note.seconds is None
        assert github.paths()[-1] == f"GET /repos/{REPO}/pulls/2"
        assert github.paths().count("POST /graphql") == (1 if settle else 0)

    run(main)


# -- 3. the watch's round asks its query again while GitHub computes `mergeable` ---------------------------------------


def batch(*numbers: int) -> pullbatch.Batch:
    found = pullbatch.Batch()
    for number in numbers:
        found.want(REPO, number)
    return found


def test_a_round_asks_its_query_again_for_what_github_had_not_settled(start_github: Any) -> None:
    github = start_github(world=app_world(tasks=3))
    settings = context_of(github).github_settings

    async def main() -> None:
        with pullbatch.running(batch(2, 3, 4)) as round_:
            async with settings.client(TOKEN, "account:101") as client:
                found = [await pulls.read_pull(client, REPO, number) for number in (2, 3, 4)]
        assert [pull["mergeable"] for pull in found] == [True, True, True]
        assert github.paths() == ["POST /graphql", "POST /graphql"]  # once for the round, once for all three again
        assert round_.queries == 2

    run(main)


def test_mergeable_still_unknown_after_the_asks_is_null(start_github: Any) -> None:
    github = start_github(world=app_world(tasks=1))
    settings = context_of(github).github_settings

    async def main() -> None:
        with pullbatch.running(batch(2)) as round_:
            async with settings.client(TOKEN, "account:101") as client:
                facts = await round_.facts(client, REPO)
                assert facts is not None
                facts.settled[2] = False  # as GitHub answers while it computes
                facts.pulls[2]["mergeable"] = None

                async def still(*_args: Any) -> tuple[Any, list[Any]]:
                    return {"repository": {"p0": None}}, []  # GitHub answers nothing new for it

                client.graphql_read = still
                pull = await pulls.read_pull(client, REPO, 2)
        assert pull["mergeable"] is None
        assert facts.asked
        assert f"GET /repos/{REPO}/pulls/2" not in github.paths()

    run(main)


def test_a_failed_ask_again_leaves_the_pull_requests_to_rest(start_github: Any) -> None:
    github = start_github(world=app_world(tasks=2))
    settings = context_of(github).github_settings

    async def main() -> None:
        with pullbatch.running(batch(2, 3)) as round_:
            async with settings.client(TOKEN, "account:101") as client:
                facts = await round_.facts(client, REPO)
                assert facts is not None
                github.faults({"route": "POST /graphql", "kind": "error", "status": 502, "times": 1})
                assert (await pulls.read_pull(client, REPO, 2))["number"] == 2
                assert (await pulls.read_pull(client, REPO, 3))["number"] == 3  # the failed ask is not repeated
        assert github.paths().count("POST /graphql") == 2
        assert f"GET /repos/{REPO}/pulls/2" in github.paths()
        assert f"GET /repos/{REPO}/pulls/3" in github.paths()

    run(main)


def test_a_write_while_asked_again_leaves_the_pull_request_to_rest(
    start_github: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=app_world(tasks=1))
    settings = context_of(github).github_settings

    async def main() -> None:
        with pullbatch.running(batch(2)) as round_:
            async with settings.client(TOKEN, "account:101") as client:
                await round_.facts(client, REPO)
                settle = round_.settle

                async def written(*args: Any) -> Any:
                    client.cache.written(f"/repos/{REPO.lower()}")
                    return await settle(*args)

                monkeypatch.setattr(round_, "settle", written)
                await pulls.read_pull(client, REPO, 2)
        assert github.paths()[-1] == f"GET /repos/{REPO}/pulls/2"

    run(main)


# -- the load figure: every operation type of ten tasks through the App, 20 minutes -----------------------------------

TASKS = 10
STEP_S = 60.0
MINUTES = 20
BASE_MOVE_S = 120.0
AGE_S = 50 * 60.0
"""The age of the installation tokens when the 20 minutes start: GitHub renews them inside the window."""
OPS = ("github.get_pull_request", "github.get_checks", "github.list_reviews", "github.comment", "watch")
GRANTED = {
    "contents": "write",
    "pull_requests": "write",
    "issues": "write",
    "checks": "read",
    "statuses": "read",
    "metadata": "read",
}


@contextlib.contextmanager
def before_adr_1052(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The code paths before this change: no read token (each type reads with its own token and key), no query of a
    brief pull request, no ask again of the round's query, the A38 guard's file and compare reads not kept, and the
    repository answer of an App fresh only while it grants push."""
    keeps = quota.keeps

    async def nothing(*_args: Any, **_kwargs: Any) -> None:
        return None

    def immutable(method: str, path: str, params: Any) -> bool:
        return method == "GET" and bool(quota._IMMUTABLE_RE.match(path)) and set(params or {}) <= {"recursive"}

    monkeypatch.setattr(app.AppTokens, "reader", nothing)
    monkeypatch.setattr(pullquery, "brief", nothing)
    monkeypatch.setattr(pullbatch.Batch, "settle", nothing)
    monkeypatch.setattr(quota, "immutable", immutable)
    monkeypatch.setattr(quota, "keeps", lambda path, raw, app=False: keeps(path, raw))
    try:
        yield
    finally:
        monkeypatch.undo()


@dataclasses.dataclass
class Figures:
    core: dict[str, int]
    graphql: dict[str, int]


SCOPES = {
    "github.get_pull_request": app.Scope("github.get_pull_request", REPO, reads=app.BRIEF),
    "github.get_checks": app.Scope("github.get_checks", REPO),
    "github.list_reviews": app.Scope("github.list_reviews", REPO),
    "github.comment": app.Scope("github.comment", REPO, reads=app.REVIEW),
    "watch": app.Scope(ops.READ_CONTENTS, REPO),
}


class Mixed:
    """Ten tasks through the App for `MINUTES`, one step every `STEP_S`: each task asks for its pull request (brief)
    and for its head's checks (each with the pre-check's read of the repository); every third step it lists the
    reviews and posts an A38 review comment (the guard's reads: `REVIEW.md` at the base, the compare of base and head,
    the pull request); the conflict watch's round reads every pull request with `mergeable` at the start of each step.
    CI adds a check run to every head each step and another task's push moves the base every `BASE_MOVE_S`."""

    def __init__(self, github: GitHub) -> None:
        self.github, self.context, self.app = github, context_of(github), the_app()
        self.repo = hello(github)
        self.figures = Figures(dict.fromkeys(OPS, 0), dict.fromkeys(OPS, 0))
        self.counting = False

    def head(self, n: int) -> str:
        return str(self.repo.refs[f"refs/heads/task-{n}"])

    async def op(self, op_type: str, n: int, work: Callable[[GitHubClient], Awaitable[Any]]) -> None:
        records = self.github.double.journal.records
        start = len(records())
        token = quota.CALLER.set(("keeper" if op_type == "watch" else op_type, None if op_type == "watch" else f"s{n}"))
        try:
            async with ops.app_client(self.context, self.app, SCOPES[op_type]) as client:
                if op_type != "watch":
                    await client.request("GET", f"/repos/{REPO}")  # the pre-check's repository check
                await work(client)
        finally:
            quota.CALLER.reset(token)
        if not self.counting:
            return
        for record in records()[start:]:
            if (
                record["status"] == 304
                or record["path"].startswith("/app/")
                or record["path"].endswith("/installation")
            ):
                continue  # not counted by GitHub, or the App's own JWT requests
            figures = self.figures.graphql if record["path"] == "/graphql" else self.figures.core
            figures[op_type] += 1

    async def task(self, n: int, step: int) -> None:
        number, head = n + 2, self.head(n)
        await self.op("github.get_pull_request", n, lambda client: brief_of(client, number))
        await self.op("github.get_checks", n, lambda client: merge.checks_of(client, REPO, head))
        if step % 3 != n % 3:
            return

        async def reviews(client: GitHubClient) -> None:
            await merge._pull(client, REPO, number)
            await merge._reviews(client, REPO, number)

        async def guard(client: GitHubClient) -> None:
            base = str(self.repo.refs["refs/heads/main"])
            await client.request("GET", f"/repos/{REPO}/contents/README.md?ref={base}")
            await client.request("GET", f"/repos/{REPO}/compare/{base}...{head}")
            await client.request("GET", f"/repos/{REPO}/pulls/{number}")

        await self.op("github.list_reviews", n, reviews)
        await self.op("github.comment", n, guard)

    async def watch(self) -> None:
        round_ = batch(*(n + 2 for n in range(TASKS)))

        async def read(client: GitHubClient) -> None:
            with pullbatch.running(round_):
                for n in range(TASKS):
                    await pulls.read_pull(client, REPO, n + 2)

        await self.op("watch", 0, read)

    async def step(self, at: float, step: int) -> None:
        for n in range(TASKS):
            sha = self.head(n)
            self.repo.check_runs.append(CheckRun(20_000 + step * TASKS + n, f"job-{step}", sha, "completed", "success"))
        if at % BASE_MOVE_S == 0:
            moved = {"repo": REPO, "branch": "main", "commit": {"files": {f"m{step}.md": "m\n"}}}
            self.github.double.world.add_commit(moved)
            self.repo.pushed = int(self.github.clock.now)
        await self.watch()  # the watch's round first: after a move GitHub has not computed `mergeable` yet
        for n in range(TASKS):
            await self.task(n, step)

    async def run(self) -> Figures:
        await self.step(1.0, 0)  # the tokens are minted and the answers kept, `AGE_S` before the window
        self.github.clock.now += AGE_S
        self.counting = True
        step, at = 1, 0.0
        while at < MINUTES * 60:
            await self.step(at, step)
            step, at = step + 1, at + STEP_S
            self.github.clock.now += STEP_S
        return self.figures


def full_world() -> dict[str, Any]:
    world = app_world(tasks=TASKS)
    world["installations"][-1]["permissions"] = dict(GRANTED)
    return world


def test_the_requests_of_each_operation_type_before_and_after(
    start_github: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with before_adr_1052(monkeypatch):
        before: Figures = run(Mixed(start_github(world=full_world())).run)
    after: Figures = run(Mixed(start_github(world=full_world())).run)
    print(f"ADR-1052 load figure: {TASKS} tasks, {MINUTES} min; counted core requests (graphql points) before -> after")
    for op_type in OPS:
        print(
            f"  {op_type}: {before.core[op_type]} ({before.graphql[op_type]}) -> {after.core[op_type]}"
            f" ({after.graphql[op_type]})"
        )
    print(f"  all: {sum(before.core.values())} -> {sum(after.core.values())}")
    for op_type in OPS:
        assert after.core[op_type] < before.core[op_type], op_type
    assert sum(after.core.values()) * 2 < sum(before.core.values())
