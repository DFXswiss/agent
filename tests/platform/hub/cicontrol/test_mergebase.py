"""The read of the merge base of a head (`agent_hub.cicontrol.mergebase`) at a double of GitHub, through the provider
the hub uses."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub.cicontrol.mergebase import MergeBases
from agent_hub.measuring.writer import NotWritten
from tests.platform.hub.dfx_app import support as app

REPO = "DFXswiss/fixture-api"
HEAD, TIP, FOUND = "a" * 40, "b" * 40, "d" * 40
ANSWER: dict[str, Any] = {"merge_base_commit": {"sha": FOUND}, "commits": [], "files": []}


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def compared(branch: str) -> str:
    return f"/repos/{REPO}/compare/{branch}...{HEAD}"


def reader_of(github: app.GitHub, key: rsa.RSAPrivateKey) -> MergeBases:
    held = app.provider(github, key)
    scope: Any = SimpleNamespace(known=True, permits=lambda _org, _repo: True)
    return MergeBases(source=lambda: held, scope=lambda: scope)


@pytest.mark.parametrize(
    ("base", "asked"), [("develop", "develop"), ("release/2027.1", "release/2027.1"), ("fix#1 %", TIP)]
)
def test_the_branch_is_asked_by_its_name_and_by_its_commit_where_the_name_is_no_plain_one(
    key: rsa.RSAPrivateKey, base: str, asked: str
) -> None:
    github = app.GitHub(answers={("GET", compared(asked)): (200, ANSWER, {})})
    assert reader_of(github, key).of(app.TENANT, REPO, base, TIP, HEAD) == FOUND
    assert github.calls[-1].path == compared(asked)


def test_a_branch_without_a_plain_name_and_a_known_commit_is_never_asked(key: rsa.RSAPrivateKey) -> None:
    github = app.GitHub()
    with pytest.raises(NotWritten, match="merge_base_branch_unknown"):
        reader_of(github, key).of(app.TENANT, REPO, "fix#1", None, HEAD)
    assert github.calls == []


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        ((404, {"message": "Not Found"}, {}), "merge_base_http_404"),
        ((200, {}, {}), "merge_base_http_200"),
        ((200, [], {}), "merge_base_http_200"),
        ((200, {"merge_base_commit": None}, {}), "merge_base_http_200"),
        ((200, {"merge_base_commit": {"sha": "develop"}}, {}), "merge_base_http_200"),
    ],
)
def test_any_other_answer_names_no_merge_base(
    key: rsa.RSAPrivateKey, answer: tuple[int, Any, dict[str, str]], code: str
) -> None:
    github = app.GitHub(answers={("GET", compared("develop")): answer})
    with pytest.raises(NotWritten) as raised:
        reader_of(github, key).of(app.TENANT, REPO, "develop", TIP, HEAD)
    assert raised.value.code == code
