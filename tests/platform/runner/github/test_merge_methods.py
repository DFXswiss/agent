"""U-RUN-github (KOR-51, ADR-094 section 4): `github.merge` merges with a method the base branch allows - the rulesets'
`allowed_merge_methods` and the repository's settings (`merge.base_rules`, `merge.method_of`), a squash with the
pull request's title and its commits' messages without skip markers (`merge.squash_text`) - and passes GitHub's own
refusal on (`merge.refusal_text`). GitHub is a mock transport; the real operation pipeline runs."""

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
from agent_runner.operations.extensions import OperationFailed

from .conftest import REPO
from .run10_kit import R10, MockDouble, known_user, run10

HEAD = "a" * 40
MERGED = "b" * 40
PULL = {
    "state": "open",
    "merged": False,
    "draft": False,
    "title": "Fix the referral detail",
    "head": {"sha": HEAD},
    "base": {"ref": "develop"},
}
MERGE = {"repo": REPO, "number": 7, "head_sha": HEAD}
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


def mock(sent: list[dict[str, Any]], **answers: tuple[int, Any]) -> Callable[[httpx.Request], httpx.Response]:
    """Answers by path (`merge`, `commits`, `rules`, `pull`, `repo`); every merge call's body lands in `sent`."""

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
        return httpx.Response(404, json={})

    return handle


def run(store_dsn: str, tmp_path: Path, answers: dict[str, Any], params: dict[str, Any] | None = None) -> Any:
    """`github.merge` against the mock; the operation's answer and the merge calls' bodies."""
    sent: list[dict[str, Any]] = []
    found: dict[str, Any] = {}

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(mock(sent, **answers)))
        op = await r.run(await r.session(), "github.merge", params or MERGE)
        found["op"] = op

    run10(store_dsn, MockDouble(), tmp_path, body)
    return found["op"], sent


def test_a_squash_only_base_is_merged_by_squash(store_dsn: str, tmp_path: Path) -> None:
    op, sent = run(store_dsn, tmp_path, {"rules": (200, [SQUASH_ONLY, {"type": "deletion", "ruleset_id": 1}])})
    assert op.result == {"merged": True, "sha": MERGED, "number": 7}, op.answer
    assert sent == [
        {
            "sha": HEAD,
            "merge_method": "squash",
            "commit_title": "Fix the referral detail (#7)",
            "commit_message": f"* Start the fix.\n\n* Load the detail from its own endpoint.\n\n{TRAILER}",
        }
    ]


def test_a_base_without_rules_keeps_the_merge_commit(store_dsn: str, tmp_path: Path) -> None:
    op, sent = run(store_dsn, tmp_path, {})
    assert op.result is not None, op.answer
    assert sent == [{"sha": HEAD, "merge_method": "merge"}]


def test_the_repository_settings_take_a_method_away(store_dsn: str, tmp_path: Path) -> None:
    settings = {"full_name": REPO, "default_branch": "main", "allow_merge_commit": False, "allow_squash_merge": True}
    op, sent = run(store_dsn, tmp_path, {"repo": (200, settings)})
    assert op.result is not None, op.answer
    assert [item["merge_method"] for item in sent] == ["squash"]


def test_a_named_method_the_base_allows_is_used(store_dsn: str, tmp_path: Path) -> None:
    op, sent = run(store_dsn, tmp_path, {}, {**MERGE, "method": "rebase"})
    assert op.result is not None, op.answer
    assert sent == [{"sha": HEAD, "merge_method": "rebase"}]


def test_a_named_method_the_base_does_not_allow_is_refused_before_github(store_dsn: str, tmp_path: Path) -> None:
    op, sent = run(store_dsn, tmp_path, {"rules": (200, [SQUASH_ONLY])}, {**MERGE, "method": "merge"})
    assert sent == []
    assert op.answer["error"]["code"] == "rights_denied"
    assert op.answer["error"]["message"] == merge.NOT_ALLOWED.format(
        base="develop", repo=REPO, method="merge", rules="ruleset 12266556", allowed="squash"
    )


def test_a_base_that_allows_no_method(store_dsn: str, tmp_path: Path) -> None:
    rule = {"type": "pull_request", "ruleset_id": 3, "parameters": {"allowed_merge_methods": []}}
    op, sent = run(store_dsn, tmp_path, {"rules": (200, [rule])})
    assert sent == []
    assert op.answer["error"]["message"] == merge.NONE_ALLOWED.format(base="develop", repo=REPO, rules="ruleset 3")


def test_github_s_refusal_and_the_approvals_reach_the_task(store_dsn: str, tmp_path: Path) -> None:
    rule = {
        "type": "pull_request",
        "ruleset_id": 21211984,
        "parameters": {"allowed_merge_methods": ["squash"], "required_approving_review_count": 1},
    }
    refused = (405, {"message": "Repository rule violations found\n\nAt least 1 approving review is required.\n"})
    op, sent = run(store_dsn, tmp_path, {"rules": (200, [rule]), "merge": refused})
    assert len(sent) == 1
    assert op.answer["error"]["code"] == "rights_denied"
    assert op.answer["error"]["message"] == (
        "GitHub refused the merge (squash) by its own rules: Repository rule violations found At least 1 approving"
        " review is required. Read the pull request, its checks and the rules of its base branch."
        + merge.APPROVAL.format(count=1, rules="ruleset 21211984")
    )


def test_a_refusal_without_a_message(store_dsn: str, tmp_path: Path) -> None:
    op, _sent = run(store_dsn, tmp_path, {"merge": (405, {})})
    assert op.answer["error"]["message"] == merge.REFUSED.format(method="merge", message="GitHub gave no reason")


def test_the_double_merges_a_squash_only_base_by_squash(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """Against the GitHub double, whose merge refuses a method the base's rules do not allow (`405`): the merge into a
    squash-only base succeeds without `method`, and a named merge commit is refused before GitHub is asked."""
    github = start_github()
    hello = github.double.world.repo("octo-org", "hello")
    base = hello.pulls[1].base
    hello.branch_rules[base] = [{"type": "deletion", "ruleset_id": 1}, SQUASH_ONLY]
    head = str(hello.refs["refs/heads/feature"])
    wanted = {"repo": REPO, "number": 1, "head_sha": head}

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        sid = await r.session()
        named: Any = await r.run(sid, "github.merge", {**wanted, "method": "merge"})
        assert named.answer["error"]["code"] == "rights_denied"
        assert "ruleset 12266556" in named.answer["error"]["message"]
        op: Any = await r.run(sid, "github.merge", wanted, key="squash")
        assert op.state == "succeeded", op.answer
        assert hello.pulls[1].merged_sha == op.result["sha"]

    run10(store_dsn, github, tmp_path, body)


def test_the_double_refuses_a_method_its_rules_do_not_allow(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """GitHub's own `405` reaches the task with its message (`refusal_text`), here when the rules change between the
    read of the rules and the merge call (a method named that the double then refuses)."""
    github = start_github()
    hello = github.double.world.repo("octo-org", "hello")
    head = str(hello.refs["refs/heads/feature"])
    original = merge.base_rules

    async def stale(client: GitHubClient, repo: str, base_ref: str) -> merge.BaseRules:
        found = await original(client, repo, base_ref)
        hello.branch_rules[base_ref] = [SQUASH_ONLY]  # a ruleset that arrives right after the read
        return found

    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        op: Any = await r.run(await r.session(), "github.merge", {"repo": REPO, "number": 1, "head_sha": head})
        assert op.answer["error"]["code"] == "rights_denied"
        assert op.answer["error"]["message"].startswith(
            "GitHub refused the merge (merge) by its own rules: Repository rule violations found Merge method merge is"
            " not allowed by the rules of this branch"
        )

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(merge, "base_rules", stale)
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


def test_the_method() -> None:
    rules = merge.BaseRules(("squash", "rebase"), (), 0, ())
    assert merge.method_of(None, rules, repo=REPO, base_ref="develop") == "squash"
    assert merge.method_of("rebase", rules, repo=REPO, base_ref="develop") == "rebase"
    with pytest.raises(OperationFailed) as failed:
        merge.method_of("merge", rules, repo=REPO, base_ref="develop")
    assert "no rule names one" in str(failed.value.message)


def test_the_squash_text() -> None:
    assert merge.squash_text("  [skip ci]  ", 3, ["", "[no ci]", "One.  \n\n  Two. [SKIP ACTIONS]  "]) == (
        "Pull request 3 (#3)",
        "* One.\n\n  Two.",
    )
    assert merge.squash_text("A\n title", 4, ["x\nSkip-Checks:true\n[actions skip]"]) == ("A title (#4)", "* x")
