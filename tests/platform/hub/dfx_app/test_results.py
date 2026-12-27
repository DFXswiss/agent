"""The one operation of the hub that writes files (`measuring.results`, ADR-2852): the two lists of a repository on one
branch of its own, and a pull request from there into develop. Everything else is refused before a request leaves."""

from __future__ import annotations

from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub.dfx_app.provider import DfxAppError
from tests.platform.hub.dfx_app.support import HEAD, TENANT, GitHub, provider

REF = "git/refs/heads/measuring/results"
LIST = {"path": "docs/platform/test-results.csv", "mode": "100644", "type": "blob", "content": "rows"}
TREE = {"base_tree": HEAD, "tree": [LIST]}
COMMIT = {"message": "Enter.", "tree": HEAD, "parents": [HEAD]}
PULL = {"title": "a", "body": "b", "head": "measuring/results", "base": "develop", "draft": False}


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def send(key: rsa.RSAPrivateKey, method: str, rest: str, body: Any) -> GitHub:
    github = GitHub()
    client = provider(github, key).role("coordinator").client("measuring.results", "DFXswiss/agent", tenant=TENANT)
    client.request(method, f"/repos/DFXswiss/agent/{rest}", json=body)
    return github


@pytest.mark.parametrize(
    ("method", "rest", "body"),
    [
        ("POST", "git/trees", TREE),
        ("POST", "git/commits", COMMIT),
        ("POST", "git/commits", {**COMMIT, "parents": [HEAD, HEAD]}),
        ("POST", "git/refs", {"ref": "refs/heads/measuring/results", "sha": HEAD}),
        ("PATCH", REF, {"sha": HEAD, "force": False}),
        ("POST", "pulls", PULL),
        ("PATCH", "pulls/7", {"title": "a", "body": "b"}),
    ],
)
def test_the_writes_of_a_measuring_run_are_sent(key: rsa.RSAPrivateKey, method: str, rest: str, body: Any) -> None:
    [sent] = send(key, method, rest, body).requests()
    assert (sent.method, sent.path, sent.body) == (method, f"/repos/DFXswiss/agent/{rest}", body)


@pytest.mark.parametrize(
    ("method", "rest", "body"),
    [
        ("POST", "git/trees", {**TREE, "tree": [LIST, {**LIST, "path": ".github/workflows/ci.yml"}]}),
        ("POST", "git/trees", {**TREE, "tree": [{**LIST, "path": "docs/test-results.csv"}]}),  # another repository's
        ("POST", "git/trees", {**TREE, "tree": [{**LIST, "mode": "100755"}]}),
        (
            "POST",
            "git/trees",
            {**TREE, "tree": [{"path": LIST["path"], "mode": "100644", "type": "blob", "sha": None}]},
        ),
        ("POST", "git/trees", {**TREE, "tree": []}),
        ("POST", "git/trees", {"tree": [LIST]}),  # without the files of develop
        ("POST", "git/commits", {**COMMIT, "author": {"name": "somebody", "email": "somebody@example.com"}}),
        ("POST", "git/commits", {**COMMIT, "parents": []}),
        ("POST", "git/refs", {"ref": "refs/heads/develop", "sha": HEAD}),
        ("POST", "git/refs", {"ref": "refs/tags/v1", "sha": HEAD}),
        ("PATCH", REF, {"sha": HEAD, "force": True}),
        ("PATCH", REF, {"sha": HEAD}),
        ("POST", "pulls", {**PULL, "head": "another"}),
        ("POST", "pulls", {**PULL, "base": "main"}),
        ("POST", "pulls", {**PULL, "draft": True}),
        ("PATCH", "pulls/7", {"title": "a", "body": "b", "state": "closed"}),
        ("PATCH", "pulls/7", {"title": "a", "body": "b", "base": "main"}),
        ("PATCH", "pulls/7", None),
    ],
)
def test_every_other_body_is_refused(key: rsa.RSAPrivateKey, method: str, rest: str, body: Any) -> None:
    with pytest.raises(DfxAppError) as raised:
        send(key, method, rest, body)
    assert raised.value.code == "body_refused"


@pytest.mark.parametrize(
    ("method", "rest"),
    [
        ("PATCH", "git/refs/heads/develop"),
        ("PATCH", f"{REF}/more"),
        ("DELETE", REF),
        ("PUT", "contents/README.md"),
        ("PUT", "pulls/7/merge"),
        ("POST", "merges"),
        ("POST", "git/blobs"),
        ("POST", "issues/7/labels"),
    ],
)
def test_every_other_path_is_refused(key: rsa.RSAPrivateKey, method: str, rest: str) -> None:
    with pytest.raises(DfxAppError) as raised:
        send(key, method, rest, {"sha": HEAD, "force": False})
    assert raised.value.code == "path_refused"
