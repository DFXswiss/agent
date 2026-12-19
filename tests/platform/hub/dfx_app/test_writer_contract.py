"""U-HUB-dfx-app (ADR-1759 sections 4 and 7): `context.github_tokens` (`HubTokens`) wired into the merge executor's real
writer (`agent_hub.merging.github_writer.AppWriter`, its `merging.policy.TokenSource`).

The writer reads with a token of exactly its read scope and the authorized head, and every refusal of the provider
reaches the executor as the writer's own `WriterError("token_<code>")`, so a request is recorded as unread or unwritten
and never escapes as an unexpected exception. GitHub is the inert double of `support.py`.
"""

from __future__ import annotations

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub.dfx_app.provider import DfxAppProvider
from agent_hub.dfx_app.tokens import HubTokens, TokenUnavailable
from agent_hub.merging import policy
from agent_hub.merging.github_writer import AppWriter, WriterError
from agent_hub.merging.policy import Pinned
from tests.platform.hub.dfx_app.support import HEAD, GitHub, provider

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


def _request(repo: str = "DFXswiss/agent") -> Pinned:
    return Pinned("req-1", repo, 7, "develop", HEAD, "v1", 0)


def test_the_token_source_raises_the_contracts_own_refusal() -> None:
    assert TokenUnavailable is policy.TokenUnavailable


def test_the_writer_reads_with_a_token_of_exactly_its_read_scope(made: DfxAppProvider, github: GitHub) -> None:
    github.answers[("GET", "/repos/DFXswiss/agent/pulls/7")] = (
        200,
        {"merged": True, "head": {"sha": HEAD}, "merge_commit_sha": MERGED},
        {},
    )
    writer = AppWriter(HubTokens(lambda: made), transport=httpx.MockTransport(github.handler))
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
    writer = AppWriter(HubTokens(lambda: made), transport=httpx.MockTransport(github.handler))
    with pytest.raises(WriterError) as raised:
        writer.merged_at(_request())
    assert raised.value.code == f"token_{code}"
    assert not github.requests()


def test_a_repository_outside_the_scope_is_the_writers_error_too(made: DfxAppProvider, github: GitHub) -> None:
    writer = AppWriter(HubTokens(lambda: made), transport=httpx.MockTransport(github.handler))
    with pytest.raises(WriterError) as raised:
        writer.merged_at(_request("DFXswiss/not-a-core-repository"))
    assert raised.value.code == "token_repo_outside_scope"
    assert not github.requests()
