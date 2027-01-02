"""A GitHub double for the pull reader (ADR-1137 sections 2 and 3): the App's token exchange and the GraphQL
queries of `agent_hub.pulls.graphql`, answered in GitHub's current forms from an in-memory state.

The state holds repositories by `owner/name` with their facts, listed branches (head, CI rollup, check contexts),
`.github/pr-guard.json`, open and ended pull requests with comments and check contexts. Pages are as small as a test
sets them (`page`), so the reader's paging is exercised with a few items. `answers` queues answers that replace the
next GraphQL answer (an error status, a rate limit, a malformed body); `errors` makes a repository answer GitHub's
`NOT_FOUND` or `FORBIDDEN` on its path. Every request is recorded in `queries` (its operation and variables).
No name of a private repository: every repository and person here is invented.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx

from tests.platform.hub.pulls.test_github_app import token_answer

INSTALLATION = 77


def iso(at: datetime) -> str:
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def blob_id(text: str) -> str:
    """The Git blob ID of a text file."""
    data = text.encode()
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def tree_id(folder: dict[str, str]) -> str:
    """An ID of a folder of text files by their names, another one whenever a name or a text is."""
    return hashlib.sha1(repr(sorted(folder.items())).encode(), usedforsecurity=False).hexdigest()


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


TIMELINE = 100
"""The events of a pull request GitHub answers at once."""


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
    events: list[tuple[str, str]] = field(default_factory=list)
    """The events that closed, merged and reopened it: GitHub's type and the time."""

    def timeline(self, before: str | None, size: int) -> dict[str, Any]:
        """The `size` newest events before the cursor, the oldest of them first, as GitHub answers `last`."""
        events = sorted(self.events, key=lambda event: event[1])
        end = len(events) if before is None else int(before)
        start = max(end - size, 0)
        return {
            "pageInfo": {"hasPreviousPage": start > 0, "startCursor": str(start) if end > start else None},
            "nodes": [{"__typename": kind, "createdAt": at} for kind, at in events[start:end]],
        }

    def lived(self) -> dict[str, Any]:
        return {
            "number": self.number,
            "title": self.title,
            "state": self.state,
            "createdAt": self.created,
            "updatedAt": self.updated,
            "closedAt": self.closed_at,
            "baseRefName": self.base,
            "headRefName": self.head,
            "timelineItems": self.timeline(None, TIMELINE),
        }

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
    default_tip: str | None = None
    """The tip of the default branch (`defaultBranchRef.target.oid`); None answers no target."""
    contained: set[str] = field(default_factory=set)
    """The commits contained in the default branch besides its tip: GitHub's `compare` of the default branch with one
    of them answers `BEHIND`, with any other commit `DIVERGED` (ADR-695 addendum of 2026-12-30)."""
    commit_heads: bool = True
    """Whether GitHub takes a commit as `headRef` of `Ref.compare`; False answers every comparison null with an error
    on its path, while the REST compare still answers (`GitHub.rest`)."""
    unknown: set[str] = field(default_factory=set)
    """The commits GitHub does not know: every comparison with one is null, the REST compare answers 404."""
    guard: str | None = json.dumps({"one_review_authors": ["dev-one"]})
    branches: dict[str, FakeBranch] = field(default_factory=dict)
    pulls: dict[int, FakePull] = field(default_factory=dict)
    files: dict[tuple[str, str], str] = field(default_factory=dict)
    """The text files the reader asks for (ADR-2784), by branch and path."""
    truncated: set[str] = field(default_factory=set)
    """The blob IDs whose text GitHub cuts."""
    binary: set[str] = field(default_factory=set)
    """The blob IDs GitHub answers without a text."""
    lost: set[str] = field(default_factory=set)
    """The blob IDs GitHub answers null for."""

    def folder(self, branch: str, path: str) -> dict[str, str]:
        """The files directly in a folder of a branch by their names."""
        found = {file.rpartition("/"): text for (of, file), text in self.files.items() if of == branch}
        return {name: text for (place, _, name), text in found.items() if place == path}


@dataclass
class GitHub:
    """The double (module docstring)."""

    repos: dict[str, FakeRepo] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    answers: list[httpx.Response] = field(default_factory=list)
    queries: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    part_errors: list[dict[str, Any]] = field(default_factory=list)
    """Errors of parts of the reconciliation, which GitHub answers beside its data."""
    list_errors: list[dict[str, Any]] = field(default_factory=list)
    """The same of the query for the contents of lists."""
    remaining: int = 4990
    reset_at: str = "2026-11-21T13:00:00Z"
    page: int = 100
    compare_breaks: bool = False
    """Whether a first page that asks comparisons fails as a whole (502), as a query GitHub could not finish would."""
    rest: list[str] = field(default_factory=list)
    """The paths of the REST compares asked, in order."""

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def _compare(self, request: httpx.Request) -> httpx.Response:
        """GitHub's REST compare `/repos/{owner}/{name}/compare/{tip}...{commit}` of `FakeRepo`'s default branch."""
        self.rest.append(request.url.path)
        owner, name, _, spec = request.url.path.removeprefix("/repos/").split("/", 3)
        repo = self.repos.get(f"{owner}/{name}".lower())
        base, _, head = spec.partition("...")
        if repo is None or repo.default_tip is None or base != repo.default_tip or head in repo.unknown:
            return httpx.Response(404, json={"message": "Not Found"})
        inside = head == base or head in repo.contained
        status = "identical" if head == base else "behind" if inside else "diverged"
        commit = {"sha": base}
        answer: dict[str, Any] = {"status": status, "ahead_by": 0 if inside else 1, "base_commit": commit}
        # the merge base: the commit itself when the tip contains it, else a commit below both
        answer["merge_base_commit"] = {"sha": head if inside else "0f" * 20}
        answer["commits"] = []
        return httpx.Response(200, json=answer)

    def _aside(self, request: httpx.Request) -> httpx.Response | None:
        """The answers beside the GraphQL queries: the installation token, the REST compare, and the first page that
        fails as a whole while `compare_breaks`; None for every other request."""
        if request.url.path == f"/app/installations/{INSTALLATION}/access_tokens":
            asked = json.loads(request.content) if request.content else {}
            if "permissions" in asked:  # narrowed to the asked permissions, as GitHub echoes them (ADR-1778)
                return token_answer(expires_at="2026-11-30T13:00:00Z", permissions=asked["permissions"])
            return token_answer(expires_at="2026-11-30T13:00:00Z")
        if request.method == "GET" and "/compare/" in request.url.path:
            return self._compare(request)
        variables = json.loads(request.content)["variables"]
        if self.compare_breaks and variables.get("first") and "base0" in variables:
            self.queries.append(("reconcile", variables))
            return httpx.Response(502, json={"message": "Server Error"})
        return None

    def handle(self, request: httpx.Request) -> httpx.Response:
        aside = self._aside(request)
        if aside is not None:
            return aside
        body = json.loads(request.content)
        operation = body["query"].removeprefix("query ").partition("(")[0].lower()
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
        answers = {"reconcile": self._reconcile, "pull": self._pull, "lists": self._lists, "lives": self._lives}
        answers["life"] = self._life
        data = answers[operation](repo, variables)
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
        failed = {"reconcile": self.part_errors, "lists": self.list_errors}.get(operation)
        errors = {"errors": failed} if failed else {}
        return httpx.Response(200, json={"data": {"rateLimit": rate, "repository": data}, **errors})

    def _reconcile(self, repo: FakeRepo, variables: dict[str, Any]) -> dict[str, Any]:
        open_pulls = [pull for pull in repo.pulls.values() if pull.state == "OPEN"]
        nodes, info = _page(open_pulls, variables.get("cursor"), self.page)
        data: dict[str, Any] = {
            "databaseId": repo.github_id,
            "isPrivate": repo.private,
            "pullRequests": {"pageInfo": info, "nodes": [pull.listed() for pull in nodes]},
        }
        if variables["first"]:
            data["defaultBranchRef"] = None if repo.default_branch is None else self._default(repo, variables)
            data["issues"] = {"totalCount": repo.open_issues}
            index = 0
            while f"branch{index}" in variables:
                name = variables[f"branch{index}"].removeprefix("refs/heads/")
                data[f"branch{index}"] = self._ref(repo.branches.get(name))
                index += 1
            index = 0
            while f"entries{index}" in variables:
                branch, _, path = variables[f"entries{index}"].removeprefix("refs/heads/").partition(":")
                held = repo.folder(branch, path)
                file = repo.files.get((branch, path))
                oid = tree_id(held) if held else None if file is None else blob_id(file)
                data[f"entries{index}"] = None if oid is None else {"oid": oid}
                index += 1
            for name in (name for name in variables if name.startswith(("list", "production"))):
                branch, _, path = variables[name].removeprefix("refs/heads/").partition(":")
                text = repo.files.get((branch, path))
                data[name] = None if text is None else {"oid": blob_id(text)}
        if variables["guard"]:
            assert variables["guardPath"] == "HEAD:.github/pr-guard.json"
            data["guardFile"] = None if repo.guard is None else {"text": repo.guard}
        return data

    @staticmethod
    def _default(repo: FakeRepo, variables: dict[str, Any]) -> dict[str, Any]:
        """`defaultBranchRef`: the name, the tip and GitHub's `compare` with each asked `base<i>`
        (`FakeRepo.contained`)."""
        found: dict[str, Any] = {"name": repo.default_branch}
        if repo.default_tip is None:
            return found
        found["target"] = {"oid": repo.default_tip}
        index = 0
        while f"base{index}" in variables:
            base = variables[f"base{index}"]
            if not repo.commit_heads or base in repo.unknown:
                found[f"base{index}"] = None  # GitHub resolves no ref of that name: null, with an error on the path
                index += 1
                continue
            inside = base == repo.default_tip or base in repo.contained
            status = "IDENTICAL" if base == repo.default_tip else "BEHIND" if inside else "DIVERGED"
            found[f"base{index}"] = {
                "status": status,
                "aheadBy": 0 if inside else 1,
                "baseTarget": {"oid": repo.default_tip},
                "headTarget": {"oid": base},
            }
            index += 1
        return found

    @staticmethod
    def _lists(repo: FakeRepo, variables: dict[str, Any]) -> dict[str, Any]:
        held = {blob_id(text): text for text in repo.files.values()}
        folders = [repo.folder(branch, path.rpartition("/")[0]) for branch, path in repo.files]
        trees = {
            tree_id(folder): {
                "entries": [
                    {
                        "name": name,
                        "object": None
                        if blob_id(text) in repo.lost
                        else {"isTruncated": blob_id(text) in repo.truncated, "text": text},
                    }
                    for name, text in folder.items()
                ]
            }
            for folder in folders
        }
        found = {
            name: trees.get(sha, {} if sha in held else None)
            for name, sha in variables.items()
            if name.startswith("entries")
        }
        return found | {
            name: {"isTruncated": sha in repo.truncated, "text": None if sha in repo.binary else held[sha]}
            if sha in held and sha not in repo.lost
            else None
            for name, sha in variables.items()
            if name.startswith(("list", "production"))
        }

    def _ref(self, branch: FakeBranch | None) -> dict[str, Any] | None:
        """A listed branch with the first page of its head's contexts."""
        if branch is None or branch.head_sha is None:
            return None
        rollup = None
        if branch.rollup is not None:
            nodes, info = _page(branch.contexts, None, self.page)
            rollup = {
                "state": branch.rollup,
                "contexts": {"pageInfo": {"hasNextPage": info["hasNextPage"]}, "nodes": nodes},
            }
        return {"target": {"oid": branch.head_sha, "statusCheckRollup": rollup}}

    def _lives(self, repo: FakeRepo, variables: dict[str, Any]) -> dict[str, Any]:
        """The pull requests in every state, the one changed last first, with their events."""
        latest = sorted(repo.pulls.values(), key=lambda pull: pull.updated, reverse=True)
        nodes, info = _page(latest, variables.get("cursor"), self.page)
        return {
            "databaseId": repo.github_id,
            "pullRequests": {"pageInfo": info, "nodes": [pull.lived() for pull in nodes]},
        }

    @staticmethod
    def _life(repo: FakeRepo, variables: dict[str, Any]) -> dict[str, Any] | None:
        """The events of one pull request before the cursor."""
        pull = repo.pulls.get(variables["number"])
        if pull is None:
            return None
        found = {"timelineItems": pull.timeline(variables["cursor"], TIMELINE)}
        return {"databaseId": repo.github_id, "pullRequest": found}

    def _pull(self, repo: FakeRepo, variables: dict[str, Any]) -> dict[str, Any] | None:
        pull = repo.pulls.get(variables["number"])
        if pull is None:
            return None
        node = pull.listed()
        node.update(
            {
                "id": f"PR_node{pull.number}",  # GitHub's node ID, which the reader keeps (WP-29b, E-93)
                "fullDatabaseId": str(900000 + pull.number),  # a `BigInt`, which GraphQL answers as text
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
