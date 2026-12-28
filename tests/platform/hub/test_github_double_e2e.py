"""A DEV or STG organization's installation on the GitHub double, end to end (ADR-1778 section 5).

The networked GitHub double (`agent_doubles.github`, a real HTTP server on the loopback) is seeded by
`agent_doubles.github.hubseed` with an App whose key the test generates, installed for the invented account
`synthetic-org` on `synthetic-org/alpha` and `synthetic-org/beta`. The hub's configuration names that installation for
the invented organization `ORG_A`, whose own core list holds only `alpha`, and `AGENT_HUB_GITHUB_API_URL` the double.
The same code then reads with the pull reader and merges with the executor's writer on the organization's own token
source, in DEV, STG, PRD and local alike; every request of the hub went to the double's address and nowhere else.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterator
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import httpx
import psycopg
import pytest
from cryptography.hazmat.primitives import serialization

from agent_core.record.connection import parse_connection_string
from agent_doubles.github import hubseed
from agent_doubles.github.server import GitHubDouble
from agent_hub import github_access
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import open_pool
from agent_hub.features import MERGE_EXECUTOR, Switches
from agent_hub.merging import jobs, policy
from agent_hub.merging.github_writer import AppWriter
from agent_hub.merging.policy import Pinned
from agent_hub.pulls import core_repos, reader, sync
from agent_hub.pulls.core_repos import CoreRepo
from agent_hub.pulls.github_app import READ_PERMISSIONS
from agent_hub.stream.publish import MemoryPublisher, set_publisher
from tests.platform.hub import installation
from tests.platform.hub.conftest import FixedClock, HubDatabase
from tests.platform.hub.installation import ORG_A, ORG_B
from tests.platform.runner.credentials.kit import github_port

ALPHA = CoreRepo("synthetic-org/alpha", None, ("develop", "main"), ())
_PORTS = itertools.count()


@pytest.fixture
def pool(migrated_db: HubDatabase) -> Iterator[Any]:
    opened = open_pool(parse_connection_string(migrated_db.writer_url), min_size=1, max_size=2)
    try:
        yield opened
    finally:
        opened.close()


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The core list as inventory, a frame publisher, the executor's seams fail-closed before and after."""
    monkeypatch.setattr(core_repos, "load", lambda path=core_repos.PATH: (ALPHA,))
    previous = set_publisher(MemoryPublisher())
    policy.configure()
    jobs._Wired.done, jobs._Wired.scope = False, None
    yield
    policy.configure()
    jobs._Wired.done, jobs._Wired.scope = False, None
    set_publisher(previous)


@pytest.fixture
def hosts(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The host and port of every HTTP request the hub's clients sent (sync and async)."""
    seen: list[str] = []
    sync_send, async_send = httpx.HTTPTransport.handle_request, httpx.AsyncHTTPTransport.handle_async_request

    def handle(self: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.url.host}:{request.url.port}")
        return sync_send(self, request)

    async def handle_async(self: httpx.AsyncHTTPTransport, request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.url.host}:{request.url.port}")
        return await async_send(self, request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle_async)
    return seen


def _double(**permissions: str) -> GitHubDouble:
    public = (
        installation.key()
        .public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode("ascii")
    )
    seed = hubseed.world(public, account="synthetic-org", repos=["synthetic-org/alpha", "synthetic-org/beta"])
    for found in (*seed["apps"], *seed["installations"]):
        found["permissions"].update(permissions)
    double = GitHubDouble(port=github_port(next(_PORTS))).start()
    double.seed(seed)
    return double


def _context(pool: Any, environment: str, url: str, *, writer: bool = True) -> SimpleNamespace:
    features = Switches(environment, frozenset({MERGE_EXECUTOR}))
    config = installation.config(features, github_api_url=url, github_writer=writer)
    return SimpleNamespace(pool=pool, clock=FixedClock(), config=config)


def _list(writer: psycopg.Connection[Any], org: str, clock: FixedClock) -> None:
    with writer.transaction():
        sync.write_list(writer, org, (ALPHA,), {}, clock() - timedelta(seconds=1))


def _pinned(org: str, repo: str, head: str, workflows: bool | None) -> Pinned:
    # the double's pull request changes no workflow file (ADR-1759 section 3): with that fact kept (`False`) the writer
    # asks only for `merge`; with no fact (`None`) it asks for `merge.workflows` first, the double's installation lacks
    # it and refuses it with GitHub's `422` (`not_granted`), and `merge` writes, so GitHub's own answer decides
    return Pinned(
        id=str(uuid7()),
        repo=repo,
        number=1,
        base="develop",
        head_sha=head,
        policy_version="v",
        attempts=0,
        org=org,
        workflows=workflows,
    )


def _asked_workflows(double: GitHubDouble) -> list[int]:
    """The answers of the double to every token exchange that asked for the permission `workflows`."""
    return [
        record["status"]
        for record in double.journal.records()
        if record["path"].endswith("/access_tokens")
        and "workflows" in ((record.get("body") or {}).get("permissions") or {})
    ]


@pytest.mark.parametrize("workflows", [False, None])
@pytest.mark.parametrize("environment", ["dev", "stg", "prd", "local"])
def test_an_organization_reads_and_merges_its_synthetic_repositories_on_the_double(
    writer: psycopg.Connection[Any], pool: Any, hosts: list[str], environment: str, workflows: bool | None
) -> None:
    double = _double()
    try:
        context = _context(pool, environment, double.url)
        _list(writer, ORG_A, context.clock)
        _list(writer, ORG_B, context.clock)  # B lists A's repository; B holds no installation on this hub
        found = reader.Reader(github_access.client_of(context), github_access.scope_of(context))
        found.run(context)
        rows = writer.execute(
            "SELECT r.org_id::text, r.reader, count(p.id) FROM hub.core_repo r LEFT JOIN hub.core_pull p"
            " ON p.repo_id = r.id WHERE r.unlisted_at IS NULL GROUP BY r.org_id, r.reader ORDER BY 1"
        ).fetchall()
        assert sorted(tuple(row) for row in rows) == sorted([(ORG_A, "ok", 1), (ORG_B, "not_configured", 0)])
        head = writer.execute("SELECT head_sha FROM hub.core_pull WHERE org_id = %s", (ORG_A,)).fetchone()
        assert head is not None
        # the reader read with a token of exactly the reads, never the installation's own permissions, although this
        # installation may write (`writer=yes`)
        granted = [dict(token.permissions or {}) for token in double.world.tokens.values()]
        assert dict(READ_PERMISSIONS) in granted
        assert all(found.get("contents") != "write" for found in granted)

        # the scope came from GitHub's word on the installation (alpha and beta) and A's list (alpha)
        scope = github_access.scope_of(context)
        assert scope is not None
        assert scope.repos == frozenset({"synthetic-org/alpha"})
        # the executor's writer on the organization's own installation (no shared provider, the record's writer=yes)
        assert jobs.tokens_of(context) is None
        assert jobs.wire(context) is True
        merger = policy.writer()
        assert isinstance(merger, AppWriter)
        for org, repo in ((ORG_B, "synthetic-org/alpha"), (ORG_A, "synthetic-org/beta")):
            refused = merger.merge(_pinned(org, repo, head[0], workflows), "merge")
            assert (refused.outcome, refused.code) == ("refused", "not_found")
        written = merger.merge(_pinned(ORG_A, "synthetic-org/alpha", head[0], workflows), "merge")
        assert written.outcome == "merged"
        # no token of `workflows` was ever given: the installation lacks it, and the merge went through with `merge`
        assert all("workflows" not in (token.permissions or {}) for token in double.world.tokens.values())
        # a kept fact `False` never asks for it; no fact asks once and takes GitHub's `422` as the installation's word
        assert _asked_workflows(double) == ([] if workflows is False else [422])
        pull = double.world.repos["synthetic-org/alpha"].pulls[1]
        assert pull.merged_at is not None
        assert double.world.repos["synthetic-org/beta"].pulls[1].merged_at is None
        merger.close()
    finally:
        github_access.reset()  # closes the installation's connections before the double stops
        double.stop()
    served = urlsplit(double.url)
    assert hosts
    assert set(hosts) == {f"{served.hostname}:{served.port}"}


def test_an_installation_that_may_write_wires_no_writer_without_the_record_s_decision(
    pool: Any, hosts: list[str]
) -> None:
    """The App's permissions decide nothing: an installation with contents and pull requests at write wires no
    executor writer unless its provisioning record says `writer=yes`; and with a shared provider in place the
    installation is never the token source (one way to a token). Nothing is asked of GitHub for it."""
    double = _double()
    try:
        context = _context(pool, "prd", double.url, writer=False)
        assert jobs.wire(context) is False
        assert isinstance(policy.writer(), policy.Unconfigured)
        # the shared provider is the configured path but no provider (develop's `tokens_of`): the record's
        # `writer=yes` does not put the organization's installation in its place - nothing is wired
        broken = _context(pool, "prd", double.url, writer=True)
        broken.github_tokens = {"synthetic-org/alpha": "t"}
        assert jobs.wire(broken) is False
        assert isinstance(policy.writer(), policy.Unconfigured)
        provider = SimpleNamespace(
            ready=lambda: True,
            organizations=frozenset,
            token=lambda repo, permissions, *, org: "t",
            drop=lambda repo, permissions, token, *, org: None,
            installed=frozenset,
        )
        shared = _context(pool, "prd", double.url, writer=True)
        shared.github_tokens = provider
        assert jobs.wire(shared) is True
        merger = policy.writer()
        assert isinstance(merger, AppWriter)
        assert merger._tokens is provider
        merger.close()
    finally:
        github_access.reset()  # closes the installation's connections before the double stops
        double.stop()
    assert hosts == []
