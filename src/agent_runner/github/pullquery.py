"""One GraphQL query for a brief `github.get_pull_request` (ADR-1052 section 2).

A brief read of a pull request (`pulls._brief`) asked GitHub's REST API for the pull request - again after 1 s and 2 s
while GitHub computes `mergeable` (`pulls.REREAD_DELAYS`) - and for the check runs and the combined status of its head
(`merge.checks_of`): three to five requests on the `core` budget, which the organization's App installation shares
with every other task. `brief` asks for the same facts with one query (`QUERY`, operation `BriefPull`) on GitHub's
separate `graphql` budget (`GitHubClient.graphql_read`: a read of the operation's type, ADR-809 section 3). It asks
once (ADR-2032): a `mergeable` GitHub still computes (`UNKNOWN`) is answered as null, never asked again in the same
operation. The answer is the same as before:

- the pull request in REST's form (`rest`): `number`, `title`, `state` (`MERGED` is REST's `closed`), `draft`,
  `html_url`, `mergeable` (`MERGEABLE` true, `CONFLICTING` false, `UNKNOWN` null), `mergeable_state` (GitHub's
  `mergeStateStatus` in lower case, REST's word), `head` and `base` (`ref`, `sha`), the head with `repo.id`, GitHub's
  ID of the repository of the head (`headRepository.databaseId`, absent where GitHub names none), which only this
  device's plain result keeps (`pulls.head_repo`); `body` is null, as a brief answer has none;
- the state of the head's checks (`checks_state`): the newest check run of every name of the head commit
  (`filterBy: {checkType: LATEST}`, REST's default `filter=latest`) and the newest status of every context, judged by
  `merge.checks_state` as REST's lists are.

**REST stays the fallback**, so nothing a person reads changes: any failure of the query (a refusal, GitHub's
scheduler, an answer outside the form, a pull request GitHub answers with an error or `null`) leaves the whole read
to REST (`brief` answers None). The query is a `GitHubClient.graphql_try`: a used-up `graphql` budget leaves the read
to REST at once, and a refused query leaves no wait for the `graphql` reset in the step's note (ADR-1052 section 6).
The checks alone are left to REST (`checks_state` answers None, `merge.checks_of`
reads them as before, with its own handling of a refusal) when the query cannot name their state exactly as REST
does: an error at a part of the answer (a token without `checks` or `statuses` read), a head commit other than the
pull request's head, more check suites or check runs than one page, more status contexts than REST's one page
(`client.PER_PAGE`, as `merge.checks_of` asks), a state word outside GitHub's documented ones, or a status without
its context (the hub's own `merge.HUB_STATUSES` are left out by their contexts).
"""

from __future__ import annotations

from typing import Any

from agent_runner.github import merge, ops
from agent_runner.github.client import PER_PAGE, GitHubClient, GitHubError

NAME = "BriefPull"
PAGE = 100
"""Check suites and check runs of one page; a head with more is left to REST (module docstring)."""
QUERY = (
    f"query {NAME}($owner: String!, $name: String!, $number: Int!) {{ repository(owner: $owner, name: $name) {{"
    " pullRequest(number: $number) { number title state isDraft url mergeable mergeStateStatus"
    " headRefName headRefOid headRepository { databaseId } baseRefName baseRefOid"
    " commits(last: 1) { nodes { commit { oid"
    f" checkSuites(first: {PAGE}) {{ pageInfo {{ hasNextPage }} nodes {{"
    f" checkRuns(first: {PAGE}, filterBy: {{checkType: LATEST}}) {{ pageInfo {{ hasNextPage }}"
    " nodes { name status conclusion } } app { databaseId } } }"
    " status { contexts { context state } } } } } } } }"
)
STATES = {"OPEN": "open", "CLOSED": "closed", "MERGED": "closed"}
MERGEABLE = {"MERGEABLE": True, "CONFLICTING": False, "UNKNOWN": None}
MERGE_STATES = frozenset({"BEHIND", "BLOCKED", "CLEAN", "DIRTY", "DRAFT", "HAS_HOOKS", "UNKNOWN", "UNSTABLE"})
RUN_STATUSES = frozenset({"QUEUED", "IN_PROGRESS", "COMPLETED", "WAITING", "REQUESTED", "PENDING"})
CONCLUSIONS = frozenset(
    {
        "ACTION_REQUIRED",
        "CANCELLED",
        "FAILURE",
        "NEUTRAL",
        "SUCCESS",
        "SKIPPED",
        "STALE",
        "TIMED_OUT",
        "STARTUP_FAILURE",
    }
)
STATUS_STATES = frozenset({"ERROR", "FAILURE", "PENDING", "SUCCESS"})


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError(value)
    return value


def _sha(value: object) -> str:
    if not isinstance(value, str) or not ops.SHA_RE.fullmatch(value):
        raise ValueError(value)
    return value


def rest(node: object) -> dict[str, Any] | None:
    """The pull request of the query in REST's form (module docstring), None for a node outside the form."""
    if not isinstance(node, dict):
        return None
    try:
        number, state, merge_state = node.get("number"), node.get("state"), node.get("mergeStateStatus")
        mergeable, draft = node.get("mergeable"), node.get("isDraft")
        if not isinstance(number, int) or isinstance(number, bool) or not isinstance(draft, bool):
            return None
        if state not in STATES or mergeable not in MERGEABLE or merge_state not in MERGE_STATES:
            return None
        return {
            "number": number,
            "title": _text(node.get("title")),
            "body": None,
            "state": STATES[state],
            "draft": draft,
            "html_url": _text(node.get("url")),
            "mergeable": MERGEABLE[mergeable],
            "mergeable_state": merge_state.lower(),
            "head": {"ref": _text(node.get("headRefName")), "sha": _sha(node.get("headRefOid")), **_repo(node)},
            "base": {"ref": _text(node.get("baseRefName")), "sha": _sha(node.get("baseRefOid"))},
        }
    except ValueError:
        return None


def _repo(node: dict[str, Any]) -> dict[str, Any]:
    """`{repo: {id}}` of the head, GitHub's ID of the repository of the head as REST names it (`head.repo.id`, which
    `pulls.head_repo` keeps); `{}` where the answer names none (a deleted fork's head repository is null)."""
    found = node.get("headRepository")
    named = ops.repo_id({"id": found.get("databaseId")} if isinstance(found, dict) else None)
    return {} if named is None else {"repo": {"id": named}}


def _page(value: object) -> list[Any] | None:
    """The nodes of a connection of one page, None for another form or a connection with a next page."""
    if not isinstance(value, dict):
        return None
    info, nodes = value.get("pageInfo"), value.get("nodes")
    if not isinstance(info, dict) or info.get("hasNextPage") is not False or not isinstance(nodes, list):
        return None
    return nodes


def _run(value: object) -> dict[str, Any] | None:
    found = value if isinstance(value, dict) else {}
    status, conclusion = found.get("status"), found.get("conclusion")
    if status not in RUN_STATUSES or (conclusion is not None and conclusion not in CONCLUSIONS):
        return None
    return {"status": str(status).lower(), "conclusion": None if conclusion is None else str(conclusion).lower()}


def _runs(commit: dict[str, Any]) -> list[dict[str, Any]] | None:
    """The check runs of the commit's suites in REST's words, None for another form or more than one page."""
    suites = _page(commit.get("checkSuites"))
    runs: list[dict[str, Any] | None] = []
    for suite in suites or []:
        found = _page(suite.get("checkRuns") if isinstance(suite, dict) else None)
        if found is None:
            return None
        app = suite.get("app") if isinstance(suite, dict) else None
        ident = app.get("databaseId") if isinstance(app, dict) else None
        # a check run of the hub's App that only shows a run is no check of the head (ADR-3794)
        runs.extend(
            _run(item) for item in found if not (isinstance(item, dict) and merge.shown(ident, item.get("name")))
        )
    if suites is None or any(run is None for run in runs):
        return None
    return [run for run in runs if run is not None]


def _statuses(commit: dict[str, Any]) -> list[dict[str, Any]] | None:
    """The status contexts of the commit in REST's words (none for GitHub's `null`: the commit has no status), None for
    another form or more than REST's one page."""
    status = commit.get("status")
    listed = [] if status is None else status.get("contexts") if isinstance(status, dict) else None
    if not isinstance(listed, list) or len(listed) > PER_PAGE:
        return None
    items = [item if isinstance(item, dict) else {} for item in listed]
    if any(item.get("state") not in STATUS_STATES or not isinstance(item.get("context"), str) for item in items):
        return None
    # the context counts: the hub's own statuses `merge.HUB_STATUSES` are no checks of the head (`merge.checks_state`)
    return [{"context": item["context"], "state": str(item["state"]).lower()} for item in items]


def checks_state(node: dict[str, Any], head: str) -> str | None:
    """The state of the head's checks (`merge.checks_state`) from the query's head commit, None when the query cannot
    name it exactly as REST does (module docstring)."""
    commits = node.get("commits")
    nodes = commits.get("nodes") if isinstance(commits, dict) else None
    last = nodes[-1] if isinstance(nodes, list) and nodes else None
    commit = last.get("commit") if isinstance(last, dict) else None
    if not isinstance(commit, dict) or commit.get("oid") != head:
        return None
    runs, statuses = _runs(commit), _statuses(commit)
    return None if runs is None or statuses is None else merge.checks_state(runs, statuses)


async def _ask(client: GitHubClient, repo: str, number: int) -> tuple[dict[str, Any], list[Any]] | None:
    """One query: the pull request's node and the errors of the answer, None when it cannot be used."""
    owner, name = repo.split("/", 1)
    try:
        data, errors = await client.graphql_try(QUERY, {"owner": owner, "name": name, "number": number})
    except GitHubError:
        return None
    found = data.get("repository") if data is not None else None
    node = found.get("pullRequest") if isinstance(found, dict) else None
    return (node, errors) if isinstance(node, dict) else None


async def brief(client: GitHubClient, repo: str, number: int) -> tuple[dict[str, Any], str | None] | None:
    """The pull request in REST's form and the state of its head's checks (None: REST reads them) from one query, an
    unknown `mergeable` as null; None when the query cannot answer (REST reads everything, module docstring)."""
    asked = await _ask(client, repo, number)
    pull = None if asked is None else rest(asked[0])
    if asked is None or pull is None:
        return None
    node, errors = asked
    return pull, None if errors else checks_state(node, pull["head"]["sha"])
