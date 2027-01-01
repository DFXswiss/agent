"""The hub's facts of the release pull request `staging` -> `main` of DFXswiss/agent (ADR-1821 section 9).

- **Kept in the background** (`read_facts`, the job `release.facts`): for every open pull request of `dfxswiss/agent`
  from `staging` into `main` that the hub's reader keeps (`hub.core_pull`, ADR-1137) of an organization the shared
  credential provider of DFX Agent's one App can give a token for, one GraphQL read with the writer's read scope
  (`github_writer.READ`, `merge.read`): the pull request's state, branches and head, GitHub's computed merge
  (`potentialMergeCommit`: its commit, parents and tree), the head of `main` and the accounts whose newest opinion
  is an approval of exactly the head (`latestOpinionatedReviews`), apart by whether they may push to the
  repository: only such an approval counts at GitHub. The platform's own App, which writes the review of a release
  (section 7), is named among them by its bot account; no other bot is. The answer is kept in
  `hub.release_fact` (one row per organization and pull request, overwritten, its old values kept by
  `hub.keep_row()`); a failed read keeps the code in `read_error` and leaves the facts to age out. `read_at` is the
  time the read began, so facts whose `read_at` is later than a write show what came of it (`release.review.ask`).
  No GitHub call runs inside a request (E-88, ADR-1191).
- **Compared inside a request** (`check`): one indexed statement reads the reader's row of the pull request and its
  kept facts; the first difference to a release text is the refusal: `not_open` (no such open pull request from
  `staging` into `main`), `stale_head` (another head), `facts_missing` (no facts, or none read within `MAX_AGE`),
  `stale_base` (`main` moved), `stale_tree` (GitHub's merge is not exactly `[base, head]` with the text's tree). A
  missing or stale fact refuses the approval, never waits. `judge` tells a merge GitHub has not computed
  (`no_merge`) apart from another one: for the merge executor both kinds of missing facts (`UNSEEN`) are a wait
  (`release.gate.check_merge`).
- **Measured** (ADR-1914 section 2a): every answer of the reader goes into the hub's meter
  (`agent_hub.github_budgets.hub_meter`, lane `read`), and an answer of GitHub's rate limit is a held read, a recorded
  defect, not only a `read_error` that later shows as `facts_missing`.
- **The canary branch** (`Reader.read_head`): the same reader reads the head of `CANARY_BRANCH`, its parents and
  GitHub's state of its signature, in the background of every pass while a canary waits;
  `agent_hub.release.canary.read_heads` keeps them (section 13).
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
import psycopg

from agent_hub.automerge.rules.visual_copy import APP_LOGINS
from agent_hub.github_budgets import hub_meter
from agent_hub.merging.github_writer import READ, SHA, USER_AGENT
from agent_hub.merging.policy import TokenSource, TokenUnavailable
from agent_hub.pulls.github_app import API_URL, API_VERSION, TIMEOUT_SECONDS
from agent_hub.release.text import BRANCH, HEAD_BRANCH, Release, repo_now

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.release")
MAX_AGE = timedelta(seconds=180)
"""Facts older than this refuse (`facts_missing`): the job reads every `jobs.INTERVAL_SECONDS` (30 s)."""
NO_MERGE = "no_merge"
"""GitHub has computed no merge of the pull request, or none is kept (`judge`)."""
UNSEEN = frozenset({"facts_missing", NO_MERGE})
"""What `judge` answers while the hub does not know the facts: nothing it read differs from the release text."""
PULLS_PER_PASS = 20
"""The most open release pull requests one pass reads (there is one per organization in practice)."""
_OPEN = (
    "SELECT r.org_id, p.number FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.state = 'open'"
    " AND p.base = %(branch)s AND p.head = %(head)s"
    " WHERE r.full_name = %(repo)s AND r.unlisted_at IS NULL AND r.coordinated AND r.org_id = ANY(%(orgs)s::uuid[])"
    " ORDER BY r.org_id, p.number LIMIT %(limit)s"
)
"""The open release pull requests of the organizations a token can be given for (`core_repo_listed_name`, then the
unique `(repo_id, number)` of `hub.core_pull`); only of a coordinated repository (ADR-1516 section 2: one the hub reads
only for the overview is what an unlisted one is)."""
CHECK = (
    "SELECT p.state, p.base, p.head, p.head_sha, f.head_sha, f.main_sha, f.merge_sha, f.parent_base, f.parent_head,"
    " f.tree, f.read_at FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %(number)s"
    " LEFT JOIN hub.release_fact f ON f.org_id = r.org_id AND f.number = p.number"
    " WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND r.unlisted_at IS NULL AND r.coordinated"
)
"""One indexed read of the reader's row and the kept facts of one pull request (`check`); a repository that is not
coordinated has no release pull request for the gate (`not_open`, ADR-1516 section 2)."""
_KEEP = (
    "INSERT INTO hub.release_fact (org_id, number, head_sha, main_sha, merge_sha, parent_base, parent_head, tree,"
    " approved_by, approved_no_access, read_at, read_error, error_at) VALUES (%(org)s, %(number)s, %(head)s,"
    " %(main)s, %(merge)s, %(first)s, %(second)s, %(tree)s, %(approved)s::bigint[], %(no_access)s::bigint[],"
    " %(now)s, NULL, NULL) ON CONFLICT (org_id, number) DO UPDATE SET"
    " head_sha = EXCLUDED.head_sha, main_sha = EXCLUDED.main_sha, merge_sha = EXCLUDED.merge_sha,"
    " parent_base = EXCLUDED.parent_base,"
    " parent_head = EXCLUDED.parent_head, tree = EXCLUDED.tree, approved_by = EXCLUDED.approved_by,"
    " approved_no_access = EXCLUDED.approved_no_access, read_at = EXCLUDED.read_at, read_error = NULL,"
    " error_at = NULL"
)
_FAILED = (
    "INSERT INTO hub.release_fact (org_id, number, read_error, error_at)"
    " VALUES (%(org)s, %(number)s, %(code)s, %(now)s) ON CONFLICT (org_id, number) DO UPDATE SET"
    " read_error = EXCLUDED.read_error, error_at = EXCLUDED.error_at"
)
QUERY = (
    "query($owner: String!, $name: String!, $number: Int!, $main: String!) { repository(owner: $owner, name: $name) {"
    " pullRequest(number: $number) { state isCrossRepository baseRefName headRefName headRefOid"
    " potentialMergeCommit { oid tree { oid } parents(first: 3) { nodes { oid } } }"
    " latestOpinionatedReviews(first: 100) { pageInfo { hasNextPage } nodes { state authorCanPushToRepository"
    " commit { oid } author { __typename login ... on User { databaseId }"
    " ... on Bot { databaseId } } } } }"
    " ref(qualifiedName: $main) { target { oid } } } }"
)
CANARY_BRANCH = "release-canary"
"""The fixed branch of `dfxswiss/agent` the canary of a rollout commits to (`agent_hub.release.canary`)."""
HEAD_QUERY = (
    "query($owner: String!, $name: String!, $branch: String!) { repository(owner: $owner, name: $name) {"
    " ref(qualifiedName: $branch) { target { oid ... on Commit { signature { isValid state }"
    " parents(first: 3) { nodes { oid } } } } } } }"
)
SIGNATURE = re.compile(r"[A-Z_]{1,40}")


@dataclass(frozen=True)
class Read:
    """GitHub's answer for one release pull request (`read_one`)."""

    head_sha: str
    main_sha: str
    merge_sha: str | None
    parents: tuple[str, ...]
    tree: str | None
    approved_by: tuple[int, ...] = ()
    """The accounts whose newest opinion approves exactly `head_sha` and that may push to the repository, and the
    platform's own App."""
    approved_no_access: tuple[int, ...] = ()
    """The same for accounts that may not push: GitHub does not count their approval."""


@dataclass(frozen=True)
class Head:
    """GitHub's answer for the head of the canary branch (`read_head`)."""

    sha: str
    signature: str
    """GitHub's state of the commit's signature (`GitSignatureState`): `VALID` only while GitHub also calls it valid,
    `UNSIGNED` without one."""
    parents: tuple[str, ...]


class FactError(Exception):
    """A read that gave no facts: its `code` (`token_<code>`, `timeout`, `unreachable`, `http_<status>`,
    `invalid_answer`, `graphql_error`, `not_release`), never a body or a token."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def check(connection: Connection, org: UUID, release: Release, now: datetime) -> str | None:
    """The first difference between the release text and the hub's facts (module docstring), None when they agree; a
    merge GitHub has not computed is `stale_tree`."""
    found = judge(connection, org, release, now)
    return "stale_tree" if found == NO_MERGE else found


def judge(connection: Connection, org: UUID, release: Release, now: datetime) -> str | None:
    """`check`, with `NO_MERGE` told apart from another merge."""
    row = connection.execute(CHECK, {"org": org, "repo": repo_now(), "number": release.pull}).fetchone()
    if row is None:
        return "not_open"
    state, base, head_branch, pull_head, head, main, merge, first, second, tree, read_at = row
    checks = (
        ("not_open", state != "open" or base != BRANCH or head_branch != HEAD_BRANCH),
        ("stale_head", pull_head != release.head),
        ("facts_missing", read_at is None or read_at < now - MAX_AGE or head is None),
        ("stale_head", head != release.head),
        ("stale_base", main != release.base),
        (NO_MERGE, merge is None),
        ("stale_tree", (first, second) != (release.base, release.head) or tree != release.tree),
    )
    return next((reason for reason, differs in checks if differs), None)


HISTORY = (
    "SELECT CASE WHEN EXISTS (SELECT 1 FROM hub.core_pull_change c WHERE c.repo_id = r.id AND c.number = %(number)s"
    " AND c.kind IN ('closed', 'merged') AND c.at > %(since)s) THEN 'not_open'"
    " WHEN EXISTS (SELECT 1 FROM hub.core_pull_change c WHERE c.repo_id = r.id AND c.number = %(number)s"
    " AND c.kind = 'head' AND c.at > %(since)s AND c.to_value IS DISTINCT FROM %(head)s) THEN 'stale_head' END"
    " FROM hub.core_repo r WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND r.unlisted_at IS NULL"
    " AND r.coordinated"
)
"""What the reader observed of the pull request since `since` (`hub.core_pull_change`, append-only): a closure or merge
(`not_open`) or another head (`stale_head`), also when the pull request is open again or back on the old head now.
Two indexed probes (`core_pull_change_pull`, `core_pull_change_head`)."""


def moved_since(connection: Connection, org: UUID, release: Release, since: datetime) -> str | None:
    """`HISTORY` for a release request created at `since` (ADR-1821 section 6): an observed change voids it for good,
    whatever the current facts say; None when nothing moved (or the repository is no listed, coordinated one, which
    `check` refuses anyway)."""
    row = connection.execute(
        HISTORY, {"org": org, "repo": repo_now(), "number": release.pull, "head": release.head, "since": since}
    ).fetchone()
    return None if row is None else row[0]


def _node(value: Any, *names: str) -> Any:
    for name in names:
        value = value.get(name) if isinstance(value, dict) else None
    return value


def _sha(value: Any) -> str:
    if not isinstance(value, str) or not SHA.fullmatch(value) or len(value) != 40:
        raise FactError("invalid_answer")
    return value


def _approvals(value: Any, head: str) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """The accounts that approve exactly `head`, with and without push access (`Read`), from GitHub's newest opinion of
    each account; a longer list than one page is refused (`invalid_answer`), never read as complete. A review of a
    deleted account or of a bot is nobody's here, except the platform's own App: GitHub names no push access for a bot,
    so whether its approval lets the merge happen is GitHub's own word (`release_hold`, `merge_word`)."""
    nodes = _node(value, "nodes")
    if not isinstance(nodes, list) or _node(value, "pageInfo", "hasNextPage") is not False:
        raise FactError("invalid_answer")
    found: dict[bool, set[int]] = {True: set(), False: set()}
    for item in nodes:
        account, bot = _node(item, "author", "databaseId"), _node(item, "author", "__typename") == "Bot"
        ours = bot and f"{_node(item, 'author', 'login')}[bot]" in APP_LOGINS
        if type(account) is not int or (bot and not ours):
            continue
        if (_node(item, "state"), _node(item, "commit", "oid")) == ("APPROVED", head):
            found[ours or _node(item, "authorCanPushToRepository") is True].add(account)
    return tuple(sorted(found[True])), tuple(sorted(found[False]))


def parse_answer(body: Any) -> Read:
    """The facts of one GraphQL answer (`QUERY`); `FactError` for an error, a malformed answer or a pull request that
    is not an open one from this repository's `staging` into `main`."""
    if not isinstance(body, dict) or body.get("errors"):
        raise FactError("graphql_error")
    pull = _node(body, "data", "repository", "pullRequest")
    if not isinstance(pull, dict):
        raise FactError("invalid_answer")
    if (pull.get("state"), pull.get("baseRefName"), pull.get("headRefName"), pull.get("isCrossRepository")) != (
        "OPEN",
        BRANCH,
        HEAD_BRANCH,
        False,
    ):
        raise FactError("not_release")
    head = _sha(pull.get("headRefOid"))
    main = _sha(_node(body, "data", "repository", "ref", "target", "oid"))
    approved, no_access = _approvals(pull.get("latestOpinionatedReviews"), head)
    merge = pull.get("potentialMergeCommit")
    if merge is None:  # GitHub computes no merge (a conflict, or not yet): no tree, which refuses `stale_tree`
        return Read(head, main, None, (), None, approved, no_access)
    nodes = _node(merge, "parents", "nodes")
    if not isinstance(nodes, list):
        raise FactError("invalid_answer")
    parents = tuple(_sha(_node(item, "oid")) for item in nodes)
    tree = _sha(_node(merge, "tree", "oid"))
    return Read(head, main, _sha(_node(merge, "oid")), parents, tree, approved, no_access)


def parse_head(body: Any) -> Head | None:
    """The head of the canary branch in one GraphQL answer (`HEAD_QUERY`), None without such a branch; `FactError` for
    an error or a malformed answer."""
    if not isinstance(body, dict) or body.get("errors"):
        raise FactError("graphql_error")
    repository = _node(body, "data", "repository")
    if not isinstance(repository, dict) or "ref" not in repository:
        raise FactError("invalid_answer")
    if repository["ref"] is None:
        return None
    target = _node(repository, "ref", "target")
    nodes = _node(target, "parents", "nodes")
    if not isinstance(nodes, list):
        raise FactError("invalid_answer")
    parents = tuple(_sha(_node(item, "oid")) for item in nodes)
    return Head(_sha(_node(target, "oid")), _signature(_node(target, "signature")), parents)


def _signature(value: Any) -> str:
    """GitHub's state of a signature (`Head.signature`)."""
    if value is None:
        return "UNSIGNED"
    state = _node(value, "state")
    if not isinstance(state, str) or SIGNATURE.fullmatch(state) is None:
        raise FactError("invalid_answer")
    return "INVALID" if state == "VALID" and _node(value, "isValid") is not True else state


class Reader:
    """The job's reader of GitHub with the shared provider (module docstring); one client per pass."""

    def __init__(self, tokens: TokenSource, *, transport: httpx.BaseTransport | None = None) -> None:
        from agent_hub import github_calls  # noqa: PLC0415 - here, so the module's imports stay as they are

        self._tokens = tokens
        self._client = github_calls.counted(  # every request counted (ADR-2032 S0); the client is as before
            httpx.Client(
                base_url=API_URL,
                timeout=TIMEOUT_SECONDS,
                transport=transport,
                follow_redirects=False,
                headers={
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": API_VERSION,
                    "User-Agent": USER_AGENT,
                },
            ),
            github_calls.RELEASE_FACTS,
        )

    def close(self) -> None:
        self._client.close()

    def _token(self, org: str) -> str:
        try:
            return self._tokens.token(repo_now(), READ, org=org)
        except TokenUnavailable as refused:
            raise FactError(f"token_{refused.code}") from None

    def read_one(self, org: str, number: int) -> Read:
        """GitHub's facts of pull request `number` of `dfxswiss/agent` for `org`."""
        return parse_answer(self._post(org, QUERY, {"number": number, "main": "refs/heads/main"}))

    def read_head(self, org: str) -> Head | None:
        """The head of the canary branch of `dfxswiss/agent` for `org` (ADR-1821 section 13); None when there is no
        such branch."""
        return parse_head(self._post(org, HEAD_QUERY, {"branch": f"refs/heads/{CANARY_BRANCH}"}))

    def _post(self, org: str, query: str, variables: dict[str, Any]) -> Any:
        """The body of GitHub's answer to one GraphQL read of the repository; a 401 drops the token and asks once
        more."""
        owner, name = repo_now().split("/", 1)
        payload = {"query": query, "variables": {"owner": owner, "name": name, **variables}}
        from agent_hub import github_calls  # noqa: PLC0415 - as in `__init__`, so the module's imports stay as they are

        token = self._token(org)
        named = github_calls.identified(getattr(self._tokens, "meter_identity", None))  # S0 counts it under it
        try:
            answer = self._client.post(
                "/graphql", json=payload, headers={"Authorization": f"token {token}"}, extensions=named
            )
            if answer.status_code == 401:
                self._measure(answer, None)
                self._tokens.drop(repo_now(), READ, token, org=org)
                token = self._token(org)
                answer = self._client.post(
                    "/graphql", json=payload, headers={"Authorization": f"token {token}"}, extensions=named
                )
        except httpx.TimeoutException:
            raise FactError("timeout") from None
        except httpx.TransportError:
            raise FactError("unreachable") from None
        try:
            body = answer.json() if answer.status_code == 200 else None
        except ValueError:
            body = None
        self._measure(answer, body)
        if answer.status_code != 200:
            raise FactError(f"http_{answer.status_code}")
        return body

    def _measure(self, answer: httpx.Response, body: Any) -> None:
        """The answer in the hub's meter (`hub_meter.measure`, lane `read`, ADR-1914 section 2a): GitHub's rate
        headers, and a held request for GitHub's rate limit (the request itself ADR-2032 S0 counts, `_post`) - a
        `403`/`429` naming it or a GraphQL `RATE_LIMITED` -, so a refusal that the job keeps only as `facts_missing` is
        a recorded defect."""
        errors = body.get("errors") if isinstance(body, dict) else None
        rate = isinstance(errors, list) and any(isinstance(e, dict) and e.get("type") == "RATE_LIMITED" for e in errors)
        identity = getattr(self._tokens, "meter_identity", None)
        hub_meter.measure(
            identity,
            answer.status_code,
            answer.headers,
            lane=hub_meter.READ,
            resource=hub_meter.GRAPHQL,
            now=time.time(),
            rate_limited=rate,
        )


def open_pulls(connection: Connection, orgs: Iterable[str]) -> list[tuple[UUID, int]]:
    """The open release pull requests of `orgs` the reader keeps (`_OPEN`)."""
    params = {"branch": BRANCH, "head": HEAD_BRANCH, "repo": repo_now(), "orgs": sorted(orgs), "limit": PULLS_PER_PASS}
    return [(row[0], int(row[1])) for row in connection.execute(_OPEN, params).fetchall()]


def keep(connection: Connection, org: UUID, number: int, found: Read, now: datetime) -> None:
    """Keep the facts of one read that began at `now` (module docstring)."""
    two = len(found.parents) == 2  # a merge of exactly two parents; anything else keeps no merge, which refuses
    connection.execute(
        _KEEP,
        {
            "org": org,
            "number": number,
            "head": found.head_sha,
            "main": found.main_sha,
            "merge": found.merge_sha if two else None,
            "first": found.parents[0] if two else None,
            "second": found.parents[1] if two else None,
            "tree": found.tree if two else None,
            "approved": list(found.approved_by),
            "no_access": list(found.approved_no_access),
            "now": now,
        },
    )


Kept = Callable[[Connection, UUID, int, datetime], object]
"""What runs in the transaction of each kept read, after it (`stale.sweep_pull`): a difference the hub observed is
acted on in the same commit, so a value that changes back before the next pass cannot hide it."""


def read_facts(
    pool: Any,
    clock: Callable[[], datetime],
    tokens: TokenSource,
    *,
    reader: Reader | None = None,
    after_keep: Kept | None = None,
) -> int:
    """One pass of the job: read and keep the facts of every open release pull request of the organizations a token
    can be given for (module docstring), each with `after_keep` in its transaction; the number of pull requests read
    with facts."""
    orgs = tokens.organizations()
    if not tokens.ready() or not orgs:
        return 0
    with pool.connection() as connection:
        pulls = open_pulls(connection, orgs)
    if not pulls:
        return 0
    found_reader = Reader(tokens) if reader is None else reader
    read = 0
    try:
        for org, number in pulls:
            began = clock()
            try:
                found = found_reader.read_one(str(org), number)
            except FactError as error:
                with pool.connection() as connection, connection.transaction():
                    connection.execute(_FAILED, {"org": org, "number": number, "code": error.code, "now": clock()})
                LOG.warning("release.facts read failed number=%d code=%s", number, error.code)
                continue
            with pool.connection() as connection, connection.transaction():
                keep(connection, org, number, found, began)
                if after_keep is not None:
                    after_keep(connection, org, number, clock())
            read += 1
    finally:
        if reader is None:
            found_reader.close()
    return read
