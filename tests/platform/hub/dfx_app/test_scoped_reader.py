"""The reader on the one App of DFX Agent reads only in the organization's scope (ADR-1778, `ScopedReaderApp`).

The scope is what the installation the organization chose reaches, as GitHub reports it to the provider, intersected
with what the organization lists; a read outside it - another repository of the account, one the organization does not
list, one the installation does not reach - is refused `not_found (404)` before the provider is asked for a token,
exactly as the reader App's client refuses it. GitHub is the inert double of `support.py`; the data are synthetic.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub import github_access
from agent_hub.dfx_app import shared
from agent_hub.dfx_app.scoped_reader import ScopedReaderApp
from agent_hub.pulls import reader
from agent_hub.pulls.github_app import GitHubAppError
from tests.platform.hub.dfx_app.support import TENANT, GitHub, provider

QUERY = (
    "query($owner: String!, $name: String!)"
    " { rateLimit { remaining resetAt } repository(owner: $owner, name: $name) { id } }"
)


class _Listed:
    def __init__(self, *repos: str) -> None:
        self.rows = [(repo.lower(),) for repo in repos]

    def execute(self, _statement: str, _params: object) -> _Listed:
        return self

    def fetchall(self) -> list[tuple[str]]:
        return self.rows


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def github(key: rsa.RSAPrivateKey) -> Iterator[GitHub]:
    double = GitHub(selected=frozenset({"agent", "app"}))
    shared.configure(provider(double, key))
    yield double
    shared.configure(None)
    github_access.reset()


def test_the_scope_is_the_chosen_installation_and_the_organizations_list(github: GitHub) -> None:
    config = SimpleNamespace(dfx_app=object(), github_app=None, core_repos_org=TENANT)
    app = reader.app_of(config)
    assert isinstance(app, ScopedReaderApp)
    scope = github_access.scope_for(config)
    assert scope is not None
    before = scope.known
    scope.refresh_installed()  # the provider's read of its installation
    scope.refresh(_Listed("DFXswiss/agent", "DFXswiss/listed-only"))
    assert (before, scope.known) == (False, True)
    assert scope.repos == frozenset({"dfxswiss/agent"})
    github.answers[("GET", "/repos/DFXswiss/agent/branches/develop")] = (200, {"commit": {"sha": "b" * 40}}, {})
    found = asyncio.run(app.rest("/repos/DFXswiss/agent/branches/develop"))
    assert found.data == {"commit": {"sha": "b" * 40}}
    mints = len(github.mints())
    for path in ("/repos/DFXswiss/app/branches/develop", "/repos/DFXswiss/listed-only/branches/develop"):
        with pytest.raises(GitHubAppError) as raised:
            asyncio.run(app.rest(path))
        assert (raised.value.code, raised.value.status) == ("not_found", 404)
    with pytest.raises(GitHubAppError) as raised:
        asyncio.run(app.graphql(QUERY, {"owner": "DFXswiss", "name": "app"}))
    assert raised.value.code == "not_found"
    assert len(github.mints()) == mints  # refused before any token


@pytest.mark.parametrize("told", [True, False], ids=["after a delivery", "by the timer"])
def test_the_scope_of_the_process_hears_that_its_installation_ended(
    github: GitHub, monkeypatch: pytest.MonkeyPatch, told: bool
) -> None:
    """Review 1 of #5708: the scope the hub makes for its configuration asks the process's provider why there is no
    answer. That the installation is gone is one; a failure of GitHub after it, and no provider, say nothing."""
    monkeypatch.setattr(github_access, "INSTALLED_SECONDS", 0)
    monkeypatch.setattr(github_access, "INSTALLED_RETRY_SECONDS", 0)
    scope = github_access.scope_for(SimpleNamespace(dfx_app=object(), github_app=None, core_repos_org=TENANT))
    assert scope is not None
    assert scope.refresh_installed()
    assert scope.answered().ended is None
    github.installation_status = 404
    scope.refresh_installed(anew=True)
    assert scope.answered().ended == "dfxswiss"
    failures = scope.failures
    github.installation_status = 500
    assert scope.refresh_installed(anew=told) is not told  # the timed ask waits for no definite answer
    assert (scope.failures, scope.answered().ended) == (failures + 1, None)
    shared.configure(None)
    assert not scope.refresh_installed(anew=True)
    assert github_access._provider_ended() is None


def test_without_the_organization_there_is_no_client(github: GitHub) -> None:
    assert reader.app_of(SimpleNamespace(dfx_app=object(), github_app=None, core_repos_org=None)) is None
    assert not github.calls
