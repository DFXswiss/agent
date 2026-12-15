"""U-RUN-github (KOR-51, ADR-094 section 4): `github.merge` merges with the caller's method (default `merge`; the device
chooses none, KONZEPT E-76), a squash with the pull request's title and its commits' messages without skip markers
(`merge.squash_text`), and passes GitHub's own refusal on together with what the base's rules allow, read after the
refusal (`merge.base_rules`, `merge.refusal_text`). GitHub is a mock transport or the GitHub double; the real operation
pipeline runs."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from agent_runner.github import merge
from agent_runner.github.client import GitHubClient, GitHubError, GitHubOptions

from . import light_answers
from .conftest import REPO
from .light_answers import base
from .run10_kit import R10, MockDouble, known_user, run10

HEAD = "a" * 40
MERGED = "b" * 40
PULL = {
    "state": "open",
    "merged": False,
    "draft": False,
    "title": "Fix the referral detail",
    "head": {"sha": HEAD, "ref": "feature"},
    "base": base("develop", "main", REPO),
}
MERGE = {"repo": REPO, "number": 7, "head_sha": HEAD}
SQUASH = {**MERGE, "method": "squash"}
SQUASH_ONLY = {
    "type": "pull_request",
    "ruleset_id": 12266556,
    "parameters": {"allowed_merge_methods": ["squash"], "required_approving_review_count": 0},
}
TRAILER = "Co-authored-by: A <a@x.invalid>"
COMMITS = [
    {"commit": {"message": "Start the fix. [skip ci]"}},
    {"commit": {"message": f"Load the detail from its own endpoint.\n\nskip-checks: true\n{TRAILER}"}},
    {"commit": {"message": "[ci skip]"}},
]
SQUASH_ONLY_SAID = "Repository rule violations found\n\nMerges must be made through squash.\n"


def mock(sent: list[dict[str, Any]], **answers: tuple[int, Any]) -> Callable[[httpx.Request], httpx.Response]:
    """Answers by path (`merge`, `commits`, `rules`, `pull`, `repo`) and the green light check of the head
    (`light_answers`); every merge call's body lands in `sent`."""

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        for key, suffix, default in (
            ("merge", "/pulls/7/merge", (200, {"merged": True, "sha": MERGED})),
            ("commits", "/pulls/7/commits", (200, COMMITS)),
            ("rules", "/rules/branches/develop", (404, {"message": "Not Found"})),
            ("pull", "/pulls/7", (200, PULL)),
            ("repo", f"/repos/{REPO}", (200, {"full_name": REPO, "default_branch": "main", "private": True})),
        ):
            if path.endswith(suffix):
                if key == "merge":
                    sent.append(json.loads(request.content))
                status, body = answers.get(key, default)
                return httpx.Response(status, json=body)
        light = light_answers.answer(path)
        return httpx.Response(404, json={}) if light is None else httpx.Response(200, json=light)

    return handle


def run(store_dsn: str, tmp_path: Path, answers: dict[str, Any], params: dict[str, Any] | None = None) -> Any:
    """`github.merge` against the mock; the operation and the merge calls' bodies."""
    sent: list[dict[str, Any]] = []
    found: dict[str, Any] = {}

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(mock(sent, **answers)))
        found["op"] = await r.run(await r.session(), "github.merge", params or MERGE)

    run10(store_dsn, MockDouble(), tmp_path, body)
    return found["op"], sent


def test_a_squash_carries_the_title_and_the_commits_without_skip_markers(store_dsn: str, tmp_path: Path) -> None:
    op, sent = run(store_dsn, tmp_path, {}, SQUASH)
    assert op.result == {"merged": True, "sha": MERGED, "number": 7}, op.answer
    assert sent == [
        {
            "sha": HEAD,
            "merge_method": "squash",
            "commit_title": "Fix the referral detail (#7)",
            "commit_message": f"* Start the fix.\n\n* Load the detail from its own endpoint.\n\n{TRAILER}",
        }
    ]


def test_without_method_the_device_asks_for_a_merge_commit(store_dsn: str, tmp_path: Path) -> None:
    """No choice on the device (E-76): without `method` the call asks for `merge`, whatever the base's rules say, and
    reads no rules while GitHub merges."""
    op, sent = run(store_dsn, tmp_path, {"rules": (500, {})})
    assert op.result is not None, op.answer
    assert sent == [{"sha": HEAD, "merge_method": "merge"}]


def test_github_s_refusal_names_what_the_base_allows(store_dsn: str, tmp_path: Path) -> None:
    rules = [SQUASH_ONLY, {"type": "deletion", "ruleset_id": 1}]
    op, sent = run(store_dsn, tmp_path, {"rules": (200, rules), "merge": (405, {"message": SQUASH_ONLY_SAID})})
    assert len(sent) == 1
    assert op.answer["error"]["code"] == "rights_denied"
    assert op.answer["error"]["message"] == (
        "GitHub refused the merge (merge) by its own rules: Repository rule violations found Merges must be made"
        " through squash. Read the pull request, its checks and the rules of its base branch."
        + merge.ALLOWED.format(allowed="squash", rules="ruleset 12266556")
    )


def test_a_refusal_names_the_approvals_a_person_gives(store_dsn: str, tmp_path: Path) -> None:
    rule = {
        "type": "pull_request",
        "ruleset_id": 21211984,
        "parameters": {"allowed_merge_methods": ["squash"], "required_approving_review_count": 1},
    }
    refused = (405, {"message": "At least 1 approving review is required by reviewers with write access."})
    op, _sent = run(store_dsn, tmp_path, {"rules": (200, [rule]), "merge": refused}, SQUASH)
    assert op.answer["error"]["message"] == (
        "GitHub refused the merge (squash) by its own rules: At least 1 approving review is required by reviewers with"
        " write access. Read the pull request, its checks and the rules of its base branch."
        + merge.APPROVAL.format(count=1, rules="ruleset 21211984")
    )


def test_a_refusal_whose_rules_cannot_be_read(store_dsn: str, tmp_path: Path) -> None:
    op, _sent = run(store_dsn, tmp_path, {"merge": (405, {}), "rules": (403, {"message": "Forbidden"})})
    assert op.answer["error"]["message"] == merge.REFUSED.format(method="merge", message="GitHub gave no reason")


def test_the_double_refuses_and_then_merges_a_squash_only_base(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """Against the GitHub double, whose merge refuses a method the base's rules or the repository's settings do not
    allow (`405`): the merge commit is refused with the allowed method named, the squash the task then asks for
    merges."""
    github = start_github()
    hello = github.double.world.repo("octo-org", "hello")
    hello.branch_rules[hello.pulls[1].base] = [{"type": "deletion", "ruleset_id": 1}, SQUASH_ONLY]
    head = str(hello.refs["refs/heads/feature"])
    wanted = {"repo": REPO, "number": 1, "head_sha": head}

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        sid = await r.session()
        named: Any = await r.run(sid, "github.merge", wanted)
        assert named.answer["error"]["code"] == "rights_denied"
        assert named.answer["error"]["message"].startswith(
            "GitHub refused the merge (merge) by its own rules: Repository rule violations found Merge method merge is"
            " not allowed by the rules of this branch"
        )
        assert named.answer["error"]["message"].endswith(
            merge.ALLOWED.format(allowed="squash", rules="ruleset 12266556")
        )
        hello.merge_settings["allow_squash_merge"] = False
        hello.shows_merge_settings = True  # as GitHub shows them to an admin of the repository
        off: Any = await r.run(sid, "github.merge", {**wanted, "method": "squash"}, key="off")
        assert off.answer["error"]["message"].startswith(
            "GitHub refused the merge (squash) by its own rules: Merge method squash is not allowed on this repository"
        )
        assert off.answer["error"]["message"].endswith(
            merge.NONE_ALLOWED.format(rules="ruleset 12266556, repository settings")
        )
        hello.merge_settings["allow_squash_merge"] = True
        op: Any = await r.run(sid, "github.merge", {**wanted, "method": "squash"}, key="squash")
        assert op.state == "succeeded", op.answer
        assert hello.pulls[1].merged_sha == op.result["sha"]

    run10(store_dsn, github, tmp_path, body)


class Reader:
    """A client for `base_rules` alone: the branch's rules (or a refusal of them) and the repository."""

    def __init__(self, rules: list[Any], repo: dict[str, Any], error: GitHubError | None = None) -> None:
        self.rules, self.repo, self.error = rules, repo, error

    async def items(self, _path: str) -> list[Any]:
        if self.error is not None:
            raise self.error
        return self.rules

    async def request(self, _method: str, _path: str) -> Any:
        return SimpleNamespace(data=self.repo)


def rules_of(rules: list[Any], repo: dict[str, Any] | None = None, error: GitHubError | None = None) -> merge.BaseRules:
    client = cast(GitHubClient, Reader(rules, repo or {}, error))
    return asyncio.run(merge.base_rules(client, REPO, "develop"))


def test_the_rules_of_a_base() -> None:
    found = rules_of(
        [
            SQUASH_ONLY,
            {"type": "pull_request", "ruleset_id": 2, "parameters": {"allowed_merge_methods": ["merge", "squash"]}},
            {"type": "pull_request", "ruleset_id": 4, "parameters": {"required_approving_review_count": 2}},
            {"type": "pull_request", "ruleset_id": 5, "parameters": {"required_approving_review_count": True}},
            {"type": "pull_request", "ruleset_id": 6, "parameters": {"allowed_merge_methods": "squash"}},
            {"type": "pull_request", "ruleset_id": 4, "parameters": {"required_approving_review_count": 1}},
            {"type": "pull_request", "ruleset_id": 8, "parameters": None},
            {"type": "required_signatures", "ruleset_id": 9, "parameters": {"allowed_merge_methods": []}},
        ]
    )
    # ruleset 2 takes nothing more away once 12266556 allowed only squash: it is no limit of its own
    assert found == merge.BaseRules(("squash",), ("ruleset 12266556",), 2, ("ruleset 4",))
    assert rules_of([], {"allow_merge_commit": True, "allow_squash_merge": False}).methods == ("merge", "rebase")
    # a setting that switches off what a ruleset took away already is no limit of its own
    only = rules_of([SQUASH_ONLY], {"allow_merge_commit": False})
    assert (only.methods, only.limits) == (("squash",), ("ruleset 12266556",))


def test_a_refused_read_of_the_rules() -> None:
    assert rules_of([], error=GitHubError("not_found", status=404)).methods == merge.METHODS
    with pytest.raises(GitHubError):
        rules_of([], error=GitHubError("forbidden", status=403))


def test_the_refusal_text() -> None:
    allowed = merge.BaseRules(("merge", "squash"), (), 0, ())
    assert merge.refusal_text("squash", "No.", allowed) == merge.REFUSED.format(method="squash", message="No")
    assert merge.refusal_text("rebase", "", allowed).endswith(
        merge.ALLOWED.format(allowed="merge, squash", rules="no rule names one")
    )


def test_the_squash_text() -> None:
    assert merge.squash_text("  [skip ci]  ", 3, ["", "[no ci]", "One.  \n\n  Two. [SKIP ACTIONS]  "]) == (
        "Pull request 3 (#3)",
        "* One.\n\n  Two.",
    )
    assert merge.squash_text("A\n title", 4, ["x\nSkip-Checks:true\n[actions skip]"]) == ("A title (#4)", "* x")
