"""U-HUB-dfx-app (ADR-1759 sections 2 to 6): the hub's shared credential provider of the one GitHub App of DFX Agent.

GitHub is the inert double of `support.py`; nothing leaves the process. Covered: the identity binding (cold, warm,
stale, every mismatch), the scope (role, tenant, repository, permissions), the exact least-privilege mint and its
check, the isolation of tokens per key, the refusal of a personal token or a widened answer, the protected merge with
its authorization, approval forgery, the GraphQL rules, the one shared quota, a 401, and that no key or token appears
in any repr, error or log line. The parity test runs every operation on every one of the eight core repositories.
"""

from __future__ import annotations

import logging

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub.dfx_app import identity as identity_file
from agent_hub.dfx_app.provider import (
    DEQUEUE,
    DRAFT,
    ENQUEUE,
    READY,
    VERIFY_SECONDS,
    Authorization,
    DfxAppError,
    DfxAppProvider,
)
from tests.platform.hub.dfx_app.support import (
    APP_ID,
    FULL,
    HEAD,
    INSTALLATION,
    OTHER_TENANT,
    REPOS,
    TENANT,
    GitHub,
    jwt_claims,
    provider,
)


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
        ("owner", {"login": "someone-else"}, "identity_mismatch"),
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
        ({"account": {"login": "someone-else", "type": "Organization"}}, "installation_mismatch"),
        ({"account": {"login": "DFXswiss", "type": "User"}}, "installation_mismatch"),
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


# --- the scope ----------------------------------------------------------------------------------------------------


def test_a_repository_outside_the_core_repositories_is_refused_although_the_installation_covers_it(
    made: DfxAppProvider, github: GitHub
) -> None:
    with pytest.raises(DfxAppError) as raised:
        made.role("coordinator").client("status.hub", "DFXswiss/not-a-core-repository", tenant=TENANT)
    assert raised.value.code == "repo_outside_scope"
    assert not github.calls


def test_another_tenant_is_refused(made: DfxAppProvider, github: GitHub) -> None:
    with pytest.raises(DfxAppError) as raised:
        made.role("coordinator").client("status.hub", "DFXswiss/agent", tenant=OTHER_TENANT)
    assert raised.value.code == "cross_tenant"
    assert not github.calls


def test_a_repository_of_another_account_cannot_enter_the_scope(github: GitHub, key: rsa.RSAPrivateKey) -> None:
    with pytest.raises(DfxAppError) as raised:
        provider(github, key, repos=("someone-else/agent",))
    assert raised.value.code == "repo_outside_account"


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


@pytest.mark.parametrize(
    ("use", "method", "path"),
    [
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
    assert raised.value.code == "throttled"
    assert len(github.calls) == sent
    assert made.status()["quota"] == "throttled"
    github.clock[0] = reset + 1
    made.role("writer").client("merge", "DFXswiss/app", tenant=TENANT, authorization=_merge("DFXswiss/app"))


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


# --- parity across the eight core repositories ------------------------------------------------------------------------


@pytest.mark.parametrize("repo", REPOS)
def test_every_operation_works_on_every_core_repository_with_its_own_narrow_token(
    made: DfxAppProvider, github: GitHub, repo: str
) -> None:
    operations = identity_file.load().operations
    for name, operation in operations.items():
        authorization = _merge(repo) if operation.protected else None
        client = made.role(operation.role).client(name, repo, tenant=TENANT, authorization=authorization)
        client.request("GET", f"/repos/{repo}/pulls/7")
        other = next(other for other in REPOS if other != repo)
        with pytest.raises(DfxAppError):
            client.request("GET", f"/repos/{other}/pulls/7")
    mints = github.mints()
    assert len(mints) == len(operations)
    assert all(mint.body["repositories"] == [repo.split("/")[1]] for mint in mints)
    assert sorted(tuple(sorted(mint.body["permissions"].items())) for mint in mints) == sorted(
        tuple(sorted(operation.permissions.items())) for operation in operations.values()
    )
    assert len({call.authorization for call in github.requests()}) == len(operations)
