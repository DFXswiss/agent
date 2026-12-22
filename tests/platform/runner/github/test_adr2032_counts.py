"""U-RUN-github-counts (ADR-2032 package S0): the device side of the measurement.

- Every request GitHub answered is counted by its type of work and whether the owner of its repository has live
  webhooks (`quota.Meter.owners`, figure F11), in the runner's textfile.
- Every `GitHubClient` of `src/agent_runner` counts into a meter that a textfile shows: the daemon's (the session
  operations and the background rounds, `GitHubSettings.client`; the central builds, `buildrun.AppReads`) or the CI
  controller's own (`ci.github.AppGitHub.meter`, `agent_ci_github_requests_total`).

GitHub is `httpx.MockTransport`; no request leaves the test.
"""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_runner.central import buildrun
from agent_runner.ci import controller as ci_controller
from agent_runner.github import client as github_client
from agent_runner.github import quota
from agent_runner.github.client import GitHubClient, GitHubError, GitHubSettings, RateGate
from agent_runner.metrics import textfile

ROOT = Path(__file__).resolve().parents[4]
NOW = 1_800_000_000.0


@pytest.mark.parametrize(
    ("relative", "content", "owner"),
    [
        ("/repos/DFXswiss/agent/pulls/7", b"", "dfxswiss"),
        ("/graphql", json.dumps({"query": "q", "variables": {"owner": "Some-One", "name": "n"}}).encode(), "some-one"),
        ("/graphql", json.dumps({"query": "q", "variables": {"name": "n"}}).encode(), None),
        ("/graphql", json.dumps({"query": "q", "variables": {"owner": ""}}).encode(), None),
        ("/graphql", json.dumps({"query": "q", "variables": [1]}).encode(), None),
        ("/graphql", b"[1]", None),
        ("/graphql", b"{nope", None),
        ("/app/installations/1/access_tokens", b"{}", None),
    ],
)
def test_the_owner_of_a_request(relative: str, content: bytes, owner: str | None) -> None:
    assert quota.owner_of(relative, content) == owner


def test_an_owner_is_hooked_while_the_feed_names_its_webhooks_live() -> None:
    cache = quota.ResponseCache()
    cache.set_live(["dfxswiss"], NOW + 60)
    assert cache.hooked("DFXswiss", NOW) == "yes"
    assert cache.hooked("dfxswiss", NOW + 61) == "no"
    assert cache.hooked("someone", NOW) == "no"
    assert cache.hooked(None, NOW) == quota.UNKNOWN_OWNER


def _client(answer: Any, cache: quota.ResponseCache, meter: quota.Meter, *, fresh: bool = True) -> GitHubClient:
    async def sleep(_seconds: float) -> None:
        return None

    return GitHubClient(
        api_url="https://api.example",
        web_url="https://example",
        token="double-token",  # not a secret: the mock answers every token alike
        wall=lambda: NOW,
        sleep=sleep,
        gate=RateGate(),
        transport=httpx.MockTransport(answer),
        cache=cache,
        meter=meter,
        fresh=fresh,
    )


def test_every_answered_request_counts_by_its_owner_s_hook_and_a_304_or_no_answer_does_not() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/gone/n":
            raise httpx.ConnectError("gone", request=request)
        if request.headers.get("if-none-match"):
            return httpx.Response(304)
        return httpx.Response(200, json={"data": {}} if request.url.path == "/graphql" else {}, headers={"etag": '"e"'})

    cache, meter = quota.ResponseCache(), quota.Meter()
    cache.set_live(["hooked"], NOW + 60)

    async def run() -> None:
        async with _client(answer, cache, meter) as client:
            caller = quota.CALLER.set(("keeper", None))
            try:
                await client.request("GET", "/repos/hooked/n/pulls/1")
                await client.request("GET", "/repos/fork-owner/n/pulls/1")
                await client.graphql_read("query { x }", {"owner": "hooked", "name": "n"})
                await client.request("GET", "/user")
            finally:
                quota.CALLER.reset(caller)
            await client.request("GET", "/repos/hooked/n/branches/main")  # the type of work `other`
            with pytest.raises(GitHubError):
                await client.request("GET", "/repos/gone/n")

    asyncio.run(run())
    assert meter.owners == {("keeper", "yes"): 2, ("keeper", "no"): 1, ("keeper", "unknown"): 1, ("other", "yes"): 1}
    found = quota.sample(meter, {})
    assert found.owners == (("keeper", "no", 1), ("keeper", "unknown", 1), ("keeper", "yes", 2), ("other", "yes", 1))
    lines = textfile.render(textfile._github(SimpleNamespace(github=found)))  # type: ignore[arg-type]
    assert "# TYPE agent_runner_github_owner_requests_total counter" in lines
    assert 'agent_runner_github_owner_requests_total{type="keeper",hooked="no"} 1' in lines
    assert 'agent_runner_github_owner_requests_total{type="keeper",hooked="yes"} 2' in lines


def test_a_conditional_read_answered_not_modified_counts_no_owner() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.headers.get("if-none-match"):
            return httpx.Response(304)
        return httpx.Response(200, json={}, headers={"etag": '"e"'})

    cache, meter = quota.ResponseCache(), quota.Meter()

    async def run() -> None:
        async with _client(answer, cache, meter, fresh=False) as client:
            caller = quota.CALLER.set(("github.get_pull_request", None))
            try:
                await client.request("GET", "/repos/o/n/pulls/1")
                await client.request("GET", "/repos/o/n/pulls/1")  # asked again with its ETag: 304
            finally:
                quota.CALLER.reset(caller)

    asyncio.run(run())
    assert meter.calls[("github.get_pull_request", "GET /repos/{r}/pulls/*", "not_modified")] == 1
    assert meter.owners == {("github.get_pull_request", "no"): 1}


def _github_clients(tree: ast.AST) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "GitHubClient"
    ]


def test_every_github_client_of_the_runner_counts_into_a_meter_a_textfile_shows() -> None:
    """A `GitHubClient` without `meter=` counts into a meter of its own that nobody reads: the CI controller's and the
    central builds' requests were in no figure before ADR-2032 S0."""
    built: dict[str, list[str]] = {}
    for path in sorted((ROOT / "src" / "agent_runner").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for call in _github_clients(tree):
            names = [keyword.arg for keyword in call.keywords]
            built.setdefault(path.relative_to(ROOT).as_posix(), []).append("meter" if "meter" in names else "none")
    assert built == {
        "src/agent_runner/central/buildrun.py": ["meter"],
        "src/agent_runner/ci/github.py": ["meter"],
        "src/agent_runner/github/client.py": ["meter"],
    }


def test_the_central_builds_count_in_the_daemon_s_meter_as_their_own_type_of_work() -> None:
    settings = GitHubSettings(
        api_url="https://api.example", web_url="https://example", client_id=None, wall=lambda: NOW, sleep=asyncio.sleep
    )
    context = SimpleNamespace(**{github_client.ATTRIBUTE: settings})
    assert buildrun.meter_of(context) is settings.meter
    assert buildrun.meter_of(SimpleNamespace()) is None

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"commit": {"sha": "a" * 40}})

    reads = buildrun.AppReads(
        app_id=1, key=b"", transport=httpx.MockTransport(answer), wall=lambda: NOW, token="t", meter=settings.meter
    )
    assert asyncio.run(reads.head("o/n", "main")) == "a" * 40
    assert settings.meter.calls == {(buildrun.KIND, "GET /repos/{r}/branches/*", "counted"): 1}
    assert settings.meter.owners == {(buildrun.KIND, "no"): 1}
    assert quota.CALLER.get() == ("other", None)  # the type of work ends with the client


def test_the_ci_controller_writes_the_requests_of_its_meter() -> None:
    meter = quota.Meter()
    caller = quota.CALLER.set(("ci", "ci"))
    try:
        meter.count("GET /repos/{r}/pulls", "counted")
        meter.count("GET /repos/{r}/pulls", "counted")
        meter.count("GET /repos/{r}/pulls", "not_modified")
    finally:
        quota.CALLER.reset(caller)
    text = ci_controller.Metrics(requests=meter).render([], NOW)
    assert "# TYPE agent_ci_github_requests_total counter" in text
    assert 'agent_ci_github_requests_total{type="ci",endpoint="GET /repos/{r}/pulls",outcome="counted"} 2' in text
    assert 'agent_ci_github_requests_total{type="ci",endpoint="GET /repos/{r}/pulls",outcome="not_modified"} 1' in text
    assert "agent_ci_github_requests_total" not in ci_controller.Metrics().render([], NOW)
