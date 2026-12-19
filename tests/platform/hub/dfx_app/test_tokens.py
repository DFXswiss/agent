"""U-HUB-dfx-app (ADR-1759 section 7): `context.github_tokens`, the merge writer's tokens of the one GitHub App of DFX
Agent - the integration contract of `merging.policy.TokenSource` (`token`, `drop`, `TokenUnavailable`).

Only the writer role's exact permission sets on a repository the organization selected for its installation give a
token, and only while the organization holds the App; a reader's, a coordination write's,
the approval check's, a wider and a narrower set are refused before any request, so there is no installation-wide
token, no reader bypass and no token that writes checks or statuses.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub.dfx_app import shared, tokens
from agent_hub.dfx_app.identity import load
from agent_hub.dfx_app.tokens import HubTokens, TokenUnavailable
from tests.platform.hub.dfx_app.support import FULL, OTHER_TENANT, TENANT, Bindings, GitHub, provider

READ = {"metadata": "read", "pull_requests": "read"}
WRITE = {"contents": "write", "metadata": "read", "pull_requests": "write"}
"""The two scopes of the merge writer of #1682 (`github_writer.READ`, `github_writer.WRITE`)."""


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def github() -> GitHub:
    return GitHub()


@pytest.fixture
def hub_tokens(github: GitHub, key: rsa.RSAPrivateKey) -> HubTokens:
    return HubTokens(provider(github, key))


@pytest.mark.parametrize("scope", [READ, WRITE, {**WRITE, "workflows": "write"}])
def test_the_writers_scopes_give_a_token_of_exactly_that_scope_and_repository(
    hub_tokens: HubTokens, github: GitHub, scope: dict[str, str]
) -> None:
    token = hub_tokens.token("dfxswiss/APP", scope, org=TENANT)
    assert token.startswith("ghs_")
    (mint,) = github.mints()
    assert mint.body == {"repositories": ["app"], "permissions": scope}
    assert hub_tokens.token("DFXswiss/app", scope, org=TENANT) == token
    assert len(github.mints()) == 1


@pytest.mark.parametrize(
    "operation", ["pulls.read", "status.hub", "actions.dispatch", "actions.runs", "pull.comment", "approval.check"]
)
def test_no_other_roles_scope_gives_a_raw_token(hub_tokens: HubTokens, github: GitHub, operation: str) -> None:
    with pytest.raises(TokenUnavailable) as raised:
        hub_tokens.token("DFXswiss/agent", dict(load().operations[operation].permissions), org=TENANT)
    assert raised.value.code == "scope_refused"
    assert not github.calls


@pytest.mark.parametrize(
    "scope",
    [
        FULL,
        {"metadata": "read"},
        {"pull_requests": "write"},
        {**WRITE, "checks": "write"},
        {**WRITE, "statuses": "write"},
    ],
)
def test_a_wider_or_narrower_scope_is_refused_never_adjusted(
    hub_tokens: HubTokens, github: GitHub, scope: dict[str, str]
) -> None:
    with pytest.raises(TokenUnavailable) as raised:
        hub_tokens.token("DFXswiss/agent", scope, org=TENANT)
    assert raised.value.code == "scope_refused"
    assert not github.calls


def test_a_repository_of_another_account_is_refused(hub_tokens: HubTokens, github: GitHub) -> None:
    with pytest.raises(TokenUnavailable) as raised:
        hub_tokens.token("someone-else/agent", WRITE, org=TENANT)
    assert raised.value.code == "repo_outside_account"
    assert not github.mints()


def test_a_repository_the_organization_did_not_select_is_refused(hub_tokens: HubTokens, github: GitHub) -> None:
    with pytest.raises(TokenUnavailable) as raised:
        hub_tokens.token("DFXswiss/not-selected", WRITE, org=TENANT)
    assert raised.value.code == "not_granted"


def test_an_organization_without_the_app_gets_no_writer_token(github: GitHub, key: rsa.RSAPrivateKey) -> None:
    hub_tokens = HubTokens(provider(github, key, binding=Bindings(bound={})))
    with pytest.raises(TokenUnavailable) as raised:
        hub_tokens.token("DFXswiss/agent", WRITE, org=TENANT)
    assert raised.value.code == "org_not_bound"
    assert not github.calls


def test_another_organization_gets_no_token_and_drops_nothing(hub_tokens: HubTokens, github: GitHub) -> None:
    first = hub_tokens.token("DFXswiss/agent", WRITE, org=TENANT)
    sent = len(github.calls)
    with pytest.raises(TokenUnavailable) as raised:
        hub_tokens.token("DFXswiss/agent", WRITE, org=OTHER_TENANT)
    assert raised.value.code == "cross_tenant"
    hub_tokens.drop("DFXswiss/agent", WRITE, first, org=OTHER_TENANT)  # another organization drops nothing
    assert hub_tokens.token("DFXswiss/agent", WRITE, org=TENANT) == first
    assert len(github.calls) == sent


def test_an_unexpected_identity_gives_no_token(hub_tokens: HubTokens, github: GitHub) -> None:
    github.app["id"] = 1
    with pytest.raises(TokenUnavailable) as raised:
        hub_tokens.token("DFXswiss/agent", WRITE, org=TENANT)
    assert raised.value.code == "identity_mismatch"
    assert not github.mints()


def test_drop_forgets_only_the_refused_token(hub_tokens: HubTokens, github: GitHub) -> None:
    first = hub_tokens.token("DFXswiss/agent", WRITE, org=TENANT)
    hub_tokens.drop("DFXswiss/agent", WRITE, "ghs_" + "y" * 40, org=TENANT)
    assert hub_tokens.token("DFXswiss/agent", WRITE, org=TENANT) == first
    hub_tokens.drop("DFXswiss/agent", WRITE, first, org=TENANT)
    second = hub_tokens.token("DFXswiss/agent", WRITE, org=TENANT)
    assert second != first
    assert len(github.mints()) == 2


def test_the_writers_tokens_never_share_a_key_with_the_reader(hub_tokens: HubTokens, github: GitHub) -> None:
    hub_tokens.token("DFXswiss/agent", READ, org=TENANT)
    made = hub_tokens._provider
    made.role("reader").client("pulls.read", "DFXswiss/agent", tenant=made.tenant)
    assert {key.role for key in made.kept_keys()} == {"writer", "reader"}
    assert "token" not in repr(hub_tokens)


def test_install_answers_none_without_the_settings_and_the_processs_provider_with_them(
    github: GitHub, key: rsa.RSAPrivateKey
) -> None:
    shared.configure(None)
    assert tokens.install(SimpleNamespace(dfx_app=None, core_repos_org=None), None) is None
    made = provider(github, key)
    shared.configure(made)
    try:
        installed = tokens.install(SimpleNamespace(dfx_app=object(), core_repos_org=made.tenant), None)
        assert isinstance(installed, HubTokens)
        assert installed._provider is made
    finally:
        shared.configure(None)
