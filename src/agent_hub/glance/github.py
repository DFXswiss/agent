"""The `Source` of the stage decision (`agent_hub.glance.stages`) at GitHub: the hub's read-only GitHub App.

`AppSource.ask` sends one GraphQL query (`GitHubApp.graphql`, which asks `rateLimit` and keeps the App's rate guard)
for one repository: per branch `ref(qualifiedName: "refs/heads/<branch>")` with its head (`target { oid }`) and one
`compare(headRef: "<sha>") { status behindBy }` per asked commit, and per pull request `pullRequest(number: n)
{ mergeCommit { oid } }`. Branch names and commits are written into the query only after their form is checked
(`BRANCH_RE` of `agent_hub.pulls.core_repos`, 40 or 64 hex digits), numbers are integers; nothing else of the caller's
reaches the query. A part GitHub does not answer (a commit it does not know, a missing branch) is None in the answer;
a repository GitHub does not show is the App's error `not_found` (or `forbidden`), raised as `GitHubAppError`.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from agent_hub.glance.stages import Answer, Compared
from agent_hub.pulls.core_repos import BRANCH_RE
from agent_hub.pulls.github_app import GitHubAppError, GraphQLAnswer

SHA_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
STATUSES = frozenset({"IDENTICAL", "BEHIND", "AHEAD", "DIVERGED"})


class GraphQL(Protocol):
    """What the source needs of the App client (`agent_hub.pulls.github_app.GitHubApp.graphql`)."""

    async def graphql(self, query: str, variables: Mapping[str, Any] | None = None) -> GraphQLAnswer: ...


def query_of(compares: Sequence[tuple[str, str]], pulls: Sequence[int]) -> tuple[str, dict[Any, Any]]:
    """The query text and the aliases it uses: `aliases[(branch, sha)] = (branch alias, compare alias)`, `aliases[n]`
    the alias of pull request `n`, `aliases[branch]` the alias of the branch."""
    branches: list[str] = []
    for branch, sha in compares:
        if BRANCH_RE.fullmatch(branch) is None or SHA_RE.fullmatch(sha) is None:
            raise ValueError("a branch or commit out of form")
        if branch not in branches:
            branches.append(branch)
    aliases: dict[Any, Any] = {}
    parts: list[str] = []
    for index, branch in enumerate(branches):
        inner: list[str] = []
        for number, (asked, sha) in enumerate(dict.fromkeys(compares)):
            if asked == branch:
                aliases[(asked, sha)] = (f"b{index}", f"c{number}")
                inner.append(f'c{number}: compare(headRef: "{sha}") {{ status behindBy }}')
        aliases[branch] = f"b{index}"
        parts.append(f'b{index}: ref(qualifiedName: "refs/heads/{branch}") {{ target {{ oid }} {" ".join(inner)} }}')
    for number in dict.fromkeys(pulls):
        if type(number) is not int or number < 1:
            raise ValueError("a pull request number out of form")
        aliases[number] = f"p{number}"
        parts.append(f"p{number}: pullRequest(number: {number}) {{ mergeCommit {{ oid }} }}")
    text = (
        "query($owner: String!, $name: String!) { rateLimit { remaining resetAt }"
        f" repository(owner: $owner, name: $name) {{ {' '.join(parts)} }} }}"
    )
    return text, aliases


def _oid(value: object) -> str | None:
    found = value.get("oid") if isinstance(value, dict) else None
    return found if isinstance(found, str) and SHA_RE.fullmatch(found) is not None else None


def _compared(value: object) -> Compared | None:
    if not isinstance(value, dict):
        return None
    status, behind = value.get("status"), value.get("behindBy")
    if status not in STATUSES or type(behind) is not int or behind < 0:
        return None
    return Compared(str(status), behind)


def parse(
    data: dict[str, Any], aliases: dict[Any, Any], compares: Sequence[tuple[str, str]], pulls: Sequence[int]
) -> Answer:
    """The `Answer` of a query's `data`; every part out of form is None."""
    repository = data.get("repository")
    repo = repository if isinstance(repository, dict) else {}
    found: dict[tuple[str, str], Compared | None] = {}
    heads: dict[str, str | None] = {}
    for branch, sha in compares:
        ref_alias, compare_alias = aliases[(branch, sha)]
        ref = repo.get(ref_alias)
        heads[branch] = _oid(ref.get("target")) if isinstance(ref, dict) else None
        found[(branch, sha)] = _compared(ref.get(compare_alias)) if isinstance(ref, dict) else None
    merges: dict[int, str | None] = {}
    for number in pulls:
        pull = repo.get(aliases[number])
        merges[number] = _oid(pull.get("mergeCommit")) if isinstance(pull, dict) else None
    return Answer(found, merges, heads)


class AppSource:
    """The `Source` of one repository `owner/name` read with the hub's App."""

    def __init__(self, app: GraphQL, full_name: str) -> None:
        self._app = app
        self._owner, _, self._name = full_name.partition("/")

    async def ask(self, compares: Sequence[tuple[str, str]], pulls: Sequence[int]) -> Answer:
        text, aliases = query_of(compares, pulls)
        answer = await self._app.graphql(text, {"owner": self._owner, "name": self._name})
        if not isinstance(answer.data.get("repository"), dict):
            types = tuple(issue.type for issue in answer.issues)
            raise GitHubAppError("forbidden" if "FORBIDDEN" in types else "not_found", types=types)
        return parse(answer.data, aliases, compares, pulls)
