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
from agent_hub.dfx_app.provider import DfxAppProvider
from agent_hub.dfx_app.tokens import HubTokens, TokenUnavailable
from tests.platform.hub.dfx_app.support import FULL, OTHER_TENANT, TENANT, Bindings, GitHub, provider

READ = {"metadata": "read", "pull_requests": "read"}
WRITE = {"contents": "write", "metadata": "read", "pull_requests": "write"}
"""The two scopes of the merge writer of #1682 (`github_writer.READ`, `github_writer.WRITE`)."""
PULL_WRITE = {"metadata": "read", "pull_requests": "write"}
"""The scope of the coordinator's comment and label (`github_writer.PULL_WRITE`, owner decision of 2026-12-21)."""


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def github() -> GitHub:
    return GitHub()


@pytest.fixture
def made(github: GitHub, key: rsa.RSAPrivateKey) -> DfxAppProvider:
    return provider(github, key)


@pytest.fixture
def hub_tokens(made: DfxAppProvider) -> HubTokens:
    return HubTokens(lambda: made)


@pytest.mark.parametrize("scope", [READ, WRITE, {**WRITE, "workflows": "write"}, PULL_WRITE])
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
    # `pull.comment` of the role coordinator holds exactly the permissions of the writer's own `pull.write` (owner
    # decision of 2026-12-21: the merge executor's writer posts the coordinator's comments), so its set is no other
    # role's scope here; the token minted for it is the writer's (`TokenKey.role`)
    "operation",
    ["pulls.read", "status.hub", "actions.dispatch", "actions.runs", "approval.check"],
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
    unbound = provider(github, key, binding=Bindings(bound={}))
    hub_tokens = HubTokens(lambda: unbound)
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


def test_the_writers_tokens_never_share_a_key_with_the_reader(hub_tokens: HubTokens, made: DfxAppProvider) -> None:
    hub_tokens.token("DFXswiss/agent", READ, org=TENANT)
    made.role("reader").client("pulls.read", "DFXswiss/agent", tenant=made.tenant)
    assert {key.role for key in made.kept_keys()} == {"writer", "reader"}
    assert "token" not in repr(hub_tokens)


def test_install_reads_nothing_and_takes_the_processs_provider_at_each_call(
    github: GitHub, key: rsa.RSAPrivateKey
) -> None:
    shared.configure(None)
    assert tokens.install(SimpleNamespace(dfx_app=None, core_repos_org=None)) is None
    installed = tokens.install(SimpleNamespace(dfx_app=object(), core_repos_org="org"), object())  # as the start
    assert isinstance(installed, HubTokens)
    with pytest.raises(TokenUnavailable) as raised:
        installed.token("DFXswiss/agent", WRITE, org=TENANT)
    assert raised.value.code == "not_configured"
    assert installed.ready() is False  # cold: the settings are there, the socket has not handed over the key yet
    shared.configure(None, "delivery_unavailable")
    assert installed.ready() is False
    with pytest.raises(TokenUnavailable) as raised:
        installed.token("DFXswiss/agent", WRITE, org=TENANT)
    assert raised.value.code == "delivery_unavailable"
    assert not github.calls
    made = provider(github, key)
    shared.configure(made)  # the job built the provider: not ready before its first verification
    try:
        assert installed.ready() is False
        assert installed.organizations() == frozenset()  # no organization's request is claimed yet
        assert not github.calls  # readiness is read from memory alone
        made.verify()  # the same job verifies: ready, with the same `HubTokens` and no restart
        assert installed.ready() is True
        assert installed.organizations() == frozenset({made.tenant})  # only the provider's organization
        assert installed.token("DFXswiss/agent", WRITE, org=TENANT).startswith("ghs_")
    finally:
        shared.configure(None)


def test_drop_without_a_provider_does_nothing() -> None:
    HubTokens(lambda: None).drop("DFXswiss/agent", WRITE, "ghs_" + "x" * 40, org=TENANT)
