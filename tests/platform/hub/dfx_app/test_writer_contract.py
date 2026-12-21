"""U-HUB-dfx-app (ADR-1759 sections 4 and 7): `context.github_tokens` (`HubTokens`) wired into the merge executor's real
writer (`agent_hub.merging.github_writer.AppWriter`, its `merging.policy.TokenSource`).

The writer reads with a token of exactly its read scope and the authorized head, and every refusal of the provider
reaches the executor as the writer's own `WriterError("token_<code>")`, so a request is recorded as unread or unwritten
and never escapes as an unexpected exception. GitHub is the inert double of `support.py`.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub.dfx_app.binding import Binding
from agent_hub.dfx_app.provider import DfxAppError, DfxAppProvider
from agent_hub.dfx_app.tokens import HubTokens, TokenUnavailable
from agent_hub.merging import executor, policy
from agent_hub.merging.github_writer import AppWriter, WriterError
from agent_hub.merging.policy import Pinned
from tests.platform.hub.dfx_app.support import (
    APP_ID,
    HEAD,
    INSTALLATION,
    OTHER_TENANT,
    OURS,
    TENANT,
    Bindings,
    Call,
    GitHub,
    jwt_claims,
    provider,
)

MERGED = "c" * 40


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def github() -> GitHub:
    return GitHub()


@pytest.fixture
def made(github: GitHub, key: rsa.RSAPrivateKey) -> DfxAppProvider:
    return provider(github, key)


def _request(repo: str = "DFXswiss/agent", org: str = TENANT) -> Pinned:
    return Pinned("req-1", repo, 7, "develop", HEAD, "v1", 0, org=org)


class NoPool:
    """A pool that fails the test on any use: the executor must not touch the database while the writer is not
    available (no claim, no assessment, no audit row)."""

    def connection(self) -> None:
        raise AssertionError("the executor touched the database before the provider was ready")


def test_no_claim_before_the_provider_is_ready_and_the_queue_resumes_on_the_background_job(
    github: GitHub, key: rsa.RSAPrivateKey
) -> None:
    """The life of the writer's readiness on the real provider, read from memory only: not verified yet (cold
    start), ready, a lost binding, recovery by the background verification - no restart, and the executor claims
    nothing while not ready."""
    bindings = Bindings()
    made = provider(github, key, binding=bindings)
    writer = AppWriter(
        HubTokens(lambda: made), access=lambda _org, _repo: True, transport=httpx.MockTransport(github.handler)
    )
    clock = lambda: datetime(2026, 12, 19, tzinfo=UTC)  # noqa: E731
    # cold: settings present, no verification yet - not available, and the executor stops before the database
    assert writer.available() is False
    assert executor.run_pass(NoPool(), clock, writer=writer) == 0  # type: ignore[arg-type]
    assert not github.calls  # readiness is read from memory: no request
    # the background job verifies: ready
    made.verify()
    assert writer.available() is True
    # the organization's binding is removed (or the key revoked): the next verification refuses, not available
    bindings.bound.clear()
    with pytest.raises(DfxAppError):
        made.verify()
    assert writer.available() is False
    assert executor.run_pass(NoPool(), clock, writer=writer) == 0  # type: ignore[arg-type]
    # the binding is back: the next pass of the background job makes it ready again, without a restart
    bindings.bound[(TENANT, APP_ID)] = OURS
    made.verify()
    assert writer.available() is True


@pytest.mark.parametrize(
    ("bound", "code"),
    [
        ({}, "org_not_bound"),
        ({(TENANT, APP_ID): Binding()}, "installation_unbound"),
        ({(TENANT, APP_ID): Binding(ambiguous=True)}, "installation_ambiguous"),
        ({(TENANT, APP_ID): Binding(INSTALLATION + 1, 1001)}, "installation_mismatch"),
    ],
)
def test_a_missing_unverified_or_invalid_binding_never_makes_the_writer_available(
    github: GitHub, key: rsa.RSAPrivateKey, bound: dict[tuple[str, int], Binding], code: str
) -> None:
    made = provider(github, key, binding=Bindings(bound=bound))
    writer = AppWriter(
        HubTokens(lambda: made), access=lambda _org, _repo: True, transport=httpx.MockTransport(github.handler)
    )
    with pytest.raises(DfxAppError) as raised:
        made.verify()
    assert raised.value.code == code
    assert writer.available() is False
    assert not github.calls


def test_the_pinned_write_goes_once_and_a_401_refreshes_the_token_once(made: DfxAppProvider, github: GitHub) -> None:
    """GitHub refuses the first token of the merge (`401`): the writer drops exactly that token at the provider,
    takes a new one and sends the same pinned write once more - two PUTs, one merged write, no third and no
    fallback."""
    made.verify()
    path = "/repos/DFXswiss/agent/pulls/7/merge"
    answers: list[tuple[int, dict[str, object], dict[str, str]]] = [
        (401, {"message": "Bad credentials"}, {}),
        (200, {"merged": True, "sha": MERGED}, {}),
    ]
    original = github.handler

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "PUT" and request.url.path == path:
            status, body, headers = answers.pop(0)
            github.calls.append(Call("PUT", path, json.loads(request.content), request.headers["authorization"]))
            return httpx.Response(status, json=body, headers=headers)
        return original(request)

    writer = AppWriter(HubTokens(lambda: made), access=lambda _org, _repo: True, transport=httpx.MockTransport(handler))
    written = writer.merge(_request(), "squash")
    assert (written.outcome, written.merge_sha) == ("merged", MERGED)
    puts = [call for call in github.calls if call.method == "PUT"]
    assert [call.body for call in puts] == [{"sha": HEAD, "merge_method": "squash"}] * 2
    assert puts[0].authorization != puts[1].authorization  # the refused token was dropped, a fresh one sent
    assert len(github.mints()) == 2
    assert answers == []


def test_the_token_source_raises_the_contracts_own_refusal() -> None:
    assert TokenUnavailable is policy.TokenUnavailable


def test_the_writer_reads_with_a_token_of_exactly_its_read_scope(made: DfxAppProvider, github: GitHub) -> None:
    github.answers[("GET", "/repos/DFXswiss/agent/pulls/7")] = (
        200,
        {"merged": True, "head": {"sha": HEAD}, "merge_commit_sha": MERGED},
        {},
    )
    writer = AppWriter(
        HubTokens(lambda: made), access=lambda _org, _repo: True, transport=httpx.MockTransport(github.handler)
    )
    assert writer.merged_at(_request()) == MERGED
    (mint,) = github.mints()
    assert mint.body == {"repositories": ["agent"], "permissions": {"metadata": "read", "pull_requests": "read"}}


@pytest.mark.parametrize(
    ("break_it", "code"),
    [
        (lambda github: github.installation.update(suspended_at="2026-12-19T00:00:00Z"), "installation_suspended"),
        (lambda github: github.app.update(id=1), "identity_mismatch"),
    ],
)
def test_every_refusal_reaches_the_executor_as_the_writers_error(
    made: DfxAppProvider, github: GitHub, break_it: object, code: str
) -> None:
    break_it(github)  # type: ignore[operator]
    writer = AppWriter(
        HubTokens(lambda: made), access=lambda _org, _repo: True, transport=httpx.MockTransport(github.handler)
    )
    with pytest.raises(WriterError) as raised:
        writer.merged_at(_request())
    assert raised.value.code == f"token_{code}"
    assert not github.requests()


def test_a_repository_outside_the_scope_is_the_writers_error_too(made: DfxAppProvider, github: GitHub) -> None:
    writer = AppWriter(
        HubTokens(lambda: made), access=lambda _org, _repo: True, transport=httpx.MockTransport(github.handler)
    )
    with pytest.raises(WriterError) as raised:
        writer.merged_at(_request("someone-else/agent"))
    assert raised.value.code == "token_repo_outside_account"
    assert not github.requests()


def test_the_merge_goes_to_the_intended_repository_with_the_apps_token_of_the_chosen_installation(
    made: DfxAppProvider, github: GitHub
) -> None:
    """The writer path end to end: the token is minted by App 6080269 (its JWT) for the installation the organization
    chose, for exactly the request's repository and the merge's permissions, and that very token merges exactly the
    pinned head of exactly that pull request."""
    github.answers[("PUT", "/repos/DFXswiss/agent/pulls/7/merge")] = (200, {"merged": True, "sha": MERGED}, {})
    writer = AppWriter(
        HubTokens(lambda: made), access=lambda _org, _repo: True, transport=httpx.MockTransport(github.handler)
    )
    written = writer.merge(_request(), "squash")
    assert (written.outcome, written.merge_sha) == ("merged", MERGED)
    (mint,) = github.mints()
    assert mint.path == f"/app/installations/{INSTALLATION}/access_tokens"
    assert jwt_claims(mint.authorization)["iss"] == str(APP_ID)
    assert mint.body == {
        "repositories": ["agent"],
        "permissions": {"contents": "write", "metadata": "read", "pull_requests": "write"},
    }
    (put,) = github.requests()
    assert (put.method, put.path, put.body) == (
        "PUT",
        "/repos/DFXswiss/agent/pulls/7/merge",
        {"sha": HEAD, "merge_method": "squash"},
    )
    assert put.authorization.startswith("token ghs_")


def test_a_request_of_another_organization_gets_no_token_and_sends_nothing(
    made: DfxAppProvider, github: GitHub
) -> None:
    writer = AppWriter(
        HubTokens(lambda: made), access=lambda _org, _repo: True, transport=httpx.MockTransport(github.handler)
    )
    for call in (
        lambda: writer.merged_at(_request(org=OTHER_TENANT)),
        lambda: writer.merge(_request(org=OTHER_TENANT), "squash"),
    ):
        with pytest.raises(WriterError) as raised:
            call()
        assert raised.value.code == "token_cross_tenant"
    assert not github.calls  # neither a verification nor a mint nor a write for the wrong organization


@pytest.mark.parametrize(
    "case",
    [
        (lambda writer: writer.comment(_request(), "Finished."), "comments", {"body": "Finished."}, "posted"),
        (lambda writer: writer.label(_request(), "ci"), "labels", {"labels": ["ci"]}, "labelled"),
    ],
)
def test_the_coordinators_comment_and_label_go_with_a_token_of_exactly_pull_requests_write(
    made: DfxAppProvider, github: GitHub, case: tuple[Any, str, dict[str, object], str]
) -> None:
    """The owner's decision of 2026-12-21 (ADR-1417 section 6): the hub's comment and its label `ci` go through the
    merge executor's writer with a token of the writer's operation `pull.write` - pull requests at write, no contents -
    for exactly the request's repository, and add one comment or one label to exactly that pull request."""
    write, path, body, outcome = case
    github.answers[("POST", f"/repos/DFXswiss/agent/issues/7/{path}")] = (201 if path == "comments" else 200, {}, {})
    writer = AppWriter(
        HubTokens(lambda: made), access=lambda _org, _repo: True, transport=httpx.MockTransport(github.handler)
    )
    written = write(writer)
    assert written.outcome == outcome
    (mint,) = github.mints()
    assert mint.body == {"repositories": ["agent"], "permissions": {"metadata": "read", "pull_requests": "write"}}
    (post,) = github.requests()
    assert (post.method, post.path, post.body) == ("POST", f"/repos/DFXswiss/agent/issues/7/{path}", body)
    assert post.authorization.startswith("token ghs_")


def test_a_refused_or_unclear_coordinator_write_is_named_and_another_organization_gets_no_token(
    made: DfxAppProvider, github: GitHub
) -> None:
    path = ("POST", "/repos/DFXswiss/agent/issues/7/comments")
    writer = AppWriter(
        HubTokens(lambda: made), access=lambda _org, _repo: True, transport=httpx.MockTransport(github.handler)
    )
    github.answers[path] = (404, {"message": "Not Found"}, {})
    assert (writer.comment(_request(), "x").outcome, writer.comment(_request(), "x").code) == ("refused", "http_404")
    github.answers[path] = (502, {}, {})
    assert (writer.comment(_request(), "x").outcome, writer.comment(_request(), "x").code) == ("unclear", "http_502")
    assert writer.comment(_request(), "").code == "empty"
    assert writer.comment(_request(), "x" * 65_537).code == "too_long"
    sent = len(github.requests())
    with pytest.raises(WriterError) as raised:
        writer.label(_request(org=OTHER_TENANT), "ci")
    assert raised.value.code == "token_cross_tenant"
    assert len(github.requests()) == sent  # nothing sent for the wrong organization
    outside = AppWriter(
        HubTokens(lambda: made), access=lambda _org, _repo: False, transport=httpx.MockTransport(github.handler)
    )
    assert (outside.label(_request(), "ci").outcome, outside.label(_request(), "ci").code) == ("refused", "not_found")
    assert len(github.requests()) == sent


@pytest.mark.parametrize(
    ("bound", "code"),
    [
        ({}, "token_org_not_bound"),
        ({(TENANT, APP_ID): Binding()}, "token_installation_unbound"),
        ({(TENANT, APP_ID): Binding(INSTALLATION + 1, 1001)}, "token_installation_mismatch"),
    ],
)
def test_without_the_organizations_binding_the_writer_writes_nothing(
    github: GitHub, key: rsa.RSAPrivateKey, bound: dict[tuple[str, int], Binding], code: str
) -> None:
    bound_provider = provider(github, key, binding=Bindings(bound=bound))
    writer = AppWriter(
        HubTokens(lambda: bound_provider),
        access=lambda _org, _repo: True,
        transport=httpx.MockTransport(github.handler),
    )
    with pytest.raises(WriterError) as raised:
        writer.merge(_request(), "squash")
    assert raised.value.code == code
    assert not github.calls
