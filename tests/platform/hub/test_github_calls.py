"""U-HUB-github-calls (ADR-2032 package S0): the hub's counter of its own requests to GitHub.

The counter is attached to clients that send to `httpx.MockTransport`, to a transport that fails and to a proxy of the
environment that refuses every connection; no request leaves the test. `test_github_calls_exits.py` proves that every
exit of the hub is built with the counter.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator

import httpx
import pytest

from agent_hub import github_calls
from agent_hub.github_calls import Calls, caller, counted, endpoint_of, failure_of, outcome_of, resource_of, status_of
from agent_hub.http import timing

JWT = "Bearer eyJhbGciOiJSUzI1NiJ9.eyJpc3MiOjF9.c2ln"  # the shape of the App's JWT, signed by nobody
TOKEN = "Bearer ghs_installation"  # the shape of an installation token, no credential
PROXY = "http://127.0.0.1:9"
"""A proxy that refuses every connection (port 9, discard, is closed on the test host)."""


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
        ("PUT", "/repos/o/n/pulls/7/update-branch", "PUT /repos/{r}/pulls/*/update-branch"),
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
    ("method", "path", "authorization", "resource"),
    [
        ("POST", "/app/installations/77/access_tokens", JWT, "app"),
        ("GET", "/app", JWT, "app"),
        ("GET", "/app/installations", JWT, "app"),
        ("GET", "/repos/o/n/installation", JWT, "app"),  # the App's JWT spends the App's own limit
        ("GET", "/api/v3/app", None, "app"),  # a path below /app is the App's, whatever it carries
        ("POST", "/graphql", TOKEN, "graphql"),
        ("post", "/api/v3/graphql", TOKEN, "graphql"),
        ("GET", "/graphql", TOKEN, "core"),
        ("GET", "/repos/o/n/pulls/1", TOKEN, "core"),
        ("GET", "/installation/repositories", "token ghs_x", "core"),
        ("GET", "/repos/o/n", None, "core"),
        ("GET", "/repos/o/n", "Bearer", "core"),
    ],
)
def test_the_resource_is_the_limit_github_counts_against(
    method: str, path: str, authorization: str | None, resource: str
) -> None:
    assert resource_of(method, path, authorization) == resource
    assert resource in github_calls.RESOURCES


@pytest.mark.parametrize(
    ("code", "headers", "status", "outcome"),
    [
        (200, {}, "ok", "counted"),
        (201, {}, "ok", "counted"),
        (302, {}, "ok", "counted"),
        (304, {}, "not_modified", "not_modified"),  # the only answer GitHub does not count
        (401, {}, "unauthorized", "counted"),
        (403, {"x-ratelimit-remaining": "0"}, "rate_limited", "refused"),  # GitHub does not deduct it
        (429, {"retry-after": "30"}, "rate_limited", "refused"),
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


def test_no_answer_is_a_timeout_unreachable_or_failed_and_not_known_as_counted() -> None:
    assert failure_of(httpx.ReadTimeout("slow")) == "timeout"
    assert failure_of(httpx.ConnectError("gone")) == "unreachable"
    assert failure_of(ValueError("odd")) == "failed"
    assert failure_of(asyncio.CancelledError()) == "timeout"  # the caller's asyncio.timeout ended the wait
    assert failure_of(KeyboardInterrupt()) == "failed"
    assert {outcome_of(status) for status in github_calls.NO_ANSWER_STATUSES} == {github_calls.NO_ANSWER}


def test_the_caller_is_the_work_of_the_context(job: None) -> None:
    assert caller() == "job pulls.read"
    token = timing.CURRENT.set(timing.Owner("GET", "/v1/orgs/{org}/pulls"))
    try:
        # a request of the Agent API never sends to GitHub (ADR-1191): if it did, the line names it
        assert caller() == "request GET /v1/orgs/{org}/pulls"
    finally:
        timing.CURRENT.reset(token)
    token = timing.CURRENT.set(timing.Owner("", "pulls", kind="signal"))
    try:
        assert caller() == "signal pulls"  # every kind of timing.OWNER_KINDS names itself
    finally:
        timing.CURRENT.reset(token)
    token = timing.CURRENT.set(None)
    try:
        assert caller() == github_calls.NO_CALLER
    finally:
        timing.CURRENT.reset(token)


def _request(method: str, path: str, authorization: str = TOKEN) -> httpx.Request:
    return httpx.Request(method, f"https://api.github.test{path}", headers={"Authorization": authorization})


def test_the_counter_writes_every_label_set_and_escapes_the_values(job: None) -> None:
    calls = Calls()
    calls.count(github_calls.READER, _request("POST", "/graphql"), "ok")
    calls.count(github_calls.READER, _request("POST", "/graphql"), "ok")
    token = timing.CURRENT.set(timing.Owner("", 'odd"name\\x\n', kind="task"))
    try:
        calls.count(github_calls.DFX_APP, _request("GET", "/app", JWT), "unauthorized")
    finally:
        timing.CURRENT.reset(token)
    assert calls.snapshot() == {
        ("reader", "none", "job pulls.read", "graphql", "POST /graphql", "counted", "ok"): 2,
        ("dfx_app", "none", 'task odd"name\\x\n', "app", "GET /app", "counted", "unauthorized"): 1,
    }
    lines = calls.lines()
    assert lines[:2] == [
        f"# HELP {github_calls.NAME} Requests the hub sent to GitHub, by exit, identity, caller, resource, endpoint,"
        " outcome (counted, not_modified, refused, no_answer) and status (ADR-2032 S0, ADR-1914).",
        f"# TYPE {github_calls.NAME} counter",
    ]
    assert lines[2:4] == [
        'agent_hub_github_requests_total{exit="dfx_app",identity="none",caller="task odd\\"name\\\\x\\n",'
        'resource="app",endpoint="GET /app",outcome="counted",status="unauthorized"} 1',
        'agent_hub_github_requests_total{exit="reader",identity="none",caller="job pulls.read",resource="graphql",'
        'endpoint="POST /graphql",outcome="counted",status="ok"} 2',
    ]
    assert lines[-1] == f"{github_calls.FAILURES_NAME} 0"


def test_a_request_counts_under_the_credential_its_client_names(job: None) -> None:
    """ADR-1914 section 2a and the owner's rule of 2026-12-22 (one counter per fact): the hub's capacity view takes its
    counted requests per credential from this counter (`counted_by_budget`), never from a count of its own."""
    calls = Calls()

    def named(method: str, path: str, identity: object, authorization: str = TOKEN) -> httpx.Request:
        request = _request(method, path, authorization)
        request.extensions[github_calls.IDENTITY] = identity
        return request

    calls.count(github_calls.READER, named("POST", "/graphql", "installation:31"), "ok")
    calls.count(github_calls.READER, named("GET", "/repos/o/n", "installation:31"), "not_modified")  # costs nothing
    calls.count(github_calls.READER, named("GET", "/repos/o/n", "installation:31"), "rate_limited")  # not deducted
    calls.count(github_calls.READER, named("POST", "/app/installations/31/access_tokens", "app:9", JWT), "ok")
    calls.count(github_calls.MERGE_WRITER, named("PUT", "/repos/o/n/pulls/1/merge", "installation:31"), "ok")
    calls.count(github_calls.MERGE_WRITER, named("PUT", "/repos/o/n/pulls/1/merge", "installation:31"), "ok")
    calls.count(github_calls.DFX_APP, named("GET", "/repos/o/n", "token ghs_secret"), "ok")  # out of form: none
    calls.count(github_calls.DFX_APP, _request("GET", "/repos/o/n"), "ok")  # named by no client: none
    assert calls.counted_by_budget() == {
        ("installation:31", "graphql", "reader"): 1,
        ("app:9", "app", "reader"): 1,
        ("installation:31", "core", "merge_writer"): 2,
    }
    assert ("dfx_app", "none", "job pulls.read", "core", "GET /repos/{r}", "counted", "ok") in calls.snapshot()
    assert 'identity="installation:31"' in "\n".join(calls.lines())
    assert github_calls.identified(None) == {}
    assert github_calls.identified("installation:31") == {github_calls.IDENTITY: "installation:31"}


def test_the_bound_holds_the_overflow_line_and_never_more(job: None) -> None:
    calls = Calls(max_keys=3)
    for path in ("/repos/o/n", "/repos/o/n", "/repos/o/n/pulls", "/repos/o/n/issues", "/user", "/repos/o/n"):
        calls.count(github_calls.READER, _request("GET", path), "ok")
    calls.count(github_calls.MERGE_WRITER, _request("GET", "/repos/o/n"), "timeout")
    assert calls.snapshot() == {
        ("reader", "none", "job pulls.read", "core", "GET /repos/{r}", "counted", "ok"): 3,
        ("reader", "none", "job pulls.read", "core", "GET /repos/{r}/pulls", "counted", "ok"): 1,
        github_calls.OVERFLOW_KEY: 3,
    }
    assert len(calls.snapshot()) == 3  # the stated bound, the overflow line included
    with pytest.raises(ValueError, match="at least"):
        Calls(max_keys=1)


def test_a_failure_of_the_counting_never_reaches_the_request() -> None:
    calls = Calls()
    calls.count(github_calls.READER, None, "ok")  # type: ignore[arg-type]  # no request at all
    assert calls.snapshot() == {}
    assert calls.failures == 1
    assert calls.lines()[-1] == f"{github_calls.FAILURES_NAME} 1"


def _answer(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/slow":
        raise httpx.ReadTimeout("slow", request=request)
    if request.url.path == "/gone":
        raise httpx.ConnectError("gone", request=request)
    if request.url.path == "/odd":
        raise ValueError("odd")
    return httpx.Response(304 if request.headers.get("if-none-match") else 200)


def test_a_sync_client_counts_every_answer_and_every_failure_as_no_answer(job: None) -> None:
    calls = Calls()
    plain = httpx.Client(
        base_url="https://api.github.test", transport=httpx.MockTransport(_answer), headers={"Authorization": TOKEN}
    )
    with counted(plain, github_calls.MERGE_WRITER, calls=calls) as client:
        assert client is plain  # the same client, built by httpx as before
        assert client.get("/repos/o/n/pulls/1").status_code == 200
        assert client.get("/repos/o/n/pulls/1", headers={"If-None-Match": '"e"'}).status_code == 304
        with client.stream("POST", "/graphql", json={"query": "q"}) as streamed:
            assert streamed.status_code == 200
        with pytest.raises(httpx.ReadTimeout):
            client.get("/slow")
        with pytest.raises(httpx.ConnectError):
            client.get("/gone")
        with pytest.raises(ValueError, match="odd"):
            client.get("/odd")
    assert calls.snapshot() == {
        ("merge_writer", "none", "job pulls.read", "core", "GET /repos/{r}/pulls/*", "counted", "ok"): 1,
        ("merge_writer", "none", "job pulls.read", "core", "GET /repos/{r}/pulls/*", "not_modified", "not_modified"): 1,
        ("merge_writer", "none", "job pulls.read", "graphql", "POST /graphql", "counted", "ok"): 1,
        ("merge_writer", "none", "job pulls.read", "core", "GET /*", "no_answer", "timeout"): 1,
        ("merge_writer", "none", "job pulls.read", "core", "GET /*", "no_answer", "unreachable"): 1,
        ("merge_writer", "none", "job pulls.read", "core", "GET /*", "no_answer", "failed"): 1,
    }


def test_an_async_client_counts_every_answer_and_every_failure_as_no_answer(job: None) -> None:
    calls = Calls()

    async def run() -> None:
        async with counted(
            httpx.AsyncClient(base_url="https://api.github.test", transport=httpx.MockTransport(_answer)),
            github_calls.READER,
            calls=calls,
        ) as client:
            answered = await client.post("/graphql", json={"query": "q"}, headers={"Authorization": TOKEN})
            assert answered.status_code == 200
            async with client.stream(
                "POST", "/app/installations/7/access_tokens", headers={"Authorization": JWT}
            ) as got:
                assert got.status_code == 200
            with pytest.raises(httpx.ReadTimeout):
                await client.get("/slow")
            with pytest.raises(httpx.ConnectError):
                await client.get("/gone")

    asyncio.run(run())
    assert calls.snapshot() == {
        ("reader", "none", "job pulls.read", "graphql", "POST /graphql", "counted", "ok"): 1,
        ("reader", "none", "job pulls.read", "app", "POST /app/installations/*/access_tokens", "counted", "ok"): 1,
        ("reader", "none", "job pulls.read", "core", "GET /*", "no_answer", "timeout"): 1,
        ("reader", "none", "job pulls.read", "core", "GET /*", "no_answer", "unreachable"): 1,
    }


def _routes(client: httpx.Client | httpx.AsyncClient) -> list[tuple[str, str, str | None]]:
    """What the client sends each kind of address through: the transport's type and the proxy it goes to."""
    found = []
    for url in ("https://api.github.com/graphql", "http://api.github.com/x", "https://elsewhere.test/"):
        chosen = client._transport_for_url(httpx.URL(url))
        proxy = getattr(getattr(chosen, "_pool", None), "_proxy_url", None)
        found.append((url, type(chosen).__name__, None if proxy is None else str(httpx.URL(str(proxy)))))
    return found


def _settings(client: httpx.Client | httpx.AsyncClient) -> tuple[object, ...]:
    return (
        client.timeout,
        client.follow_redirects,
        client.trust_env,
        dict(client.headers),
        str(client.base_url),
        sorted(pattern.pattern for pattern in client._mounts),
    )


def test_the_counter_leaves_the_route_through_the_environment_s_proxy_as_httpx_builds_it(
    job: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #2065: a counted client goes through `HTTPS_PROXY` exactly like a plain one - the same mounts, the
    same proxy transports, the same failure at the proxy - and the failure counts `no_answer`."""
    monkeypatch.setenv("HTTPS_PROXY", PROXY)
    monkeypatch.setenv("HTTP_PROXY", PROXY)
    monkeypatch.setenv("NO_PROXY", "elsewhere.test")
    calls = Calls()
    plain = httpx.Client(base_url="https://api.github.com", timeout=2.0, follow_redirects=False)
    measured = counted(
        httpx.Client(base_url="https://api.github.com", timeout=2.0, follow_redirects=False),
        github_calls.DFX_APP,
        calls=calls,
    )
    assert _routes(measured) == _routes(plain)
    assert [proxy is not None for _url, _kind, proxy in _routes(plain)] == [True, True, False]  # the proxy holds
    assert _settings(measured) == _settings(plain)
    failures = []
    for client in (plain, measured):
        with pytest.raises(httpx.TransportError) as refused:
            client.get("/graphql")
        failures.append(type(refused.value))
        client.close()
    assert failures[0] is failures[1]  # both failed at the refusing proxy, neither went past it
    assert calls.snapshot() == {
        ("dfx_app", "none", "job pulls.read", "core", "GET /graphql", "no_answer", "unreachable"): 1
    }

    async def asynchronous() -> None:
        plain_async = httpx.AsyncClient(timeout=2.0)
        measured_async = counted(httpx.AsyncClient(timeout=2.0), github_calls.READER, calls=calls)
        assert _routes(measured_async) == _routes(plain_async)
        assert _settings(measured_async) == _settings(plain_async)
        with pytest.raises(httpx.TransportError):
            await measured_async.get("https://api.github.com/repos/o/n")
        await plain_async.aclose()
        await measured_async.aclose()

    asyncio.run(asynchronous())
    assert (
        calls.snapshot()[("reader", "none", "job pulls.read", "core", "GET /repos/{r}", "no_answer", "unreachable")]
        == 1
    )


def test_only_a_known_exit_is_counted() -> None:
    with pytest.raises(ValueError, match="unknown exit"):
        counted(httpx.Client(), "somewhere")


class Slow(httpx.AsyncBaseTransport):
    """An answer after one second (Review 1 of #2065, second pass)."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(1.0)
        return httpx.Response(200)


def test_a_request_the_caller_s_asyncio_timeout_ends_counts_once_as_no_answer(job: None) -> None:
    """E1 sends inside `asyncio.timeout`: when it fires while `send` waits, the request left and GitHub may have
    counted it - it counts once as `no_answer`, and the caller still gets its `TimeoutError`."""
    calls = Calls()

    async def run() -> None:
        async with counted(httpx.AsyncClient(transport=Slow()), github_calls.READER, calls=calls) as client:
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(0.1):
                    await client.post("https://api.github.test/graphql", headers={"Authorization": TOKEN})

    asyncio.run(run())
    assert calls.snapshot() == {
        ("reader", "none", "job pulls.read", "graphql", "POST /graphql", "no_answer", "timeout"): 1
    }


def test_a_task_cancelled_from_outside_during_send_is_counted_and_the_cancellation_goes_on(job: None) -> None:
    calls = Calls()

    async def run() -> None:
        async with counted(httpx.AsyncClient(transport=Slow()), github_calls.DFX_APP, calls=calls) as client:
            task = asyncio.create_task(client.get("https://api.github.test/repos/o/n"))
            await asyncio.sleep(0.1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert task.cancelled()

    asyncio.run(run())
    assert calls.snapshot() == {
        ("dfx_app", "none", "job pulls.read", "core", "GET /repos/{r}", "no_answer", "timeout"): 1
    }


class Interrupted(httpx.BaseTransport):
    """A send that a `KeyboardInterrupt` ends, a `BaseException` that is no `Exception`."""

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        raise KeyboardInterrupt


def test_a_sync_send_ended_by_a_base_exception_is_counted_and_the_very_same_exception_goes_on(job: None) -> None:
    calls = Calls()
    client = counted(httpx.Client(transport=Interrupted()), github_calls.MERGE_WRITER, calls=calls)
    with client, pytest.raises(KeyboardInterrupt) as raised:
        client.get("https://api.github.test/repos/o/n/pulls/7")
    assert type(raised.value) is KeyboardInterrupt
    assert calls.snapshot() == {
        ("merge_writer", "none", "job pulls.read", "core", "GET /repos/{r}/pulls/*", "no_answer", "failed"): 1
    }


def test_a_rate_limit_refusal_is_no_counted_request(job: None) -> None:
    """Review 2 of #2065: GitHub does not deduct a request it refuses for its limit, so `outcome="counted"` stays what
    the hub spent."""
    calls = Calls()
    limited = httpx.Response(403, headers={"x-ratelimit-remaining": "0"})
    with counted(
        httpx.Client(transport=httpx.MockTransport(lambda _r: limited)), github_calls.READER, calls=calls
    ) as c:
        assert c.post("https://api.github.test/graphql", headers={"Authorization": TOKEN}).status_code == 403
    assert calls.snapshot() == {
        ("reader", "none", "job pulls.read", "graphql", "POST /graphql", "refused", "rate_limited"): 1
    }
