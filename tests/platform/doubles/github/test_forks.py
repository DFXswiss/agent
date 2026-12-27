"""U-DBL-github (HOT-33): accounts with the role read or triage (``readonly``), forks (``fork_of``, ``allow_forking``,
``GET``/``POST …/forks``, ``POST …/merge-upstream``) and pull requests from a fork, as GitHub answers them."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from agent_doubles.github.repos import SeedError, World
from agent_runner.github import rebase

REPO = "octo-org/hello"
READER = "classic-reader"  # not a secret: the double only compares it
APP_READER = "app-reader"
OTHER = "classic-other"


def forked_seed(seed: Callable[[], Any], *, allow: bool = True, fork: bool = True) -> dict[str, Any]:
    """`base_seed` with `octo-user` reading `octo-org/hello` only (a classic token and an App token) and, with `fork`,
    its fork `octo-user/hello-mine` (another name than the parent's)."""
    data: dict[str, Any] = seed()
    user = data["users"][0]
    user["readonly"] = [REPO]
    user["tokens"] += [{"token": READER, "kind": "classic", "scopes": ["repo"]}, APP_READER]
    data["users"][1]["tokens"].append({"token": OTHER, "kind": "classic", "scopes": ["repo"]})
    data["repositories"][0]["allow_forking"] = allow
    if fork:
        data["repositories"].append({"full_name": "octo-user/hello-mine", "fork_of": REPO})
    data["installations"].append({"id": 32, "account": "octo-user", "repository_selection": "all"})
    return data


def test_a_reader_reads_but_never_writes_contents(start_github: Callable[..., Any], seed: Callable[[], Any]) -> None:
    gh = start_github(forked_seed(seed))
    found = gh.get(f"/repos/{REPO}", token=READER)
    assert found["permissions"] == {"admin": False, "maintain": False, "push": False, "triage": True, "pull": True}
    assert (found["fork"], found["allow_forking"]) == (False, True)
    main = found["default_branch"]
    sha = gh.get(f"/repos/{REPO}/git/ref/heads/{main}", token=READER)["object"]["sha"]
    body = {"ref": "refs/heads/work", "sha": sha}
    assert gh.api("POST", f"/repos/{REPO}/git/refs", body, token=READER).status == 404
    assert gh.api("POST", f"/repos/{REPO}/git/refs", body, token=APP_READER).status == 403
    # the role triage may still open issues
    assert gh.api("POST", f"/repos/{REPO}/issues", {"title": "x"}, token=READER).status == 201


def test_forks_are_listed_created_and_named_like_github(
    start_github: Callable[..., Any], seed: Callable[[], Any]
) -> None:
    gh = start_github(forked_seed(seed))
    mine = gh.get("/repos/octo-user/hello-mine", token=READER)
    assert (mine["fork"], mine["parent"]["full_name"], mine["source"]["full_name"]) == (True, REPO, REPO)
    assert mine["permissions"]["push"] is True
    listed = gh.get(f"/repos/{REPO}/forks", token=READER)
    assert [item["full_name"] for item in listed] == ["octo-user/hello-mine"]
    # the existing fork is answered, whatever its name
    again = gh.api("POST", f"/repos/{REPO}/forks", {"default_branch_only": False}, token=READER)
    assert (again.status, again.json()["full_name"]) == (202, "octo-user/hello-mine")
    # another account forks: a new repository in its account, every branch, the shared objects
    made = gh.api("POST", f"/repos/{REPO}/forks", {}, token=OTHER)
    assert (made.status, made.json()["full_name"], made.json()["fork"]) == (202, "other-user/hello", True)
    world = gh.double.world
    created = world.repo("other-user", "hello")
    parent = world.repo("octo-org", "hello")
    assert created is not None
    assert parent is not None
    assert created.objects is parent.objects
    assert created.refs == {ref: sha for ref, sha in parent.refs.items() if ref.startswith("refs/heads/")}
    # a fork of a fork names the root of the network as its source
    gh.api("POST", "/repos/other-user/hello/forks", {}, token=READER)
    nested = gh.get("/repos/octo-user/hello", token=READER)
    assert (nested["parent"]["full_name"], nested["source"]["full_name"]) == ("other-user/hello", REPO)
    # a name the account has taken already gets a number
    third = {"token": "third-token", "kind": "classic", "scopes": ["repo"]}
    gh.control("POST", "seed", {"users": [{"login": "third-user", "collaborator": [REPO], "tokens": [third]}]})
    gh.control("POST", "seed", {"repositories": [{"full_name": "third-user/hello"}]})
    numbered = gh.api("POST", f"/repos/{REPO}/forks", {}, token="third-token")
    assert numbered.json()["full_name"] == "third-user/hello-1"


def test_a_repository_that_does_not_allow_forks_refuses_a_new_one(
    start_github: Callable[..., Any], seed: Callable[[], Any]
) -> None:
    gh = start_github(forked_seed(seed, allow=False, fork=False))
    assert gh.get(f"/repos/{REPO}", token=READER)["allow_forking"] is False
    refused = gh.api("POST", f"/repos/{REPO}/forks", {}, token=READER)
    assert refused.status == 403
    assert gh.get(f"/repos/{REPO}/forks", token=READER) == []


def test_merge_upstream_fast_forwards_a_fork_that_is_behind(
    start_github: Callable[..., Any], seed: Callable[[], Any]
) -> None:
    gh = start_github(forked_seed(seed))
    fork = "/repos/octo-user/hello-mine"
    synced = gh.api("POST", f"{fork}/merge-upstream", {"branch": "main"}, token=READER)
    assert (synced.status, synced.json()["merge_type"]) == (200, "none")
    moved = gh.control("POST", "commits", {"repo": REPO, "branch": "main", "commit": {"files": {"new.txt": "n\n"}}})
    upstream = moved.json()["sha"]
    synced = gh.api("POST", f"{fork}/merge-upstream", {"branch": "main"}, token=READER)
    assert synced.json() == {
        "message": "Successfully fetched and fast-forwarded from upstream octo-org:main.",
        "merge_type": "fast-forward",
        "base_branch": "octo-org:main",
    }
    assert gh.get(f"{fork}/git/ref/heads/main", token=READER)["object"]["sha"] == upstream
    # diverged: a commit only in the fork and one only upstream
    gh.control("POST", "commits", {"repo": "octo-user/hello-mine", "branch": "main", "commit": {"files": {"a": "a"}}})
    gh.control("POST", "commits", {"repo": REPO, "branch": "main", "commit": {"files": {"b": "b"}}})
    assert gh.api("POST", f"{fork}/merge-upstream", {"branch": "main"}, token=READER).status == 409
    # a branch missing on one side, a repository that is no fork, a body without a branch
    assert gh.api("POST", f"{fork}/merge-upstream", {"branch": "nope"}, token=READER).status == 422
    assert gh.api("POST", "/repos/octo-org/second/merge-upstream", {"branch": "main"}).status == 422
    assert gh.api("POST", f"{fork}/merge-upstream", {}, token=READER).status == 422


def test_a_pull_request_comes_from_the_fork_of_another_account(
    start_github: Callable[..., Any], seed: Callable[[], Any]
) -> None:
    gh = start_github(forked_seed(seed))
    fork = "/repos/octo-user/hello-mine"
    main = gh.get(f"{fork}/git/ref/heads/main", token=READER)["object"]["sha"]
    tree = gh.get(f"{fork}/git/commits/{main}", token=READER)["tree"]["sha"]
    commit = gh.api("POST", f"{fork}/git/commits", {"message": "Fork.", "tree": tree, "parents": [main]}, token=READER)
    gh.api("POST", f"{fork}/git/refs", {"ref": "refs/heads/work", "sha": commit.json()["sha"]}, token=READER)
    body = {"title": "From the fork", "head": "octo-user:work", "base": "main"}
    created = gh.api("POST", f"/repos/{REPO}/pulls", body, token=READER)
    assert created.status == 201, created.body
    pull = created.json()
    assert (pull["head"]["label"], pull["head"]["repo"]["full_name"]) == ("octo-user:work", "octo-user/hello-mine")
    assert pull["head"]["sha"] == commit.json()["sha"]
    listed = gh.get(f"/repos/{REPO}/pulls", token=READER, headers=None)
    assert [item["number"] for item in listed] == [pull["number"]]
    found = gh.api("GET", f"/repos/{REPO}/pulls?head=octo-user:work&base=main&state=open", token=READER).json()
    assert [item["number"] for item in found] == [pull["number"]]
    assert gh.api("GET", f"/repos/{REPO}/pulls?head=octo-org:work", token=READER).json() == []
    again = gh.api("POST", f"/repos/{REPO}/pulls", body, token=READER)
    assert again.status == 422
    assert "A pull request already exists for octo-user:work." in again.body.decode()
    commits = gh.get(f"/repos/{REPO}/pulls/{pull['number']}/commits", token=READER)
    assert [item["sha"] for item in commits] == [commit.json()["sha"]]
    # an account without a fork has no head here
    unknown = gh.api("POST", f"/repos/{REPO}/pulls", {**body, "head": "nobody:work"}, token=READER)
    assert unknown.status == 422
    merged = gh.api("PUT", f"/repos/{REPO}/pulls/{pull['number']}/merge", {}, token="double-user-token")
    assert merged.status == 200, merged.body
    message = gh.double.world.repo("octo-org", "hello").objects.commit(merged.json()["sha"]).message
    assert message == f"Merge pull request #{pull['number']} from octo-user/work"


def test_a_branch_of_a_fork_is_moved_by_force(start_github: Callable[..., Any], seed: Callable[[], Any]) -> None:
    """FIX-02: `github.rebase` moves the task's own fork branch with `force: true` to a commit that is not ahead of it;
    a forced update outside a fork stays a failure of the double (`test_ref_update_is_fast_forward_only`)."""
    gh = start_github(forked_seed(seed))
    fork = "/repos/octo-user/hello-mine"
    main = gh.get(f"{fork}/git/ref/heads/main", token=READER)["object"]["sha"]
    tree = gh.get(f"{fork}/git/commits/{main}", token=READER)["tree"]["sha"]
    first = gh.api("POST", f"{fork}/git/commits", {"message": "A.", "tree": tree, "parents": [main]}, token=READER)
    other = gh.api("POST", f"{fork}/git/commits", {"message": "B.", "tree": tree, "parents": [main]}, token=READER)
    gh.api("POST", f"{fork}/git/refs", {"ref": "refs/heads/work", "sha": first.json()["sha"]}, token=READER)
    body = {"sha": other.json()["sha"]}
    assert gh.api("PATCH", f"{fork}/git/refs/heads/work", body, token=READER).status == 422  # not a fast forward
    moved = gh.api("PATCH", f"{fork}/git/refs/heads/work", {**body, "force": True}, token=READER)
    assert (moved.status, moved.json()["object"]["sha"]) == (200, other.json()["sha"])
    assert gh.api("PATCH", f"{fork}/git/refs/heads/work", {**body, "force": "yes"}, token=READER).status == 422
    assert gh.state()["failures"] == [
        "PATCH /repos/{owner}/{repo}/git/refs/{ref}: forced ref update of refs/heads/work"
    ]


def test_the_old_name_of_a_renamed_repository_redirects(
    start_github: Callable[..., Any], seed: Callable[[], Any]
) -> None:
    """HOT-56: GitHub answers a former name with ``301`` (``307`` for other methods) and ``Location``; the old name of
    a fork that was renamed after it was made is one of them."""
    data = forked_seed(seed)
    data["repositories"][-1]["former_names"] = ["octo-user/hello"]
    gh = start_github(data)
    world = gh.double.world
    mine = world.repo("octo-user", "hello-mine")
    assert mine is not None
    found = gh.api("GET", "/repos/octo-user/hello", token=READER)
    assert found.status == 301
    assert found.json()["message"] == "Moved Permanently"
    assert found.json()["url"].endswith(f"/repositories/{mine.id}")
    assert found.headers["location"] == found.json()["url"]
    assert gh.api("POST", "/repos/octo-user/hello/git/refs", {}, token=READER).status == 307
    # the fork list names the fork by its new name
    assert [item["full_name"] for item in gh.get(f"/repos/{REPO}/forks", token=READER)] == ["octo-user/hello-mine"]
    # a later rename redirects as well; an account that does not reach the repository gets 404
    world.rename(mine, "hello-ours")
    assert gh.api("GET", "/repos/octo-user/hello-mine", token=READER).status == 301
    assert gh.get("/repos/octo-user/hello-ours", token=READER)["full_name"] == "octo-user/hello-ours"
    assert gh.api("GET", "/repos/octo-user/never", token=READER).status == 404
    assert gh.api("GET", "/repos/octo-user/hello-mine", token="double-other-token").status == 404
    with pytest.raises(SeedError, match="invalid or taken"):
        world.rename(mine, "hello-ours")  # a name in use
    # a name in use never redirects
    assert world.moved_to("octo-user", "hello-ours") is None


@pytest.mark.parametrize(
    ("data", "text"),
    [
        ({"repositories": [{"full_name": "a/b", "fork_of": "a/missing"}]}, "fork_of names a repository"),
        ({"users": [{"login": "u", "readonly": ["no-slash"]}]}, "user.readonly must name repositories"),
        ({"repositories": [{"full_name": "a/b", "former_names": ["no-slash"]}]}, "invalid former name"),
        ({"repositories": [{"full_name": "a/b", "former_names": ["a/b"]}]}, "former name a/b is in use"),
    ],
)
def test_fork_seeds_are_checked(data: dict[str, Any], text: str) -> None:
    with pytest.raises(SeedError, match=text):
        World().seed(data)


def test_update_refs_moves_a_branch_only_from_the_commit_it_names(
    start_github: Callable[..., Any], seed: Callable[[], Any]
) -> None:
    """The mutation `updateRefs` as the runner sends it (`rebase.MOVE`): `beforeOid` is the lease."""
    gh = start_github(forked_seed(seed))
    fork = "/repos/octo-user/hello-mine"
    main = gh.get(f"{fork}/git/ref/heads/main", token=READER)["object"]["sha"]
    tree = gh.get(f"{fork}/git/commits/{main}", token=READER)["tree"]["sha"]

    def commit(message: str) -> str:
        body = {"message": message, "tree": tree, "parents": [main]}
        return str(gh.api("POST", f"{fork}/git/commits", body, token=READER).json()["sha"])

    one, other = commit("One."), commit("Other.")
    gh.api("POST", f"{fork}/git/refs", {"ref": "refs/heads/work", "sha": one}, token=READER)
    node = gh.get(fork, token=READER)["node_id"]
    values = {"repository": node, "name": "refs/heads/work", "before": one, "after": other}

    def move(**changed: Any) -> Any:
        body = {"query": rebase.MOVE, "variables": {**values, **changed}}
        return gh.api("POST", "/graphql", body, token=READER).json()

    def refusal(**changed: Any) -> str:
        return str(move(**changed)["errors"][0]["type"])

    def head() -> str:
        return str(gh.get(f"{fork}/git/ref/heads/work", token=READER)["object"]["sha"])

    assert refusal(before=main) == refusal(name=1) == refusal(name="refs/heads/none") == "UNPROCESSABLE"
    assert refusal(after="0" * 40) == "UNPROCESSABLE"
    assert refusal(repository="none") == "NOT_FOUND"
    parent = gh.get(f"/repos/{REPO}", token=READER)["node_id"]
    assert refusal(repository=parent) == "NOT_FOUND"  # the token only reads the parent
    assert head() == one
    assert move() == {"data": {"updateRefs": {"clientMutationId": None}}}
    assert head() == other
    assert refusal() == "UNPROCESSABLE"  # the branch has moved: never a second time from the same commit
    # the lease is the field of the mutation, not the variable: a text without it overwrites, as at GitHub
    bare = {"query": rebase.MOVE.replace("beforeOid: $before, ", ""), "variables": {**values, "after": one}}
    assert bare["query"] != rebase.MOVE
    assert "errors" not in gh.api("POST", "/graphql", bare, token=READER).json()
    assert head() == one
