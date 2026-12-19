"""U-HUB-containment (ADR-1778): DEV and STG never reach a real DFX repository.

Every fixture is synthetic and nothing leaves the process: GitHub is a recording `httpx.MockTransport` that fails the
test if anything is sent where nothing may be sent, the App key is generated here, and the credential provider is a
fake that records every ask. Per guarded path: DEV and STG (and `local`) make no call and load no credential even with
the credential variables set; PRD still uses the path. The guard itself is a constant check: no pool, no statement.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub import cli, containment
from agent_hub.config import GITHUB_CREDENTIAL_VARIABLES, load_config
from agent_hub.features import MERGE_EXECUTOR, Switches
from agent_hub.merging import executor as merging_executor
from agent_hub.merging import jobs as merging_jobs
from agent_hub.merging import policy
from agent_hub.merging.github_writer import AppWriter, WriterError
from agent_hub.merging.policy import Pinned
from agent_hub.prflow.live import GitHubWriter, Write, WriteRefused
from agent_hub.pulls import github_app
from agent_hub.pulls.github_app import AppCredentials, GitHubApp, GitHubAppError
from tests.platform.hub.conftest import hub_environ

ENVIRONMENTS = {
    "dev": "https://dev-agent.example.com",
    "stg": "https://stg-agent.example.com",
    "prd": "https://agent.example.com",
    "local": "http://localhost:8788",
}
"""A public URL of a hub per environment (ADR-758 section 1), every one synthetic."""
CONTAINED = ("dev", "stg", "local")
NOW = 1_800_000_000.0
QUERY = "query { rateLimit { remaining resetAt } viewer { login } }"
REQUEST = Pinned(
    id="r",
    org="o",
    repo="invented-org/invented-core",
    number=7,
    base="develop",
    head_sha="b" * 40,
    policy_version="v",
    attempts=0,
)


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="module")
def key_b64(key: rsa.RSAPrivateKey) -> str:
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()
    )
    return base64.b64encode(pem).decode()


class Recorder:
    """A fake GitHub that records every request; `answer` plays GitHub only where a test allows it."""

    def __init__(self, answer: Any = None) -> None:
        self.seen: list[httpx.Request] = []
        self.answer = answer

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        if self.answer is None:
            raise AssertionError(f"a request left the hub: {request.method} {request.url.host}")
        found: httpx.Response = self.answer(request)
        return found

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


class Tokens:
    """A fake of the shared credential provider (`merging.policy.TokenSource`): records every ask."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def token(self, repo: str, permissions: Mapping[str, str]) -> str:
        self.asked.append(repo)
        return "invented-token"

    def drop(self, repo: str, permissions: Mapping[str, str], token: str) -> None:
        self.asked.append(f"drop:{repo}")


def _context(environment: str, **extra: Any) -> SimpleNamespace:
    """A job's context without a pool: a guarded path that reached the database would fail on it."""
    config = SimpleNamespace(features=Switches(environment, frozenset({MERGE_EXECUTOR})), **extra)
    return SimpleNamespace(config=config, clock=lambda: None)


# --- the guard -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("environment", "allowed"), [("prd", True), ("dev", False), ("stg", False), ("local", False)])
def test_only_prd_reaches_the_real_github(environment: str, allowed: bool) -> None:
    assert containment.real_github_allowed(environment) is allowed
    assert containment.allowed(_context(environment)) is allowed


def test_a_context_without_an_environment_is_refused() -> None:
    assert containment.real_github_allowed(None) is False
    assert containment.allowed(SimpleNamespace()) is False
    assert containment.allowed(SimpleNamespace(config=SimpleNamespace())) is False


@pytest.mark.parametrize(
    ("url", "real"),
    [
        ("https://api.github.com/graphql", True),
        ("https://github.com/invented-org/invented-core.git", True),
        ("https://codeload.github.com/invented-org/invented-core/tar.gz/x", True),
        ("https://uploads.github.com/x", True),
        ("https://objects.githubusercontent.com/x", True),
        ("https://API.GitHub.com./x", True),
        ("https://api.github.test/graphql", False),
        ("http://127.0.0.1:9/codeload/x", False),
        ("https://github.com.invented.test/x", False),
        ("https://notgithub.com/x", False),
    ],
)
def test_the_real_hosts(url: str, real: bool) -> None:
    assert containment.real_host(url) is real


@pytest.mark.parametrize("environment", [*CONTAINED, None])
def test_the_check_refuses_a_real_host_outside_prd_with_a_named_error(environment: str | None) -> None:
    for url in ("https://api.github.com/x", "https://github.com/x", "https://codeload.github.com/x"):
        with pytest.raises(containment.RealGitHubRefused) as refused:
            containment.check(environment, url)
        assert refused.value.code == containment.REFUSED == "real_github_refused"
        assert "ADR-1778" in str(refused.value)
        assert "github.com" not in str(refused.value)
    containment.check(environment, "https://api.github.test/x")  # a fixture's host passes
    containment.check("prd", "https://api.github.com/x")


# --- the configuration and the start -------------------------------------------------------------------------------


@pytest.mark.parametrize("environment", ["dev", "stg"])
@pytest.mark.parametrize("valid", [True, False])
def test_outside_prd_the_credential_is_never_loaded_and_the_hub_starts(
    environment: str, valid: bool, key_b64: str
) -> None:
    """With every credential variable set - well-formed or not - a DEV or STG hub starts, holds no credential and names
    the ignored variables, never a value."""
    values = (
        {
            "AGENT_HUB_GITHUB_APP_ID": "424242",
            "AGENT_HUB_GITHUB_APP_INSTALLATION_ID": "555333",
            "AGENT_HUB_GITHUB_APP_KEY": key_b64,
        }
        if valid
        else {"AGENT_HUB_GITHUB_APP_ID": "x", "AGENT_HUB_GITHUB_APP_KEY": "not-a-key"}
    )
    config = load_config(hub_environ(None, AGENT_HUB_PUBLIC_URL=ENVIRONMENTS[environment], **values))
    assert config.features.environment == environment
    assert config.github_app is None
    assert config.github_ignored == tuple(name for name in GITHUB_CREDENTIAL_VARIABLES if name in values)
    line = containment.start_line(environment, config.github_ignored)
    assert line is not None
    assert f"environment={environment}" in line
    assert "github.disabled" in line
    for value in values.values():
        assert value not in line


def test_prd_still_loads_the_credential(key_b64: str) -> None:
    config = load_config(
        hub_environ(
            None,
            AGENT_HUB_PUBLIC_URL=ENVIRONMENTS["prd"],
            AGENT_HUB_GITHUB_APP_ID="42",
            AGENT_HUB_GITHUB_APP_INSTALLATION_ID="77",
            AGENT_HUB_GITHUB_APP_KEY=key_b64,
        )
    )
    assert config.github_app is not None
    assert config.github_ignored == ()
    assert containment.start_line("prd", ()) is None


@pytest.mark.parametrize("environment", ["dev", "stg", "prd"])
def test_the_start_writes_one_line_outside_prd(
    environment: str, key_b64: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    environ = hub_environ(
        None,
        AGENT_HUB_PUBLIC_URL=ENVIRONMENTS[environment],
        AGENT_HUB_GITHUB_APP_ID="42",
        AGENT_HUB_GITHUB_APP_INSTALLATION_ID="77",
        AGENT_HUB_GITHUB_APP_KEY=key_b64,
    )
    monkeypatch.setattr(cli, "load_config", lambda _environ: load_config(environ))
    served: list[Any] = []

    def serve(config: Any) -> int:
        served.append(config)
        return 0

    monkeypatch.setattr(cli, "serve", serve)
    assert cli.serve_command(argparse.Namespace()) == 0
    lines = [line for line in capsys.readouterr().err.splitlines() if "github.disabled" in line]
    if environment == "prd":
        assert lines == []
        assert served[0].github_app is not None
    else:
        assert lines == [
            f"agent-hub: github.disabled environment={environment} reason=adr_1778"
            " ignored=AGENT_HUB_GITHUB_APP_ID,AGENT_HUB_GITHUB_APP_INSTALLATION_ID,AGENT_HUB_GITHUB_APP_KEY"
        ]
        assert served[0].github_app is None
        assert key_b64[:40] not in lines[0]


# --- the hub's App client (reader, auto-merge facts, coordinator reads, central builds, glance) ----------------------


@pytest.mark.parametrize("environment", [*CONTAINED, None])
def test_the_app_client_sends_nothing_to_github_outside_prd(environment: str | None, key: rsa.RSAPrivateKey) -> None:
    github = Recorder()
    app = GitHubApp(
        AppCredentials(42, 77, key), transport=github.transport(), clock=lambda: NOW, environment=environment
    )
    for call in (lambda: app.graphql(QUERY), lambda: app.rest("/repos/invented-org/invented-core"), app.token):
        with pytest.raises(GitHubAppError) as refused:
            asyncio.run(call())
        assert refused.value.code == containment.REFUSED
    assert github.seen == []


def test_the_app_client_still_reads_in_prd(key: rsa.RSAPrivateKey) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_tokens"):
            return httpx.Response(201, json={"token": "ghs_invented", "expires_at": "2027-01-15T09:00:00Z"})
        return httpx.Response(200, json={"data": {"rateLimit": {"remaining": 4990, "resetAt": "2027-01-15T09:00:00Z"}}})

    github = Recorder(answer)
    app = GitHubApp(AppCredentials(42, 77, key), transport=github.transport(), clock=lambda: NOW, environment="prd")
    asyncio.run(app.graphql(QUERY))
    assert [request.url.host for request in github.seen] == ["api.github.com", "api.github.com"]


@pytest.mark.parametrize("environment", CONTAINED)
def test_no_job_gets_an_app_client_outside_prd(environment: str, key: rsa.RSAPrivateKey, key_b64: str) -> None:
    """`client_of`, which the pull reader, the central builds' head reads and the glance's stage checks take their
    client from (and with the reader the facts of auto-merge, the merge assessment's inputs and the coordinator's
    carry-over, scope, check triage and base-merge overlap): none outside `prd`, even with credentials in place."""
    credentials = AppCredentials(42, 77, key)
    assert github_app.client_of(_context(environment, github_app=credentials)) is None
    assert isinstance(github_app.client_of(_context("prd", github_app=credentials)), GitHubApp)
    environ = {
        "AGENT_HUB_GITHUB_APP_ID": "42",
        "AGENT_HUB_GITHUB_APP_INSTALLATION_ID": "77",
        "AGENT_HUB_GITHUB_APP_KEY": key_b64,
    }
    assert github_app.from_environ(environ, environment=environment) is None
    assert github_app.from_environ(environ) is None  # no environment named: fail closed
    assert github_app.from_environ({"AGENT_HUB_GITHUB_APP_ID": "x"}, environment=environment) is None  # never read


# --- the merge executor's writer -------------------------------------------------------------------------------------


@pytest.mark.parametrize("environment", [*CONTAINED, None])
def test_the_merge_writer_asks_no_token_and_sends_nothing_outside_prd(environment: str | None) -> None:
    github, tokens = Recorder(), Tokens()
    writer = AppWriter(tokens, transport=github.transport(), environment=environment)
    assert writer.available() is False
    for call in (
        lambda: writer.merge(REQUEST, "squash"),
        lambda: writer.merged_at(REQUEST),
        lambda: writer.queued(REQUEST),
    ):
        with pytest.raises(WriterError) as refused:
            call()
        assert refused.value.code == containment.REFUSED
    assert writer.dequeue(REQUEST) is False  # unknown: the executor keeps the request, nothing was sent
    assert (github.seen, tokens.asked) == ([], [])


def test_the_merge_writer_still_merges_in_prd() -> None:
    github = Recorder(lambda request: httpx.Response(200, json={"merged": True, "sha": "c" * 40}))
    tokens = Tokens()
    written = AppWriter(tokens, transport=github.transport(), environment="prd").merge(REQUEST, "squash")
    assert (written.outcome, len(github.seen), len(tokens.asked)) == ("merged", 1, 2)


@pytest.mark.parametrize("environment", CONTAINED)
def test_the_merge_job_never_asks_the_provider_outside_prd(environment: str, monkeypatch: pytest.MonkeyPatch) -> None:
    tokens = Tokens()
    context = _context(environment)
    context.github_tokens = tokens
    monkeypatch.setattr(merging_jobs._Wired, "done", False)
    monkeypatch.setattr(merging_executor, "run_pass", lambda *_: pytest.fail("the executor ran"))
    assert merging_jobs.tokens_of(context) is None
    assert merging_jobs.wire(context) is False
    assert merging_jobs.execute(context) == 0
    assert tokens.asked == []


def test_the_merge_job_wires_the_provider_in_prd(monkeypatch: pytest.MonkeyPatch) -> None:
    tokens = Tokens()
    context = _context("prd")
    context.github_tokens = tokens
    try:
        assert merging_jobs.tokens_of(context) is tokens
        assert merging_jobs.wire(context) is True
        assert policy.writer().available() is True
    finally:
        policy.configure()


# --- the orchestration's live writer ---------------------------------------------------------------------------------


@pytest.mark.parametrize("environment", [*CONTAINED, None])
def test_the_live_writer_makes_no_call_outside_prd(environment: str | None) -> None:
    made: list[str] = []

    def call(method: str, path: str, body: Mapping[str, Any] | None) -> tuple[int, Any]:
        made.append(path)
        return 201, {}

    writer = GitHubWriter(call, {"invented-org/invented-core": ["pr-check.yml"]}, environment=environment)
    assert writer.available() is False
    for kind in ("status", "ready", "draft_hold", "ci_dispatch", "ci_rerun", "ci_cancel"):
        with pytest.raises(WriteRefused) as refused:
            writer.write(Write("invented-org/invented-core", 7, "feature", "b" * 40, kind, {"description": "x"}))
        assert refused.value.code == containment.REFUSED
    assert made == []
    prd = GitHubWriter(call, {}, environment="prd")
    prd.write(Write("invented-org/invented-core", 7, "feature", "b" * 40, "status", {"description": "x"}))
    assert made == [f"/repos/invented-org/invented-core/statuses/{'b' * 40}"]


def test_the_guard_costs_no_statement() -> None:
    """ADR-1191: the guard reads only the configuration in memory; a context whose pool fails on any use is enough."""

    class NoPool:
        def __getattr__(self, name: str) -> Any:
            raise AssertionError("the guard touched the pool")

    for environment in ENVIRONMENTS:
        context = _context(environment)
        context.pool = NoPool()
        containment.allowed(context)
        github_app.client_of(context)
        merging_jobs.tokens_of(context)
