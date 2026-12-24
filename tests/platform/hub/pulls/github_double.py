"""A GitHub double for the pull reader (ADR-1137 sections 2 and 3): the App's token exchange and the two GraphQL
queries of `agent_hub.pulls.graphql`, answered in GitHub's current forms from an in-memory state.

The state holds repositories by `owner/name` with their facts, listed branches (head, CI rollup, check contexts),
`.github/pr-guard.json`, open and ended pull requests with comments and check contexts. Pages are as small as a test
sets them (`page`), so the reader's paging is exercised with a few items. `answers` queues answers that replace the
next GraphQL answer (an error status, a rate limit, a malformed body); `errors` makes a repository answer GitHub's
`NOT_FOUND` or `FORBIDDEN` on its path. Every request is recorded in `queries` (its operation and variables).
No name of a private repository: every repository and person here is invented.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx

from tests.platform.hub.pulls.test_github_app import token_answer

INSTALLATION = 77


def iso(at: datetime) -> str:
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def check_run(
    name: str,
    database_id: int,
    *,
    status: str = "COMPLETED",
    conclusion: str | None = "SUCCESS",
    workflow: str | None = "platform-static",
    suite_id: int = 900,
    app: str | None = "GitHub Actions",
) -> dict[str, Any]:
    """A `CheckRun` node of a rollup's contexts, with its check suite."""
    return {
        "__typename": "CheckRun",
        "databaseId": database_id,
        "name": name,
        "status": status,
        "conclusion": conclusion,
        "startedAt": "2026-11-21T11:50:00Z",
        "completedAt": "2026-11-21T11:55:00Z" if status == "COMPLETED" else None,
        "checkSuite": {
            "databaseId": suite_id,
            "status": status,
            "conclusion": conclusion,
            "app": None if app is None else {"name": app},
            "workflowRun": None if workflow is None else {"workflow": {"name": workflow}},
        },
    }


def status(context: str, state: str = "SUCCESS", node_id: str = "SC_kwDOAAAAAc8AAAAB") -> dict[str, Any]:
    """A `StatusContext` node of a rollup's contexts."""
    return {
        "__typename": "StatusContext",
        "id": node_id,
        "context": context,
        "state": state,
        "createdAt": "2026-11-21T11:51:00Z",
    }


def actor(login: str | None) -> dict[str, Any] | None:
    """An actor object as GraphQL answers it for the login the REST API and webhook payloads carry: a GitHub App
    (`name[bot]`) is a `Bot` whose login lacks the suffix `[bot]`, anyone else a `User`; None for no actor."""
    if login is None:
        return None
    if login.endswith("[bot]"):
        return {"__typename": "Bot", "login": login.removesuffix("[bot]")}
    return {"__typename": "User", "login": login}


def comment(
    database_id: int, body: str, *, author: str | None = "dev-one", at: str = "2026-11-21T11:40:00Z"
) -> dict[str, Any]:
    return {
        "databaseId": database_id,
        "createdAt": at,
        "body": body,
        "author": actor(author),
    }


@dataclass
class FakePull:
    number: int
    head_sha: str
    title: str = "01a273cf - Hub pulls: an invented change"
    author: str | None = "dev-one"
    draft: bool = False
    labels: tuple[str, ...] = ()
    state: str = "OPEN"
    merged: bool = False
    base: str = "develop"
    head: str = "feat/invented"
    base_sha: str = "b" * 40
    mergeable: str = "MERGEABLE"
    review_decision: str | None = None
    created: str = "2026-11-20T10:00:00Z"
    updated: str = "2026-11-21T11:00:00Z"
    merged_at: str | None = None
    closed_at: str | None = None
    merged_by: str | None = None
    rollup: str | None = "SUCCESS"
    contexts: list[dict[str, Any]] = field(default_factory=list)
    comments: list[dict[str, Any]] = field(default_factory=list)
    changed_files: int = 1
    base_tip: str | None = None
    """The tip of the base branch the batched merge state query answers; None: the head of the listed branch."""
    merge_parents: tuple[str, ...] | None = None
    """The parents of the test merge commit of a `MERGEABLE` answer; None: the head and the base branch's tip."""

    def listed(self) -> dict[str, Any]:
        return {
            "number": self.number,
            "title": self.title,
            "isDraft": self.draft,
            "state": self.state,
            "createdAt": self.created,
            "updatedAt": self.updated,
            "baseRefName": self.base,
            "headRefName": self.head,
            "headRefOid": self.head_sha,
            "mergeable": self.mergeable,
            "reviewDecision": self.review_decision,
            "author": actor(self.author),
            "labels": {"nodes": [{"name": name} for name in self.labels]},
            "comments": {"totalCount": len(self.comments)},
            "commits": {
                "nodes": [{"commit": {"statusCheckRollup": None if self.rollup is None else {"state": self.rollup}}}]
            },
        }


def _operation(query: str) -> str:
    """The operation a query is recorded as: `reconcile`, `merges` (the batched merge state read) or `pull`."""
    if query.startswith("query Reconcile"):
        return "reconcile"
    return "merges" if query.startswith("query Merges") else "pull"


def _page(items: list[Any], cursor: str | None, size: int) -> tuple[list[Any], dict[str, Any]]:
    start = 0 if cursor is None else int(cursor)
    end = start + size
    return items[start:end], {"hasNextPage": end < len(items), "endCursor": str(end) if end < len(items) else None}


@dataclass
class FakeBranch:
    head_sha: str | None
    rollup: str | None = "SUCCESS"
    contexts: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class FakeRepo:
    github_id: int = 4242
    private: bool = False
    default_branch: str | None = "main"
    open_issues: int = 3
    guard: str | None = json.dumps({"one_review_authors": ["dev-one"]})
    branches: dict[str, FakeBranch] = field(default_factory=dict)
    pulls: dict[int, FakePull] = field(default_factory=dict)


@dataclass
class GitHub:
    """The double (module docstring)."""

    repos: dict[str, FakeRepo] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    answers: list[httpx.Response] = field(default_factory=list)
    queries: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    remaining: int = 4990
    reset_at: str = "2026-11-21T13:00:00Z"
    page: int = 100
    node_errors: set[int] = field(default_factory=set)
    """Numbers whose node of the batched merge state query answers null with an error on its path."""
    dropped: set[int] = field(default_factory=set)
    """Numbers whose node the batched merge state query leaves out of its answer."""

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    @staticmethod
    def _token(request: httpx.Request) -> httpx.Response:
        """The App's token exchange: narrowed to the asked permissions, as GitHub echoes them (ADR-1778)."""
        asked = json.loads(request.content) if request.content else {}
        if "permissions" in asked:
            return token_answer(expires_at="2026-11-30T13:00:00Z", permissions=asked["permissions"])
        return token_answer(expires_at="2026-11-30T13:00:00Z")

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == f"/app/installations/{INSTALLATION}/access_tokens":
            return self._token(request)
        body = json.loads(request.content)
        operation = _operation(body["query"])
        self.queries.append((operation, body["variables"]))
        if self.answers:
            return self.answers.pop(0)
        variables = body["variables"]
        full_name = f"{variables['owner']}/{variables['name']}".lower()
        rate = {"remaining": self.remaining, "resetAt": self.reset_at}
        error = self.errors.get(full_name)
        if error is not None or full_name not in self.repos:
            kind = error or "NOT_FOUND"
            return httpx.Response(
                200,
                json={
                    "data": {"rateLimit": rate, "repository": None},
                    "errors": [
                        {
                            "type": kind,
                            "path": ["repository"],
                            "locations": [{"line": 4, "column": 3}],
                            "message": "Could not resolve to a Repository.",
                        }
                    ],
                },
            )
        repo = self.repos[full_name]
        if operation == "merges":
            return httpx.Response(200, json=self._merges(repo, variables, rate))
        data = self._reconcile(repo, variables) if operation == "reconcile" else self._pull(repo, variables)
        if data is None:
            return httpx.Response(
                200,
                json={
                    "data": {"rateLimit": rate, "repository": {"pullRequest": None}},
                    "errors": [
                        {
                            "type": "NOT_FOUND",
                            "path": ["repository", "pullRequest"],
                            "message": "Could not resolve to a PullRequest.",
                        }
                    ],
                },
            )
        return httpx.Response(200, json={"data": {"rateLimit": rate, "repository": data}})

    def _reconcile(self, repo: FakeRepo, variables: dict[str, Any]) -> dict[str, Any]:
        open_pulls = [pull for pull in repo.pulls.values() if pull.state == "OPEN"]
        nodes, info = _page(open_pulls, variables.get("cursor"), self.page)
        data: dict[str, Any] = {
            "databaseId": repo.github_id,
            "isPrivate": repo.private,
            "pullRequests": {"pageInfo": info, "nodes": [pull.listed() for pull in nodes]},
        }
        if variables["first"]:
            data["defaultBranchRef"] = None if repo.default_branch is None else {"name": repo.default_branch}
            data["issues"] = {"totalCount": repo.open_issues}
            index = 0
            while f"branch{index}" in variables:
                name = variables[f"branch{index}"].removeprefix("refs/heads/")
                data[f"branch{index}"] = self._ref(repo.branches.get(name))
                index += 1
        if variables["guard"]:
            assert variables["guardPath"] == "HEAD:.github/pr-guard.json"
            data["guardFile"] = None if repo.guard is None else {"text": repo.guard}
        return data

    def _merges(self, repo: FakeRepo, variables: dict[str, Any], rate: dict[str, Any]) -> dict[str, Any]:
        """The answer of the batched merge state query (`agent_hub.pulls.merge_state.merge_query`): one node per alias,
        null with an error for a pull request GitHub does not have or one of `node_errors`, none for `dropped`."""
        data: dict[str, Any] = {}
        errors: list[dict[str, Any]] = []
        index = 0
        while f"n{index}" in variables:
            alias, number = f"p{index}", variables[f"n{index}"]
            index += 1
            pull = repo.pulls.get(number)
            if number in self.dropped:
                continue
            if pull is None or number in self.node_errors:
                data[alias] = None
                errors.append({"type": "NOT_FOUND", "path": ["repository", alias], "message": "Could not resolve."})
                continue
            data[alias] = self._merge(repo, pull)
        answer: dict[str, Any] = {"data": {"rateLimit": rate, "repository": data}}
        if errors:
            answer["errors"] = errors
        return answer

    @staticmethod
    def _merge(repo: FakeRepo, pull: FakePull) -> dict[str, Any]:
        """One `...Merge` node: GitHub answers a test merge commit only with `MERGEABLE`."""
        branch = repo.branches.get(pull.base)
        tip = pull.base_tip or (None if branch is None else branch.head_sha)
        merge: dict[str, Any] | None = None
        if pull.mergeable == "MERGEABLE" and tip is not None:
            parents = pull.merge_parents or (pull.head_sha, tip)
            merge = {"parents": {"nodes": [{"oid": oid} for oid in parents]}}
        return {
            "number": pull.number,
            "state": pull.state,
            "isDraft": pull.draft,
            "title": pull.title,
            "labels": {"nodes": [{"name": name} for name in pull.labels]},
            "mergeable": pull.mergeable,
            "headRefOid": pull.head_sha,
            "baseRefName": pull.base,
            "baseRefOid": pull.base_sha,
            "changedFiles": 0 if pull.mergeable == "UNKNOWN" else pull.changed_files,
            "baseRef": None if tip is None else {"target": {"oid": tip}},
            "potentialMergeCommit": merge,
        }

    @staticmethod
    def _ref(branch: FakeBranch | None) -> dict[str, Any] | None:
        if branch is None or branch.head_sha is None:
            return None
        rollup = None
        if branch.rollup is not None:
            rollup = {
                "state": branch.rollup,
                "contexts": {"pageInfo": {"hasNextPage": False}, "nodes": branch.contexts},
            }
        return {"target": {"oid": branch.head_sha, "statusCheckRollup": rollup}}

    def _pull(self, repo: FakeRepo, variables: dict[str, Any]) -> dict[str, Any] | None:
        pull = repo.pulls.get(variables["number"])
        if pull is None:
            return None
        node = pull.listed()
        node.update(
            {
                "id": f"PR_node{pull.number}",  # GitHub's node ID, which the reader keeps (WP-29b, E-93)
                "baseRefOid": pull.base_sha,
                "merged": pull.merged,
                "mergedAt": pull.merged_at,
                "closedAt": pull.closed_at,
                # GitHub answers 0 while it has not computed the new head's diff (merge state `UNKNOWN`)
                "changedFiles": 0 if pull.mergeable == "UNKNOWN" else pull.changed_files,
                "mergedBy": actor(pull.merged_by),
            }
        )
        if variables["withComments"]:
            nodes, info = _page(pull.comments, variables.get("comments"), self.page)
            node["allComments"] = {"pageInfo": info, "nodes": nodes}
        if variables["withContexts"]:
            if pull.rollup is None:
                rollup = None
            else:
                contexts, info = _page(pull.contexts, variables.get("contexts"), self.page)
                rollup = {"contexts": {"pageInfo": info, "nodes": contexts}}
            node["head"] = {"nodes": [{"commit": {"oid": pull.head_sha, "statusCheckRollup": rollup}}]}
        return {"pullRequest": node}
