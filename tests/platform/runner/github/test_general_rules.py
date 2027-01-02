"""U-RUN-github: what a general GitHub request may name (`agent_runner.github.general_rules`, ADR-5867): a path has one
reading, and every way to merge, to take a pull request out of draft, to approve it or to write onto a production branch
names the act that does it.

Red on the old state: there was no general request, so nothing had to be told apart."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.records import outside_merge
from agent_runner.github import general_rules
from agent_runner.github.general_rules import Invalid, Redirect, parsed, redirect

REPO = "/repos/Example-Org/Example"
NAMED = "example-org/example"
SHA = "a" * 40


def judged(method: str, path: str, body: Any = None) -> Redirect | None:
    asked = {"method": method, "path": path} | ({} if body is None else {"body": body})
    return redirect(parsed(asked))


def invalid(method: str, path: str, body: Any = None, **more: Any) -> str:
    asked = {"method": method, "path": path, **more} | ({} if body is None else {"body": body})
    with pytest.raises(Invalid) as refused:
        redirect(parsed(asked))
    return refused.value.reason


def test_the_production_branches_are_the_hubs() -> None:
    assert set(outside_merge.RELEASE_BASES) == general_rules.PRODUCTION


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", f"{REPO}/pulls/7/merge", None),
        ("POST", f"{REPO}/actions/runs/7/cancel", None),
        ("POST", f"{REPO}/git/refs", {"ref": "refs/heads/topic", "sha": SHA}),
        ("POST", f"{REPO}/git/refs", {"ref": "refs/tags/main", "sha": SHA}),
        ("PATCH", f"{REPO}/git/refs/heads/topic", {"sha": SHA, "force": True}),
        ("DELETE", f"{REPO}/git/refs/heads/topic", None),
        ("DELETE", f"{REPO}/git/refs/tags/v1", None),
        ("POST", f"{REPO}/merges", {"base": "develop", "head": "topic"}),
        ("PUT", f"{REPO}/contents/a/main", {"branch": "topic", "message": "m", "content": ""}),
        ("POST", f"{REPO}/branches/topic/rename", {"new_name": "topic-2"}),
        ("PUT", f"{REPO}/branches/main/protection", {"enforce_admins": True}),
        ("POST", f"{REPO}/pulls/7/reviews", {"event": "REQUEST_CHANGES", "body": "b"}),
        ("PUT", f"{REPO}/pulls/7/reviews/9/dismissals", {"message": "m"}),
        ("POST", f"{REPO}/pulls/7/requested_reviewers", {"reviewers": ["octo"]}),
        ("PATCH", f"{REPO}/pulls/7", {"base": "develop"}),
        ("POST", "/user/repos", {"name": "new"}),
        ("DELETE", "/repos/example-org/example", None),
    ],
)
def test_github_alone_decides_these(method: str, path: str, body: Any) -> None:
    assert judged(method, path, body) is None


@pytest.mark.parametrize("branch", ["main", "master", "staging", "Main", "refs/heads/main", "heads/staging", " main "])
def test_a_production_branch_takes_only_its_own_merge(branch: str) -> None:
    writes: list[tuple[str, str, Any]] = [
        ("POST", f"{REPO}/merges", {"base": branch, "head": "topic"}),
        ("POST", f"{REPO}/merge-upstream", {"branch": branch}),
        ("PUT", f"{REPO}/contents/a", {"branch": branch, "message": "m", "content": ""}),
        ("DELETE", f"{REPO}/contents/a", {"branch": branch, "message": "m", "sha": SHA}),
        ("POST", f"{REPO}/git/refs", {"ref": branch, "sha": SHA}),
        ("POST", f"{REPO}/branches/topic/rename", {"new_name": branch}),
        ("POST", f"{REPO}/deployments", {"ref": branch}),
    ]
    for method, path, body in writes:
        found = judged(method, path, body)
        assert found is not None, path
        assert (found.act, found.parameters["repo"]) == ("merge", NAMED), path


@pytest.mark.parametrize(
    "path",
    [
        f"{REPO}/git/refs/heads/main",
        f"{REPO}/git/refs/heads%2Fmain",
        f"{REPO}/git/REFS/heads/main",
        "/repositories/42/git/refs/heads/main",
        "/api/v3/repos/Example-Org/Example/git/refs/heads/main",
    ],
)
@pytest.mark.parametrize("method", ["PATCH", "POST", "DELETE"])
def test_every_spelling_of_the_branch_is_read_alike(path: str, method: str) -> None:
    found = judged(method, path, {"sha": SHA, "force": True})
    assert found is not None
    assert (found.act, found.parameters["base"]) == ("merge", "main")


@pytest.mark.parametrize(
    ("path", "body"),
    [
        (f"{REPO}/contents/a", {"message": "m", "content": ""}),
        (f"{REPO}/merges", {"head": "topic"}),
        (f"{REPO}/merge-upstream", {}),
        (f"{REPO}/git/refs", {"sha": SHA}),
        (f"{REPO}/deployments", {"ref": ""}),
    ],
)
def test_a_write_names_its_branch(path: str, body: Any) -> None:
    """Without one GitHub takes the default branch, which may be a production branch."""
    assert invalid("PUT", path, body) == "branch_unnamed"


@pytest.mark.parametrize("method", ["PUT", "POST", "PATCH"])
def test_a_merge_of_a_pull_request_is_named_with_what_it_says(method: str) -> None:
    found = judged(method, f"{REPO}/pulls/7/merge", {"sha": SHA, "merge_method": "rebase"})
    assert found == Redirect("merge", {"repo": NAMED, "number": 7, "head_sha": SHA, "method": "rebase"})
    assert judged(method, f"{REPO}/pulls/7/merge", {"sha": "x", "merge_method": 1}) == Redirect(
        "merge", {"repo": NAMED, "number": 7}
    )


def test_an_approval_is_named_in_every_spelling() -> None:
    for event in ("APPROVE", "approve", " Approve "):
        found = judged("POST", f"{REPO}/pulls/7/reviews", {"event": event, "commit_id": SHA})
        assert found == Redirect("approve", {"repo": NAMED, "number": 7, "head_sha": SHA})
    found = judged("POST", f"{REPO}/pulls/7/reviews/9/events", {"event": "APPROVE"})
    assert found is not None
    assert found.act == "approve"


def test_the_merge_of_the_base_into_a_head_names_both_branches() -> None:
    assert invalid("PUT", f"{REPO}/pulls/7/update-branch") == "update_branch"


@pytest.mark.parametrize(
    "path",
    [
        "",
        "user",
        "//user",
        "/repos//x",
        "/repos/a/../b",
        "/repos/a/%2e%2e/b",
        "/repos/a/%252e%252e/b",
        "/repos/a/b/",
        "/repos/a b",
        "/user#x",
        "/repos/a/b%00",
        "/repos/a/b%5Cc",
        "/repos/a/b%3Fx",
        "/repos/a/%ff",
        "/" + "a" * 2048,
    ],
)
def test_a_path_with_two_readings_is_refused(path: str) -> None:
    assert invalid("POST", path) == "path"


@pytest.mark.parametrize("path", ["/graphql", "/GraphQL", "/api/graphql", "/graphql.json"])
def test_graphql_is_not_read_as_rest(path: str) -> None:
    assert invalid("POST", path, {"query": "{viewer{login}}"}) == "graphql"


def test_fields_in_the_query_of_a_judged_write_are_refused() -> None:
    assert invalid("PUT", f"{REPO}/contents/a?branch=main", {"branch": "topic"}) == "query"
    assert judged("GET", f"{REPO}/contents/a?ref=main") is None


@pytest.mark.parametrize("body", [[], "x", {"_method": "DELETE"}])
def test_a_body_that_is_no_plain_object_is_refused(body: Any) -> None:
    assert invalid("POST", "/user/repos", body) == "body"


def test_a_secret_in_a_path_never_reaches_the_audit() -> None:
    asked = parsed({"method": "POST", "path": "/app-manifests/one-time-code/conversions?x=1"})
    assert asked.shown == "/app-manifests/*/conversions"
    assert asked.target == "/app-manifests/one-time-code/conversions?x=1"
