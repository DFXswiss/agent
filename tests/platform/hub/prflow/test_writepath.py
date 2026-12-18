"""U-HUB-prflow write path: a Triage employee's signed draft and feature branch update through the Agent, deny by
default, no ref bypass (ADR-1661 section 7; `agent_hub.prflow.writepath`), without a database."""

from __future__ import annotations

from dataclasses import fields, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.prflow.routes import Chain
from agent_hub.prflow.writepath import Branch, Commit, Compare, Decision, Grant, WriteRequest, check, ref_valid
from agent_runner.operations import rules

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
ACTOR = UUID(int=1)
ORG = UUID(int=2)
WG = UUID(int=3)
REPO = "invented-org/invented-core"
CURRENT = "a" * 40
NEW = "b" * 40
CHAIN = Chain.of(["develop", "staging", "main"])


def grant(**changes: Any) -> Grant:
    base = Grant(
        actor=ACTOR,
        org=ORG,
        wg=WG,
        repos=frozenset({REPO}),
        actions=frozenset({"create_draft", "update_branch"}),
        branch_prefixes=("",),
        expires_at=NOW + timedelta(hours=1),
    )
    return replace(base, **changes)


def request(**changes: Any) -> WriteRequest:
    base = WriteRequest(
        request_id="r-1",
        actor=ACTOR,
        org=ORG,
        wg=WG,
        repo=REPO,
        action="update_branch",
        branch="feature/x",
        base="develop",
        new_sha=NEW,
        expected_sha=CURRENT,
        issued_at=NOW,
    )
    return replace(base, **changes)


def compare(**changes: Any) -> Compare:
    base = Compare(
        head_repo=REPO,
        commits=(Commit(NEW, verified=True),),
        paths=("src/module.py",),
        total_commits=1,
        files_complete=True,
    )
    return replace(base, **changes)


EXISTING = Branch(head_sha=CURRENT, fast_forward=True)
ABSENT = Branch(head_sha=None, fast_forward=True)


def run(
    write: WriteRequest,
    scoped: Grant | None,
    branch: Branch = EXISTING,
    read: Compare | None = None,
    *,
    used: frozenset[str] = frozenset(),
    protected: tuple[str, ...] = (),
) -> Decision:
    return check(
        write,
        scoped,
        chain=CHAIN,
        protected=protected,
        branch=branch,
        compare=compare() if read is None else read,
        used=used,
        now=NOW,
    )


def decide(
    write: WriteRequest,
    scoped: Grant | None = None,
    branch: Branch = EXISTING,
    read: Compare | None = None,
    *,
    used: frozenset[str] = frozenset(),
    protected: tuple[str, ...] = (),
) -> str:
    return run(write, grant() if scoped is None else scoped, branch, read, used=used, protected=protected).code


def test_an_update_of_a_feature_branch_is_allowed() -> None:
    decision = run(request(), grant())
    assert (decision.allowed, decision.ref, decision.draft) == (True, "refs/heads/feature/x", False)


def test_the_request_cannot_carry_the_facts_the_checks_rest_on() -> None:
    """Commits, their verification, the paths and the source repository come only from the hub's read of GitHub."""
    names = {field.name for field in fields(WriteRequest)}
    assert names.isdisjoint({"commits", "paths", "head_repo", "fast_forward", "verified"})


def test_a_draft_is_allowed_into_the_integration_branch_only() -> None:
    draft = request(action="create_draft", expected_sha=None)
    decision = run(draft, grant(), ABSENT)
    assert (decision.allowed, decision.draft) == (True, True)
    assert decide(replace(draft, base="staging"), branch=ABSENT) == "base_invalid"
    assert decide(replace(draft, base="main"), branch=ABSENT) == "base_invalid"


def test_a_draft_on_an_existing_branch_is_stale() -> None:
    assert decide(request(action="create_draft", expected_sha=None)) == "stale_head"
    assert decide(request(action="create_draft"), branch=ABSENT) == "stale_head"


def test_replay_and_stale_requests() -> None:
    assert decide(request(), used=frozenset({"r-1"})) == "replay"
    assert decide(request(issued_at=NOW - timedelta(minutes=6))) == "stale_request"
    assert decide(request(issued_at=NOW + timedelta(minutes=2))) == "stale_request"


def test_grants_are_revalidated() -> None:
    assert run(request(), None).code == "no_grant"
    assert decide(request(), grant(revoked=True)) == "grant_revoked"
    assert decide(request(), grant(expires_at=NOW)) == "grant_expired"
    assert decide(request(), grant(repos=frozenset({"invented-org/other"}))) == "repo_not_granted"
    assert decide(request(), grant(actions=frozenset({"create_draft"}))) == "action_not_granted"
    assert decide(request(), grant(branch_prefixes=("01a28a0c-",))) == "prefix_not_granted"


@pytest.mark.parametrize("field", ["actor", "org", "wg"])
def test_cross_tenant_requests_are_refused(field: str) -> None:
    assert decide(request(**{field: UUID(int=99)})) == "tenant_mismatch"


@pytest.mark.parametrize(
    "branch",
    ["develop", "staging", "main", "Develop", "MAIN", "master", "head", "gh-readonly-queue/develop/pr-1", "release/1"],
)
def test_protected_refs_are_never_written(branch: str) -> None:
    assert decide(request(branch=branch)) == "protected_ref"


def test_a_branch_the_repository_protects_is_never_written() -> None:
    assert decide(request(branch="hotfix"), protected=("HotFix",)) == "protected_ref"


@pytest.mark.parametrize(
    ("pattern", "branch", "code"),
    [
        ("hotfix/*", "hotfix/1", "protected_ref"),
        ("hotfix/*", "HotFix/urgent", "protected_ref"),
        ("hotfix/*", "hotfix/a/b", "allowed"),
        ("*-stable", "v2-stable", "protected_ref"),
        ("*-stable", "team/v2-stable", "allowed"),
        ("v1.*", "v1.2", "protected_ref"),
        ("v1.*", "v1x2", "allowed"),
        ("hotfix", "hotfix-2", "allowed"),
    ],
)
def test_protected_patterns_match_like_the_runner(pattern: str, branch: str, code: str) -> None:
    """`*` matches any characters except `/`, everything else literally (`agent_runner.operations.rules.protected`)."""
    assert decide(request(branch=branch), protected=(pattern,)) == code
    if code == "protected_ref":
        assert rules.protected(branch.lower(), (pattern.lower(),))


@pytest.mark.parametrize(
    "branch",
    [
        "",
        "refs/heads/x",
        "-x",
        "/x",
        "x/",
        "x..y",
        "x@{1}",
        "x.lock",
        "a b",
        "x~1",
        "x^",
        "x:y",
        "x?",
        "x*",
        "x[",
        "a/.b",
        "x" * 201,
        "a\\b",
        "a//b",
        ".x",
        "x/.",
        "x.",
        "a.lock/b",
        "a/b.lock/c",
        "@",
        "HEAD",
        "x\x7f",
        "x\ty",
    ],
)
def test_invalid_ref_names(branch: str) -> None:
    assert not ref_valid(branch)
    assert decide(request(branch=branch)) == "ref_invalid"


@pytest.mark.parametrize(
    "branch",
    [
        "feature/x",
        "a.b",
        "a@b",
        "x/lock",
        "x.locked",
        "@a",
        "head",
        "01a28a0c-fix",
        "x" * 200,
        ".x",
        "x.lock",
        "a.lock/b",
        "@",
        "HEAD",
        "a//b",
        "x@{1}",
        "a b",
        "a/.b",
        "-x",
        "x/",
    ],
)
def test_ref_rules_match_the_runner(branch: str) -> None:
    """The write path applies `agent_runner.operations.rules.branch_valid` to every name without `refs/`."""
    assert ref_valid(branch) == rules.branch_valid(branch)


def test_a_full_ref_is_refused_rather_than_normalised() -> None:
    assert rules.branch_valid("refs/heads/feature")
    assert not ref_valid("refs/heads/feature")


def test_a_fork_head_is_never_pushed_into_the_repository() -> None:
    assert decide(request(), read=compare(head_repo="someone/invented-core")) == "fork_head"


def test_a_moved_branch_refuses_the_update() -> None:
    assert decide(request(expected_sha="c" * 40)) == "stale_head"
    assert decide(request(), branch=ABSENT) == "stale_head"
    assert decide(request(), branch=Branch(head_sha=CURRENT, fast_forward=False)) == "not_fast_forward"


def test_a_cut_compare_fails_closed() -> None:
    """GitHub's compare drops commits beyond 250 and files beyond 300 without an error."""
    assert decide(request(), read=compare(total_commits=251)) == "compare_incomplete"
    assert decide(request(), read=compare(files_complete=False)) == "compare_incomplete"


def test_every_commit_must_be_verified_and_end_at_the_new_head() -> None:
    commits = (Commit("c" * 40, verified=False), Commit(NEW, verified=True))
    assert decide(request(), read=compare(commits=commits, total_commits=2)) == "unsigned_commit"
    assert decide(request(), read=compare(commits=(), total_commits=0)) == "unsigned_commit"
    assert decide(request(), read=compare(commits=(Commit("c" * 40, verified=True),))) == "stale_head"


@pytest.mark.parametrize(
    "path",
    [
        ".github/workflows/x.yml",
        ".github/pr-guard.json",
        ".github/actions/a/action.yml",
        ".agent/ci.json",
        "CODEOWNERS",
    ],
)
def test_workflows_and_trusted_configuration_need_a_person(path: str) -> None:
    assert decide(request(), read=compare(paths=("src/ok.py", path))) == "protected_path"


@pytest.mark.parametrize(
    "path",
    ["", "/etc/passwd", "src/../.github/workflows/x.yml", "./.github/x.yml", "a//b", "a\\b", "a\nb", "src/./x.py"],
)
def test_a_path_that_is_no_plain_repository_path_fails_closed(path: str) -> None:
    assert decide(request(), read=compare(paths=(path,))) == "protected_path"


def test_a_path_that_only_looks_alike_is_allowed() -> None:
    assert decide(request(), read=compare(paths=("docs/github/notes.md", "src/.github_helper.py"))) == "allowed"
