"""U-HUB-dfx-app (ADR-1759 sections 2 to 6): the hub's shared credential provider of the one GitHub App of DFX Agent.

GitHub is the inert double of `support.py`; nothing leaves the process. Covered: the identity binding (cold, warm,
stale, every mismatch, the pinned account), the organization's own binding of the App (none, withdrawn, unreadable),
the scope (role, tenant, the installation's account, the repositories the organization selected, permissions), the
same code for two organizations with different decisions and every cross-organization refusal, the exact
least-privilege mint and its check, the isolation of tokens per key, the refusal of a personal token or a widened
answer, the protected merge with its authorization, approval forgery, the GraphQL rules, the one shared quota, a 401,
the token of `workflows: write` minted for each use and never kept, and that no key or token appears in any repr, error
or log line. The parity test runs every operation on every
repository of the double's selection.
"""

from __future__ import annotations

import contextlib
import logging
import threading
import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub import github_echo
from agent_hub.dfx_app import identity as identity_file
from agent_hub.dfx_app.binding import Binding
from agent_hub.dfx_app.provider import (
    DEQUEUE,
    DRAFT,
    ENQUEUE,
    READY,
    UNKEPT,
    VERIFY_SECONDS,
    Authorization,
    DfxAppError,
    DfxAppProvider,
)
from tests.platform.hub.dfx_app.support import (
    ACCOUNT_ID,
    APP_ID,
    FULL,
    HEAD,
    INSTALLATION,
    OTHER_ACCOUNT,
    OTHER_ACCOUNT_ID,
    OTHER_INSTALLATION,
    OTHER_TENANT,
    OURS,
    REPOS,
    TENANT,
    THEIRS,
    Bindings,
    GitHub,
    jwt_claims,
    other_org,
    provider,
)
from tests.platform.hub.measured import measured


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def github() -> GitHub:
    return GitHub()


@pytest.fixture
def made(github: GitHub, key: rsa.RSAPrivateKey) -> DfxAppProvider:
    return provider(github, key)


def _merge(repo: str = "DFXswiss/agent", number: int = 7, head: str = HEAD) -> Authorization:
    return Authorization("req-1", repo, number, head, node_id="PR_1")


# --- the identity binding ---------------------------------------------------------------------------------------------


def test_the_cold_path_verifies_the_app_and_the_installation_with_the_app_jwt(
    made: DfxAppProvider, github: GitHub
) -> None:
    made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)
    assert [call.path for call in github.calls] == [
        "/app",
        f"/app/installations/{INSTALLATION}",
        f"/app/installations/{INSTALLATION}/access_tokens",
    ]
    for call in github.calls:
        assert jwt_claims(call.authorization)["iss"] == str(APP_ID)
    assert made.status()["dfx_app"] == "verified"


def test_the_warm_path_sends_nothing_before_the_request(made: DfxAppProvider, github: GitHub) -> None:
    made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)
    before = len(github.calls)
    made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)
    assert len(github.calls) == before


def test_a_stale_verification_is_renewed_before_the_next_token(made: DfxAppProvider, github: GitHub) -> None:
    made.verify()
    github.clock[0] += VERIFY_SECONDS + 1
    made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)
    assert [call.path for call in github.calls].count("/app") == 2


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("id", 1, "identity_mismatch"),
        ("slug", "dfx-agent-ci", "identity_mismatch"),
        ("id", None, "identity_unclear"),  # no fact GitHub names is another one: nothing is confirmed
        ("slug", 7, "identity_unclear"),
        ("id", 0, "identity_unclear"),  # nor is one out of its form
        ("id", 2**63, "identity_unclear"),
        ("slug", "", "identity_unclear"),
        ("slug", "no slug", "identity_unclear"),
    ],
)
def test_another_app_is_refused(made: DfxAppProvider, github: GitHub, field: str, value: object, code: str) -> None:
    github.app[field] = value
    with pytest.raises(DfxAppError) as raised:
        made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)
    assert raised.value.code == code
    assert not github.mints()
    assert (made.status()["dfx_app"], made.status()["code"]) == ("refused", code)


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"app_id": 1}, "installation_mismatch"),
        ({"id": 1}, "installation_mismatch"),
        ({"account": {"id": 1001, "login": "DFXswiss", "type": "User"}}, "installation_mismatch"),
        ({"account": {"login": "DFXswiss", "type": "Organization"}}, "identity_unclear"),
        ({"account": {"id": 1001, "login": "../x", "type": "Organization"}}, "identity_unclear"),
        ({"account": "DFXswiss"}, "identity_unclear"),
        ({"app_id": None}, "identity_unclear"),
        ({"id": str(INSTALLATION)}, "identity_unclear"),
        ({"target_type": None}, "identity_unclear"),
        ({"target_type": "User"}, "installation_mismatch"),
        ({"target_type": "User", "permissions": None}, "installation_mismatch"),
        ({"permissions": None}, "identity_unclear"),  # no permission dictionary: no grant (Review 2 of #4357)
        ({"suspended_at": "2026-12-19T00:00:00Z"}, "installation_suspended"),
        ({"account": {"id": 9999, "login": "DFXswiss", "type": "Organization"}}, "installation_mismatch"),
        ({"account": {"id": 0, "login": "DFXswiss", "type": "Organization"}}, "identity_unclear"),
        ({"account": {"id": -1001, "login": "DFXswiss", "type": "Organization"}}, "identity_unclear"),
        ({"account": {"id": True, "login": "DFXswiss", "type": "Organization"}}, "identity_unclear"),
        ({"account": {"id": 1001, "login": "DFXswiss", "type": ""}}, "identity_unclear"),
        ({"app_id": 0}, "identity_unclear"),
        ({"id": 2**63}, "identity_unclear"),
        ({"target_type": "an organization"}, "identity_unclear"),
        ({"suspended_at": 0}, "identity_unclear"),
        ({"suspended_at": "yesterday"}, "identity_unclear"),
        ({"permissions": {**FULL, "contents": 2}}, "identity_unclear"),
        ({"permissions": {**FULL, "contents": None}}, "identity_unclear"),
    ],
)
def test_an_unexpected_or_stale_installation_is_refused(
    made: DfxAppProvider, github: GitHub, change: dict[str, object], code: str
) -> None:
    made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)
    github.installation.update(change)
    with pytest.raises(DfxAppError) as raised:
        made.verify()
    assert raised.value.code == code
    assert (made.status()["code"], made.ready(), made.kept_keys()) == (code, False, frozenset())


@pytest.mark.parametrize("level", [2, None, "", ["read"]])
def test_a_level_out_of_its_form_of_a_permission_no_operation_asks_for_is_left_out(
    made: DfxAppProvider, github: GitHub, level: object
) -> None:
    github.installation["permissions"] = {**FULL, "administration": level, "members": "read"}
    assert made.verify().permissions == {**FULL, "members": "read"}
    assert made.ready()


def test_a_missing_installation_is_refused(made: DfxAppProvider, github: GitHub) -> None:
    github.installation_status = 404
    with pytest.raises(DfxAppError) as raised:
        made.verify()
    assert raised.value.code == "installation_missing"


def test_a_refused_verification_drops_every_kept_token(made: DfxAppProvider, github: GitHub) -> None:
    made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)
    assert made.kept_keys()
    github.installation["suspended_at"] = "2026-12-19T00:00:00Z"
    with pytest.raises(DfxAppError):
        made.verify()
    assert not made.kept_keys()
    with pytest.raises(DfxAppError):
        made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)


def test_a_verification_that_no_longer_shows_a_permission_drops_its_kept_tokens(
    made: DfxAppProvider, github: GitHub, caplog: pytest.LogCaptureFixture
) -> None:
    """Finding 6 of Review 2 of #4187 (security): the organization takes `statuses: write` back from the installation.
    The next verification that passes drops every kept token whose permissions name it, and only those: the token of
    `merge` (no `statuses`) stays and is used without a new exchange. A client made before gets no token any more,
    refused from memory without a request (`permission_missing`). No line names a token. Red on develop: the token of
    `status.hub` stayed kept and went on being handed out after the verification, until its renewal (about 55 min)."""
    status_client = made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)
    made.writer_token("merge", "DFXswiss/agent", tenant=TENANT)
    assert {key.permissions for key in made.kept_keys()} == {
        (("metadata", "read"), ("statuses", "write")),
        tuple(sorted(made.identity.operations["merge"].permissions.items())),
    }
    github.installation["permissions"]["statuses"] = "read"
    with caplog.at_level(logging.INFO, logger="agent_hub.dfx_app"):
        made.verify()
    assert {dict(key.permissions).get("statuses") for key in made.kept_keys()} == {None}
    mints, sent = len(github.mints()), len(github.requests())
    with pytest.raises(DfxAppError) as raised:
        status_client.request("GET", "/repos/DFXswiss/agent")
    assert (raised.value.code, raised.value.message, raised.value.unsent) == ("permission_missing", "statuses", True)
    made.writer_token("merge", "DFXswiss/agent", tenant=TENANT)  # the kept token of `merge`: no new exchange
    assert (len(github.mints()), len(github.requests())) == (mints, sent)
    assert "dfx_app.tokens_dropped installation_id=4242 count=1" in caplog.text
    assert "ghs_" not in caplog.text


def test_a_verification_that_shows_the_same_permissions_keeps_every_token(made: DfxAppProvider, github: GitHub) -> None:
    """The unchanged grant drops nothing: the kept tokens stay and are used without a new exchange."""
    client = made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)
    kept = made.kept_keys()
    made.verify()
    assert made.kept_keys() == kept
    client.request("GET", "/repos/DFXswiss/agent")
    assert len(github.mints()) == 1


def test_a_missing_installation_drops_every_kept_token(made: DfxAppProvider, github: GitHub) -> None:
    """As a suspended one (`test_a_refused_verification_drops_every_kept_token`): GitHub no longer knows the
    installation, so every token is dropped."""
    made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)
    github.installation_status = 404
    with pytest.raises(DfxAppError, match="installation_missing"):
        made.verify()
    assert not made.kept_keys()


def test_a_failed_verification_drops_nothing_and_no_kept_token_outlives_the_bound(
    made: DfxAppProvider, github: GitHub
) -> None:
    """A verification GitHub does not answer drops nothing and proves nothing: the kept token is handed out while the
    last passing verification is at most `VERIFY_SECONDS` old, and after that only once a verification passes again.
    Red on develop: a client made before went on getting its kept token until the token's renewal, however long the
    verifications failed."""
    client = made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)
    kept = made.kept_keys()
    github.installation_status = 500
    with pytest.raises(DfxAppError, match="unavailable"):
        made.verify()
    assert made.kept_keys() == kept  # dropped nothing
    github.clock[0] += VERIFY_SECONDS - 1
    client.request("GET", "/repos/DFXswiss/agent")  # within the bound: the kept token
    sent = len(github.requests())
    github.clock[0] += 2
    with pytest.raises(DfxAppError) as raised:
        client.request("GET", "/repos/DFXswiss/agent")
    assert (raised.value.code, raised.value.unsent) == ("unavailable", True)
    assert len(github.requests()) == sent
    assert made.kept_keys() == kept  # still nothing dropped by the failure itself
    github.installation_status = 200
    client.request("GET", "/repos/DFXswiss/agent")  # verified again first, then the kept token
    assert len(github.mints()) == 1


def test_the_installation_must_be_on_exactly_the_account_the_organization_chose(
    made: DfxAppProvider, github: GitHub
) -> None:
    made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)
    assert made.status()["account_id"] == ACCOUNT_ID
    # the same login on another account is another account: refused, every token dropped
    github.installation["account"] = {"id": OTHER_ACCOUNT_ID, "login": "DFXswiss", "type": "Organization"}
    with pytest.raises(DfxAppError) as raised:
        made.verify()
    assert raised.value.code == "installation_mismatch"
    assert not made.kept_keys()
    # the chosen account renamed on GitHub is still the chosen account (its ID): its new login names its repositories
    github.installation["account"] = {"id": ACCOUNT_ID, "login": "DFXswiss-renamed", "type": "Organization"}
    made.verify()
    with pytest.raises(DfxAppError) as raised:
        made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)
    assert raised.value.code == "repo_outside_account"


# --- the organization's choice of its installation (ADR-1759 section 1) -------------------------------------------


@pytest.mark.parametrize(
    ("binding", "code"),
    [
        (Binding(), "installation_unbound"),  # the organization holds the App but chose no installation
        (Binding(ambiguous=True), "installation_ambiguous"),  # two records, two choices: never one of them
        (Binding(OTHER_INSTALLATION, ACCOUNT_ID), "installation_mismatch"),  # another installation than configured
    ],
)
def test_without_exactly_the_configured_installation_chosen_nothing_is_asked_or_minted(
    github: GitHub, key: rsa.RSAPrivateKey, binding: Binding, code: str
) -> None:
    made = provider(github, key, binding=Bindings(bound={(TENANT, APP_ID): binding}))
    with pytest.raises(DfxAppError) as raised:
        made.role("writer").client("merge", "DFXswiss/agent", tenant=TENANT, authorization=_merge())
    assert raised.value.code == code
    assert not github.calls  # decided by the organization's binding, before GitHub hears of it
    assert (made.status()["dfx_app"], made.status()["code"]) == ("refused", code)


def test_a_restart_with_a_switched_operator_setting_never_switches_the_installation_or_its_account(
    key: rsa.RSAPrivateKey,
) -> None:
    """The organization chose installation 4242 on account 1001. After a restart the operator's setting names another
    installation, one that GitHub would answer on another account: the hub refuses before any request, and keeps
    refusing until the organization itself chooses that installation."""
    bindings = Bindings()
    first = GitHub()
    provider(first, key, binding=bindings).role("writer").client(
        "merge", "DFXswiss/agent", tenant=TENANT, authorization=_merge()
    )
    switched = other_org()  # the setting now names installation 5353 on account 2002
    restarted = provider(switched, key, binding=bindings)
    for _attempt in range(2):
        with pytest.raises(DfxAppError) as raised:
            restarted.role("writer").client(
                "merge", f"{OTHER_ACCOUNT}/service", tenant=TENANT, authorization=_merge(f"{OTHER_ACCOUNT}/service")
            )
        assert raised.value.code == "installation_mismatch"
    assert not switched.calls
    # the organization's own choice of that installation (its admin, `PUT .../installation`) is what switches it
    bindings.bound[(TENANT, APP_ID)] = THEIRS
    restarted.verify()
    restarted.role("coordinator").client("pull.comment", f"{OTHER_ACCOUNT}/service", tenant=TENANT)
    assert [mint.path for mint in switched.mints()] == [f"/app/installations/{OTHER_INSTALLATION}/access_tokens"]


def test_a_binding_naming_an_account_github_does_not_show_for_the_installation_is_refused(
    github: GitHub, key: rsa.RSAPrivateKey
) -> None:
    made = provider(github, key, binding=Bindings(bound={(TENANT, APP_ID): Binding(INSTALLATION, OTHER_ACCOUNT_ID)}))
    with pytest.raises(DfxAppError) as raised:
        made.verify()
    assert raised.value.code == "installation_mismatch"
    assert not github.mints()


# --- the organization's binding -----------------------------------------------------------------------------------


def test_an_organization_that_does_not_hold_the_app_gets_nothing(github: GitHub, key: rsa.RSAPrivateKey) -> None:
    bindings = Bindings(bound={})
    made = provider(github, key, binding=bindings)
    with pytest.raises(DfxAppError) as raised:
        made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)
    assert raised.value.code == "org_not_bound"
    assert bindings.asked == [(TENANT, APP_ID)]
    assert not github.calls  # refused before GitHub hears of it
    assert (made.status()["dfx_app"], made.status()["code"]) == ("refused", "org_not_bound")


def test_a_binding_the_organization_withdraws_drops_every_token(github: GitHub, key: rsa.RSAPrivateKey) -> None:
    bindings = Bindings()
    made = provider(github, key, binding=bindings)
    made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)
    assert made.kept_keys()
    bindings.bound.clear()  # an admin removed the company record or its App
    with pytest.raises(DfxAppError) as raised:
        made.verify()
    assert raised.value.code == "org_not_bound"
    assert not made.kept_keys()
    bindings.bound[(TENANT, APP_ID)] = OURS
    made.verify()
    made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)


def test_a_failed_read_of_the_binding_mints_nothing_and_names_nothing(github: GitHub, key: rsa.RSAPrivateKey) -> None:
    def broken(_org: str, _app: int) -> Binding | None:
        raise RuntimeError("database gone: secret detail")

    made = provider(github, key, binding=broken)
    with pytest.raises(DfxAppError) as raised:
        made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)
    assert (raised.value.code, str(raised.value)) == ("binding_unavailable", "binding_unavailable")
    assert not github.calls


# --- the scope ----------------------------------------------------------------------------------------------------


def test_a_repository_the_organization_did_not_select_is_refused_by_its_installation(
    made: DfxAppProvider, github: GitHub
) -> None:
    with pytest.raises(DfxAppError) as raised:
        made.role("coordinator").client("status.hub", "DFXswiss/not-selected", tenant=TENANT)
    assert (raised.value.code, raised.value.status) == ("not_granted", 422)
    assert not made.kept_keys()


def test_a_repository_the_organization_selects_is_reached_without_any_list_of_the_hub(
    made: DfxAppProvider, github: GitHub
) -> None:
    github.selected = github.selected | {"new-service"}
    client = made.role("coordinator").client("status.hub", "DFXswiss/new-service", tenant=TENANT)
    client.request("GET", "/repos/DFXswiss/new-service")
    assert github.mints()[-1].body["repositories"] == ["new-service"]


def test_another_tenant_is_refused(made: DfxAppProvider, github: GitHub) -> None:
    with pytest.raises(DfxAppError) as raised:
        made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=OTHER_TENANT)
    assert raised.value.code == "cross_tenant"
    assert not github.mints()


@pytest.mark.parametrize("repo", ["someone-else/agent", f"{OTHER_ACCOUNT}/service", "DFXswiss/..", "../agent", "x"])
def test_a_repository_of_another_account_is_refused(made: DfxAppProvider, github: GitHub, repo: str) -> None:
    with pytest.raises(DfxAppError) as raised:
        made.role("coordinator").client("status.hub", repo, tenant=TENANT)
    assert raised.value.code in ("repo_outside_account", "repo_outside_scope")
    assert not github.mints()


# --- the same code for two organizations ----------------------------------------------------------------------------


def test_the_same_code_serves_two_organizations_each_only_within_its_own_decisions(key: rsa.RSAPrivateKey) -> None:
    first, second = GitHub(), other_org()
    bindings = Bindings(bound={(TENANT, APP_ID): OURS, (OTHER_TENANT, APP_ID): THEIRS})
    ours = provider(first, key, binding=bindings)
    theirs = provider(second, key, tenant=OTHER_TENANT, binding=bindings)
    # each reaches its own selected repositories with its own installation
    ours.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)
    theirs.role("coordinator").client("pull.comment", f"{OTHER_ACCOUNT}/service", tenant=OTHER_TENANT)
    assert [mint.path for mint in second.mints()] == [f"/app/installations/{OTHER_INSTALLATION}/access_tokens"]
    # cross-organization: neither tenant nor repositories of the other organization
    for made, tenant, repo in (
        (ours, OTHER_TENANT, "DFXswiss/agent"),
        (ours, TENANT, f"{OTHER_ACCOUNT}/service"),
        (theirs, TENANT, f"{OTHER_ACCOUNT}/service"),
        (theirs, OTHER_TENANT, "DFXswiss/agent"),
    ):
        with pytest.raises(DfxAppError) as raised:
            made.role("coordinator").client("pull.comment", repo, tenant=tenant)
        assert raised.value.code in ("cross_tenant", "repo_outside_account")
    # the second organization granted its installation less: its narrower permissions hold for it alone
    with pytest.raises(DfxAppError) as raised:
        theirs.role("coordinator").client("status.hub", f"{OTHER_ACCOUNT}/service", tenant=OTHER_TENANT)
    assert (raised.value.code, raised.value.message) == ("permission_missing", "statuses")
    with pytest.raises(DfxAppError) as raised:
        theirs.role("writer").client(
            "merge.workflows",
            f"{OTHER_ACCOUNT}/service",
            tenant=OTHER_TENANT,
            authorization=_merge(f"{OTHER_ACCOUNT}/service"),
        )
    assert (raised.value.code, raised.value.message) == ("permission_missing", "workflows")
    ours.role("writer").client("merge.workflows", "DFXswiss/agent", tenant=TENANT, authorization=_merge())
    # a repository it did not select stays out, although the first organization's selection holds a repository of it
    with pytest.raises(DfxAppError) as raised:
        theirs.role("coordinator").client("pull.comment", f"{OTHER_ACCOUNT}/agent", tenant=OTHER_TENANT)
    assert raised.value.code == "not_granted"
    # withdrawing one organization's binding leaves the other untouched
    bindings.bound.pop((OTHER_TENANT, APP_ID))
    with pytest.raises(DfxAppError) as raised:
        theirs.verify()
    assert raised.value.code == "org_not_bound"
    ours.verify()
    assert {key.tenant for key in ours.kept_keys()} == {TENANT}
    assert not theirs.kept_keys()


@pytest.mark.parametrize(
    ("role", "operation"),
    [
        ("writer", "approval.check"),
        ("writer", "status.hub"),
        ("coordinator", "merge"),
        ("coordinator", "approval.check"),
        ("reader", "pull.comment"),
        ("approval", "merge"),
    ],
)
def test_a_role_reaches_only_its_own_operations(made: DfxAppProvider, role: str, operation: str) -> None:
    with pytest.raises(DfxAppError) as raised:
        made.role(role).client(operation, "DFXswiss/agent", tenant=TENANT, authorization=_merge())
    assert raised.value.code == "role_refused"


def test_an_unknown_operation_or_role_is_refused(made: DfxAppProvider) -> None:
    with pytest.raises(DfxAppError) as raised:
        made.role("coordinator").client("contents.write", "DFXswiss/agent", tenant=TENANT)
    assert raised.value.code == "unknown_operation"
    with pytest.raises(DfxAppError) as raised:
        made.role("admin")
    assert raised.value.code == "role_refused"


@pytest.mark.parametrize("missing", ["statuses", "contents"])
def test_a_permission_the_installation_lacks_is_refused_never_narrowed(
    made: DfxAppProvider, github: GitHub, missing: str
) -> None:
    github.installation["permissions"][missing] = "read"
    operation, role = ("status.hub", "coordinator") if missing == "statuses" else ("merge", "writer")
    with pytest.raises(DfxAppError) as raised:
        made.role(role).client(operation, "DFXswiss/agent", tenant=TENANT, authorization=_merge())
    assert (raised.value.code, raised.value.message) == ("permission_missing", missing)
    assert not github.mints()


# --- the mint -----------------------------------------------------------------------------------------------------


def test_the_mint_asks_for_exactly_the_operations_permissions_on_exactly_one_repository(
    made: DfxAppProvider, github: GitHub
) -> None:
    made.role("writer").client("merge", "DFXswiss/app", tenant=TENANT, authorization=_merge("DFXswiss/app"))
    (mint,) = github.mints()
    assert mint.body == {
        "repositories": ["app"],
        "permissions": {"contents": "write", "metadata": "read", "pull_requests": "write"},
    }


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        ({"permissions": {**FULL}}, "scope_mismatch"),
        ({"permissions": {"metadata": "read"}}, "scope_mismatch"),
        ({"repository_selection": "all"}, "scope_mismatch"),
        ({"repositories": [{"full_name": "DFXswiss/app"}, {"full_name": "DFXswiss/docs"}]}, "scope_mismatch"),
        ({"repositories": [{"full_name": "DFXswiss/docs"}]}, "scope_mismatch"),
        ({"token": "ghp_" + "x" * 36}, "token_refused"),
        ({"token": "github_pat_" + "x" * 36}, "token_refused"),
        ({"token": "ghu_" + "x" * 36}, "token_refused"),
        ({"expires_at": "soon"}, "invalid_answer"),
    ],
)
def test_a_widened_answer_or_a_token_of_another_kind_is_never_kept_or_used(
    made: DfxAppProvider, github: GitHub, answer: dict[str, object], code: str
) -> None:
    def mint(body: dict[str, object], token: str) -> tuple[int, dict[str, object]]:
        base: dict[str, object] = {
            "token": token,
            "expires_at": "2027-01-15T09:00:00Z",
            "permissions": body["permissions"],
            "repository_selection": "selected",
            "repositories": [{"full_name": "DFXswiss/app"}],
        }
        return 201, base | answer

    github.mint = mint
    with pytest.raises(DfxAppError) as raised:
        made.role("coordinator").client("status.hub", "DFXswiss/app", tenant=TENANT)
    assert raised.value.code == code
    assert not made.kept_keys()


def test_tokens_are_isolated_per_repository_and_permission_set(made: DfxAppProvider, github: GitHub) -> None:
    status_agent = made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)
    status_app = made.role("coordinator").client("status.hub", "DFXswiss/app", tenant=TENANT)
    runs_agent = made.role("coordinator").client("actions.runs", "DFXswiss/agent", tenant=TENANT)
    assert len(github.mints()) == 3
    assert len(made.kept_keys()) == 3
    assert {key.repo for key in made.kept_keys()} == {"dfxswiss/agent", "dfxswiss/app"}
    assert {key.tenant for key in made.kept_keys()} == {TENANT}
    for client in (status_agent, status_app, runs_agent):
        client.request("GET", f"/repos/{client.repo}")
    tokens = [call.authorization for call in github.requests()]
    assert len(set(tokens)) == 3


def test_a_token_is_renewed_before_it_expires(made: DfxAppProvider, github: GitHub) -> None:
    client = made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)
    github.clock[0] += 3600 - 299
    client.request("GET", "/repos/DFXswiss/agent")
    assert len(github.mints()) == 2


def test_a_401_drops_the_token_of_its_key_only(made: DfxAppProvider, github: GitHub) -> None:
    client = made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)
    other = made.role("coordinator").client("status.hub", "DFXswiss/app", tenant=TENANT)
    github.answers[("GET", "/repos/DFXswiss/agent")] = (401, {"message": "Bad credentials"}, {})
    with pytest.raises(DfxAppError) as raised:
        client.request("GET", "/repos/DFXswiss/agent")
    assert raised.value.code == "unauthorized"
    assert {key.repo for key in made.kept_keys()} == {"dfxswiss/app"}
    other.request("GET", "/repos/DFXswiss/app")
    # one mint of each client and the one of the second try, which GitHub refused as well: no third request
    assert len(github.mints()) == 3
    assert [call.path for call in github.requests()].count("/repos/DFXswiss/agent") == 2


def test_a_write_github_answers_with_401_goes_once_more_with_a_new_token(
    github: GitHub, key: rsa.RSAPrivateKey
) -> None:
    """GitHub carried out nothing of it, so the start of a workflow is not spent. Red before: `unauthorized` at once."""
    path, sent = "/repos/DFXswiss/agent/actions/workflows/ci.yml/dispatches", []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != path:
            return github.handler(request)
        sent.append((request.headers["authorization"], request.content))
        return httpx.Response(401, json={"message": "Bad credentials"}) if len(sent) == 1 else httpx.Response(204)

    made = provider(github, key, transport=httpx.MockTransport(handler))
    client = made.role("coordinator").client("actions.dispatch", "DFXswiss/agent", tenant=TENANT)
    assert client.request("POST", path, json={"ref": "feature"}).status == 204
    (first, body), (second, again) = sent
    assert first != second
    assert body == again
    assert len(github.mints()) == 2
    client.request("POST", path, json={"ref": "feature"})
    assert (len(github.mints()), sent[2][0]) == (2, second)  # the new token is the kept one


# --- the token of `workflows: write` is never kept (ADR-1759 section 3, Review 2 of #4187 at 1b96196d) ----------------


def _wider(made: DfxAppProvider) -> list[object]:
    return [key for key in made.kept_keys() if UNKEPT in key.permissions]


def test_a_token_of_workflows_write_is_minted_for_each_use_and_never_kept(made: DfxAppProvider, github: GitHub) -> None:
    """The merge writer's token of `merge.workflows` is minted at each ask, for exactly the repository and the
    permissions of that write, and never kept; a client made before mints at each request and not when it is made. The
    token of `merge` stays kept as before: one exchange for two asks."""
    first, _key = made.writer_token("merge.workflows", "DFXswiss/agent", tenant=TENANT)
    second, _key = made.writer_token("merge.workflows", "DFXswiss/agent", tenant=TENANT)
    assert first != second
    assert [mint.body for mint in github.mints()] == [
        {"repositories": ["agent"], "permissions": dict(identity_file.load().operations["merge.workflows"].permissions)}
    ] * 2
    assert not _wider(made)
    client = made.role("writer").client("merge.workflows", "DFXswiss/agent", tenant=TENANT, authorization=_merge())
    assert len(github.mints()) == 2  # made, nothing minted
    for _ in range(2):
        client.request("GET", "/repos/DFXswiss/agent/pulls/7")
    assert len(github.mints()) == 4
    assert len({call.authorization for call in github.requests()}) == 2
    made.writer_token("merge", "DFXswiss/agent", tenant=TENANT)
    made.writer_token("merge", "DFXswiss/agent", tenant=TENANT)
    assert len(github.mints()) == 5
    assert not _wider(made)


@pytest.mark.parametrize(
    ("change", "code"),
    [("revoke", "not_granted"), ("suspend", "forbidden")],
)
def test_after_github_takes_workflows_back_no_write_carries_the_larger_token(
    made: DfxAppProvider, github: GitHub, change: str, code: str
) -> None:
    """Findings 2 and 3 of Review 2 of #4187 at 1b96196d, by their cause: GitHub takes `workflows: write` back or
    suspends the installation, and no verification of the provider has seen it yet. The next write's token is minted
    at that moment, so GitHub refuses it (`422` `not_granted`, `403` `forbidden`), for the merge writer and for a client
    made before alike; nothing of the larger scope is kept. Red at 1b96196d: the kept token went on being handed out."""
    made.writer_token("merge.workflows", "DFXswiss/agent", tenant=TENANT)
    client = made.role("writer").client("merge.workflows", "DFXswiss/agent", tenant=TENANT, authorization=_merge())
    client.request("GET", "/repos/DFXswiss/agent/pulls/7")
    if change == "revoke":
        github.installation["permissions"]["workflows"] = "read"
    else:
        github.installation["suspended_at"] = "2027-01-01T00:00:00Z"
    sent = len(github.requests())
    with pytest.raises(DfxAppError) as raised:
        made.writer_token("merge.workflows", "DFXswiss/agent", tenant=TENANT)
    assert raised.value.code == code
    with pytest.raises(DfxAppError) as raised:
        client.request("GET", "/repos/DFXswiss/agent/pulls/7")
    assert (raised.value.code, raised.value.unsent) == (code, True)
    assert len(github.requests()) == sent
    assert not _wider(made)


@pytest.mark.parametrize("answered", [{**FULL}, {"workflows": "write", "metadata": "read"}])
def test_the_mint_of_workflows_write_names_no_more_and_no_less_than_asked(
    made: DfxAppProvider, github: GitHub, answered: dict[str, str]
) -> None:
    """GitHub's answer to the exchange must name exactly the asked permissions, also for the token that is never kept:
    one that names more or less is refused (`scope_mismatch`) and not used."""

    def mint(body: dict[str, object], token: str) -> tuple[int, dict[str, object]]:
        return 201, {
            "token": token,
            "expires_at": "2027-01-15T09:00:00Z",
            "permissions": answered,
            "repository_selection": "selected",
            "repositories": [{"full_name": "DFXswiss/agent"}],
        }

    github.mint = mint
    with pytest.raises(DfxAppError) as raised:
        made.writer_token("merge.workflows", "DFXswiss/agent", tenant=TENANT)
    assert raised.value.code == "scope_mismatch"
    assert not made.kept_keys()


# --- the requests -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "code"),
    [
        ("/repos/DFXswiss/app/pulls/1", "cross_repo"),
        ("/repos/DFXswiss/agent-other/pulls/1", "cross_repo"),
        ("/app/installations", "path_refused"),
        ("/installation/repositories", "path_refused"),
        ("/orgs/DFXswiss/members", "path_refused"),
        ("/repos/DFXswiss/agent/../app/pulls/1", "path_refused"),
        ("/repos/DFXswiss/agent/./pulls/1", "path_refused"),
        ("/repos/DFXswiss/agent/pulls/1%2F..", "path_refused"),
        ("/repos/DFXswiss/agent/pulls/1?x=1", "path_refused"),
        ("https://api.github.com/repos/DFXswiss/agent", "path_refused"),
    ],
)
def test_a_client_never_leaves_its_repository(made: DfxAppProvider, github: GitHub, path: str, code: str) -> None:
    client = made.role("reader").client("pulls.read", "DFXswiss/agent", tenant=TENANT)
    with pytest.raises(DfxAppError) as raised:
        client.request("GET", path)
    assert raised.value.code == code
    assert not github.requests()


def test_a_changed_name_brings_a_client_to_no_other_repository(made: DfxAppProvider, github: GitHub) -> None:
    """`repo` of a client can be changed after it was made; the key of its token cannot, and it alone decides, on an
    ordinary request and when the token is renewed."""
    client = made.role("coordinator").client("pull.comment", "DFXswiss/agent", tenant=TENANT)
    client.repo = "DFXswiss/app"
    own, other = "/repos/DFXswiss/agent/issues/1/comments", "/repos/DFXswiss/app/issues/1/comments"
    for minted in (1, 2):
        for method in ("GET", "POST"):
            with pytest.raises(DfxAppError) as raised:
                client.request(method, other, json={"body": "x"} if method == "POST" else None)
            assert raised.value.code == "cross_repo"
        client.request("POST", own, json={"body": "x"})
        assert [mint.body["repositories"] for mint in github.mints()] == [["agent"]] * minted
        github.clock[0] += 3600  # the token has ended
    assert [call.path for call in github.requests()] == [own] * 2


def test_the_operation_of_a_client_takes_no_other_one(made: DfxAppProvider, github: GitHub) -> None:
    """`operation` of a client only reads what the client was made for: an assignment is refused, so a client of an
    operation that writes one text never gets the write rules of another one."""
    client = made.role("coordinator").client("pull.comment", "DFXswiss/agent", tenant=TENANT)
    other = made.identity.operations["measuring.results"]
    with pytest.raises(AttributeError):
        client.operation = other  # type: ignore[misc]
    assert client.operation.name == "pull.comment"
    own = "/repos/DFXswiss/agent/issues/1/comments"
    with pytest.raises(DfxAppError) as raised:
        client.request("POST", "/repos/DFXswiss/agent/git/refs", json={"ref": "refs/heads/measuring/results"})
    assert (raised.value.code, github.requests()) == ("path_refused", [])
    client.request("POST", own, json={"body": "x"})
    assert [call.path for call in github.requests()] == [own]


@pytest.mark.parametrize("verb", ["cancel", "rerun", "rerun-failed-jobs", "approve"])
def test_the_runs_operation_writes_exactly_these_paths_of_one_run(
    made: DfxAppProvider, github: GitHub, verb: str
) -> None:
    client = made.role("coordinator").client("actions.runs", "DFXswiss/agent", tenant=TENANT)
    client.request("POST", f"/repos/DFXswiss/agent/actions/runs/1/{verb}")
    assert [(call.method, call.path) for call in github.requests()] == [
        ("POST", f"/repos/DFXswiss/agent/actions/runs/1/{verb}")
    ]


@pytest.mark.parametrize(
    ("use", "method", "path"),
    [
        ("coordinator:actions.runs", "POST", "/repos/DFXswiss/agent/actions/runs/1/force-cancel"),
        ("coordinator:actions.runs", "POST", "/repos/DFXswiss/agent/actions/runs/x/approve"),
        ("coordinator:actions.runs", "POST", "/repos/DFXswiss/agent/actions/runs/1/pending_deployments"),
        ("coordinator:actions.runs", "PUT", "/repos/DFXswiss/agent/actions/runs/1/approve"),
        ("coordinator:actions.runs", "DELETE", "/repos/DFXswiss/agent/actions/runs/1"),
        ("coordinator:actions.dispatch", "POST", "/repos/DFXswiss/agent/actions/runs/1/approve"),
        ("reader:pulls.read", "POST", "/repos/DFXswiss/agent/issues/1/comments"),
        ("coordinator:status.hub", "POST", "/repos/DFXswiss/agent/git/refs"),
        ("coordinator:status.hub", "PATCH", "/repos/DFXswiss/agent/git/refs/heads/develop"),
        ("coordinator:status.hub", "PUT", "/repos/DFXswiss/agent/pulls/7/merge"),
        ("coordinator:actions.dispatch", "POST", "/repos/DFXswiss/agent/actions/runs/1/rerun"),
        ("coordinator:pull.comment", "DELETE", "/repos/DFXswiss/agent/issues/comments/1"),
        ("writer:merge", "PATCH", "/repos/DFXswiss/agent/git/refs/heads/develop"),
        ("writer:merge", "POST", "/repos/DFXswiss/agent/merges"),
        ("writer:merge", "PUT", "/repos/DFXswiss/agent/contents/README.md"),
        ("approval:approval.check", "POST", "/repos/DFXswiss/agent/statuses/" + HEAD),
    ],
)
def test_a_write_outside_the_operations_paths_is_refused(
    made: DfxAppProvider, github: GitHub, use: str, method: str, path: str
) -> None:
    role, operation = use.split(":")
    client = made.role(role).client(operation, "DFXswiss/agent", tenant=TENANT, authorization=_merge())
    with pytest.raises(DfxAppError) as raised:
        client.request(method, path, json={"sha": HEAD})
    assert raised.value.code == "path_refused"
    assert not github.requests()


def test_a_get_may_be_conditional_and_a_comparison_is_no_path_step(made: DfxAppProvider, github: GitHub) -> None:
    client = made.role("reader").client("pulls.read", "DFXswiss/agent", tenant=TENANT)
    path = "/repos/DFXswiss/agent/compare/a...b"
    github.answers[("GET", path)] = (200, {"files": []}, {"etag": 'W/"9"', "link": '<x>; rel="next"'})
    answer = client.request("GET", path, etag='W/"8"')
    assert (answer.etag, answer.link, answer.json) == ('W/"9"', '<x>; rel="next"', True)
    assert github.requests()[-1].if_none_match == 'W/"8"'
    github.answers[("GET", path)] = (304, None, {})
    assert client.request("GET", path, etag='W/"9"').status == 304


def test_a_merge_needs_an_authorization_of_exactly_its_repository(made: DfxAppProvider, github: GitHub) -> None:
    with pytest.raises(DfxAppError) as raised:
        made.role("writer").client("merge", "DFXswiss/agent", tenant=TENANT)
    assert raised.value.code == "authorization_missing"
    with pytest.raises(DfxAppError) as raised:
        made.role("writer").client("merge", "DFXswiss/agent", tenant=TENANT, authorization=_merge("DFXswiss/app"))
    assert raised.value.code == "authorization_mismatch"
    assert not github.calls


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/repos/DFXswiss/agent/pulls/8/merge", {"sha": HEAD}),
        ("/repos/DFXswiss/agent/pulls/7/merge", {"sha": "b" * 40}),
        ("/repos/DFXswiss/agent/pulls/7/merge", {}),
        ("/repos/DFXswiss/agent/pulls/7/merge", None),
    ],
)
def test_a_merge_goes_only_to_the_authorized_pull_request_and_head(
    made: DfxAppProvider, github: GitHub, path: str, body: object
) -> None:
    client = made.role("writer").client("merge", "DFXswiss/agent", tenant=TENANT, authorization=_merge())
    with pytest.raises(DfxAppError) as raised:
        client.request("PUT", path, json=body)
    assert raised.value.code == "authorization_mismatch"
    assert not github.requests()


def test_the_authorized_merge_is_sent(made: DfxAppProvider, github: GitHub) -> None:
    github.answers[("PUT", "/repos/DFXswiss/agent/pulls/7/merge")] = (200, {"merged": True, "sha": "c" * 40}, {})
    client = made.role("writer").client("merge", "DFXswiss/agent", tenant=TENANT, authorization=_merge())
    answer = client.request("PUT", "/repos/DFXswiss/agent/pulls/7/merge", json={"sha": HEAD, "merge_method": "squash"})
    assert (answer.status, answer.data["merged"]) == (200, True)
    (call,) = github.requests()
    assert call.body == {"sha": HEAD, "merge_method": "squash"}


@pytest.mark.parametrize("context", ["agent/approval", "Agent/Approval", " agent/approval "])
def test_no_coordinator_writes_a_status_named_like_the_approval_check(
    made: DfxAppProvider, github: GitHub, context: str
) -> None:
    client = made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)
    with pytest.raises(DfxAppError) as raised:
        client.request("POST", f"/repos/DFXswiss/agent/statuses/{HEAD}", json={"state": "success", "context": context})
    assert raised.value.code == "approval_forgery"
    assert not github.requests()


def test_the_coordinator_writes_its_own_status_and_the_approval_role_its_check(
    made: DfxAppProvider, github: GitHub
) -> None:
    status = made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)
    status.request("POST", f"/repos/DFXswiss/agent/statuses/{HEAD}", json={"state": "success", "context": "agent/hub"})
    check = made.role("approval").client("approval.check", "DFXswiss/agent", tenant=TENANT)
    check.request("POST", "/repos/DFXswiss/agent/check-runs", json={"name": "agent/approval", "head_sha": HEAD})
    assert [call.path for call in github.requests()] == [
        f"/repos/DFXswiss/agent/statuses/{HEAD}",
        "/repos/DFXswiss/agent/check-runs",
    ]


def _holds() -> None:
    """The check of a caller whose call still holds."""


def test_the_base_merge_of_a_pull_request_is_all_its_operation_sends(made: DfxAppProvider, github: GitHub) -> None:
    client = made.role("coordinator").client("pull.base", "DFXswiss/agent", tenant=TENANT)
    path = "/repos/DFXswiss/agent/pulls/7/update-branch"
    client.request("PUT", path, json={"expected_head_sha": HEAD}, check=_holds)
    assert [(call.method, call.path, call.body) for call in github.requests()] == [
        ("PUT", path, {"expected_head_sha": HEAD})
    ]
    for body in (None, {}, {"expected_head_sha": "abc"}, {"expected_head_sha": 7}, {"expected_head_sha": HEAD, "x": 1}):
        with pytest.raises(DfxAppError, match="body_refused"):
            client.request("PUT", path, json=body, check=_holds)
    for method, other in (
        ("PUT", "pulls/7/merge"),
        ("POST", "merges"),
        ("PATCH", "git/refs/heads/develop"),
        ("PUT", "contents/README.md"),
        ("POST", "pulls/7/update-branch"),
    ):
        with pytest.raises(DfxAppError, match="path_refused"):
            client.request(method, f"/repos/DFXswiss/agent/{other}", json={"expected_head_sha": HEAD}, check=_holds)
    assert len(github.requests()) == 1


def test_a_base_merge_is_checked_after_its_token_and_right_before_its_send(
    made: DfxAppProvider, github: GitHub
) -> None:
    """ADR-1660 section 4: what the call rests on may change while the token is minted, so no such call goes without a
    check, the check runs once the token is there, and what it raises leaves the call unsent."""
    client = made.role("coordinator").client("pull.base", "DFXswiss/agent", tenant=TENANT)
    path, body = "/repos/DFXswiss/agent/pulls/7/update-branch", {"expected_head_sha": HEAD}
    with pytest.raises(DfxAppError, match="authorization_missing"):
        client.request("PUT", path, json=body)
    seen: list[tuple[int, int]] = []

    def changed() -> None:
        seen.append((len(github.mints()), len(github.requests())))
        raise LookupError("the pull request was retargeted")

    with pytest.raises(LookupError):
        client.request("PUT", path, json=body, check=changed)
    assert seen == [(1, 0)]
    assert not github.requests()


def test_a_base_merge_github_answers_with_401_is_not_sent_again_on_the_same_check(
    made: DfxAppProvider, github: GitHub
) -> None:
    """One check allows one send: other requests go once more with a new token, and while that is minted the pull
    request may change again. Its caller judges and orders it anew."""
    client = made.role("coordinator").client("pull.base", "DFXswiss/agent", tenant=TENANT)
    path, checked = "/repos/DFXswiss/agent/pulls/7/update-branch", []
    github.answers[("PUT", path)] = (401, {"message": "Bad credentials"}, {})
    with pytest.raises(DfxAppError, match="unauthorized"):
        client.request("PUT", path, json={"expected_head_sha": HEAD}, check=lambda: checked.append(True))
    assert checked == [True]
    assert len(github.requests()) == 1


DISPLAYED = {
    "name": "test",
    "status": "in_progress",
    "details_url": "https://github.com/DFXswiss/agent/actions/runs/1",
    "output": {"title": "running", "summary": "running"},
}


def test_the_coordinator_shows_a_run_and_changes_what_it_shows(made: DfxAppProvider, github: GitHub) -> None:
    client = made.role("coordinator").client("run.display", "DFXswiss/agent", tenant=TENANT)
    client.request("POST", "/repos/DFXswiss/agent/check-runs", json={**DISPLAYED, "head_sha": HEAD})
    client.request("PATCH", "/repos/DFXswiss/agent/check-runs/7", json=DISPLAYED)
    assert [(call.method, call.path) for call in github.requests()] == [
        ("POST", "/repos/DFXswiss/agent/check-runs"),
        ("PATCH", "/repos/DFXswiss/agent/check-runs/7"),
    ]


@pytest.mark.parametrize(
    ("name", "code"),
    [
        ("agent/approval", "approval_forgery"),
        ("Agent/Approval", "approval_forgery"),
        ("agent/ci", "display_forgery"),
        ("agent/hub", "display_forgery"),
        ("release gate", "display_forgery"),
        ("Release Record", "display_forgery"),
        ("heavy test rows", "display_forgery"),
        ("test (workflow_dispatch)", "display_forgery"),
        (" agent/approval", "body_refused"),
        ("", "body_refused"),
        (None, "body_refused"),
    ],
)
@pytest.mark.parametrize("method", ["POST", "PATCH"])
def test_no_display_carries_the_name_of_a_verdict(
    made: DfxAppProvider, github: GitHub, method: str, name: str | None, code: str
) -> None:
    """ADR-3794: neither a new check run nor a change of one - of the approval's as well - says a verdict's name."""
    client = made.role("coordinator").client("run.display", "DFXswiss/agent", tenant=TENANT)
    body = {**DISPLAYED, "name": name, "status": "completed", "conclusion": "success"}
    path = "/repos/DFXswiss/agent/check-runs"
    sent = (path, {**body, "head_sha": HEAD}) if method == "POST" else (f"{path}/7", body)
    with pytest.raises(DfxAppError) as raised:
        client.request(method, sent[0], json=sent[1])
    assert raised.value.code == code
    # and an update may not leave the name out, which would keep the approval's own
    unnamed = {key: value for key, value in body.items() if key != "name"}
    with pytest.raises(DfxAppError, match="body_refused"):
        client.request("PATCH", f"{path}/7", json=unnamed)
    assert not github.requests()


REPORTED = {
    "name": "agent/ci",
    "status": "completed",
    "conclusion": "success",
    "details_url": "https://agent.invented.example/o/1/t/2?tab=ci",
    "external_id": "0123456789ab",
    "output": {"title": "agent/ci: passed", "summary": "[0123456789ab] 2 of 2 passed"},
}


def test_the_ci_controller_reports_its_checks_and_changes_them(made: DfxAppProvider, github: GitHub) -> None:
    client = made.role("coordinator").client("ci.checks", "DFXswiss/agent", tenant=TENANT)
    client.request("POST", "/repos/DFXswiss/agent/check-runs", json={**REPORTED, "head_sha": HEAD})
    client.request("PATCH", "/repos/DFXswiss/agent/check-runs/7", json=REPORTED)
    assert [(call.method, call.path) for call in github.requests()] == [
        ("POST", "/repos/DFXswiss/agent/check-runs"),
        ("PATCH", "/repos/DFXswiss/agent/check-runs/7"),
    ]


@pytest.mark.parametrize(
    ("name", "code"),
    [
        ("agent/approval", "approval_forgery"),
        ("Agent/Approval", "approval_forgery"),
        ("agent/light-checks", "verdict_forgery"),
        ("agent/migrations", "verdict_forgery"),
        ("agent/hub", "verdict_forgery"),
        ("release gate", "verdict_forgery"),
        ("heavy test rows", "verdict_forgery"),
        ("test", "verdict_forgery"),
        (None, "body_refused"),
    ],
)
@pytest.mark.parametrize("method", ["POST", "PATCH"])
def test_the_ci_controller_writes_no_other_verdict(
    made: DfxAppProvider, github: GitHub, method: str, name: str | None, code: str
) -> None:
    """ADR-4550: the boundary of trust of `ci.checks` (`ci_checks.refusal`); nothing of it reaches GitHub."""
    client = made.role("coordinator").client("ci.checks", "DFXswiss/agent", tenant=TENANT)
    path, body = "/repos/DFXswiss/agent/check-runs", {**REPORTED, "name": name}
    sent = (path, {**body, "head_sha": HEAD}) if method == "POST" else (f"{path}/7", body)
    with pytest.raises(DfxAppError) as raised:
        client.request(method, sent[0], json=sent[1])
    assert raised.value.code == code
    unnamed = {key: value for key, value in REPORTED.items() if key != "name"}
    with pytest.raises(DfxAppError, match="body_refused"):
        client.request("PATCH", f"{path}/7", json=unnamed)
    assert not github.requests()


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", f"/repos/DFXswiss/agent/statuses/{HEAD}"),
        ("POST", "/repos/DFXswiss/agent/check-suites"),
        ("POST", "/repos/DFXswiss/agent/check-runs/7/rerequest"),
        ("DELETE", "/repos/DFXswiss/agent/check-runs/7"),
    ],
)
def test_the_operation_of_the_ci_controller_writes_check_runs_alone(
    made: DfxAppProvider, github: GitHub, method: str, path: str
) -> None:
    client = made.role("coordinator").client("ci.checks", "DFXswiss/agent", tenant=TENANT)
    with pytest.raises(DfxAppError):
        client.request(method, path, json={"state": "success", "context": "agent/ci"})
    assert not github.requests()


def test_graphql_follows_the_operations_rules(made: DfxAppProvider, github: GitHub) -> None:
    reader = made.role("reader").client("pulls.read", "DFXswiss/agent", tenant=TENANT)
    reader.graphql("query { rateLimit { remaining resetAt } }")
    for refused in ("mutation { mergePullRequest(input: {pullRequestId: 1}) { clientMutationId } }",):
        with pytest.raises(DfxAppError) as raised:
            reader.graphql(refused)
        assert raised.value.code == "graphql_refused"
    with pytest.raises(DfxAppError) as raised:
        made.role("coordinator").client("pull.comment", "DFXswiss/agent", tenant=TENANT).graphql("query { x }")
    assert raised.value.code == "graphql_refused"
    writer = made.role("writer").client("merge", "DFXswiss/agent", tenant=TENANT, authorization=_merge())
    writer.graphql(ENQUEUE, {"id": "PR_1", "head": HEAD})
    writer.graphql(DEQUEUE, {"id": "PR_1"})
    for mismatch in (
        (ENQUEUE, {"id": "PR_1", "head": "b" * 40}),  # another head
        (ENQUEUE, {"id": "PR_2", "head": HEAD}),  # another pull request with the authorized head
        (DEQUEUE, {"id": "PR_2"}),  # another pull request out of the queue
        (DEQUEUE, {}),
    ):
        with pytest.raises(DfxAppError) as raised:
            writer.graphql(*mismatch)
        assert raised.value.code == "authorization_mismatch"
    without_node = made.role("writer").client(
        "merge", "DFXswiss/agent", tenant=TENANT, authorization=Authorization("req-2", "DFXswiss/agent", 7, HEAD)
    )
    for mutation in (ENQUEUE, DEQUEUE):
        with pytest.raises(DfxAppError) as raised:
            without_node.graphql(mutation, {"id": "PR_1", "head": HEAD})
        assert raised.value.code == "authorization_mismatch"
    for refused in (
        "mutation { mergePullRequest(input: {pullRequestId: 1}) { clientMutationId } }",
        "mutation { updateRef(input: {refId: 1, oid: 2, force: true}) { clientMutationId } }",
    ):
        with pytest.raises(DfxAppError) as raised:
            writer.graphql(refused)
        assert raised.value.code == "graphql_refused"
    assert len([call for call in github.requests() if call.path == "/graphql"]) == 3


def test_the_lifecycle_operation_sends_only_ready_and_draft_and_no_rest_write(
    made: DfxAppProvider, github: GitHub
) -> None:
    client = made.role("coordinator").client("pull.lifecycle", "DFXswiss/agent", tenant=TENANT)
    client.graphql(READY, {"id": "PR_1"})
    client.graphql(DRAFT, {"id": "PR_1"})
    for refused in (
        ENQUEUE,
        "mutation { updateRef(input: {refId: 1, oid: 2, force: true}) { clientMutationId } }",
        "mutation { createCommitOnBranch(input: {}) { clientMutationId } }",
    ):
        with pytest.raises(DfxAppError) as raised:
            client.graphql(refused, {"id": "PR_1", "head": HEAD})
        assert raised.value.code == "graphql_refused"
    for method, path in (("PUT", "/repos/DFXswiss/agent/contents/x"), ("PATCH", "/repos/DFXswiss/agent/git/refs/x")):
        with pytest.raises(DfxAppError) as raised:
            client.request(method, path, json={"sha": HEAD})
        assert raised.value.code == "path_refused"
    assert len(github.requests()) == 2


# --- the quota ----------------------------------------------------------------------------------------------------


def test_one_rate_limit_holds_every_operation_of_the_installation(made: DfxAppProvider, github: GitHub) -> None:
    client = made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)
    reset = int(github.clock[0]) + 600
    github.answers[("GET", "/repos/DFXswiss/agent")] = (
        403,
        {"message": "API rate limit exceeded for installation ID 4242."},
        {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(reset), "x-ratelimit-limit": "15000"},
    )
    with pytest.raises(DfxAppError) as raised:
        client.request("GET", "/repos/DFXswiss/agent")
    assert (raised.value.code, raised.value.reset_at) == ("rate_limited", reset)
    sent = len(github.calls)
    with pytest.raises(DfxAppError) as raised:
        made.role("writer").client("merge", "DFXswiss/app", tenant=TENANT, authorization=_merge("DFXswiss/app"))
    assert (raised.value.code, raised.value.unsent) == ("throttled", True)
    assert len(github.calls) == sent
    assert made.status()["quota"] == "throttled"
    github.clock[0] = reset + 1
    made.role("writer").client("merge", "DFXswiss/app", tenant=TENANT, authorization=_merge("DFXswiss/app"))


@pytest.mark.parametrize("hangs", ["token", "verification"])
def test_ready_never_waits_for_a_request_to_github(github: GitHub, key: rsa.RSAPrivateKey, hangs: str) -> None:
    """ADR-1191: a request path asks `ready` and `paused`; another thread's mint or verification holds the provider's
    lock for as long as GitHub takes."""
    slow, entered, release = threading.Event(), threading.Event(), threading.Event()
    answer = github.handler

    def handler(request: httpx.Request) -> httpx.Response:
        if slow.is_set():
            entered.set()
            assert release.wait(10)
        return answer(request)

    github.handler = handler  # type: ignore[method-assign]
    made = provider(github, key)
    made.verify()
    slow.set()

    def call() -> None:
        if hangs == "verification":
            made.verify()
        else:
            made.writer_token("merge", "DFXswiss/agent", tenant=TENANT)

    thread = threading.Thread(target=call)
    thread.start()
    try:
        assert entered.wait(10)
        started = time.perf_counter()
        assert (made.ready(), made.paused()) == (True, False)
        # the row `WORK dfx_app.ready_paused` of the response times judges it
        measured("dfx_app.ready_paused", time.perf_counter() - started, f"beside a hanging {hangs}")
        assert thread.is_alive()  # the answer came while the call still hangs, so it waited for no lock of it
    finally:
        release.set()
        thread.join(10)
    assert made.ready()


def test_a_refusal_ends_ready_until_a_verification_passes_again(made: DfxAppProvider, github: GitHub) -> None:
    assert not made.ready()
    made.verify()
    assert made.ready()
    made._refuse("unauthorized")
    assert not made.ready()
    made.verify()
    assert made.ready()


@pytest.mark.parametrize(
    ("error", "code", "unsent"),
    [
        (httpx.ConnectError("no"), "unreachable", True),
        (httpx.ConnectTimeout("no"), "timeout", True),
        (httpx.PoolTimeout("no"), "timeout", True),
        (httpx.ReadTimeout("no"), "timeout", False),  # GitHub may have carried it out
        (httpx.WriteTimeout("no"), "timeout", False),
        (httpx.RemoteProtocolError("no"), "unreachable", False),
        (httpx.ReadError("no"), "unreachable", False),
    ],
)
def test_only_a_request_that_never_left_the_hub_is_named_unsent(
    made: DfxAppProvider, monkeypatch: pytest.MonkeyPatch, error: Exception, code: str, *, unsent: bool
) -> None:
    client = made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)

    def failing(*_args: object, **_kwargs: object) -> None:
        raise error

    monkeypatch.setattr(made._http, "stream", failing)
    with pytest.raises(DfxAppError) as raised:
        client.request("POST", f"/repos/DFXswiss/agent/statuses/{HEAD}", json={})
    assert (raised.value.code, raised.value.unsent) == (code, unsent)
    made._tokens.clear()  # the write needs a new token first: whatever its mint met, the write was not sent
    with pytest.raises(DfxAppError) as raised:
        client.request("POST", f"/repos/DFXswiss/agent/statuses/{HEAD}", json={})
    assert (raised.value.code, raised.value.unsent) == (code, True)


# --- the echo of the hub's own writes (ADR-2032 S1b) --------------------------------------------------------------


def test_the_echo_takes_a_write_once_the_provider_read_its_streamed_answer(
    github: GitHub, key: rsa.RSAPrivateKey
) -> None:
    """The provider reads every answer as a stream (`_exchange`) and hands the body it read to the echo: a mutation is a
    write once its answer is read, one GitHub refused with `errors` is none, and the verification's `GET /app` names
    the App's bot as the actor of the exit `dfx_app`, so another account's Ready settles nothing. The double's answers
    are wrapped in a stream nothing has read, as GitHub's arrive."""

    def streamed(request: httpx.Request) -> httpx.Response:
        answer = github.handler(request)
        return httpx.Response(answer.status_code, headers=answer.headers, stream=httpx.ByteStream(answer.content))

    made = provider(github, key, transport=httpx.MockTransport(streamed))
    github_echo.ECHO.switch(True)
    client = made.role("coordinator").client("pull.lifecycle", "DFXswiss/agent", tenant=TENANT)
    client.graphql(READY, {"id": "PR_1"})
    assert github_echo.ECHO.open_count() == 1
    github.answers[("POST", "/graphql")] = (200, {"errors": [{"message": "not a draft"}]}, {})
    with contextlib.suppress(DfxAppError):
        client.graphql(DRAFT, {"id": "PR_1"})
    assert github_echo.ECHO.open_count() == 1
    later = datetime.now(UTC) + timedelta(seconds=1)
    ready = (("ready", "", "node:PR_1"),)
    github_echo.ECHO.arrived(1, later, github_echo.Arrival(None, later, ready, None, "a-person"))
    assert github_echo.ECHO.open_count() == 1
    github_echo.ECHO.arrived(2, later, github_echo.Arrival(None, later, ready, None, "dfx-agent[bot]"))
    assert github_echo.ECHO.writes() == {("dfx_app", "ready", "echoed"): 1}


# --- no secret anywhere -------------------------------------------------------------------------------------------


def test_no_token_or_key_appears_in_a_repr_an_error_a_status_or_a_log_line(
    made: DfxAppProvider, github: GitHub, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    client = made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)
    github.answers[("GET", "/repos/DFXswiss/agent")] = (401, {"message": "Bad credentials"}, {})
    with pytest.raises(DfxAppError) as raised:
        client.request("GET", "/repos/DFXswiss/agent")
    tokens = {call.authorization.removeprefix("Bearer ") for call in github.calls}
    shown = " ".join(
        [repr(made), repr(client), repr(made.role("writer")), str(raised.value), repr(made.status()), caplog.text]
        + [repr(key) for key in made.kept_keys()]
    )
    assert not any(token in shown for token in tokens)
    assert not hasattr(client, "token")
    assert "PRIVATE" not in shown


# --- parity across the selected repositories --------------------------------------------------------------------------


@pytest.mark.parametrize("repo", REPOS)
def test_every_operation_works_on_every_selected_repository_with_the_narrow_token_of_its_permissions(
    made: DfxAppProvider, github: GitHub, repo: str
) -> None:
    """Every operation gets a token of exactly its permissions on exactly this repository (ADR-1759). Operations of one
    role with the same permissions share that kept token, one key of `provider.TokenKey` per role, repository and set
    of permissions, as `pull.comment` and `pull.text` (#2319) do; operations of different permissions never share one,
    and the token an operation carries is the one minted with the permissions of its key."""
    operations = identity_file.load().operations
    used: dict[tuple[str, tuple[tuple[str, str], ...]], set[str]] = {}
    for name, operation in operations.items():
        authorization = _merge(repo) if operation.protected else None
        client = made.role(operation.role).client(name, repo, tenant=TENANT, authorization=authorization)
        client.request("GET", f"/repos/{repo}/pulls/7")
        key = (operation.role, tuple(sorted(operation.permissions.items())))
        used.setdefault(key, set()).add(github.requests()[-1].authorization)
        other = next(other for other in REPOS if other != repo)
        with pytest.raises(DfxAppError):
            client.request("GET", f"/repos/{other}/pulls/7")
    mints = github.mints()
    assert len(mints) == len(used)
    assert all(mint.body["repositories"] == [repo.split("/")[1]] for mint in mints)
    assert sorted(tuple(sorted(mint.body["permissions"].items())) for mint in mints) == sorted(
        permissions for _role, permissions in used
    )
    tokens = {token for kept in used.values() for token in kept}
    assert all(len(kept) == 1 for kept in used.values())
    assert len(tokens) == len(used)
    assert {call.authorization for call in github.requests()} == tokens
    minted_with = {
        f"Bearer {token}": tuple(sorted(mint.body["permissions"].items()))
        for token, mint in zip(github.issued, mints, strict=True)
    }
    assert all(minted_with[token] == permissions for (_role, permissions), kept in used.items() for token in kept)
