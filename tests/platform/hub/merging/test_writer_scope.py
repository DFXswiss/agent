"""The merge writer's scope is that of the installation that acts (ADR-1778, the owner's decision of 2026-12-19).

With the shared provider of the one App of DFX Agent (ADR-1759, `HubTokens`) the executor's writer is wired from the
provider alone: nothing of the reader App (`AGENT_HUB_GITHUB_APP_*`, its provisioning record,
`AGENT_HUB_GITHUB_API_URL`) is needed. Its scope is what the installation the organization chose reaches, as GitHub
reports it to the provider, intersected with what the organization lists; the reader App's installation, where a hub
has one, neither widens nor narrows it. GitHub is the inert double of `tests/platform/hub/dfx_app/support.py`; the
organization and its repositories are synthetic.
"""

from __future__ import annotations

import functools
from collections.abc import Iterator
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_core.record.connection import parse_connection_string
from agent_hub import github_access
from agent_hub.db.pool import open_pool
from agent_hub.dfx_app.tokens import HubTokens
from agent_hub.features import MERGE_EXECUTOR, Switches
from agent_hub.merging import basetake, executor, jobs, mergecheck, policy
from agent_hub.merging.github_writer import AppWriter, WriterError
from agent_hub.merging.policy import Pinned
from agent_hub.pulls import sync
from agent_hub.pulls.core_repos import CoreRepo
from tests.platform.hub import installation
from tests.platform.hub.conftest import FixedClock, HubDatabase
from tests.platform.hub.dfx_app.support import HEAD, OTHER_TENANT, TENANT, GitHub, provider

MERGED = "c" * 40
LISTED = ("DFXswiss/agent", "DFXswiss/app", "DFXswiss/listed-only")
"""What the synthetic organization lists: two repositories its chosen installation reaches and one it does not."""


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def pool(migrated_db: HubDatabase) -> Iterator[Any]:
    opened = open_pool(parse_connection_string(migrated_db.writer_url), min_size=1, max_size=2)
    try:
        yield opened
    finally:
        opened.close()


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> Iterator[GitHub]:
    """The double, with the wired writer sending to it; the process's reader installation forgotten after the test."""
    double = GitHub()
    for repo in ("agent", "app"):
        double.answers[("PUT", f"/repos/DFXswiss/{repo}/pulls/7/merge")] = (200, {"merged": True, "sha": MERGED}, {})
    monkeypatch.setattr(jobs, "AppWriter", functools.partial(AppWriter, transport=httpx.MockTransport(double.handler)))
    monkeypatch.setattr(executor, "run_pass", lambda pool, clock: 0)  # the writer is called by the test itself
    yield double
    github_access.reset()


def _listed(writer: psycopg.Connection[Any], clock: FixedClock) -> None:
    repos = tuple(CoreRepo(name, None, ("develop", "main")) for name in LISTED)
    with writer.transaction():
        sync.write_list(writer, TENANT, repos, {}, clock() - timedelta(seconds=1))


def _context(pool: Any, github: GitHub, key: rsa.RSAPrivateKey, *, reader: bool) -> SimpleNamespace:
    made = provider(github, key)
    made.verify()
    features = Switches("prd", frozenset({MERGE_EXECUTOR}))
    if reader:  # a hub that also holds the reader App's installation of the organization, without `writer=yes`
        config = installation.config(features, org=TENANT)
    else:  # no `AGENT_HUB_GITHUB_APP_*`, no provisioning record, no `AGENT_HUB_GITHUB_API_URL`
        config = SimpleNamespace(features=features, github_app=None, core_repos_org=TENANT, github_api_url=None)
    return SimpleNamespace(pool=pool, clock=FixedClock(), config=config, github_tokens=HubTokens(lambda: made))


def _request(repo: str, org: str = TENANT) -> Pinned:
    return Pinned("req-1", repo, 7, "develop", HEAD, "v1", 0, org=org)


@pytest.mark.parametrize("reader", [False, True])
def test_the_shared_provider_writes_in_the_scope_of_its_own_installation(
    writer: psycopg.Connection[Any],
    pool: Any,
    github: GitHub,
    key: rsa.RSAPrivateKey,
    *,
    reader: bool,
) -> None:
    context = _context(pool, github, key, reader=reader)
    _listed(writer, context.clock)
    if reader:
        # the reader's installation reaches only `app`: it decides nothing for the writer
        reader_scope = github_access.scope_of(context)
        assert reader_scope is not None
        reader_scope.set_installed(frozenset({"dfxswiss/app"}))
    assert jobs.source_of(context, context.config) == (jobs.SHARED, jobs.SHARED)
    assert jobs.execute(context) == 0  # wires once and reads the installation's repositories and the list
    merger = policy.writer()
    assert isinstance(merger, AppWriter)
    assert basetake.SENDER[0] is not None  # the shared provider also takes the base into a head (ADR-1660 section 4)
    assert mergecheck.BUILDER[0] is not None  # and builds the merge results the light checks see
    scope = jobs._Wired.scope
    assert scope is not None
    assert scope.known
    assert scope._reach == context.github_tokens.reach  # ADR-2842
    assert scope.repos == frozenset({"dfxswiss/agent", "dfxswiss/app"})
    (listing,) = [call for call in github.mints() if call.body == {"permissions": {"metadata": "read"}}]
    assert "repositories" not in listing.body

    # in scope, also a repository the reader's installation does not reach
    for repo in ("DFXswiss/agent", "DFXswiss/app"):
        written = merger.merge(_request(repo), "squash")
        assert (written.outcome, written.merge_sha) == ("merged", MERGED)
    # listed but outside what the writer's installation reaches; reached but not listed; another organization
    mints = len(github.mints())
    for request in (
        _request("DFXswiss/listed-only"),
        _request("DFXswiss/docs"),
        _request("DFXswiss/agent", OTHER_TENANT),
    ):
        refused = merger.merge(request, "squash")
        assert (refused.outcome, refused.code) == ("refused", "not_found")
    assert len(github.mints()) == mints  # refused before any token was asked
    merges = [call.path for call in github.requests() if call.method == "PUT"]
    assert merges == ["/repos/DFXswiss/agent/pulls/7/merge", "/repos/DFXswiss/app/pulls/7/merge"]
    merger.close()


def test_before_the_installation_answered_nothing_ends_for_good(
    pool: Any, github: GitHub, key: rsa.RSAPrivateKey
) -> None:
    """While the provider's read of its installation fails, the scope is unknown: a request is put back
    (`scope_unknown`), never refused."""
    github.answers[("GET", "/installation/repositories")] = (502, {"message": "Bad Gateway"}, {})
    context = _context(pool, github, key, reader=False)
    assert jobs.wire(context) is True
    scope = jobs._Wired.scope
    assert scope is not None
    scope.refresh_installed()
    assert scope.known is False
    merger = policy.writer()
    assert isinstance(merger, AppWriter)
    with pytest.raises(WriterError, match="scope_unknown"):
        merger.merge(_request("DFXswiss/agent"), "squash")
    merger.close()
