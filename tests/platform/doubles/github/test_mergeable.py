"""U-DBL-github (KOR-48, ADR-084 sections 2 and 4): the GitHub double computes ``mergeable`` asynchronously like
GitHub, detects conflicts between the base tip and the head, advances a branch through ``POST /_double/commits``, and
serves merge commits (two parents) to compare, trees, blobs, tarballs and the fast-forward check of ref updates. The
merge of a pull request (KOR-51) is `test_reviews.py`.
"""

from __future__ import annotations

import asyncio
import io
import tarfile
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, cast
from urllib.parse import urlsplit

import pytest

from agent_doubles.github import render
from agent_doubles.github.objects import EXEC_MODE
from agent_doubles.github.repos import CheckRun, CommitStatus, Repo, Review, SeedError, World
from agent_hub.automerge import hubfacts
from agent_hub.automerge.rules import methods
from agent_hub.pulls.github_app import AppCredentials, GitHubApp, _Token
from agent_hub.pulls.graphql import PULL_QUERY
from agent_runner.github import pullbatch, pullquery

REPO = "/repos/octo-org/hello"
PULL_ROUTE = "GET /repos/{owner}/{repo}/pulls/{number}"


def seed(*, draft: bool = False, state: str = "open") -> dict[str, Any]:
    """`octo-org/hello`: `main` (README.md, src/app.py), `feature` from main changing src/app.py, pull request #1
    feature -> main."""
    return {
        "users": [{"login": "octo-user", "id": 101, "tokens": ["double-user-token"]}],
        "repositories": [
            {
                "full_name": "octo-org/hello",
                "branches": [
                    {"name": "main", "commits": [{"files": {"README.md": "hello\n", "src/app.py": "x = 1\n"}}]},
                    {"name": "feature", "from": "main", "commits": [{"files": {"src/app.py": "x = 2\n"}}]},
                    {"name": "topic", "from": "main", "commits": [{"files": {"docs/a.md": "a\n"}}]},
                ],
                "pulls": [
                    {"title": "Feature", "head": "feature", "base": "main", "draft": draft, "user": "octo-user"},
                    {"title": "Closed", "head": "feature", "base": "main", "state": "closed", "user": "octo-user"},
                ][: 1 if state == "open" else 2],
            }
        ],
        "installations": [{"account": "octo-org", "repository_selection": "all", "users": ["octo-user"]}],
    }


def mergeable(gh: Any, number: int = 1) -> tuple[Any, Any]:
    pull = gh.get(f"{REPO}/pulls/{number}")
    return pull["mergeable"], pull["mergeable_state"]


def advance(gh: Any, branch: str, files: dict[str, Any]) -> str:
    answer = gh.control("POST", "commits", {"repo": "octo-org/hello", "branch": branch, "commit": {"files": files}})
    assert answer.status == 200, answer.body
    sha: str = answer.json()["sha"]
    return sha


def head(gh: Any, branch: str) -> str:
    sha: str = gh.get(f"{REPO}/git/ref/heads/{branch}")["object"]["sha"]
    return sha


def test_the_first_read_after_a_change_is_unknown_and_starts_the_computation(start_github: Callable[..., Any]) -> None:
    gh = start_github(seed())
    assert mergeable(gh) == (None, "unknown")
    assert mergeable(gh) == (True, "clean")
    assert gh.get(f"{REPO}/pulls/1")["rebaseable"] is True
    assert mergeable(gh) == (True, "clean")
    # the base moves without touching the head's file: unknown once, then clean again
    advance(gh, "main", {"README.md": "hello\nthere\n"})
    assert mergeable(gh) == (None, "unknown")
    assert mergeable(gh) == (True, "clean")
    # the base moves with a conflicting change of the head's file
    advance(gh, "main", {"src/app.py": "x = 3\n"})
    assert mergeable(gh) == (None, "unknown")
    assert mergeable(gh) == (False, "dirty")
    assert gh.get(f"{REPO}/pulls/1")["rebaseable"] is False
    # the head moves (the conflict is resolved in the head by taking the base's text): unknown, then clean
    advance(gh, "feature", {"src/app.py": "x = 3\n"})
    assert mergeable(gh) == (None, "unknown")
    assert mergeable(gh) == (True, "clean")
    # the list omits the fields; nothing here merged the pull request
    listed = gh.get(f"{REPO}/pulls")
    assert "mergeable" not in listed[0]
    pull = gh.get(f"{REPO}/pulls/1")
    assert (pull["state"], pull["merged"], pull["merged_at"], pull["merge_commit_sha"]) == ("open", False, None, None)
    assert gh.state()["ok"] is True


def test_a_draft_says_draft_with_and_without_a_conflict(start_github: Callable[..., Any]) -> None:
    gh = start_github(seed(draft=True))
    assert mergeable(gh) == (None, "unknown")
    assert mergeable(gh) == (True, "draft")
    advance(gh, "main", {"src/app.py": "x = 3\n"})
    assert mergeable(gh) == (None, "unknown")
    assert mergeable(gh) == (False, "draft")


def rules(*contexts: str, strict: bool = False, approvals: int = 0) -> list[dict[str, Any]]:
    """The rules of a branch as GitHub lists them (`GET …/rules/branches/{branch}`)."""
    checks = [{"context": name} for name in contexts]
    return [
        {
            "type": "pull_request",
            "parameters": {"required_approving_review_count": approvals, "dismiss_stale_reviews_on_push": True},
        },
        {
            "type": "required_status_checks",
            "parameters": {"required_status_checks": checks, "strict_required_status_checks_policy": strict},
        },
    ]


def test_the_word_names_what_the_checks_reviews_and_rules_leave() -> None:
    """GitHub's `mergeable_state` of a pull request without a conflict, whose `mergeable` stays true: a check nothing
    requires is `unstable`, a missing or failed required one and a missing review are `blocked`."""
    world = World()
    world.seed(seed())
    repo = world.repo("octo-org", "hello")
    assert repo is not None
    pull = repo.pulls[1]
    sha = repo.head_of(pull) or ""

    def word() -> str:
        found, state = render.mergeability(repo, pull, known=True)
        assert found is True
        return state

    def run(name: str, status: str, conclusion: str | None) -> None:
        repo.check_runs.append(CheckRun(world.new_id(), name, sha, status, conclusion))

    assert word() == "clean"
    run("unit", "in_progress", None)
    assert word() == "unstable"
    run("unit", "completed", "failure")
    assert word() == "unstable"
    repo.branch_rules["main"] = rules("unit")
    assert word() == "blocked"
    run("unit", "completed", "skipped")
    assert word() == "clean"
    repo.branch_rules["main"] = rules("unit", "gate")
    assert word() == "blocked"  # it never ran
    repo.statuses.append(CommitStatus(world.new_id(), sha, "gate", "success"))
    assert word() == "clean"
    repo.statuses.append(CommitStatus(world.new_id(), sha, "other", "pending"))
    assert word() == "unstable"
    repo.branch_rules["main"] = rules("unit", approvals=1)
    assert word() == "blocked"
    review(world, repo, "APPROVED", "0" * 40)  # of an older head
    assert word() == "blocked"
    review(world, repo, "APPROVED", sha)
    assert word() == "unstable"
    review(world, repo, "CHANGES_REQUESTED", sha)
    assert word() == "blocked"


def review(world: World, repo: Repo, state: str, commit: str) -> None:
    repo.reviews.append(Review(world.new_id(), 1, "octo-user", state, commit, "", world.stamp()))


def test_a_strict_rule_wants_the_tip_of_the_base_in_the_head() -> None:
    world = World()
    world.seed(seed())
    repo = world.repo("octo-org", "hello")
    assert repo is not None
    repo.branch_rules["main"] = rules(strict=True)
    assert render.mergeability(repo, repo.pulls[1], known=True) == (True, "clean")
    world.add_commit({"repo": "octo-org/hello", "branch": "main", "commit": {"files": {"docs/b.md": "b\n"}}})
    assert render.mergeability(repo, repo.pulls[1], known=True) == (True, "behind")
    repo.branch_rules["main"] = rules()
    assert render.mergeability(repo, repo.pulls[1], known=True) == (True, "clean")


def test_a_closed_pull_request_has_no_mergeability(start_github: Callable[..., Any]) -> None:
    gh = start_github(seed(state="closed"))
    for _ in range(2):
        assert mergeable(gh, 2) == (None, "unknown")
        assert gh.get(f"{REPO}/pulls/2")["rebaseable"] is None


def test_a_created_pull_request_answers_unknown(start_github: Callable[..., Any]) -> None:
    gh = start_github(seed())
    created = gh.api("POST", f"{REPO}/pulls", {"title": "Topic", "head": "topic", "base": "main"}).json()
    assert (created["mergeable"], created["mergeable_state"]) == (None, "unknown")
    assert mergeable(gh, created["number"]) == (None, "unknown")
    assert mergeable(gh, created["number"]) == (True, "clean")


def test_the_fault_keeps_reads_unknown_for_n_reads(start_github: Callable[..., Any]) -> None:
    gh = start_github(seed())
    armed = gh.control("POST", "faults", {"faults": [{"route": PULL_ROUTE, "kind": "mergeable_unknown", "times": 3}]})
    assert armed.status == 200
    assert gh.state()["done"] is False
    assert [mergeable(gh) for _ in range(4)] == [(None, "unknown")] * 3 + [(True, "clean")]
    assert gh.state()["done"] is True


def test_the_stale_fault_answers_the_base_computed_last_for_n_reads(start_github: Callable[..., Any]) -> None:
    """c92f3ca0: GitHub answers the mergeability of the base it computed last while it computes for a base that moved;
    `base.sha` is not that base and stays as without the fault; the reads after the fault start the computation for
    the current tip as without it. `base.sha` is the base GitHub recorded when the pull request was opened (its head
    did not move since), never the base branch's current tip (#1156)."""
    gh = start_github(seed())
    opened = head(gh, "main")  # the base branch's tip when the seed opened the pull request
    gh.control("POST", "faults", {"faults": [{"route": PULL_ROUTE, "kind": "mergeable_stale"}]})
    assert mergeable(gh) == (None, "unknown")  # never computed: as without the fault
    assert gh.state()["done"] is True
    advance(gh, "main", {"src/app.py": "x = 3\n"})
    assert mergeable(gh) == (None, "unknown")
    assert mergeable(gh) == (False, "dirty")  # computed for the conflicting tip
    advance(gh, "main", {"src/app.py": "x = 2\n", "docs/b.md": "b\n"})  # the base takes the head's change: clean now
    gh.control("POST", "faults", {"faults": [{"route": PULL_ROUTE, "kind": "mergeable_stale", "times": 2}]})
    for _ in range(2):
        pull = gh.get(f"{REPO}/pulls/1")
        assert (pull["mergeable"], pull["mergeable_state"], pull["base"]["sha"]) == (False, "dirty", opened)
    assert mergeable(gh) == (None, "unknown")  # the computation for the current tip starts
    pull = gh.get(f"{REPO}/pulls/1")
    assert (pull["mergeable"], pull["base"]["sha"]) == (True, opened)
    assert opened != head(gh, "main")  # the base branch moved; the pull request's base.sha did not
    assert gh.state()["done"] is True
    # the background rounds' GraphQL query answers the same way (ADR-809): `mergeable` of the base computed last,
    # `baseRefOid` as without the fault (the recorded base); the next query, without the fault, the current tip's
    # mergeability
    advance(gh, "main", {"src/app.py": "x = 5\n"})  # conflicting again, not computed yet
    gh.control("POST", "faults", {"faults": [{"route": "POST /graphql", "kind": "mergeable_stale"}]})
    stale = background(gh)
    assert (stale["mergeable"], stale["baseRefOid"]) == ("MERGEABLE", opened)
    assert background(gh)["mergeable"] == "UNKNOWN"
    assert background(gh)["mergeable"] == "CONFLICTING"
    wrong = {"route": "GET /repos/{owner}/{repo}/git/trees/{tree}", "kind": "mergeable_stale"}
    refused = gh.control("POST", "faults", {"faults": [wrong]})
    assert refused.status == 400
    assert f"applies to {PULL_ROUTE} or POST /graphql only" in refused.json()["error"]
    assert gh.state()["done"] is True


def background(gh: Any) -> dict[str, Any]:
    """Pull request #1 as the background rounds' GraphQL query answers it."""
    variables = {"owner": "octo-org", "name": "hello", "n0": 1}
    answer = gh.api("POST", "/graphql", {"query": pullbatch.query(1), "variables": variables})
    assert answer.status == 200, answer.body
    node: dict[str, Any] = answer.json()["data"]["repository"]["p0"]
    return node


def hub_pull(gh: Any) -> dict[str, Any]:
    """Pull request #1 as the hub reader's `query Pull` answers it (`agent_hub.pulls.graphql.PULL_QUERY`)."""
    variables = {"owner": "octo-org", "name": "hello", "number": 1, "withComments": False, "withContexts": False}
    answer = gh.api("POST", "/graphql", {"query": PULL_QUERY, "variables": variables})
    assert answer.status == 200, answer.body
    node: dict[str, Any] = answer.json()["data"]["repository"]["pullRequest"]
    return node


def test_the_hub_reader_s_count_of_changed_files_is_zero_until_the_merge_state_is_computed(
    start_github: Callable[..., Any],
) -> None:
    """ADR-1417 addendum of 2026-12-22 (Review 1 of #2149 on 3e92326): GitHub computes a new head's diff
    asynchronously and answers `changedFiles` 0 while the merge state is `UNKNOWN`; `pulls.store.changed_files_of`
    keeps no count of such an answer. Once computed, the count is the number of files of the diff against the merge
    base."""
    gh = start_github(seed())
    first = hub_pull(gh)
    assert (first["mergeable"], first["changedFiles"]) == ("UNKNOWN", 0)
    computed = hub_pull(gh)
    assert (computed["mergeable"], computed["changedFiles"]) == ("MERGEABLE", 1)  # src/app.py
    # a new head with a second file: 0 again until GitHub computed it, then both files
    advance(gh, "feature", {"docs/b.md": "b\n"})
    pending = hub_pull(gh)
    assert (pending["headRefOid"], pending["mergeable"], pending["changedFiles"]) == (head(gh, "feature"), "UNKNOWN", 0)
    assert (hub_pull(gh)["mergeable"], hub_pull(gh)["changedFiles"]) == ("MERGEABLE", 2)
    # a conflicting head is computed too and counts its files
    advance(gh, "main", {"src/app.py": "x = 3\n"})
    assert hub_pull(gh)["changedFiles"] == 0
    assert (hub_pull(gh)["mergeable"], hub_pull(gh)["changedFiles"]) == ("CONFLICTING", 2)


@pytest.mark.parametrize(("name", "found"), [("hello", ["squash", "rebase"]), ("none", [])])
def test_the_hub_reader_finds_the_merge_methods_rest_hides(
    start_github: Callable[..., Any], name: str, found: list[str]
) -> None:
    """The follow-up of #3336: the double hides the merge settings in REST as GitHub does and names them in GraphQL, so
    the hub's own client finds the methods of a synthetic repository. Red on the old state: the double refused the
    query, and no method was found."""
    gh = start_github(seed())
    repo = gh.double.world.repo("octo-org", "hello")
    repo.merge_settings["allow_merge_commit"] = False
    assert "allow_merge_commit" not in gh.get(REPO)
    app = GitHubApp(AppCredentials(1, 1, cast(Any, None)), api_url=gh.double.url, clock=gh.clock)
    app._token = _Token("double-user-token", gh.clock() + 3600)  # no exchange: it is not what this tests
    read = hubfacts.AppRead(app, lambda: datetime.fromtimestamp(gh.clock(), UTC))
    assert asyncio.run(hubfacts.merge_methods(read, f"octo-org/{name}", "main")) == found
    answer = asyncio.run(app.graphql(methods.SETTINGS_QUERY, {"owner": "octo-org", "name": name}))
    assert [issue.type for issue in answer.issues] == ([] if found else ["NOT_FOUND"])
    assert (answer.data["repository"] is None) == (found == [])
    assert gh.state()["ok"] is True


@pytest.mark.parametrize("names", [{"owner": "octo-org"}, {"owner": "octo-org", "name": 1}, {"name": "hello"}])
def test_the_hub_reader_refuses_a_query_without_a_repository(
    start_github: Callable[..., Any], names: dict[str, object]
) -> None:
    """Review 2 of #3472: a query of the hub's reader whose owner or name is no text is refused and counted as a
    failure of the double."""
    gh = start_github(seed())
    answer = gh.api("POST", "/graphql", {"query": methods.SETTINGS_QUERY, "variables": names})
    assert (answer.status, [error["type"] for error in answer.json()["errors"]]) == (200, ["UNSUPPORTED"])
    assert gh.state()["failures"] == ["POST /graphql: malformed hub reader query"]


@pytest.mark.parametrize("number", [9, True, "1"])
def test_the_hub_reader_names_a_pull_request_that_does_not_exist(
    start_github: Callable[..., Any], number: object
) -> None:
    """Review 2 of #3472: the repository is answered and its pull request is null, with GitHub's `NOT_FOUND` at the
    path of the pull request, and nothing of it is a failure of the double."""
    gh = start_github(seed())
    variables = {"owner": "octo-org", "name": "hello", "number": number, "withComments": False, "withContexts": False}
    answer = gh.api("POST", "/graphql", {"query": PULL_QUERY, "variables": variables})
    assert answer.status == 200, answer.body
    assert answer.json()["data"]["repository"] == {"pullRequest": None}
    assert [(error["type"], error["path"]) for error in answer.json()["errors"]] == [
        ("NOT_FOUND", ["repository", "pullRequest"])
    ]
    assert gh.state()["ok"] is True


def test_the_commit_control_route_refuses_what_it_cannot_apply(start_github: Callable[..., Any]) -> None:
    gh = start_github(seed())
    for body, error in (
        ([], "commit request must be an object"),
        ({"repo": "octo-org/hello", "branch": "main", "extra": 1}, "commit request: unknown keys ['extra']"),
        ({"repo": "octo-org/none", "branch": "main"}, "repository 'octo-org/none' is not seeded"),
        ({"repo": "octo-org/hello", "branch": "none"}, "branch 'none' does not exist"),
        ({"repo": "octo-org/hello", "branch": "main", "commit": {"files": {"gone": None}}}, "cannot delete missing"),
    ):
        refused = gh.control("POST", "commits", body)
        assert (refused.status, refused.json()["error"][: len(error)]) == (400, error)
    assert gh.control("GET", "commits").status == 405
    before = head(gh, "main")
    sha = gh.control("POST", "commits", {"repo": "OCTO-ORG/Hello", "branch": "main"}).json()["sha"]
    commit = gh.get(f"{REPO}/git/commits/{sha}")
    assert [p["sha"] for p in commit["parents"]] == [before]
    assert commit["message"] == "Seed commit."
    assert head(gh, "main") == sha


def test_a_person_merges_an_open_pull_request_through_the_control_route(start_github: Callable[..., Any]) -> None:
    """``POST /_double/merges`` (ADR-1433): a person merges on GitHub, outside the API - a merge commit of the head into
    the base, the pull request closed and merged; what cannot be merged is refused."""
    gh = start_github(seed())
    for body, error in (
        ([], "merge request must be an object"),
        ({"repo": "octo-org/hello", "number": 1, "login": "octo-user", "x": 1}, "merge request: unknown keys ['x']"),
        ({"repo": "octo-org/none", "number": 1, "login": "octo-user"}, "repository 'octo-org/none' is not seeded"),
        ({"repo": "octo-org/hello", "number": 9, "login": "octo-user"}, "pull request 9 does not exist"),
        ({"repo": "octo-org/hello", "number": True, "login": "octo-user"}, "pull request True does not exist"),
        ({"repo": "octo-org/hello", "number": 1, "login": "nobody"}, ""),
    ):
        refused = gh.control("POST", "merges", body)
        assert (refused.status, refused.json()["error"][: len(error)]) == (400, error)
    assert gh.control("GET", "merges").status == 405
    base, tip = head(gh, "main"), head(gh, "feature")
    answer = gh.control("POST", "merges", {"repo": "OCTO-ORG/hello", "number": 1, "login": "octo-user"})
    assert answer.status == 200, answer.body
    sha = answer.json()["sha"]
    assert answer.json()["merged"] is True
    commit = gh.get(f"{REPO}/git/commits/{sha}")
    assert [p["sha"] for p in commit["parents"]] == [base, tip]
    assert head(gh, "main") == sha
    pull = gh.get(f"{REPO}/pulls/1")
    assert (pull["state"], pull["merged"]) == ("closed", True)
    again = gh.control("POST", "merges", {"repo": "octo-org/hello", "number": 1, "login": "octo-user"})
    assert (again.status, again.json()["error"]) == (400, "pull request 1 is not mergeable")


def test_a_draft_or_conflicting_pull_request_is_not_merged_by_the_control_route(
    start_github: Callable[..., Any],
) -> None:
    gh = start_github(seed(draft=True))
    body = {"repo": "octo-org/hello", "number": 1, "login": "octo-user"}
    assert gh.control("POST", "merges", body).json()["error"] == "pull request 1 is not mergeable"
    gh = start_github(seed())
    advance(gh, "main", {"src/app.py": "x = 3\n"})
    assert gh.control("POST", "merges", body).json()["error"] == "pull request 1 is not mergeable"


def test_merge_commits_serve_compare_trees_blobs_tarballs_and_fast_forward(start_github: Callable[..., Any]) -> None:
    """The flow of `github.merge_base`, `github.commit` with `merge: true` and `github.push` against the double."""
    gh = start_github(seed())
    advance(gh, "main", {"src/app.py": "x = 3\n", "docs/new.md": "new\n"})
    base_tip, pr_head = head(gh, "main"), head(gh, "feature")
    first = gh.get(f"{REPO}/compare/{base_tip}...{pr_head}")
    assert first["status"] == "diverged"
    merge_base = first["merge_base_commit"]["sha"]
    assert merge_base == gh.get(f"{REPO}/git/commits/{base_tip}")["parents"][0]["sha"]
    for sha in (merge_base, pr_head, base_tip):
        listed = gh.get(f"{REPO}/git/trees/{sha}?recursive=1")
        assert listed["truncated"] is False
    base_tree = gh.get(f"{REPO}/git/trees/{base_tip}?recursive=1")["tree"]
    blob = next(entry["sha"] for entry in base_tree if entry["path"] == "docs/new.md")
    assert gh.get(f"{REPO}/git/blobs/{blob}")["content"] == "bmV3Cg==\n"
    # the resolved merge: the base's tree with the head's resolution of src/app.py, parents [head, base tip]
    resolved = gh.api(
        "POST",
        f"{REPO}/git/trees",
        {
            "base_tree": gh.get(f"{REPO}/git/commits/{base_tip}")["tree"]["sha"],
            "tree": [{"path": "src/app.py", "mode": "100644", "type": "blob", "content": "x = 4\n"}],
        },
    ).json()["sha"]
    made = gh.api(
        "POST", f"{REPO}/git/commits", {"message": "Merge main.", "tree": resolved, "parents": [pr_head, base_tip]}
    )
    merge = made.json()
    assert [p["sha"] for p in merge["parents"]] == [pr_head, base_tip]
    sha = merge["sha"]
    # compare sees the merge commit containing both sides; its merge base with the base tip is the base tip
    after = gh.get(f"{REPO}/compare/{base_tip}...{sha}")
    assert (after["status"], after["ahead_by"], after["behind_by"]) == ("ahead", 2, 0)
    assert after["merge_base_commit"]["sha"] == base_tip
    back = gh.get(f"{REPO}/compare/{sha}...{base_tip}")
    assert (back["status"], back["behind_by"]) == ("behind", 2)
    identical = gh.get(f"{REPO}/compare/{sha}...{sha}")
    assert identical["status"] == "identical"
    # tree, tarball and blob of the merge commit
    paths = {entry["path"] for entry in gh.get(f"{REPO}/git/trees/{sha}?recursive=1")["tree"]}
    assert {"README.md", "src/app.py", "docs/new.md"} <= paths
    location = urlsplit(gh.api("GET", f"{REPO}/tarball/{sha}").headers["location"])
    archive = gh.client.request("GET", f"{location.path}?{location.query}")
    with tarfile.open(fileobj=io.BytesIO(archive.body)) as tar:
        member = tar.extractfile(f"octo-org-hello-{sha[:7]}/src/app.py")
        assert member is not None
        assert member.read() == b"x = 4\n"
    # the push: a fast-forward of the head branch (its old head is the first parent); a stale merge is refused
    assert mergeable(gh) == (None, "unknown")
    assert mergeable(gh) == (False, "dirty")
    assert gh.api("PATCH", f"{REPO}/git/refs/heads/feature", {"sha": sha, "force": False}).status == 200
    assert mergeable(gh) == (None, "unknown")
    assert mergeable(gh) == (True, "clean")
    stale = gh.api("POST", f"{REPO}/git/commits", {"message": "Old.", "tree": resolved, "parents": [pr_head, base_tip]})
    refused = gh.api("PATCH", f"{REPO}/git/refs/heads/feature", {"sha": stale.json()["sha"]})
    assert (refused.status, refused.json()["message"]) == (422, "Update is not a fast forward")
    assert gh.get(f"{REPO}/pulls/1")["merged"] is False
    assert gh.state()["ok"] is True


def world_of(*branches: dict[str, Any]) -> World:
    world = World()
    world.seed(
        {
            "users": [{"login": "octo-user"}],
            "repositories": [{"full_name": "octo-org/hello", "branches": list(branches)}],
        }
    )
    return world


BASE = {"name": "main", "commits": [{"files": {"a.txt": "a\n", "d/x.txt": "x\n", "f": "f\n"}}]}


@pytest.mark.parametrize(
    ("ours", "theirs", "clean"),
    [
        ({"a.txt": "ours\n"}, {"d/x.txt": "theirs\n"}, True),  # different paths
        ({"a.txt": "same\n"}, {"a.txt": "same\n"}, True),  # the same change on both sides
        ({"a.txt": "ours\n"}, {"a.txt": "theirs\n"}, False),  # changed differently
        ({"a.txt": "ours\n"}, {"a.txt": None}, False),  # modified against deleted
        ({"a.txt": {"content": "a\n", "mode": EXEC_MODE}}, {"a.txt": "theirs\n"}, False),  # mode against content
        ({"new.txt": "1\n"}, {"new.txt": "2\n"}, False),  # added differently on both sides
        ({"n": "file\n"}, {"n/z.txt": "z\n"}, False),  # a file where the other side added below
        ({"d/y.txt": "y\n"}, {"d/x.txt": None, "d": "file\n"}, False),  # the same the other way round
        ({"f": None, "f/z.txt": "z\n"}, {"README": "r\n"}, True),  # a file became a directory on one side only
        ({"d/y.txt": "y\n"}, {"f": "theirs\n"}, True),  # a file the other side did not touch is no block
    ],
)
def test_conflicts_between_the_base_tip_and_the_head(ours: dict[str, Any], theirs: dict[str, Any], clean: bool) -> None:
    world = world_of(
        BASE,
        {"name": "head", "from": "main", "commits": [{"files": ours}]},
        {"name": "base", "from": "main", "commits": [{"files": theirs}]},
    )
    repo = world.repo("octo-org", "hello")
    assert repo is not None
    base, pr_head = repo.branch("base"), repo.branch("head")
    assert base is not None
    assert pr_head is not None
    assert repo.merges_cleanly(base, pr_head) is clean
    assert repo.merges_cleanly(pr_head, base) is clean


def test_unrelated_histories_merge_against_the_empty_tree() -> None:
    world = world_of(
        {"name": "main", "commits": [{"files": {"a.txt": "a\n"}}]},
        {"name": "other", "commits": [{"files": {"b.txt": "b\n"}}]},
        {"name": "clash", "commits": [{"files": {"a.txt": "else\n"}}]},
    )
    repo = world.repo("octo-org", "hello")
    assert repo is not None
    main, other, clash = (repo.branch(name) or "" for name in ("main", "other", "clash"))
    assert repo.merge_base(main, other) is None
    assert repo.merges_cleanly(main, other) is True
    assert repo.merges_cleanly(main, clash) is False


def test_add_commit_refuses_a_body_that_is_no_object() -> None:
    with pytest.raises(SeedError, match="commit must be an object"):
        world_of(BASE).add_commit({"repo": "octo-org/hello", "branch": "main", "commit": []})


def test_base_sha_is_the_base_of_the_opening_or_the_last_head_push(start_github: Callable[..., Any]) -> None:
    """#1156: GitHub's `base.sha` (and `baseRefOid`) is the base branch's tip when the pull request was opened or its
    head last moved, not the branch's current tip: a commit on the base alone leaves it, a push to the head records
    the base of that moment."""
    gh = start_github(seed())
    opened = head(gh, "main")
    moved = advance(gh, "main", {"docs/b.md": "b\n"})
    assert gh.get(f"{REPO}/pulls/1")["base"]["sha"] == opened != moved
    assert background(gh)["baseRefOid"] == opened
    assert brief(gh)["baseRefOid"] == opened  # the brief read of one pull request (`query BriefPull`) alike
    advance(gh, "feature", {"docs/c.md": "c\n"})  # the head moves: the base of now is recorded
    assert gh.get(f"{REPO}/pulls/1")["base"]["sha"] == moved
    assert background(gh)["baseRefOid"] == moved
    assert brief(gh)["baseRefOid"] == moved
    advance(gh, "main", {"docs/d.md": "d\n"})
    assert gh.get(f"{REPO}/pulls/1")["base"]["sha"] == moved
    assert brief(gh)["baseRefOid"] == moved


def brief(gh: Any) -> dict[str, Any]:
    """Pull request #1 as the brief read of one pull request answers it (`agent_runner.github.pullquery`)."""
    variables = {"owner": "octo-org", "name": "hello", "number": 1}
    answer = gh.api("POST", "/graphql", {"query": pullquery.QUERY, "variables": variables})
    assert answer.status == 200, answer.body
    node: dict[str, Any] = answer.json()["data"]["repository"]["pullRequest"]
    return node
