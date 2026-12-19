"""What the installation the organization chose reaches, as GitHub reports it to the provider (ADR-1778): the merge
writer's side of the organization's scope (`DfxAppProvider.installed_repositories`, `HubTokens.installed`). GitHub is
the inert double of `support.py`; nothing here is a list of the hub."""

from __future__ import annotations

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub.dfx_app.tokens import HubTokens
from tests.platform.hub.dfx_app.support import Bindings, GitHub, provider


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def test_the_selection_of_the_chosen_installation_with_a_metadata_token(key: rsa.RSAPrivateKey) -> None:
    github = GitHub(selected=frozenset({"agent", "app"}))
    made = provider(github, key)
    found = HubTokens(lambda: made).installed()
    assert found == frozenset({"dfxswiss/agent", "dfxswiss/app"})
    (mint,) = github.mints()
    assert mint.body == {"permissions": {"metadata": "read"}}  # metadata only, for this read alone
    assert made.kept_keys() == frozenset()  # never kept or handed out
    (listing,) = github.requests()
    assert (listing.method, listing.path) == ("GET", "/installation/repositories")
    assert listing.authorization.startswith("token ghs_")


def test_a_repository_of_another_account_counts_not(key: rsa.RSAPrivateKey) -> None:
    github = GitHub()
    github.answers[("GET", "/installation/repositories")] = (
        200,
        {"repositories": [{"full_name": "DFXswiss/agent"}, {"full_name": "other-org/agent"}, {"name": "x"}]},
        {},
    )
    assert provider(github, key).installed_repositories() == frozenset({"dfxswiss/agent"})


@pytest.mark.parametrize("status", [401, 404, 502])
def test_no_complete_answer_is_none(key: rsa.RSAPrivateKey, status: int) -> None:
    github = GitHub()
    github.answers[("GET", "/installation/repositories")] = (status, {"message": "no"}, {})
    assert provider(github, key).installed_repositories() is None


def test_a_refused_or_missing_provider_reads_nothing(key: rsa.RSAPrivateKey) -> None:
    github = GitHub()
    unbound = provider(github, key, binding=Bindings(bound={}))
    assert unbound.installed_repositories() is None
    assert github.calls == []
    assert HubTokens(lambda: None).installed() is None
