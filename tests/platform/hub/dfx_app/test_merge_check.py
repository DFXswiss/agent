"""The operation `merge.check` (ADR-1759 section 4): it writes the hub's branch `merge-check/<base>` and nothing else."""

from __future__ import annotations

from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub.dfx_app import merge_check
from agent_hub.dfx_app.provider import DfxAppError
from tests.platform.hub.dfx_app.support import HEAD, TENANT, GitHub, provider

AT = "/repos/DFXswiss/agent"
BRANCH = "merge-check/develop"
CREATE = {"ref": f"refs/heads/{BRANCH}", "sha": HEAD}
MERGE = {"base": BRANCH, "head": HEAD, "commit_message": "Merge result of #7 [skip ci]"}


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _client(github: GitHub, key: rsa.RSAPrivateKey) -> Any:
    return provider(github, key).role("coordinator").client("merge.check", "DFXswiss/agent", tenant=TENANT)


def test_the_names_of_the_branch_and_of_a_merge() -> None:
    assert merge_check.branch_of("develop") == BRANCH
    assert merge_check.message_of(7) == MERGE["commit_message"]


def test_its_three_calls_go_out(key: rsa.RSAPrivateKey) -> None:
    github = GitHub()
    client = _client(github, key)
    client.request("DELETE", f"{AT}/git/refs/heads/{BRANCH}")
    client.request("POST", f"{AT}/git/refs", json=CREATE)
    client.request("POST", f"{AT}/merges", json=MERGE)
    assert [(call.method, call.path) for call in github.requests()] == [
        ("DELETE", f"{AT}/git/refs/heads/{BRANCH}"),
        ("POST", f"{AT}/git/refs"),
        ("POST", f"{AT}/merges"),
    ]


@pytest.mark.parametrize(
    ("method", "rest"),
    [
        ("DELETE", "git/refs/heads/develop"),
        ("DELETE", "git/refs/heads/merge-check/"),
        ("DELETE", "git/refs/heads/merge-check/../develop"),
        ("DELETE", "git/refs/tags/merge-check/develop"),
        ("PATCH", f"git/refs/heads/{BRANCH}"),
        ("PUT", "pulls/7/merge"),
        ("PUT", "contents/README.md"),
        ("POST", "actions/workflows/platform-static.yml/dispatches"),
    ],
)
def test_no_other_path_goes_out(key: rsa.RSAPrivateKey, method: str, rest: str) -> None:
    github = GitHub()
    with pytest.raises(DfxAppError, match="path_refused"):
        _client(github, key).request(method, f"{AT}/{rest}", json=None if method == "DELETE" else MERGE)
    assert not github.requests()


@pytest.mark.parametrize(
    ("rest", "body"),
    [
        ("git/refs", None),
        ("git/refs", {**CREATE, "ref": "refs/heads/develop"}),
        ("git/refs", {**CREATE, "ref": BRANCH}),
        ("git/refs", {**CREATE, "ref": f"refs/tags/{BRANCH}"}),
        ("git/refs", {**CREATE, "sha": "develop"}),
        ("git/refs", {**CREATE, "force": True}),
        ("merges", None),
        ("merges", {**MERGE, "base": "develop"}),
        ("merges", {**MERGE, "base": f"{BRANCH}\n"}),
        ("merges", {**MERGE, "head": "feature"}),
        ("merges", {**MERGE, "commit_message": "Merge result of #7"}),
        ("merges", {**MERGE, "commit_message": 7}),
        ("merges", {"base": BRANCH, "head": HEAD}),
    ],
)
def test_no_other_body_goes_out(key: rsa.RSAPrivateKey, rest: str, body: Any) -> None:
    github = GitHub()
    with pytest.raises(DfxAppError, match="body_refused"):
        _client(github, key).request("POST", f"{AT}/{rest}", json=body)
    assert not github.requests()


def test_a_deletion_carries_no_body() -> None:
    assert merge_check.allowed("DELETE", f"git/refs/heads/{BRANCH}", None)
    assert not merge_check.allowed("DELETE", f"git/refs/heads/{BRANCH}", {"ref": "develop"})
