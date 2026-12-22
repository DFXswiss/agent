"""U-HUB-github-calls (ADR-2032 package S0): the hub's counter of its own requests to GitHub.

The counter and its transports are driven with `httpx.MockTransport` and a transport that fails; no request leaves the
test. `test_github_calls_exits.py` proves that every exit of the hub is built on these transports.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator

import httpx
import pytest

from agent_hub import github_calls
from agent_hub.github_calls import Calls, caller, endpoint_of, failure_of, outcome_of, status_of
from agent_hub.http import timing


@pytest.fixture
def job() -> Iterator[None]:
    """The context of the job `pulls.read`, as `agent_hub.jobs` names it for `timing`."""
    token = timing.CURRENT.set(timing.Owner("", "pulls.read", kind="job"))
    yield
    timing.CURRENT.reset(token)


@pytest.mark.parametrize(
    ("method", "path", "endpoint"),
    [
        ("post", "/graphql", "POST /graphql"),
        ("GET", "/repos/DFXswiss/agent/pulls/12/files", "GET /repos/{r}/pulls/*/files"),
        ("GET", "/repos/o/n", "GET /repos/{r}"),
        ("PUT", "/repos/o/n/pulls/7/merge", "PUT /repos/{r}/pulls/*/merge"),
        ("POST", "/app/installations/77/access_tokens", "POST /app/installations/*/access_tokens"),
        ("GET", "/installation/repositories", "GET /installation/repositories"),
        ("GET", "/api/v3/repos/o/n/compare/" + "a" * 40 + "..." + "b" * 40, "GET /repos/{r}/compare/*"),
        ("GET", "/", "GET /"),
        ("GET", "/secret-name", "GET /*"),
    ],
)
def test_the_endpoint_keeps_the_words_and_replaces_every_name(method: str, path: str, endpoint: str) -> None:
    assert endpoint_of(method, path) == endpoint


@pytest.mark.parametrize(
    ("code", "headers", "status", "outcome"),
    [
        (200, {}, "ok", "counted"),
        (201, {}, "ok", "counted"),
        (302, {}, "ok", "counted"),
        (304, {}, "not_modified", "not_modified"),  # the only answer GitHub does not count
        (401, {}, "unauthorized", "counted"),
        (403, {"x-ratelimit-remaining": "0"}, "rate_limited", "counted"),
        (429, {"retry-after": "30"}, "rate_limited", "counted"),
        (403, {"x-ratelimit-remaining": "12"}, "refused", "counted"),
        (429, {}, "refused", "counted"),
        (404, {}, "not_found", "counted"),  # GitHub counts a 404 against the quota
        (422, {}, "refused", "counted"),
        (502, {}, "server_error", "counted"),
    ],
)
def test_every_answer_has_its_status_and_tells_whether_github_counted_it(
    code: int, headers: dict[str, str], status: str, outcome: str
) -> None:
    assert status_of(code, httpx.Headers(headers)) == status
    assert status in github_calls.STATUSES
    assert outcome_of(status) == outcome
    assert outcome in github_calls.OUTCOMES


def test_no_answer_is_a_timeout_or_unreachable_and_not_known_as_counted() -> None:
    assert failure_of(httpx.ReadTimeout("slow")) == "timeout"
    assert failure_of(httpx.ConnectError("gone")) == "unreachable"
    assert outcome_of("timeout") == outcome_of("unreachable") == github_calls.NO_ANSWER


def test_the_caller_is_the_work_of_the_context(job: None) -> None:
    assert caller() == "job pulls.read"
    token = timing.CURRENT.set(timing.Owner("GET", "/v1/orgs/{org}/pulls"))
    try:
        # a request of the Agent API never sends to GitHub (ADR-1191): if it did, the line names it
        assert caller() == "request GET /v1/orgs/{org}/pulls"
    finally:
        timing.CURRENT.reset(token)
    token = timing.CURRENT.set(None)
    try:
        assert caller() == github_calls.NO_CALLER
    finally:
        timing.CURRENT.reset(token)


def test_the_counter_writes_every_label_set_and_escapes_the_values(job: None) -> None:
    calls = Calls()
    calls.count(github_calls.READER, "POST", "/graphql", "ok")
    calls.count(github_calls.READER, "POST", "/graphql", "ok")
    token = timing.CURRENT.set(timing.Owner("", 'odd"name\\x\n', kind="task"))
    try:
        calls.count(github_calls.DFX_APP, "GET", "/app", "unauthorized")
    finally:
        timing.CURRENT.reset(token)
    assert calls.snapshot() == {
        ("reader", "job pulls.read", "POST /graphql", "counted", "ok"): 2,
        ("dfx_app", 'task odd"name\\x\n', "GET /app", "counted", "unauthorized"): 1,
    }
    lines = calls.lines()
    assert lines[:2] == [
        f"# HELP {github_calls.NAME} Requests the hub sent to GitHub, by exit, caller, endpoint, outcome (counted,"
        " not_modified, no_answer) and status (ADR-2032 S0).",
        f"# TYPE {github_calls.NAME} counter",
    ]
    assert lines[2:4] == [
        'agent_hub_github_requests_total{exit="dfx_app",caller="task odd\\"name\\\\x\\n",endpoint="GET /app",'
        'outcome="counted",status="unauthorized"} 1',
        'agent_hub_github_requests_total{exit="reader",caller="job pulls.read",endpoint="POST /graphql",'
        'outcome="counted",status="ok"} 2',
    ]
    assert lines[-1] == f"{github_calls.FAILURES_NAME} 0"


def test_beyond_its_bound_a_new_label_set_counts_as_overflow(job: None) -> None:
    calls = Calls(max_keys=1)
    calls.count(github_calls.READER, "GET", "/repos/o/n", "ok")
    calls.count(github_calls.READER, "GET", "/repos/o/n", "ok")
    calls.count(github_calls.READER, "GET", "/repos/o/n/pulls", "ok")
    calls.count(github_calls.READER, "GET", "/repos/o/n/issues", "ok")
    assert calls.snapshot() == {
        ("reader", "job pulls.read", "GET /repos/{r}", "counted", "ok"): 2,
        ("reader", "job pulls.read", github_calls.OVERFLOW, "counted", "ok"): 2,
    }


def test_a_failure_of_the_counting_never_reaches_the_request() -> None:
    calls = Calls()
    calls.count(github_calls.READER, None, "/graphql", "ok")  # type: ignore[arg-type]  # a method that is no text
    assert calls.snapshot() == {}
    assert calls.failures == 1
    assert calls.lines()[-1] == f"{github_calls.FAILURES_NAME} 1"


def _answer(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/slow":
        raise httpx.ReadTimeout("slow", request=request)
    if request.url.path == "/gone":
        raise httpx.ConnectError("gone", request=request)
    return httpx.Response(304 if request.headers.get("if-none-match") else 200)


class Closing(httpx.MockTransport):
    """A mock transport that records that it was closed."""

    closed = 0

    def close(self) -> None:
        self.closed += 1

    async def aclose(self) -> None:
        self.closed += 1


def test_the_sync_transport_counts_every_answer_and_every_failure(job: None) -> None:
    calls = Calls()
    inner = Closing(_answer)
    with httpx.Client(
        base_url="https://api.github.test",
        transport=github_calls.transport(github_calls.MERGE_WRITER, inner, calls=calls),
    ) as client:
        assert client.get("/repos/o/n/pulls/1").status_code == 200
        assert client.get("/repos/o/n/pulls/1", headers={"If-None-Match": '"e"'}).status_code == 304
        with pytest.raises(httpx.ReadTimeout):
            client.get("/slow")
        with pytest.raises(httpx.ConnectError):
            client.get("/gone")
    assert inner.closed == 1
    assert calls.snapshot() == {
        ("merge_writer", "job pulls.read", "GET /repos/{r}/pulls/*", "counted", "ok"): 1,
        ("merge_writer", "job pulls.read", "GET /repos/{r}/pulls/*", "not_modified", "not_modified"): 1,
        ("merge_writer", "job pulls.read", "GET /*", "no_answer", "timeout"): 1,
        ("merge_writer", "job pulls.read", "GET /*", "no_answer", "unreachable"): 1,
    }


def test_the_async_transport_counts_every_answer_and_every_failure(job: None) -> None:
    calls = Calls()
    inner = Closing(_answer)

    async def run() -> None:
        async with httpx.AsyncClient(
            base_url="https://api.github.test",
            transport=github_calls.async_transport(github_calls.READER, inner, calls=calls),
        ) as client:
            assert (await client.post("/graphql", json={"query": "q"})).status_code == 200
            with pytest.raises(httpx.ReadTimeout):
                await client.get("/slow")
            with pytest.raises(httpx.ConnectError):
                await client.get("/gone")

    asyncio.run(run())
    assert inner.closed == 1
    assert calls.snapshot() == {
        ("reader", "job pulls.read", "POST /graphql", "counted", "ok"): 1,
        ("reader", "job pulls.read", "GET /*", "no_answer", "timeout"): 1,
        ("reader", "job pulls.read", "GET /*", "no_answer", "unreachable"): 1,
    }


def test_without_a_transport_httpx_s_own_is_wrapped_and_counts_into_the_process_counter() -> None:
    sync = github_calls.transport(github_calls.INSTALLATION)
    assert isinstance(sync._inner, httpx.HTTPTransport)  # type: ignore[attr-defined]
    assert sync._calls is github_calls.CALLS  # type: ignore[attr-defined]
    sync.close()
    made = github_calls.async_transport(github_calls.RELEASE_FACTS)
    assert isinstance(made._inner, httpx.AsyncHTTPTransport)  # type: ignore[attr-defined]
    assert made._calls is github_calls.CALLS  # type: ignore[attr-defined]
    asyncio.run(made.aclose())


def test_an_unknown_exit_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown exit"):
        github_calls.transport("somewhere")
    with pytest.raises(ValueError, match="unknown exit"):
        github_calls.async_transport("somewhere")
