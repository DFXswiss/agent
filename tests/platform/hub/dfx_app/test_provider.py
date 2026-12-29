"""U-HUB-dfx-app (ADR-1759 sections 2 to 6): the hub's shared credential provider of the one GitHub App of DFX Agent.

GitHub is the inert double of `support.py`; nothing leaves the process. Covered: the identity binding (cold, warm,
stale, every mismatch, the pinned account), the organization's own binding of the App (none, withdrawn, unreadable),
the scope (role, tenant, the installation's account, the repositories the organization selected, permissions), the
same code for two organizations with different decisions and every cross-organization refusal, the exact
least-privilege mint and its check, the isolation of tokens per key, the refusal of a personal token or a widened
answer, the protected merge with its authorization, approval forgery, the GraphQL rules, the one shared quota, a 401,
and that no key or token appears in any repr, error or log line. The parity test runs every operation on every
repository of the double's selection.
"""

from __future__ import annotations

import contextlib
import itertools
import logging
import threading
import time
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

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
    VERIFY_SECONDS,
    Authorization,
    DfxAppError,
    DfxAppProvider,
    TokenKey,
    Verified,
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
        ({"account": {"login": "DFXswiss", "type": "Organization"}}, "installation_mismatch"),
        ({"account": {"id": 1001, "login": "../x", "type": "Organization"}}, "installation_mismatch"),
        ({"account": "DFXswiss"}, "installation_mismatch"),
        ({"target_type": "User"}, "installation_mismatch"),
        ({"suspended_at": "2026-12-19T00:00:00Z"}, "installation_suspended"),
    ],
)
def test_an_unexpected_or_stale_installation_is_refused(
    made: DfxAppProvider, github: GitHub, change: dict[str, object], code: str
) -> None:
    github.installation.update(change)
    with pytest.raises(DfxAppError) as raised:
        made.verify()
    assert raised.value.code == code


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
    assert len(github.mints()) == 2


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


def test_a_permission_taken_back_between_the_check_and_the_token_never_gives_the_wider_token(
    made: DfxAppProvider, github: GitHub
) -> None:
    """Security (Review 2 of #4101, finding 2): the merge writer's token (`writer_token`) checks the grant and takes its
    token under one state. A verification that takes `workflows` back on another thread right after the check comes
    wholly after the token was taken, never between; it then drops the kept token of `merge.workflows`, so no later ask
    gets it, while the token of `merge`, within the grant, stays."""
    made.writer_token("merge.workflows", "DFXswiss/agent", tenant=TENANT)
    made.writer_token("merge", "DFXswiss/agent", tenant=TENANT)
    github.installation["permissions"] = {**FULL, "workflows": "read"}  # the organization takes `workflows` back
    events: list[str] = []
    revoking: list[threading.Thread] = []
    taking = made._token

    def revoke() -> None:
        made.verify()
        events.append("revoked")

    def token(key: TokenKey, repo: str, permissions: Mapping[str, str]) -> str:
        if not revoking:  # right after the check of the grant, before the kept token is looked up
            revoking.append(threading.Thread(target=revoke))
            revoking[0].start()
            revoking[0].join(0.5)  # it finishes here unless the provider holds its state for the writer's token
        return taking(key, repo, permissions)

    made._token = token  # type: ignore[method-assign]
    try:
        made.writer_token("merge.workflows", "DFXswiss/agent", tenant=TENANT)
        events.append("given")
    except DfxAppError as refused:
        events.append(refused.code)
    finally:
        for thread in revoking:
            thread.join(10)
    assert events != ["revoked", "given"], events  # never the wider token after it was taken back
    assert sorted(events) == ["given", "revoked"]
    assert not [key for key in made.kept_keys() if ("workflows", "write") in key.permissions]
    with pytest.raises(DfxAppError) as raised:
        made.writer_token("merge.workflows", "DFXswiss/agent", tenant=TENANT)
    assert (raised.value.code, raised.value.message) == ("permission_missing", "workflows")
    minted = len(github.mints())
    made.writer_token("merge", "DFXswiss/agent", tenant=TENANT)
    assert len(github.mints()) == minted  # the token within the grant is kept as before


STATUS = f"/repos/DFXswiss/agent/statuses/{HEAD}"
HUB_STATUS = {"state": "success", "context": "agent/hub"}


@pytest.mark.parametrize("kept", [True, False])
def test_a_client_made_before_a_revocation_never_gets_the_wider_token_again(
    made: DfxAppProvider, github: GitHub, kept: bool
) -> None:
    """Security (Review 2 of #4187, finding 2): a client made while the installation granted `statuses: write` asks for
    its token at every request (`ScopedClient._sent`). Once a verification confirmed that the organization took it
    back, the client gets no token: neither the kept one (dropped by the verification) nor a new one, although GitHub's
    exchange still answers with the old scope - nothing is minted and nothing is sent. Red at f3c694c5: the client
    minted again and the provider kept and used the token without comparing it with the verified grant."""
    client = made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)
    client.request("POST", STATUS, json=HUB_STATUS)
    if not kept:
        github.clock[0] += 3600  # the kept token is due for renewal, the verification is stale
    github.installation["permissions"] = {**FULL, "statuses": "read"}  # the organization takes `statuses` back
    made.verify()
    minted, sent = len(github.mints()), len(github.requests())
    with pytest.raises(DfxAppError) as raised:
        client.request("POST", STATUS, json=HUB_STATUS)
    assert (raised.value.code, raised.value.message) == ("permission_missing", "statuses")
    assert (len(github.mints()), len(github.requests())) == (minted, sent)
    assert not made.kept_keys()


def test_a_refresh_inside_the_token_that_finds_a_downgrade_hands_out_nothing(
    made: DfxAppProvider, github: GitHub
) -> None:
    """Security (Review 2 of #4187, finding 2): the client's grant was checked when it was made; at its next request
    both its token and the verification are stale, and the refresh inside `_token` finds that the organization took
    `statuses` back. No token is minted on the old check. Red at f3c694c5: the refresh dropped nothing to compare with
    and the new token of the old scope was minted, kept and used."""
    client = made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=TENANT)
    github.clock[0] += VERIFY_SECONDS + 3600
    github.installation["permissions"] = {**FULL, "statuses": "read"}
    minted = len(github.mints())
    with pytest.raises(DfxAppError) as raised:
        client.request("POST", STATUS, json=HUB_STATUS)
    assert raised.value.code == "permission_missing"
    assert len(github.mints()) == minted
    assert not github.requests()
    assert made.status()["dfx_app"] == "verified"  # the refresh passed; only the token is refused


def test_a_verification_that_confirms_a_downgrade_during_a_mint_keeps_no_wider_token(
    made: DfxAppProvider, github: GitHub
) -> None:
    """Every order of minting and verification: a verification on another thread that confirms the downgrade while
    GitHub mints waits for the mint (the provider's lock), then drops what was minted; the token minted before the
    downgrade was confirmed is the last one handed out, and nothing of the wider scope is kept or minted again."""
    made.verify()
    revoking: list[threading.Thread] = []

    def mint(body: dict[str, object], token: str) -> tuple[int, dict[str, object]]:
        github.installation["permissions"] = {**FULL, "workflows": "read"}
        revoking.append(threading.Thread(target=made.verify))
        revoking[0].start()
        github.mint = None
        return github._token(body)

    github.mint = mint
    try:
        made.writer_token("merge.workflows", "DFXswiss/agent", tenant=TENANT)
    finally:
        for thread in revoking:
            thread.join(10)
    assert not [key for key in made.kept_keys() if ("workflows", "write") in key.permissions]
    minted = len(github.mints())
    with pytest.raises(DfxAppError) as raised:
        made.writer_token("merge.workflows", "DFXswiss/agent", tenant=TENANT)
    assert raised.value.code == "permission_missing"
    assert len(github.mints()) == minted
    made.writer_token("merge", "DFXswiss/agent", tenant=TENANT)  # within the grant: handed out


def test_an_older_answer_that_arrives_late_never_widens_a_confirmed_downgrade(made: DfxAppProvider) -> None:
    """An unclear order never widens anything: of two checks at once, the wider answer that arrives after the narrower
    one overlapped it and keeps the lower level; a check sent after both arrived brings a real grant back."""
    made.verify()
    made.writer_token("merge.workflows", "DFXswiss/agent", tenant=TENANT)
    older, newer = made._asked(), made._asked()
    made._confirm(INSTALLATION, {**FULL, "workflows": "read"}, newer)
    made._confirm(INSTALLATION, dict(FULL), older)  # the wider answer of the other check comes last
    with pytest.raises(DfxAppError) as raised:
        made.writer_token("merge.workflows", "DFXswiss/agent", tenant=TENANT)
    assert raised.value.code == "permission_missing"
    made._confirm(INSTALLATION, dict(FULL), made._asked())  # a check sent after both arrived brings it back
    made.writer_token("merge.workflows", "DFXswiss/agent", tenant=TENANT)


NARROW = {**FULL, "workflows": "read"}
"""The installation's permissions without `workflows: write`; `FULL` grants it."""


def overlapping_orders() -> list[tuple[str, ...]]:
    """Every order of two checks of one installation, `A` and `B`, each sent (`S`), evaluated by GitHub (`E`) and
    arrived (`R`) in that order, with one change of the grant (`C`) anywhere: the 20 interleavings of the two checks
    with the change at each of their 7 gaps, generated, so overlapping and consecutive checks alike."""
    orders: list[tuple[str, ...]] = []
    for mine in itertools.combinations(range(6), 3):
        steps: list[str] = []
        taken = {"A": 0, "B": 0}
        for index in range(6):
            check = "A" if index in mine else "B"
            steps.append(check + "SER"[taken[check]])
            taken[check] += 1
        orders.extend((*steps[:gap], "C", *steps[gap:]) for gap in range(7))
    return orders


ORDERS = overlapping_orders()


def _handed(made: DfxAppProvider) -> bool:
    """Whether the merge writer gets the token of `merge.workflows` now (minted when none is kept)."""
    try:
        made.writer_token("merge.workflows", "DFXswiss/agent", tenant=TENANT)
    except DfxAppError as refused:
        code = refused.code
    else:
        return True
    assert code == "permission_missing", code
    return False


def _used(client: Any) -> bool:
    """Whether the client made before the change still sends a request with its token."""
    if client is None:
        return False
    try:
        client.request("GET", "/repos/DFXswiss/agent/pulls/7")
    except DfxAppError:
        return False
    return True


def _violations(github: GitHub, made: DfxAppProvider, order: tuple[str, ...], change: str) -> list[str]:
    """Run one order of `overlapping_orders` with the change `revoke` or `grant`; every step at which the hub handed
    out, used or kept a scope wider than an arrived answer allowed, and a missing real grant after the next check.

    The hub may hold `workflows: write` only while some arrived answer that names it was evaluated by GitHub after
    every arrived answer that does not (the verification before the order counts as an answer evaluated first)."""
    before, after = (dict(FULL), dict(NARROW)) if change == "revoke" else (dict(NARROW), dict(FULL))
    github.installation["permissions"] = dict(before)
    made.verify()
    operation = identity_file.load().operations["merge.workflows"]
    client: Any = None
    if change == "revoke":
        assert _handed(made)  # a kept token of the wide scope
        role = made.role(operation.role)
        client = role.client("merge.workflows", "DFXswiss/agent", tenant=TENANT, authorization=_merge())
    now = dict(before)
    sent: dict[str, int] = {}
    answers: dict[str, tuple[int, dict[str, str]]] = {}
    arrived: list[tuple[int, bool]] = [(-1, before.get("workflows") == "write")]  # (evaluated at, wide)
    found: list[str] = []
    for place, event in enumerate(order):
        if event == "C":
            now = dict(after)
            github.installation["permissions"] = dict(after)
        elif event[1] == "S":
            sent[event[0]] = made._asked()
        elif event[1] == "E":
            answers[event[0]] = (place, dict(now))
        else:
            evaluated, answer = answers[event[0]]
            made._confirm(INSTALLATION, answer, sent[event[0]])
            made._verified = Verified(made._clock(), answer)  # as `verify` keeps its own answer after `_confirm`
            arrived.append((evaluated, answer.get("workflows") == "write"))
        narrowest = max((at for at, wide in arrived if not wide), default=-2)
        allowed = any(wide and at > narrowest for at, wide in arrived)
        wide_kept = any(("workflows", "write") in key.permissions for key in made.kept_keys())
        handed, used = _handed(made), _used(client)
        if not allowed and (handed or used or wide_kept):
            found.append(f"{' '.join(order)}: after {event} handed={handed} used={used} kept={wide_kept}")
    made.verify()  # the next check, which no other check overlaps
    if _handed(made) != (after.get("workflows") == "write"):
        found.append(f"{' '.join(order)}: after the next check the scope is not GitHub's")
    return found


@pytest.mark.parametrize("change", ["revoke", "grant"])
def test_no_order_of_two_overlapping_checks_hands_out_a_scope_github_confirmed_narrower(
    key: rsa.RSAPrivateKey, change: str
) -> None:
    """Security (Review 1 of #4187 at af5cdc00): two checks of one installation at once (the job's `verify_further` and
    the merge scope's `reach`) are evaluated by GitHub in any order around one revocation or one grant of `workflows`.
    Over every order of sending, GitHub's evaluation, arrival and the change (`overlapping_orders`), with a kept token,
    a mint at every step and, for the revocation, a client made before it: the hub never hands out, uses or keeps a
    scope wider than an arrived answer confirmed narrower, unless GitHub evaluated a wider answer after it; and after
    the next check that nothing overlaps, a real grant is there and a revocation holds. Red at af5cdc00: the answer to
    the later-numbered question was kept although GitHub evaluated it first, so its wide scope went on being handed
    out after a narrower answer arrived."""
    found: list[str] = []
    for order in ORDERS:
        fresh = GitHub()
        found += _violations(fresh, provider(fresh, key), order, change)
    assert not found, f"{len(found)} violations in {len(ORDERS)} orders:\n" + "\n".join(found[:20])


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
